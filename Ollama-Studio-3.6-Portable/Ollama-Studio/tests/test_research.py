"""Research fixtures and local HTTP + genuine documents; no public search/GPU."""
from datetime import datetime, timezone
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile
import io

from attachments import extract_attachment
from ollama_client import OllamaClient
import research_engine as research
from web_tools import WebError, WebTools, extract_page
from workspace_tools import Workspace


NOW = datetime(2026, 12, 2, 1, 30, tzinfo=timezone.utc)  # Dec 1, 19:30 in Mexico City.
PUBLICATION = '2026-12-01T12:00:00-06:00'


def source(index, **extra):
    return {'url': f'https://news.example/article/{index}', 'title': f'Titular de investigación número {index}',
            'published_at': PUBLICATION, **extra}


def page(index, **extra):
    return {'url': source(index)['url'], 'title': f'Titular de investigación número {index}',
            'text': (f'El observatorio número {index} publicó un estudio sobre una especie identificada como muestra {index}. '
                     f'La investigación de este equipo registra {index + 20} observaciones en un informe público con metodología documentada. '
                     'Los responsables explican los límites del estudio y describen los resultados obtenidos durante la revisión.'),
            'published_at': PUBLICATION, 'publication_source': 'jsonld', 'accessed_at': NOW.isoformat(), **extra}


class FixtureWeb:
    enabled = True

    def __init__(self, sources, pages=None, error=None):
        self.sources = sources
        self.pages = pages or {item['url']: page(index) for index, item in enumerate(sources)}
        self.error = error
        self.search_calls = self.read_calls = 0
        self.searches, self.reads, self.cached = [], [], set()

    def search(self, query, kind='text', max_results=5, *, time_range=None, stop=None):
        self.search_calls += 1
        self.searches.append({'query': query, 'kind': kind, 'max_results': max_results, 'time_range': time_range})
        if self.error:
            raise self.error
        offset = (len(self.searches) - 1) * 6
        rows = self.sources[offset:offset + max_results]
        return {'ok': True, 'verified': True, 'results': rows, 'sources': [], 'message': 'Resultados controlados'}

    def read(self, url, offset=0, limit=6000, *, stop=None):
        self.reads.append((url, offset, limit))
        if url not in self.cached:
            self.read_calls += 1
        item = self.pages.get(url) or self.pages.get(url.split('?')[0])
        if isinstance(item, Exception):
            raise item
        if item is None:
            raise OSError('Página no disponible en el fixture')
        self.cached.add(url)
        text = item['text']
        end = min(len(text), offset + limit)
        return {**item, 'ok': True, 'verified': True, 'text': text[offset:end], 'offset': offset,
                'chars': len(text), 'next_offset': end if end < len(text) else None,
                'complete': offset == 0 and end == len(text), 'source_truncated': False}


class SelectionClient:
    def __init__(self, corrupt=None):
        self.requests = []
        self.corrupt = corrupt

    def stream_chat(self, payload, stop):
        self.requests.append(payload)
        stop.wait(.001)  # The cancellation contract supports Event.wait too.
        incoming = json.loads(payload['messages'][-1]['content'])
        value = {'source_id': incoming['source_id'], 'sentence_ids': list(range(1, min(2, len(incoming['sentences'])) + 1))}
        if self.corrupt:
            value = self.corrupt(value)
        yield {'message': {'content': json.dumps(value)}}
        yield {'done': True, 'done_reason': 'stop', 'prompt_eval_count': 100, 'eval_count': 20, 'eval_duration': 100000000}


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        project = self.root / 'project'
        project.mkdir()
        self.workspace = Workspace(project, self.root / 'state')
        self.events = []

    def run_research(self, web, *, config=None, client=None, options=None, stop=None):
        config = config if config is not None else {'kind': 'news', 'count': 3, 'period': 'today'}
        with patch('research_engine._now', return_value=NOW):
            return research.run_research(prompt='Busca noticias de investigación científica y crea un informe.', config=config,
                client=client, model='local:fixture', options=options, workspace=self.workspace,
                webtools=web, emit=self.events.append, stop=stop)

    def test_invalid_config_is_rejected_before_any_network_or_writes(self):
        invalid = [[], False, {'count': True}, {'count': 0}, {'count': 11}, {'period': 'yesterday'},
                   {'period': []}, {'kind': []}, {'timezone': 'Missing/Impossible_Zone'},
                   {'export_formats': ['exe']}, {'export_formats': 'pdf'}, {'other': True}]
        web = FixtureWeb([source(0)])
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_research(web, config=value)
        self.assertEqual(web.search_calls, 0)
        self.assertEqual(list(self.workspace.root.iterdir()), [])
        default = research.normalize_research_config(None)
        self.assertEqual(default['timezone'], 'America/Mexico_City')
        default['export_formats'].append('pdf')
        self.assertEqual(research.normalize_research_config(None)['export_formats'], [])

    def test_readonly_exports_fail_before_search(self):
        self.workspace.readonly = True
        web = FixtureWeb([source(0)])
        with self.assertRaisesRegex(ValueError, 'modo Agente'):
            self.run_research(web, config={'count': 1, 'export_formats': ['pdf']})
        self.assertEqual(web.search_calls, 0)

    def test_timezone_window_unknown_future_and_modified_dates_are_distinct(self):
        dates = ['2026-12-02T00:30:00Z', '2026-12-01T02:00:00Z', '2026-12-01', None,
                 None, '2026-12-02T03:00:00Z', PUBLICATION]
        candidates = [source(index, published_at=value) for index, value in enumerate(dates)]
        pages = {item['url']: page(index, published_at=dates[index]) for index, item in enumerate(candidates)}
        pages[candidates[4]['url']]['modified_at'] = PUBLICATION
        pages[candidates[6]['url']]['published_at'] = None  # honest provider fallback
        result = self.run_research(FixtureWeb(candidates, pages), config={'count': 10, 'kind': 'news', 'period': 'today'})
        ledger = result['research']
        self.assertEqual(ledger['window']['start_date'], '2026-12-01')
        self.assertEqual(ledger['verified_count'], 3)
        self.assertFalse(ledger['complete'])
        self.assertEqual([a['url'] for a in ledger['articles']], [candidates[index]['url'] for index in (0, 2, 6)])
        self.assertEqual(ledger['articles'][-1]['date_source'], 'search_provider')
        self.assertEqual(ledger['articles'][0]['published_at'], '2026-12-01T18:30:00-06:00')
        self.assertEqual(ledger['articles'][1]['date_precision'], 'day')
        self.assertEqual(CounterReasons(ledger), {'out_of_period': 1, 'unknown': 2, 'future': 1})
        self.assertIn('Fecha desconocida', result['text'])
        self.assertNotIn('out_of_period', result['text'])

    def test_page_publication_takes_precedence_over_search_in_both_directions(self):
        candidates = [source(0), source(1, published_at='2025-12-01')]
        pages = {candidates[0]['url']: page(0, published_at='2025-12-01'), candidates[1]['url']: page(1)}
        web = FixtureWeb(candidates, pages)
        result = self.run_research(web, config={'count': 1, 'period': 'today'})
        self.assertEqual(web.read_calls, 2)
        self.assertEqual(result['research']['articles'][0]['url'], candidates[1]['url'])
        self.assertEqual(result['research']['articles'][0]['date_source'], 'jsonld')
        self.assertTrue(result['research']['complete'])

    def test_inferred_event_time_is_not_a_verified_publication_date(self):
        candidates = [source(0, published_at=None)]
        pages = {candidates[0]['url']: page(0, publication_source='time', publication_inferred=True)}
        bounded = self.run_research(FixtureWeb(candidates, pages), config={'count': 1, 'period': 'today'})
        self.assertEqual(bounded['research']['verified_count'], 0)
        self.assertEqual(bounded['research']['excluded'][0]['reason'], 'unknown')
        unbounded = self.run_research(FixtureWeb(candidates, pages), config={'count': 1, 'period': 'any'})
        self.assertEqual(unbounded['research']['articles'][0]['date_status'], 'unrestricted')
        self.assertIsNone(unbounded['research']['articles'][0]['published_at'])

    def test_week_and_month_are_calendar_days_with_exact_server_filter(self):
        for period, start in [('week', '2026-11-25'), ('month', '2026-11-02')]:
            with self.subTest(period=period):
                candidate = source(0, published_at=start)
                web = FixtureWeb([candidate], {candidate['url']: page(0, published_at=start)})
                result = self.run_research(web, config={'count': 1, 'period': period})
                self.assertEqual(result['research']['window']['start_date'], start)
                self.assertTrue(result['research']['complete'])
                self.assertEqual(web.searches[0]['time_range'], 'month')

    def test_deduplicates_tracking_urls_exact_text_and_possible_events(self):
        title = 'Gobierno anuncia nuevo programa nacional para escuelas rurales'
        candidates = [source(0), source(0, url=source(0)['url'] + '?utm_source=test'), source(1), source(2), source(3)]
        pages = {source(0)['url']: page(0, title=title), source(1)['url']: page(0, url=source(1)['url']),
                 source(2)['url']: page(2, title=title + ' públicas'), source(3)['url']: page(3, title='Hallazgo astronómico muestra nuevos patrones de radiación solar')}
        result = self.run_research(FixtureWeb(candidates, pages), config={'count': 5, 'period': 'today'})
        self.assertEqual(result['research']['verified_count'], 2)
        reasons = CounterReasons(result['research'])
        self.assertEqual(reasons, {'duplicate_url': 1, 'duplicate_text': 1, 'possible_same_event': 1})
        self.assertIn('no garantiza equivalencia semántica', result['research']['deduplication'])
        self.assertEqual([a['id'] for a in result['research']['articles']], ['S01', 'S02'])

    def test_model_selects_only_existing_fragments_and_cannot_invent_citations(self):
        client = SelectionClient()
        web = FixtureWeb([source(0)])
        result = self.run_research(web, config={'count': 1, 'period': 'today'}, client=client)
        article = result['research']['articles'][0]
        self.assertEqual(article['summary_method'], 'model')
        self.assertTrue(article['model_received'])
        self.assertTrue(all(part in article['text'] for part in article['summary'].split('\n\n')))
        self.assertEqual(article['id'], 'S01')
        self.assertEqual(article['url'], source(0)['url'])
        self.assertNotIn('tools', client.requests[0])
        self.assertEqual(result['metrics']['total_input_tokens'], 100)
        self.assertTrue(any(event['type'] == 'delta' for event in self.events))
        self.assertTrue(all(a['verified'] for a in result['evidence']['web_actions']))
        self.assertTrue(any(e.get('status') == 'success' for e in self.events))

    def test_invalid_model_summary_falls_back_to_read_text_without_fabrication(self):
        cases = [lambda value: {**value, 'source_id': 'invented'},
                 lambda value: {**value, 'sentence_ids': [999]},
                 lambda value: {**value, 'summary': 'NOTICIA TOTALMENTE INVENTADA'}]
        for corrupt in cases:
            with self.subTest(corrupt=corrupt):
                result = self.run_research(FixtureWeb([source(0)]), config={'count': 1}, client=SelectionClient(corrupt))
                article = result['research']['articles'][0]
                self.assertEqual(article['summary_method'], 'extractive')
                self.assertTrue(article['summary'])
                self.assertNotIn('NOTICIA TOTALMENTE INVENTADA', result['text'])
                self.assertTrue(all(part in article['text'] for part in article['summary'].split('\n\n')))
                self.assertTrue(result['research']['warnings'])

    def test_long_source_is_read_in_ranges_kept_in_ledger_and_not_one_huge_prompt(self):
        body = '\n'.join(f'La investigación del grupo {index} documenta observaciones concretas y explica los datos de esa muestra.' for index in range(600))
        web = FixtureWeb([source(0)], {source(0)['url']: page(0, text=body)})
        client = SelectionClient()
        result = self.run_research(web, config={'count': 1}, client=client, options={'num_ctx': 4096, 'num_predict': 512})
        article = result['research']['articles'][0]
        self.assertEqual(article['text'], body)
        self.assertTrue(article['read_complete'])
        self.assertEqual(web.read_calls, 1)
        self.assertGreater(len(web.reads), 1)
        self.assertLess(article['model_excerpt_chars'], article['read_chars'])
        request = client.requests[0]
        self.assertLessEqual(research._estimate({'messages': request['messages'], 'format': request['format']}) + 512 + 128, 4096)

    def test_small_context_uses_honest_local_excerpts_without_calling_model(self):
        client = SelectionClient()
        result = self.run_research(FixtureWeb([source(0)]), config={'count': 1}, client=client, options={'num_ctx': 2048})
        self.assertEqual(client.requests, [])
        self.assertEqual(result['research']['articles'][0]['summary_method'], 'extractive')
        self.assertIn('Contexto pequeño', result['text'])

    def test_shared_page_budget_and_model_step_budget_are_respected(self):
        web = FixtureWeb([source(0), source(1)])
        web.read_calls = 11
        result = self.run_research(web, config={'count': 2}, client=SelectionClient())
        self.assertEqual(web.read_calls, 12)
        self.assertEqual(result['research']['verified_count'], 1)
        self.assertFalse(result['research']['complete'])
        client = SelectionClient()
        result = self.run_research(FixtureWeb([source(0), source(1)]), config={'count': 2}, client=client, options={'max_steps': 1})
        self.assertEqual(len(client.requests), 1)
        self.assertEqual([a['summary_method'] for a in result['research']['articles']], ['model', 'extractive'])

    def test_network_failure_is_not_reported_as_absence_of_news(self):
        web = FixtureWeb([], error=WebError('HTTP 429: proveedor temporalmente bloqueado', http_status=429, code='http_status', phase='headers'))
        result = self.run_research(web, config={'count': 10, 'export_formats': ['pdf', 'xlsx']})
        self.assertEqual(web.search_calls, 1)
        self.assertEqual(result['research']['verified_count'], 0)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(result['errors']), 1)
        self.assertEqual(result['errors'][0]['http_status'], 429)
        self.assertEqual(result['evidence']['web_actions'][0]['phase'], 'headers')
        self.assertIn('HTTP 429', result['text'])
        self.assertIn('no demuestra que no existan noticias', result['text'])
        self.assertEqual(result['changes'], [])
        self.assertEqual(list(self.workspace.root.iterdir()), [])

    def test_provider_blocks_without_typed_status_stop_and_transport_errors_stay_bounded(self):
        for message in ['HTTP 403', 'DuckDuckGo no pudo buscar. Detalle: Ratelimit', 'Falta la integración opcional DDGS.']:
            with self.subTest(message=message):
                web = FixtureWeb([], error=ValueError(message))
                self.run_research(web, config={'count': 10})
                self.assertEqual(web.search_calls, 1)
        web = FixtureWeb([], error=OSError('Conexión interrumpida por el transporte'))
        result = self.run_research(web, config={'count': 10})
        self.assertEqual(web.search_calls, 8)
        self.assertEqual(len(result['errors']), 8)

    def test_failed_page_downloads_spend_the_budget_without_fake_summaries(self):
        candidates = [source(index) for index in range(20)]
        web = FixtureWeb(candidates, {item['url']: OSError('HTTP 403') for item in candidates})
        result = self.run_research(web, config={'count': 10})
        self.assertEqual(web.read_calls, 12)
        self.assertEqual(result['research']['articles'], [])
        self.assertEqual(len(result['errors']), 12)
        self.assertIn('doce descargas', result['text'])

    def test_model_timeout_uses_extracts_and_stop_wait_observes_deadline(self):
        class SlowClient:
            def stream_chat(self, payload, stop):
                if stop.wait(2):
                    raise InterruptedError('cancelled by bounded event')
                yield {'done': True}
        started = time.monotonic()
        with patch('research_engine.MODEL_TIMEOUT', .02):
            result = self.run_research(FixtureWeb([source(0)]), config={'count': 1}, client=SlowClient())
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(result['research']['articles'][0]['summary_method'], 'extractive')
        self.assertIn('superó el tiempo', result['text'])
        self.assertEqual(result['status'], 'completed')

    def test_timed_out_second_summary_does_not_reuse_first_generation_speed(self):
        class FirstThenSlow(SelectionClient):
            def stream_chat(self, payload, stop):
                if not self.requests:
                    yield from super().stream_chat(payload, stop)
                else:
                    stop.wait(2)
                    raise InterruptedError('summary timed out')
        with patch('research_engine.MODEL_TIMEOUT', .02):
            result = self.run_research(FixtureWeb([source(0), source(1)]), config={'count': 2}, client=FirstThenSlow())
        self.assertEqual(result['metrics']['model_calls'], 3)  # Includes the bounded synthesis attempt.
        self.assertEqual(result['metrics']['speed'], 0)
        self.assertTrue(result['metrics']['estimated'])
        self.assertEqual(result['research']['articles'][-1]['summary_method'], 'extractive')
        self.assertEqual(result['research']['synthesis']['state'], 'extractive_fallback')

    def test_cancellation_during_summary_keeps_read_evidence_and_skips_exports(self):
        stop = threading.Event()
        class CancelClient:
            def stream_chat(self, payload, bounded):
                stop.set()
                raise InterruptedError('cancelled')
                yield {}  # generator protocol
        result = self.run_research(FixtureWeb([source(0)]), config={'count': 1, 'export_formats': ['pdf']}, client=CancelClient(), stop=stop)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['research']['verified_count'], 1)
        self.assertTrue(result['research']['articles'][0]['text'])
        self.assertTrue(result['research']['articles'][0]['summary'])
        self.assertFalse(result['research']['complete'])
        self.assertEqual(result['changes'], [])

    def test_global_timeout_is_partial_and_does_not_leave_a_waiting_worker(self):
        class SlowWeb(FixtureWeb):
            def search(self, *args, **kwargs):
                time.sleep(.025)
                return super().search(*args, **kwargs)
        started = time.monotonic()
        with patch('research_engine.RESEARCH_TIMEOUT', .01):
            result = self.run_research(SlowWeb([source(0)]), config={'count': 1})
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('límite de tiempo', result['text'])

    def test_partial_report_exports_only_admitted_rows_and_labels_coverage(self):
        result = self.run_research(FixtureWeb([source(0)]), config={'count': 3, 'period': 'today', 'export_formats': ['pdf', 'xlsx']})
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(result['changes']), 2)
        paths = {change['format']: self.workspace.root / change['path'] for change in result['changes']}
        sheet = extract_attachment(paths['xlsx'].name, paths['xlsx'].read_bytes())['text']
        self.assertIn('Informe parcial', sheet)
        self.assertIn('1 de 3', sheet)
        self.assertIn('S01', sheet)
        self.assertNotIn('S02', sheet)
        self.assertIn(source(0)['url'], sheet)
        self.assertIn('Metadatos JSON-LD', sheet)

    def test_local_http_search_reads_and_ollama_create_ten_source_real_pdf_and_xlsx(self):
        """Real loopback HTTP, extractor, stream parser and writes; fixture news."""
        server_state = {'searches': 0, 'reads': 0, 'models': 0}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def reply(self, data, content_type):
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def do_GET(self):
                if self.path == '/search':
                    start = server_state['searches'] * 6
                    server_state['searches'] += 1
                    self.reply(json.dumps({'results': [source(index) for index in range(start, min(start + 6, 10))]}).encode(), 'application/json')
                    return
                index = int(self.path.rsplit('/', 1)[-1])
                server_state['reads'] += 1
                item = page(index)
                html = f'<html><head><title>{item["title"]}</title><script type="application/ld+json">{json.dumps({"@type":"NewsArticle","datePublished":PUBLICATION})}</script></head><body><article><p>{item["text"]}</p></article></body></html>'
                self.reply(html.encode(), 'text/html; charset=utf-8')
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path == '/api/show':
                    self.reply(json.dumps({'capabilities': ['thinking']}).encode(), 'application/json')
                    return
                incoming = json.loads(request['messages'][-1]['content'])
                server_state['models'] += 1
                if 'sources' in incoming:
                    selection = {'claims': [{'text': 'Las fuentes describen avances de investigación que deben valorarse junto con sus observaciones.',
                        'supports': [{'source_id': item['source_id'], 'quote': item['excerpt']} for item in incoming['sources'][:2]]}]}
                else:
                    selection = {'source_id': incoming['source_id'], 'sentence_ids': [1, 2]}
                lines = [{'message': {'content': json.dumps(selection)}}, {'done': True, 'done_reason': 'stop', 'prompt_eval_count': 100, 'eval_count': 20}]
                self.reply(('\n'.join(json.dumps(line) for line in lines) + '\n').encode(), 'application/x-ndjson')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.02), daemon=True)
        thread.start()
        def close():
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)
        self.addCleanup(close)
        def worker(payload, stop=None):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=1)
            try:
                path = '/search' if payload['operation'] == 'search' else urlsplit(payload['url']).path
                connection.request('GET', path)
                response = connection.getresponse()
                body = response.read()
                if payload['operation'] == 'search':
                    return {'ok': True, **json.loads(body)}
                extracted = extract_page({'url': payload['url'], 'body': body, 'headers': {'content-type': response.getheader('Content-Type')}})
                return {'ok': True, 'page': extracted}
            finally:
                connection.close()
        with patch('web_tools.run_worker', side_effect=worker):
            result = self.run_research(WebTools({'enabled': True}), config={'kind': 'news', 'count': 10, 'period': 'today', 'export_formats': ['pdf', 'xlsx']},
                client=OllamaClient(f'http://127.0.0.1:{server.server_port}'), options={'num_ctx': 4096})
        self.assertEqual(result['status'], 'completed', result['research']['warnings'])
        self.assertTrue(result['research']['complete'])
        self.assertEqual(result['research']['verified_count'], 10)
        self.assertEqual(server_state, {'searches': 2, 'reads': 10, 'models': 11})
        self.assertEqual(result['research']['synthesis']['state'], 'generated')
        self.assertIn('Síntesis de las fuentes', result['text'])
        self.assertTrue(all(a['summary_method'] == 'model' for a in result['research']['articles']))
        paths = {change['format']: self.workspace.root / change['path'] for change in result['changes']}
        self.assertEqual(set(paths), {'pdf', 'xlsx'})
        self.assertTrue(paths['pdf'].read_bytes().startswith(b'%PDF-'))
        with zipfile.ZipFile(io.BytesIO(paths['xlsx'].read_bytes())) as archive:
            self.assertIn('xl/workbook.xml', archive.namelist())
        sheet = extract_attachment(paths['xlsx'].name, paths['xlsx'].read_bytes())['text']
        for index in range(10):
            self.assertIn(source(index)['url'], sheet)
            self.assertIn(f'S{index + 1:02d}', sheet)
        self.assertIn('2026-12-01', sheet)
        self.assertIn('Metadatos JSON-LD', sheet)
        if shutil.which('pdftotext'):
            pdf = extract_attachment(paths['pdf'].name, paths['pdf'].read_bytes())['text']
            self.assertIn('10 de 10', pdf)
            self.assertIn('S10', pdf)
            self.assertIn(source(9)['url'], pdf)
            self.assertIn('Metadatos JSON-LD', pdf)


def CounterReasons(ledger):
    result = {}
    for item in ledger['excluded']:
        result[item['reason']] = result.get(item['reason'], 0) + 1
    return result


if __name__ == '__main__':
    unittest.main()
