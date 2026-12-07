"""Run a short release probe with project, configuration and Ollama data of its own."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))


def get(port, method, route):
    with contextlib.closing(http.client.HTTPConnection('127.0.0.1', port, timeout=1)) as conn:
        conn.request(method, route)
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
        scratch = Path(tmp)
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
        proc = subprocess.Popen([python, '-s', '-B', str(code/'tools/release_health.py'), 'serve',
                                 str(studio_port), str(ollama_port), str(scratch/'app-data'), project],
                                cwd=scratch, env=env, start_new_session=True,
                                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        cleanup.callback(stop_child, proc)
        wait_for(proc, studio_port, '/api/health', lambda raw: json.loads(raw).get('version') == expected, cancel)
        wait_for(proc, studio_port, '/', lambda raw: b'Ollama Studio' in raw, cancel)
    return {'version':expected, 'base':True, 'engine':bool(engine), 'backend':True, 'frontend':True}


if __name__ == '__main__':
    from ollama_client import OllamaClient
    from ollama_studio import App, Server
    mode, studio_port, engine_port, data, project = sys.argv[1:]
    if mode != 'serve':
        raise SystemExit(2)
    with Server(('127.0.0.1', int(studio_port)), App(data, OllamaClient(f'http://127.0.0.1:{engine_port}'), project)) as server:
        server.serve_forever(poll_interval=.15)
