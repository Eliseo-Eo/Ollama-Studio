"""Portable startup integrates relocation before any project/job recovery."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from ollama_studio import App


class LocalClient:
    base_url = 'http://127.0.0.1:11435'


class PortableAppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='portable-app-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def app(self, root, **kwargs):
        root.mkdir(parents=True, exist_ok=True)
        (root / 'PORTABLE').write_text('portable', encoding='utf-8')
        with patch('ollama_studio.ROOT', root), patch('ollama_studio.INSTALL_ROOT', root), \
                patch('ollama_studio.folder_hint', return_value=str(self.base)):
            instance = App(root / '.portable/data', LocalClient(), **kwargs)
        self.addCleanup(instance.downloads.close)
        return instance

    def test_first_start_creates_internal_project_and_root_marker(self):
        root = self.base / 'studio'
        instance = self.app(root)
        self.assertEqual(instance.project()['path'], str(root / 'projects/Inicio'))
        self.assertTrue((root / 'projects/Inicio').is_dir())
        saved = json.loads((root / '.portable/data/config.json').read_text())
        self.assertEqual(saved['portable_root'], str(root))
        self.assertTrue(instance.bootstrap()['portable'])
        self.assertEqual(instance.bootstrap()['defaults']['num_ctx'], 4096)
        self.assertFalse(instance.migration_summary['migrated'])

    def test_copied_app_recovers_new_paths_and_restores_in_new_copy(self):
        old_root, new_root = self.base / 'old', self.base / 'new'
        previous = self.app(old_root)
        project_id = previous.project()['id']
        original = old_root / 'projects/Inicio/example.txt'
        original.write_text('before', encoding='utf-8')
        workspace = previous.workspace(project_id, job_id='change-before-moving')
        workspace.read_full('example.txt')
        receipt = workspace.execute('write_file', {'path': 'example.txt', 'content': 'after'})
        self.assertTrue(receipt['verified'])
        shutil.copytree(old_root, new_root)
        recovered_paths = []
        recover = App.recover_jobs
        def check_before_recovery(instance):
            recovered_paths.append(instance.project()['path'])
            return recover(instance)
        with patch.object(App, 'recover_jobs', check_before_recovery):
            current = self.app(new_root)
        self.assertEqual(recovered_paths, [str(new_root / 'projects/Inicio')])
        self.assertEqual(current.project()['id'], project_id)
        self.assertTrue(current.migration_summary['migrated'])
        restored = current.workspace(project_id).restore(receipt['change_id'])
        self.assertTrue(restored['verified'])
        self.assertEqual((new_root / 'projects/Inicio/example.txt').read_text(), 'before')
        self.assertEqual(original.read_text(), 'after')


if __name__ == '__main__':
    unittest.main()
