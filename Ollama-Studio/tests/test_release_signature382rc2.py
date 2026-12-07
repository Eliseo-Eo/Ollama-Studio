import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest

from tools.release_signature import public_fingerprint, use_signature


@unittest.skipUnless(shutil.which('openssl'), 'OpenSSL no disponible')
class SignatureTests(unittest.TestCase):
    def test_sign_then_verify_exact_bytes_and_trusted_key(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private, public = root/'private.pem', root/'public.pem'
            subprocess.run(['openssl','genpkey','-algorithm','ED25519','-out',str(private)], check=True)
            subprocess.run(['openssl','pkey','-in',str(private),'-pubout','-out',str(public)], check=True)
            archive, signature = root/'artefacto.zip', root/'artefacto.sig'
            archive.write_bytes(b'datos ficticios de ensayo')
            sha = public_fingerprint(public, private=False)
            self.assertEqual(use_signature('sign', archive, private, signature), sha)
            self.assertEqual(use_signature('verify', archive, public, signature, trusted_fingerprint=sha), sha)
            with self.assertRaisesRegex(ValueError, 'huella'):
                use_signature('verify', archive, public, signature, trusted_fingerprint='0'*64)
            archive.write_bytes(b'datos cambiados')
            with self.assertRaisesRegex(ValueError, 'procesar la firma'):
                use_signature('verify', archive, public, signature, trusted_fingerprint=sha)
