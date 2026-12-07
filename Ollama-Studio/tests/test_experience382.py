"""Regresiones de historial y mediciones de Ollama 3.8.2."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from ollama_studio import App, Job


class ModelFixture:
    base_url = 'http://127.0.0.1:11437'

    def json(self, path, data=None, *, timeout=30):
        if path == '/api/tags':
            return {'models': [{'name': 'ensayo:3b', 'digest': 'sha256:dato-ficticio'}]}
        if path == '/api/show':
            return {'capabilities': ['completion'], 'model_info': {'ensayo.context_length': 4096}}
        raise AssertionError(path)

    def stream_chat(self, payload, stop):
        yield {'message': {'role': 'assistant', 'thinking': 'Evento inicial ficticio'}}
        yield {'message': {'role': 'assistant', 'content': 'Respuesta ficticia'}}
        yield {'done': True, 'done_reason': 'stop', 'total_duration': 100_000_000,
               'load_duration': 10_000_000, 'prompt_eval_count': 45, 'prompt_eval_cached_count': 11,
               'prompt_eval_duration': 14_000_000, 'eval_count': 5, 'eval_duration': 50_000_000}


class HistoryAndMetricsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='studio-experiencia-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.client = ModelFixture()
        project = root / 'proyecto'
        project.mkdir()
        self.app = App(root / 'state', self.client, project)
        self.app.test_capability = False
        self.project = self.app.project()['id']

    def save_fixture(self, ident, title, timestamp, project=None):
        path = self.app.conversation_path(ident)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': ident, 'title': title, 'updated_at': timestamp,
                                    'project_id': project, 'messages': [{'content': 'secreto ficticio'}]}),
                        encoding='utf-8')
        return path

    def test_history_can_reach_beyond_200_without_sending_transcripts(self):
        for i in range(240):
            self.save_fixture(f'c{i:03}', f'Registro {i:03}', 1000 + i, self.project)
        seen = []
        cursor = ''
        while True:
            page = self.app.conversation_page(project=self.project, limit=35, cursor=cursor)
            self.assertEqual(page['total'], 240)
            self.assertLessEqual(len(page['conversations']), 35)
            for entry in page['conversations']:
                self.assertNotIn('messages', entry)
            seen.extend(e['id'] for e in page['conversations'])
            cursor = page['next_cursor']
            if not cursor:
                break
        self.assertEqual(seen, [f'c{i:03}' for i in range(239, -1, -1)])

    def test_search_title_normalizes_accents_and_respects_project_and_updates(self):
        self.save_fixture('other', 'Crónica antigua', 500, 'other-project')
        self.save_fixture('visible', 'Crónica antigua', 100, self.project)
        self.save_fixture('legacy', 'Otra crónica', 99)
        page = self.app.conversation_page(project=self.project, q='CRONICA')
        self.assertEqual([c['id'] for c in page['conversations']], ['visible', 'legacy'])
        self.app.save_conversation({'id': 'visible', 'title': 'Título reciente', 'project_id': self.project})
        self.app.conversation_path('legacy').unlink()
        self.assertEqual(self.app.conversation_page(project=self.project, q='cronica')['total'], 0)
        self.assertEqual(self.app.conversation_page(project=self.project)['total'], 1)

    def test_pagination_ties_cursors_and_missing_history_are_safe(self):
        self.assertEqual(self.app.conversation_page()['total'], 0)
        for ident in ('aa', 'bb', 'cc'):
            self.save_fixture(ident, ident, 100, self.project)
        page = self.app.conversation_page(limit=2)
        self.assertEqual([x['id'] for x in page['conversations']], ['cc', 'bb'])
        self.app.conversation_path('bb').unlink()
        page = self.app.conversation_page(limit=2, cursor=page['next_cursor'])
        self.assertEqual([x['id'] for x in page['conversations']], ['aa'])
        with self.assertRaisesRegex(ValueError, 'Cursor'):
            self.app.conversation_page(cursor='texto manual')
        with self.assertRaisesRegex(ValueError, 'límite'):
            self.app.conversation_page(limit=0)

    def test_job_distinguishes_text_from_reasoning_and_raw_engine_counters(self):
        run = self.app.start_run({'prompt': 'Muestra una frase breve', 'model': 'ensayo:3b',
                                  'mode': 'chat', 'project': self.project, 'request_id': 'test-metricas-382'})
        job = self.app.jobs[run['job_id']]
        for _ in range(100):
            if job.done:
                break
            threading.Event().wait(0.025)
        self.assertTrue(job.done)
        metrics = job.result['metrics']
        self.assertEqual(metrics['model_digest'], 'sha256:dato-ficticio')
        self.assertLessEqual(metrics['first_thinking_ms'], metrics['first_text_ms'])
        self.assertEqual(len(metrics['model_calls']), 1)
        engine = metrics['model_calls'][0]['ollama']
        self.assertEqual(engine['load_duration'], 10_000_000)
        self.assertEqual(engine['prompt_eval_cached_count'], 11)
        self.assertEqual(engine['eval_duration'], 50_000_000)
        self.assertEqual(metrics['model_tokens_per_second'], 100.0)
        stored = self.app.get_conversation(run['conversation_id'])
        self.assertEqual(stored['messages'][-1]['result']['metrics']['model_calls'], metrics['model_calls'])

    def test_aggregate_rate_weights_each_call_by_reported_time(self):
        from generation_metrics import GenerationMetrics

        class Calls:
            def stream_chat(self, payload, stop):
                yield payload

        trace = GenerationMetrics(Calls())
        for tokens, duration in ((40, 100_000_000), (60, 300_000_000)):
            list(trace.stream_chat({'done': True, 'eval_count': tokens, 'eval_duration': duration}, threading.Event()))
        summary = trace.snapshot()
        self.assertEqual(summary['model_tokens_per_second'], 250.0)
        self.assertEqual(summary['model_total_output_tokens'], 100)
        self.assertIsNone(summary['model_total_input_tokens'])
        list(trace.stream_chat({'done': True, 'eval_count': 8}, threading.Event()))
        self.assertIsNone(trace.snapshot()['model_tokens_per_second'])

    def test_no_first_text_when_job_has_only_status_and_thinking(self):
        job = Job('id', 'conversation', 'request')
        job.emit({'type': 'status', 'text': 'Preparando'})
        job.emit({'type': 'thinking', 'text': 'Ficticio'})
        job.emit({'type': 'metrics', 'estimated': True})
        self.assertIsNotNone(job.events[-1]['first_thinking_ms'])
        self.assertIsNone(job.events[-1]['first_text_ms'])


if __name__ == '__main__':
    unittest.main()
