"""3.6 acceptance/context regressions: real files and controlled model replies."""
from pathlib import Path
import tempfile
import threading
import unittest

from agent_engine import Conversation, _requested_outputs, run_agent
from workspace_tools import Workspace
from test_engine import FakeClient, call_response, envelope, text_response


class Agent36Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.workspace = Workspace(self.root, Path(self.temp.name) / 'state')
        self.events = []

    def run_task(self, replies, prompt, **extra):
        client = FakeClient(replies)
        result = run_agent(client=client, workspace=self.workspace,
                           request={'model': 'local:fixture', 'mode': 'agent', 'prompt': prompt,
                                    'options': {'num_ctx': 8192, 'num_predict': 512}, **extra},
                           history=[], emit=self.events.append, stop=threading.Event())
        return result, client

    def test_missing_second_deliverable_is_incomplete_with_server_explanation(self):
        result, _ = self.run_task([
            call_response('write_file', {'path': 'uno.txt', 'content': 'Uno'}),
            *[text_response('Listo, creé los dos archivos.') for _ in range(3)]],
            'Crea uno.txt y dos.txt.')
        self.assertEqual(result['status'], 'incomplete')
        self.assertTrue((self.root / 'uno.txt').is_file())
        self.assertFalse((self.root / 'dos.txt').exists())
        self.assertEqual(result['evidence']['completion']['missing_files'], ['dos.txt'])
        self.assertIn('Faltan archivos', result['text'])
        self.assertNotIn('creé los dos', result['text'])
        self.assertFalse(result['evidence']['completion']['objective_verified'])

    def test_agent_can_recover_missing_deliverable_without_repeating_first_write(self):
        result, client = self.run_task([
            call_response('write_file', {'path': 'uno.txt', 'content': 'Uno'}),
            text_response('Todo está listo.'),
            call_response('write_file', {'path': 'dos.txt', 'content': 'Dos'}),
            text_response('Se guardaron ambos archivos.')], 'Crea uno.txt y dos.txt.')
        self.assertEqual(result['status'], 'verified', result)
        self.assertEqual(len(result['changes']), 2)
        self.assertIn('dos.txt', client.requests[2]['messages'][-1]['content'])
        self.assertTrue(result['evidence']['completion']['requirements_satisfied'])

    def test_separately_described_outputs_both_require_verified_writes(self):
        prompt = 'Crea una carpeta prueba-local y dentro uno.txt con el texto UNO y dos.txt con el texto DOS. Hazlo ahora.'
        self.assertEqual(_requested_outputs(prompt, self.root), ['uno.txt', 'dos.txt'])
        result, _ = self.run_task([
            call_response('make_directory', {'path': 'prueba-local'}),
            call_response('write_file', {'path': 'prueba-local/uno.txt', 'content': 'UNO'}),
            *[text_response('Ya creé ambos archivos con sus textos.') for _ in range(3)]], prompt)
        self.assertEqual(result['status'], 'incomplete', result)
        self.assertEqual(result['evidence']['completion']['missing_files'], ['dos.txt'])
        self.assertIn('dos.txt', result['text'])

    def test_filenames_inside_literal_text_or_examples_are_not_outputs(self):
        prompts = [
            'Crea nota.txt con el texto "UNO y dos.txt con el texto DOS".',
            'Crea nota.txt con el texto «UNO y dos.txt con el texto DOS».',
            'Crea nota.txt con el texto UNO por ejemplo y dos.txt con el texto DOS.',
            'Crea nota.txt con el texto relativo a entrada.txt y plantilla.txt.',
            'Crea nota.txt que explique uno.txt con el texto UNO y dos.txt con el texto DOS.',
        ]
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertEqual(_requested_outputs(prompt, self.root), ['nota.txt'])

    def test_invalid_python_claim_is_rejected_by_actual_automatic_syntax_check(self):
        result, _ = self.run_task([
            call_response('write_file', {'path': 'programa.py', 'content': 'def funcion('}),
            *[text_response('El programa funciona y su sintaxis está validada.') for _ in range(3)]],
            'Crea programa.py y valida su sintaxis.')
        self.assertEqual(result['status'], 'incomplete', result)
        checks = result['evidence']['checks']
        self.assertEqual(len(checks), 1)
        self.assertTrue(checks[0]['automatic'])
        self.assertFalse(checks[0]['ok'])
        self.assertIn('falló', result['text'])

    def test_valid_python_is_checked_without_executing_it(self):
        sentinel = Path(self.temp.name) / 'never-created'
        code = f'open({str(sentinel)!r}, "w").write("executed")\n'
        result, _ = self.run_task([
            call_response('write_file', {'path': 'programa.py', 'content': code}),
            text_response('Archivo preparado.')], 'Crea programa.py y comprueba sintaxis.')
        self.assertEqual(result['status'], 'verified', result)
        self.assertFalse(sentinel.exists())
        check = result['evidence']['checks'][0]
        self.assertTrue(check['ok'])
        self.assertEqual(check['source_sha256'], result['changes'][0]['sha256'])
        self.assertEqual(check['tool'], 'check_file')

    def test_requested_paths_exclude_inputs_urls_and_code_examples(self):
        prompt = ('Lee entrada.txt y crea "mi salida.txt" basado en plantilla.txt.\n'
                  'No crea prohibido.txt.\n'
                  '```\ncrea ejemplo.py\n```\n'
                  'Consulta https://example.org/index.html')
        self.assertEqual(_requested_outputs(prompt, self.root), ['mi salida.txt'])
        self.assertEqual(_requested_outputs('Crea README.md que explique el uso de main.py.', self.root), ['README.md'])
        self.assertEqual(_requested_outputs('¿Cómo puedo crear hola.txt?', self.root), [])

    def test_unchanged_write_is_still_evidence_for_named_deliverable(self):
        (self.root / 'uno.txt').write_text('Uno')
        self.workspace.execute('read_file', {'path': 'uno.txt'})
        result, _ = self.run_task([
            call_response('write_file', {'path': 'uno.txt', 'content': 'Uno'}),
            text_response('Ya contenía Uno.')], 'Crea uno.txt con Uno.')
        self.assertEqual(result['status'], 'responded', result)
        self.assertFalse(result['evidence']['completion']['missing_files'])
        self.assertEqual(result['changes'], [])

    def test_twelve_tiny_files_fit_native_and_json_four_k(self):
        for protocol in ('native', 'json'):
            with self.subTest(protocol=protocol):
                replies = []
                for index in range(12):
                    path = f'archivo{index:02d}.txt'
                    (self.root / path).write_text('Contenido!' + ('XX' if index == 11 else ''))
                    args = {'path': path}
                    replies.append(call_response('read_file', args) if protocol == 'native'
                                   else text_response(envelope([('read_file', args)])))
                replies.append(text_response('Leí los archivos.') if protocol == 'native'
                               else text_response(envelope([], 'Leí los archivos.')))
                result, client = self.run_task(replies, 'Lee uno por uno los doce archivos de texto del proyecto.',
                    options={'num_ctx': 4096, 'num_predict': 1024, 'protocol': protocol, 'max_steps': 24})
                self.assertEqual(result['status'], 'responded', result)
                self.assertEqual(result['action_count'], 12)
                self.assertEqual(len(client.requests), 13)
                self.assertEqual(sum(len(p.read_text()) for p in self.root.glob('archivo*.txt')), 122)
                self.assertEqual(len(result['evidence']['disk_reads']), 12)
                self.assertEqual(len(result['evidence']['operation_ledger']), 12)
                self.assertTrue(all(item['received_complete'] for item in result['evidence']['reads']))

    def test_ledger_prompt_is_bounded_but_full_receipts_remain(self):
        conv = Conversation('Sistema', {'role': 'user', 'content': 'Solicitud'}, [], compacted=True)
        conv.ledger = [{'tool': 'write_file', 'path': f'{index}/' + 'a' * 800,
                        'ok': True, 'verified': True, 'changed': True} for index in range(200)]
        self.assertLess(len(conv.messages()[0]['content'].encode()), 1200)
        self.assertEqual(len(conv.ledger), 200)

    def test_general_news_explanation_is_available_offline(self):
        result, client = self.run_task([text_response('Las noticias comunican hechos de interés público.')],
            'Explícame qué son las noticias y cómo se redactan.', mode='chat')
        self.assertEqual(result['status'], 'responded')
        self.assertFalse(result['evidence']['web_requested'])
        self.assertEqual(len(client.requests), 1)

    def test_current_news_request_still_needs_actual_web_sources(self):
        result, _ = self.run_task([text_response('No tengo fuentes actuales.')],
            'Dame las noticias de hoy.', mode='chat')
        self.assertEqual(result['status'], 'incomplete')
        self.assertTrue(result['evidence']['web_requested'])

    def test_incomplete_document_extraction_cannot_certify_complete_reading(self):
        attachment = {'id': 'doc1', 'name': 'informe.docx', 'text': 'Texto visible del cuerpo.',
                      'chars': 25, 'text_complete': False,
                      'coverage': {'complete': False, 'parts_skipped': ['word/unknown.xml']},
                      'warnings': ['Se omitió una parte no interpretable.']}
        attachment['chars'] = len(attachment['text'])
        result, client = self.run_task([text_response('Revisé todo el documento.')],
            'Lee el documento completo y explica todo su contenido.', mode='plan', attachments=[attachment])
        self.assertEqual(result['status'], 'incomplete', result)
        self.assertFalse(result['evidence']['reads'][0]['complete'])
        self.assertFalse(result['evidence']['reads'][0]['extraction_complete'])
        self.assertIn('word/unknown.xml', client.requests[0]['messages'][-1]['content'])
        self.assertIn('omitió partes', result['text'])


if __name__ == '__main__':
    unittest.main()
