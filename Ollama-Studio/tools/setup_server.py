"""Loopback-only browser interface for the existing installation scripts."""
from __future__ import annotations

import collections
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import re
import signal
import subprocess
import sys
import threading
import time
import webbrowser
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools'), str(ROOT)]
from local_session import HEADER, LOGIN_PATH, REVOKE_PATH, SessionStore, local_origin, read_login_code, request_length, setup_lease
from installation_identity import classify, read_installation
from private_logs import open_log
from portable_uninstall import UninstallPlans
from release_activation import active_code, installation_root, release_label
from tools.storage_backup import export_backup, restore_backup
from release_health import get, stop_child, validate_release
from setup_target import CLEANABLE, clean_storage, destination, folders, inventory, managed_storage, prepare, remove_model, unload_model
from update_release import apply_package, inspect_package, recover_pending, rollback
MODEL_PROGRESS = re.compile(r'^pulling .+? · (\d{1,3})%$', re.I)
ASSETS = {
    '/': ('setup.html', 'text/html; charset=utf-8'),
    '/setup.css': ('setup.css', 'text/css; charset=utf-8'),
    '/setup.js': ('setup.js', 'text/javascript; charset=utf-8'),
    '/session.js': ('session.js', 'text/javascript; charset=utf-8'),
}


class SetupServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address=('127.0.0.1', 0), root=ROOT, *, assets=None):
        super().__init__(address, Handler)
        self.root = Path(root).resolve()
        self.code = Path(assets).resolve() if assets is not None else self.root
        self.assets = {rl: ((self.code/'web'/name).read_bytes(), mime) for rl, (name, mime) in ASSETS.items()
                       if (self.code/'web'/name).is_file()}
        self.child = None
        self.cancel = threading.Event()
        self.plans = UninstallPlans()
        self.plan_owner = {}
        self.host = f'127.0.0.1:{self.server_address[1]}'
        self.origin = 'http://' + self.host
        self.sessions = SessionStore()
        self.lock = threading.Lock()
        self.events = collections.deque(maxlen=120)
        self.state = {'status': 'idle', 'phase': '', 'progress': None, 'downloaded_gb': None,
                      'packages': 0, 'total_packages': None, 'download_plan': '',
                      'speed_gb_s': None, 'eta_seconds': None, 'started_at': None}

    def snapshot(self):
        with self.lock:
            return {**self.state, 'log': list(self.events)}

    def open_browser(self, url):
        original_home = os.environ.get('STUDIO_USER_HOME')
        desktop_runtime = os.environ.get('STUDIO_DESKTOP_RUNTIME')
        if original_home and desktop_runtime and Path('/usr/bin/xdg-open').is_file():
            env = dict(os.environ, HOME=original_home, XDG_RUNTIME_DIR=desktop_runtime)
            for name in ('XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_DATA_HOME','XDG_STATE_HOME','BROWSER'):
                env.pop(name, None)
            subprocess.Popen(['/usr/bin/xdg-open', url], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True
        return webbrowser.open(url)

    def start(self, operation, target, phase, function, *, cancellable=True):
        with self.lock:
            if self.state['status'] in {'running', 'closing'} or self.state.get('server_closing'):
                raise ValueError('Espera a que termine la operación en curso.')
            self.events.clear()
            self.cancel = threading.Event()
            self.state = {'status':'running', 'operation':operation, 'phase':phase, 'progress':None,
                          'downloaded_gb':None, 'packages':0, 'total_packages':None, 'download_plan':'',
                          'speed_gb_s':None, 'eta_seconds':None, 'started_at':time.time(), 'target':str(target),
                          'cancellable':cancellable}
        threading.Thread(target=self.perform, args=(function,), daemon=True).start()

    def report(self, phase):
        with self.lock:
            self.state.update(phase=phase, progress=None, downloaded_bytes=None, total_bytes=None, downloaded_gb=None,
                              speed_gb_s=None, eta_seconds=None)

    def perform(self, function):
        try:
            result, message = function()
        except InterruptedError as exc:
            with self.lock:
                self.events.append(str(exc))
                self.state.update(status='cancelled', phase='Operación cancelada. Puedes reintentar.', cancellable=False)
        except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            with self.lock:
                details = str(exc) if isinstance(exc, (ValueError, OSError)) else (
                    f'Una comprobación o proceso terminó con código {exc.returncode}.' if
                    isinstance(exc, subprocess.CalledProcessError) else 'El componente no respondió a tiempo.')
                self.events.append(details[:700])
                self.state.update(status='error', phase='No se completó la operación. Revisa el registro para reintentar.',
                                  cancellable=False)
        else:
            self_removed = result.get('root_absent') and self.root == Path(self.state['target'])
            with self.lock:
                complete = result.get('complete', True)
                self.state.update(status='done' if complete else 'error', phase=message, result=result, cancellable=False,
                                  server_closing=bool(self_removed))
            if self_removed:
                # Wait briefly for the browser to collect the receipt, even if it is already closed.
                closer = threading.Timer(6, self.shutdown)
                closer.daemon = True
                closer.start()

    def request_cancel(self):
        with self.lock:
            if self.state['status'] != 'running' or not self.state.get('cancellable'):
                raise ValueError('Esta fase no se puede cancelar.')
            self.cancel.set()
            self.state.update(phase='Cancelando. Espera al cierre de procesos propios.', cancellable=False)
            child = self.child
        if child is not None:
            self.signal_stage(child, signal.SIGTERM)
            closer = threading.Timer(7, self.signal_stage, args=(child, signal.SIGKILL))
            closer.daemon = True
            closer.start()

    def signal_stage(self, child, signum):
        with self.lock:
            if self.child is child and child.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, signum)

    def install(self, target, *, engine, ocr, developer_tools, models=(), import_from=None):
        prepare(self.code, target, import_from=import_from, cancel=self.cancel)
        options = [flag for enabled, flag in ((ocr, '--ocr'), (developer_tools, '--developer-tools')) if enabled]
        self.report('Verificando requisitos y preparando dependencias')
        if engine:
            self.run_stage('INSTALAR.sh', options, target)
        else:
            self.run_stage('portable_bootstrap.sh', options, target)
        if models:
            self.report('Descargando modelos seleccionados')
            flags = ['--models', '--no-open']
            for model in models:
                flags.extend(('--model', model))
            self.run_stage('INICIAR.sh', flags, target)
        self.report('Verificando el entorno, el backend y la interfaz')
        result = validate_release(active_code(target), target, engine=engine, cancel=self.cancel)
        return result, 'Instalación verificada.'

    def launch(self, target):
        from local_session import local_launch_url
        from portable_runtime import choose_port, child_environment, layout, owned_instance
        paths = layout(target, create=False)
        info = inventory(target)
        if not (info['components']['base'] and info['components']['engine']):
            raise ValueError('Prepara y verifica el entorno y el motor antes de abrir Studio.')
        state = owned_instance(paths)
        if state is None:
            port = choose_port(8765)
            env = child_environment(paths, port)
            self.report('Iniciando y verificando el servicio privado')
            with open_log(paths['logs']/'launch.log') as log:
                child = subprocess.Popen(['/bin/bash', str(target/'INICIAR.sh'), '--offline', '--no-model', '--no-open',
                                          '--port', str(port)], cwd=target, env=env, stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 55
            while time.monotonic() < deadline and child.poll() is None:
                state = owned_instance(paths)
                if state and state.get('ui_url'):
                    break
                time.sleep(.1)
            else:
                stop_child(child)
                raise ValueError('No se verificó el arranque. Revisa launch.log dentro de la instalación.')
        if not state or not state.get('ui_url'):
            raise ValueError('Studio todavía está iniciando. Inténtalo de nuevo.')
        port = urlsplit(state['ui_url']).port
        status, raw = get(port, 'GET', '/api/health')
        if status != 200 or json.loads(raw).get('version') != inventory(target)['version']:
            raise ValueError('La versión que respondió no es la de esta instalación.')
        result = {'backend':True}
        try:
            result['browser_requested'] = bool(self.open_browser(local_launch_url(port)))
        except (OSError, ValueError):
            result['browser_requested'] = False
        message = 'Studio está listo.' if result['browser_requested'] else (
            'Studio está listo. Abre su lanzador para iniciar sesión en el navegador.')
        return result, message

    def run_stage(self, script, options, target):
        command = ['/bin/bash', str(target / script), *options]
        env = {**os.environ, 'TERM':'dumb', 'NO_COLOR':'1', 'STUDIO_SETUP_PROGRESS':'1'}
        previous = None
        with self.lock:
            if self.cancel.is_set():
                raise InterruptedError('Operación cancelada antes de iniciar el proceso.')
            child = subprocess.Popen(command, cwd=target, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     start_new_session=True, encoding='utf-8', errors='replace')
            self.child = child
        try:
            with child:
                for line in child.stdout:
                    value = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', line).strip()
                    if not value:
                        continue
                    with self.lock:
                        if self.cancel.is_set():
                            continue
                        if exact := re.fullmatch(r'STUDIO_DOWNLOAD (\d+) (\d+)', value):
                            downloaded, total = map(int, exact.groups())
                            now = time.monotonic()
                            speed = (downloaded - previous[0]) / (now - previous[1]) if previous and now > previous[1] else 0
                            eta = (total - downloaded) / speed if speed > 0 else None
                            previous = downloaded, now
                            self.state.update(phase='Descargando Ollama', progress=round(100*downloaded/total,1),
                                              downloaded_bytes=downloaded, total_bytes=total, downloaded_gb=downloaded/1e9,
                                              speed_gb_s=speed/1e9 if speed > 0 else None, eta_seconds=eta)
                            continue
                        self.events.append(value[:700])
                        if model := MODEL_PROGRESS.match(value):
                            self.state.update(phase='Descargando una capa del modelo', progress=min(100, int(model[1])),
                                              downloaded_gb=None, downloaded_bytes=None, total_bytes=None)
                        elif summary := re.fullmatch(r'Install:\s+(\d+) packages?', value):
                            self.state['total_packages'] = int(summary[1])
                        elif value.startswith('Total download:'):
                            self.state['download_plan'] = value.partition(':')[2].strip()
                        elif value.startswith('Linking '):
                            self.state['packages'] += 1
                        elif value.startswith('Verificando y descomprimiendo Ollama'):
                            self.state.update(phase='Verificando y descomprimiendo Ollama', progress=None,
                                              downloaded_bytes=None, total_bytes=None, speed_gb_s=None, eta_seconds=None)
                code = child.wait()
        finally:
            with self.lock:
                self.child = None
        if self.cancel.is_set():
            raise InterruptedError('Los procesos de preparación terminaron. Puedes reintentar componentes incompletos.')
        if code:
            raise subprocess.CalledProcessError(code, command)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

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

    def request_origin(self, *, public_navigation=False):
        return local_origin(self.headers, {self.server.host}, public_navigation=public_navigation)

    def session_for(self, origin):
        values = self.headers.get_all(HEADER, [])
        return self.server.sessions.authorize(values[0], origin) if len(values) == 1 else None

    def do_OPTIONS(self):
        self.close_connection = True
        return self.send(403, {'error': 'El instalador no admite acceso desde otra página.'})

    def do_GET(self):
        parsed = urlsplit(self.path)
        origin = self.request_origin(public_navigation=parsed.path == '/')
        if not origin:
            return self.send(403, {'error': 'Abre el instalador desde su lanzador local.'})
        if parsed.path.startswith('/api/') and not self.session_for(origin):
            return self.send(401, {'error': 'Vuelve a abrir el instalador desde su lanzador.'})
        if parsed.path == LOGIN_PATH:
            return self.send(200, {'ok': True})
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
                            swap=hardware.get('swap') or {}, release_version=release_label(self.server.code),
                            platform={'system': sys.platform, 'architecture': os.uname().machine},
                            gpus=gpu, models=catalogue_for_hardware(gpu, info['installed_models']))
                return self.send(200, info)
        except (OSError, ValueError) as exc:
            return self.send(400, {'error': str(exc)})
        asset = self.server.assets.get(parsed.path)
        if not asset:
            return self.send(404, {'error': 'Página no disponible.'})
        body, mime = asset
        self.send(200, body, mime)

    def do_POST(self):
        origin = self.request_origin()
        if not origin:
            self.close_connection = True
            return self.send(403, {'error': 'Abre el instalador desde su lanzador local.'})
        message = 'Vuelve a abrir el instalador desde su lanzador.'
        if self.path == LOGIN_PATH:
            try:
                code = read_login_code(self)
            except (ValueError, OSError):
                self.close_connection = True
                return self.send(400, {'error': 'Solicitud de acceso inválida.'})
            session = self.server.sessions.exchange(code, origin)
            return self.send(200, {'session': session}) if session else self.send(401, {'error': message})
        session = self.session_for(origin)
        if not session:
            self.close_connection = True
            return self.send(401, {'error': message})
        if self.path == REVOKE_PATH:
            self.server.sessions.revoke(session)
            self.close_connection = True
            return self.send(200, {'ok': True})
        try:
            size = request_length(self.headers)
            if not 0 < size <= 8192 or self.headers.get_content_type() != 'application/json':
                raise ValueError()
            data = json.loads(self.rfile.read(size))
        except (TypeError, ValueError):
            self.close_connection = True
            return self.send(400, {'error': 'Solicitud inválida.'})
        try:
            return self.perform_request(data, session)
        except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            return self.send(400, {'error': str(exc)})

    def perform_request(self, data, session):
        if not isinstance(data, dict):
            raise ValueError('Envía un objeto JSON válido.')
        if self.path == '/api/cancel' and data == {}:
            self.server.request_cancel()
            return self.send(202, self.server.snapshot())
        if self.path == '/api/update-plan':
            root = destination(self.server.root, data['folder']) if 'folder' in data else None
            return self.send(200, inspect_package(data.get('package'), root=root))
        if self.path == '/api/close' and data == {}:
            with self.server.lock:
                if self.server.state['status'] == 'running':
                    return self.send(409, {'error': 'Espera a que termine la operación.'})
                self.server.state['status'] = 'closing'
            self.send(200, {'ok': True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path not in {'/api/start','/api/launch','/api/maintenance','/api/uninstall-plan','/api/uninstall'}:
            return self.send(404, {'error': 'Acción no disponible.'})
        server = self.server
        target = destination(server.root, data.get('folder'))
        if self.path == '/api/start':
            required = {'engine','ocr','developer_tools'}
            if (not required <= set(data) or set(data)-required-{'folder','models','import_from'}
                    or any(type(data[k]) is not bool for k in required)):
                raise ValueError('Selección de componentes inválida.')
            config = {k:data[k] for k in required}
            models = data.get('models', [])
            if not isinstance(models, list) or len(models) > 14 or any(not isinstance(tag, str) for tag in models):
                raise ValueError('Selección de modelos inválida.')
            from portable_catalog import find_model
            if models and (not config['engine'] or any(find_model(tag) is None for tag in models)):
                raise ValueError('Selecciona el motor y modelos admitidos del catálogo.')
            info = inventory(target)
            if info['identity_kind'] not in {'absent','dedicated','adopted'}:
                raise ValueError('La carpeta no es una instalación registrada. Elige un destino nuevo.')
            minimum = (9 * 1024**3 if config['engine'] and not info['components']['engine'] else 2 * 1024**3)
            if info['free_bytes'] < minimum:
                raise ValueError('El volumen carece del espacio estimado. Libera espacio o elige otro volumen.')
            server.start('install', target, 'Preparando la instalación', lambda: server.install(target, **config, models=models, import_from=data.get('import_from')))
            return self.send(202, server.snapshot())
        if target == server.root and classify(target) not in {'dedicated','adopted'}:
            raise ValueError('La distribución no se puede administrar como si fuera una instalación.')
        read_installation(target)
        if self.path == '/api/launch':
            server.start('launch', target, 'Comprobando la instalación', lambda: server.launch(target), cancellable=False)
        elif self.path == '/api/maintenance':
            operation, value = data.get('operation'), data.get('value')
            if not isinstance(operation, str) or operation not in {'profile','storage','scan','model','model-unload','verify','repair','update','rollback','recover','backup-export','backup-restore','diagnostic'}:
                raise ValueError('Operación inválida.')
            if operation == 'profile' and (not isinstance(value, str) or value not in {'base','ocr','developer','extended'}):
                raise ValueError('Perfil inválido.')
            if operation == 'storage' and (not isinstance(value, str) or value not in {*CLEANABLE,'environment_backups','old_generations'}):
                raise ValueError('Recurso no administrado.')
            if operation in {'model','model-unload'} and (not isinstance(value, str) or not 1 <= len(value) <= 180):
                raise ValueError('Modelo inválido.')
            def maintenance():
                target_info = inventory(target)
                engine = target_info['components']['engine']
                def verify(code, root):
                    return validate_release(code, root, engine=engine, cancel=server.cancel)
                if operation == 'backup-export':
                    result = export_backup(target, data.get('backup'), data.get('categories'), cancel=server.cancel)
                    return result, 'Respaldo exportado y verificado.'
                if operation == 'backup-restore':
                    result = restore_backup(target, data.get('backup'), value, data.get('sha256'), cancel=server.cancel)
                    return result, 'Categoría restaurada y verificada.'
                if operation == 'recover':
                    result = recover_pending(target)
                    return result, {'none':'No hay una preparación pendiente.',
                                    'discarded':'Se retiró una generación incompleta.',
                                    'committed':'La generación publicada se conservó.'}[result['status']]
                if operation == 'scan':
                    return {'storage':managed_storage(target, server.cancel)}, 'Inventario de almacenamiento listo.'
                if operation == 'profile':
                    server.run_stage('portable_bootstrap.sh', ['--profile',value], target)
                    result = verify(active_code(target), target)
                elif operation == 'storage':
                    result = {'volume_change_bytes':clean_storage(target, value)}
                elif operation == 'model':
                    remove_model(target, value)
                    result = {'model':value}
                elif operation == 'model-unload':
                    unload_model(target, value, server.cancel)
                    result = {'unloaded':value}
                elif operation == 'repair':
                    server.run_stage('INSTALAR.sh' if engine else 'portable_bootstrap.sh', ['--repair'], target)
                    result = verify(active_code(target), target)
                elif operation == 'update':
                    result = apply_package(target, data.get('package'), data.get('sha256'),
                                           verify=verify, report=server.report, cancel=server.cancel)
                elif operation == 'rollback':
                    result = rollback(target, verify=verify, report=server.report, cancel=server.cancel)
                elif operation == 'diagnostic':
                    result = {'diagnostic':{k:target_info[k] for k in ('version','identity_kind','generation','components','free_bytes')}}
                else:
                    result = verify(active_code(target), target)
                return result, 'Operación de mantenimiento comprobada.'
            server.start(operation, target, 'Preparando el mantenimiento', maintenance,
                         cancellable=operation not in {'storage','model','diagnostic','recover'})
        else:
            keep = data.get('keep')
            if type(keep) is not bool:
                raise ValueError('Selecciona el alcance de desinstalación.')
            if self.path == '/api/uninstall-plan':
                with server.lock:
                    if server.state['status'] in {'running','closing'}:
                        raise ValueError('Espera a que termine la operación en curso.')
                    plan = server.plans.issue(target, keep_projects=keep)
                    server.plan_owner = {plan['operation_id']: session}
                return self.send(200, plan)
            operation_id = data.get('operation_id')
            if not isinstance(operation_id, str) or not server.plan_owner.get(operation_id) == session:
                raise ValueError('Revisa otra vez la vista previa desde esta sesión.')
            def uninstall():
                result = server.plans.consume(operation_id, target, data.get('confirmation'), keep_projects=keep)
                if not result.get('complete', False):
                    return result, 'Eliminación incompleta. Revisa los procesos y el alcance del recibo.'
                if result.get('root_absent'):
                    return result, ('Raíz eliminada. Este instalador se cerrará.' if target == server.root
                                    else 'Raíz y servicios de la instalación eliminados.')
                return result, 'Eliminación parcial. Se conservaron el código y los proyectos.'
            server.start('uninstall', target, 'Verificando identidad y cerrando procesos propios', uninstall, cancellable=False)
        return self.send(202, server.snapshot())


def main():
    if os.geteuid() == 0:
        raise SystemExit('Abre el instalador con tu usuario normal.')
    root = installation_root(ROOT)
    dedicated = classify(root) in {'dedicated', 'adopted'}
    selected = active_code(root) if dedicated else root
    if dedicated and ROOT == root and selected != ROOT:
        # The wrapper preserves the private temporary directory across this exec.
        from installation_identity import _read_document, _verify_distribution, directory
        with directory(selected) as fd:
            manifest, _ = _read_document(fd, 'RELEASE.json')
        _verify_distribution(selected, manifest)
        os.execv(sys.executable, [sys.executable, '-I', '-B', str(selected/'tools/setup_server.py')])
    if root != ROOT and (not dedicated or selected != ROOT):
        raise SystemExit('Abre Mantenimiento desde la generación activa de Studio.')
    def interrupt(_signal, _frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, interrupt)
    try:
        with setup_lease(root), SetupServer(root=root, assets=ROOT) as server:
            print(f'Instalador de Ollama Studio\n{server.origin}', flush=True)
            try:
                with server.sessions.local_access(server.origin):
                    threading.Thread(target=lambda: server.open_browser(server.sessions.launch_url(server.origin)), daemon=True).start()
                    server.serve_forever()
            except KeyboardInterrupt:
                with contextlib.suppress(ValueError):
                    server.request_cancel()
                while server.snapshot()['status'] == 'running':
                    threading.Event().wait(.25)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
