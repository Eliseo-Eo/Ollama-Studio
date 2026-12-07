"""Portable lifecycle/installation boundaries using local servers and processes.

No NVIDIA device, Ollama model inference or public model downloads are simulated
as a successful live installation. Fixtures specifically test orchestration.
"""
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

import portable_runtime as runtime
from fixture_executable382 import python_fixture


FAKE_OLLAMA = r'''
import json,os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
base=Path(os.environ['HOME']);(base/'.ollama').mkdir(parents=True,exist_ok=True)
(base/'.ollama/test-key').write_text('private fixture key')
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def do_GET(self):
  raw=json.dumps({'models':[]}).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
HTTPServer(('127.0.0.1',int(os.environ['OLLAMA_HOST'].rsplit(':',1)[1])),Handler).serve_forever()
'''


class PortableRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='portable-runtime-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'Studio con espacios'
        self.root.mkdir()
        (self.root/'PORTABLE').write_text('test portable')
        self.paths = runtime.layout(self.root)

    def make_binary(self, code=FAKE_OLLAMA):
        binary = self.paths['binary']
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text(python_fixture(code))
        binary.chmod(0o700)
        return binary

    def free_port(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            return sock.getsockname()[1]

    def test_all_automatic_data_paths_inside_application(self):
        for key in ('base','models','data','home','cache','config','tmp','logs','run','downloads','project'):
            self.assertTrue(self.paths[key].is_relative_to(self.root))
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        self.paths['models'].rmdir()
        self.paths['models'].symlink_to(outside)
        with self.assertRaises(runtime.PortableError):
            runtime.layout(self.root)
        self.assertEqual(list(outside.iterdir()), [])

    def test_all_managed_children_have_private_home_and_parent_environment_unchanged(self):
        fake_home = str(Path(self.temp.name) / 'real-user-home')
        with patch.dict(os.environ, {'HOME': fake_home, 'STUDIO_USER_HOME':fake_home, 'OLLAMA_MODELS':'/outside/models',
                                    'OLLAMA_HOST':'0.0.0.0:11434', 'HTTPS_PROXY':'http://configured-proxy', 'HTTP_PROXY':'http://unwanted-http-proxy',
                                    'PYTHONPATH':'/foreign/python', 'OLLAMA_ORIGINS':'*'}):
            before = dict(os.environ)
            ollama = runtime.child_environment(self.paths,11437,ollama=True)
            app = runtime.child_environment(self.paths,11437)
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(app['HOME'],str(self.paths['home']))
            self.assertEqual(app['STUDIO_USER_HOME'],fake_home)
            self.assertEqual(ollama['HOME'],str(self.paths['home']))
            self.assertEqual(ollama['OLLAMA_MODELS'],str(self.paths['models']))
            self.assertEqual(ollama['OLLAMA_HOST'],'127.0.0.1:11437')
            self.assertEqual(ollama['OLLAMA_NO_CLOUD'],'1')
            self.assertEqual(app['STUDIO_PORTABLE_OLLAMA'],'http://127.0.0.1:11437')
            self.assertNotIn('PYTHONPATH',app)
            self.assertEqual(ollama['HTTPS_PROXY'],'http://configured-proxy')
            self.assertNotIn('HTTP_PROXY',ollama)
            self.assertNotIn('OLLAMA_ORIGINS',ollama)
            for key in ('TMPDIR','TMP','TEMP','XDG_CACHE_HOME','XDG_CONFIG_HOME','CUDA_CACHE_PATH',
                        'TRITON_CACHE_DIR','TORCHINDUCTOR_CACHE_DIR','NUMBA_CACHE_DIR','MESA_SHADER_CACHE_DIR'):
                self.assertTrue(Path(ollama[key]).is_relative_to(self.paths['base']))
                self.assertTrue(Path(app[key]).is_relative_to(self.paths['base']))

    def test_private_php_does_not_inherit_host_configuration_paths(self):
        with patch.dict(os.environ, {'PHPRC':'/host/php/php.ini',
                                     'PHP_INI_SCAN_DIR':'/host/php/conf.d:/other/php'}):
            before=dict(os.environ)
            for is_ollama in (False,True):
                child=runtime.child_environment(self.paths,11435,ollama=is_ollama)
                self.assertNotIn('PHPRC',child)
                self.assertNotIn('PHP_INI_SCAN_DIR',child)
                self.assertTrue(child['PATH'].startswith(str(self.paths['base']/'env/bin')))
            self.assertEqual(dict(os.environ),before)

    def test_port_choice_skips_existing_service_without_contacting_or_killing_it(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));sock.listen()
            first=sock.getsockname()[1]
            chosen=runtime.choose_port(first)
            self.assertNotEqual(chosen,first)
            self.assertEqual(sock.getsockname()[1],first)
        for port in (0,80,65536):
            with self.assertRaises(runtime.PortableError):runtime.choose_port(port)

    def test_lock_blocks_second_launch_and_releases(self):
        with runtime.InstanceLock(self.paths):
            with self.assertRaises(runtime.AlreadyRunning):
                with runtime.InstanceLock(self.paths):pass
        with runtime.InstanceLock(self.paths):pass

    def test_active_installer_prevents_runtime_start(self):
        lock=self.paths['base']/'setup.lock';lock.mkdir()
        (lock/'pid').write_text(str(os.getpid()))
        with self.assertRaises(runtime.PortableError):
            with runtime.InstanceLock(self.paths):pass

    def test_identity_checks_reject_pid_reuse_and_unrelated_record(self):
        own=runtime.process_identity(os.getpid())
        self.assertTrue(runtime.identity_matches(own))
        self.assertFalse(runtime.identity_matches({**own,'start_ticks':'0'}))
        self.assertFalse(runtime.identity_matches(None))
        self.assertFalse(runtime.identity_matches({'pid':None,'uid':os.getuid()}))

    def test_supervisor_starts_private_ollama_checks_ownership_and_reaps_it(self):
        self.make_binary()
        with socket.socket() as unrelated:
            unrelated.bind(('127.0.0.1',0));unrelated.listen()
            with runtime.InstanceLock(self.paths),runtime.Supervisor(self.paths) as supervisor:
                port=supervisor.start_ollama(unrelated.getsockname()[1])
                self.assertNotEqual(port,unrelated.getsockname()[1])
                child=supervisor.children[0]
                self.assertTrue(runtime.process_listens(child.pid,port))
                self.assertFalse(runtime.process_listens(os.getpid(),port))
                self.assertEqual(runtime.verify_owned_ollama(self.paths,supervisor.record),f'http://127.0.0.1:{port}')
                self.assertTrue((self.paths['home']/'.ollama/test-key').is_file())
                self.assertTrue((self.paths['run']/'instance.json').is_file())
            self.assertIsNotNone(child.poll())
            self.assertFalse((self.paths['run']/'instance.json').exists())
            self.assertGreater(unrelated.fileno(),-1)

    def test_supervisor_cleanup_runs_on_error(self):
        self.make_binary()
        child=None
        with self.assertRaises(RuntimeError):
            with runtime.Supervisor(self.paths) as supervisor:
                supervisor.start_ollama(self.free_port())
                child=supervisor.children[0]
                raise RuntimeError('Fixture interruption')
        self.assertIsNotNone(child.poll())

    def test_stop_does_not_touch_unrelated_process(self):
        process=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],start_new_session=True)
        try:
            record={'app_root':str(self.root),'supervisor':runtime.process_identity(process.pid),'children':[]}
            runtime.atomic_json(self.paths['run']/'instance.json',record)
            self.assertIsNone(runtime.owned_instance(self.paths))
            self.assertFalse(runtime.stop_instance(self.paths))
            self.assertIsNone(process.poll())
        finally:
            process.terminate();process.wait(timeout=5)

    def test_orphan_cleanup_checks_child_command_and_reaps_only_this_copy(self):
        binary=self.make_binary('import time;time.sleep(30)')
        child=subprocess.Popen([str(binary),'serve'],start_new_session=True)
        other=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],start_new_session=True)
        try:
            time.sleep(.05)
            state={'app_root':str(self.root),'supervisor':None,
                   'children':[{'role':'ollama','identity':runtime.process_identity(child.pid)},
                               {'role':'ollama','identity':runtime.process_identity(other.pid)}]}
            runtime.atomic_json(self.paths['run']/'instance.json',state)
            self.assertEqual(len(runtime.owned_child_records(self.paths,state)),1)
            self.assertTrue(runtime.stop_instance(self.paths))
            child.wait(timeout=3)
            self.assertIsNone(other.poll())
        finally:
            for process in (child,other):
                if process.poll() is None:process.terminate()
                process.wait(timeout=5)

    def test_stop_command_closes_real_supervisor_and_its_owned_server(self):
        self.make_binary()
        driver=self.root/'portable_runtime.py'
        driver.write_text("import sys,time\nsys.path.insert(0,"+repr(str(Path(runtime.__file__).parent))+")\nfrom portable_runtime import layout,InstanceLock,Supervisor\np=layout("+repr(str(self.root))+")\ntry:\n with InstanceLock(p),Supervisor(p) as s:\n  s.start_ollama("+str(self.free_port())+")\n  while True:time.sleep(.1)\nexcept KeyboardInterrupt:pass\n")
        owner=subprocess.Popen([sys.executable,str(driver)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            deadline=time.monotonic()+6
            state=None
            while time.monotonic()<deadline:
                state=runtime.owned_instance(self.paths)
                if state and state.get('ollama_url'):break
                time.sleep(.03)
            self.assertIsNotNone(state)
            child=next(entry for entry in state['children'] if entry['role']=='ollama')['identity']
            self.assertEqual(runtime.process_identity(child['pid']),child)
            self.assertTrue(runtime.stop_instance(self.paths))
            owner.wait(timeout=5)
            self.assertFalse(runtime.identity_matches(child))
        finally:
            if owner.poll() is None:owner.terminate()
            owner.wait(timeout=5)

    def test_catalogue_selection_is_explicit_and_rejects_cloud_or_shell_input(self):
        from portable_catalog import CATALOG
        self.assertEqual(runtime.selection_tokens('2, 4 2'),[CATALOG[1]['tag'],CATALOG[3]['tag']])
        self.assertEqual(runtime.selection_tokens('0'),[])
        self.assertEqual(runtime.selection_tokens('11 14'),[CATALOG[10]['tag'],CATALOG[13]['tag']])
        for bad in ('15','qwen:cloud','2; rm -rf /','https://example.com/model','0 1'):
            with self.assertRaises(runtime.PortableError):runtime.selection_tokens(bad)

    def test_no_tty_never_downloads_automatically(self):
        with patch('portable_runtime.local_api',return_value={'models':[]}), \
             patch('portable_runtime.display_catalogue') as display, \
             patch('portable_runtime.sys.stdin.isatty',return_value=False), \
             patch('portable_runtime.pull_model') as pull:
            runtime.choose_models(self.paths,'http://127.0.0.1:11435')
            display.assert_called_once();pull.assert_not_called()

    def test_offline_rejects_missing_model_without_download(self):
        with patch('portable_runtime.local_api',return_value={'models':[]}),patch('portable_runtime.pull_model') as pull:
            with self.assertRaises(runtime.PortableError):
                runtime.choose_models(self.paths,'http://127.0.0.1:11435',offline=True,explicit=['2'])
            pull.assert_not_called()

    def test_existing_model_does_not_contact_download_endpoint(self):
        model={'name':'qwen2.5-coder:3b','size':123}
        with patch('portable_runtime.local_api',return_value={'models':[model]}),patch('portable_runtime.http.client.HTTPConnection') as conn:
            self.assertEqual(runtime.pull_model('http://127.0.0.1:11435',model['name'],self.paths),model)
            conn.assert_not_called()

    def test_archive_checksum_verified_before_any_install(self):
        data=b'fixture official asset'
        info={'url':'https://github.com/ollama/ollama/releases/download/v1/file','bytes':len(data),'version':'fixture',
              'sha256':hashlib.sha256(data).hexdigest()}
        def response():
            result=io.BytesIO(data);result.status=200;result.headers={'Content-Length':str(len(data))};return result
        target=self.paths['downloads']/'fixture'
        with patch('portable_runtime.urllib.request.build_opener') as build:
            build.return_value.open.return_value=response()
            runtime.download_archive(info,target)
            self.assertEqual(target.read_bytes(),data)
        with patch('portable_runtime.urllib.request.build_opener') as build:
            runtime.download_archive(info,target)
            build.assert_not_called()
        target.unlink()
        with patch('portable_runtime.urllib.request.build_opener') as build:
            build.return_value.open.return_value=response()
            with self.assertRaises(runtime.PortableError):runtime.download_archive({**info,'sha256':'0'*64},target)
            self.assertFalse(target.exists())
            self.assertFalse(self.paths['ollama'].exists())

    def test_partial_archive_resume_and_range_ignored_both_preserve_integrity(self):
        data=b'complete pinned archive fixture'
        info={'url':'https://github.com/ollama/ollama/releases/download/v1/asset','bytes':len(data),
              'version':'fixture','sha256':hashlib.sha256(data).hexdigest()}
        for status in (206,200):
            with self.subTest(status=status):
                target=self.paths['downloads']/('resume-'+str(status))
                target.write_bytes(data[:8])
                body=data[8:] if status==206 else data
                response=io.BytesIO(body);response.status=status
                response.headers={'Content-Length':str(len(body))}
                if status==206:response.headers['Content-Range']=f'bytes 8-{len(data)-1}/{len(data)}'
                with patch('portable_runtime.urllib.request.build_opener') as build:
                    build.return_value.open.return_value=response
                    runtime.download_archive(info,target)
                    request=build.return_value.open.call_args.args[0]
                    self.assertEqual(request.get_header('Range'),'bytes=8-')
                    self.assertEqual(target.read_bytes(),data)

    def test_https_redirect_cannot_downgrade_or_change_host(self):
        handler=runtime.SecureRedirect()
        req=urllib.request.Request('https://github.com/ollama/ollama/releases/download/v1/asset')
        for target in ('http://github.com/x','https://attacker.example/x','https://user:pass@github.com/x'):
            with self.assertRaises(runtime.PortableError):handler.redirect_request(req,None,302,'',{},target)

    def test_pinned_assets_and_offline_missing_runtime(self):
        for architecture in ('x86_64','aarch64'):
            info=runtime.release_info(architecture)
            self.assertEqual(len(info['sha256']),64)
            self.assertTrue(info['url'].startswith('https://github.com/ollama/ollama/releases/download/'+runtime.OLLAMA_VERSION+'/'))
        with patch('portable_runtime.download_archive') as download:
            with self.assertRaises(runtime.PortableError):runtime.install_ollama(self.paths,offline=True)
            download.assert_not_called()

    def test_confined_archive_install_and_offline_reuse(self):
        raw=io.BytesIO()
        with tarfile.open(fileobj=raw,mode='w') as tar:
            binary=tarfile.TarInfo('bin/ollama');content=b'#!/bin/sh\nexit 0\n';binary.size=len(content);binary.mode=0o755
            tar.addfile(binary,io.BytesIO(content))
        data=raw.getvalue()
        info={'version':'fixture-v1','arch':'amd64','name':'fixture.tar.zst','url':'https://github.com/ollama/ollama/releases/download/fixture/asset',
              'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        zstd=self.paths['base']/'env/bin/zstd';zstd.parent.mkdir(parents=True)
        zstd.write_text('#!/bin/bash\ncat "${@: -1}"\n');zstd.chmod(0o700)
        def download(_info,target):target.write_bytes(data)
        disk=shutil.disk_usage(self.root)._replace(free=20*1024**3)
        with patch('portable_runtime.release_info',return_value=info), \
             patch('portable_runtime.download_archive',side_effect=download) as fetch, \
             patch('portable_runtime.shutil.disk_usage',return_value=disk):
            self.assertTrue(runtime.install_ollama(self.paths))
            self.assertTrue(self.paths['binary'].is_file())
            self.assertTrue(runtime.installed_ollama(self.paths))
            self.assertFalse(runtime.install_ollama(self.paths,offline=True))
            fetch.assert_called_once()
            self.paths['binary'].write_text('tampered')
            self.assertFalse(runtime.installed_ollama(self.paths))
            with self.assertRaises(runtime.PortableError):runtime.install_ollama(self.paths,offline=True)

    def test_successful_pull_is_verified_against_actual_local_catalogue(self):
        models=[]
        owner=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                data=json.dumps({'models':models}).encode();self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            def do_POST(self):
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.assertEqual(payload['model'],'qwen2.5-coder:3b')
                models.append({'name':payload['model'],'size':1900000000})
                data=b'{"status":"pulling","completed":10,"total":20}\n{"status":"success"}\n'
                self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            lines=[]
            model=runtime.pull_model(f'http://127.0.0.1:{server.server_port}','qwen2.5-coder:3b',self.paths,emit=lines.append)
            self.assertEqual(model['size'],1900000000)
            self.assertTrue(any('50%' in line for line in lines))
            self.assertTrue(any('Descarga verificada' in line for line in lines))
        finally:server.shutdown();server.server_close();thread.join()

    def test_check_does_not_create_folders_or_contact_network(self):
        untouched=Path(self.temp.name)/'empty';untouched.mkdir()
        with patch('portable_runtime.urllib.request.build_opener') as net:
            info=runtime.report(runtime.layout(untouched,create=False))
            self.assertFalse(info['python_exists']);self.assertFalse(info['ollama_verified'])
            net.assert_not_called()
        self.assertEqual(list(untouched.iterdir()),[])


if __name__=='__main__':unittest.main()
