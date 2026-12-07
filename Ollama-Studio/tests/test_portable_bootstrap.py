"""Portable setup contracts with controlled downloads and process fixtures.

No apt, system Python command, Ollama or external network is used by these tests.
The fixture interpreter lives outside PATH, as an implementation detail of tests.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from fixture_executable382 import python_fixture

ROOT = Path(__file__).resolve().parents[1]
CORE = ('uname','dirname','mkdir','mv','rm','rmdir','chmod','mktemp','sha256sum',
        'date','tee','env','getconf','cat','flock')
FIXTURE = r'''
import json, os, pathlib, shutil, sys
name=pathlib.Path(sys.argv[0]).name
args=sys.argv[1:]
state_path=pathlib.Path(os.environ['PORTABLE_FIXTURE_STATE'])
events_path=pathlib.Path(os.environ['PORTABLE_FIXTURE_EVENTS'])
state=json.loads(state_path.read_text())
def event(action):
    keys=('HOME','MAMBA_ROOT_PREFIX','CONDA_PKGS_DIRS','CONDA_ENVS_DIRS','XDG_CACHE_HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','TMPDIR','PIP_CACHE_DIR')
    with events_path.open('a') as f:f.write(json.dumps({'action':action,'args':args,'env':{k:os.environ.get(k) for k in keys}})+'\n')
def save():state_path.write_text(json.dumps(state))
def end(ok=True):raise SystemExit(0 if ok else 1)
if name=='curl':
    event('download')
    target=pathlib.Path(args[args.index('--output')+1])
    if state.get('download_failure'):end(False)
    data=pathlib.Path(os.environ['PORTABLE_FIXTURE_BINARY']).read_bytes()
    if state.get('bad_checksum'):data+=b'\n# corruption\n'
    target.write_bytes(data);end()
if name=='wget':
    event('download')
    target=pathlib.Path(next(v.split('=',1)[1] for v in args if v.startswith('--output-document=')))
    target.write_bytes(pathlib.Path(os.environ['PORTABLE_FIXTURE_BINARY']).read_bytes());end()
if name.startswith('micromamba'):
    if args==['--version']:print('2.10.0');end()
    event('mamba')
    state['spec'] = pathlib.Path(args[args.index('--file')+1]).read_text()
    if state.get('fail_mamba'):end(False)
    prefix=pathlib.Path(args[args.index('--prefix')+1])
    assert '--no-rc' in args and '--override-channels' in args and '--no-shortcuts' in args
    assert args[args.index('--channel')+1]=='https://conda.anaconda.org/conda-forge'
    assert prefix.name=='env' and prefix.parent.name=='.portable'
    (prefix/'bin').mkdir(parents=True,exist_ok=True)
    (prefix/'conda-meta').mkdir(exist_ok=True)
    (prefix/'conda-meta/python.json').write_text('{"name":"python","version":"3.12.12","build":"fixture"}')
    (prefix/'share/tessdata').mkdir(parents=True,exist_ok=True)
    for lang in ('eng','spa'):(prefix/'share/tessdata'/f'{lang}.traineddata').write_bytes(b'fixture')
    for tool in ('python','pdftotext','pdfinfo','pdftoppm','tesseract','git','node','php','zstd','bwrap','prlimit','cobc'):
        shutil.copy2(__file__,prefix/'bin'/tool)
        (prefix/'bin'/tool).chmod(0o755)
    # Simulate micromamba's unconditional private ~/.conda registry write.
    registry=pathlib.Path(os.environ['HOME'])/'.conda/environments.txt'
    registry.parent.mkdir(parents=True,exist_ok=True);registry.write_text(str(prefix)+'\n')
    state['python']=True;state['tools']=True
    if 'create' in args:state['ddgs']=False
    save();end()
if name=='python':
    while args and args[0] in ('-I','-B'):args.pop(0)
    if args[:1]==['-c']:
        code=args[1]
        if "version('ddgs')" in code:end(state.get('ddgs',False))
        if 'data.get("prefix")' in code:
            data=json.loads(pathlib.Path(args[2]).read_text());end(data.get('prefix')==args[3])
        if 'ssl.create_default_context' in code:end(state.get('python',False))
        raise SystemExit('Unknown Python probe '+code)
    if args[:2]==['-m','pip']:
        event('pip')
        assert '--isolated' in args and '--no-user' in args
        assert args[-1]=='ddgs==9.16.1'
        assert args[args.index('--cache-dir')+1]==os.environ['PIP_CACHE_DIR']
        if state.get('fail_pip'):end(False)
        state['ddgs']=True;save();end()
    if args[:1]==['-']:
        event('inventory')
        pathlib.Path(args[2]).write_text(json.dumps({'status':'ready','prefix':args[1],'packages':[{'name':'python','version':'3.12.12-fixture'}]}))
        end()
    raise SystemExit('Unknown Python invocation '+repr(args))
if name=='tesseract' and args==['--list-langs']:
    if not state.get('tools'):end(False)
    print('List of languages:\neng\nspa');end()
if name in ('pdftotext','pdfinfo','pdftoppm','tesseract','git','node','php','zstd','bwrap','prlimit','cobc'):
    print(name+' fixture');end(state.get('tools',False))
raise SystemExit('Unexpected fixture invocation '+name)
'''


class PortableBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='portable-bootstrap-test-')
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.app=self.base/'Studio con espacios';self.app.mkdir()
        self.bin=self.base/'commands';self.bin.mkdir()
        self.state_path=self.base/'state.json';self.events_path=self.base/'events.jsonl'
        self.state={};self.save_state();self.events_path.touch()
        self.fixture=self.base/'fixture'
        self.fixture.write_text(python_fixture(FIXTURE));self.fixture.chmod(0o755)
        fixture_sha=hashlib.sha256(self.fixture.read_bytes()).hexdigest()
        script=(ROOT/'portable_bootstrap.sh').read_text().replace(
            '701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd',fixture_sha)
        (self.app/'portable_bootstrap.sh').write_text(script)
        shutil.copy2(ROOT/'PORTABLE',self.app)
        shutil.copy2(ROOT/'portable-environment.txt',self.app)
        for command in CORE:
            source=shutil.which(command)
            if source:(self.bin/command).symlink_to(source)
        shutil.copy2(self.fixture,self.bin/'curl')
        self.env={**os.environ,'PATH':str(self.bin),
                  'PORTABLE_FIXTURE_STATE':str(self.state_path),
                  'PORTABLE_FIXTURE_EVENTS':str(self.events_path),
                  'PORTABLE_FIXTURE_BINARY':str(self.fixture)}
        for name in ('BASH_ENV','ENV','PYTHONPATH','PYTHONHOME'):self.env.pop(name,None)
    def save_state(self):self.state_path.write_text(json.dumps(self.state))
    def events(self):return [json.loads(line) for line in self.events_path.read_text().splitlines()]
    def run_script(self,*args):
        return subprocess.run(['/bin/bash',str(self.app/'portable_bootstrap.sh'),*args],env=self.env,capture_output=True,text=True,timeout=15)
    def install(self):
        result=self.run_script('--repair')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        return result

    def test_first_setup_without_host_python_and_all_writes_contained(self):
        self.assertFalse((self.bin/'python3').exists())
        original_home=self.env.get('HOME')
        self.install()
        self.assertEqual(self.env.get('HOME'),original_home)
        actions=self.events();self.assertEqual([e['action'] for e in actions],['download','mamba','pip','inventory'])
        for event in actions[1:]:
            for key,value in event['env'].items():
                self.assertTrue(Path(value).is_relative_to(self.app/'.portable'),(key,value))
        registry=self.app/'.portable/home/.conda/environments.txt'
        self.assertEqual(registry.read_text().strip(),str(self.app/'.portable/env'))
        status=json.loads((self.app/'.portable/logs/setup.json').read_text())
        self.assertEqual(status['status'],'ready');self.assertFalse(status['global_changes'])
        self.assertFalse((self.app/'.portable/setup.lock').exists())

    def test_ready_repeated_start_does_not_download_or_reinstall(self):
        self.install();before=self.events()
        for mode in ('--repair','--check','--offline'):
            result=self.run_script(mode)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(self.events(),before)

    def test_check_is_readonly_and_offline_never_downloads(self):
        for mode in ('--check','--offline'):
            result=self.run_script(mode)
            self.assertEqual(result.returncode,2)
            self.assertFalse((self.app/'.portable').exists())
        self.assertFalse(self.events())

    def test_checksum_mismatch_never_executes_download(self):
        self.state['bad_checksum']=True;self.save_state()
        result=self.run_script()
        self.assertEqual(result.returncode,1)
        self.assertIn('SHA256',result.stderr)
        self.assertEqual([e['action'] for e in self.events()],['download'])
        self.assertFalse((self.app/'.portable/bin/micromamba').exists())
        self.assertEqual(json.loads((self.app/'.portable/logs/setup.json').read_text())['status'],'failed')

    def test_failed_pip_retries_without_reinstalling_environment(self):
        self.state['fail_pip']=True;self.save_state()
        result=self.run_script();self.assertEqual(result.returncode,1)
        self.assertFalse((self.app/'.portable/setup.lock').exists())
        state=json.loads(self.state_path.read_text());state['fail_pip']=False
        self.state=state;self.save_state();self.install()
        self.assertEqual(sum(e['action']=='download' for e in self.events()),1)
        self.assertEqual(sum(e['action']=='mamba' for e in self.events()),1)
        self.assertEqual(sum(e['action']=='pip' for e in self.events()),2)

    def test_failed_conda_never_marks_ready(self):
        self.state['fail_mamba']=True;self.save_state()
        result=self.run_script();self.assertEqual(result.returncode,1)
        self.assertFalse((self.app/'.portable/logs/environment.json').exists())
        self.assertEqual(json.loads((self.app/'.portable/logs/setup.json').read_text())['status'],'failed')

    def test_active_installer_blocks_concurrent_setup(self):
        lock=self.app/'.portable/setup.lock';lock.mkdir(parents=True)
        (lock/'pid').write_text(str(os.getpid())+'\n')
        result=self.run_script();self.assertEqual(result.returncode,1)
        self.assertFalse(self.events());self.assertTrue(lock.exists())

    def test_symlinked_portable_root_is_rejected_without_writes(self):
        outside=self.base/'outside';outside.mkdir()
        (self.app/'.portable').symlink_to(outside,target_is_directory=True)
        result=self.run_script();self.assertEqual(result.returncode,1)
        self.assertFalse(list(outside.iterdir()));self.assertFalse(self.events())

    def test_symlinked_downloads_is_rejected(self):
        outside=self.base/'outside';outside.mkdir()
        (self.app/'.portable').mkdir();(self.app/'.portable/downloads').symlink_to(outside,target_is_directory=True)
        result=self.run_script();self.assertEqual(result.returncode,1)
        self.assertFalse(list(outside.iterdir()))

    def test_bundled_verified_bootstrap_works_without_downloader(self):
        (self.bin/'curl').unlink()
        (self.app/'bootstrap').mkdir()
        shutil.copy2(self.fixture,self.app/'bootstrap/micromamba-linux-64')
        self.install()
        self.assertNotIn('download',[e['action'] for e in self.events()])

    def test_wget_fallback(self):
        (self.bin/'curl').unlink();shutil.copy2(self.fixture,self.bin/'wget')
        self.install()
        download=next(e for e in self.events() if e['action']=='download')
        self.assertIn('--https-only',download['args'])
        self.assertIn('--no-config',download['args'])

    def test_missing_downloader_is_actionable_and_never_uses_apt(self):
        (self.bin/'curl').unlink()
        result=self.run_script();self.assertEqual(result.returncode,1)
        self.assertIn('curl o wget',result.stderr)
        self.assertFalse(self.events())

    def test_moved_prefix_does_not_claim_offline_ready(self):
        self.install()
        inventory=self.app/'.portable/logs/environment.json'
        data=json.loads(inventory.read_text());data['prefix']='/previous/location/env'
        inventory.write_text(json.dumps(data))
        before=self.events()
        result=self.run_script('--offline');self.assertEqual(result.returncode,2)
        self.assertEqual(self.events(),before)

    def test_repair_does_not_touch_an_active_runtime(self):
        import fcntl
        run=self.app/'.portable/run';run.mkdir(parents=True)
        with (run/'studio.lock').open('a') as handle:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result=self.run_script()
        self.assertEqual(result.returncode,1);self.assertFalse(self.events())
        self.assertIn('ejecución',result.stderr)

    def test_move_is_detected_before_trying_a_broken_python(self):
        self.install()
        marker=self.app/'.portable/logs/environment.prefix'
        marker.write_text('/previous/location/env\n')
        self.state=json.loads(self.state_path.read_text());self.state['python']=False;self.save_state()
        before=self.events()
        for mode in ('--offline','--check'):
            result=self.run_script(mode)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('movió',result.stderr)
        self.assertEqual(self.events(),before)

    def test_relocation_rebuilds_broken_python_preserves_everything_else(self):
        self.install()
        private=self.app/'.portable'
        previous_env=private/'env';(previous_env/'original-environment.txt').write_text('old runtime')
        model=private/'models/model.bin';model.parent.mkdir();model.write_bytes(b'model-preserved')
        history=private/'data/history.json';history.write_text('{"user":"preserved"}')
        project=self.app/'projects/example.txt';project.parent.mkdir();project.write_text('project preserved')
        outside=self.base/'previous-location';outside.mkdir();(outside/'important.txt').write_text('untouched')
        (private/'logs/environment.prefix').write_text(str(outside)+'\n')
        self.state=json.loads(self.state_path.read_text());self.state['python']=False;self.save_state()
        result=self.install()
        backups=list(private.glob('env-before-move-*'))
        self.assertEqual(len(backups),1)
        self.assertEqual((backups[0]/'runtime/original-environment.txt').read_text(),'old runtime')
        self.assertFalse((previous_env/'original-environment.txt').exists())
        self.assertEqual(model.read_bytes(),b'model-preserved')
        self.assertEqual(history.read_text(),'{"user":"preserved"}')
        self.assertEqual(project.read_text(),'project preserved')
        self.assertEqual((outside/'important.txt').read_text(),'untouched')
        self.assertEqual((private/'logs/environment.prefix').read_text().strip(),str(previous_env))
        self.assertIn('espacio adicional',result.stdout)
        report=json.loads((private/'logs/setup.json').read_text())
        self.assertEqual(report['relocation_backup'],str(backups[0]))
        mambas=[e for e in self.events() if e['action']=='mamba']
        self.assertEqual(len(mambas),2);self.assertIn('create',mambas[-1]['args'])
        self.assertTrue(all(str(outside) not in e['args'] for e in mambas))

    def test_relocation_retry_keeps_one_backup_and_resumes_new_prefix(self):
        self.install()
        private=self.app/'.portable'
        (private/'logs/environment.prefix').write_text('/old/location/env\n')
        self.state=json.loads(self.state_path.read_text());self.state.update(python=False,fail_mamba=True);self.save_state()
        failed=self.run_script('--repair');self.assertEqual(failed.returncode,1)
        backup=list(private.glob('env-before-move-*'));self.assertEqual(len(backup),1)
        self.assertTrue((backup[0]/'runtime/bin/python').exists())
        self.assertEqual((private/'logs/environment.prefix').read_text().strip(),str(private/'env'))
        self.state=json.loads(self.state_path.read_text());self.state['fail_mamba']=False;self.save_state()
        self.install()
        self.assertEqual(list(private.glob('env-before-move-*')),backup)

    def test_relocation_refuses_rebuild_while_runtime_active(self):
        import fcntl
        self.install()
        private=self.app/'.portable'
        (private/'logs/environment.prefix').write_text('/old/location/env\n')
        with (private/'run/studio.lock').open('a') as handle:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            failed=self.run_script('--repair')
        self.assertEqual(failed.returncode,1)
        self.assertTrue((private/'env/bin/python').exists())
        self.assertFalse(list(private.glob('env-before-move-*')))

    def test_check_while_runtime_active_is_readonly(self):
        import fcntl
        self.install()
        lock=self.app/'.portable/run/studio.lock'
        before=self.events()
        inventory=self.app/'.portable/logs/environment.json'
        report=self.app/'.portable/logs/setup.json'
        before_times=(inventory.stat().st_mtime_ns,report.stat().st_mtime_ns)
        with lock.open('a') as handle:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result=self.run_script('--check')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(self.events(),before)
        self.assertEqual(before_times,(inventory.stat().st_mtime_ns,report.stat().st_mtime_ns))

    def test_fresh_base_omits_expensive_extras_and_extended_restores_them(self):
        self.install()
        spec=json.loads(self.state_path.read_text())['spec']
        self.assertIn('python=3.12',spec)
        for package in ('tesseract=', 'git=', 'php='):
            self.assertNotIn('\n'+package,spec)
        result=self.run_script('--repair','--ocr')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        spec=json.loads(self.state_path.read_text())['spec']
        self.assertIn('\ntesseract=',spec)
        self.assertNotIn('\nphp=',spec)
        result=self.run_script('--repair','--developer-tools')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        spec=json.loads(self.state_path.read_text())['spec']
        for package in ('tesseract=', 'git=', 'php='):
            self.assertIn('\n'+package,spec)
        self.assertEqual(self.run_script('--offline').returncode,0)

    def test_changing_profile_rebuilds_and_keeps_existing_data(self):
        prepared=self.run_script('--repair','--extra-tools')
        self.assertEqual(prepared.returncode,0,prepared.stdout+prepared.stderr)
        private=self.app/'.portable'
        (private/'data/sentinel').write_text('conservar')
        result=self.run_script('--profile','base')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual((private/'data/sentinel').read_text(),'conservar')
        self.assertEqual((private/'logs/install.profile').read_text().strip(),'base')
        self.assertTrue(list(private.glob('env-before-profile-*/runtime/bin/python')))
        spec=json.loads(self.state_path.read_text())['spec']
        self.assertNotIn('\nphp=',spec)
        self.assertEqual(self.run_script('--offline').returncode,0)

    def test_missing_private_php_triggers_repair(self):
        result=self.run_script('--repair','--extra-tools')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        php=self.app/'.portable/env/bin/php';php.unlink()
        self.assertEqual(self.run_script('--check').returncode,2)
        self.install()
        self.assertTrue(php.is_file())
        mambas=[e for e in self.events() if e['action']=='mamba']
        self.assertEqual(len(mambas),2)
        self.assertIn('install',mambas[-1]['args'])

    def test_dependency_spec_change_repairs_existing_private_environment(self):
        self.install()
        spec=self.app/'portable-environment.txt'
        spec.write_text(spec.read_text()+'\n# new dependency generation\n')
        self.assertEqual(self.run_script('--offline').returncode,2)
        self.install()
        mambas=[e for e in self.events() if e['action']=='mamba']
        self.assertEqual(len(mambas),2)
        self.assertIn('install',mambas[-1]['args'])
        self.assertEqual(self.run_script('--offline').returncode,0)


if __name__=='__main__':unittest.main()
