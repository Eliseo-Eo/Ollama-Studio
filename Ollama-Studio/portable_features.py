"""Portable edition metadata and explicitly requested, cancellable model pulls.

The UI never starts a download on its own. This service only talks to the
private loopback Ollama selected by the portable supervisor.
"""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import threading
import time
import uuid

from ollama_client import OllamaError
from portable_catalog import CATALOG, catalogue_for_hardware, find_model, lookup_public_model
from model_advisor import active_devices


def portable_info(root, client_url=None):
    root = Path(root).resolve()
    enabled = (root / 'PORTABLE').is_file()
    owned = (os.environ.get('STUDIO_PORTABLE_ROOT') == str(root)
             and os.environ.get('STUDIO_PORTABLE_OLLAMA') == client_url)
    return {'enabled': enabled, 'download_enabled': bool(enabled and owned),
            'root': str(root), 'models_path': str(root / '.portable/models'),
            'state_path': str(root / '.portable/data'), 'projects_path': str(root / 'projects'),
            'message': 'Python, Ollama, modelos y datos se guardan en esta carpeta. Los proyectos externos que elijas conservan su ubicación.'}


def stream_pull(client, tag, stop, *, timeout=300):
    """Bounded NDJSON transport; cancellation interrupts a stalled socket."""
    conn = client._connection(timeout=timeout)
    finished = threading.Event()
    wire = None
    response = None

    def cancel_watch():
        while not finished.wait(.1):
            if stop.is_set():
                sock = conn.sock or wire
                if sock:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                conn.close()
                return

    watcher = threading.Thread(target=cancel_watch, daemon=True)
    watcher.start()
    try:
        if stop.is_set():
            raise InterruptedError('Descarga cancelada.')
        body = json.dumps({'model': tag, 'stream': True}).encode('utf-8')
        conn.request('POST', '/api/pull', body,
                     {'Content-Type': 'application/json', 'Accept': 'application/x-ndjson'})
        wire = conn.sock
        response = conn.getresponse()
        if response.status != 200:
            raise client._error(response)
        success = False
        started = time.monotonic()
        while not stop.is_set():
            if time.monotonic() - started > 6 * 3600:
                raise OllamaError('La descarga superó seis horas. Puedes reintentar para continuar los bloques pendientes.')
            line = response.readline(65537)
            if stop.is_set():
                raise InterruptedError('Descarga cancelada.')
            if not line:
                break
            if len(line) > 65536:
                raise OllamaError('El progreso de Ollama excede el límite permitido.')
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise OllamaError('Ollama devolvió un progreso de descarga inválido.') from exc
            if not isinstance(item, dict):
                raise OllamaError('El progreso de descarga no es un objeto JSON.')
            if item.get('error'):
                raise OllamaError(str(item['error'])[:1000])
            yield item
            if item.get('status') == 'success':
                success = True
                break
        if stop.is_set():
            raise InterruptedError('Descarga cancelada.')
        if not success:
            raise OllamaError('La conexión terminó antes de confirmar la descarga. Puedes reintentar; Ollama conserva los bloques descargados.')
    except (OSError, http.client.HTTPException) as exc:
        if stop.is_set():
            raise InterruptedError('Descarga cancelada.') from exc
        raise OllamaError('Se interrumpió la descarga: ' + str(exc)) from exc
    finally:
        finished.set()
        if response is not None:
            response.close()
        conn.close()
        watcher.join(timeout=.5)


class ModelDownloads:
    def __init__(self, app, root):
        self.app, self.root = app, Path(root)
        self.lock = threading.RLock()
        self.jobs = {}
        self.active = None
        self.lookup_cache = {}

    @staticmethod
    def public(job):
        return {key: value for key, value in job.items() if key not in {'stop', 'thread'}}

    def snapshot(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise ValueError('No se encontró la descarga en esta sesión. Actualiza la lista de modelos.')
            return self.public(self.jobs[job_id])

    def catalogue(self):
        info = portable_info(self.root, self.app.client.base_url)
        try:
            installed = self.app.client.json('/api/tags', timeout=4).get('models', [])
            names = [m.get('name') or m.get('model') for m in installed]
        except (OllamaError, ValueError):
            names = []
        hardware = self.app.hardware.sample()
        controller = getattr(self.app, 'compute', None)
        runtime = controller.inventory(hardware) if controller is not None else hardware
        with self.lock:
            active = self.public(self.jobs[self.active]) if self.active else None
            recent = [self.public(job) for job in self.jobs.values() if job.get('status') in {'cancelled','error'}]
            lookups = list(self.lookup_cache.values())
        return {'models': catalogue_for_hardware(active_devices(runtime), names), 'incomplete_downloads': recent,
                'recent_lookups': lookups, 'free_bytes': shutil.disk_usage(self.root).free,
                'portable': info['enabled'], 'download_enabled': info['download_enabled'],
                'models_path': info['models_path'], 'active_download': active, 'hardware': hardware,
                'note': 'El tamaño del catálogo es aproximado. La descarga indica bytes reales por bloque; la VRAM depende del contexto y de otras aplicaciones.'}

    def lookup(self, tag):
        if not isinstance(tag, str):
            raise ValueError('Escribe una etiqueta de Ollama.')
        with self.lock:
            cached = self.lookup_cache.get(tag)
            if cached and time.time() - cached['checked_at'] < 60:
                return cached
        result = lookup_public_model(tag)
        with self.lock:
            self.lookup_cache[tag] = result
            if len(self.lookup_cache) > 24:
                self.lookup_cache.pop(next(iter(self.lookup_cache)))
        return result

    def start(self, tag):
        if not portable_info(self.root, self.app.client.base_url)['download_enabled']:
            raise ValueError('Abre esta edición con bash INICIAR.sh para descargar dentro de su Ollama privado.')
        if not isinstance(tag, str):
            raise ValueError('Elige un modelo del catálogo.')
        # Accept actual tags only, not IDs, arbitrary registries, URLs or cloud.
        entry = next((m for m in CATALOG if m['tag'] == tag), None)
        if entry is None:
            raise ValueError('Elige uno de los modelos locales del catálogo.')
        models_path = self.root / '.portable/models'
        if models_path.is_symlink() or not models_path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('La carpeta de modelos sale de esta instalación portable.')
        models_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.lock:
            if self.active:
                active = self.jobs[self.active]
                if active['model'] == tag:
                    return self.public(active)
                raise ValueError('Hay una descarga activa. Espera o cancélala antes de descargar otro modelo.')
            installed = self.app.client.json('/api/tags', timeout=5).get('models', [])
            current = next((m for m in installed if (m.get('name') or m.get('model')) == tag), None)
            if current is None:
                required = int(float(entry['size_gb']) * 1_000_000_000) + 512 * 1024 ** 2
                if shutil.disk_usage(models_path).free < required:
                    raise ValueError(f'Falta espacio libre: reserva aproximadamente {required / 1_000_000_000:.1f} GB para este modelo.')
            job_id = uuid.uuid4().hex
            job = {'id': job_id, 'model': tag, 'status': 'queued', 'message': 'Preparando descarga…',
                   'done': False, 'completed': 0, 'total': 0, 'error': None,
                   'created_at': time.time(), 'stop': threading.Event()}
            self.jobs[job_id] = job
            self.active = job_id
            # Bound old status objects; active objects are never discarded.
            for key in list(self.jobs)[:-20]:
                if self.jobs[key]['done']:
                    del self.jobs[key]
            worker = threading.Thread(target=self._worker, args=(job, current), daemon=True)
            job['thread'] = worker
            worker.start()
            return self.public(job)

    def _update(self, job, **values):
        with self.lock:
            job.update(values)

    def _worker(self, job, current):
        try:
            if current is None:
                self._update(job, status='downloading')
                recent = None
                for progress in stream_pull(self.app.client, job['model'], job['stop']):
                    values = {'message': str(progress.get('status', 'Descargando…'))[:300]}
                    # Progress is per layer, not a fabricated overall percentage.
                    for key in ('completed', 'total'):
                        value = progress.get(key)
                        values[key] = value if type(value) is int and value >= 0 else 0
                    when = time.monotonic()
                    digest = progress.get('digest')
                    if recent and recent[0] == digest and when > recent[2] and values['completed'] >= recent[1]:
                        values['bytes_per_second'] = round((values['completed'] - recent[1])/(when - recent[2]))
                    else:
                        values['bytes_per_second'] = None
                    recent = (digest, values['completed'], when)
                    self._update(job, **values)
            if job['stop'].is_set():
                raise InterruptedError('Descarga cancelada.')
            models = self.app.client.json('/api/tags', timeout=10).get('models', [])
            installed = next((m for m in models if (m.get('name') or m.get('model')) == job['model']), None)
            if not installed:
                raise OllamaError('Ollama no confirmó el modelo en su lista local después de la descarga.')
            details = self.app.client.json('/api/show', {'model': job['model']}, timeout=10)
            if installed.get('remote_host') or installed.get('remote_model') or details.get('remote_host') or details.get('remote_model'):
                raise OllamaError('El motor reportó un modelo remoto; esta edición solo usa modelos locales.')
            # Completion and cancellation share the lock: a cancellation
            # accepted while tags/show were blocked must not save a default.
            with self.app.lock, self.lock:
                if job['stop'].is_set():
                    raise InterruptedError('Descarga cancelada.')
                if not self.app.config.setdefault('defaults', {}).get('model'):
                    self.app.config['defaults']['model'] = job['model']
                    self.app.save_config()
                self._update(job, status='completed', message='Modelo local listo.', done=True,
                             installed_bytes=installed.get('size'), completed=installed.get('size', 0),
                             total=installed.get('size', 0))
        except InterruptedError:
            self._update(job, status='cancelled', message='Descarga cancelada. Los bloques parciales quedan dentro de esta carpeta para poder reintentar.')
        except Exception as exc:
            self._update(job, status='error', error=str(exc)[:1500], message='No se completó la descarga.')
        finally:
            with self.lock:
                job['done'] = True
                if self.active == job['id']:
                    self.active = None

    def cancel(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise ValueError('La descarga no existe en esta sesión.')
            job = self.jobs[job_id]
            if not job['done']:
                job['stop'].set()
                job['message'] = 'Cancelando descarga…'
            return self.public(job)

    def close(self):
        with self.lock:
            jobs = list(self.jobs.values())
            for job in jobs:
                job['stop'].set()
        for job in jobs:
            thread = job.get('thread')
            if thread:
                thread.join(timeout=1)
