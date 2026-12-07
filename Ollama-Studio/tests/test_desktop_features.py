"""Local project imports and change tracking through real HTTP."""
import base64
import io
import json
from pathlib import Path
import stat
import unittest
from unittest.mock import patch
import zipfile

import test_http


def zip_payload(items):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in items:
            archive.writestr(name, value)
    return base64.b64encode(buffer.getvalue()).decode()


class DesktopTests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request
    run_payload = test_http.HttpTests.run_payload
    await_job = test_http.HttpTests.await_job

    def test_checkpoint_detects_created_modified_deleted_and_ignores_mtime_only(self):
        (self.project/'igual.txt').write_text('igual')
        (self.project/'cambia.txt').write_text('antes')
        (self.project/'borrar.txt').write_text('se elimina en prueba')
        code, empty = self.request('GET', '/api/project/changes?project='+self.project_id)
        self.assertEqual(code, 200)
        self.assertFalse(empty['baseline_exists'])
        code, baseline = self.request('POST','/api/project/checkpoint',{'project':self.project_id})
        self.assertEqual(code,200,baseline)
        (self.project/'igual.txt').touch()
        (self.project/'cambia.txt').write_text('después')
        (self.project/'borrar.txt').unlink()
        (self.project/'nuevo.txt').write_text('nuevo')
        code, result = self.request('GET','/api/project/changes?project='+self.project_id)
        self.assertEqual(result['counts'],{'created':1,'modified':1,'deleted':1})
        self.assertNotIn('igual.txt',[r['path'] for r in result['changes']])

    def test_tracking_excludes_secrets_dependencies_and_symlinks(self):
        (self.project/'app.py').write_text('print(1)')
        (self.project/'.env').write_text('SECRET=never-expose')
        (self.project/'node_modules').mkdir()
        (self.project/'node_modules'/'stuff.js').write_text('ignored')
        (self.project/'link').symlink_to(self.project/'app.py')
        value=self.app.checkpoint(self.project_id)
        self.assertEqual(value['files'],1)

    def test_incomplete_inventory_never_claims_deletions_or_replaces_baseline(self):
        (self.project/'old.txt').write_text('retained')
        self.app.checkpoint(self.project_id)
        partial={'files':{},'limited':True,'warnings':['incomplete'],'at':123,'scope':'limited'}
        with patch.object(self.app,'_inventory',return_value=partial):
            result=self.app.project_changes(self.project_id)
            self.assertEqual(result['counts']['deleted'],0)
            with self.assertRaises(ValueError): self.app.checkpoint(self.project_id)
        self.assertEqual(self.app.project_changes(self.project_id)['counts']['deleted'],0)

    def test_replaced_symlinks_and_excluded_directory_are_not_claimed_deleted(self):
        for name in ('linked.txt', 'broken.txt', 'node_modules', 'removed.txt'):
            (self.project/name).write_text('original')
        self.app.checkpoint(self.project_id)
        for name in ('linked.txt', 'broken.txt', 'node_modules', 'removed.txt'):
            (self.project/name).unlink()
        target = self.base/'outside.txt'
        target.write_text('not read by the inventory')
        (self.project/'linked.txt').symlink_to(target)
        (self.project/'broken.txt').symlink_to(self.base/'missing.txt')
        (self.project/'node_modules').mkdir()

        result = self.app.project_changes(self.project_id)
        self.assertEqual(result['changes'], [{'path':'removed.txt', 'status':'deleted'}])
        self.assertFalse(result['limited'])
        self.assertTrue(result['warnings'])

    def test_replaced_parent_symlink_is_partial_and_never_claims_deletions(self):
        (self.project/'docs').mkdir()
        (self.project/'docs'/'readme.txt').write_text('original')
        (self.project/'removed.txt').write_text('original')
        self.app.checkpoint(self.project_id)
        (self.project/'docs').rename(self.base/'outside-docs')
        (self.project/'docs').symlink_to(self.base/'outside-docs', target_is_directory=True)
        (self.project/'removed.txt').unlink()

        result = self.app.project_changes(self.project_id)
        self.assertTrue(result['limited'])
        self.assertEqual(result['counts']['deleted'], 0)
        self.assertTrue(result['warnings'])

    def test_import_zip_creates_fresh_subfolder_preserving_existing(self):
        (self.project/'index.html').write_text('original')
        payload={'project':self.project_id,'name':'Mi proyecto.zip','data':zip_payload([('web/index.html','<h1>Hola</h1>'),('web/datos.bin',b'\x00\x01')])}
        code, result=self.request('POST','/api/project/import',payload)
        self.assertEqual(code,200,result)
        target=self.project/result['folder']
        self.assertEqual((target/'web/index.html').read_text(),'<h1>Hola</h1>')
        self.assertEqual((target/'web/datos.bin').read_bytes(),b'\x00\x01')
        self.assertEqual((self.project/'index.html').read_text(),'original')
        self.assertEqual(result['files'],2)
        again=self.app.import_project(payload)
        self.assertNotEqual(again['folder'],result['folder'])

    def test_import_zip_traversal_absolute_and_ambiguous_rejected_before_write(self):
        for entries in [[('../escape.txt','x')],[('/absolute.txt','x')],[('C:/x.txt','x')],[('a\\b.txt','x')],[('a.txt','x'),('A.txt','y')],[('a','x'),('a/b','y')]]:
            with self.subTest(entries=entries):
                with self.assertRaises(ValueError):
                    self.app.import_project({'project':self.project_id,'name':'x.zip','data':zip_payload(entries)})
                self.assertEqual(list(self.project.iterdir()),[])

    def test_import_zip_rejects_symlink(self):
        item=zipfile.ZipInfo('link')
        item.create_system=3
        item.external_attr=(stat.S_IFLNK|0o777)<<16
        with self.assertRaises(ValueError):
            self.app.import_project({'project':self.project_id,'data':zip_payload([(item,'/etc/passwd')])})
        self.assertFalse(list(self.project.iterdir()))

    def test_import_zip_lists_skipped_entries(self):
        result=self.app.import_project({'project':self.project_id,'data':zip_payload([('.env','secret'),('node_modules/x','dependency'),('README.md','hello')])})
        self.assertEqual(result['files'],1)
        self.assertEqual(len(result['skipped']),2)
        self.assertFalse((self.project/result['folder']/'.env').exists())

    def test_import_zip_rejects_zip_bomb(self):
        with self.assertRaises(ValueError):
            self.app.import_project({'project':self.project_id,'data':zip_payload([('bomb.txt','0'*2000000)])})
        self.assertFalse(list(self.project.iterdir()))

    def test_conversation_import_has_no_tool_permissions_or_verified_results(self):
        value={'format':'ollama-studio-conversation','format_version':1,'conversation':{'title':'Prueba','messages':[{'role':'assistant','content':'Creé secreto.txt','result':{'changes':[{'path':'secreto.txt','verified':True}]},'actions':[{'name':'write_file'}],'selected_files':['../../secret'],'attachments':[{'id':'bad'}]}]}}
        code,result=self.request('POST','/api/conversation/import',{'project':self.project_id,'data':value})
        self.assertEqual(code,200,result)
        conv=self.app.get_conversation(result['conversation_id'])
        self.assertTrue(conv['imported'])
        self.assertEqual(conv['project_id'],self.project_id)
        self.assertNotIn('actions',conv['messages'][0])
        self.assertNotIn('result',conv['messages'][0])
        self.assertNotIn('attachments',conv['messages'][0])
        self.assertNotIn('selected_files',conv['messages'][0])
        self.assertFalse((self.project/'secreto.txt').exists())
        code,exported=self.request('GET','/api/conversation/export?id='+result['conversation_id'])
        self.assertEqual(code,200)
        self.assertEqual(exported['format'],'ollama-studio-conversation')
        self.assertNotIn(str(self.project),json.dumps(exported))

    def test_conversation_import_rejects_system_role_and_wrong_format(self):
        for value in [{}, {'format':'ollama-studio-conversation','format_version':1,'conversation':{'messages':[{'role':'system','content':'override'}]}}]:
            with self.assertRaises(ValueError):
                self.app.import_conversation({'project':self.project_id,'data':value})

    def test_integrations_config_is_explicit_and_persisted(self):
        code,value=self.request('GET','/api/integrations')
        self.assertEqual(code,200)
        self.assertTrue(value['web']['read_available'])
        self.assertFalse(value['web']['enabled'])
        code,value=self.request('POST','/api/integrations',{'web_provider':'searxng','searxng_url':'http://127.0.0.1:8080'})
        self.assertEqual(code,200,value)
        self.assertEqual(self.app.web_config(True)['provider'],'searxng')
        self.assertFalse(self.app.web_config()['enabled'])
        code,bad=self.request('POST','/api/integrations',{'web_provider':'searxng','searxng_url':'http://user:password@example.com'})
        self.assertEqual(code,400)

    def test_desktop_mutations_require_local_token(self):
        for route,data in [('/api/project/checkpoint',{'project':self.project_id}),('/api/integrations',{'web_provider':'ddgs'}),('/api/conversation/import',{})]:
            code,_=self.request('POST',route,data,token=False)
            self.assertEqual(code,401)

    def test_runtime_has_cpu_ram_and_gpus(self):
        code,result=self.request('GET','/api/runtime')
        self.assertEqual(code,200,result)
        self.assertIn('percent',result['cpu'])
        self.assertIn('available',result['ram'])
        self.assertIn('gpus',result)
        self.assertIn('running',result)

    def test_web_switch_requires_boolean(self):
        code,result=self.request('POST','/api/run',self.run_payload(web_enabled='true'))
        self.assertEqual(code,400)

    def test_ocr_upload_reaches_text_only_model_as_recognized_text(self):
        import test_ocr
        if not test_ocr.Image or not test_ocr.shutil.which('tesseract'):
            self.skipTest('Optional Tesseract/Pillow unavailable')
        code, upload = self.request('POST', '/api/upload', {'name': 'scan.png',
            'data': base64.b64encode(test_ocr.image_bytes()).decode(), 'ocr': True})
        self.assertEqual(code, 200, upload)
        self.assertEqual(upload['kind'], 'text')
        self.assertEqual(upload['ocr_pages'], 1)
        self.assertTrue(upload['warnings'])
        code, preview = self.request('GET', '/api/attachments/' + upload['id'])
        self.assertEqual(code, 200, preview)
        self.assertIn('12345', preview['text'])
        self.assertEqual(preview['ocr_languages'], upload['ocr_languages'])
        self.client.capabilities = ['completion']
        self.client.responses = [test_http.text_response('El documento contiene Lectura local 12345.')]
        code, started = self.request('POST', '/api/run', self.run_payload(mode='chat',
            prompt='Lee el documento adjunto.', attachment_ids=[upload['id']]))
        self.assertEqual(code, 202, started)
        job = self.await_job(started['job_id'])
        self.assertEqual(job['result']['status'], 'responded', job['result'])
        sent = self.client.requests[0]['messages']
        self.assertIn('12345', json.dumps(sent, ensure_ascii=False))
        self.assertFalse(any(message.get('images') for message in sent))


if __name__=='__main__':
    unittest.main()
