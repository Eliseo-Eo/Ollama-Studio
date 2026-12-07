"""Loopback-only browser interface for the existing installation scripts."""
from __future__ import annotations

import collections
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools'), str(ROOT)]
from setup_target import clean_storage, destination, folders, inventory, managed_storage, prepare, recognized, remove_model
MODEL_PROGRESS = re.compile(r'^pulling .+? · (\d{1,3})%$', re.I)
ARCHIVE_PROGRESS = re.compile(r'^\s*Ollama: (\d{1,3})% · ([\d.]+) GB')
ASSETS = {
    '/': ('setup.html', 'text/html; charset=utf-8'),
    '/setup.css': ('setup.css', 'text/css; charset=utf-8'),
    '/setup.js': ('setup.js', 'text/javascript; charset=utf-8'),
}


class SetupServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address=('127.0.0.1', 0), root=ROOT):
        super().__init__(address, Handler)
        self.root = root
        self.host = f'127.0.0.1:{self.server_address[1]}'
        self.origin = 'http://' + self.host
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.events = collections.deque(maxlen=120)
        self.state = {'status': 'idle', 'phase': '', 'progress': None, 'downloaded_gb': None,
                      'packages': 0, 'total_packages': None, 'download_plan': '',
                      'speed_gb_s': None, 'eta_seconds': None, 'started_at': None}

    def snapshot(self):
        with self.lock:
            return {**self.state, 'log': list(self.events)}

    def start_install(self, *, engine, ocr, developer_tools, folder=None, models=()):
        with self.lock:
            if self.state['status'] in {'running', 'closing'}:
                return False
            self.events.clear()
            self.state.update(status='running', phase='Preparando dependencias', progress=None,
                              downloaded_gb=None, packages=0, total_packages=None, download_plan='',
                              speed_gb_s=None, eta_seconds=None, started_at=time.time())
        threading.Thread(target=self.install, args=(engine, ocr, developer_tools, folder, models), daemon=True).start()
        return True

    def install(self, engine, ocr, developer_tools, folder, models):
        options = [flag for enabled, flag in ((ocr, '--ocr'), (developer_tools, '--developer-tools')) if enabled]
        try:
            target = destination(self.root, folder)
            prepare(self.root, target)
            with self.lock:
                self.state.update(target=str(target))
            self.run_stage('portable_bootstrap.sh', options, target)
            if engine:
                with self.lock:
                    self.state.update(phase='Preparando el motor Ollama', progress=None, downloaded_gb=None,
                                      packages=0, total_packages=None, download_plan='')
                self.run_stage('INSTALAR.sh', options, target)
                if models:
                    with self.lock:
                        self.state.update(phase='Descargando modelos seleccionados', progress=None, downloaded_gb=None)
                    flags = ['--models', '--no-open']
                    for model in models:
                        flags.extend(('--model', model))
                    self.run_stage('INICIAR.sh', flags, target)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            with self.lock:
                self.events.append(str(exc) if isinstance(exc, (OSError, ValueError)) else
                                   f'La preparación terminó con código {exc.returncode}. Revisa los detalles.')
                self.state.update(status='error', phase='La instalación quedó incompleta')
        else:
            with self.lock:
                self.state.update(status='done', phase='Instalación completada')
                if self.state['progress'] is not None:
                    self.state['progress'] = 100

    def run_stage(self, script, options, target):
        command = ['/bin/bash', str(target / script), *options]
        env = {**os.environ, 'TERM': 'dumb', 'NO_COLOR': '1'}
        previous = None
        with subprocess.Popen(command, cwd=target, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding='utf-8', errors='replace') as child:
            for line in child.stdout:
                value = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', line).strip()
                if not value:
                    continue
                with self.lock:
                    self.events.append(value[:700])
                    match = ARCHIVE_PROGRESS.match(value)
                    if match:
                        progress, downloaded = min(100, int(match[1])), float(match[2])
                        now = time.monotonic()
                        speed = (downloaded - previous[0]) / (now - previous[1]) if previous and now > previous[1] else 0
                        eta = (downloaded * (100 - progress) / progress / speed
                               if speed > 0 and 0 < progress < 100 else None)
                        previous = downloaded, now
                        self.state.update(phase='Descargando Ollama', progress=progress, downloaded_gb=downloaded,
                                          speed_gb_s=speed if speed > 0 else None, eta_seconds=eta)
                    elif model := MODEL_PROGRESS.match(value):
                        self.state.update(phase='Descargando una capa del modelo', progress=min(100, int(model[1])),
                                          downloaded_gb=None)
                    elif summary := re.fullmatch(r'Install:\s+(\d+) packages?', value):
                        self.state['total_packages'] = int(summary[1])
                    elif value.startswith('Total download:'):
                        self.state['download_plan'] = value.partition(':')[2].strip()
                    elif value.startswith('Linking '):
                        self.state['packages'] += 1
                    elif value.startswith('Verificando y descomprimiendo Ollama'):
                        self.state.update(phase='Verificando y descomprimiendo Ollama',
                                          progress=None, downloaded_gb=None, speed_gb_s=None, eta_seconds=None)
                    elif value.startswith('Instalando el buscador'):
                        self.state['phase'] = 'Instalando búsqueda web'
            code = child.wait()
        if code:
            raise subprocess.CalledProcessError(code, command)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, code, value, mime='application/json; charset=utf-8'):
        if not isinstance(value, bytes):
            value = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(value)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(value)

    def allowed(self, *, api=False):
        if (self.headers.get('Host') != self.server.host
                or self.headers.get('Origin') not in (None, self.server.origin)
                or self.headers.get('Sec-Fetch-Site') == 'cross-site'):
            return False
        return not api or secrets.compare_digest(
            self.headers.get('X-Setup-Token', '').encode('utf-8'), self.server.token.encode())

    def do_GET(self):
        parsed = urlsplit(self.path)
        api = parsed.path.startswith('/api/')
        if not self.allowed(api=api):
            return self.send(403, {'error': 'Abre el enlace generado por el instalador.'})
        if parsed.path == '/api/setup':
            return self.send(200, self.server.snapshot())
        values = parse_qs(parsed.query)
        value = lambda name: values.get(name, [''])[0]
        try:
            if parsed.path == '/api/folders':
                return self.send(200, folders(value('path')))
            if parsed.path == '/api/inventory':
                target = destination(self.server.root, value('folder'))
                info = inventory(target)
                from hardware_monitor import HardwareMonitor
                from portable_catalog import catalogue_for_hardware
                hardware = HardwareMonitor().sample()
                gpu = hardware.get('gpus', [])
                from portable_runtime import release_info
                try:
                    engine_bytes = release_info()['bytes']
                except ValueError:
                    engine_bytes = None
                info.update(engine_bytes=engine_bytes, engine_free_bytes=9 * 1024**3,
                            cpu=hardware.get('cpu') or {}, ram=hardware.get('ram') or {},
                            storage=managed_storage(target) if recognized(target) else {},
                            gpus=gpu, models=catalogue_for_hardware(gpu, info['installed_models']))
                return self.send(200, info)
        except (OSError, ValueError) as exc:
            return self.send(400, {'error': str(exc)})
        if self.path not in ASSETS:
            return self.send(404, {'error': 'Página no disponible.'})
        name, mime = ASSETS[self.path]
        self.send(200, (self.server.root / 'web' / name).read_bytes(), mime)

    def do_POST(self):
        if not self.allowed(api=True):
            return self.send(403, {'error': 'Sesión de instalación no autorizada.'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 8192 or self.headers.get_content_type() != 'application/json':
                raise ValueError()
            data = json.loads(self.rfile.read(size))
        except (TypeError, ValueError):
            return self.send(400, {'error': 'Solicitud inválida.'})
        if self.path == '/api/start':
            required = {'engine', 'ocr', 'developer_tools'}
            if (not isinstance(data, dict) or not required <= set(data)
                    or set(data) - required - {'folder', 'models'}
                    or any(type(data[key]) is not bool for key in required)):
                return self.send(400, {'error': 'Selección de componentes inválida.'})
            models = data.get('models', [])
            if models:
                from portable_catalog import find_model
                if (not isinstance(models, list) or not data['engine'] or len(models) > 10
                        or any(not isinstance(tag, str) or not find_model(tag) or find_model(tag)['tag'] != tag for tag in models)):
                    return self.send(400, {'error': 'Selecciona modelos reconocidos y activa el motor Ollama.'})
            if not self.server.start_install(**data):
                return self.send(409, {'error': 'El instalador ya está ocupado.'})
            return self.send(202, self.server.snapshot())
        if self.path in {'/api/maintenance', '/api/launch'}:
            try:
                if not isinstance(data, dict):
                    raise ValueError('Solicitud de administración inválida.')
                target = destination(self.server.root, data.get('folder'))
                if not recognized(target):
                    raise ValueError('Elige una copia reconocida.')
                with self.server.lock:
                    if self.server.state['status'] in {'running', 'closing'}:
                        raise ValueError('Espera a que termine la operación en curso.')
                    if self.path == '/api/launch':
                        if not all(inventory(target)['components'][name] for name in ('base', 'engine')):
                            raise ValueError('Prepara el entorno y el motor antes de iniciar Studio.')
                        with open(os.devnull, 'wb') as log:
                            subprocess.Popen(['/bin/bash', str(target/'INICIAR.sh'), '--offline', '--no-model'],
                                             cwd=target, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                             start_new_session=True)
                        return self.send(200, {'ok': True})
                    operation, value = data.get('operation'), data.get('value')
                    if operation == 'profile':
                        if value not in ('base', 'ocr', 'developer', 'extended'):
                            raise ValueError('Perfil inválido.')
                    elif operation == 'storage':
                        if value not in ('cache', 'environment_backups'):
                            raise ValueError('Recurso inválido.')
                    elif operation == 'model':
                        if not isinstance(value, str) or not 1 <= len(value) <= 180:
                            raise ValueError('Modelo inválido.')
                    else:
                        raise ValueError('Operación inválida.')
                    self.server.events.clear()
                    self.server.state.update(status='running', phase='Aplicando cambios en esta copia',
                                             progress=None, downloaded_gb=None, packages=0,
                                             total_packages=None, download_plan='', target=str(target))
                def maintain():
                    try:
                        if operation == 'profile':
                            self.server.run_stage('portable_bootstrap.sh', ['--profile', value], target)
                        elif operation == 'storage':
                            released = clean_storage(target, value)
                            with self.server.lock:
                                self.server.events.append(f'Espacio recuperado medido: {released} bytes.')
                        else:
                            remove_model(target, value)
                    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                        with self.server.lock:
                            self.server.events.append(str(exc))
                            self.server.state.update(status='error', phase='No se pudo completar la operación')
                    else:
                        with self.server.lock:
                            self.server.state.update(status='done', phase='Administración completada')
                threading.Thread(target=maintain, daemon=True).start()
                return self.send(202, self.server.snapshot())
            except (ValueError, OSError) as exc:
                return self.send(400, {'error': str(exc)})
        if self.path in {'/api/uninstall-plan', '/api/uninstall'}:
            try:
                if not isinstance(data, dict) or type(data.get('keep')) is not bool:
                    raise ValueError('Selecciona el alcance de desinstalación.')
                target = destination(self.server.root, data.get('folder'))
                mode = '--keep-projects' if data['keep'] else '--all'
                if not recognized(target):
                    raise ValueError('No se encontró una copia reconocida de Ollama Studio.')
                with self.server.lock:
                    if self.server.state['status'] in {'running', 'closing'}:
                        raise ValueError('Espera a que termine la preparación.')
                    if self.path == '/api/uninstall':
                        if data.get('confirmation') != str(target):
                            raise ValueError('Confirma la ruta exacta de la copia.')
                        self.server.state.update(status='running', phase='Desinstalando la copia seleccionada',
                                                 progress=None, downloaded_gb=None)
                if self.path == '/api/uninstall-plan':
                    plan = subprocess.run(['/bin/bash', str(target/'DESINSTALAR.sh'), '--preview', mode],
                                          cwd=target, capture_output=True, text=True, timeout=30)
                    if plan.returncode:
                        raise ValueError(plan.stderr.strip() or plan.stdout.strip() or 'La copia no pasó la verificación.')
                    return self.send(200, {'plan': plan.stdout, 'target': str(target)})
                def remove():
                    try:
                        self.server.run_stage('DESINSTALAR.sh', [mode, '--yes', '--confirm-root', str(target)], target)
                    except (OSError, subprocess.CalledProcessError):
                        with self.server.lock:
                            self.server.state.update(status='error', phase='La desinstalación se interrumpió')
                    else:
                        with self.server.lock:
                            self.server.state.update(status='done', phase='Desinstalación completada')
                threading.Thread(target=remove, daemon=True).start()
                return self.send(202, self.server.snapshot())
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                return self.send(400, {'error': str(exc)})
        if self.path == '/api/close' and data == {}:
            with self.server.lock:
                if self.server.state['status'] == 'running':
                    return self.send(409, {'error': 'Espera a que termine la instalación.'})
                self.server.state['status'] = 'closing'
            self.send(200, {'ok': True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self.send(404, {'error': 'Acción no disponible.'})


def main():
    if os.geteuid() == 0:
        raise SystemExit('Abre el instalador con tu usuario normal.')
    with SetupServer() as server:
        url = f'{server.origin}/#{server.token}'
        print(f'Instalador de Ollama Studio\n{url}', flush=True)
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            # Leave a transaction running to completion, including when the browser is closed.
            while server.snapshot()['status'] == 'running':
                threading.Event().wait(.25)


if __name__ == '__main__':
    main()
