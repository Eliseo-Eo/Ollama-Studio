"""Regresiones defensivas mediante carpetas ficticias y APIs de mantenimiento."""
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from identity_fixture382 import prepared
from installation_identity import IDENTITY_NAME, IdentityError, classify, read_installation
from portable_runtime import PortableError, Supervisor, child_environment, layout, process_listens
from portable_uninstall import UninstallPlans


class InstallationIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='studio-identidad-382-')
        self.addCleanup(self.temporary.cleanup)
        self.parent = Path(self.temporary.name)
        self.root = self.parent / 'Instalación ñ con espacios'
        prepared(self.root)
        self.paths = layout(self.root)
        self.plans = UninstallPlans()

    def consume(self, plan, *, keep=False):
        return self.plans.consume(plan['operation_id'], self.root, str(self.root), keep)

    def test_installation_uuid_and_private_data(self):
        first = read_installation(self.root)
        second = self.parent / 'Segunda instalación'
        prepared(second)
        self.assertNotEqual(read_installation(second)['installation_id'], first['installation_id'])
        self.assertEqual(classify(self.root), 'dedicated')
        self.assertEqual(first['root'], str(self.root))
        self.assertFalse((self.root/IDENTITY_NAME).stat().st_mode & 0o077)
        result = self.consume(self.plans.issue(self.root))
        self.assertTrue(result['root_absent'])
        self.assertTrue(result['complete'])
        self.assertTrue(second.is_dir())

    def test_unregistered_distribution_does_not_become_uninstallable(self):
        (self.root / IDENTITY_NAME).unlink()
        self.assertEqual(classify(self.root), 'distribution')
        with self.assertRaises(PortableError):
            self.plans.issue(self.root)
        self.assertTrue((self.root / 'VERSION').is_file())

    def test_corrupt_ownership_record_stops_maintenance(self):
        (self.root / IDENTITY_NAME).write_text('{')
        self.assertEqual(classify(self.root), 'unverified')
        with self.assertRaises(IdentityError):
            read_installation(self.root)
        self.assertTrue((self.root / '.portable').is_dir())

    def test_plan_is_consumed_after_partial_removal(self):
        kept = self.root / 'projects' / 'trabajo.txt'
        kept.write_text('contenido de ensayo')
        plan = self.plans.issue(self.root, keep_projects=True)
        result = self.consume(plan, keep=True)
        self.assertFalse(result['root_absent'])
        self.assertTrue(result['target_absent'])
        self.assertEqual(kept.read_text(), 'contenido de ensayo')
        with self.assertRaisesRegex(PortableError, 'ya fue utilizado'):
            self.consume(plan, keep=True)

    def test_new_content_requires_another_plan(self):
        plan = self.plans.issue(self.root)
        artifact = self.paths['project'] / 'resultado.txt'
        artifact.write_text('resultado nuevo')
        with self.assertRaisesRegex(PortableError, 'Cambió la identidad o el contenido'):
            self.consume(plan)
        self.assertTrue(artifact.is_file())
        self.assertTrue(self.consume(self.plans.issue(self.root))['root_absent'])

    def test_unrecognized_root_file_blocks_even_total_preview(self):
        foreign = self.root / 'fuera-del-manifiesto.txt'
        foreign.write_text('archivo ajeno')
        with self.assertRaisesRegex(PortableError, 'no reconocido'):
            self.plans.issue(self.root)
        self.assertEqual(foreign.read_text(), 'archivo ajeno')

    def test_registered_root_move_requires_repair_or_adoption(self):
        moved = self.parent / 'Trasladada'
        self.root.rename(moved)
        self.assertEqual(classify(moved), 'unverified')
        with self.assertRaisesRegex(PortableError, 'no coincide'):
            self.plans.issue(moved)
        self.assertTrue(moved.is_dir())

    def test_hardlink_to_external_file_is_counted_as_shared(self):
        protected = self.parent / 'archivo compartido'
        protected.write_bytes(b'contenido de ensayo')
        link = self.paths['cache'] / 'cache-enlazada'
        link.hardlink_to(protected)
        proposal = self.plans.issue(self.root)
        self.assertEqual(proposal['shared_link_bytes'], protected.stat().st_blocks*512)
        self.assertTrue(self.consume(proposal)['root_absent'])
        self.assertEqual(protected.read_bytes(), b'contenido de ensayo')


    def test_open_file_must_be_closed_by_its_owner_before_removal(self):
        data = self.paths['data'] / 'registro-en-uso.txt'
        data.write_text('fixture de usuario')
        holder = subprocess.Popen(
            [sys.executable, '-c', 'import sys,time; stream=open(sys.argv[1]); print("LISTO",flush=True); time.sleep(30)', str(data)],
            stdout=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'LISTO')
            with self.assertRaisesRegex(PortableError, 'mantiene un archivo abierto'):
                self.consume(self.plans.issue(self.root))
            self.assertIsNone(holder.poll())
            self.assertTrue(data.is_file())
        finally:
            holder.terminate()
            holder.wait(timeout=5)
            holder.stdout.close()
        self.assertTrue(self.consume(self.plans.issue(self.root))['complete'])

    def test_two_owned_ports_and_processes_are_verified_after_removal(self):
        def worker(supervisor, role):
            with socket.socket() as reserved:
                reserved.bind(('127.0.0.1', 0))
                port = reserved.getsockname()[1]
            args = [sys.executable, '-c',
                    'import socket,sys,time; server=socket.socket(); server.bind(("127.0.0.1",int(sys.argv[1]))); server.listen(); time.sleep(30)',
                    str(port)]
            child = supervisor.launch(args, child_environment(self.paths, port), role=role)
            for _ in range(40):
                if process_listens(child.pid, port):
                    return child, port
                time.sleep(.025)
            self.fail('El trabajador de laboratorio no abrió su socket.')

        with Supervisor(self.paths) as supervisor:
            studio, studio_port = worker(supervisor, 'studio')
            motor, motor_port = worker(supervisor, 'ollama')
            supervisor.record['ui_url'] = f'http://127.0.0.1:{studio_port}'
            supervisor.record['ollama_url'] = f'http://127.0.0.1:{motor_port}'
            supervisor.publish()
            result = self.consume(self.plans.issue(self.root))
            self.assertTrue(result['complete'])
            self.assertEqual(result['observed_ports'], [studio_port, motor_port])
            self.assertEqual(result['ports_still_listening'], [])
            self.assertEqual(result['own_processes_alive'], [])
            self.assertIsNotNone(studio.wait(timeout=5))
            self.assertIsNotNone(motor.wait(timeout=5))


if __name__ == '__main__':
    unittest.main()
