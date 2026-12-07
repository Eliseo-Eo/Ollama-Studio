import json
from pathlib import Path
import sqlite3
from unittest.mock import patch
import unittest

from applied_research import research_spec
import test_http


class ProjectOperations380Tests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request
    run_payload = test_http.HttpTests.run_payload
    await_job = test_http.HttpTests.await_job

    def test_sqlite_query_export_and_file_unchanged(self):
        database = self.project/'datos.sqlite'
        with sqlite3.connect(database) as conn:
            conn.execute('create table fruta (nombre text, piezas integer)')
            conn.execute('insert into fruta values (?, ?)', ('pera', 3))
        original = database.read_bytes()
        body = {'project': self.project_id, 'path': 'datos.sqlite', 'sql': 'select * from fruta'}
        code, result = self.request('POST','/api/project/sqlite', body)
        self.assertEqual(code, 200, result)
        self.assertEqual(result['rows'], [['pera', 3]])
        code, result = self.request('POST','/api/project/sqlite', {**body, 'format': 'csv'})
        self.assertEqual(code, 200, result)
        self.assertEqual(self.request('GET',result['url'])[1].splitlines(), [b'nombre,piezas',b'pera,3'])
        self.assertEqual(self.request('POST','/api/project/sqlite',{**body,'sql':'delete from fruta'})[0],400)
        self.assertEqual(database.read_bytes(), original)

    def test_file_move_trash_restore_and_preview(self):
        path = self.project/'index.html'
        path.write_text('<h1>Vista</h1><script src="app.js"></script>')
        (self.project/'app.js').write_text('document.title = "Vista";')
        endpoint = f'/api/file?project={self.project_id}&path=index.html'
        _, opened = self.request('GET',endpoint)
        payload = {'project':self.project_id,'path':'index.html','sha256':opened['sha256']}
        _, preview = self.request('POST','/api/project/preview',payload)
        self.assertIn(b'<h1>Vista</h1>',self.request('GET',preview['url'])[1])
        script = preview['url'].rsplit('/',1)[0]+'/app.js'
        self.assertIn(b'document.title',self.request('GET',script)[1])
        code,result=self.request('POST','/api/project/file-action',{**payload,'action':'move','destination':'principal.html'})
        self.assertEqual(code,200,result)
        self.assertFalse(path.exists())
        code,result=self.request('POST','/api/project/file-action',{**payload,'path':'principal.html','action':'trash'})
        self.assertEqual(code,200,result)
        self.assertFalse((self.project/'principal.html').exists())
        _, contents=self.request('GET',f'/api/project/trash?project={self.project_id}')
        self.assertEqual(contents['files'][0]['id'], result['change_id'])
        code, restored=self.request('POST','/api/restore',{'project':self.project_id,'change_id':result['change_id']})
        self.assertEqual(code,200,restored)
        self.assertIn('<h1>Vista</h1>',(self.project/'principal.html').read_text())

    def test_project_memory_is_visible_to_the_model(self):
        memory = 'El proyecto usa métrica CANDIL.'
        self.assertEqual(self.request('POST','/api/project/memory',{'project':self.project_id,'memory':memory})[0],200)
        self.client.responses = [test_http.text_response('Gracias.')]
        code, started = self.request('POST','/api/run',self.run_payload(mode='chat',prompt='Recuerda el proyecto.'))
        self.assertEqual(code,202,started)
        self.await_job(started['job_id'])
        self.assertIn(memory, json.dumps(self.client.requests[0],ensure_ascii=False))

    def test_reviews_selected_python_with_verified_line_numbers(self):
        (self.project/'calculo.py').write_text('def sumar(a,b):\n    return a-b\n')
        self.client.responses=[test_http.text_response(json.dumps({
            'summary':'El cálculo usa resta.', 'findings':[
                {'line':2,'description':'Cambia resta por suma.'},
                {'line':999,'description':'Línea inexistente.'}]}))]
        code,started=self.request('POST','/api/run',self.run_payload(
            mode='plan',prompt='Encuentra el error lógico.',selected_files=['calculo.py']))
        self.assertEqual(code,202,started)
        result=self.await_job(started['job_id'])['result']
        self.assertIn('calculo.py:2',result['text'])
        self.assertNotIn('999',result['text'])
        self.assertEqual(result['changes'],[])

    def test_resume_queues_read_only_progress_but_never_replays_write(self):
        from ollama_studio import App, Job, atomic_json
        conv_id = '5' * 32
        self.app.save_conversation({'id':conv_id,'title':'Recuperación','project_id':self.project_id,'messages':[]})
        state_dir = self.app.state_dir
        waiting = Job('6'*32,conv_id,'pending-query',state_dir/'jobs')
        waiting.resume_request = self.run_payload(conversation_id=conv_id,mode='chat',prompt='Continúa.')
        waiting.emit({'type':'action','name':'web_read','status':'success'})
        writing = Job('7'*32,conv_id,'pending-write',state_dir/'jobs')
        writing.resume_request = self.run_payload(conversation_id=conv_id,prompt='Crea prueba.txt.')
        writing.emit({'type':'action','name':'write_file','status':'running'})
        recovered = App(state_dir,self.client,self.project)
        self.assertEqual(len(recovered.resume_queue),1)
        self.assertEqual(recovered.resume_queue[0][0]['prompt'],'Continúa.')
        self.client.responses = [test_http.text_response('Continuado.')]
        recovered.resume_pending()
        import time
        deadline=time.monotonic()+3
        while recovered.active_job and time.monotonic()<deadline:
            time.sleep(.02)
        self.assertFalse(recovered.active_job)
        self.assertEqual(self.client.requests[-1]['messages'][-1]['content'],'Continúa.')

    def test_applied_research_reads_once_and_creates_valid_python(self):
        self.client.responses = [test_http.text_response(json.dumps({
            'code':'for n in range(1, 4):\n    print(n)',
            'explanation':'range excluye el límite superior.'}))]
        def fetch(_, tool, args, **kwargs):
            self.assertEqual(tool,'web_read')
            self.assertTrue(args['url'].startswith('https://docs.python.org/'))
            return {'ok':True,'verified':True,'url':args['url'],'title':'Python',
                    'text':'The range() Function: The given end point is never part of the generated sequence.'}
        prompt = 'Investiga en Internet cómo funciona el bucle for en Python. Después crea ejemplo_for.py con range(1, 4).'
        with patch('web_tools.WebTools.execute', autospec=True, side_effect=fetch) as reader:
            code, started=self.request('POST','/api/run',self.run_payload(prompt=prompt,web_enabled=True))
            self.assertEqual(code,202,started)
            result=self.await_job(started['job_id'])['result']
        self.assertEqual(reader.call_count,1)
        self.assertEqual(result['status'],'verified',result)
        self.assertEqual((self.project/'ejemplo_for.py').read_text(),'for n in range(1, 4):\n    print(n)\n')
        self.assertEqual(result['evidence']['sources'][0]['title'],'Python')
        self.assertIsNone(research_spec(prompt,web=False,local_sources=False))
        automatic = research_spec('Crea ejemplo_for.py con un bucle for de Python.', web=True, local_sources=False)
        self.assertTrue(automatic['urls'][0].startswith('https://docs.python.org/'))
