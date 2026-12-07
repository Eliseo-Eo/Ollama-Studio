"""Local, code-generation updates for installations with a compatible private runtime."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import threading
import uuid
import zipfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from release_activation import BASE, GENERATION, GENERATIONS, STATE, generation_path, release_state
from tools.runtime_compatibility import (MIGRATION, RuntimeMismatch, archive_contract, compare_contracts,
                                         installed_contract, verify_installed_runtime)

ATTEMPT = 'preparacion.json'
NEXT_SELECTOR = 'selector-pendiente.json'

MAX_ENTRY = 32 * 1024 * 1024
MAX_UNPACKED = 160 * 1024 * 1024
MANIFEST = 'RELEASE.json'
REQUIRED = {'VERSION', 'PORTABLE', 'portable_runtime.py', 'ollama_studio.py', 'portable-environment.txt',
            'release_activation.py', 'tools/release_health.py', 'web/index.html', 'INICIAR.sh'}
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
    channel_entry = found.get('RELEASE_CHANNEL.txt')
    if channel_entry is not None:
        channel = z.read(channel_entry).decode('ascii').strip()
        if not re.fullmatch(r'RC[1-9][0-9]{0,3}', channel) or manifest.get('release') != f'{version} {channel}':
            raise ValueError('La identificación candidata difiere del manifiesto.')
    elif 'release' in manifest:
        raise ValueError('Falta el archivo de canal que declara el manifiesto.')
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


def inspect_package(path, root=None):
    with authorized_archive(path) as handle:
        checksum = digest_stream(handle)
        with zipfile.ZipFile(handle) as z:
            manifest, found, entries, size = archive_manifest(z)
            if root is None:
                archive_contract(z, found, manifest, entries)
            else:
                from installation_identity import read_installation
                identity = read_installation(root)
                active = generation_path(root, release_state(root)['active'])
                same_runtime(z, found, active, root=root, identity=identity, metadata=(manifest, entries))
    return {'version': manifest.get('release', manifest['version']), 'sha256': checksum, 'bytes_instalados': size}


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def update_directory(root):
    from installation_identity import directory, mount_id
    base = root / STATE.parent
    folder = base / 'updates'
    with directory(base) as private:
        with contextlib.suppress(FileExistsError):
            os.mkdir(folder.name, mode=0o700, dir_fd=private)
        with directory(folder) as records:
            meta = os.fstat(records)
            if meta.st_uid != os.getuid() or meta.st_mode & 0o077 or mount_id(records) != mount_id(private):
                raise ValueError('El diario de actualizaciones no está en una carpeta privada local.')
        os.fsync(private)
    return folder


def write_private_json(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        json.dump(value, out, ensure_ascii=False, sort_keys=True)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
    sync_directory(path.parent)


def publish(root, old, generation, checksum):
    state = {'schema': 1, 'active': generation, 'previous': old['active'],
             'revision': old['revision'] + 1, 'sha256': checksum,
             'published_at': datetime.now(timezone.utc).isoformat()}
    path = root / STATE
    stage = update_directory(root) / NEXT_SELECTOR
    write_private_json(stage, state)
    os.replace(stage, path)
    sync_directory(path.parent)
    sync_directory(stage.parent)
    return state


def read_pending(folder):
    from installation_identity import directory, _read_document
    with directory(folder) as fd:
        try:
            return _read_document(fd, ATTEMPT, private=True)[0]
        except FileNotFoundError:
            return None


def _recover_locked(root, identity):
    from installation_identity import identity_tuple
    from portable_uninstall import remove_owned_tree, validate_root
    validate_root(root)
    folder = update_directory(root)
    state = release_state(root)
    pending = read_pending(folder)
    selector = folder / NEXT_SELECTOR
    try:
        meta = selector.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077 or meta.st_nlink != 1:
            raise ValueError('El selector temporal no pertenece a esta instalación.')
        selector.unlink()
    if pending is None:
        return {'status': 'none', 'active': state['active']}
    generation = pending.get('generation')
    revision = pending.get('revision')
    if (pending.get('schema') != 1 or pending.get('installation_id') != identity
            or not isinstance(generation, str) or not GENERATION.fullmatch(generation)
            or type(revision) is not int or revision < 0):
        raise ValueError('El diario no corresponde a esta instalación. Se conservó el estado.')
    stage = root / GENERATIONS / generation
    if state['active'] == generation and state['revision'] == revision + 1:
        actual = generation_path(root, generation).stat()
        if list(identity_tuple(actual)) != pending.get('directory'):
            raise ValueError('La generación publicada cambió de identidad.')
        status = 'committed'
    elif (state['revision'] == revision and state['active'] == pending.get('active')
          and generation != state.get('previous')):
        if os.path.lexists(stage):
            actual = generation_path(root, generation).stat()
            if list(identity_tuple(actual)) != pending.get('directory'):
                raise ValueError('La generación incompleta cambió de identidad. Se conservó.')
            remove_owned_tree(stage)
            sync_directory(stage.parent)
        status = 'discarded'
    else:
        raise ValueError('El diario y el selector discrepan. Se conservaron las generaciones.')
    (folder / ATTEMPT).unlink()
    sync_directory(folder)
    return {'status': status, 'active': state['active']}


def recover_pending(root):
    from installation_identity import read_installation
    from portable_runtime import FolderLock, layout
    root = Path(root)
    read_installation(root)
    with FolderLock(layout(root, create=False)):
        return _recover_locked(root, read_installation(root)['installation_id'])


def same_runtime(z, found, active, *, root=None, identity=None, metadata=None):
    try:
        if metadata is None:
            manifest, _, entries, _ = archive_manifest(z)
        else:
            manifest, entries = metadata
        candidate = archive_contract(z, found, manifest, entries)
        active_runtime = installed_contract(active)
        compare_contracts(active_runtime, candidate)
        if root is not None:
            # The installed bootstrap keeps using the base prefix even when code is dispatched to a generation.
            if root != active:
                compare_contracts(installed_contract(root), candidate)
            verify_installed_runtime(root, active, identity, active_runtime)
    except (OSError, ValueError, SyntaxError, KeyError, subprocess.SubprocessError) as exc:
        raise RuntimeMismatch(f'{exc} {MIGRATION}') from exc


def apply_package(root, path, expected, *, verify, report, cancel):
    from installation_identity import identity_tuple, read_installation
    from portable_runtime import FolderLock, layout
    root = Path(root)
    read_installation(root)
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Revisa la huella SHA-256 antes de confirmar la actualización.')
    with FolderLock(layout(root, create=False)):
        identity = read_installation(root)
        _recover_locked(root, identity['installation_id'])
        old = release_state(root)
        active = generation_path(root, old['active'])
        with authorized_archive(path) as handle:
            if digest_stream(handle) != expected:
                raise ValueError('La huella SHA-256 del paquete ya no coincide con la revisada.')
            with zipfile.ZipFile(handle) as z:
                manifest, found, entries, size = archive_manifest(z)
                current = tuple(map(int, (active/'VERSION').read_text().strip().split('.')))
                candidate = tuple(map(int, manifest['version'].split('.')))
                candidate_channel = re.search(r' RC(\d+)$', manifest.get('release', ''))
                active_channel = re.fullmatch(r'RC(\d+)', (active/'RELEASE_CHANNEL.txt').read_text().strip()) if (
                    active/'RELEASE_CHANNEL.txt').is_file() else None
                older_candidate = (candidate == current and active_channel and candidate_channel
                                   and int(candidate_channel[1]) < int(active_channel[1]))
                if candidate < current or older_candidate:
                    raise ValueError('Para volver a la versión anterior usa Revertir actualización.')
                same_runtime(z, found, active, root=root, identity=identity, metadata=(manifest, entries))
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
                    sync_directory(parent)
                    write_private_json(update_directory(root) / ATTEMPT, {
                        'schema': 1, 'installation_id': identity['installation_id'], 'generation': generation,
                        'revision': old['revision'], 'active': old['active'],
                        'directory': list(identity_tuple(stage.stat())),
                    })
                except BaseException:
                    stage.rmdir()
                    raise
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
                    # A subsequent command replays the same decision after an abrupt exit.
                    _recover_locked(root, identity['installation_id'])


def rollback(root, *, verify, report, cancel):
    from installation_identity import read_installation
    from portable_runtime import FolderLock, layout
    root = Path(root)
    read_installation(root)
    with FolderLock(layout(root, create=False)):
        identity = read_installation(root)
        _recover_locked(root, identity['installation_id'])
        old = release_state(root)
        previous = old['previous']
        if previous is None:
            raise ValueError('No hay una generación anterior comprobable.')
        from installation_identity import _verify_distribution, _read_document, directory
        previous_code = generation_path(root, previous)
        report('Validando la generación anterior')
        with directory(previous_code) as fd:
            previous_manifest, _ = _read_document(fd, MANIFEST)
        _verify_distribution(previous_code, previous_manifest)
        try:
            target_runtime = installed_contract(previous_code)
            if previous != BASE:
                compare_contracts(installed_contract(root), target_runtime)
            verify_installed_runtime(root, previous_code, identity, target_runtime)
        except (OSError, ValueError, SyntaxError, KeyError, subprocess.SubprocessError) as exc:
            raise RuntimeMismatch(f'{exc} {MIGRATION}') from exc
        verify(previous_code, root)
        if cancel.is_set():
            raise InterruptedError('La reversión se canceló antes de publicar.')
        return publish(root, old, previous, None)


def main():
    from portable_runtime import installed_ollama, layout
    from tools.release_health import validate_release

    parser = argparse.ArgumentParser(description='Mantenimiento de generaciones de una instalación registrada.')
    parser.add_argument('--root', required=True, type=Path)
    sub = parser.add_subparsers(dest='operation', required=True)
    install = sub.add_parser('apply')
    install.add_argument('package')
    install.add_argument('sha256')
    sub.add_parser('rollback')
    sub.add_parser('recover')
    args = parser.parse_args()
    cancel = threading.Event()

    def verify(code, root):
        return validate_release(code, root, engine=installed_ollama(layout(root, create=False)), cancel=cancel)

    def report(message):
        print(message, file=sys.stderr)

    try:
        if args.operation == 'recover':
            result = recover_pending(args.root)
        elif args.operation == 'apply':
            result = apply_package(args.root, args.package, args.sha256, verify=verify, report=report, cancel=cancel)
        else:
            result = rollback(args.root, verify=verify, report=report, cancel=cancel)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
