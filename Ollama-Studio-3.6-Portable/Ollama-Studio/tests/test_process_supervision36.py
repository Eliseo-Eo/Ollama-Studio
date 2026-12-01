"""Harmless regressions for fast reparenting, changed sessions and cancellation."""
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import process_limits as limits
from workspace_tools import bounded_process


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux subreaper only')
class ProcessSupervisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio-supervision-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pidfile = self.root / 'child.json'
        self.addCleanup(self.cleanup_fixture)

    def cleanup_fixture(self):
        if self.pidfile.is_file():
            child = json.loads(self.pidfile.read_text())
            limits.signal_identity(child['pid'], child['start'], signal.SIGKILL)

    def source(self, wait=False):
        return ('import json,subprocess,sys,pathlib,time; '
                'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(5)"], '
                'stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True); '
                'birth=int(pathlib.Path(f"/proc/{p.pid}/stat").read_text().rsplit(")",1)[1].split()[19]); '
                f'pathlib.Path({str(self.pidfile)!r}).write_text(json.dumps({{"pid":p.pid,"start":birth}})); '
                + ('time.sleep(5)' if wait else 'sys.exit(0)'))

    def assert_child_closed(self):
        self.assertTrue(self.pidfile.is_file(), 'The fixture must really launch a child')
        child = json.loads(self.pidfile.read_text())
        same_process = limits.process_start(child['pid']) == child['start']
        if same_process:
            limits.signal_identity(child['pid'], child['start'], signal.SIGKILL)
        self.assertFalse(same_process, 'The detached child survived the completed task')

    def test_immediate_parent_exit_with_detached_redirected_child_is_reaped(self):
        for quota in (None, limits.DEFAULT_LIMITS):
            with self.subTest(limits=quota is not None):
                self.pidfile.unlink(missing_ok=True)
                result = bounded_process([sys.executable, '-c', self.source()], str(self.root), limits=quota)
                self.assertEqual(result['exit_code'], 0, result)
                self.assertEqual(result['supervision'], 'linux_subreaper')
                self.assert_child_closed()

    def test_timeout_closes_detached_child(self):
        started = time.monotonic()
        with self.assertRaisesRegex(ValueError, 'segundos'):
            bounded_process([sys.executable, '-c', self.source(wait=True)], str(self.root),
                            limits=limits.DEFAULT_LIMITS, timeout=.3)
        self.assertLess(time.monotonic() - started, 3)
        self.assert_child_closed()

    def test_cancellation_closes_detached_child(self):
        stop = threading.Event()
        def cancel_after_child_exists():
            deadline = time.monotonic() + 3
            while not self.pidfile.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            stop.set()
        thread = threading.Thread(target=cancel_after_child_exists, daemon=True)
        thread.start()
        try:
            with self.assertRaises(InterruptedError):
                bounded_process([sys.executable, '-c', self.source(wait=True)], str(self.root),
                                limits=limits.DEFAULT_LIMITS, stop=stop)
        finally:
            stop.set(); thread.join(timeout=1)
        self.assert_child_closed()

    def test_user_process_limit_includes_existing_desktop_threads(self):
        with patch.object(limits, 'uid_task_count', return_value=1500), \
             patch.object(limits.resource, 'getrlimit', return_value=(resource.RLIM_INFINITY, resource.RLIM_INFINITY)):
            effective = limits.effective_limits(limits.DEFAULT_LIMITS)
        self.assertEqual(effective['user_processes'], 1500 + limits.DEFAULT_LIMITS['processes'] + 16)
        self.assertEqual(limits.DEFAULT_LIMITS['user_processes'], 256, 'Do not mutate the shared defaults')

    def test_pid_identity_mismatch_never_sends_signal(self):
        current = limits.process_start(os.getpid())
        with patch.object(limits.signal, 'pidfd_send_signal', create=True) as pinned, patch.object(limits.os, 'kill') as legacy:
            self.assertFalse(limits.signal_identity(os.getpid(), current + 1, signal.SIGKILL))
        pinned.assert_not_called()
        legacy.assert_not_called()

    def test_signal_fallback_without_pidfd_api_terminates_owned_process(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(5)'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        try:
            birth = limits.process_start(process.pid)
            self.assertIsNotNone(birth)
            # Some Linux Python builds omit signal.pidfd_send_signal. Replace only
            # this module reference; exercise the real identity check + os.kill.
            with patch.object(limits, 'signal', SimpleNamespace()):
                self.assertTrue(limits.signal_identity(process.pid, birth, signal.SIGTERM))
            self.assertEqual(process.wait(timeout=2), -signal.SIGTERM)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)

    def test_nonzero_exit_and_output_are_preserved(self):
        result = bounded_process([sys.executable, '-c', 'print("diagnostic");raise SystemExit(7)'],
                                 str(self.root), limits=limits.DEFAULT_LIMITS)
        self.assertEqual(result['exit_code'], 7)
        self.assertEqual(result['output'], 'diagnostic\n')


if __name__ == '__main__':
    unittest.main()
