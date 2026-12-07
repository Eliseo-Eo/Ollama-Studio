"""Opt-in transfer from a stopped, verified 3.8.1 copy into a new installation."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat

LEGACY_RELEASE_MANIFEST = '78b9e37d8b5b599bc34c114b65dd0621be8ce9824faadf5214ab479abca73e14'
CATEGORIES = ('.portable/data', '.portable/models', 'projects')
FICLONE = 0x40049409


def verified_legacy(path):
    from installation_identity import classify, _verify_distribution
    from portable_uninstall import assert_no_mounts
    if not isinstance(path, str) or len(path) > 4096 or any(ord(c) < 32 for c in path):
        raise ValueError('Indica el origen absoluto de la instalación 3.8.1.')
    root = Path(path)
    if not root.is_absolute() or root.resolve(strict=True) != root or classify(root) not in {'legacy','adopted'}:
        raise ValueError('El origen debe ser una instalación 3.8.1 preparada, sin enlaces.')
    document = root/'RELEASE.json'
    if document.is_symlink() or not document.is_file() or document.stat().st_size > 2**20:
        raise ValueError('No se pudo verificar el manifiesto de 3.8.1.')
    raw = document.read_bytes()
    if hashlib.sha256(raw).hexdigest() != LEGACY_RELEASE_MANIFEST:
        raise ValueError('El origen no coincide con la distribución 3.8.1 admitida.')
    _verify_distribution(root, json.loads(raw))
    assert_no_mounts(root)
    return root


def copy_tree(root, target, cancelled):
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError('La categoría que se va a migrar debe ser un directorio propio.')
    target.mkdir(mode=0o700, parents=True)
    total = 0
    for here, dirs, files, directory_fd in os.fwalk(root, follow_symlinks=False):
        output = target/Path(here).relative_to(root)
        for name in dirs:
            meta = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if not stat.S_ISDIR(meta.st_mode) or name in {'.git','.portable'}:
                raise ValueError('Retira enlaces o instalaciones anidadas antes de transferir datos.')
            (output/name).mkdir(mode=0o700)
        for name in files:
            if cancelled.is_set():
                raise InterruptedError('Se canceló la transferencia antes de publicar el destino.')
            source = Path(here)/name
            item = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if stat.S_ISLNK(item.st_mode):
                relative = source.relative_to(root)
                link = os.readlink(name, dir_fd=directory_fd)
                blob = source.resolve(strict=True)
                if (root.name != 'models' or relative.parts[0] != 'manifests-v2'
                        or Path(link).is_absolute() or blob.parent != root/'blobs'
                        or not re.fullmatch(r'sha256-[0-9a-f]{64}', blob.name)
                        or not blob.is_file() or blob.is_symlink()):
                    raise ValueError('El origen contiene un enlace fuera del contrato de manifestos de Ollama.')
                with blob.open('rb') as file:
                    raw = file.read(2**20 + 1)
                    if len(raw) > 2**20 or hashlib.sha256(raw).hexdigest() != blob.name.split('-', 1)[1]:
                        raise ValueError('El manifiesto de un modelo no coincide con su digest.')
                (output/name).symlink_to(os.path.relpath(blob, source.parent))
                continue
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
            with os.fdopen(fd, 'rb') as data:
                meta = os.fstat(fd)
                if not stat.S_ISREG(meta.st_mode):
                    raise ValueError('El origen contiene un archivo especial que no se puede transferir.')
                with (output/name).open('xb') as out:
                    os.fchmod(out.fileno(),0o600)
                    try:
                        fcntl.ioctl(out.fileno(), FICLONE, fd)
                    except OSError:
                        while block := data.read(1024 * 1024):
                            if cancelled.is_set():
                                raise InterruptedError('Se canceló la transferencia antes de publicar el destino.')
                            out.write(block)
                    out.flush()
                    os.fsync(out.fileno())
                total += meta.st_size
    return total


def transfer(legacy, stage, cancelled):
    from portable_runtime import FolderLock, layout
    root = verified_legacy(legacy)
    with FolderLock(layout(root, create=False)):
        if verified_legacy(str(root)) != root:
            raise ValueError('El origen cambió antes de transferir sus datos.')
        total = 0
        for category in CATEGORIES:
            source = root/category
            if source.exists() or source.is_symlink():
                total += copy_tree(source, stage/category, cancelled)
        return {'source_version':'3.8.1', 'copied_logical_bytes':total, 'source_preserved':True}
