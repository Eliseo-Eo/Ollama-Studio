"""Sign or verify a small SHA-256 statement for an Ollama Studio ZIP using Ed25519."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


def statement(package):
    with package.open('rb') as stream:
        archive = hashlib.file_digest(stream, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else stream_digest(stream)
    # The statement is reconstructed by the verifier, not read from an untrusted sidecar.
    return b'Ollama Studio release SHA-256 v1\n' + archive.encode('ascii') + b'\n'


def stream_digest(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


def openssl(arguments):
    process = subprocess.run(['openssl', *arguments], capture_output=True, timeout=20,
                             env={'PATH':'/usr/bin:/bin','LC_ALL':'C'})
    if process.returncode != 0:
        raise ValueError('OpenSSL no pudo procesar la firma Ed25519.')
    return process.stdout


def public_fingerprint(key, *, private):
    arguments = ['pkey', '-in', str(key), '-pubout', '-outform', 'DER']
    if not private:
        arguments.insert(1, '-pubin')
    der = openssl(arguments)
    # DER SubjectPublicKeyInfo prefix for Ed25519 per RFC 8410.
    if len(der) != 44 or not der.startswith(bytes.fromhex('302a300506032b6570032100')):
        raise ValueError('Se requiere una clave Ed25519.')
    return hashlib.sha256(der).hexdigest()


def use_signature(operation, package, key, signature, *, trusted_fingerprint=None):
    signing = operation == 'sign'
    fingerprint = public_fingerprint(key, private=signing)
    if not signing and trusted_fingerprint != fingerprint:
        raise ValueError('La huella de la clave pública no coincide con la identidad esperada.')
    if not signing and signature.stat().st_size != 64:
        raise ValueError('Una firma Ed25519 debe ocupar 64 bytes.')

    # OpenSSL 3.0 uses a seekable file for Ed25519 one-shot input.
    with tempfile.TemporaryDirectory(prefix='.studio-firma-', dir=signature.parent if signing else None) as temporary:
        message = Path(temporary)/'m'
        message.write_bytes(statement(package))
        args = ['pkeyutl', '-rawin', '-in', str(message), '-inkey', str(key)]
        if signing:
            raw = openssl([*args, '-sign'])
            if len(raw) != 64:
                raise ValueError('El firmante no devolvió una firma Ed25519 válida.')
            with signature.open('xb') as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
        else:
            openssl([*args, '-verify', '-pubin', '-sigfile', str(signature)])
    return fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    fingerprint = commands.add_parser('fingerprint')
    fingerprint.add_argument('key', type=Path)
    for operation in ('sign', 'verify'):
        action = commands.add_parser(operation)
        action.add_argument('package', type=Path)
        action.add_argument('key', type=Path)
        action.add_argument('signature', type=Path)
        if operation == 'verify':
            action.add_argument('--trusted-fingerprint', required=True)
    args = parser.parse_args()
    try:
        if args.operation == 'fingerprint':
            result = public_fingerprint(args.key, private=False)
        else:
            result = use_signature(args.operation, args.package, args.key, args.signature,
                                   trusted_fingerprint=getattr(args, 'trusted_fingerprint', None))
        print(f'Clave Ed25519 SHA-256 {result}')
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, f'{exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
