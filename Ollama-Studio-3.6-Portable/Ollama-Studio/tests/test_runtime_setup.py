"""First-run orchestration and confined archive extraction; no live downloads."""
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import runtime_setup as setup


def archive(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as tar:
        for name, kind, content in entries:
            member = tarfile.TarInfo(name)
            member.mode = 0o755 if name.endswith('ollama') else 0o644
            if kind == 'file':
                raw = content.encode()
                member.size = len(raw)
                tar.addfile(member, io.BytesIO(raw))
            else:
                member.type = {'link':tarfile.SYMTYPE,'hard':tarfile.LNKTYPE,'fifo':tarfile.FIFOTYPE,'dir':tarfile.DIRTYPE}[kind]
                member.linkname = content
                tar.addfile(member)
    output.seek(0)
    return output


class RuntimeSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_only_local_http_endpoints_allowed(self):
        self.assertEqual(setup.endpoint('http://localhost:11435'), ('127.0.0.1',11435))
        self.assertEqual(setup.endpoint('http://[::1]:11434'), ('::1',11434))
        for url in ['https://example.com','http://192.168.1.1','http://127.0.0.1/a',
                    'http://user:password@localhost:11434','http://localhost:11434/?secret=x',
                    'http://localhost:11434/#x','http://localhost:99999','http://localhost:0']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                setup.endpoint(url)

    def test_binary_lookup_preserves_existing_installation(self):
        with patch('runtime_setup.shutil.which', return_value='/usr/bin/ollama'):
            self.assertEqual(setup.executable(self.root), Path('/usr/bin/ollama'))
        local = self.root/'runtime/ollama/bin/ollama'
        local.parent.mkdir(parents=True)
        local.write_text('fixture')
        local.chmod(0o700)
        with patch('runtime_setup.shutil.which', return_value=None):
            self.assertEqual(setup.executable(self.root), local)

    def test_official_architecture_names_and_rocm_only_for_amd64(self):
        self.assertEqual(setup.archive_names('x86_64'), ['ollama-linux-amd64.tar.zst'])
        self.assertEqual(len(setup.archive_names('x86_64', True)), 2)
        self.assertEqual(setup.archive_names('aarch64', True), ['ollama-linux-arm64.tar.zst'])
        with self.assertRaises(ValueError):
            setup.archive_names('unknown')

    def test_extracts_files_and_internal_library_links(self):
        stream = archive([('./','dir',''),('bin/ollama','file','binary'),('lib/ollama/libx.so.1','file','library'),
                          ('lib/ollama/libx.so','link','libx.so.1')])
        result = setup.extract_archive(stream, self.root/'unpack')
        self.assertEqual((self.root/'unpack/lib/ollama/libx.so').read_text(),'library')
        self.assertTrue(os.access(self.root/'unpack/bin/ollama',os.X_OK))
        self.assertEqual(result['bytes'],13)

    def test_rejects_paths_links_special_files_and_duplicates(self):
        cases = [[('../outside','file','x')],[('/outside','file','x')],[('link','link','../../outside')],
                 [('pipe','fifo','')],[('one','file','a'),('one','file','b')],
                 [('link','link','inside'),('link/overwrite','file','x')]]
        for index, entries in enumerate(cases):
            with self.subTest(entries=entries), self.assertRaises((ValueError,OSError)):
                setup.extract_archive(archive(entries),self.root/str(index))
        self.assertFalse((self.root.parent/'outside').exists())

    def test_extract_never_writes_through_existing_symlink(self):
        dest=self.root/'stage';dest.mkdir()
        external=self.root/'external';external.mkdir()
        (dest/'link').symlink_to(external,target_is_directory=True)
        with self.assertRaises(ValueError):
            setup.extract_archive(archive([('link/secret','file','blocked')]),dest)
        self.assertFalse((external/'secret').exists())

    def test_limits_total_unpacked_bytes(self):
        with self.assertRaises(ValueError):
            setup.extract_archive(archive([('large','file','x'*20)]),self.root/'stage',byte_limit=10)

    def test_link_chain_and_cycles_rejected_in_either_order(self):
        (self.root/'outside.txt').write_text('private')
        links=[('a','link','.'),('b','link','a/../outside.txt')]
        for index, entries in enumerate([links,list(reversed(links)),[('a','link','b'),('b','link','a')]]):
            with self.subTest(entries=entries), self.assertRaises((ValueError,OSError)):
                setup.extract_archive(archive(entries),self.root/('stage'+str(index)))
        self.assertEqual((self.root/'outside.txt').read_text(),'private')

    def test_install_is_noop_for_existing_binary_or_active_api(self):
        with patch('runtime_setup.executable',return_value=Path('/usr/bin/ollama')), patch('runtime_setup.download') as download:
            self.assertFalse(setup.install(root=self.root))
            download.assert_not_called()
        with patch('runtime_setup.executable',return_value=None), patch('runtime_setup.local_api',return_value={'models':[]}), patch('runtime_setup.download') as download:
            self.assertFalse(setup.install(root=self.root))
            download.assert_not_called()
        self.assertFalse((self.root/'runtime').exists())

    def test_ready_server_is_not_restarted(self):
        with patch('runtime_setup.local_api',return_value={'models':[]}), patch('runtime_setup.subprocess.Popen') as process:
            self.assertTrue(setup.ensure_server(root=self.root))
            process.assert_not_called()

    def test_user_runtime_starts_bound_to_loopback_without_proxy(self):
        with patch('runtime_setup.local_api',side_effect=[None,{'models':[]}]), \
             patch('runtime_setup.executable',return_value=self.root/'bin/ollama'), \
             patch('runtime_setup._system_service',return_value=False), \
             patch('runtime_setup.subprocess.Popen') as process, \
             patch.dict(os.environ,{'OLLAMA_HOST':'0.0.0.0:11434','HTTPS_PROXY':'https://proxy.invalid'}):
            self.assertTrue(setup.ensure_server(root=self.root))
            options=process.call_args.kwargs
            self.assertEqual(options['env']['OLLAMA_HOST'],'127.0.0.1:11434')
            self.assertNotIn('HTTPS_PROXY',options['env'])
            self.assertTrue(options['start_new_session'])

    def test_system_service_failure_does_not_start_second_instance(self):
        with patch('runtime_setup.local_api',return_value=None), patch('runtime_setup.executable',return_value=Path('/usr/bin/ollama')), \
             patch('runtime_setup._system_service',return_value=True), patch('runtime_setup.sys.stdin.isatty',return_value=False), \
             patch('runtime_setup.subprocess.Popen') as process:
            with self.assertRaisesRegex(ValueError,'servicio'):
                setup.ensure_server(root=self.root)
            process.assert_not_called()

    def test_offline_never_prompts_or_downloads_model(self):
        with patch('runtime_setup.local_api') as api, patch('builtins.input') as prompt, patch('runtime_setup.pull_model') as pull:
            setup.initial_model(setup.DEFAULT_URL,offline=True,root=self.root)
            api.assert_not_called();prompt.assert_not_called();pull.assert_not_called()

    def test_existing_models_are_reused(self):
        with patch('runtime_setup.local_api',return_value={'models':[{'name':'local:7b'}]}), patch('runtime_setup.pull_model') as pull:
            setup.initial_model(setup.DEFAULT_URL,root=self.root)
            pull.assert_not_called()
        with patch('runtime_setup.local_api',return_value={'models':[{'name':'qwen2.5-coder:7b'}]}), patch('runtime_setup.pull_model') as pull:
            setup.initial_model(setup.DEFAULT_URL,root=self.root,model='qwen2.5-coder:7b')
            pull.assert_not_called()

    def test_first_choice_downloads_once_and_decline_is_remembered(self):
        with patch('runtime_setup.local_api',return_value={'models':[]}), patch('runtime_setup.sys.stdin.isatty',return_value=True), \
             patch('builtins.input',return_value='n') as prompt, patch('runtime_setup.pull_model') as pull:
            setup.initial_model(setup.DEFAULT_URL,root=self.root)
            setup.initial_model(setup.DEFAULT_URL,root=self.root)
            self.assertEqual(prompt.call_count,1)
            pull.assert_not_called()
        with patch('runtime_setup.local_api',return_value={'models':[]}), patch('runtime_setup.pull_model') as pull:
            setup.initial_model(setup.DEFAULT_URL,root=self.root,model='qwen2.5-coder:7b')
            pull.assert_called_once_with(setup.DEFAULT_URL,'qwen2.5-coder:7b')


if __name__=='__main__':
    unittest.main()
