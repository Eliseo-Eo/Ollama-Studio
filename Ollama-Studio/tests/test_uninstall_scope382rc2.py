"""Pruebas de mantenimiento con archivos ficticios y fallos controlados."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from identity_fixture382 import prepared
from portable_runtime import PortableError, layout
import portable_uninstall as uninstall


class UninstallScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='studio-rc2-scope-')
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name)
        self.root = self.parent / 'Instalación ñ'
        prepared(self.root)
        self.paths = layout(self.root)
        self.plans = uninstall.UninstallPlans()

    def remove(self, proposal):
        return self.plans.consume(proposal['operation_id'], self.root, str(self.root))

    def test_does_not_extend_scope_while_closing(self):
        proposal = self.plans.issue(self.root)
        late = self.paths['data'] / 'trabajo-guardado-al-cerrar.txt'
        with patch.object(uninstall, '_stop_bound', side_effect=lambda *_: late.write_text('fixture')):
            with self.assertRaisesRegex(PortableError, 'vista previa'):
                self.remove(proposal)
        self.assertEqual(late.read_text(), 'fixture')
        self.assertTrue(self.root.is_dir())

    def test_does_not_ignore_new_user_file_in_log_directory(self):
        proposal = self.plans.issue(self.root)
        late = self.paths['logs'] / 'trabajo-del-usuario.txt'
        late.write_text('fixture')
        with self.assertRaisesRegex(PortableError, 'vista previa'):
            self.remove(proposal)
        self.assertTrue(late.is_file())

    def test_accepts_existing_managed_log_growing_during_shutdown(self):
        log = self.paths['logs'] / 'ollama.log'
        log.write_text('arranque\n')
        proposal = self.plans.issue(self.root)
        with patch.object(uninstall, '_stop_bound', side_effect=lambda *_: log.write_text('arranque\ncierre\n')):
            self.assertTrue(self.remove(proposal)['complete'])

    def test_resume_after_abrupt_exit_with_identity_already_removed(self):
        source = Path(uninstall.__file__).parent
        code = """
import os, sys
sys.path.insert(0, sys.argv[1])
import portable_uninstall as module
from pathlib import Path
root = Path(sys.argv[2])
original = module._delete_entries
def fault(*args, **kwargs):
    original(*args, **kwargs)
    prefix = args[3] if len(args) > 3 else kwargs.get('prefix', '')
    if not prefix:
        os._exit(91)
module._delete_entries = fault
p = module.UninstallPlans()
issued = p.issue(root)
p.consume(issued['operation_id'], root, str(root))
"""
        child = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(source), str(self.root)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(child.returncode, 91, child.stderr)
        quarantines = list(self.parent.glob('.studio-retirada-*'))
        self.assertEqual(len(quarantines), 1)
        self.assertFalse(self.root.exists())
        self.assertFalse((quarantines[0]/'payload'/'.studio-installation.json').exists())
        other = self.root
        prepared(other)
        recovered = uninstall.recover(quarantines[0], str(self.root))
        self.assertTrue(recovered['recovered'])
        self.assertFalse(recovered['root_absent'])
        self.assertTrue((other/'VERSION').is_file())
        self.assertFalse(quarantines[0].exists())

    def test_recovery_rejects_extra_file(self):
        original = uninstall._delete_entries
        with patch.object(uninstall, '_delete_entries', side_effect=OSError('interrupción simulada')):
            with self.assertRaisesRegex(PortableError, 'retirada'):
                self.remove(self.plans.issue(self.root))
        quarantine, = self.parent.glob('.studio-retirada-*')
        late = quarantine/'payload'/'projects'/'nuevo.txt'
        late.write_text('fixture')
        with self.assertRaises(PortableError):
            uninstall.recover(quarantine, str(self.root))
        self.assertEqual(late.read_text(), 'fixture')
        late.unlink()
        self.assertTrue(uninstall.recover(quarantine, str(self.root))['complete'])
        self.assertIs(uninstall._delete_entries, original)

    def test_recovery_refuses_a_directory_without_verified_journal(self):
        external = self.parent/'.studio-retirada-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
        external.mkdir(mode=0o700)
        copy = external/'payload'
        copy.mkdir()
        protected = copy/'ajeno.txt'
        protected.write_text('fixture')
        with self.assertRaises(PortableError):
            uninstall.recover(external, str(self.root))
        self.assertTrue(protected.is_file())
