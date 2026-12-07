"""Run a short release probe with project, configuration and Ollama data of its own."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import stat
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))


def get(port, method, route, *, data=None, session=None):
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=1)) as conn:
        headers = {}
        if data is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(data).encode()
        if session is not None:
            headers['X-Studio-Session'] = session
        conn.request(method, route, data, headers)
        response = conn.getresponse()
        return response.status, response.read(1024 * 1024)


def wait_for(child, port, route, predicate, cancel):
    from portable_runtime import process_listens
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if cancel.is_set():
            raise InterruptedError('Comprobación detenida.')
        if child.poll() is not None:
            raise ValueError('El componente de la comprobación se detuvo antes de responder.')
        if process_listens(child.pid, port):
            try:
                status, body = get(port, 'GET', route)
                if status == 200 and predicate(body):
                    return
            except (OSError, ValueError, http.client.HTTPException):
                pass
        cancel.wait(.1)
    raise ValueError('El componente no respondió a la prueba de salud en 25 segundos.')


def stop_child(p):
    if p.poll() is None:
        os.killpg(p.pid, signal.SIGTERM)
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=3)


def sampled_json(path, limit):
    from installation_identity import directory
    with directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as source:
            meta = os.fstat(source.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid():
                raise ValueError('El muestreo encontró un registro que no pertenece a la copia.')
            if meta.st_size > limit:
                return None
            raw = source.read(limit + 1)
            if len(raw) > limit:
                return None
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError('El esquema de un registro de estudio no es válido.')
    return result


def sample_state(paths, scratch, project, cancel):
    """Copy a bounded sample and remap every saved project to a scratch-only path."""
    data = paths['data']
    app = scratch/'app-data'
    app.mkdir(mode=0o700)
    conversations = app/'conversations'
    conversations.mkdir(mode=0o700)
    project_count = 0
    try:
        config = sampled_json(data/'config.json', 4 * 1024 * 1024)
    except FileNotFoundError:
        config = None
    if config is not None:
        items = config.get('projects', [])
        if not isinstance(items, list) or len(items) > 500:
            raise ValueError('El esquema de proyectos no es compatible con el muestreo.')
        for item in items:
            if not isinstance(item, dict) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', str(item.get('id', ''))):
                raise ValueError('Un proyecto guardado no tiene una identidad compatible.')
            remapped = project/item['id']
            remapped.mkdir(mode=0o700)
            (remapped/'verificacion.txt').write_text('Proyecto aislado de comprobación.\n')
            item['path'] = str(remapped)
            project_count += 1
        (app/'config.json').write_text(json.dumps(config, ensure_ascii=False))
    ids = []
    history = data/'conversations'
    if history.is_dir() and not history.is_symlink():
        with os.scandir(history) as entries:
            recent = sorted((entry for entry in entries if re.fullmatch(r'[A-Za-z0-9_-]{1,64}\.json', entry.name)),
                            key=lambda entry: entry.stat(follow_symlinks=False).st_mtime_ns, reverse=True)[:8]
        for entry in recent:
            if cancel.is_set():
                raise InterruptedError('Comprobación detenida.')
            value = sampled_json(Path(entry.path), 2 * 1024 * 1024)
            if value is not None:
                if value.get('id') != Path(entry.name).stem or not isinstance(value.get('messages'), list):
                    raise ValueError('El esquema de una conversación guardada no es compatible.')
                (conversations/entry.name).write_text(json.dumps(value, ensure_ascii=False))
                ids.append(value['id'])
    return ids, project_count


def verify_private_api(port, *, history_ids, project_count):
    from local_session import LOGIN_PATH, REVOKE_PATH, local_launch_url
    if get(port, 'GET', '/api/bootstrap')[0] != 401:
        raise ValueError('La comprobación detectó lecturas de Studio sin autenticar.')
    code = local_launch_url(port).split('=', 1)[1]
    status, body = get(port, 'POST', LOGIN_PATH, data={'code': code})
    if status != 200:
        raise ValueError('Studio no autenticó la sesión local de comprobación.')
    session = json.loads(body)['session']
    status, body = get(port, 'GET', '/api/bootstrap', session=session)
    settings = json.loads(body)
    if status != 200 or len(settings.get('projects', [])) < project_count or not isinstance(settings.get('preferences'), dict):
        raise ValueError('La generación no cargó las preferencias o los proyectos representativos.')
    for identifier in history_ids:
        status, body = get(port, 'GET', '/api/conversations/' + identifier, session=session)
        if status != 200 or json.loads(body).get('id') != identifier:
            raise ValueError('La generación no pudo abrir el historial representativo.')
    if (get(port, 'POST', REVOKE_PATH, data={}, session=session)[0] != 200
            or get(port, 'GET', '/api/preferences', session=session)[0] != 401):
        raise ValueError('Studio no revocó el acceso de la sesión de comprobación.')

def validate_release(code, root, *, engine, cancel):
    from portable_runtime import child_environment, choose_port, installed_ollama, layout, OLLAMA_VERSION
    code, root = Path(code), Path(root)
    paths = layout(root, create=False)
    expected = (code/'VERSION').read_text().strip()
    dirs = ('tmp', 'projects')
    for key in dirs:
        paths[key].mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix='validacion-', dir=paths['tmp']) as tmp, \
            tempfile.TemporaryDirectory(prefix='studio-verificacion-', dir=paths['projects']) as project, \
            contextlib.ExitStack() as cleanup:
        scratch, probe_project = Path(tmp), Path(project)
        history_ids, project_count = sample_state(paths, scratch, probe_project, cancel)
        env = child_environment(paths, 11435)
        private = {'HOME':'home','XDG_CONFIG_HOME':'config','XDG_DATA_HOME':'data','XDG_STATE_HOME':'state',
                   'XDG_CACHE_HOME':'cache','XDG_RUNTIME_DIR':'runtime','CUDA_CACHE_PATH':'cuda',
                   'TMPDIR':'tmp','TMP':'tmp','TEMP':'tmp','OLLAMA_MODELS':'models'}
        for key, subdir in private.items():
            dest = scratch/subdir
            dest.mkdir(mode=0o700, exist_ok=True)
            env[key] = str(dest)
        env.pop('STUDIO_USER_HOME', None)
        python = str(paths['python'])
        subprocess.run(['/bin/bash', str(root/'portable_bootstrap.sh'), '--offline'],
                       cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       timeout=25, check=True)
        ollama_port = choose_port(24000)
        studio_port = choose_port(24020)
        env.update(OLLAMA_HOST=f'127.0.0.1:{ollama_port}', OLLAMA_NO_CLOUD='1',
                   STUDIO_PORTABLE_OLLAMA=f'http://127.0.0.1:{ollama_port}')
        log = cleanup.enter_context((scratch/'probe.log').open('wb'))
        if engine:
            if not installed_ollama(paths):
                raise ValueError('El motor privado no pasó su comprobación de integridad.')
            proc = subprocess.Popen([str(paths['binary']),'serve'], cwd=scratch, env=env, start_new_session=True,
                                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            cleanup.callback(stop_child, proc)
            wait_for(proc, ollama_port, '/api/version',
                     lambda raw: json.loads(raw).get('version') == OLLAMA_VERSION.removeprefix('v'), cancel)
        proc = subprocess.Popen([python, '-s', '-B', str(CODE/'tools/release_health.py'), 'serve',
                                 str(code), str(studio_port), str(ollama_port), str(scratch/'app-data'),
                                 '' if project_count else project],
                                cwd=scratch, env=env, start_new_session=True,
                                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        cleanup.callback(stop_child, proc)
        wait_for(proc, studio_port, '/api/health', lambda raw: json.loads(raw).get('version') == expected, cancel)
        wait_for(proc, studio_port, '/', lambda raw: b'Ollama Studio' in raw, cancel)
        verify_private_api(studio_port, history_ids=history_ids, project_count=project_count)
    return {'version':expected, 'base':True, 'engine':bool(engine), 'backend':True, 'frontend':True,
            'sampled_conversations': len(history_ids), 'sampled_projects': project_count,
            'private_session': True}


if __name__ == '__main__':
    mode, code, studio_port, engine_port, data, project = sys.argv[1:]
    if mode != 'serve':
        raise SystemExit(2)
    sys.path.insert(0, code)
    from ollama_client import OllamaClient
    from ollama_studio import App, Server
    with Server(('127.0.0.1', int(studio_port)), App(data, OllamaClient(f'http://127.0.0.1:{engine_port}'), project or None)) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        with server.sessions.local_access(origin):
            server.serve_forever(poll_interval=.15)
