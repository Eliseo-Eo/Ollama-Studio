"""Interrupciones del proceso de mantenimiento en un entorno sin datos reales."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from identity_fixture382 import SOURCE, prepared
from release_activation import BASE, GENERATIONS, release_state


class UpdateRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lab = tempfile.TemporaryDirectory()
        cls.addClassCleanup(lab.cleanup)
        cls.package = Path(lab.name)/'candidato.zip'
        subprocess.run([sys.executable, '-B', str(SOURCE/'tools/package_release.py'), '--output',
                        str(cls.package)], check=True, stdout=subprocess.DEVNULL)
        cls.sha = hashlib.sha256(cls.package.read_bytes()).hexdigest()

    def setUp(self):
        lab = tempfile.TemporaryDirectory()
        self.addCleanup(lab.cleanup)
        self.root = Path(lab.name)/'Studio ensayo'
        prepared(self.root)
        (self.root/'.portable').mkdir(mode=0o700)
        for name in ('portable-environment.txt', 'requirements-web.txt', 'bootstrap/SOURCES.json'):
            target = self.root/name
            target.parent.mkdir(exist_ok=True)
            target.write_bytes((SOURCE/name).read_bytes())

    def child(self, boundary):
        code = r"""
import json, os, sys, threading
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tools import update_release as m
root, checkpoint = Path(sys.argv[2]), sys.argv[5]
if checkpoint == 'recover':
    print(json.dumps(m.recover_pending(root)))
else:
    before = m.publish
    def publish(*args):
        result = before(*args)
        os._exit(79)
    def probe(*_):
        if checkpoint == 'probe':
            os._exit(78)
    if checkpoint == 'committed':
        m.publish = publish
    m.apply_package(root, sys.argv[3], sys.argv[4], verify=probe, report=lambda *_: None, cancel=threading.Event())
"""
        return subprocess.run([sys.executable, '-I', '-B', '-c', code, str(SOURCE), str(self.root), str(self.package),
                               self.sha, boundary], capture_output=True, text=True, check=False)

    def test_abrupt_exit_before_commit_keeps_active_and_cleans_on_recovery(self):
        child = self.child('probe')
        self.assertEqual(child.returncode, 78, child.stderr)
        self.assertEqual(release_state(self.root)['active'], BASE)
        self.assertEqual(len(list((self.root/GENERATIONS).iterdir())), 1)
        status = self.child('recover')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)['status'], 'discarded')
        self.assertEqual(list((self.root/GENERATIONS).iterdir()), [])

    def test_abrupt_exit_after_commit_keeps_committed_generation(self):
        child = self.child('committed')
        self.assertEqual(child.returncode, 79, child.stderr)
        state = release_state(self.root)
        self.assertNotEqual(state['active'], BASE)
        status = self.child('recover')
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)['status'], 'committed')
        self.assertEqual(release_state(self.root), state)
        self.assertTrue((self.root/GENERATIONS/state['active']/'VERSION').is_file())
