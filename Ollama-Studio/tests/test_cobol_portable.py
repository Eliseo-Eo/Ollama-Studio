"""Private COBOL toolchain discovery and readonly sandbox paths."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cobol_runner as runner


class PortableCobolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='studio cobol paths ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'Ollama-Studio'
        self.prefix = self.root / '.portable/env'
        (self.prefix / 'bin').mkdir(parents=True)
        (self.prefix / 'lib').mkdir()
        (self.prefix / 'share/gnucobol/config').mkdir(parents=True)
        (self.prefix / 'share/gnucobol/copy').mkdir()
        self.context = patch.object(runner, '_APP_ROOT', self.root)
        self.context.start(); self.addCleanup(self.context.stop)
        self.environment = patch.dict(os.environ, {'STUDIO_PORTABLE_ROOT': str(self.root), 'PATH': '/untrusted-project/bin'})
        self.environment.start(); self.addCleanup(self.environment.stop)
        self.arch = patch.object(runner.platform, 'machine', return_value='x86_64')
        self.arch.start(); self.addCleanup(self.arch.stop)

    def executable(self, name):
        path = self.prefix / 'bin' / name
        path.write_text('#!/bin/sh\nexit 0\n')
        path.chmod(0o755)
        return path

    def test_discovers_prefixed_compiler_and_private_programs(self):
        for name in ('cobc', 'bwrap', 'prlimit', 'sh'):
            expected = self.executable(name)
            self.assertEqual(runner._program(name), str(expected))
        compiler = self.executable('x86_64-conda-linux-gnu-cc')
        self.assertEqual(runner._program('gcc'), str(compiler))
        self.assertNotIn('/untrusted-project', runner._trusted_path())

    def test_private_internal_links_allowed_but_outside_program_rejected(self):
        compiler = self.executable('real-compiler')
        (self.prefix / 'bin/cobc').symlink_to(compiler.name)
        self.assertEqual(runner._program('cobc'), str(self.prefix / 'bin/cobc'))
        (self.prefix / 'bin/cobc').unlink()
        (self.prefix / 'bin/cobc').symlink_to('/bin/sh')
        with patch.object(runner, '_SYSTEM_PATH', '/nonexistent'):
            self.assertIsNone(runner._program('cobc'))

    def test_seccomp_library_is_discovered_without_ld_library_path(self):
        library = self.prefix / 'lib/libseccomp.so.2.6.2'
        library.write_bytes(b'library-discovery-fixture-not-loaded')
        (self.prefix / 'lib/libseccomp.so.2').symlink_to(library.name)
        self.assertEqual(runner._seccomp_library(), str(self.prefix / 'lib/libseccomp.so.2'))
        (self.prefix / 'lib/libseccomp.so.2').unlink()
        (self.prefix / 'lib/libseccomp.so.2').symlink_to('/outside/unchecked.so')
        with patch.object(runner.ctypes.util, 'find_library', return_value=None):
            self.assertIsNone(runner._seccomp_library())

    def test_unrelated_marker_and_linked_environment_are_not_trusted(self):
        with patch.dict(os.environ, {'STUDIO_PORTABLE_ROOT': '/another-app'}):
            self.assertIsNone(runner._portable_prefix())
        moved = self.prefix.with_name('real-env')
        self.prefix.rename(moved)
        self.prefix.symlink_to(moved)
        self.assertIsNone(runner._portable_prefix())

    def test_sandbox_binds_only_private_runtime_not_models_data_or_home(self):
        programs = {name: str(self.executable(name)) for name in ('cobc', 'bwrap', 'prlimit', 'sh')}
        programs['gcc'] = str(self.executable('x86_64-conda-linux-gnu-cc'))
        for compiling in (True, False):
            with self.subTest(compiling=compiling):
                cmd = runner._sandbox_command(programs, sources=self.root / 'snapshot',
                    output=self.root / 'out', source_path='main.cob', seccomp_fd=7, info_fd=8,
                    compiling=compiling)
                self.assertIn(str(self.prefix), cmd)
                position = cmd.index(str(self.prefix))
                self.assertEqual(cmd[position - 1], '--ro-bind')
                self.assertEqual(cmd[position + 1], str(self.prefix))
                for path in (self.root, self.root / '.portable', self.root / '.portable/models',
                             self.root / '.portable/home', self.root / '.portable/data'):
                    self.assertNotIn(str(path), cmd)
                path_index = cmd.index('PATH')
                self.assertEqual(cmd[path_index + 1], str(self.prefix / 'bin') + ':/usr/bin:/bin' if compiling else '/nonexistent')
                self.assertIn('--unshare-all', cmd)
                self.assertIn('--seccomp', cmd)
                if compiling:
                    self.assertEqual(cmd[cmd.index('COB_CC') + 1], '/studio-toolchain/bin/x86_64-conda-linux-gnu-cc')
                    self.assertIn(str(self.prefix / 'share/gnucobol/config'), cmd)
                    self.assertIn(str(self.prefix / 'share/gnucobol/copy'), cmd)


    def test_space_in_private_prefix_is_replaced_only_in_sandbox_specs_copy(self):
        programs = {name:str(self.executable(name)) for name in ('cobc','bwrap','prlimit','sh')}
        programs['gcc'] = str(self.executable('x86_64-conda-linux-gnu-cc'))
        specs = self.prefix/'lib/gcc/x86_64-conda-linux-gnu/test/specs'
        specs.parent.mkdir(parents=True)
        original = f"*link:\n-L{self.prefix}/lib\n"
        specs.write_text(original)
        out = self.root/'out'
        out.mkdir()
        arguments = runner._sandbox_command(programs, sources=self.root/'snapshot', output=out,
            source_path='programa.cob', seccomp_fd=7, info_fd=8, compiling=True)
        (copy,) = out.glob('compiler-*.specs')
        self.assertIn(str(copy), arguments)
        self.assertIn('-L/studio-toolchain/lib', copy.read_text())
        self.assertEqual(specs.read_text(), original)



if __name__ == '__main__':
    unittest.main()
