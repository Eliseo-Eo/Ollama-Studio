"""Local, code-generation updates for installations with a compatible private runtime."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import uuid
import zipfile

from release_activation import BASE, GENERATIONS, STATE, generation_path, release_state

MAX_ENTRY = 32 * 1024 * 1024
MAX_UNPACKED = 160 * 1024 * 1024
MANIFEST = 'RELEASE.json'
REQUIRED = {'VERSION', 'PORTABLE', 'portable_runtime.py', 'ollama_studio.py', 'portable-environment.txt',
            'release_activation.py', 'tools/release_health.py', 'web/index.html', 'INICIAR.sh'}
RUNTIME_FILES = ('portable-environment.txt', 'requirements-web.txt', 'bootstrap/SOURCES.json')
EXCLUDED = {'.portable', '.git', '.venv', 'projects', '__pycache__', '.studio-installation.json'}


def digest_stream(handle):
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


def verify_entry(relative):
    name = PurePosixPath(relative)
    if (not relative or relative != name.as_posix() or name.is_absolute()
            or '\\' in relative or any(ord(c) < 32 for c in relative)
            or any(p in {'..', '.'} | EXCLUDED for p in name.parts)):
        raise ValueError('El paquete contiene una ruta inesperada.')
    return name


def archive_manifest(z):
    found = {}
    total = 0
    if len(z.infolist()) > 2048:
        raise ValueError('El paquete contiene demasiadas entradas.')
    for item in z.infolist():
        if not item.filename.startswith('Ollama-Studio/'):
            raise ValueError('El paquete carece de una raíz Ollama-Studio exclusiva.')
        relative = item.filename.removeprefix('Ollama-Studio/')
        path = verify_entry(relative)
        mode = item.external_attr >> 16
        if site_mode := stat.S_IFMT(mode):
            if site_mode != stat.S_IFREG:
                raise ValueError('El paquete contiene un archivo no regular.')
        total += item.file_size
        if str(path) in found or item.file_size > MAX_ENTRY or total > MAX_UNPACKED:
            raise ValueError('El paquete supera los límites de procesamiento.')
        found[str(path)] = item
    if MANIFEST not in found or not REQUIRED <= found.keys():
        raise ValueError('El paquete no contiene todos los componentes de la aplicación.')
    manifest = json.loads(z.read(found[MANIFEST]))
    version = manifest.get('version') if isinstance(manifest, dict) else None
    if (not isinstance(version, str) or not re.fullmatch(r'\d{1,4}\.\d{1,4}\.\d{1,4}', version)
            or manifest.get('application') != 'Ollama Studio' or manifest.get('private_runtime_included') is not False
            or manifest.get('models_included') is not False or not isinstance(manifest.get('files'), list)):
        raise ValueError('Manifiesto de distribución inválido.')
    if z.read(found['VERSION']).decode().strip() != version:
        raise ValueError('La versión del paquete y la del manifiesto difieren.')
    entries = {}
    for record in manifest['files']:
        if not isinstance(record, dict) or not isinstance(record.get('path'), str):
            raise ValueError('Entrada inválida en el manifiesto.')
        key = str(verify_entry(record['path']))
        if (key in entries or key not in found or key == MANIFEST
                or record.get('mode') not in {'0o644', '0o755'}
                or type(record.get('bytes')) is not int or record['bytes'] != found[key].file_size
                or not re.fullmatch(r'[0-9a-f]{64}', str(record.get('sha256')))):
            raise ValueError('El manifiesto no coincide con los archivos enumerados.')
        entries[key] = record
    if set(found) - {MANIFEST} != set(entries):
        raise ValueError('El paquete incluye archivos no declarados.')
    return manifest, found, entries, total


def authorized_archive(path):
    if not isinstance(path, str) or len(path) > 4096 or any(ord(c) < 32 for c in path):
        raise ValueError('Indica la ruta absoluta del paquete ZIP local.')
    source = Path(path).expanduser()
    if (not source.is_absolute() or source.suffix.lower() != '.zip'
            or source.resolve(strict=True) != source):
        raise ValueError('El paquete debe ser un ZIP local mediante su ruta canónica.')
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    handle = os.fdopen(fd, 'rb')
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_UNPACKED:
        handle.close()
        raise ValueError('El ZIP supera el tamaño aceptado o no es un archivo regular.')
    return handle


def inspect_package(path):
    with authorized_archive(path) as handle:
        checksum = digest_stream(handle)
        with zipfile.ZipFile(handle) as z:
            manifest, _, _, size = archive_manifest(z)
    return {'version': manifest['version'], 'sha256': checksum, 'bytes_instalados': size}


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(root, old, generation, checksum):
    state = {'schema': 1, 'active': generation, 'previous': old['active'],
             'revision': old['revision'] + 1, 'sha256': checksum,
             'published_at': datetime.now(timezone.utc).isoformat()}
    path = root / STATE
    stage = path.parent / ('.update-' + uuid.uuid4().hex)
    fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(state, out, ensure_ascii=False, sort_keys=True)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(stage, path)
        sync_directory(path.parent)
    finally:
        stage.unlink(missing_ok=True)
    return state


def same_runtime(z, found, active):
    for name in RUNTIME_FILES:
        if name not in found or z.read(found[name]) != (active/name).read_bytes():
            raise ValueError('Este paquete cambia requisitos del entorno. Prepara una instalación separada y conserva tus datos.')


def apply_package(root, path, expected, *, verify, report, cancel):
    from installation_identity import read_installation
    from portable_runtime import FolderLock, layout
    root = Path(root)
    read_installation(root)
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Revisa la huella SHA-256 antes de confirmar la actualización.')
    with FolderLock(layout(root, create=False)):
        read_installation(root)
        old = release_state(root)
        active = generation_path(root, old['active'])
        with authorized_archive(path) as handle:
            if digest_stream(handle) != expected:
                raise ValueError('La huella SHA-256 del paquete ya no coincide con la revisada.')
            with zipfile.ZipFile(handle) as z:
                manifest, found, entries, size = archive_manifest(z)
                current = tuple(map(int, (active/'VERSION').read_text().strip().split('.')))
                candidate = tuple(map(int, manifest['version'].split('.')))
                if candidate < current:
                    raise ValueError('Para volver a la versión anterior usa Revertir actualización.')
                same_runtime(z, found, active)
                disk = os.statvfs(root)
                if disk.f_bavail * disk.f_frsize < size + 64 * 1024 * 1024:
                    raise ValueError('No hay suficiente espacio para preparar y verificar una generación.')
                parent = root / GENERATIONS
                parent.mkdir(mode=0o700, exist_ok=True)
                if parent.resolve(strict=True) != parent or parent.stat().st_mode & 0o077:
                    raise ValueError('El directorio de generaciones no es privado.')
                generation = 'gen-' + uuid.uuid4().hex
                stage = parent / generation
                stage.mkdir(mode=0o700)
                try:
                    report('Verificando archivos y preparando la generación')
                    for name, entry in entries.items():
                        if cancel.is_set():
                            raise InterruptedError('La actualización se canceló antes de publicar.')
                        relative = verify_entry(name)
                        target = stage.joinpath(*relative.parts)
                        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        content = z.read(found[name])
                        if hashlib.sha256(content).hexdigest() != entry['sha256']:
                            raise ValueError('Error de integridad en el paquete: ' + name)
                        with target.open('xb') as stream:
                            stream.write(content)
                            stream.flush()
                            os.fchmod(stream.fileno(), int(entry['mode'], 8))
                            os.fsync(stream.fileno())
                    with (stage/MANIFEST).open('xb') as stream:
                        stream.write(z.read(found[MANIFEST]))
                        stream.flush()
                        os.fsync(stream.fileno())
                    for directory, _, _ in os.walk(stage, topdown=False):
                        sync_directory(Path(directory))
                    sync_directory(parent)
                    report('Comprobando la generación antes de activarla')
                    verify(stage, root)
                    if cancel.is_set():
                        raise InterruptedError('La actualización se canceló antes de publicar.')
                    report('Activando la generación de forma atómica')
                    return publish(root, old, generation, expected)
                finally:
                    # A crash can leave an unpublished generation; it is never launched.
                    if release_state(root)['active'] != generation:
                        shutil.rmtree(stage)


def rollback(root, *, verify, report, cancel):
    from installation_identity import read_installation
    from portable_runtime import FolderLock, layout
    root = Path(root)
    read_installation(root)
    with FolderLock(layout(root, create=False)):
        read_installation(root)
        old = release_state(root)
        previous = old['previous']
        if previous is None:
            raise ValueError('No hay una generación anterior comprobable.')
        report('Validando la generación anterior')
        verify(generation_path(root, previous), root)
        if cancel.is_set():
            raise InterruptedError('La reversión se canceló antes de publicar.')
        return publish(root, old, previous, None)
