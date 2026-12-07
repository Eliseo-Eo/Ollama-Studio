import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from process_limits import DEFAULT_LIMITS, TreeBudget
from workspace_tools import bounded_process


@unittest.skipUnless(sys.platform.startswith('linux'), 'El ejecutor protegido requiere Linux.')
class ProcessLimitTests(unittest.TestCase):
    def test_kernel_limits_are_finite_in_an_executed_program(self):
        source = 'import resource,json;print(json.dumps({k:resource.getrlimit(getattr(resource,k)) for k in ["RLIMIT_AS","RLIMIT_CPU","RLIMIT_NPROC","RLIMIT_FSIZE","RLIMIT_CORE"]}))'
        with tempfile.TemporaryDirectory() as folder:
            result = bounded_process([sys.executable, '-c', source], folder, limits=DEFAULT_LIMITS)
        self.assertEqual(result['exit_code'], 0, result)
        actual = json.loads(result['output'])
        self.assertEqual(actual['RLIMIT_AS'], [2 * 1024**3] * 2)
        self.assertEqual(actual['RLIMIT_CPU'], [25, 25])
        self.assertEqual(actual['RLIMIT_CORE'], [0, 0])
        self.assertGreaterEqual(actual['RLIMIT_NPROC'][0], 1)
        self.assertEqual(actual['RLIMIT_NPROC'], [result['limits']['user_processes']] * 2)

    def test_ordinary_program_runs_and_reports_resource_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            result = bounded_process([sys.executable, '-c', 'print(sum(range(10)))'], folder, limits=DEFAULT_LIMITS)
        self.assertEqual(result['output'].strip(), '45')
        self.assertEqual(result['limits']['processes'], 32)
        self.assertGreater(result['peak_processes'], 0)

    def test_tree_budget_counts_descendants_even_when_they_change_session(self):
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as folder:
            pidfile = Path(folder) / 'child'
            source = 'import subprocess,sys,time,pathlib; p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(10)"],start_new_session=True);pathlib.Path(sys.argv[1]).write_text(str(p.pid));time.sleep(10)'
            parent = subprocess.Popen([sys.executable, '-c', source, str(pidfile)], start_new_session=True)
            budget = TreeBudget(parent.pid, DEFAULT_LIMITS)
            try:
                deadline = time.monotonic() + 3
                while not pidfile.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(pidfile.exists())
                budget.observe()
                child = int(pidfile.read_text())
                self.assertIn(child, budget.known)
                self.assertGreaterEqual(budget.peak_processes, 2)
                parent.terminate()
                parent.wait(2)
                budget.terminate()
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    try:
                        status = Path(f'/proc/{child}/stat').read_text().rsplit(')', 1)[1].split()[0]
                        if status == 'Z':
                            break
                    except FileNotFoundError:
                        break
                    time.sleep(.02)
                else:
                    self.fail('El descendiente siguió vivo después de terminar la tarea.')
            finally:
                budget.terminate()
                parent.wait(2)

