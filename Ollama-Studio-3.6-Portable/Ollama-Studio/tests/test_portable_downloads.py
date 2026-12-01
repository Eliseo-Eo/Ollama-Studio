"""Portable catalogue/pull API and real NDJSON transport regressions."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import test_http
from ollama_client import OllamaClient, OllamaError
from portable_features import ModelDownloads, stream_pull
from portable_catalog import CATALOG

TAG = CATALOG[0]['tag']


class DownloadsHttpTests(unittest.TestCase):
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request

    def setUp(self):
        test_http.HttpTests.setUp(self)
        (self.base / 'PORTABLE').write_text('portable')
        self.app.downloads = ModelDownloads(self.app, self.base)
        self.environment = patch.dict('os.environ', {'STUDIO_PORTABLE_ROOT': str(self.base),
            'STUDIO_PORTABLE_OLLAMA': self.client.base_url})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(self.app.downloads.close)

    def await_download(self, job_id):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            code, item = self.request('GET', '/api/model-downloads/' + job_id)
            self.assertEqual(code, 200)
            if item['done']:
                return item
            time.sleep(.02)
        self.fail('Download job did not finish')

    def test_catalogue_ten_models_and_no_automatic_pull(self):
        code, value = self.request('GET', '/api/model-catalog')
        self.assertEqual(code, 200)
        self.assertEqual(len(value['models']), 10)
        self.assertTrue(value['portable'])
        self.assertTrue(value['download_enabled'])
        self.assertIsNone(value['active_download'])
        self.assertFalse(self.app.downloads.jobs)

    def test_pull_requires_session_and_catalogue_tag(self):
        for data, token, expected in [({'model': TAG}, False, 403),
                                      ({'model': 'fake:cloud'}, True, 400),
                                      ({'model': TAG, 'path': '/tmp'}, True, 400),
                                      ({'model': 1}, True, 400)]:
            code, _ = self.request('POST', '/api/models/pull', data, token=token)
            self.assertEqual(code, expected)
        self.assertFalse(self.app.downloads.jobs)

    def test_download_not_enabled_for_unowned_ollama(self):
        with patch.dict('os.environ', {'STUDIO_PORTABLE_OLLAMA': 'http://127.0.0.1:3'}):
            code, _ = self.request('POST', '/api/models/pull', {'model': TAG})
        self.assertEqual(code, 400)
        self.assertFalse(self.app.downloads.jobs)

    def test_download_complete_only_after_local_tags_verification(self):
        original = self.client.json
        downloaded = []
        def response(path, data=None, **kwargs):
            if path == '/api/tags':
                return {'models': downloaded}
            return original(path, data, **kwargs)
        def pull(client, tag, stop):
            yield {'status': 'pulling', 'completed': 20, 'total': 100}
            downloaded.append({'name': tag, 'size': 100})
            yield {'status': 'success'}
        with patch.object(self.client, 'json', side_effect=response), patch('portable_features.stream_pull', side_effect=pull):
            code, job = self.request('POST', '/api/models/pull', {'model': TAG})
            self.assertEqual(code, 202)
            result = self.await_download(job['id'])
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(result['installed_bytes'], 100)
        self.assertEqual(self.app.config['defaults']['model'], TAG)
        self.assertTrue((self.base / '.portable/models').is_dir())

    def test_missing_actual_model_or_failed_transport_not_success(self):
        for response in [[{'status': 'success'}], OllamaError('HTTP 403')]:
            with self.subTest(response=response):
                if isinstance(response, Exception):
                    context = patch('portable_features.stream_pull', side_effect=response)
                else:
                    context = patch('portable_features.stream_pull', return_value=iter(response))
                with context:
                    code, job = self.request('POST', '/api/models/pull', {'model': TAG})
                    self.assertEqual(code, 202)
                    result = self.await_download(job['id'])
                self.assertEqual(result['status'], 'error')
                self.assertTrue(result['error'])

    def test_cancel_and_single_download_and_reuse(self):
        started = threading.Event()
        def pull(client, tag, stop):
            started.set()
            while not stop.wait(.02):
                yield {'status': 'pulling', 'completed': 1, 'total': 100}
            raise InterruptedError()
        with patch('portable_features.stream_pull', side_effect=pull):
            code, first = self.request('POST', '/api/models/pull', {'model': TAG})
            self.assertEqual(code, 202)
            self.assertTrue(started.wait(1))
            code, reused = self.request('POST', '/api/models/pull', {'model': TAG})
            self.assertEqual(reused['id'], first['id'])
            code, _ = self.request('POST', '/api/models/pull', {'model': CATALOG[1]['tag']})
            self.assertEqual(code, 400)
            code, catalogue = self.request('GET', '/api/model-catalog')
            self.assertEqual(catalogue['active_download']['id'], first['id'])
            code, _ = self.request('POST', '/api/model-downloads/' + first['id'] + '/cancel', {})
            self.assertEqual(code, 200)
            result = self.await_download(first['id'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertIsNone(self.app.downloads.active)

    def test_cancel_during_final_verification_does_not_save_default(self):
        entered = threading.Event()
        release = threading.Event()
        pulled = threading.Event()
        original = self.client.json
        def response(path, data=None, **kwargs):
            if path == '/api/tags':
                return {'models': [{'name': TAG, 'size': 100}] if pulled.is_set() else []}
            if path == '/api/show':
                entered.set()
                release.wait(2)
                return {'capabilities': ['completion']}
            return original(path, data, **kwargs)
        def pull(client, tag, stop):
            pulled.set()
            yield {'status': 'success'}
        with patch.object(self.client, 'json', side_effect=response), patch('portable_features.stream_pull', side_effect=pull):
            _, job = self.request('POST', '/api/models/pull', {'model': TAG})
            self.assertTrue(entered.wait(1))
            code, _ = self.request('POST', '/api/model-downloads/' + job['id'] + '/cancel', {})
            self.assertEqual(code, 200)
            release.set()
            result = self.await_download(job['id'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertFalse(self.app.config['defaults']['model'])


class PullTransportTests(unittest.TestCase):
    def start_server(self, lines, *, stall=False):
        self.got_request = threading.Event()
        self.release = threading.Event()
        parent = self
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                parent.received = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                parent.route = self.path
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.end_headers()
                parent.got_request.set()
                if stall:
                    parent.release.wait(3)
                try:
                    for line in lines:
                        self.wfile.write(line)
                        self.wfile.flush()
                except (OSError, ValueError):
                    pass
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        thread.start()
        def close():
            self.release.set()
            server.shutdown()
            server.server_close()
            thread.join(1)
        self.addCleanup(close)
        return OllamaClient('http://127.0.0.1:' + str(server.server_port))

    def test_real_success_and_request_contract(self):
        client = self.start_server([b'{"status":"pulling","total":100,"completed":40}\n', b'{"status":"success"}\n'])
        items = list(stream_pull(client, TAG, threading.Event()))
        self.assertEqual(items[-1]['status'], 'success')
        self.assertEqual(self.route, '/api/pull')
        self.assertEqual(self.received, {'model': TAG, 'stream': True})

    def test_eof_error_and_invalid_ndjson_are_not_success(self):
        for lines in [[b'{"status":"pulling"}\n'], [b'[]\n'], [b'not-json\n'], [b'{"error":"disk full"}\n']]:
            with self.subTest(lines=lines):
                client = self.start_server(lines)
                with self.assertRaises(OllamaError):
                    list(stream_pull(client, TAG, threading.Event()))

    def test_cancel_interrupts_socket_wait(self):
        client = self.start_server([], stall=True)
        stop = threading.Event()
        errors = []
        def run():
            try:
                list(stream_pull(client, TAG, stop))
            except Exception as exc:
                errors.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.got_request.wait(1))
        stop.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(errors[0], InterruptedError)

if __name__ == '__main__':
    unittest.main()
