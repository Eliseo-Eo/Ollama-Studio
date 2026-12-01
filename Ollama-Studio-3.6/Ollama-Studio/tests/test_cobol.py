"""COBOL boundary/receipt tests; fake compiler fixtures are explicitly fake.

The optional integration below runs real GnuCOBOL only when both the compiler
and the required Bubblewrap isolation are usable. It never substitutes a shell
execution when isolation is unavailable.
"""
import copy
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cobol_runner as runner
from workspace_tools import Workspace

SOURCE = (Path(__file__).resolve().parents[1] / 'examples' / 'for_cobol.cob').read_text()
EXPECTED = '1\n2\n3\n4\n5\n'
PROGRAMS = {name: '/usr/bin/' + name for name in ('cobc', 'gcc', 'bwrap', 'prlimit', 'sh')}


def good_phase(stdout=''):
    return runner._phase(attempted=True, ok=True, exit_code=0, sandbox_started=True,
                         stdout=stdout, output=stdout)


def fake_launch(stdout=EXPECTED, exit_code=0, compile_ok=True):
    calls = []
    def launch(programs, argv, **kwargs):
        calls.append((argv, kwargs))
        if kwargs['compiling']:
            if not compile_ok:
                return runner._phase(attempted=True, sandbox_started=True, exit_code=1,
                                     stderr='source.cob: syntax error', output='source.cob: syntax error')
            if not kwargs.get('syntax_only'):
                # Only an ELF header for the transport fixture. Never executed.
                (kwargs['output'] / 'program').write_bytes(b'\x7fELFfixture-not-an-executable')
            return good_phase()
        value = good_phase(stdout)
        value.update(exit_code=exit_code, ok=exit_code == 0)
        return value
    return calls, launch


class CobolReceiptTests(unittest.TestCase):
    def invoke(self, **options):
        calls, launch = fake_launch(**options.pop('fixture', {}))
        with patch.object(runner, '_requirements', return_value=PROGRAMS), patch.object(runner, '_launch', side_effect=launch):
            result = runner.run_cobol(path='ejemplo.cob', content=SOURCE, **options)
        return result, calls

    def test_example_source_format_and_directive(self):
        self.assertEqual(runner.source_format(SOURCE), 'free')
        self.assertEqual(runner.source_format('000100 IDENTIFICATION DIVISION.\n000200 PROGRAM-ID. TEST.'), 'fixed')
        self.assertEqual(runner.source_format(SOURCE, 'fixed'), 'fixed')
        with self.assertRaises(ValueError):
            runner.source_format(SOURCE, '-j')

    def test_syntax_never_executes_and_has_separate_receipt(self):
        result, calls = self.invoke(syntax_only=True)
        self.assertEqual(len(calls), 1)
        self.assertIn('-fsyntax-only', calls[0][0])
        self.assertNotIn('-x', calls[0][0])
        self.assertTrue(result['verified'])
        self.assertFalse(result['execution']['attempted'])
        self.assertEqual(result['compilation']['kind'], 'syntax')

    def test_failed_compile_never_runs(self):
        result, calls = self.invoke(fixture={'compile_ok': False}, expected_output=EXPECTED)
        self.assertEqual(len(calls), 1)
        self.assertFalse(result['verified'])
        self.assertTrue(result['compilation']['attempted'])
        self.assertFalse(result['execution']['attempted'])
        self.assertIsNone(result['expectation']['matched'])

    def test_compile_execution_and_expected_output_are_independent(self):
        result, calls = self.invoke(expected_output=EXPECTED)
        self.assertEqual(len(calls), 2)
        self.assertTrue(result['compilation']['ok'])
        self.assertTrue(result['execution']['ok'])
        self.assertTrue(result['expectation']['matched'])
        self.assertTrue(result['verified'])
        self.assertFalse(result['changed'])
        self.assertEqual(result['source_sha256'], hashlib.sha256(SOURCE.encode()).hexdigest())
        self.assertFalse(calls[1][1]['output'].exists(), 'Temporary binaries must be removed')

    def test_zero_exit_with_wrong_output_is_not_verified(self):
        result, _ = self.invoke(expected_output='9\n')
        self.assertTrue(result['execution']['ok'])
        self.assertEqual(result['execution']['exit_code'], 0)
        self.assertFalse(result['expectation']['matched'])
        self.assertFalse(result['verified'])

    def test_zero_exit_without_expected_output_does_not_claim_correctness(self):
        result, _ = self.invoke()
        self.assertTrue(result['execution']['ok'])
        self.assertFalse(result['expectation']['provided'])
        self.assertIsNone(result['expectation']['matched'])
        self.assertIn('no demuestra corrección funcional', result['message'])

    def test_only_line_endings_are_normalized(self):
        result, _ = self.invoke(expected_output=EXPECTED.replace('\n', '\r\n'))
        self.assertTrue(result['expectation']['matched'])
        result, _ = self.invoke(expected_output=EXPECTED.rstrip())
        self.assertFalse(result['expectation']['matched'])

    def test_failed_runtime_does_not_pass_even_when_output_matches(self):
        result, _ = self.invoke(expected_output=EXPECTED, fixture={'exit_code': 1})
        self.assertFalse(result['verified'])
        self.assertTrue(result['compilation']['ok'])
        self.assertFalse(result['execution']['ok'])

    def test_no_compiler_never_falls_back(self):
        with patch.object(runner, '_requirements', side_effect=ValueError('Falta cobc')), patch.object(runner, '_launch') as launch:
            result = runner.run_cobol(path='test.cob', content=SOURCE)
            self.assertIn('cobc', result['message'])
            self.assertFalse(result['compilation']['attempted'])
            self.assertFalse(result['execution']['attempted'])
            self.assertFalse(result['verified'])
            launch.assert_not_called()

    def test_unexpected_binary_is_never_executed(self):
        with patch.object(runner, '_requirements', return_value=PROGRAMS), patch.object(runner, '_launch', return_value=good_phase()) as launch:
            result = runner.run_cobol(path='test.cob', content=SOURCE)
        self.assertEqual(launch.call_count, 1)
        self.assertFalse(result['verified'])
        self.assertFalse(result['execution']['attempted'])

    def test_unsupported_inputs_are_rejected_before_launch(self):
        for values in ({'path': 'evil.sh'}, {'stdin': 'x' * 16001}, {'stdin': 'x\x00'},
                       {'expected_output': 5}, {'snapshots': {'../secret.cpy': b'text'}}):
            with self.subTest(values=list(values)), patch.object(runner, '_launch') as launch:
                with self.assertRaises(ValueError):
                    runner.run_cobol(**{'path': 'test.cob', 'content': SOURCE, **values})
                launch.assert_not_called()


class CobolIsolationTests(unittest.TestCase):
    def test_sandbox_has_no_original_project_home_or_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cmd = runner._sandbox_command(PROGRAMS, sources=root / 'snapshots', output=root / 'out',
                source_path='sub/for.cob', seccomp_fd=7, info_fd=8, compiling=False)
        self.assertIn('--unshare-all', cmd)
        self.assertIn('--disable-userns', cmd)
        self.assertIn('--seccomp', cmd)
        self.assertIn('--clearenv', cmd)
        self.assertIn('--remount-ro', cmd)
        self.assertNotIn('--bind', cmd)
        self.assertNotIn('--share-net', cmd)
        self.assertNotIn('/home', cmd)
        self.assertNotIn('/usr/local', cmd)
        self.assertNotIn('/usr/bin', cmd)
        self.assertIn('/runner/program', cmd)
        self.assertIn('--size', cmd)

    def test_resource_limits_count_existing_uid_threads(self):
        with patch.object(runner, '_uid_tasks', return_value=1350):
            command = runner._limit_command('/usr/bin/prlimit', ['bwrap'], compiling=False)
        self.assertIn('--nproc=1374:1374', command)
        self.assertIn('--as=268435456:268435456', command)
        self.assertIn('--cpu=3:4', command)
        self.assertIn('--core=0:0', command)
        self.assertIn('--fsize=8388608:8388608', command)

    def test_launcher_does_not_interpolate_filename_into_script(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(runner, '_bounded', return_value=good_phase()) as run:
            root = Path(temp)
            runner._launch(PROGRAMS, ['/usr/bin/cobc', '/project/a;touch x.cob'], sources=root, output=root,
                           path='a;touch x.cob', compiling=True, syntax_only=True)
        command = run.call_args.args[0]
        script = command[command.index('-c') + 1]
        self.assertNotIn('touch', script)
        self.assertIn('exec "$@"', script)
        self.assertEqual(command[-1], '/project/a;touch x.cob')
        self.assertIsNotNone(run.call_args.kwargs['started_marker'])

    def test_exported_seccomp_filter_exists(self):
        if not runner.ctypes.util.find_library('seccomp'):
            self.skipTest('libseccomp unavailable')
        with runner._seccomp_filter(can_fork=False) as fd:
            blob = os.read(fd, 20000)
            self.assertGreater(len(blob), 80)
            self.assertEqual(len(blob) % 8, 0)

    def test_process_stdout_stderr_and_started_marker(self):
        marker = 'STUDIO_FIXTURE_STARTED'
        program = 'import sys; sys.stderr.write("STUDIO_FIXTURE_STARTED\\nerror detail\\n"); print("output")'
        result = runner._bounded([sys.executable, '-I', '-c', program], stdin_text='', started_marker=marker, timeout=3)
        self.assertTrue(result['ok'])
        self.assertEqual(result['stdout'], 'output\n')
        self.assertEqual(result['stderr'], 'error detail\n')
        self.assertNotIn(marker, result['output'])

    def test_setup_failure_is_not_a_compiler_attempt(self):
        result = runner._bounded([sys.executable, '-I', '-c', 'import sys; print("bwrap: failed", file=sys.stderr); sys.exit(1)'],
                                  stdin_text='', started_marker='unseen', timeout=3)
        self.assertFalse(result['attempted'])
        self.assertFalse(result['sandbox_started'])
        self.assertFalse(result['ok'])

    def test_wall_time_output_and_cancellation_are_bounded(self):
        timed = runner._bounded([sys.executable, '-I', '-c', 'import time; time.sleep(5)'], stdin_text='', timeout=.15)
        self.assertTrue(timed['timed_out'])
        self.assertLess(timed['elapsed'], 2)
        noisy = runner._bounded([sys.executable, '-I', '-c', 'print("x" * 1000000)'], stdin_text='', timeout=3)
        self.assertTrue(noisy['output_truncated'])
        self.assertLessEqual(len(noisy['output'].encode()), runner.MAX_OUTPUT)
        stop = threading.Event(); stop.set()
        with patch.object(runner.subprocess, 'Popen') as launch:
            cancelled = runner._bounded(['unused'], stdin_text='', timeout=1, stop=stop)
        self.assertTrue(cancelled['cancelled'])
        launch.assert_not_called()


class CobolWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'project'; self.root.mkdir()
        self.workspace = Workspace(self.root, Path(self.temp.name) / 'state')
        (self.root / 'for.cob').write_text(SOURCE)

    def tearDown(self):
        self.temp.cleanup()

    def test_tool_is_available_for_work_but_not_plan_or_chat(self):
        self.assertIn('run_code', [s['function']['name'] for s in self.workspace.tools('agent')])
        self.assertNotIn('run_code', [s['function']['name'] for s in self.workspace.tools('plan')])
        self.assertEqual(self.workspace.tools('chat'), [])
        readonly = Workspace(self.root, Path(self.temp.name) / 'state', readonly=True)
        with self.assertRaises(ValueError):
            readonly.execute('run_code', {'path': 'for.cob'})

    def test_readonly_syntax_and_validated_copybook_snapshots(self):
        (self.root / 'vars.cpy').write_text('01 counter pic 9.\n')
        (self.root / '.env').write_text('SECRET=not-visible')
        (self.root / 'private.txt').write_text('not a copybook')
        (self.root / 'link.cpy').symlink_to('/etc/passwd')
        with patch('workspace_tools.run_cobol', return_value={'ok': True}) as run:
            self.workspace.execute('check_file', {'path': 'for.cob', 'source_format': 'free'})
        values = run.call_args.kwargs
        self.assertTrue(values['syntax_only'])
        self.assertEqual(list(values['snapshots']), ['vars.cpy'])
        self.assertEqual(values['content'], SOURCE)

    def test_model_cannot_supply_a_command_or_compiler_flags(self):
        for args in ({'path': 'for.cob', 'argv': ['sh']}, {'path': 'for.cob', 'flags': '-j'}):
            with self.assertRaises(ValueError):
                self.workspace.execute('run_code', args)

    def test_real_compiler_and_isolation_when_available(self):
        if not runner.availability()['available']:
            self.skipTest('Real compiler/isolation dependencies unavailable')
        syntax = self.workspace.execute('check_file', {'path': 'for.cob'})
        if not syntax['compilation']['attempted']:
            self.skipTest('Bubblewrap unavailable in this environment: ' + syntax.get('output', '')[:200])
        self.assertTrue(syntax['ok'], syntax)
        result = self.workspace.execute('run_code', {'path': 'for.cob', 'expected_output': EXPECTED})
        self.assertTrue(result['verified'], result)
        self.assertEqual(result['execution']['stdout'], EXPECTED)
        self.assertFalse((self.root / 'program').exists())
        self.assertEqual((self.root / 'for.cob').read_text(), SOURCE)


if __name__ == '__main__':
    unittest.main()
