"""Group-specific leases prevent a parallel installer from outliving terminal removal."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from identity_fixture382 import SOURCE, prepared
from local_session import setup_lease
from portable_runtime import PortableError, layout
from portable_uninstall import UninstallPlans


class SetupLeaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='studio-mantenimiento-rc2-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)/'prueba'
        prepared(self.root)
        layout(self.root)

    def test_root_lease_is_exclusive_and_separate_installations_get_separate_leases(self):
        with setup_lease(self.root):
            with self.assertRaisesRegex(ValueError, 'ya tiene un asistente'):
                with setup_lease(self.root):
                    self.fail('Se admitió un segundo asistente para la misma raíz.')
            with setup_lease(self.root.with_name('otra')):
                pass
        with setup_lease(self.root):
            pass

    def test_terminal_refuses_removal_while_a_different_process_holds_the_lease(self):
        script = '''import sys
sys.path.insert(0,sys.argv[1])
from local_session import setup_lease
with setup_lease(sys.argv[2]):
    print("LISTO",flush=True)
    input()
'''
        with subprocess.Popen([sys.executable, '-B', '-c', script, str(SOURCE), str(self.root)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), 'LISTO')
                requests = UninstallPlans()
                proposal = requests.issue(self.root)
                with self.assertRaisesRegex(PortableError, 'ya tiene un asistente'):
                    requests.consume(proposal['operation_id'], self.root, str(self.root))
                self.assertTrue(self.root.is_dir())
            finally:
                process.stdin.write('\n')
                process.stdin.flush()
                process.wait(timeout=3)
        with setup_lease(self.root):
            proposal = requests.issue(self.root)
            self.assertTrue(requests.consume(proposal['operation_id'], self.root, str(self.root))['complete'])
