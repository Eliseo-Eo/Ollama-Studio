"""Document downloads, project archives and measured local model checks."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
import uuid
import zipfile
import zlib

from workspace_tools import Workspace, MAX_DOCUMENT, SKIP_DIRS, safe_component
from archive_limits import (MAX_ARCHIVE_BYTES, MAX_EXPANDED_BYTES, MAX_FILES,
                            MAX_ENTRIES, MAX_RATIO, MAX_PATH_DEPTH, MAX_COMPONENT_CHARS)


class StudioFeatures:
    def export_response(self, data):
        from document_exports import render_document
        content, title = data.get('content', ''), data.get('title', 'Respuesta de Ollama Studio')
        if not isinstance(content, str) or (not content.strip() and data.get('rows') is None) or len(content) > 250000:
            raise ValueError('La respuesta debe contener texto y tener hasta 250.000 caracteres.')
        if not isinstance(title, str) or len(title) > 200:
            raise ValueError('Usa un título de hasta 200 caracteres.')
        rendered = render_document(data.get('format', 'md'), title=title, content=content, rows=data.get('rows'))
        eid = uuid.uuid4().hex
        folder = self.state_dir / 'exports'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = re.sub(r'[^\w .-]', '', title, flags=re.UNICODE).strip(' .')[:70] or 'respuesta'
        name += rendered['extension']
        destination = folder / (eid + rendered['extension'])
        with destination.open('xb') as f:
            f.write(rendered['data'])
        destination.chmod(0o600)
        meta = {'id': eid, 'name': name, 'mime_type': rendered['mime_type'], 'extension': rendered['extension'], 'warnings': rendered.get('warnings', []), 'size': len(rendered['data'])}
        with (folder / (eid + '.json')).open('x', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False)
        return {**meta, 'url': '/api/exports/' + eid}

    def exported_file(self, eid):
        if not re.fullmatch(r'[a-f0-9]{32}', eid):
            raise ValueError('Exportación inválida.')
        folder = self.state_dir / 'exports'
        with (folder / (eid + '.json')).open(encoding='utf-8') as f:
            meta = json.load(f)
        if meta.get('extension') not in {'.txt', '.md', '.docx', '.xlsx', '.csv', '.pdf'}:
            raise ValueError('Formato de exportación desconocido.')
        return meta, (folder / (eid + meta['extension'])).read_bytes()

    def project_archive(self, project_id):
        ws = self.workspace(project_id, readonly=True)
        memory = io.BytesIO()
        todo, count, total, entries, names = ['.'], 0, 0, 0, set()

        def check_name(relative):
            nonlocal entries
            components = relative.split('/')
            if (len(components) > MAX_PATH_DEPTH or any(len(part) > MAX_COMPONENT_CHARS or ':' in part for part in components)):
                raise ValueError('Una ruta supera los límites de importación. Exporta una carpeta más concreta o acorta sus nombres.')
            canonical = relative.casefold()
            if canonical in names:
                raise ValueError('El proyecto contiene nombres que solo difieren en mayúsculas; el ZIP sería ambiguo al importarlo.')
            names.add(canonical)
            entries += 1
            if entries > MAX_ENTRIES:
                raise ValueError('El proyecto supera 4.000 entradas exportables. Exporta una carpeta más concreta.')

        with zipfile.ZipFile(memory, 'w', zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
            while todo:
                current = todo.pop()
                parts = ws.parts(current)
                with ws.directory(parts) as directory:
                    for name in sorted(os.listdir(directory)):
                        if not safe_component(name):
                            continue
                        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                        relative = '/'.join(parts + (name,))
                        if stat.S_ISDIR(info.st_mode):
                            if name not in SKIP_DIRS:
                                check_name(relative)
                                todo.append(relative)
                                archive.writestr(relative + '/', b'')
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        check_name(relative)
                        count += 1
                        if count > MAX_FILES:
                            raise ValueError('El proyecto supera 2.000 archivos exportables. Exporta una carpeta más concreta.')
                        raw, _ = ws._read_bytes(ws.parts(relative), MAX_DOCUMENT)
                        total += len(raw)
                        if total > MAX_EXPANDED_BYTES:
                            raise ValueError('El ZIP supera 100 MiB de contenido. Elige una carpeta más concreta.')
                        # Highly repetitive legitimate text is stored uncompressed
                        # so our own export passes the importer's anti-bomb ratio.
                        compressor = zlib.compressobj(5, zlib.DEFLATED, -15)
                        compressed = compressor.compress(raw) + compressor.flush()
                        method = zipfile.ZIP_STORED if len(raw) > max(1, len(compressed)) * MAX_RATIO else zipfile.ZIP_DEFLATED
                        archive.writestr(relative, raw, compress_type=method)
                        if memory.tell() > MAX_ARCHIVE_BYTES:
                            raise ValueError('El ZIP supera 10 MiB comprimidos. Exporta una carpeta más concreta para poder reimportarlo.')
        if not entries:
            raise ValueError('El proyecto no contiene archivos ni carpetas exportables.')
        if memory.tell() > MAX_ARCHIVE_BYTES:
            raise ValueError('El ZIP supera 10 MiB comprimidos. Exporta una carpeta más concreta para poder reimportarlo.')
        return {'name': ws.root.name + '.zip', 'count': count, 'data': memory.getvalue()}

    def start_probe(self, data):
        from agent_engine import run_agent
        name = data.get('model')
        if not isinstance(name, str) or not name or ':cloud' in name.lower():
            raise ValueError('Selecciona un modelo local instalado.')
        options = data.get('options') or {}
        if not isinstance(options, dict):
            raise ValueError('Los ajustes deben ser un objeto.')
        context = options.get('num_ctx', 4096)
        if type(context) is not int or not 2048 <= context <= 131072:
            raise ValueError('El contexto debe ser un entero entre 2.048 y 131.072.')
        with self.lock:
            if self.active_job and not self.jobs[self.active_job].done:
                raise ValueError('Espera a que termine la tarea antes de probar un modelo.')
            self.compute.guard()
            if self.active_probe:
                raise ValueError('Ya hay una prueba de modelo en curso.')
            selected = next((m for m in self.client.json('/api/tags').get('models', []) if (m.get('name') or m.get('model')) == name), None)
            if not selected:
                raise ValueError('Ese modelo no está instalado.')
            info = self.model_info(name)
            if any(m.get('remote_host') or m.get('remote_model') for m in (selected, info)):
                raise ValueError('Esta prueba solo admite modelos locales.')
            native_limit = self.context_length(info)
            context = min(context, native_limit) if native_limit else context
            pid, stop = uuid.uuid4().hex, threading.Event()
            probe = {'id': pid, 'done': False, 'phase': 'Generando una respuesta breve', 'stop': stop, 'result': None}
            self.probes[pid], self.active_probe = probe, pid

        def worker():
            deadline = threading.Timer(120, stop.set)
            deadline.daemon = True
            deadline.start()
            result = {'model': name, 'model_digest': selected.get('digest'), 'context': context,
                      'measured_at': time.time(), 'success': False, 'tools_verified': False}
            try:
                self.runtime_cache = (0, None)
                result['memory_before'] = self.runtime()
                start, first, final = time.monotonic(), None, None
                payload = {'model': name, 'messages': [{'role': 'user', 'content': 'Responde únicamente: Prueba local lista.'}], 'stream': True,
                           'options': {'num_ctx': context, 'num_predict': 64, 'temperature': .1}, 'keep_alive': '5m'}
                if 'thinking' in info.get('capabilities', []):
                    payload['think'] = False
                for chunk in self.client.stream_chat(payload, stop):
                    if (chunk.get('message') or {}).get('content') and first is None:
                        first = time.monotonic()
                    if chunk.get('done'):
                        final = chunk
                if stop.is_set():
                    raise InterruptedError('Prueba detenida o límite de 120 segundos alcanzado.')
                if not final or first is None:
                    raise ValueError('El modelo no terminó una respuesta de texto en la prueba.')
                duration = final.get('eval_duration') or 0
                result.update({'first_token_ms': round((first-start)*1000), 'speed': round((final.get('eval_count') or 0) / (duration / 1e9), 2) if duration else None,
                               'prompt_tokens': final.get('prompt_eval_count'), 'output_tokens': final.get('eval_count'), 'response_seconds': round(time.monotonic()-start, 2)})
                probe['phase'] = 'Comprobando lectura, edición y archivo real'
                with tempfile.TemporaryDirectory(prefix='ollama-studio-prueba-') as tmp:
                    project = Path(tmp) / 'proyecto'
                    project.mkdir()
                    marker = uuid.uuid4().hex[:10]
                    (project / 'referencia.txt').write_text('ORIGINAL-' + marker, encoding='utf-8')
                    ws = Workspace(project, Path(tmp) / 'estado')
                    request = {'model': name, 'mode': 'agent', 'prompt': 'Lee referencia.txt. Crea resultado.txt con exactamente el mismo contenido. Después reemplaza ORIGINAL por VERIFICADO en resultado.txt. Lee resultado.txt para comprobarlo. No escribas otros archivos.',
                               'options': {'num_ctx': context, 'num_predict': min(1024,context//2), 'temperature': .1, 'think': 'off', 'protocol': 'auto', 'max_steps': 8}}
                    test_result = run_agent(client=self.client, workspace=ws, request=request, history=[], emit=lambda e: None, stop=stop)
                    output = project / 'resultado.txt'
                    edited = any(c.get('path') == 'resultado.txt' and c.get('existed') and c.get('before_sha256') for c in ws.changes)
                    reads = test_result.get('evidence', {}).get('files_read', [])
                    verified = output.exists() and output.read_text(encoding='utf-8').strip() == 'VERIFICADO-' + marker and edited and 'referencia.txt' in reads and 'resultado.txt' in reads
                    result['tools_verified'] = verified
                    result['protocol'] = test_result.get('protocol')
                    result['task_status'] = test_result.get('status')
                    if not verified:
                        result['detail'] = str(test_result.get('text', ''))[:1600]
                    result['success'] = verified and test_result.get('status') not in {'cancelled','error','incomplete'}
                    result['message'] = 'Respuesta y tarea de archivos comprobadas en esta PC.' if result['success'] else 'La respuesta funciona, pero el modelo no completó correctamente la prueba de archivos. Prueba otro modelo o configuración.'
                self.runtime_cache = (0, None)
                result['memory_after'] = self.runtime()
                with self.lock:
                    self.config.setdefault('model_probes', {})[name] = result
                    self.save_config()
            except Exception as exc:
                result['message'] = str(exc)
                result['status'] = 'cancelled' if stop.is_set() or isinstance(exc, InterruptedError) else 'error'
                probe['error'] = str(exc)
            finally:
                deadline.cancel()
                with self.lock:
                    probe['result'], probe['done'] = result, True
                    if self.active_probe == pid:
                        self.active_probe = None

        threading.Thread(target=worker, daemon=True, name='studio-probe-' + pid[:8]).start()
        return {'id': pid, 'timeout_seconds': 120}

    def probe_snapshot(self, pid):
        probe = self.probes.get(pid)
        if not probe:
            raise ValueError('La prueba no está disponible en este servidor.')
        return {k: v for k, v in probe.items() if k != 'stop'}
