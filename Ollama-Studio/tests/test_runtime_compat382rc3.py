"""Regression of locked runtime updates using fictitious generations."""
import hashlib
import io
import json
from pathlib import Path
import platform
import subprocess
import threading
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from identity_fixture382 import SOURCE, prepared
from release_activation import BASE, GENERATIONS, release_state
from tools.runtime_compatibility import LOCK_DIR, PLATFORMS, installed_contract, verify_installed_runtime
from tools.update_release import apply_package, archive_manifest, same_runtime

LOCK = 'bootstrap/locks/linux-64-base-lock.yml'
WEB_LOCK = 'bootstrap/locks/linux-64-web.txt'


def contents():
    return {path: (SOURCE/path).read_bytes() for path in (
        'VERSION', 'PORTABLE', 'portable_runtime.py', 'ollama_studio.py',
        'portable-environment.txt', 'requirements-web.txt', 'bootstrap/SOURCES.json',
        'portable_bootstrap.sh', 'release_activation.py', 'tools/release_health.py',
        'web/index.html', 'INICIAR.sh', 'INSTALAR.sh', 'DESINSTALAR.sh',
        *(path.relative_to(SOURCE).as_posix() for path in (SOURCE/'bootstrap/locks').iterdir()),
    )}


def release(files):
    return {'version': files['VERSION'].decode().strip(), 'application': 'Ollama Studio', 'root_folder': 'Ollama-Studio',
            'models_included': False, 'private_runtime_included': False,
            'files': [{'path': name, 'bytes':len(data), 'sha256':hashlib.sha256(data).hexdigest(), 'mode':'0o644'}
                      for name,data in sorted(files.items())]}


def candidate(files):
    archive = io.BytesIO()
    with ZipFile(archive, 'w') as zipper:
        for name, raw in {**files,'RELEASE.json':json.dumps(release(files)).encode()}.items():
            zipper.writestr('Ollama-Studio/'+name, raw)
    return ZipFile(archive)


class RuntimeCompatibilityTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix='studio-rc3-compat-')
        self.addCleanup(sandbox.cleanup)
        self.active = Path(sandbox.name)/'generación vigente'
        self.active.mkdir()
        self.files = contents()
        self.install(self.files)

    def install(self, files):
        for outdated in (self.active/'bootstrap/locks').glob('*'):
            outdated.unlink()
        for path, data in files.items():
            dest = self.active/path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        (self.active/'RELEASE.json').write_text(json.dumps(release(files)))

    def compare(self, files):
        with candidate(files) as package:
            _, found, _, _ = archive_manifest(package)
            same_runtime(package, found, self.active)

    def test_changed_conda_lock_rejects_candidate_even_when_legacy_specs_match(self):
        changed = {**self.files, LOCK: self.files[LOCK]+b'\n# alternate lock\n'}
        with self.assertRaisesRegex(ValueError, 'linux-64-base-lock.yml.*instalación separada'):
            self.compare(changed)

    def test_identical_conda_and_pypi_locks_remain_compatible(self):
        self.assertIsNone(self.compare(self.files))

    def test_changed_pypi_lock_rejects_candidate(self):
        changed = {**self.files, WEB_LOCK: self.files[WEB_LOCK]+b'\n# alternate wheel lock\n'}
        with self.assertRaisesRegex(ValueError, 'linux-64-web.txt'):
            self.compare(changed)

    def test_missing_lock_with_valid_package_manifest_is_rejected(self):
        changed = {name: content for name,content in self.files.items() if name != LOCK}
        with self.assertRaisesRegex(ValueError, 'Faltan candados'):
            self.compare(changed)

    def test_corrupt_locks_are_rejected_even_when_both_generations_agree(self):
        for name in (LOCK, WEB_LOCK):
            with self.subTest(name=name):
                corrupt = {**self.files, name:b'corrupt metadata\n'}
                self.install(corrupt)
                with self.assertRaisesRegex(ValueError, 'Candado inválido'):
                    self.compare(corrupt)

    def test_modified_legacy_dependency_spec_rejects_candidate(self):
        name = 'portable-environment.txt'
        with self.assertRaisesRegex(ValueError, name):
            self.compare({**self.files, name:self.files[name]+b'\n# incompatible requirement\n'})

    def test_candidates_cannot_change_engine_version_or_target_architecture(self):
        name = 'portable_runtime.py'
        for old,new,reason in ((b"OLLAMA_VERSION = 'v0.40.19'",b"OLLAMA_VERSION = 'v9.0.0'",'versión'),
                               (b"'arch': 'amd64'", b"'arch': 'arm64'",'plataforma')):
            with self.subTest(reason=reason):
                self.assertIn(old,self.files[name])
                with self.assertRaisesRegex(ValueError, reason):
                    self.compare({**self.files, name:self.files[name].replace(old,new,1)})

    def test_historical_unlocked_versions_are_compatible_only_among_equal_contracts(self):
        unlocked = {name:raw for name,raw in self.files.items() if not name.startswith(LOCK_DIR)}
        self.install(unlocked)
        self.assertIsNone(self.compare(unlocked))
        with self.assertRaisesRegex(ValueError, 'histórico sin candados'):
            self.compare(self.files)

    def test_incompatible_package_does_not_run_health_or_publish_a_generation(self):
        root = self.active.parent/'instalación preparada'
        prepared(root, runtime=True)
        (root/'.portable').mkdir(mode=0o700)
        bad = {**self.files, LOCK:self.files[LOCK]+b'\n# different contract\n'}
        path = root.parent/'candidato.zip'
        with candidate(bad) as package:
            path.write_bytes(package.fp.getvalue())
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError,'instalación separada'):
            apply_package(root,str(path),sha,verify=lambda *_:self.fail('No debe arrancar el candidato.'),
                          report=lambda *_: None,cancel=threading.Event())
        self.assertEqual(release_state(root)['active'],BASE)
        self.assertFalse((root/GENERATIONS).exists())

    def installed_state(self):
        root = self.active
        prefix = root/'.portable/env'
        (prefix/'bin').mkdir(parents=True)
        (prefix/'conda-meta').mkdir()
        python = prefix/'bin/python'
        python.write_text('#!/bin/bash\nexit 0\n')
        python.chmod(0o755)
        logs = root/'.portable/logs'
        logs.mkdir()
        (logs/'environment.json').write_text(json.dumps({'prefix':str(prefix),'status':'ready'}))
        (logs/'install.profile').write_text('base\n')
        (logs/'environment.prefix').write_text(str(prefix)+'\n')
        machine = 'aarch64' if platform.machine() in ('arm64','aarch64') else 'x86_64'
        tag = PLATFORMS[machine]
        fingerprint = hashlib.sha256(self.files[f'{LOCK_DIR}{tag}-base-lock.yml']+
                                     self.files[f'{LOCK_DIR}{tag}-web.txt']).hexdigest()
        (logs/'environment.lock.sha256').write_text(fingerprint+'\n')
        return root,logs,machine

    def test_architecture_of_installed_prefix_must_agree_with_identity(self):
        root,_,machine = self.installed_state()
        other = 'aarch64' if machine=='x86_64' else 'x86_64'
        with self.assertRaisesRegex(ValueError,'arquitectura'):
            verify_installed_runtime(root, root, {'architecture':other}, installed_contract(root))

    def test_wrong_profile_hash_never_invokes_the_private_interpreter(self):
        root,logs,machine = self.installed_state()
        (logs/'install.profile').write_text('extended\n')
        with patch('tools.runtime_compatibility.subprocess.run') as run:
            with self.assertRaisesRegex(ValueError,'huella instalada'):
                verify_installed_runtime(root, root, {'architecture':machine}, installed_contract(root))
            run.assert_not_called()

    def test_prefix_moved_or_replaced_is_rejected(self):
        root,logs,machine = self.installed_state()
        (logs/'environment.prefix').write_text(str(root.parent/'prefijo ajeno')+'\n')
        with self.assertRaisesRegex(ValueError,'prefijo'):
            verify_installed_runtime(root, root, {'architecture':machine}, installed_contract(root))

    def test_private_inventory_must_match_before_compatible_update(self):
        root,_,machine = self.installed_state()
        with patch('tools.runtime_compatibility.subprocess.run',return_value=subprocess.CompletedProcess([],1)) as run:
            with self.assertRaisesRegex(ValueError,'inventario instalado'):
                verify_installed_runtime(root, root, {'architecture':machine}, installed_contract(root))
            self.assertEqual(run.call_args[0][0][0],str(root/'.portable/env/bin/python'))
