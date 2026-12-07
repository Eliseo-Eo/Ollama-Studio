"""Identidad persistente de una instalación dedicada. Ninguna ruta guardada se ejecuta."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import pwd
import re
import stat
import uuid

IDENTITY_NAME = '.studio-installation.json'
PLAN_NAME = '.studio-uninstall-plan.json'
GUARD_NAME = '.studio-uninstalling'
SCHEMA = 1
MANAGED_DIRS = ('.portable', 'projects')
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_RECORD = 2 * 1024 * 1024
PROTECTED_ROOTS = frozenset(map(Path, (
    '/', '/bin', '/boot', '/dev', '/etc', '/home', '/lib', '/lib64', '/media', '/mnt', '/opt',
    '/proc', '/root', '/run', '/sbin', '/srv', '/sys', '/tmp', '/usr', '/var', '/workspace'
)))
SYSTEM_ANCESTORS = tuple(map(Path, (
    '/bin', '/boot', '/dev', '/etc', '/lib', '/lib64', '/proc', '/run', '/sbin', '/sys', '/usr',
    '/var/lib', '/var/log', '/var/spool'
)))


class IdentityError(ValueError):
    """La carpeta no satisface la identidad requerida para mantenimiento."""


def _absolute(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or path.anchor != '/':
        raise IdentityError('Selecciona una ruta absoluta y sin componentes ambiguos.')
    return path


def _stat_at(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def identity_tuple(info):
    return info.st_dev, info.st_ino


def mount_id(fd):
    with open(f'/proc/self/fdinfo/{fd}', encoding='ascii') as info:
        for line in info:
            key, _, value = line.partition(':')
            if key == 'mnt_id':
                return int(value)
    raise IdentityError('Linux no informó la identidad del punto de montaje.')


def _protected(fd):
    return _stat_at(fd, '.git') is not None or _stat_at(fd, '.hg') is not None


def _protected_path(path):
    home = {Path.home().resolve(), Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()}
    return (len(path.parts) < 3 or path in PROTECTED_ROOTS or path in home
            or any(path == parent or parent in path.parents for parent in SYSTEM_ANCESTORS))


@contextlib.contextmanager
def directory(path, *, block_repositories=False):
    """Abre todos los componentes con NOFOLLOW, incluidos los antecesores."""
    path = _absolute(path)
    fd = os.open('/', DIRECTORY)
    try:
        for name in path.parts[1:]:
            if block_repositories and _protected(fd):
                raise IdentityError('La ubicación pertenece a un repositorio.')
            following = os.open(name, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = following
        if block_repositories and _protected(fd):
            raise IdentityError('La ubicación pertenece a un repositorio.')
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def root_descriptors(path):
    """Retiene padre y raíz y comprueba el UID, el montaje y la ruta elegida."""
    root = _absolute(path)
    if _protected_path(root):
        raise IdentityError('La ubicación seleccionada está protegida.')
    with directory(root.parent, block_repositories=True) as parent:
        fd = os.open(root.name, DIRECTORY, dir_fd=parent)
        try:
            opened = os.fstat(fd)
            if opened.st_uid != os.getuid() or _protected(fd):
                raise IdentityError('La carpeta no pertenece al usuario o es un repositorio.')
            if mount_id(fd) != mount_id(parent):
                raise IdentityError('La raíz coincide con un punto de montaje. Elige una subcarpeta.')
            yield parent, fd
        finally:
            os.close(fd)


def _read_document(fd, file, *, private=False):
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RECORD:
            raise IdentityError('Un registro de instalación no es un archivo regular válido.')
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1):
            raise IdentityError('El registro de identidad no es exclusivo del propietario.')
        encoded = stream.read(MAX_RECORD + 1)
    if len(encoded) > MAX_RECORD:
        raise IdentityError('El registro supera el tamaño permitido.')
    try:
        def pairs(items):
            output = {}
            for key, value in items:
                if key in output:
                    raise IdentityError('El registro contiene claves duplicadas.')
                output[key] = value
            return output
        result = json.loads(encoded, object_pairs_hook=pairs)
    except (UnicodeError, ValueError) as exc:
        raise IdentityError('El registro de instalación está dañado.') from exc
    if not isinstance(result, dict):
        raise IdentityError('El registro de instalación está dañado.')
    return result, hashlib.sha256(encoded).hexdigest()


def _release_entries(manifest):
    if not isinstance(manifest, dict) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', str(manifest.get('version', ''))):
        raise IdentityError('La distribución no declara una versión compatible.')
    files = manifest.get('files')
    if (manifest.get('application') != 'Ollama Studio' or manifest.get('root_folder') != 'Ollama-Studio'
            or not isinstance(files, list) or not files or len(files) > 20_000):
        raise IdentityError('La lista de archivos de distribución no es válida.')
    result = {}
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            raise IdentityError('Un archivo de distribución no tiene ruta válida.')
        name = item['path']
        path = PurePosixPath(name)
        if (path.is_absolute() or path.as_posix() != name or not path.parts or '..' in path.parts
                or '\\' in name or any(ord(c) < 32 for c in name)
                or set(path.parts) & {'.git', '.hg', '.portable', 'projects', IDENTITY_NAME, PLAN_NAME, GUARD_NAME}
                or name == 'RELEASE.json' or name in result):
            raise IdentityError('La lista de distribución contiene rutas inseguras o repetidas.')
        if (type(item.get('bytes')) is not int or item['bytes'] < 0
                or not re.fullmatch(r'[0-9a-f]{64}', str(item.get('sha256', '')))
                or item.get('mode') not in ('0o644', '0o755')):
            raise IdentityError('Un archivo de distribución no tiene metadatos válidos.')
        result[name] = {key: item[key] for key in ('bytes', 'sha256', 'mode')}
    # Required for the lifecycle lock and for normal use.
    if not {'PORTABLE', 'VERSION', 'INSTALAR.sh', 'DESINSTALAR.sh', 'portable_runtime.py'} <= result.keys():
        raise IdentityError('La distribución no contiene los iniciadores obligatorios.')
    return result


def _manifest_digest(manifest):
    encoded = json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _record(root, opened, parent, manifest, kind):
    entries = _release_entries(manifest)
    return {
        'schema': SCHEMA, 'installation_id': str(uuid.uuid4()), 'kind': kind,
        'owner_uid': os.getuid(), 'installed_at': datetime.now(timezone.utc).isoformat(),
        'root': str(root), 'device': opened.st_dev, 'inode': opened.st_ino,
        'parent_device': parent.st_dev, 'parent_inode': parent.st_ino,
        'version': manifest['version'], 'release_digest': _manifest_digest(manifest), 'generation': 1, 'architecture': platform.machine(),
        'managed_files': sorted([*entries, 'RELEASE.json']), 'managed_dirs': list(MANAGED_DIRS),
        'integrations': [],
    }


def _write_new(fd, record):
    encoded = (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode()
    if len(encoded) > MAX_RECORD:
        raise IdentityError('El manifiesto de instalación supera el límite permitido.')
    with os.fdopen(os.open(IDENTITY_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                           0o600, dir_fd=fd), 'wb') as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)


def _verify_distribution(root, manifest):
    """Verifica código con el manifiesto confiable aportado por el instalador."""
    entries = _release_entries(manifest)
    with directory(root) as fd:
        local_release, _ = _read_document(fd, 'RELEASE.json')
        if local_release != manifest:
            raise IdentityError('El manifiesto local difiere del paquete verificado.')
    for name, metadata in entries.items():
        child = root / name
        with directory(child.parent) as fd:
            with os.fdopen(os.open(child.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_size != metadata['bytes']
                        or oct(stat.S_IMODE(info.st_mode)) != metadata['mode']):
                    raise IdentityError('No coincide el tamaño o permiso de ' + name)
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
                if digest.hexdigest() != metadata['sha256']:
                    raise IdentityError('No coincide la integridad de ' + name)


def register_staged(staged, target, release_manifest, *, kind='dedicated'):
    """Crea el registro en staging antes de publicar por rename en el mismo volumen."""
    staged, target = _absolute(staged), _absolute(target)
    if kind != 'dedicated' or staged == target or _protected_path(target):
        raise IdentityError('La instalación nueva debe ser una carpeta dedicada y distinta del origen.')
    _verify_distribution(staged, release_manifest)
    with root_descriptors(staged) as (_, fd), directory(target.parent, block_repositories=True) as parent:
        opened, parent_info = os.fstat(fd), os.fstat(parent)
        if opened.st_dev != parent_info.st_dev or mount_id(fd) != mount_id(parent):
            raise IdentityError('El área de preparación y el destino no están en el mismo montaje.')
        if _stat_at(parent, target.name) is not None:
            raise IdentityError('La carpeta de destino ya existe. Se conservó intacta.')
        record = _record(target, opened, parent_info, release_manifest, kind)
        _write_new(fd, record)
        return record


def read_open_installation(root, parent, fd):
    root = _absolute(root)
    try:
        record, digest = _read_document(fd, IDENTITY_NAME, private=True)
    except FileNotFoundError as exc:
        raise IdentityError('Esta carpeta no tiene identidad de instalación dedicada. Para conservar el código y los datos, usa la migración explícita desde un paquete verificado.') from exc
    expected = {'schema': SCHEMA, 'root': str(root), 'owner_uid': os.getuid(),
                'device': os.fstat(fd).st_dev, 'inode': os.fstat(fd).st_ino,
                'parent_device': os.fstat(parent).st_dev, 'parent_inode': os.fstat(parent).st_ino,
                'managed_dirs': list(MANAGED_DIRS), 'integrations': []}
    if any(record.get(key) != value for key, value in expected.items()):
        raise IdentityError('La identidad no coincide con esta ubicación, generación de formato o propietario.')
    try:
        installation_id = record.get('installation_id')
        if str(uuid.UUID(installation_id, version=4)) != installation_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as exc:
        raise IdentityError('El UUID de instalación no es válido.') from exc
    files = record.get('managed_files')
    if (record.get('kind') not in {'dedicated', 'adopted'} or type(record.get('generation')) is not int
            or record['generation'] < 1 or not isinstance(files, list) or len(files) > 20_001
            or not all(isinstance(name, str) and name == PurePosixPath(name).as_posix() and name
                       and not PurePosixPath(name).is_absolute() and '..' not in PurePosixPath(name).parts
                       and not set(PurePosixPath(name).parts) & {'.git', '.hg', *MANAGED_DIRS, IDENTITY_NAME}
                       for name in files) or len(set(files)) != len(files)):
        raise IdentityError('El inventario de propiedad no es válido.')
    try:
        manifest, _ = _read_document(fd, 'RELEASE.json')
        files_expected = sorted([*_release_entries(manifest), 'RELEASE.json'])
        if (_manifest_digest(manifest) != record.get('release_digest')
                or files != files_expected or manifest['version'] != record.get('version')):
            raise IdentityError('El inventario no coincide con el manifiesto anclado.')
    except FileNotFoundError as exc:
        raise IdentityError('No se encontró el manifiesto que delimita los archivos propios.') from exc
    return record, digest


def read_installation(root):
    with root_descriptors(root) as (parent, fd):
        return read_open_installation(root, parent, fd)[0]


def classify(root):
    root = _absolute(root)
    try:
        record = read_installation(root)
    except (IdentityError, OSError):
        if not root.exists():
            return 'absent'
        if root.is_symlink() or not root.is_dir():
            return 'foreign'
        if (root / IDENTITY_NAME).exists() or (root / IDENTITY_NAME).is_symlink():
            return 'unverified'
        if all((root / name).is_file() for name in ('PORTABLE', 'VERSION', 'RELEASE.json')):
            return 'legacy' if (root / '.portable/install-manifest.json').is_file() else 'distribution'
        return 'foreign'
    return record['kind']


def adopt_legacy(root, verified_release_manifest):
    """Adopción explícita de una 3.8.1 preparada, con el manifiesto externo de confianza."""
    root = _absolute(root)
    if verified_release_manifest.get('version') != '3.8.1':
        raise IdentityError('Solo se admite la adopción explícita de una instalación 3.8.1 verificada.')
    _verify_distribution(root, verified_release_manifest)
    with root_descriptors(root) as (parent, fd), directory(root / '.portable') as private:
        descriptive, _ = _read_document(private, 'install-manifest.json')
        if (descriptive.get('format') != 'ollama-studio-private-installation'
                or descriptive.get('schema') != 1 or descriptive.get('version') != '3.8.1'
                or _stat_at(private, 'env') is None):
            raise IdentityError('La carpeta no contiene una instalación 3.8.1 preparada.')
        names = set(os.listdir(fd))
        allowed = set(MANAGED_DIRS) | {name.split('/', 1)[0] for name in _release_entries(verified_release_manifest)} | {'RELEASE.json'}
        if names - allowed:
            raise IdentityError('Se encontraron archivos ajenos en la raíz. Consérvalos fuera antes de adoptar.')
        record = _record(root, os.fstat(fd), os.fstat(parent), verified_release_manifest, 'adopted')
        _write_new(fd, record)
        return record
