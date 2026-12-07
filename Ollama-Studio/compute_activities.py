"""Coordinación de inferencia, cambios de perfil y pruebas desde Studio."""
from __future__ import annotations

import os
import threading
import time
import uuid

from engine_profile import load_profile, normalize_selection, permitted_nvidia
from portable_runtime import _command_arguments, owned_instance, owned_process_records, process_identity


def inference_runners(engine):
    runners = []
    for entry in engine:
        arguments = _command_arguments(entry['identity'])[1:]
        has_model = any(argument == b'--model' or argument.startswith(b'--model=') for argument in arguments)
        if has_model and b'--list-devices' not in arguments:
            runners.append(entry)
    return runners


class ComputeActivities:
    def __init__(self, app, paths=None, channel=None):
        self.app, self.paths, self.channel = app, paths, channel
        self.operation = None
        self.stop = None

    def guard(self):
        if self.operation and not self.operation['done']:
            raise ValueError('Hay un cambio de cómputo o un benchmark reservado. Espera a que termine.')

    def busy_reason(self):
        app = self.app
        if app.active_job and not app.jobs[app.active_job].done:
            return 'la tarea de inferencia'
        if app.active_probe:
            return 'la prueba de modelo'
        if app.downloads.active:
            return 'la descarga de modelo'
        return None

    def engine(self):
        if self.paths is None:
            return {}
        state = owned_instance(self.paths) or {}
        return {'connected': bool(state.get('ollama_url')), 'version': state.get('engine_version'),
                'profile': state.get('compute_profile'), 'url': state.get('ollama_url')}

    def inventory(self, sample):
        state = self.engine()
        if self.paths is None:
            return {**sample, 'engine': state}
        relevant = [gpu['uuid'] for gpu in sample['gpus'] if gpu.get('selectable')]
        allowed, note = permitted_nvidia(relevant, os.environ.get('CUDA_VISIBLE_DEVICES'))
        policy = {'selectable_nvidia': allowed, 'restriction': note}
        return {**sample, 'engine': state, 'compute_policy': policy}

    def ownership(self):
        state = owned_instance(self.paths)
        if not state:
            return {}
        processes = owned_process_records(self.paths, state)
        studio = process_identity(os.getpid())
        if studio is not None:
            processes.append({'role': 'studio', 'identity': studio})
        token = state.get('engine_token')
        engine = owned_process_records(self.paths, state, engine_token=token) if token else []
        return {'processes': processes, 'engine': engine, 'runners': inference_runners(engine)}

    def change(self, selection, *, persist, operation=None):
        try:
            return self.channel.change(selection, persist=persist, operation=operation)
        finally:
            # Una muestra del motor anterior nunca debe describir el nuevo perfil.
            with self.app.runtime_lock:
                self.app.hardware.invalidate()
                self.app.runtime_cache = (0, None)

    def status(self):
        with self.app.lock:
            operation = dict(self.operation) if self.operation else None
        value = {'available': self.channel is not None, 'engine': self.engine(), 'operation': operation}
        if self.paths is not None:
            try:
                value['saved'] = load_profile(self.paths['config']/'engine-profile.json')
            except (OSError, ValueError) as exc:
                value['error'] = str(exc)
        return value

    def update(self, phase, **details):
        with self.app.lock:
            self.operation.update(phase=phase, **details)

    def begin(self, kind, worker):
        if self.channel is None:
            raise ValueError('Inicia Studio desde la instalación portable para controlar su motor.')
        with self.app.lock:
            self.guard()
            operation = {'id': uuid.uuid4().hex, 'kind': kind, 'phase': 'queued', 'done': False,
                         'can_cancel': True, 'created_at': time.time()}
            stop = self.stop = threading.Event()
            self.operation = operation
            threading.Thread(target=self._run, args=(operation['id'], stop, worker),
                             name='studio-compute', daemon=True).start()
            return dict(operation)

    def _run(self, operation, stop, worker):
        try:
            deadline = time.monotonic() + 300
            while not stop.is_set():
                with self.app.lock:
                    reason = self.busy_reason()
                if reason is None:
                    break
                self.update('waiting', message='Esperando a que termine ' + reason + '.')
                if time.monotonic() >= deadline:
                    raise ValueError('La espera superó cinco minutos. Reintenta cuando el motor esté libre.')
                stop.wait(.3)
            if stop.is_set():
                raise InterruptedError('Se canceló la operación antes de cambiar el motor.')
            result = worker(operation, stop)
        except InterruptedError as exc:
            self.update('cancelled', done=True, can_cancel=False, message=str(exc))
        except (OSError, ValueError, RuntimeError) as exc:
            self.update('error', done=True, can_cancel=False, message=str(exc)[:600])
        else:
            self.update(result.get('status', 'completed'), done=True, can_cancel=False, result=result,
                        message=result.get('error'))
        finally:
            self.app.runtime_cache = (0, None)

    def start(self, body):
        if set(body) != {'selection'}:
            raise ValueError('Envía únicamente el perfil de cómputo.')
        selection = normalize_selection(body['selection'])

        def worker(operation, stop):
            with self.app.lock:
                if stop.is_set():
                    raise InterruptedError('Se canceló la operación antes del reinicio.')
                self.update('applying', can_cancel=False, message='Reiniciando el motor privado…')
            return self.change(selection, persist=True, operation=operation)

        return self.begin('profile', worker)

    def cancel(self, operation):
        with self.app.lock:
            if not self.operation or self.operation['id'] != operation:
                raise ValueError('No se encontró la operación de cómputo.')
            if not self.operation['can_cancel']:
                raise ValueError('La operación ya está cerrada o está verificando el reinicio.')
            self.stop.set()
            self.update('cancelling', can_cancel=False, message='Cancelación solicitada.')
            return dict(self.operation)

    def close(self):
        if self.stop is not None:
            self.stop.set()
        if self.channel is not None:
            self.channel.close()
