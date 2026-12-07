"""Ensayos locales con un modelo y digest, perfiles reversibles y recibos privados."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import stat
import statistics
import threading
import time

from document_exports import render_document
from engine_control import engine_activity
from engine_profile import OPERATION, normalize_selection
from generation_metrics import GenerationMetrics
from model_advisor import model_budget
from performance_sampling import ResourceWindow
from portable_runtime import atomic_json, read_json


def _integer(value, lo, hi, field):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f'{field} requiere un entero entre {lo} y {hi}.')
    return value


def parse_benchmark(value):
    allowed = {'model','profiles','prompt','expected','mode','repetitions','context','output','temperature','seed'}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError('Configuración de benchmark no válida.')
    name, text = value.get('model'), value.get('prompt')
    expected, mode = value.get('expected', ''), value.get('mode', 'both')
    if (not isinstance(name, str) or not name.strip() or len(name) > 200 or not isinstance(text, str)
            or not text.strip() or len(text) > 2048 or not isinstance(expected, str) or len(expected) > 200):
        raise ValueError('Selecciona un modelo local y escribe un prompt de hasta 2.048 caracteres.')
    if mode not in ('cold', 'warm', 'both'):
        raise ValueError('Elige carga fría, modelo en memoria o ambas.')
    profiles = value.get('profiles', [])
    if not isinstance(profiles, list) or len(profiles) > 8:
        raise ValueError('Puedes comparar hasta ocho configuraciones.')
    profiles = [normalize_selection(conf) for conf in profiles]
    if len({json.dumps(conf, sort_keys=True) for conf in profiles}) != len(profiles):
        raise ValueError('Quita los perfiles duplicados de la comparación.')
    repeats = _integer(value.get('repetitions', 3), 1, 20, 'Repeticiones')
    if repeats * max(1, len(profiles)) * (2 if mode == 'both' else 1) > 96:
        raise ValueError('La comparación admite hasta 96 muestras. Reduce los perfiles o las repeticiones.')
    temperature = value.get('temperature', 0)
    if type(temperature) not in (int, float) or not math.isfinite(temperature) or not 0 <= temperature <= 2:
        raise ValueError('La temperatura debe estar entre 0 y 2.')
    context = _integer(value.get('context', 4096), 2048, 32768, 'Contexto')
    options = {'num_ctx': context, 'num_predict': _integer(value.get('output', 64), 1, 512, 'Salida'),
               'temperature': temperature, 'seed': _integer(value.get('seed', 42), 0, 2**31-1, 'Semilla')}
    return {'model': name, 'profiles': profiles, 'prompt': text, 'expected': expected.strip(), 'mode': mode,
            'repetitions': repeats, 'options': options}


def summary(rows):
    groups = {}
    for row in rows:
        key = (row['profile_index'], row['mode'])
        groups.setdefault(key, []).append(row)
    table = []
    for (index, mode), items in groups.items():
        data = [row['first_text_ms'] for row in items if row['valid'] and row['first_text_ms'] is not None]
        decoded = [row['decode_tps'] for row in items if row['valid'] and row['decode_tps'] is not None]
        data.sort()
        table.append({'profile_index': index, 'mode': mode, 'samples': len(data),
                      'first_min_ms': min(data) if data else None, 'first_max_ms': max(data) if data else None,
                      'first_p50_ms': statistics.median(data) if data else None,
                      'first_p95_ms': data[math.ceil(.95 * len(data))-1] if len(data) >= 20 else None,
                      'decode_median_tps': statistics.median(decoded) if decoded else None})
    return table


class Benchmarks:
    def __init__(self, app):
        self.app = app
        self.root = Path(app.state_dir)/'benchmarks'

    def _receipts(self):
        candidates = []
        for path in self.root.glob('*.json'):
            if not OPERATION.fullmatch(path.stem):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                candidates.append((info.st_mtime_ns, path))
        return [path for _, path in sorted(candidates, reverse=True)]

    def list(self):
        if not self.root.is_dir() or self.root.is_symlink():
            return []
        fields = ('id', 'created_at', 'model', 'digest', 'status', 'summary')
        output = []
        for path in self._receipts()[:24]:
            record = read_json(path)
            if record and record.get('id') == path.stem and all(key in record for key in fields):
                output.append({key: record[key] for key in fields})
        return output

    def load(self, key):
        if not isinstance(key, str) or not OPERATION.fullmatch(key) or self.root.is_symlink():
            raise ValueError('Identificador de benchmark inválido.')
        path = self.root/(key+'.json')
        data = read_json(path) if not path.is_symlink() and path.is_file() else None
        if not data or data.get('id') != key or not isinstance(data.get('rows'), list):
            raise ValueError('El benchmark no está disponible en esta instalación.')
        return data

    def _save(self, record):
        if self.root.is_symlink():
            raise ValueError('La carpeta de benchmarks no es privada.')
        self.root.mkdir(mode=0o700, exist_ok=True)
        atomic_json(self.root/(record['id']+'.json'), record)
        others = [path for path in self._receipts() if path.stem != record['id']]
        for path in others[23:]:
            path.unlink(missing_ok=True)

    def start(self, body):
        params = parse_benchmark(body)
        return self.app.compute.begin('benchmark', lambda operation, stop: self.run(operation, stop, params))

    def _unload(self, name, stop):
        self.app.client.json('/api/generate', {'model': name, 'keep_alive': 0, 'stream': False}, timeout=12)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not stop.is_set():
            running = self.app.client.json('/api/ps', timeout=3).get('models', [])
            if not any((m.get('name') or m.get('model')) == name for m in running):
                return
            stop.wait(.2)
        if stop.is_set():
            raise InterruptedError('Benchmark cancelado.')
        raise ValueError('El modelo seguía cargado. Se detuvo la comparación fría.')

    def _measure(self, params, scope, mode, index, repetition):
        if scope.is_set():
            raise InterruptedError('Benchmark cancelado.')
        options = params['options']
        data = {'model': params['model'], 'messages': [{'role': 'user', 'content': params['prompt']}],
                'options': options, 'keep_alive': '5m'}
        answer = ''
        meter = GenerationMetrics(self.app.client)
        with ResourceWindow(self.app) as observe:
            for chunk in meter.stream_chat(data, scope):
                content = (chunk.get('message') or {}).get('content')
                if isinstance(content, str):
                    answer = (answer + content)[:8192]
            observe.record(self.app.hardware.sample())
        call = meter.calls[-1]
        stats = call['ollama']
        loaded = next((item for item in self.app.client.json('/api/ps', timeout=4).get('models', [])
                       if (item.get('name') or item.get('model')) == params['model']), {})
        expect = params['expected']
        return {'profile_index': index, 'repetition': repetition, 'mode': mode, 'valid': bool(call['completed']),
                'functional': answer.strip() == expect if expect else None, 'answer_excerpt': answer[:500],
                'first_text_ms': call['first_text_fragment_ms'], 'first_output_ms': call['first_packet_ms'],
                'thinking_ms': call['first_thinking_fragment_ms'], 'wall_ms': call['transport_duration_ms'],
                'load_ms': call['load_ms'], 'prefill_ms': call['prefill_ms'], 'decode_ms': call['decode_ms'],
                'total_ms': call['engine_total_ms'], 'decode_tps': call['decode_tps'], 'prefill_tps': call['prefill_tps'],
                'tokens_in': stats.get('prompt_eval_count'), 'tokens_out': stats.get('eval_count'),
                'effective_context': loaded.get('context_length'), 'model_vram_bytes': loaded.get('size_vram'),
                'resources': observe.summary()}

    def _model(self, name):
        values = self.app.client.json('/api/tags', timeout=5).get('models', [])
        selected = next((item for item in values if (item.get('name') or item.get('model')) == name), None)
        if not selected or selected.get('remote_host') or selected.get('remote_model') or not selected.get('digest'):
            raise ValueError('El benchmark necesita un modelo instalado localmente con digest verificable.')
        return selected

    def run(self, operation, stop, params):
        activity = self.app.compute
        with engine_activity(activity.paths['run'], exclusive=True):
            engine = activity.engine()
            original = (engine.get('profile') or {}).get('selection')
            if not original or not engine['connected']:
                raise ValueError('Inicia un perfil funcional antes de comparar.')
            selected = self._model(params['model'])
            detail = self.app.model_info(params['model'])
            if detail.get('remote_host') or detail.get('remote_model'):
                raise ValueError('La comparación solo admite modelos ejecutados en esta instalación.')
            maximum = self.app.context_length(detail)
            if maximum is not None and params['options']['num_ctx'] > maximum:
                raise ValueError('Reduce el contexto al máximo declarado por el modelo.')
            sample = self.app.hardware.sample()
            budget = model_budget({**selected, 'model_info': detail.get('model_info', {})}, params['options']['num_ctx'])
            available = sample['ram'].get('available')
            if budget is None or not available or budget > available * .70:
                raise ValueError('No hay margen de RAM medido para ejecutar este benchmark de forma conservadora.')
            profiles = params['profiles'] or [original]
            modes = ('cold', 'warm') if params['mode'] == 'both' else (params['mode'],)
            identity = {'cpu': sample['cpu'].get('name'), 'ram_bytes': sample['ram'].get('total'),
                        'gpus': [{key: card.get(key) for key in ('id','name','pci_bus_id','driver_version','total')}
                                 for card in sample['gpus'][:32]]}
            result = {'id': operation, 'created_at': time.time(), 'model': params['model'], 'digest': selected['digest'],
                      'quantization': (detail.get('details') or {}).get('quantization_level'),
                      'engine_version': engine['version'], 'hardware': identity,
                      'parameters': {**params,'profiles': profiles}, 'rows': [], 'summary': [], 'status': 'running'}
            timer = threading.Timer(600, stop.set)
            timer.daemon = True
            timer.start()
            switched = False
            try:
                for index, profile in enumerate(profiles):
                    if stop.is_set():
                        raise InterruptedError('Se detuvo la comparación.')
                    current = (activity.engine().get('profile') or {}).get('selection')
                    if current != profile:
                        switched = True
                        activity.update('switching', message='Preparando el perfil temporal…')
                        receipt = activity.channel.change(profile, persist=False)
                        if not receipt.get('ok'):
                            raise ValueError(receipt.get('error') or 'No se aplicó el perfil de prueba.')
                    if self._model(params['model'])['digest'] != result['digest']:
                        raise ValueError('Cambió el digest del modelo. No se compararon variantes distintas.')
                    for mode in modes:
                        if mode == 'warm':
                            activity.update('warming', message='Calentando el modelo fuera de la medición…')
                            self._measure(params, stop, mode, index, 0)
                        for repetition in range(1, params['repetitions'] + 1):
                            activity.update('running', message=f'Perfil {index+1}/{len(profiles)} · muestra {repetition}/{params["repetitions"]}',
                                            samples=len(result['rows']))
                            if mode == 'cold':
                                self._unload(params['model'], stop)
                            result['rows'].append(self._measure(params, stop, mode, index, repetition))
                result['status'] = 'completed'
            except InterruptedError:
                result['status'] = 'cancelled'
            except (OSError, ValueError, RuntimeError) as exc:
                result['status'], result['error'] = 'error', str(exc)[:500]
            finally:
                timer.cancel()
                if switched:
                    activity.update('restoring', can_cancel=False, message='Restaurando el perfil anterior…')
                    try:
                        restored = activity.channel.change(original, persist=False)
                        if not restored.get('ok'):
                            raise ValueError(restored.get('error') or 'No se confirmó la restauración.')
                    except (OSError, ValueError, RuntimeError) as exc:
                        result.update(status='error', error='No se confirmó el retorno al perfil anterior. ' + str(exc)[:400])
                result['summary'] = summary(result['rows'])
                self._save(result)
            return {'status': result['status'], 'error': result.get('error'), 'benchmark': result['id']}

    def export(self, key, kind):
        record = self.load(key)
        if kind == 'json':
            return json.dumps(record, ensure_ascii=False, indent=2).encode(), 'application/json'
        if kind not in {'csv', 'xlsx'}:
            raise ValueError('Elige JSON, CSV o XLSX.')
        rows = [['Digest', 'Modelo', 'Perfil', 'Carga', 'Repetición', 'Primer texto ms', 'Carga ms', 'Prefill ms',
                 'Generación ms', 'Total motor ms', 'Tokens entrada', 'Tokens salida', 'Tokens/s generación',
                 'Contexto efectivo', 'Válida', 'Criterio cumplido']]
        for item in record['rows']:
            values = [item[key] for key in ('repetition','first_text_ms','load_ms','prefill_ms','decode_ms','total_ms',
                       'tokens_in','tokens_out','decode_tps','effective_context','valid','functional')]
            profile = record['parameters']['profiles'][item['profile_index']]
            rows.append([record['digest'], record['model'], profile['mode'] + ' ' + ', '.join(profile['devices']), item['mode'], *values])
        out = render_document(kind, 'Benchmark de Ollama Studio', rows=rows)
        return out['data'], out['mime_type']
