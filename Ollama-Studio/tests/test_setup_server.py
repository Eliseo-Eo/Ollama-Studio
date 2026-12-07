"""Installer auth, progress, health, and cancellation with benign fixtures."""
import contextlib
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1] / 'tools' / 'setup_server.py'
spec = importlib.util.spec_from_file_location('studio_setup_server', SOURCE)
setup_server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_server)


class SetupServerTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory(prefix='studio-setup-auth-'))
        root = Path(temporary)
        self.source = root / 'distribution'
        self.source.mkdir()
        self.parent = root / 'destino'
        self.parent.mkdir()
        self.target = self.parent / 'Ollama-Studio'
        self.server = self.enterContext(setup_server.SetupServer(root=self.source))
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.prepare = self.enterContext(mock.patch.object(setup_server, 'prepare', side_effect=self.prepare_fixture))
        self.health = self.enterContext(mock.patch.object(setup_server, 'validate_release',
                                                           return_value={'backend': True, 'engine': True}))
        self.enterContext(mock.patch.object(setup_server, 'inventory', return_value={
            'identity_kind': 'absent', 'free_bytes': 10 * 1024 ** 3, 'components': {'engine': False}}))
        self.session = None
        self.payload = {'ocr': True, 'developer_tools': False, 'engine': True,
                        'folder': str(self.parent)}

    def close_server(self):
        with self.server.lock:
            active = self.server.child
        if active is not None and active.poll() is None:
            self.server.request_cancel()
            active.wait(timeout=5)
        self.server.shutdown()
        self.thread.join(timeout=3)

    def prepare_fixture(self, source, target, *, import_from=None, cancel=None):
        self.assertIsNone(import_from)
        self.assertIs(cancel, self.server.cancel)
        self.assertEqual(source, self.source)
        self.assertEqual(target, self.target)
        target.mkdir(mode=0o700, exist_ok=True)
        (target / 'INSTALAR.sh').write_text(self.script, encoding='utf-8')
        return target

    def request(self, path, *, data=None, token=True, origin=None):
        headers = {'Content-Type': 'application/json'}
        if token and self.session:
            headers['X-Studio-Session'] = self.session
        if origin:
            headers['Origin'] = origin
        with contextlib.closing(http.client.HTTPConnection(self.server.host, timeout=2)) as client:
            client.request('GET' if data is None else 'POST', path,
                           None if data is None else json.dumps(data), headers)
            result = client.getresponse()
            return result.status, json.loads(result.read())

    def sign_in(self):
        grant = self.server.sessions.issue(self.server.origin)
        status, access = self.request('/api/session', data={'code': grant}, token=False)
        self.assertEqual(status, 200)
        self.session = access['session']
        self.assertEqual(self.request('/api/session', data={'code': grant}, token=False)[0], 401)

    def state_when(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            code, state = self.request('/api/setup')
            self.assertEqual(code, 200)
            if predicate(state):
                return state
            time.sleep(.02)
        self.fail('No se observó el estado esperado: ' + str(state))

    def test_authentication_components_progress_and_shutdown(self):
        self.script = """printf '%s\n' "$@" > selection
printf '%s\n' 'STUDIO_DOWNLOAD 410000000 1650000000'
sleep .3
printf '%s\n' 'STUDIO_DOWNLOAD 1650000000 1650000000'
"""
        self.assertEqual(self.request('/api/setup', token=False)[0], 401)
        self.assertEqual(self.request('/api/uninstall-plan', data={}, token=False)[0], 401)
        self.assertEqual(self.request('/api/uninstall', data={}, token=False)[0], 401)
        self.sign_in()
        self.assertEqual(self.request('/api/start', data=self.payload, origin='https://example.com')[0], 403)
        self.assertEqual(self.request('/api/start', data={**self.payload, 'script': '/tmp/otro.sh'})[0], 400)
        self.assertEqual(self.request('/api/start', data=self.payload)[0], 202)
        self.assertEqual(self.request('/api/close', data={})[0], 409)
        interim = self.state_when(lambda state: state.get('downloaded_bytes') == 410000000)
        self.assertAlmostEqual(interim['progress'], 24.8)
        self.assertEqual(interim['total_bytes'], 1650000000)
        state = self.state_when(lambda state: state['status'] != 'running')
        self.assertEqual(state['status'], 'done', state['log'])
        self.assertTrue(state['result']['backend'])
        self.health.assert_called_once_with(self.target, self.target, engine=True, cancel=self.server.cancel)
        self.assertEqual((self.target / 'selection').read_text().strip(), '--ocr')
        self.assertEqual(self.request('/api/close', data={})[0], 200)

    def test_cancel_terminates_a_real_child_without_validation(self):
        self.script = """printf '%s\n' 'Proceso de laboratorio listo'
exec /bin/sleep 30
"""
        self.sign_in()
        self.assertEqual(self.request('/api/start', data=self.payload)[0], 202)
        self.state_when(lambda state: 'Proceso de laboratorio listo' in state['log'])
        child = self.server.child
        self.assertIsNotNone(child)
        self.assertIsNone(child.poll())
        self.assertEqual(self.request('/api/cancel', data={})[0], 202)
        state = self.state_when(lambda state: state['status'] != 'running')
        self.assertEqual(state['status'], 'cancelled', state['log'])
        self.assertIsNotNone(child.poll())
        self.assertIsNone(self.server.child)
        self.health.assert_not_called()
