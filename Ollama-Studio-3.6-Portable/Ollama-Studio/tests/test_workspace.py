"""Filesystem regressions: real writes and containment, not model claims."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest

from workspace_tools import Workspace, bounded_process


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio-workspace-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'project'
        self.root.mkdir()
        self.state = self.base / 'state'
        self.workspace = Workspace(self.root, self.state, job_id='fixture')

    def call(self, name, **args):
        return self.workspace.execute(name, args)

    def test_create_directory_and_file_with_absolute_authorized_path(self):
        directory = self.call('make_directory', path=str(self.root / 'amorcito'))
        result = self.call('write_file', path=str(self.root / 'amorcito' / 'saludo.txt'), content='Hola, niño.\n')
        self.assertTrue(directory['changed'] and directory['verified'])
        self.assertEqual(result['path'], 'amorcito/saludo.txt')
        self.assertEqual((self.root / result['path']).read_text(), 'Hola, niño.\n')
        self.assertTrue(result['verified'])
        self.assertEqual(self.call('read_file', path=result['path'])['text'], 'Hola, niño.\n')

    def test_existing_file_must_be_read_before_overwrite(self):
        path = self.root / 'existing.txt'
        path.write_text('Original')
        with self.assertRaisesRegex(ValueError, 'leerlo'):
            self.call('write_file', path='existing.txt', content='New')
        self.assertEqual(path.read_text(), 'Original')
        self.assertEqual(self.workspace.changes, [])

    def test_edit_has_real_backup_diff_and_receipt(self):
        path = self.root / 'app.txt'
        path.write_text('Old\nTail\n')
        path.chmod(0o640)
        self.call('read_file', path='app.txt')
        result = self.call('replace_text', path='app.txt', old='Old', new='New')
        self.assertEqual(path.read_text(), 'New\nTail\n')
        self.assertEqual(Path(result['backup']).read_text(), 'Old\nTail\n')
        self.assertEqual(stat.S_IMODE(Path(result['backup']).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertIn('-Old', result['diff'])
        self.assertIn('+New', result['diff'])
        receipt = json.loads((self.state / 'changes.jsonl').read_text().strip())
        self.assertEqual(receipt['sha256'], result['sha256'])
        self.assertEqual(receipt['root'], str(self.root))
        self.assertEqual(receipt['job_id'], 'fixture')

    def test_repeated_actions_report_no_new_change(self):
        self.call('make_directory', path='sub')
        second = self.call('make_directory', path='sub')
        self.assertFalse(second['changed'])
        self.call('write_file', path='sub/a.txt', content='same')
        second = self.call('write_file', path='sub/a.txt', content='same')
        self.assertTrue(second['verified'])
        self.assertFalse(second['changed'])
        self.assertEqual(len(self.workspace.changes), 2)

    def test_traversal_neighboring_prefix_and_external_paths_are_rejected(self):
        for path in ['../escape.txt', 'dir/../../escape.txt', str(self.base / 'project-other' / 'x.txt'), '/etc/passwd']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.call('write_file', path=path, content='changed')
        self.assertFalse((self.base / 'escape.txt').exists())

    def test_sensitive_names_are_excluded_but_safe_config_is_allowed(self):
        for path in ['.env', '.ssh/id_rsa', 'credentials.json', 'cert.pem', '.git/config']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.call('write_file', path=path, content='changed')
        self.assertTrue(self.call('write_file', path='.env.example', content='EXAMPLE=1')['verified'])
        self.assertTrue(self.call('write_file', path='.gitignore', content='node_modules/')['verified'])

    def test_symlink_file_cannot_be_read_or_overwritten(self):
        outside = self.base / 'secret.txt'
        outside.write_text('outside')
        (self.root / 'link.txt').symlink_to(outside)
        for name, args in [('read_file', {'path': 'link.txt'}), ('write_file', {'path': 'link.txt', 'content': 'bad'})]:
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                self.workspace.execute(name, args)
        self.assertEqual(outside.read_text(), 'outside')

    def test_symlink_directory_cannot_redirect_creation(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (self.root / 'link').symlink_to(outside, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            self.call('write_file', path='link/escaped.txt', content='bad')
        self.assertFalse((outside / 'escaped.txt').exists())

    def test_hardlink_cannot_expose_or_replace_outside_file(self):
        outside = self.base / 'shared.txt'
        outside.write_text('outside')
        os.link(outside, self.root / 'hardlink.txt')
        with self.assertRaises(ValueError):
            self.call('read_file', path='hardlink.txt')
        with self.assertRaises(ValueError):
            self.call('write_file', path='hardlink.txt', content='bad')
        self.assertEqual(outside.read_text(), 'outside')

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'FIFO is a POSIX feature')
    def test_special_file_is_rejected_without_blocking(self):
        os.mkfifo(self.root / 'pipe')
        with self.assertRaises(ValueError):
            self.call('read_file', path='pipe')

    def test_replaced_project_root_is_detected(self):
        self.root.rename(self.base / 'moved')
        self.root.mkdir()
        with self.assertRaisesRegex(ValueError, 'cambió'):
            self.call('write_file', path='x.txt', content='new')
        self.assertFalse((self.root / 'x.txt').exists())
        self.assertFalse((self.base / 'moved' / 'x.txt').exists())

    def test_concurrent_external_edit_is_preserved(self):
        path = self.root / 'app.txt'
        path.write_text('Old')
        self.call('read_file', path='app.txt')
        path.write_text('Changed by another editor')
        with self.assertRaisesRegex(ValueError, 'cambió'):
            self.call('write_file', path='app.txt', content='My change')
        self.assertEqual(path.read_text(), 'Changed by another editor')
        self.assertEqual(self.workspace.changes, [])

    def test_manual_save_expected_hash_detects_stale_content(self):
        path = self.root / 'edit.txt'
        path.write_text('v1')
        before = self.workspace.read_full('edit.txt')
        path.write_text('v2')
        with self.assertRaisesRegex(ValueError, 'cambió'):
            self.workspace._write('edit.txt', 'v3', expected_sha256=before['sha256'], require_seen=False)
        self.assertEqual(path.read_text(), 'v2')

    def test_ambiguous_replace_does_not_change_file(self):
        path = self.root / 'repeat.txt'
        path.write_text('same same')
        self.call('read_file', path='repeat.txt')
        with self.assertRaisesRegex(ValueError, 'exactamente una'):
            self.call('replace_text', path='repeat.txt', old='same', new='other')
        self.assertEqual(path.read_text(), 'same same')

    def test_readonly_disallows_writes_even_if_caller_requests_agent_tools(self):
        workspace = Workspace(self.root, self.state, readonly=True)
        for name, args in [('write_file', {'path': 'a.txt', 'content': 'bad'}), ('make_directory', {'path': 'sub'}), ('run_test', {'argv': ['true']})]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                workspace.execute(name, args)
        with self.assertRaises(ValueError):
            workspace._write('manual.txt', 'bad', require_seen=False)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cancelled_job_cannot_start_a_tool(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            self.workspace.execute('make_directory', {'path': 'must-not-exist'}, stop=stop)
        self.assertFalse((self.root / 'must-not-exist').exists())

    def test_python_syntax_check_does_not_execute_file(self):
        marker = self.base / 'executed'
        code = f'from pathlib import Path\nPath({str(marker)!r}).write_text("bad")\n'
        self.call('write_file', path='check.py', content=code)
        self.assertTrue(self.call('check_file', path='check.py')['verified'])
        self.assertFalse(marker.exists())
        self.call('write_file', path='broken.py', content='def missing(:\n')
        self.assertFalse(self.call('check_file', path='broken.py')['verified'])

    def test_unknown_tools_and_extra_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            self.call('shell', path='.', command='touch bad')
        with self.assertRaises(ValueError):
            self.call('make_directory', path='bad', unexpected=True)
        self.assertFalse((self.root / 'bad').exists())

    def test_paged_read_does_not_silently_drop_remainder(self):
        content = 'x' * 14500
        self.call('write_file', path='long.txt', content=content)
        first = self.call('read_file', path='long.txt')
        second = self.call('read_file', path='long.txt', offset=first['next_offset'])
        self.assertEqual(first['text'] + second['text'], content)
        self.assertIsNone(second['next_offset'])

    def test_search_result_limit_is_global(self):
        for i in range(95):
            (self.root / f'file-{i:03d}.txt').write_text('needle')
        result = self.call('search_text', query='needle')
        self.assertEqual(len(result['matches']), 80)
        self.assertTrue(result['limited'])

    def test_stat_reports_nonexistent_path_without_claiming_create(self):
        result = self.call('stat_path', path='missing/deep/file.txt')
        self.assertFalse(result['exists'])
        self.assertFalse(result['changed'])
        self.assertEqual(list(self.root.iterdir()), [])


class ProcessBoundaryTests(unittest.TestCase):
    def test_process_output_limit(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, '64 KiB'):
            bounded_process([sys.executable, '-c', 'print("x"*100000)'], directory)

    def test_process_timeout(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'segundos'):
            bounded_process([sys.executable, '-c', 'import time;time.sleep(3)'], directory, timeout=0.2)

    def test_process_cancel(self):
        stop = threading.Event()
        stop.set()
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(InterruptedError):
            bounded_process([sys.executable, '-c', 'import time;time.sleep(3)'], directory, stop=stop)


if __name__ == '__main__':
    unittest.main()
