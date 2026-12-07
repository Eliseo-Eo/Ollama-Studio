"""Release boundaries: private sentinels stay out, shipped source/assets stay in."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SOURCE = Path(__file__).resolve().parents[1] / 'tools' / 'package_release.py'
spec = importlib.util.spec_from_file_location('studio_release_packager', SOURCE)
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class Packaging36Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio-package-private-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'Ollama-Studio'
        self.root.mkdir()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def test_known_secrets_and_nested_runtime_caches_are_excluded(self):
        private = ['.env.txt', 'secrets.txt', 'credentials.production.txt',
                   'docs/informe.md.bak', 'vendor/modelo.GGUF', 'tests/pesos.safetensors',
                   'docs/secrets.json', 'web/.env', 'web/.env.production',
                   'web/config.env', 'docs/API_KEY.json', 'tests/credentials.yaml',
                   'examples/id_ed25519', 'docs/backup.key.bak', 'vendor/key.PEM',
                   'vendor/private.p12', 'vendor/private.pfx', 'tools/.netrc',
                   'tools/.npmrc', 'tests/.venv/runtime.py', 'tests/.dev-venv/runtime.py',
                   'web/node_modules/package/index.js', 'docs/qa_private/history.json',
                   'tools/qa-session/result.json', 'tests/.pytest_cache/data.json',
                   'vendor/cache/data.json', 'web/.cache-secrets/data.json',
                   'docs/playwright-report/result.json', 'tools/test-results/result.json',
                   'examples/Proyectos/personal.py', 'tests/.portable/models/weight.bin']
        public = ['README.md', 'portable-environment.txt', 'tests/test_documents.py',
                  'tools/qa_browser.py', 'docs/ARQUITECTURA.md', 'vendor/fonts/LICENSE-Noto.txt',
                  'vendor/fonts/NotoSansSymbols2-Regular.ttf', 'bootstrap/LICENSE-mamba.txt',
                  'bootstrap/micromamba-linux-64', 'bootstrap/SOURCES.json',
                  '.github/workflows/tests.yml']
        for name in private:
            self.write(name, 'SENTINEL_PRIVATE_DO_NOT_DISTRIBUTE')
        for name in public:
            self.write(name, 'public fixture')
        with patch.object(packager, 'ROOT', self.root):
            selected = list(packager.sources())
        names = {relative.as_posix() for _, relative in selected}
        self.assertEqual(names, set(public))
        self.assertFalse(any('SENTINEL_PRIVATE' in path.read_text() for path, _ in selected))

    def test_actual_zip_manifest_keeps_assets_and_excludes_private_sentinels(self):
        self.write('VERSION', '3.6.0\n')
        self.write('PORTABLE', 'portable\n')
        self.write('README.md', 'Public instructions')
        for number in range(60):
            self.write(f'tests/test_case_{number}.py', '# public test fixture\n')
        self.write('bootstrap/micromamba-linux-64', 'bundled executable fixture')
        self.write('vendor/fonts/LICENSE-Noto.txt', 'font license fixture')
        self.write('vendor/fonts/Font.ttf', 'font fixture')
        self.write('web/.env', 'SENTINEL_PRIVATE')
        self.write('docs/credentials.json', '{"key":"SENTINEL_PRIVATE"}')
        self.write('secrets.txt', 'SENTINEL_PRIVATE')
        self.write('tests/.dev-venv/private.txt', 'SENTINEL_PRIVATE')
        output = self.base / 'release.zip'
        with patch.object(packager, 'ROOT', self.root), patch.object(sys, 'argv',
                ['package_release.py', '--output', str(output)]), contextlib.redirect_stdout(io.StringIO()):
            packager.main()
        with zipfile.ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            manifest = json.loads(archive.read('Ollama-Studio/RELEASE.json'))
            listed = {item['path'] for item in manifest['files']}
            self.assertIn('vendor/fonts/Font.ttf', listed)
            self.assertIn('vendor/fonts/LICENSE-Noto.txt', listed)
            self.assertIn('tests/test_case_59.py', listed)
            for name in archive.namelist():
                self.assertNotIn(b'SENTINEL_PRIVATE', archive.read(name))
            self.assertNotIn('web/.env', listed)
            self.assertNotIn('secrets.txt', listed)
            mode = archive.getinfo('Ollama-Studio/bootstrap/micromamba-linux-64').external_attr >> 16
            self.assertEqual(mode & 0o777, 0o755)
        self.assertTrue(output.with_suffix('.sha256').is_file())


if __name__ == '__main__':
    unittest.main()
