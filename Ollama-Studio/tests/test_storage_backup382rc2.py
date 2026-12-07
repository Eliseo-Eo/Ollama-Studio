"""Verifica un respaldo selectivo, su integridad y su restauración sin colisiones."""
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest

from identity_fixture382 import prepared
from portable_runtime import layout
from tools.storage_backup import export_backup, restore_backup


class StorageBackupTests(unittest.TestCase):
    def setUp(self):
        # The acceptance boundary requires the export target outside the installed
        # validator's TMPDIR. This private lab folder stands in for that target.
        temp = tempfile.TemporaryDirectory(prefix='studio-respaldo-qa-', dir='/tmp')
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.origin = self.parent/'origen'
        self.target = self.parent/'destino'
        prepared(self.origin)
        prepared(self.target)
        self.paths = layout(self.origin)
        self.destination = layout(self.target)
        self.backup = self.parent/'Conservar datos ñ'
        self.cancel = threading.Event()

    def test_export_and_restore_projects_and_history(self):
        project = self.paths['project']/'documento ñ.txt'
        project.write_text('proyecto de laboratorio')
        history = self.paths['data']/'conversations'
        history.mkdir()
        (history/'h000.json').write_bytes(b'{"id":"h000","messages":[]}')
        chosen = ['projects','conversations']
        result = export_backup(self.origin, str(self.backup), chosen, cancel=self.cancel)
        self.assertEqual(result['categories'], chosen)
        self.assertEqual(hashlib.sha256((self.backup/'respaldo.json').read_bytes()).hexdigest(), result['sha256'])
        for category in chosen:
            restore_backup(self.target, str(self.backup), category, result['sha256'], cancel=self.cancel)
        copy = self.destination['project']/project.name
        self.assertEqual(copy.read_bytes(), project.read_bytes())
        self.assertEqual((self.destination['data']/'conversations/h000.json').read_bytes(),
                         (history/'h000.json').read_bytes())
        with self.assertRaisesRegex(ValueError,'contiene datos'):
            restore_backup(self.target, str(self.backup), 'projects', result['sha256'], cancel=self.cancel)

    def test_reject_tampering_without_writing_destination(self):
        project = self.paths['project']/'trabajo.txt'
        project.write_text('contenido')
        result = export_backup(self.origin, str(self.backup), ['projects'], cancel=self.cancel)
        (self.backup/'projects/projects/Inicio/trabajo.txt').write_text('cambio')
        with self.assertRaisesRegex(ValueError,'contenido del respaldo'):
            restore_backup(self.target, str(self.backup), 'projects', result['sha256'], cancel=self.cancel)
        self.assertEqual(list(self.destination['project'].iterdir()), [])

    def test_refuse_an_export_inside_an_installation(self):
        with self.assertRaisesRegex(ValueError, 'fuera'):
            export_backup(self.origin, str(self.target/'ajeno'), ['projects'], cancel=self.cancel)
        self.assertTrue(self.target.is_dir())
