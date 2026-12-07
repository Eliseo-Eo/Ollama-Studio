"""Real process and filesystem regressions for Portable 3.6 recovery/removal."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

import portable_runtime as runtime
import portable_uninstall as removal
from identity_fixture382 import prepared


class PortableLifecycle36Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='studio-lifecycle36-')
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.root=self.base/'Ollama-Studio con espacios'
        prepared(self.root)
        self.paths=runtime.layout(self.root)
        self.outside=self.base/'trabajo externo';self.outside.mkdir()
        (self.outside/'conservar.txt').write_text('trabajo externo intacto')

    def uninstall(self, *, keep_projects=False):
        plans = removal.UninstallPlans()
        plan = plans.issue(self.root, keep_projects=keep_projects)
        return plans.consume(plan['operation_id'], self.root, str(self.root), keep_projects)

    def sleeper(self, **kwargs):
        process=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'],**kwargs)
        def cleanup():
            if process.poll() is None:process.kill()
            process.wait(timeout=5)
        self.addCleanup(cleanup)
        return process

    def test_supervisor_closes_descendant_after_leader_exit(self):
        unrelated=self.sleeper(start_new_session=True)
        pidfile=self.root/'descendant.pid'
        script='import subprocess,sys,pathlib; p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]); pathlib.Path(sys.argv[1]).write_text(str(p.pid))'
        with runtime.Supervisor(self.paths) as supervisor:
            leader=supervisor.launch([sys.executable,'-c',script,str(pidfile)],runtime.child_environment(self.paths,11435),role='studio')
            leader.wait(timeout=5)
            child_pid=int(pidfile.read_text())
            identity=runtime.process_identity(child_pid)
            self.assertIsNotNone(identity)
            self.assertTrue(any(x['identity']['pid']==child_pid for x in runtime.owned_process_records(self.paths,supervisor.record)))
        self.assertFalse(runtime.identity_matches(identity))
        self.assertIsNone(unrelated.poll())
        self.assertFalse((self.paths['run']/'instance.json').exists())

    def test_killed_supervisor_state_still_identifies_marker_descendants(self):
        token='a'*64
        env={**os.environ,'STUDIO_PORTABLE_ROOT':str(self.root),'STUDIO_INSTANCE_TOKEN':token}
        child=self.sleeper(env=env,start_new_session=True)
        time.sleep(.03)
        state={'app_root':str(self.root),'instance_token':token,'supervisor':None,'children':[]}
        runtime.atomic_json(self.paths['run']/'instance.json',state)
        self.assertTrue(runtime.stop_instance(self.paths))
        child.wait(timeout=3)
        self.assertFalse((self.paths['run']/'instance.json').exists())

    def test_unrelated_python_c_argument_cannot_impersonate_supervisor_or_child(self):
        for role, filename in [('supervisor','portable_runtime.py'),('studio','ollama_studio.py'),('ollama','.portable/ollama/bin/ollama')]:
            with self.subTest(role=role):
                process=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)',str(self.root/filename),'serve'],start_new_session=True)
                try:
                    identity=runtime.process_identity(process.pid)
                    state={'app_root':str(self.root),'supervisor':identity if role=='supervisor' else None,
                           'children':[] if role=='supervisor' else [{'role':role,'identity':identity}]}
                    runtime.atomic_json(self.paths['run']/'instance.json',state)
                    self.assertIsNone(runtime.owned_instance(self.paths))
                    self.assertFalse(runtime.owned_child_records(self.paths,state))
                    self.assertFalse(runtime.stop_instance(self.paths))
                    self.assertIsNone(process.poll())
                finally:
                    process.terminate();process.wait(timeout=5)

    def archive_fixture(self):
        source=io.BytesIO()
        with tarfile.open(fileobj=source,mode='w') as archive:
            entry=tarfile.TarInfo('bin/ollama');data=b'#!/bin/sh\nexit 0\n'
            entry.size=len(data);entry.mode=0o755;archive.addfile(entry,io.BytesIO(data))
        data=source.getvalue()
        info={'version':'fixture-v2','arch':'amd64','name':'fixture.tar.zst','url':'https://github.com/ollama/ollama/releases/download/fixture/asset','bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        zstd=self.paths['base']/'env/bin/zstd';zstd.parent.mkdir(parents=True)
        zstd.write_text('#!/bin/bash\ncat "${@: -1}"\n');zstd.chmod(0o700)
        return data,info

    def test_engine_repair_replaces_only_engine_and_preserves_old_copy(self):
        self.paths['ollama'].mkdir()
        (self.paths['ollama']/'broken.txt').write_text('original incompleto')
        (self.paths['models']/'model.bin').write_bytes(b'modelo')
        (self.paths['data']/'history.json').write_text('{"saved": true}')
        data,info=self.archive_fixture()
        disk=shutil.disk_usage(self.root)._replace(free=20*1024**3)
        with patch('portable_runtime.release_info',return_value=info),patch('portable_runtime.shutil.disk_usage',return_value=disk),patch('portable_runtime.download_archive',side_effect=lambda _info,target:target.write_bytes(data)):
            self.assertTrue(runtime.install_ollama(self.paths,repair=True))
            self.assertTrue(runtime.installed_ollama(self.paths))
        backups=list(self.paths['base'].glob('ollama-before-repair-*/runtime/broken.txt'))
        self.assertEqual(len(backups),1);self.assertEqual(backups[0].read_text(),'original incompleto')
        self.assertEqual((self.paths['models']/'model.bin').read_bytes(),b'modelo')
        self.assertTrue(json.loads((self.paths['data']/'history.json').read_text())['saved'])

    def test_failed_repair_download_keeps_existing_engine(self):
        self.paths['ollama'].mkdir();old=self.paths['ollama']/'original';old.write_text('keep')
        self.archive_fixture()
        disk=shutil.disk_usage(self.root)._replace(free=20*1024**3)
        with patch('portable_runtime.shutil.disk_usage',return_value=disk),patch('portable_runtime.download_archive',side_effect=runtime.PortableError('download failed')):
            with self.assertRaises(runtime.PortableError):runtime.install_ollama(self.paths,repair=True)
        self.assertEqual(old.read_text(),'keep')
        self.assertFalse(list(self.paths['base'].glob('ollama-before-repair-*')))

    def test_manifest_paths_are_relative_and_never_trusted_for_deletion(self):
        runtime.write_install_manifest(self.paths)
        manifest=json.loads((self.paths['base']/'install-manifest.json').read_text())
        self.assertFalse(manifest['global_changes']);self.assertEqual(manifest['managed_installation'],'.portable')
        manifest['managed_installation']=str(self.outside)
        runtime.atomic_json(self.paths['base']/'install-manifest.json',manifest)
        self.uninstall(keep_projects=True)
        self.assertFalse(self.paths['base'].exists())
        self.assertTrue((self.outside/'conservar.txt').is_file())

    def test_preview_does_not_modify_files_or_stop_processes(self):
        token='b'*64
        child=self.sleeper(env={**os.environ,'STUDIO_PORTABLE_ROOT':str(self.root),'STUDIO_INSTANCE_TOKEN':token})
        result=removal.plan(self.root,keep_projects=True)
        self.assertEqual(result['remove'],[str(self.paths['base'])])
        self.assertIsNone(child.poll());self.assertTrue(self.paths['base'].is_dir())
        self.assertFalse((self.root/'.studio-uninstalling').exists())

    def test_keep_projects_removes_dependencies_and_data_but_keeps_work(self):
        work=self.paths['project']/'my-code.py';work.write_text('print("keep")')
        (self.paths['cache']/'outside').symlink_to(self.outside,target_is_directory=True)
        self.uninstall(keep_projects=True)
        self.assertEqual(work.read_text(),'print("keep")')
        self.assertFalse(self.paths['base'].exists())
        self.assertTrue((self.root/'INICIAR.sh').is_file())
        self.assertTrue((self.outside/'conservar.txt').is_file())
        # Repeating the same operation is harmless even before reinstalling.
        self.uninstall(keep_projects=True)

    def test_full_removal_preserves_external_project_link_target(self):
        (self.paths['projects']/'external').symlink_to(self.outside,target_is_directory=True)
        self.uninstall()
        self.assertFalse(self.root.exists())
        self.assertTrue((self.outside/'conservar.txt').is_file())

    def test_rejects_symlinked_installation_without_touching_target(self):
        alias=self.base/'alias';alias.symlink_to(self.root,target_is_directory=True)
        with self.assertRaises(runtime.PortableError):removal.plan(alias)
        self.assertTrue(self.root.exists())
        shutil.rmtree(self.paths['base']);self.paths['base'].symlink_to(self.outside,target_is_directory=True)
        with self.assertRaises(runtime.PortableError):self.uninstall()
        self.assertTrue((self.outside/'conservar.txt').is_file())

    def test_interrupted_uninstall_guard_can_resume_but_active_guard_blocks(self):
        guard=self.root/'.studio-uninstalling'
        identity=runtime.process_identity(os.getpid())
        guard.write_text(str(os.getpid())+' '+identity['start_ticks']+'\n')
        with self.assertRaises(runtime.PortableError):self.uninstall(keep_projects=True)
        self.assertTrue(self.paths['base'].is_dir())
        guard.write_text('999999999 1\n')
        self.uninstall(keep_projects=True)
        self.assertFalse(guard.exists());self.assertFalse(self.paths['base'].exists())

    def test_nested_filesystem_mount_is_rejected_before_deletion(self):
        encoded=str(self.root/'projects'/'mounted').replace(' ','\\040')
        with patch('portable_uninstall.Path.read_text',return_value='1 0 1:2 / '+encoded+' rw - ext4 /dev/fixture rw\n'):
            with self.assertRaises(runtime.PortableError):removal.plan(self.root)
        self.assertTrue(self.root.is_dir())

    def shell(self,*args):
        return subprocess.run(['/bin/bash',str(self.root/'DESINSTALAR.sh'),*args],capture_output=True,text=True,timeout=20)

    def test_no_private_python_uninstaller_preview_and_confirmation_guard(self):
        result=self.shell('--preview');self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertTrue(self.paths['base'].is_dir())
        result=self.shell('--all','--yes');self.assertEqual(result.returncode,2)
        self.assertTrue(self.root.exists())

    def confirm_shell(self, mode):
        plan = self.shell(mode, '--preview', '--save-plan')
        self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
        operation = json.loads(plan.stdout)['operation_id']
        return self.shell(mode, '--yes', '--confirm-root', str(self.root), '--plan-id', operation)

    def test_no_private_python_uninstaller_keep_and_full_modes(self):
        work=self.paths['project']/'keep.txt';work.write_text('keep')
        result=self.confirm_shell('--keep-projects')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertFalse(self.paths['base'].exists());self.assertEqual(work.read_text(),'keep')
        result=self.confirm_shell('--all')
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertFalse(self.root.exists());self.assertTrue((self.outside/'conservar.txt').is_file())

    def test_shell_stop_closes_marked_descendant_when_python_absent(self):
        own=self.sleeper(env={**os.environ,'STUDIO_PORTABLE_ROOT':str(self.root),'STUDIO_INSTANCE_TOKEN':'c'*64})
        unrelated=self.sleeper()
        time.sleep(.03)
        result=subprocess.run(['/bin/bash',str(self.root/'DETENER.sh')],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        own.wait(timeout=3);self.assertIsNone(unrelated.poll())

    def test_fallback_does_not_signal_another_executable_with_script_argument(self):
        tail=shutil.which('tail')
        if not tail:self.skipTest('tail is unavailable')
        process=subprocess.Popen([tail,str(self.root/'portable_runtime.py'),'-f',os.devnull],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            time.sleep(.03)
            result=subprocess.run(['/bin/bash',str(self.root/'DETENER.sh')],capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIsNone(process.poll())
        finally:
            process.terminate();process.wait(timeout=5)

    def test_python_and_shell_uninstall_respect_root_lifecycle_lock(self):
        with runtime.FolderLock(self.paths):
            with self.assertRaises(runtime.PortableError):self.uninstall(keep_projects=True)
            result=self.confirm_shell('--keep-projects')
            self.assertEqual(result.returncode,2,result.stdout+result.stderr)
        self.assertTrue(self.paths['base'].is_dir())
        self.assertFalse((self.root/'.studio-uninstalling').exists())

    def test_python_and_shell_uninstall_reject_active_setup_lock(self):
        setup=self.paths['base']/'setup.lock';setup.mkdir()
        (setup/'pid').write_text(str(os.getpid())+'\n')
        with self.assertRaises(runtime.PortableError):self.uninstall(keep_projects=True)
        result=self.confirm_shell('--keep-projects')
        self.assertEqual(result.returncode,2,result.stdout+result.stderr)
        self.assertTrue(self.paths['base'].is_dir())
        self.assertFalse((self.root/'.studio-uninstalling').exists())


if __name__=='__main__':unittest.main()
