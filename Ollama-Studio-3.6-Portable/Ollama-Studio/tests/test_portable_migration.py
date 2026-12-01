"""Real portable-folder copies preserve project targeting, backups and baselines."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import portable_migration as migration
from workspace_tools import Workspace


class PortableMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='portable-migration-')
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.old=self.base/'old'
        self.new=self.base/'new'
        self.state=self.old/'.portable/data'
        self.state.mkdir(parents=True)
        self.project=self.old/'projects/Inicio';self.project.mkdir(parents=True)
        self.config={'portable_root':str(self.old),'projects':[{'id':'same-project','name':'Inicio','path':str(self.project)}],
                     'selected_project':'same-project','defaults':{'model':'qwen2.5-coder:3b'}}
        self.write(self.state/'config.json',self.config)

    def write(self,path,value):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')

    def prepare_change(self,project=None):
        project=project or self.project
        project.mkdir(parents=True,exist_ok=True)
        (project/'example.txt').write_text('original',encoding='utf-8')
        workspace=Workspace(project,self.state,job_id='before-move')
        workspace.read_full('example.txt')
        return workspace.execute('write_file',{'path':'example.txt','content':'edited'})

    def copy(self):
        shutil.copytree(self.old,self.new)
        state=self.new/'.portable/data'
        return state,json.loads((state/'config.json').read_text())

    def test_copied_project_targets_new_copy_and_restores_real_backup(self):
        change=self.prepare_change()
        self.write(self.state/'conversations/chat.json',{'id':'chat','project_id':'same-project',
            'messages':[{'content':'Previously used '+str(self.project), 'result':{'changes':[change]}}]})
        state,config=self.copy()
        updated,summary=migration.migrate_portable_state(self.new,state,config)
        self.assertTrue(summary['migrated'])
        self.assertEqual(updated['projects'][0]['id'],'same-project')
        self.assertEqual(updated['selected_project'],'same-project')
        target=self.new/'projects/Inicio'
        self.assertEqual(updated['projects'][0]['path'],str(target))
        restored=Workspace(target,state).restore(change['change_id'])
        self.assertTrue(restored['verified'])
        self.assertEqual((target/'example.txt').read_text(),'original')
        self.assertEqual((self.project/'example.txt').read_text(),'edited')
        history=json.loads((state/'conversations/chat.json').read_text())
        receipt=history['messages'][0]['result']['changes'][0]
        self.assertEqual(receipt['absolute_path'],str(target/'example.txt'))
        self.assertTrue(receipt['backup'].startswith(str(state)+'/backups/'))
        self.assertIn(str(self.project),history['messages'][0]['content'])

    def test_external_project_unchanged_but_its_backup_moves_with_application(self):
        external=self.base/'external-project'
        change=self.prepare_change(external)
        self.config['projects'].append({'id':'external','path':str(external),'name':'External'})
        self.config['projects'].append({'id':'similar','path':str(self.old/'projects-archive/work'),'name':'Similar prefix'})
        self.write(self.state/'config.json',self.config)
        state,config=self.copy()
        updated,_=migration.migrate_portable_state(self.new,state,config)
        self.assertEqual(updated['projects'][1]['path'],str(external))
        self.assertEqual(updated['projects'][2]['path'],str(self.old/'projects-archive/work'))
        Workspace(external,state).restore(change['change_id'])
        self.assertEqual((external/'example.txt').read_text(),'original')

    def test_checkpoint_filename_and_payload_follow_new_project_path(self):
        snapshot={'root':str(self.project),'files':{'example.txt':{'sha256':'abc'}},'at':123,'limited':False}
        oldname=hashlib.sha256(str(self.project).encode()).hexdigest()+'.json'
        self.write(self.state/'checkpoints'/oldname,snapshot)
        state,config=self.copy()
        migration.migrate_portable_state(self.new,state,config)
        newpath=self.new/'projects/Inicio'
        newname=hashlib.sha256(str(newpath).encode()).hexdigest()+'.json'
        moved=json.loads((state/'checkpoints'/newname).read_text())
        self.assertEqual(moved,{**snapshot,'root':str(newpath)})
        self.assertFalse((state/'checkpoints'/oldname).exists())

    def test_interrupted_migration_retries_with_old_marker_and_is_idempotent(self):
        change=self.prepare_change()
        self.write(self.state/'jobs/job.json',{'events':[{'result':change}]})
        state,config=self.copy()
        original=migration._atomic_write
        calls=[]
        def interrupt(base,parts,raw):
            calls.append(parts)
            if len(calls)==2:raise OSError('fixture power interruption')
            return original(base,parts,raw)
        with patch('portable_migration._atomic_write',side_effect=interrupt):
            with self.assertRaises(OSError):migration.migrate_portable_state(self.new,state,config)
        pending=json.loads((state/'config.json').read_text())
        self.assertEqual(pending['portable_root'],str(self.old))
        updated,_=migration.migrate_portable_state(self.new,state,pending)
        Workspace(self.new/'projects/Inicio',state).restore(change['change_id'])
        before={str(p.relative_to(state)):p.read_bytes() for p in state.rglob('*') if p.is_file()}
        again,summary=migration.migrate_portable_state(self.new,state,updated)
        after={str(p.relative_to(state)):p.read_bytes() for p in state.rglob('*') if p.is_file()}
        self.assertEqual(before,after)
        self.assertEqual(again,updated)
        self.assertFalse(summary['migrated'])

    def test_corrupt_json_preflight_preserves_every_original(self):
        self.prepare_change()
        self.write(self.state/'jobs/a.json',{'path':str(self.project/'a.txt')})
        (self.state/'jobs/b.json').write_text('{damaged')
        state,config=self.copy()
        before={str(p.relative_to(state)):p.read_bytes() for p in state.rglob('*') if p.is_file()}
        with self.assertRaises(migration.MigrationError):migration.migrate_portable_state(self.new,state,config)
        after={str(p.relative_to(state)):p.read_bytes() for p in state.rglob('*') if p.is_file()}
        self.assertEqual(before,after)

    def test_symlink_metadata_is_rejected_without_touching_target(self):
        external=self.base/'external.json';external.write_text('{"untouched":true}')
        for relative in ('config.json','changes.jsonl','conversations/chat.json'):
            with self.subTest(relative=relative):
                if self.new.exists():shutil.rmtree(self.new)
                state,config=self.copy()
                target=state/relative;target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists():target.unlink()
                target.symlink_to(external)
                with self.assertRaises(migration.MigrationError):migration.migrate_portable_state(self.new,state,config)
                self.assertEqual(external.read_text(),'{"untouched":true}')

    def test_migration_never_opens_previous_location(self):
        self.prepare_change()
        state,config=self.copy()
        actual_open=os.open
        def checked_open(path,*args,**kwargs):
            if isinstance(path,(str,Path)):
                candidate=str(path)
                if candidate==str(self.old) or candidate.startswith(str(self.old)+'/'):
                    raise AssertionError('Opened old filesystem path')
            return actual_open(path,*args,**kwargs)
        with patch('portable_migration.os.open',side_effect=checked_open):
            migration.migrate_portable_state(self.new,state,config)

    def test_first_start_marks_current_root_without_changing_external_paths(self):
        self.config.pop('portable_root')
        self.config['projects'][0]['path']=str(self.base/'unrelated')
        self.write(self.state/'config.json',self.config)
        updated,summary=migration.migrate_portable_state(self.old,self.state,self.config)
        self.assertEqual(updated['portable_root'],str(self.old))
        self.assertEqual(updated['projects'][0]['path'],str(self.base/'unrelated'))
        self.assertFalse(summary['migrated'])

    def test_invalid_previous_roots_and_duplicate_json_keys_fail_closed(self):
        for invalid in ('/','relative','/tmp/../outside','https://example.com'):
            with self.subTest(previous=invalid):
                config={**self.config,'portable_root':invalid}
                with self.assertRaises(migration.MigrationError):migration.migrate_portable_state(self.old,self.state,config)
        self.write(self.state/'jobs/job.json',{})
        (self.state/'jobs/job.json').write_text('{"path":"a","path":"b"}')
        state,config=self.copy()
        with self.assertRaises(migration.MigrationError):migration.migrate_portable_state(self.new,state,config)

    def test_legacy_relocation_uses_only_confined_bootstrap_backup(self):
        self.config.pop('portable_root');self.write(self.state/'config.json',self.config)
        self.prepare_change()
        state,config=self.copy()
        portable=self.new/'.portable';backup=portable/'env-before-move-fixture';backup.mkdir()
        (backup/'environment.prefix').write_text(str(self.old/'.portable/env')+'\n')
        self.write(portable/'logs/setup.json',{'format':'ollama-studio-portable-setup','relocation_backup':str(backup)})
        updated,summary=migration.migrate_portable_state(self.new,state,config)
        self.assertTrue(summary['migrated'])
        self.assertEqual(updated['projects'][0]['path'],str(self.new/'projects/Inicio'))
        self.assertEqual(updated['portable_root'],str(self.new))

    def test_already_remapped_paths_do_not_get_double_prefixed(self):
        root=Path('/old/projects/nested-studio')
        state=root/'.portable/data'
        current=str(root/'projects/Inicio/file.txt')
        self.assertEqual(migration._remap(current,'/old',root,state),current)
        backup=str(state/'backups/job/original')
        self.assertEqual(migration._remap(backup,'/old',root,state),backup)


if __name__=='__main__':unittest.main()
