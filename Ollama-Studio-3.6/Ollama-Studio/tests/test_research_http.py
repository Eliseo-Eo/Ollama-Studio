"""Research integration through the real local HTTP API; providers are fixtures."""
import unittest
from unittest.mock import patch

import test_http
from research_routing import infer_news_research


class RoutingTests(unittest.TestCase):
    def infer(self, prompt, **overrides):
        args = {'mode': 'agent', 'web_enabled': True}
        args.update(overrides)
        return infer_news_research(prompt, **args)

    def test_news_request_routes_with_count_dates_and_explicit_exports(self):
        result = self.infer('Búscame 10 noticias de hoy y dámelas en PDF y Excel.')
        self.assertEqual(result, {'kind': 'news', 'count': 10, 'period': 'today',
                                 'timezone': 'America/Mexico_City', 'export_formats': ['pdf', 'xlsx']})
        self.assertEqual(self.infer('Dame tres noticias recientes.')['count'], 3)

    def test_chat_never_gains_write_permissions(self):
        self.assertEqual(self.infer('Busca noticias de hoy en PDF.', mode='chat')['export_formats'], [])

    def test_file_programming_and_disabled_web_requests_stay_with_agent(self):
        for prompt, extra in [('Crea una página HTML con diez noticias de hoy.', {}),
                              ('Busca noticias para mi proyecto Python.', {}),
                              ('¿Puedes buscar noticias en internet?', {}),
                              ('Busca noticias de hoy.', {'web_enabled': False}),
                              ('Busca noticias de hoy.', {'has_local_sources': True}),
                              ('Busca noticias de hoy.', {'mode': 'plan'})]:
            with self.subTest(prompt=prompt, extra=extra):
                self.assertIsNone(self.infer(prompt, **extra))

    def test_count_is_not_silently_clamped(self):
        with self.assertRaises(ValueError):
            self.infer('Busca 25 noticias de hoy.')

    def test_local_text_examples_negation_and_dates_are_not_misrouted(self):
        for prompt in ['Resume noticias.txt', 'Busca noticias en mi archivo noticias.txt',
                       'Dame un ejemplo de cómo redactar una noticia',
                       'Dame un ejemplo de noticias para mi boletín',
                       'No busques noticias. Dame un texto para mi boletín',
                       'Explica la frase “busca noticias”', 'Busca noticias sin internet']:
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.infer(prompt))
        self.assertEqual(self.infer('Busca las últimas noticias del último mes')['period'], 'month')
        self.assertEqual(self.infer('Busca noticias de hoy sin PDF ni Excel')['export_formats'], [])
        self.assertEqual(self.infer('Busca noticias sobre Microsoft Excel')['export_formats'], [])


class ResearchHttpTests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request
    run_payload = test_http.HttpTests.run_payload
    await_job = test_http.HttpTests.await_job

    def fixture_research(self, **args):
        self.research_call = args
        return {'status': 'completed', 'text': 'Contenido leído de una fuente de prueba.',
                'changes': [], 'errors': [], 'protocol': 'research', 'metrics': {},
                'research': {'requested_count': args['config']['count'], 'verified_count': 1,
                             'articles': [], 'complete': True, 'warnings': []},
                'evidence': {'sources': [], 'web_actions': []}}

    def test_greeting_in_research_mode_uses_chat_without_web(self):
        self.client.responses = [test_http.text_response('¡Hola! ¿En qué te ayudo?')]
        payload = self.run_payload(mode='research', prompt='¡Hola! ¿Cómo estás?', web_enabled=True,
                                   research={'kind': 'news', 'count': 5})
        with patch('research_engine.run_research', side_effect=AssertionError('El saludo no debe buscar')):
            code, started = self.request('POST', '/api/run', payload)
            self.assertEqual(code, 202, started)
            self.assertEqual(started['mode'], 'chat')
            self.assertFalse(started['web_enabled'])
            done = self.await_job(started['job_id'])
            self.assertEqual(done['result']['mode'], 'chat')
            self.assertFalse(done['result']['evidence']['web_enabled'])
            self.assertIn('Hola', done['result']['text'])
        _, replay = self.request('POST', '/api/run', payload)
        self.assertTrue(replay['reused'])
        self.assertFalse(replay['web_enabled'])

    def test_research_validates_before_creating_job_or_conversation(self):
        base = self.run_payload(mode='research', prompt='Investiga documentación pública.', web_enabled=True)
        cases = [{'web_enabled': False}, {'research': []}, {'research': {'count': True}},
                 {'research': {'count': 11}}, {'research': {'period': 'yesterday'}},
                 {'research': {'timezone': 'invalid/timezone'}},
                 {'selected_files': ['private.txt']}, {'prompt': ''}]
        for override in cases:
            with self.subTest(override=override):
                code, response = self.request('POST', '/api/run', {**base, **override})
                self.assertEqual(code, 400, response)
                self.assertEqual(self.app.jobs, {})
        self.assertFalse(list((self.base / 'state' / 'conversations').glob('*.json')))

    def test_research_uses_readonly_workspace_without_exports_and_is_idempotent(self):
        payload = self.run_payload(mode='research', web_enabled=True, prompt='Investiga una biblioteca.',
                                   research={'kind': 'general', 'count': 1, 'period': 'any',
                                             'timezone': 'America/Mexico_City', 'export_formats': []})
        with patch('research_engine.run_research', side_effect=self.fixture_research) as runner:
            code, started = self.request('POST', '/api/run', payload)
            self.assertEqual(code, 202, started)
            job = self.await_job(started['job_id'])
            self.assertEqual(job['result']['status'], 'completed', job)
            self.assertEqual(job['result']['mode'], 'research')
            self.assertEqual(job['result']['protocol'], 'research')
            self.assertTrue(self.research_call['workspace'].readonly)
            self.assertTrue(job['result']['evidence']['web_enabled'])
            self.assertEqual(self.client.requests, [])
            code, second = self.request('POST', '/api/run', payload)
            self.assertEqual(code, 202)
            self.assertEqual(second['job_id'], started['job_id'])
            self.assertTrue(second['reused'])
            self.assertEqual(runner.call_count, 1)

    def test_research_exports_use_real_verified_workspace_changes(self):
        def write_report(**args):
            result = self.fixture_research(**args)
            self.assertFalse(args['workspace'].readonly)
            args['workspace'].execute('write_file', {'path': 'test-report.txt', 'content': 'Contenido comprobado.'})
            # An engine does not get to fabricate the filesystem ledger.
            result['changes'] = [{'path': 'invented.pdf'}]
            return result
        with patch('research_engine.run_research', side_effect=write_report):
            code, started = self.request('POST', '/api/run', self.run_payload(
                mode='research', web_enabled=True, prompt='Investiga y exporta.',
                research={'export_formats': ['pdf']}))
            self.assertEqual(code, 202)
            result = self.await_job(started['job_id'])['result']
            self.assertEqual([c['path'] for c in result['changes']], ['test-report.txt'])
            self.assertEqual((self.project / 'test-report.txt').read_text(), 'Contenido comprobado.')

    def test_chat_news_auto_route_keeps_files_readonly_and_history_private(self):
        with patch('research_engine.run_research', side_effect=self.fixture_research):
            code, started = self.request('POST', '/api/run', self.run_payload(
                mode='chat', web_enabled=True, prompt='Busca 10 noticias de hoy y dame PDF y Excel.'))
            self.assertEqual(code, 202)
            result = self.await_job(started['job_id'])['result']
            self.assertEqual(result['mode'], 'chat')
            self.assertEqual(self.research_call['config']['count'], 10)
            self.assertEqual(self.research_call['config']['export_formats'], [])
            self.assertTrue(self.research_call['workspace'].readonly)
            self.assertEqual(result['changes'], [])
            self.assertNotIn('history', self.research_call)
            self.assertEqual(self.client.requests, [])

    def test_web_diagnosis_requires_session_and_rejects_arbitrary_input(self):
        code, _ = self.request('POST', '/api/web/diagnose', {}, token=False)
        self.assertEqual(code, 403)
        with patch('desktop_features.WebTools') as factory:
            code, _ = self.request('POST', '/api/web/diagnose', {'url': 'http://localhost/private'})
            self.assertEqual(code, 400)
            factory.assert_not_called()

    def test_diagnosis_exercises_actual_tool_contract_and_preserves_errors(self):
        with patch('desktop_features.WebTools') as factory:
            backend = factory.return_value
            backend.execute.side_effect = [
                {'ok': True, 'verified': True, 'text': 'Example domain', 'chars': 14},
                RuntimeError('HTTP 429 del proveedor; límite de solicitudes.'),
            ]
            code, result = self.request('POST', '/api/web/diagnose', {})
        self.assertEqual(code, 200, result)
        self.assertFalse(result['ok'])
        self.assertTrue(result['tests'][0]['ok'])
        self.assertFalse(result['tests'][1]['ok'])
        self.assertIn('HTTP 429', result['tests'][1]['summary'])
        self.assertEqual([c.args[0] for c in backend.execute.call_args_list], ['web_read', 'web_search'])
        self.assertIn('https://example.com/', str(backend.execute.call_args_list))
        self.assertFalse(self.app.web_diagnosis_lock.locked())


if __name__ == '__main__':
    unittest.main()
