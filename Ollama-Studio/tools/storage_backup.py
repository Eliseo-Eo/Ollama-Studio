"""Verifiable export and selective import of private data; never overwrite a project."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from installation_identity import _stat_at, directory, identity_tuple, mount_id
from portable_runtime import FolderLock, layout
from portable_uninstall import _scan, assert_no_mounts, remove_owned_tree, validate_root
from project_operations import rename_without_overwrite
from tools.legacy_transfer import copy_tree


CATEGORIES = {
    'models': '.portable/models',
    'conversations': '.portable/data/conversations',
    'attachments': '.portable/data/attachments',
    'projects': 'projects',
    'settings': '.portable/data/config.json',
    'backups': '.portable/data/backups',
    'trash': '.portable/data/trash',
}
MANIFEST = 'respaldo.json'
MAX_MANIFEST = 32 * 1024 * 1024


def external(root, value):
    if not isinstance(value, str) or len(value) > 4096 or any(ord(char) < 32 for char in value):
        raise ValueError('Indica una ruta absoluta externa.')
    path = Path(value)
    if not path.is_absolute() or path == root or path in root.parents or root in path.parents:
        raise ValueError('El respaldo debe estar fuera de la instalación.')
    # Verify ancestors without following a link or writing into another installation or repository.
    with directory(path.parent, block_repositories=True):
        pass
    if any((parent/'.studio-installation.json').exists() or (parent/'.studio-installation.json').is_symlink()
           for parent in path.parents):
        raise ValueError('El respaldo debe quedar fuera de cualquier instalación de Studio.')
    return path


def regular(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    result = os.fdopen(fd, 'rb')
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        result.close()
        raise ValueError('El respaldo sólo admite archivos regulares del usuario.')
    return result


def file_hash(src, cancel):
    digest = hashlib.sha256()
    before = os.fstat(src.fileno())
    for block in iter(lambda: src.read(1024 * 1024), b''):
        if cancel.is_set():
            raise InterruptedError('Se canceló la verificación del respaldo.')
        digest.update(block)
    after = os.fstat(src.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('Un archivo cambió durante la lectura.')
    return [before.st_size, digest.hexdigest()]


def inventory(path, cancel):
    with directory(path.parent) as directory_fd:
        info = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            with regular(directory_fd, path.name) as stream:
                return {'.': file_hash(stream, cancel)}
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('La categoría no es un directorio ni un archivo regular.')
    assert_no_mounts(path)
    with directory(path) as root_fd:
        contents = _scan(root_fd, private_layout=False)
    records = {}
    for name, item in sorted(contents.items()):
        if cancel.is_set():
            raise InterruptedError('Se canceló la verificación del respaldo.')
        child = path/name
        with directory(child.parent) as fd:
            if stat.S_ISDIR(item.st_mode):
                records[name] = ['dir']
            elif stat.S_ISREG(item.st_mode):
                with regular(fd, child.name) as stream:
                    records[name] = file_hash(stream, cancel)
            elif stat.S_ISLNK(item.st_mode):
                records[name] = ['link', os.readlink(child.name, dir_fd=fd)]
            else:
                raise ValueError('El respaldo contiene un archivo especial.')
    return records


def copy_category(source, target, cancel, *, file=False):
    if not file:
        copy_tree(source, target, cancel)
    else:
        with directory(source.parent) as fd, regular(fd, source.name) as stream, target.open('xb') as out:
            os.fchmod(out.fileno(),0o600)
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                if cancel.is_set():
                    raise InterruptedError('Se canceló la copia del respaldo.')
                out.write(block)
            out.flush()
            os.fsync(out.fileno())


def sync_tree(path):
    for folder, _, _ in os.walk(path, followlinks=False, topdown=False):
        with directory(Path(folder)) as fd:
            os.fsync(fd)


def export_backup(root, value, categories, *, cancel):
    root = validate_root(root)
    output = external(root, value)
    if (not isinstance(categories, list) or not categories or any(
            not isinstance(key, str) or key not in CATEGORIES for key in categories) or len(set(categories)) != len(categories)):
        raise ValueError('Selecciona al menos una categoría distinta del respaldo.')
    with FolderLock(layout(root, create=False)), directory(output.parent, block_repositories=True) as parent:
        validate_root(root)
        if _stat_at(parent, output.name) is not None:
            raise ValueError('Elige un directorio nuevo para el respaldo.')
        stage = Path(tempfile.mkdtemp(prefix='.studio-respaldo-', dir=output.parent))
        try:
            records = {}
            for key in categories:
                if cancel.is_set():
                    raise InterruptedError('Se canceló la exportación.')
                source = root/CATEGORIES[key]
                if not os.path.lexists(source):
                    raise ValueError('No hay datos en la categoría solicitada: ' + key)
                before = inventory(source, cancel)
                name = source.name
                payload = stage/key/name
                payload.parent.mkdir(mode=0o700)
                copy_category(source, payload, cancel, file=key == 'settings')
                if before != inventory(payload, cancel) or before != inventory(source, cancel):
                    raise ValueError('El contenido cambió o la copia no coincide en ' + key)
                records[key] = before
            raw = (json.dumps({'schema':1,'categories':records},ensure_ascii=True,sort_keys=True)+'\n').encode()
            if len(raw) > MAX_MANIFEST:
                raise ValueError('El inventario de respaldo supera el límite.')
            with (stage/MANIFEST).open('xb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            sync_tree(stage)
            if cancel.is_set():
                raise InterruptedError('Se canceló la exportación.')
            rename_without_overwrite(parent, stage.name, parent, output.name)
            os.fsync(parent)
            return {'backup': str(output), 'categories': categories, 'sha256': hashlib.sha256(raw).hexdigest()}
        finally:
            if stage.exists():
                remove_owned_tree(stage)


def restore_backup(root, value, key, expected, *, cancel):
    root = validate_root(root)
    external_path = external(root, value)
    if not isinstance(key, str) or key not in CATEGORIES or not re.fullmatch(r'[0-9a-f]{64}', str(expected)):
        raise ValueError('Selecciona una categoría e indica la huella del recibo de respaldo.')
    with directory(external_path, block_repositories=True) as folder, regular(folder, MANIFEST) as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    assert_no_mounts(external_path)
    if len(raw) > MAX_MANIFEST or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('El manifiesto no coincide con la huella del recibo.')
    tree = json.loads(raw)
    if not isinstance(tree, dict) or tree.get('schema') != 1 or not isinstance(tree.get('categories'), dict):
        raise ValueError('El manifiesto de respaldo no es válido.')
    records = tree['categories'].get(key)
    if not isinstance(records, dict):
        raise ValueError('El respaldo no contiene la categoría elegida.')
    target = root/CATEGORIES[key]
    source = external_path/key/target.name
    with FolderLock(layout(root, create=False)):
        validate_root(root)
        with directory(target.parent) as parent:
            stage = Path(tempfile.mkdtemp(prefix='restauracion-', dir=root/'.portable/tmp'))
            try:
                restored = stage/target.name
                if inventory(source, cancel) != records:
                    raise ValueError('El contenido del respaldo no coincide con el manifiesto.')
                copy_category(source, restored, cancel, file=key == 'settings')
                if inventory(restored, cancel) != records:
                    raise ValueError('La copia temporal no coincide con el respaldo.')
                sync_tree(stage)
                if cancel.is_set():
                    raise InterruptedError('Se canceló la restauración.')
                existing = _stat_at(parent, target.name)
                if existing is None:
                    with directory(stage) as stage_fd:
                        rename_without_overwrite(stage_fd, restored.name, parent, target.name)
                else:
                    if key == 'settings' or not stat.S_ISDIR(existing.st_mode):
                        raise ValueError('La categoría ya existe. Se conservaron sus datos.')
                    with directory(target) as current:
                        if (mount_id(current) != mount_id(parent)
                                or identity_tuple(os.fstat(current)) != identity_tuple(existing)):
                            raise ValueError('El destino cambió o está montado.')
                        names = os.listdir(current)
                        if key == 'projects' and names == ['Inicio']:
                            if not stat.S_ISDIR(os.stat('Inicio', dir_fd=current, follow_symlinks=False).st_mode):
                                raise ValueError('El proyecto existente se conservó.')
                            try:
                                os.rmdir('Inicio', dir_fd=current)  # Only the empty default dir.
                            except OSError as exc:
                                raise ValueError('El proyecto existente ya contiene datos. Se conservó.') from exc
                        elif names:
                            raise ValueError('La categoría ya tiene datos. Se conservaron sin cambios.')
                        os.replace(restored, target.name, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                remove_owned_tree(stage)
    return {'restored': key, 'sha256': expected}
