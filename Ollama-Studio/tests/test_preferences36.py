import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from ollama_studio import App, ROOT, Server, user_home
from studio_preferences import validate_preferences


class OfflineClient:
    base_url = 'http://127.0.0.1:11435'


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio-prefs-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'work'
        self.project.mkdir()
        self.app = App(self.root / 'state', OfflineClient(), self.project)
        self.app.test_capability = False

    def test_portable_preferences_survive_app_restart_without_browser_storage(self):
        expected = {'theme': 'light', 'fontSize': 'large', 'profile': 'balanced',
                    'favoriteModels': ['qwen-test:3b'], 'model': 'qwen-test:3b',
                    'options': {'num_ctx': 8192, 'temperature': .35, 'think': 'off'},
                    'research': {'kind': 'general', 'count': 7, 'period': 'any',
                                 'timezone': 'America/Mexico_City', 'export_formats': ['pdf']}}
        self.app.update_preferences(expected)
        reopened = App(self.root / 'state', OfflineClient(), self.project)
        reopened.test_capability = False
        self.assertEqual(reopened.bootstrap()['preferences'], expected)
        self.assertEqual(json.loads(self.app.config_path.read_text())['preferences'], expected)

    def test_invalid_preferences_do_not_replace_valid_saved_state(self):
        self.app.update_preferences({'theme': 'light'})
        for payload in [{'options': {'num_ctx': True}}, {'theme': []},
                        {'options': {'temperature': float('nan')}},
                        {'research': {'timezone': '../../etc/passwd'}},
                        {'favoriteModels': ['bad\x00name']}]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.update_preferences(payload)
        self.assertEqual(self.app.preferences(), {'theme': 'light'})

    def test_client_cannot_forge_model_probe_receipts_or_arbitrary_config(self):
        cleaned = validate_preferences({'theme': 'dark', 'probeResults': {'m': {'success': True}},
                                        'projects': ['/etc'], 'state_path': '/tmp/elsewhere'})
        self.assertEqual(cleaned, {'theme': 'dark'})

    def test_preferences_http_requires_token_and_writes_real_private_config(self):
        server = Server(('127.0.0.1', 0), self.app)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        thread.start()
        try:
            origin = 'http://127.0.0.1:' + str(server.server_address[1])
            access = server.sessions.exchange(server.sessions.issue(origin), origin)
            for valid, expected_code in [(False, 401), (True, 200)]:
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                headers = {'Content-Type': 'application/json'}
                if valid:
                    headers['X-Studio-Session'] = access
                conn.request('POST', '/api/preferences', json.dumps({'theme': 'light'}), headers)
                result = conn.getresponse()
                result.read()
                self.assertEqual(result.status, expected_code)
                conn.close()
            self.assertEqual(self.app.preferences()['theme'], 'light')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_private_home_does_not_hide_explicit_user_folder_shortcut(self):
        with mock.patch.dict(os.environ, {'STUDIO_PORTABLE_ROOT': str(ROOT), 'STUDIO_USER_HOME': str(self.root)}):
            self.assertEqual(user_home(), self.root)
            self.assertEqual(self.app.bootstrap()['home'], str(self.root))

