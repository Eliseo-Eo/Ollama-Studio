"""Regression tests for real source reading, exports, recovery and restoration."""
import base64
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import urlencode
import zipfile

import test_http
from attachments import extract_attachment
from document_exports import render_document
from ollama_studio import App, Job
from workspace_tools import Workspace


class ProHttpTests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request
    run_payload = test_http.HttpTests.run_payload
    await_job = test_http.HttpTests.await_job

    def test_selected_file_contents_are_sent_without_relying_on_model_search(self):
        (self.project / 'biografia.txt').write_text('Guillermo nació en Arandas. La clave documental es NARANJA-438.')
        self.client.responses = [test_http.text_response('El documento describe a Guillermo y menciona Arandas.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='plan', prompt='Dime qué dice este archivo.', selected_files=['biografia.txt']))
        self.assertEqual(code, 202)
        done = self.await_job(started['job_id'])
        self.assertIn('NARANJA-438', json.dumps(self.client.requests[0], ensure_ascii=False))
        self.assertIn('biografia.txt', done['result']['evidence']['files_read'])
        self.assertTrue(done['result']['evidence']['reads'][0]['complete'])
        self.assertEqual(done['result']['changes'], [])
        self.assertNotIn('No se registraron', done['result']['text'])

    def test_named_file_is_resolved_and_read_before_model(self):
        (self.project / 'informe.txt').write_text('Dato irrepetible: AZUL-721.')
        self.client.responses = [test_http.text_response('Leí el informe.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='plan', prompt='Lee informe.txt y resume su contenido.'))
        self.assertEqual(code, 202)
        done = self.await_job(started['job_id'])
        self.assertIn('AZUL-721', json.dumps(self.client.requests[0]))
        self.assertEqual(done['result']['evidence']['files_read'], ['informe.txt'])

    def test_empty_prompt_with_selected_file_is_valid(self):
        (self.project / 'notas.txt').write_text('Contenido seleccionado sin instrucción adicional.')
        self.client.responses = [test_http.text_response('Estas son las notas.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='chat', prompt='', selected_files=['notas.txt']))
        self.assertEqual(code, 202, started)
        done = self.await_job(started['job_id'])
        self.assertNotEqual(done['result']['status'], 'error')

    def test_explicit_path_does_not_select_other_files_with_same_name(self):
        for folder in ['uno', 'dos']:
            (self.project / folder).mkdir()
            (self.project / folder / 'app.py').write_text('print("' + folder + '")')
        ws = self.app.workspace(self.project_id)
        self.assertEqual(self.app.named_files(ws, 'Lee uno/app.py y explica.'), ['uno/app.py'])
        self.assertEqual(self.app.named_files(ws, 'Lee app.py y explica.'), [])

    def test_chat_followup_keeps_attachment_text_available(self):
        code, uploaded = self.request('POST', '/api/upload', {'name':'fuente.txt', 'data':base64.b64encode(b'Codigo de referencia: LIMA-752.').decode()})
        self.client.responses = [test_http.text_response('Recibido.'), test_http.text_response('LIMA-752.')]
        _, first = self.request('POST', '/api/run', self.run_payload(mode='chat', prompt='Lee este texto.', attachment_ids=[uploaded['id']]))
        self.await_job(first['job_id'])
        code, next_job = self.request('POST', '/api/run', self.run_payload(mode='chat', prompt='¿Cuál era el código?', conversation_id=first['conversation_id'], request_id='followup'))
        self.assertEqual(code, 202)
        self.await_job(next_job['job_id'])
        self.assertIn('LIMA-752', json.dumps(self.client.requests[-1]))

    def test_selected_traversal_is_rejected_before_model(self):
        code, error = self.request('POST', '/api/run', self.run_payload(selected_files=['../fuera.txt']))
        self.assertEqual(code, 400)
        self.assertEqual(self.client.requests, [])

    def test_office_document_view_and_binary_download(self):
        content = '# Biografía\nGuillermo enseña programación en Arandas.'
        raw = render_document('docx', title='Biografía', content=content)['data']
        (self.project / 'biografia.docx').write_bytes(raw)
        query = urlencode({'project': self.project_id, 'path': 'biografia.docx'})
        code, doc = self.request('GET', '/api/file?' + query)
        self.assertEqual(code, 200)
        self.assertEqual(doc['kind'], 'document')
        self.assertFalse(doc['editable'])
        self.assertIn('Arandas', doc['content'])
        code, downloaded = self.request('GET', '/api/download?' + query)
        self.assertEqual(downloaded, raw)

    def test_exported_docx_xlsx_pdf_are_downloadable_real_documents(self):
        for fmt in ['docx', 'xlsx', 'pdf', 'md', 'txt', 'csv']:
            with self.subTest(fmt=fmt):
                code, exported = self.request('POST', '/api/export', {'format': fmt, 'title': 'Informe de prueba', 'content': '# Resumen\nLa información se refiere a México y programación.\n\n| Nombre | Cantidad |\n| --- | --- |\n| Arandas | 12 |'})
                self.assertEqual(code, 200, exported)
                code, raw = self.request('GET', exported['url'])
                self.assertEqual(code, 200)
                if fmt in {'docx','xlsx'}:
                    self.assertTrue(zipfile.is_zipfile(io.BytesIO(raw)))
                elif fmt == 'pdf':
                    self.assertTrue(raw.startswith(b'%PDF-'))
                extracted = extract_attachment(exported['name'], raw)
                self.assertIn('Arandas', extracted['text'])

    def test_attachment_preview_reports_real_text(self):
        value = 'El alumno presentó su proyecto de redes.'
        code, attached = self.request('POST', '/api/upload', {'name': 'datos.txt', 'data': base64.b64encode(value.encode()).decode()})
        self.assertEqual(code, 200)
        code, viewed = self.request('GET', '/api/attachments/' + attached['id'])
        self.assertEqual(viewed['text'], value)
        self.assertFalse(viewed['preview_truncated'])

    def test_restore_checks_latest_hash_and_preserves_external_edits(self):
        path = self.project / 'app.txt'
        path.write_text('Versión original')
        ws = self.app.workspace(self.project_id)
        ws.read_full('app.txt')
        change = ws.execute('write_file', {'path': 'app.txt', 'content': 'Cambio del agente'})
        path.write_text('Cambio externo')
        code, error = self.request('POST', '/api/restore', {'project': self.project_id, 'change_id': change['change_id']})
        self.assertEqual(code, 400)
        self.assertEqual(path.read_text(), 'Cambio externo')
        path.write_text('Cambio del agente')
        code, restored = self.request('POST', '/api/restore', {'project': self.project_id, 'change_id': change['change_id']})
        self.assertEqual(code, 200, restored)
        self.assertEqual(path.read_text(), 'Versión original')
        self.assertEqual(Path(restored['backup']).read_text(), 'Cambio del agente')

    def test_project_zip_keeps_files_and_excludes_credentials_and_dependencies(self):
        (self.project / 'app.py').write_text('print("hola")')
        (self.project / '.env').write_text('PASSWORD=secret')
        (self.project / 'node_modules').mkdir()
        (self.project / 'node_modules' / 'library.js').write_text('large dependency')
        code, raw = self.request('GET', '/api/project/export?' + urlencode({'project': self.project_id}))
        self.assertEqual(code, 200)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(z.namelist(), ['app.py'])
            self.assertEqual(z.read('app.py'), b'print("hola")')

    def test_project_zip_does_not_silently_drop_files_after_400(self):
        for i in range(403):
            (self.project / f'f{i:03}.txt').write_text(str(i))
        archive = self.app.project_archive(self.project_id)
        with zipfile.ZipFile(io.BytesIO(archive['data'])) as z:
            self.assertEqual(len(z.namelist()), 403)
            self.assertEqual(z.read('f402.txt'), b'402')

    def test_model_probe_measures_real_read_edit_without_touching_project(self):
        def copy_source(stop):
            result = json.loads(self.client.requests[-1]['messages'][-1]['content'])
            value = result.get('tool_result')
            source = (value if isinstance(value, dict) else result)['text']
            yield from test_http.text_response(test_http.envelope([('write_file', {'path':'resultado.txt','content':source})]))
        self.client.responses = [
            test_http.text_response('Prueba local lista.'),
            test_http.text_response(test_http.envelope([('read_file', {'path':'referencia.txt'})])),
            copy_source,
            test_http.text_response(test_http.envelope([('read_file', {'path':'resultado.txt'})])),
            test_http.text_response(test_http.envelope([('replace_text', {'path':'resultado.txt','old':'ORIGINAL','new':'VERIFICADO'})])),
            test_http.text_response(test_http.envelope([('read_file', {'path':'resultado.txt'})])),
            test_http.text_response(test_http.envelope(message='Comprobado.')),
        ]
        code, started = self.request('POST','/api/models/probe', {'model':'fixture:3b','options':{'num_ctx':8192}})
        self.assertEqual(code,202,started)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            _, probe=self.request('GET','/api/model-probes/'+started['id'])
            if probe['done']:break
            time.sleep(.02)
        self.assertTrue(probe['done'])
        self.assertTrue(probe['result']['success'], probe)
        self.assertTrue(probe['result']['tools_verified'])
        self.assertGreater(probe['result']['speed'],0)
        self.assertEqual(list(self.project.iterdir()),[])
        self.assertNotIn('think',self.client.requests[0])

    def test_completed_jobs_remain_idempotent_after_restart(self):
        self.client.responses = [test_http.text_response('Hola.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='chat', prompt='Hola'))
        self.await_job(started['job_id'])
        replacement = App(self.app.state_dir, self.client, initial_project=self.project)
        reused = replacement.start_run(self.run_payload(mode='chat', prompt='Hola'))
        self.assertTrue(reused['reused'])
        self.assertEqual(reused['job_id'], started['job_id'])
        self.assertEqual(len(self.client.requests), 1)

    def test_interrupted_task_recovers_actual_writes_without_rerunning(self):
        cid, jid = 'recovery-conversation', 'recovery-job'
        self.app.save_conversation({'id': cid, 'project_id': self.project_id, 'title': 'Prueba', 'messages': [{'role': 'user','content': 'Crea un archivo.'}]})
        job = Job(jid, cid, 'recovery-request', self.app.state_dir / 'jobs')
        job.persist()
        ws = Workspace(self.project, self.app.state_dir, job_id=jid)
        ws.execute('write_file', {'path': 'hecho.txt', 'content': 'Ya guardado'})
        replacement = App(self.app.state_dir, self.client, initial_project=self.project)
        recovered = replacement.jobs[jid]
        self.assertTrue(recovered.done)
        self.assertTrue(recovered.result['interrupted'])
        self.assertEqual(recovered.result['changes'][0]['path'], 'hecho.txt')
        self.assertEqual((self.project / 'hecho.txt').read_text(), 'Ya guardado')
        self.assertEqual(self.client.requests, [])


class WorkspaceReadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio-pro-file-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.ws = Workspace(self.root, Path(self.temp.name) / 'state')

    def test_search_file_path_and_find_name_are_distinct(self):
        (self.root / 'biografia.txt').write_text('María es ingeniera. Vive en Arandas.')
        names = self.ws.execute('find_files', {'query': 'BIOGRAFIA'})
        self.assertEqual(names['matches'][0]['path'], 'biografia.txt')
        found = self.ws.execute('search_text', {'path': 'biografia.txt', 'query': 'Arandas'})
        self.assertEqual(len(found['matches']), 1)
        absent = self.ws.execute('search_text', {'path': 'biografia.txt', 'query': 'biografia'})
        self.assertEqual(absent['matches'], [])
        self.assertIn('María', self.ws.execute('read_file', {'path': 'biografia.txt'})['text'])

    def test_utf16_text_is_read_correctly(self):
        (self.root / 'notas.txt').write_bytes('Información: niño y programación.'.encode('utf-16'))
        self.assertIn('programación', self.ws.execute('read_file', {'path': 'notas.txt'})['text'])

    def test_export_replace_and_restore_real_docx(self):
        first = self.ws.execute('export_document', {'format': 'docx', 'path': 'reporte.docx', 'content': 'Versión inicial'})
        raw = (self.root / 'reporte.docx').read_bytes()
        # A different task must read the document before replacing it.
        ws = Workspace(self.root, self.ws.state_dir)
        with self.assertRaisesRegex(ValueError, 'leerlo'):
            ws.execute('export_document', {'format': 'docx', 'path': 'reporte.docx', 'content': 'Versión segunda'})
        ws.execute('read_document', {'path': 'reporte.docx'})
        changed = ws.execute('export_document', {'format': 'docx', 'path': 'reporte.docx', 'content': 'Versión segunda'})
        self.assertIn('segunda', ws.read_full('reporte.docx')['content'])
        ws.restore(changed['change_id'])
        self.assertEqual((self.root / 'reporte.docx').read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()
