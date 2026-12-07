"""Installer browser boundaries and setup jobs, without downloading packages."""
import contextlib
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'tools' / 'setup_server.py'
spec = importlib.util.spec_from_file_location('studio_setup_server', SOURCE)
setup_server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_server)


class SetupServerTests(unittest.TestCase):
    def test_authentication_components_progress_and_shutdown(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'portable_bootstrap.sh').write_text('printf "%s\\n" "$@" > selection\n')
            (root / 'INSTALAR.sh').write_text(
                "printf '%s\\n' 'Ollama: 25% · 0.41 GB'\n"
                "sleep .2\n"
                "printf '%s\\n' 'Ollama: 100% · 1.65 GB'\n")
            with setup_server.SetupServer(root=root) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.exercise_server(server, root)
                finally:
                    server.shutdown()
                    thread.join(timeout=3)

    def exercise_server(self, server, root):
        def request(path, *, data=None, token=True, origin=None):
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['X-Setup-Token'] = server.token
            if origin:
                headers['Origin'] = origin
            with contextlib.closing(http.client.HTTPConnection(server.host, timeout=2)) as client:
                client.request('GET' if data is None else 'POST', path,
                               None if data is None else json.dumps(data), headers)
                result = client.getresponse()
                return result.status, json.loads(result.read())

        payload = {'ocr': True, 'developer_tools': False, 'engine': True}
        self.assertEqual(request('/api/setup', token=False)[0], 403)
        self.assertEqual(request('/api/start', data=payload, origin='https://example.com')[0], 403)
        self.assertEqual(request('/api/start', data={**payload, 'script': '/tmp/otro.sh'})[0], 400)
        self.assertEqual(request('/api/start', data=payload)[0], 202)
        self.assertEqual(request('/api/close', data={})[0], 409)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = request('/api/setup')[1]
            if state['status'] != 'running':
                break
            time.sleep(.03)
        self.assertEqual(state['status'], 'done')
        self.assertEqual(state['progress'], 100)
        self.assertEqual(state['downloaded_gb'], 1.65)
        self.assertEqual((root / 'selection').read_text().strip(), '--ocr')
        self.assertEqual(request('/api/close', data={})[0], 200)
