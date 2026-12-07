#!/usr/bin/env python3
"""Build a source release with hashes and exclusions for known private paths.

Filename exclusions are a safeguard, not a detector of every secret. Review the
source contents before publishing; an arbitrary public filename can hold data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TREES = {'web', 'tests', 'bootstrap', 'vendor', 'examples', 'docs', 'tools', '.github'}
EXCLUDED = {'__pycache__', '.pytest_cache', '.git', '.portable', 'node_modules', '.venv',
            'projects', 'proyectos', 'models', 'state', 'attachments', 'conversations', 'jobs', 'exports', 'backups',
            'datos-locales', '.installation', '.runtime', '.dev', '.dev-venv', 'venv',
            '.cache', 'cache', 'caches', '.mypy_cache', '.ruff_cache', '.tox', '.nox',
            '.qa', 'qa', 'playwright-report', 'test-results', '.playwright',
            '.hypothesis', '.npm', '.conda', '.mamba', '.ipynb_checkpoints', 'coverage', 'dist', 'build'}
ROOT_SUFFIXES = {'.py', '.sh', '.md', '.txt'}
PRIVATE_NAMES = {'.npmrc', '.pypirc', '.netrc', '.envrc', '.ds_store', 'thumbs.db',
                 '.coverage', 'coverage.xml', 'changes.jsonl'}
PRIVATE_PREFIXES = {'credential', 'credentials', 'secret', 'secrets', 'token', 'tokens',
                    'api_key', 'api-key', 'apikey', 'access_token', 'refresh_token'}
PRIVATE_SUFFIXES = {'.pem', '.key', '.p12', '.pfx'}


def excluded_directory(name):
    value = name.casefold()
    return (value in EXCLUDED or value.startswith(('qa_', 'qa-', '.qa_', '.qa-',
                                                   '.venv-', '.dev-venv-', '.cache-'))
            or value.endswith('_cache'))


def private_filename(name):
    value = name.casefold()
    first = value.lstrip('.').split('.', 1)[0]
    return (value in PRIVATE_NAMES or value == '.env' or value.startswith(('.env.', 'env.'))
            or value.endswith('.env') or first in PRIVATE_PREFIXES
            or value.startswith(('id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa'))
            or bool(PRIVATE_SUFFIXES.intersection(Path(value).suffixes)))


def sources():
    for directory, folders, names in os.walk(ROOT, followlinks=False):
        parent = Path(directory)
        folders[:] = sorted(name for name in folders if not excluded_directory(name) and
                            (parent != ROOT or name in TREES))
        for name in folders:
            if (parent / name).is_symlink():
                raise ValueError('No se empaquetan carpetas enlazadas: ' + str((parent / name).relative_to(ROOT)))
        for name in sorted(names):
            path = parent / name
            relative = path.relative_to(ROOT)
            if private_filename(name):
                continue
            if path.suffix.casefold() in {'.pyc', '.pyo', '.log', '.zip', '.bak', '.gguf', '.safetensors', '.onnx', '.pt', '.pth'}:
                continue
            if parent == ROOT and not (path.suffix in ROOT_SUFFIXES or path.name in {'VERSION', 'PORTABLE', '.gitignore'}):
                continue
            if path.is_symlink():
                raise ValueError('No se empaquetan enlaces: ' + str(relative))
            if path.is_file():
                yield path, relative


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    version = (ROOT / 'VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('VERSION debe contener una versión semántica.')
    files = list(sources())
    if len(files) < 60:
        raise ValueError('El proyecto parece incompleto.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    manifest = {'application': 'Ollama Studio', 'version': version, 'root_folder': 'Ollama-Studio',
                'models_included': False, 'private_runtime_included': False, 'files': []}
    channel_file = ROOT / 'RELEASE_CHANNEL.txt'
    if channel_file.is_file():
        channel = channel_file.read_text(encoding='ascii').strip()
        if not re.fullmatch(r'RC[1-9][0-9]{0,3}', channel):
            raise ValueError('Canal de publicación inválido.')
        manifest['release'] = f'{version} {channel}'
    with zipfile.ZipFile(args.output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path, relative in files:
            raw = path.read_bytes()
            executable = path.suffix == '.sh' or relative.as_posix().startswith('bootstrap/micromamba-')
            mode = 0o755 if executable else 0o644
            info = zipfile.ZipInfo('Ollama-Studio/' + relative.as_posix())
            info.date_time = (2026, 11, 30, 12, 0, 0)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, raw)
            manifest['files'].append({'path': relative.as_posix(), 'bytes': len(raw),
                                      'sha256': hashlib.sha256(raw).hexdigest(), 'mode': oct(mode)})
        info = zipfile.ZipInfo('Ollama-Studio/RELEASE.json')
        info.date_time = (2026, 11, 30, 12, 0, 0)
        info.create_system = 3
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        archive.writestr(info, json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    with zipfile.ZipFile(args.output) as archive:
        if archive.testzip() is not None:
            raise ValueError('La verificación CRC del ZIP falló.')
        for item in manifest['files']:
            if hashlib.sha256(archive.read('Ollama-Studio/' + item['path'])).hexdigest() != item['sha256']:
                raise ValueError('Un archivo no coincide con el manifiesto.')
    digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
    args.output.with_suffix('.sha256').write_text(digest + '  ' + args.output.name + '\n')
    print(json.dumps({'version': version, 'files': len(files) + 1, 'bytes': args.output.stat().st_size,
                      'sha256': digest, 'path': str(args.output.resolve())}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
