"""Regressions for generation publication and storage accounting with fictitious data."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from identity_fixture382 import SOURCE, prepared
from release_activation import BASE, active_code, release_state
from tools.setup_target import clean_storage, managed_storage
from tools.update_release import apply_package, inspect_package, rollback


class Maintenance382Tests(unittest.TestCase):
    @patch('tools.update_release.verify_installed_runtime')  # This fixture tests transactions on a synthetic prefix.
    def test_publish_rollback_and_failed_check_preserve_runtime_and_data(self, _runtime):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp)
            root = lab/'installed copy'
            prepared(root, runtime=True)
            private = root/'.portable'
            private.mkdir(mode=0o700)
            (private/'data').mkdir()
            data = private/'data/receipt.bin'
            data.write_bytes(b'laboratory-only preference')
            package = lab/'candidate.zip'
            subprocess.run([sys.executable, "-B", str(SOURCE/"tools/package_release.py"), "--output", str(package)],
                           check=True, stdout=subprocess.DEVNULL)
            checksum = inspect_package(str(package))['sha256']
            phases = []
            probes = []
            def eligible(code, installed):
                self.assertEqual(installed, root)
                self.assertTrue((code/'VERSION').is_file())
                probes.append(code)
            stop = threading.Event()
            with self.assertRaisesRegex(ValueError,'Fallo controlado'):
                apply_package(root, str(package), checksum, verify=lambda *_: self.fail_health(),
                              report=phases.append, cancel=stop)
            self.assertEqual(release_state(root)['active'], BASE)
            self.assertFalse(any((private/'generations').iterdir()))
            state = apply_package(root, str(package), checksum, verify=eligible, report=phases.append, cancel=stop)
            self.assertEqual(state['previous'], BASE)
            self.assertEqual(active_code(root), probes[-1])
            original = rollback(root, verify=eligible, report=phases.append, cancel=stop)
            self.assertEqual(original['active'], BASE)
            self.assertEqual(original['previous'], state['active'])
            self.assertEqual(probes[-1], root)
            self.assertEqual(data.read_bytes(), b'laboratory-only preference')

    @staticmethod
    def fail_health():
        raise ValueError('Fallo controlado de salud.')

    def test_storage_counts_sparse_allocations_and_external_hardlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp)
            root = lab/'studio'
            (root/'.portable/cache').mkdir(parents=True)
            cached = root/'.portable/cache/señuelo'
            cached.write_bytes(b'x' * 8192)
            os.link(cached, lab/'externo')
            sparse = root/'.portable/cache/disperso'
            with sparse.open('wb') as fp:
                fp.truncate(512*1024*1024)
            snapshot = managed_storage(root)
            self.assertEqual(snapshot['logical_bytes'], sparse.stat().st_size+cached.stat().st_size)
            self.assertEqual(snapshot['allocated_bytes'], 512*(sparse.stat().st_blocks+cached.stat().st_blocks))
            self.assertEqual(snapshot['recoverable_upper_bytes'], 512*sparse.stat().st_blocks)
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(InterruptedError):
                managed_storage(root, cancel)

    def test_clearing_logs_keeps_the_records_required_for_offline_start_and_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp)
            root = lab/'Ollama-Studio'
            prepared(root, runtime=True)
            folder = root/'.portable/logs'
            folder.mkdir(parents=True)
            records = {'environment.json', 'environment.prefix', 'environment.spec.sha256',
                       'environment.lock.sha256', 'install.profile'}
            for name in records:
                (folder/name).write_text(name)
            (folder/'ollama.log').write_text('Registro de prueba que se puede retirar.')
            sentinel = lab/'recurso-externo.log'
            sentinel.write_text('Fuera de la instalación.')
            (folder/'enlace.log').symlink_to(sentinel)
            clean_storage(root, 'logs')
            self.assertEqual({entry.name for entry in folder.iterdir()}, records)
            for name in records:
                self.assertEqual((folder/name).read_text(), name)
            self.assertEqual(sentinel.read_text(), 'Fuera de la instalación.')

    def test_wrong_package_checksum_never_runs_health_or_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp)
            root = lab/'installed copy'
            prepared(root)
            (root/'.portable').mkdir(mode=0o700)
            package = lab/'candidate.zip'
            subprocess.run([sys.executable, "-B", str(SOURCE/"tools/package_release.py"), "--output", str(package)],
                           check=True, stdout=subprocess.DEVNULL)
            called = []
            with self.assertRaisesRegex(ValueError, 'huella SHA-256'):
                apply_package(root, str(package), hashlib.sha256(b'other').hexdigest(),
                              verify=lambda *x:called.append(x), report=lambda *_:None, cancel=threading.Event())
            self.assertEqual(called, [])
            self.assertEqual(release_state(root)['active'], BASE)
