"""Real workspace receipts + deterministic model turns for no-progress closure."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agent_engine import run_agent
from workspace_tools import Workspace
from test_engine import FakeClient, call_response, envelope, text_response
from test_engine_web import FakeWeb, search_result


def final_message(message='El archivo quedó guardado con el contenido solicitado.'):
    return text_response(envelope([], message))


def native_batch(actions):
    response = call_response(actions[0][0], actions[0][1])
    response[0]['message']['tool_calls'] = [
        {'function': {'name': name, 'arguments': args}} for name, args in actions]
    return response


class NoProgressClosureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.workspace = Workspace(self.root, Path(self.temp.name) / 'state')
        self.events = []
        self.stop = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, responses, *, prompt='Crea saludo.txt con el texto Hola.',
               options=None, **extra):
        client = FakeClient(responses)
        request = {'model': 'fixture:small', 'mode': 'agent', 'prompt': prompt,
                   'options': {'num_ctx': 16384, 'num_predict': 512, **(options or {})}, **extra}
        result = run_agent(client=client, workspace=self.workspace, request=request,
                           history=[], emit=self.events.append, stop=self.stop)
        return result, client

    def writes(self, path='saludo.txt', content='Hola', times=4):
        return [call_response('write_file', {'path': path, 'content': content})
                for _ in range(times)]

    def assert_closed_once(self, client):
        closing = [request for request in client.requests
                   if request.get('format', {}).get('properties', {}).get('actions', {}).get('maxItems') == 0]
        self.assertEqual(len(closing), 1)
        self.assertNotIn('tools', closing[0])
        self.assertNotIn('"anyOf": []', json.dumps(closing[0]['format']))
        self.assertIn('única respuesta final', closing[0]['messages'][0]['content'])
        return closing[0]

    def test_real_write_read_and_three_noops_get_one_tool_free_close_at_step_limit(self):
        responses = [
            call_response('make_directory', {'path': 'prueba'}),
            call_response('write_file', {'path': 'prueba/saludo.txt', 'content': 'Hola'}),
            call_response('read_file', {'path': 'prueba/saludo.txt'}),
            *self.writes(path='prueba/saludo.txt', times=3),
            final_message(),
        ]
        result, client = self.invoke(responses, options={'max_steps': 6},
                                     prompt='Crea prueba/saludo.txt con Hola y lee su contenido.')
        self.assertEqual(result['status'], 'verified', result)
        self.assertEqual((self.root / 'prueba/saludo.txt').read_text(), 'Hola')
        self.assertEqual(len(result['changes']), 2)
        self.assertEqual(result['action_count'], 6)
        self.assertEqual(len(client.requests), 7)  # Last turn has no tools.
        self.assert_closed_once(client)
        self.assertFalse(result['evidence']['missing_reads'])
        self.assertTrue(any('tres veces' in item.get('text', '') for item in self.events))

    def test_json_compatibility_closes_with_valid_empty_actions_schema_at_four_k(self):
        responses = [text_response(envelope([('write_file', {'path': 'saludo.txt', 'content': 'Hola'})]))
                     for _ in range(4)] + [final_message()]
        result, client = self.invoke(responses, options={'protocol': 'json', 'num_ctx': 4096, 'num_predict': 512})
        self.assertEqual(result['status'], 'verified', result)
        self.assertEqual(result['action_count'], 4)
        self.assert_closed_once(client)

    def test_wrong_filename_is_incomplete_but_written_code_is_checked_before_close(self):
        result, client = self.invoke(self.writes('program.py', 'print("Hola")\n') + [final_message('Programa completo.')],
                                     prompt='Crea programa.py y comprueba su sintaxis.')
        self.assertEqual(result['status'], 'incomplete', result)
        self.assertEqual(result['evidence']['completion']['missing_files'], ['programa.py'])
        self.assertEqual(result['evidence']['completion']['pending_syntax_checks'], [])
        self.assertEqual(len(result['evidence']['checks']), 1)
        check = result['evidence']['checks'][0]
        self.assertTrue(check['automatic'])
        self.assertTrue(check['ok'])
        self.assertEqual(check['path'], 'program.py')
        self.assertEqual(check['source_sha256'], result['changes'][0]['sha256'])
        self.assertEqual(result['action_count'], 5)
        closing = self.assert_closed_once(client)
        self.assertTrue(any('Comprobaciones automáticas del servidor' in message.get('content', '')
                            for message in closing['messages']))

    def test_invalid_code_repeated_before_close_retains_failed_syntax_evidence(self):
        result, client = self.invoke(self.writes('programa.py', 'def funcion(') + [final_message('Sintaxis válida.')],
                                     prompt='Crea programa.py y comprueba su sintaxis.')
        self.assertEqual(result['status'], 'incomplete', result)
        self.assertEqual(result['evidence']['completion']['pending_syntax_checks'], [])
        self.assertFalse(result['evidence']['checks'][0]['ok'])
        self.assertIn('sintaxis falló', result['text'])
        self.assert_closed_once(client)

    def test_new_native_tool_requested_during_close_is_never_executed(self):
        result, client = self.invoke(self.writes() + [
            call_response('write_file', {'path': 'extra.txt', 'content': 'No autorizado en cierre'})])
        self.assertEqual(result['status'], 'incomplete')
        self.assertFalse((self.root / 'extra.txt').exists())
        self.assertEqual(result['action_count'], 4)
        self.assertEqual(len(client.requests), 5)
        self.assert_closed_once(client)

    def test_new_json_tool_requested_during_close_is_never_executed(self):
        result, client = self.invoke(self.writes() + [text_response(envelope([
            ('write_file', {'path': 'extra.txt', 'content': 'No autorizado en cierre'})]))])
        self.assertEqual(result['status'], 'incomplete')
        self.assertFalse((self.root / 'extra.txt').exists())
        self.assertEqual(result['action_count'], 4)
        self.assertEqual(len(client.requests), 5)

    def test_malformed_empty_or_prose_close_has_no_format_retry(self):
        for content in ('{broken', 'Terminé correctamente.', '[]', '{"actions":[],"message":" "}'):
            with self.subTest(content=content):
                # Each request has its own real file so the first write changes it.
                path = f'case-{len(list(self.root.iterdir()))}.txt'
                result, client = self.invoke(self.writes(path) + [text_response(content)])
                self.assertEqual(result['status'], 'incomplete')
                self.assertEqual(len(client.requests), 5)
                self.assertEqual(result['action_count'], 4)
                self.assert_closed_once(client)

    def test_truncated_close_does_not_claim_completion(self):
        result, client = self.invoke(self.writes() + [
            text_response(envelope([], 'Terminé'), done_reason='length')])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(client.requests), 5)
        self.assertEqual(result['action_count'], 4)
        self.assertIn('tokens', result['text'])

    def test_successful_real_edit_resets_unchanged_write_counts(self):
        responses = self.writes(times=3) + [
            call_response('write_file', {'path': 'saludo.txt', 'content': 'Nueva versión'}),
            *self.writes(content='Nueva versión', times=2),
            text_response('El archivo contiene Nueva versión.'),
        ]
        result, client = self.invoke(responses)
        self.assertEqual(result['status'], 'verified', result)
        self.assertEqual((self.root / 'saludo.txt').read_text(), 'Nueva versión')
        self.assertEqual(len(result['changes']), 2)
        self.assertFalse(any(event.get('phase') == 'closing' for event in self.events))
        self.assertNotIn('format', client.requests[-1])

    def test_later_real_change_in_same_batch_is_not_skipped(self):
        responses = self.writes(times=3) + [native_batch([
            ('write_file', {'path': 'saludo.txt', 'content': 'Hola'}),
            ('write_file', {'path': 'segundo.txt', 'content': 'Trabajo pendiente completado'}),
        ]), text_response('Se guardaron los dos archivos.')]
        result, client = self.invoke(responses)
        self.assertEqual(result['status'], 'verified', result)
        self.assertEqual((self.root / 'segundo.txt').read_text(), 'Trabajo pendiente completado')
        self.assertEqual(result['action_count'], 5)
        self.assertEqual(len(result['changes']), 2)
        self.assertFalse(any(event.get('phase') == 'closing' for event in self.events))

    def test_absolute_and_relative_paths_count_the_same_noop(self):
        (self.root / 'lista').mkdir()
        responses = [call_response('make_directory', {'path': path})
                     for path in ('lista', str(self.root / 'lista'), './lista')]
        result, client = self.invoke(responses + [final_message('La carpeta ya existía; no se hicieron cambios.')],
                                     prompt='Crea la carpeta lista si no existe.')
        self.assertEqual(result['status'], 'responded', result)
        self.assertEqual(result['changes'], [])
        self.assertEqual(result['action_count'], 3)
        self.assert_closed_once(client)

    def test_unverified_noops_do_not_trigger_the_close(self):
        original = self.workspace.execute
        def execute(name, args, stop=None):
            result = original(name, args, stop)
            if name == 'write_file' and result.get('changed') is False:
                result['verified'] = False
            return result
        with patch.object(self.workspace, 'execute', side_effect=execute):
            result, client = self.invoke(self.writes(times=5) + [text_response('Terminé.')])
        self.assertFalse(any(event.get('phase') == 'closing' for event in self.events))
        self.assertEqual(len(client.requests), 6)

    def test_missing_requested_read_remains_incomplete_without_retry(self):
        (self.root / 'informe.txt').write_text('Información que no fue leída.')
        result, client = self.invoke(self.writes() + [final_message('Ya leí el informe.')],
            prompt='Lee informe.txt y crea saludo.txt con Hola.', selected_files=['informe.txt'])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(client.requests), 5)
        self.assertEqual(result['evidence']['missing_reads'], ['informe.txt'])
        self.assertIn('No se obtuvo lectura suficiente', result['text'])
        self.assert_closed_once(client)

    def test_missing_requested_execution_remains_incomplete_without_retry(self):
        source = '       identification division.\n       program-id. hola.\n       procedure division.\n           stop run.\n'
        result, client = self.invoke(self.writes('ejemplo.cob', source) + [final_message('Se ejecutó sin errores.')],
            prompt='Crea ejemplo.cob y pruébalo internamente en COBOL.')
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(client.requests), 5)
        self.assertEqual(result['evidence']['pending_checks'], ['ejemplo.cob'])
        self.assertIn('No se obtuvo una prueba de ejecución', result['text'])
        self.assert_closed_once(client)

    def test_missing_web_sources_remains_incomplete_without_retry(self):
        backend = FakeWeb()
        with patch('agent_engine.WebTools', return_value=backend):
            result, client = self.invoke(self.writes() + [final_message('Busqué en Internet.')],
                prompt='Busca en Internet novedades y crea saludo.txt.', web={'enabled': True})
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(client.requests), 5)
        self.assertEqual(backend.calls, [])
        self.assertIn('No se obtuvieron fuentes web', result['text'])

    def test_search_links_do_not_satisfy_page_reading_during_close(self):
        backend = FakeWeb([search_result()])
        with patch('agent_engine.WebTools', return_value=backend):
            result, client = self.invoke([
                call_response('web_search', {'query': 'noticias', 'max_results': 1}),
                *self.writes(), final_message('Leí todas las páginas.')],
                prompt='Busca en Internet y resume el contenido de la página; crea saludo.txt.',
                web={'enabled': True})
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(client.requests), 6)
        self.assertEqual(len(backend.calls), 1)
        self.assertTrue(result['evidence']['sources'])
        self.assertIn('no se consiguió entregar texto de una página', result['text'])

    def test_cancel_during_close_retains_real_changes(self):
        def cancel(stop):
            stop.set()
            yield {'message': {'content': '{"actions":[]'}}
        result, client = self.invoke(self.writes() + [cancel])
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual((self.root / 'saludo.txt').read_text(), 'Hola')
        self.assertEqual(len(result['changes']), 1)
        self.assertEqual(len(client.requests), 5)


if __name__ == '__main__':
    unittest.main()
