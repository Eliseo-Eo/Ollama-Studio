"""Integration checks through real localhost HTTP with an injected model fixture."""
import base64
import copy
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode

from ollama_studio import App, Server


def text_response(content):
    return [
        {'message': {'content': content}},
        {'done': True, 'done_reason': 'stop', 'prompt_eval_count': 160,
         'eval_count': 40, 'eval_duration': 100000000, 'total_duration': 150000000},
    ]


def envelope(actions=(), message=''):
    return json.dumps({'actions': [{'name': name, 'arguments': args} for name, args in actions], 'message': message})


class ModelFixture:
    base_url = 'http://127.0.0.1:11434'

    def __init__(self):
        self.responses = []
        self.requests = []
        self.capabilities = ['completion', 'tools']
        self.started = threading.Event()

    def json(self, path, data=None, *, timeout=30):
        if path == '/api/tags':
            return {'models': [{'name': 'fixture:3b', 'size': 2000000000, 'details': {'parameter_size': '3B'}}]}
        if path == '/api/show':
            return {'capabilities': self.capabilities, 'model_info': {'fixture.context_length': 32768}}
        if path == '/api/version':
            return {'version': 'fixture'}
        if path == '/api/ps':
            return {'models': []}
        raise AssertionError('Unexpected model endpoint ' + path)

    def stream_chat(self, payload, stop):
        self.requests.append(copy.deepcopy(payload))
        self.started.set()
        if not self.responses:
            raise AssertionError('Missing scripted model response')
        response = self.responses.pop(0)
        if callable(response):
            yield from response(stop)
        else:
            yield from response


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio-http-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.project = self.base / 'project'
        self.project.mkdir()
        self.client = ModelFixture()
        self.app = App(self.base / 'state', self.client, initial_project=self.project)
        self.app.test_capability = False
        self.server = Server(('127.0.0.1', 0), self.app)
        self.port = self.server.server_address[1]
        self.origin = f'http://127.0.0.1:{self.port}'
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        code, access = self.request('POST', '/api/session',
                                    {'code': self.server.sessions.issue(self.origin)}, token=False)
        self.assertEqual(code, 200)
        self.token = access['session']
        code, bootstrap = self.request('GET', '/api/bootstrap')
        self.assertEqual(code, 200)
        self.assertNotIn('token', bootstrap)
        self.project_id = bootstrap['project']['id']

    def close_server(self):
        for job in self.app.jobs.values():
            job.stop.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, data=None, *, token=True, headers=None):
        extra = {'Origin': self.origin}
        if data is not None:
            body = json.dumps(data).encode()
            extra['Content-Type'] = 'application/json'
        else:
            body = None
        if token and getattr(self, 'token', None):
            extra['X-Studio-Session'] = self.token
        extra.update(headers or {})
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=extra)
            result = connection.getresponse()
            raw = result.read()
            if 'application/json' in (result.getheader('Content-Type') or ''):
                return result.status, json.loads(raw)
            return result.status, raw
        finally:
            connection.close()

    def test_private_compute_catalog_lookup_and_benchmark_require_authentication(self):
        for method, route, data in (('GET', '/api/compute', None), ('POST', '/api/compute', {'selection': {'mode': 'cpu'}}),
                                    ('POST', '/api/benchmarks', {}), ('GET', '/api/benchmarks', None),
                                    ('GET', '/api/benchmark/export?format=csv', None),
                                    ('POST', '/api/model-catalog/lookup', {'tag': 'demo:1b'})):
            with self.subTest(route=route):
                self.assertEqual(self.request(method, route, data, token=False)[0], 401)
        self.assertEqual(self.request('GET', '/api/compute')[1]['available'], False)
        self.assertEqual(self.request('POST', '/api/compute', {'selection': {'mode': 'cpu'}})[0], 400)

    def run_payload(self, **kwargs):
        data = {'request_id': 'fixture-request', 'project': self.project_id,
                'model': 'fixture:3b', 'mode': 'agent',
                'prompt': 'Crea amorcito y dentro saludo.txt.',
                'options': {'num_ctx': 8192, 'num_predict': 2048, 'temperature': .2, 'think': 'off'}}
        data.update(kwargs)
        return data

    def await_job(self, job_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            code, value = self.request('GET', '/api/jobs/' + job_id)
            self.assertEqual(code, 200)
            if value['done']:
                return value
            time.sleep(.02)
        self.fail('The job did not finish within 5 seconds')

    def test_exact_json_failure_now_creates_real_files_and_is_idempotent(self):
        self.client.responses = [
            text_response(json.dumps({'name': 'make_directory', 'arguments': {'path': str(self.project / 'amorcito')}})),
            text_response(envelope([('write_file', {'path': 'amorcito/saludo.txt', 'content': 'Hola desde Studio\n'})])),
            text_response(envelope(message='Guardado.')),
        ]
        payload = self.run_payload()
        code, started = self.request('POST', '/api/run', payload)
        self.assertEqual(code, 202)
        job = self.await_job(started['job_id'])
        self.assertEqual(job['result']['status'], 'verified', job['result'])
        self.assertEqual(job['result']['protocol'], 'json')
        self.assertEqual((self.project / 'amorcito/saludo.txt').read_text(), 'Hola desde Studio\n')
        self.assertEqual(len(job['result']['changes']), 2)
        self.assertTrue(any(event['type'] == 'action' and event.get('status') == 'success' for event in job['events']))
        self.assertTrue(any(event['type'] == 'done' for event in job['events']))
        code, duplicate = self.request('POST', '/api/run', payload)
        self.assertEqual(code, 202)
        self.assertEqual(duplicate['job_id'], started['job_id'])
        self.assertTrue(duplicate['reused'])
        self.assertEqual(len(self.client.requests), 3)
        code, conversation = self.request('GET', '/api/conversations/' + started['conversation_id'])
        self.assertEqual(code, 200)
        self.assertEqual([message['role'] for message in conversation['messages']], ['user', 'assistant'])
        self.assertEqual(conversation['messages'][1]['result']['changes'], job['result']['changes'])
        code, after = self.request('GET', '/api/jobs/' + started['job_id'] + '?after=' + str(job['last_seq']))
        self.assertEqual(after['events'], [])

    def test_missing_token_cross_origin_host_and_fetch_site_are_blocked(self):
        code, value = self.request('POST', '/api/project', {'path': str(self.project)}, token=False)
        self.assertEqual(code, 401)
        for headers in [{'Origin': 'https://evil.example'}, {'Host': 'evil.example'}, {'Sec-Fetch-Site': 'cross-site'}]:
            with self.subTest(headers=headers):
                code, _ = self.request('GET', '/api/bootstrap', headers=headers)
                self.assertEqual(code, 403)
        code, _ = self.request('OPTIONS', '/api/run')
        self.assertEqual(code, 403)

    def test_select_project_and_create_subfolder_do_not_allow_parent_escape(self):
        next_project = self.base / 'another-project'
        next_project.mkdir()
        code, selected = self.request('POST', '/api/project', {'path': str(next_project)})
        self.assertEqual(code, 200)
        self.assertEqual(selected['project']['path'], str(next_project))
        for name in ['../escape', '/absolute', '..']:
            with self.subTest(name=name):
                code, _ = self.request('POST', '/api/project/new', {'parent': str(next_project), 'name': name})
                self.assertEqual(code, 400)
        self.assertFalse((self.base / 'escape').exists())
        code, created = self.request('POST', '/api/project/new', {'parent': str(next_project), 'name': 'child'})
        self.assertEqual(code, 200)
        self.assertTrue((next_project / 'child').is_dir())
        self.assertEqual(created['project']['path'], str(next_project / 'child'))

    def test_manual_save_detects_stale_hash_and_preserves_original(self):
        path = self.project / 'file.txt'
        path.write_text('original')
        query = urlencode({'project': self.project_id, 'path': 'file.txt'})
        code, first = self.request('GET', '/api/file?' + query)
        self.assertEqual(code, 200)
        payload = {'project': self.project_id, 'path': 'file.txt', 'content': 'edit', 'expected_sha256': first['sha256']}
        path.write_text('external edit')
        code, value = self.request('POST', '/api/file', payload)
        self.assertEqual(code, 400)
        self.assertIn('cambió', value['error'])
        self.assertEqual(path.read_text(), 'external edit')
        code, current = self.request('GET', '/api/file?' + query)
        payload['expected_sha256'] = current['sha256']
        code, saved = self.request('POST', '/api/file', payload)
        self.assertEqual(code, 200)
        self.assertTrue(saved['verified'])
        self.assertEqual(path.read_text(), 'edit')
        self.assertEqual(Path(saved['backup']).read_text(), 'external edit')

    def test_file_read_download_and_path_escape_are_enforced(self):
        (self.project / 'known.txt').write_text('read me')
        for endpoint in ['/api/file', '/api/download']:
            with self.subTest(endpoint=endpoint):
                code, _ = self.request('GET', endpoint + '?' + urlencode({'project': self.project_id, 'path': '../outside.txt'}))
                self.assertEqual(code, 400)
        code, raw = self.request('GET', '/api/download?' + urlencode({'project': self.project_id, 'path': 'known.txt'}))
        self.assertEqual(code, 200)
        self.assertEqual(raw, b'read me')

    def test_upload_is_context_only_until_an_explicit_write(self):
        code, upload = self.request('POST', '/api/upload', {'name': 'notes.txt', 'data': base64.b64encode('Información de prueba'.encode()).decode()})
        self.assertEqual(code, 200)
        self.assertEqual(upload['kind'], 'text')
        self.assertFalse((self.project / 'notes.txt').exists())
        self.client.responses = [text_response('He leído la información.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='chat', prompt='Resume mis notas.', attachment_ids=[upload['id']]))
        self.assertEqual(code, 202)
        job = self.await_job(started['job_id'])
        self.assertEqual(job['result']['status'], 'responded')
        self.assertEqual(job['result']['changes'], [])
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertIn('Información de prueba', json.dumps(self.client.requests[0], ensure_ascii=False))

    def test_cancel_before_model_finishes_cannot_execute_pending_tools(self):
        def waiting(stop):
            self.client.started.set()
            deadline = time.monotonic() + 5
            while not stop.is_set() and time.monotonic() < deadline:
                time.sleep(.01)
            yield from text_response(envelope([('write_file', {'path': 'bad.txt', 'content': 'bad'})]))
        self.client.responses = [waiting]
        code, started = self.request('POST', '/api/run', self.run_payload())
        self.assertEqual(code, 202)
        self.assertTrue(self.client.started.wait(timeout=1))
        code, _ = self.request('POST', '/api/jobs/' + started['job_id'] + '/cancel', {})
        self.assertEqual(code, 200)
        job = self.await_job(started['job_id'])
        self.assertEqual(job['result']['status'], 'cancelled')
        self.assertFalse((self.project / 'bad.txt').exists())

    def test_invalid_prompt_type_returns_a_clear_error_not_a_broken_connection(self):
        for prompt in [None, 123, {'task': 'create'}]:
            with self.subTest(prompt=prompt):
                code, value = self.request('POST', '/api/run', self.run_payload(prompt=prompt))
                self.assertEqual(code, 400)
                self.assertIn('error', value)

    def test_another_project_cannot_reuse_previous_conversation(self):
        self.client.responses = [text_response('Hola.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='chat', prompt='Hola'))
        self.assertEqual(code, 202)
        self.await_job(started['job_id'])
        other = self.base / 'another'
        other.mkdir()
        code, selected = self.request('POST', '/api/project', {'path': str(other)})
        self.assertEqual(code, 200)
        payload = self.run_payload(request_id='second-request', project=selected['project']['id'], conversation_id=started['conversation_id'])
        code, value = self.request('POST', '/api/run', payload)
        self.assertEqual(code, 400)
        self.assertIn('otra carpeta', value['error'])


if __name__ == '__main__':
    unittest.main()
