#!/usr/bin/env python3
"""Planifica y retira sólo instalaciones dedicadas, con evidencia de cierre."""
from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import stat
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit

from installation_identity import (DIRECTORY, GUARD_NAME, IDENTITY_NAME, PLAN_NAME, IdentityError,
                                   _protected_path, _read_document, _stat_at, directory, identity_tuple, mount_id, read_open_installation,
                                   root_descriptors)
from local_session import setup_lease
from portable_runtime import (APP_ROOT, PortableError, _owned_command, identity_matches, layout,
                              owned_process_records, process_identity, process_listens, terminate_owned_processes)

PLAN_TTL = 300
PRIVATE_ENTRIES = frozenset(('bin', 'cache', 'config', 'data', 'downloads', 'env', 'generations', 'home',
                             'install-manifest.json', 'logs', 'mamba', 'models', 'ollama', 'run',
                             'setup.lock', 'tmp', 'update.json', 'updates', 'xdg-runtime', 'recovery'))
PRIVATE_ARCHIVES = re.compile(r'(?:env-before-|env-failed-|ollama-before-repair-)[A-Za-z0-9_-]+')
EPHEMERAL = frozenset((GUARD_NAME, PLAN_NAME))
RUNTIME_STATE = '.portable/run/instance.json'
VOLATILE_LOGS = frozenset(('.portable/logs/ollama.log', '.portable/logs/launch.log',
                           '.portable/logs/studio.log'))
QUARANTINE_NAME = re.compile(r'\.studio-retirada-[0-9a-f]{32}\Z')
JOURNAL_LIMIT = 64 * 1024 * 1024


def assert_no_mounts(root):
    try:
        lines = Path('/proc/self/mountinfo').read_text().splitlines()
    except OSError as exc:
        raise PortableError('No se pudo comprobar el montaje de la instalación.') from exc
    for fields in map(str.split, lines):
        if len(fields) < 5:
            continue
        value = re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), fields[4])
        mount = Path(value)
        if mount == root or mount.is_relative_to(root):
            raise PortableError('Hay un punto de montaje dentro de la instalación: ' + str(mount))


def validate_root(root):
    root = Path(root)
    try:
        with root_descriptors(root) as (parent, fd):
            read_open_installation(root, parent, fd)
            assert_no_mounts(root)
    except (IdentityError, OSError) as exc:
        raise PortableError(str(exc)) from exc
    return root


def _same_entry(info, other):
    return identity_tuple(info) == identity_tuple(other) and stat.S_IFMT(info.st_mode) == stat.S_IFMT(other.st_mode)


def _scan(fd, *, private_layout=True, include_ephemeral=False, name='', root_mount=None, result=None):
    """Recorre sólo el montaje abierto y no sigue enlaces ni descriptores ajenos."""
    if result is None:
        result = {}
        root_mount = mount_id(fd)
    if name.count('/') > 96:
        raise PortableError('La carpeta supera la profundidad de verificación permitida: ' + name)
    device = os.fstat(fd).st_dev
    with os.scandir(fd) as entries:
        for entry in entries:
            relative = f'{name}/{entry.name}' if name else entry.name
            if not include_ephemeral and relative in EPHEMERAL:
                continue
            if relative != IDENTITY_NAME and (entry.name == IDENTITY_NAME or entry.name in {'.git', '.hg'}):
                raise PortableError('Hay otro repositorio o instalación dentro de esta raíz: ' + relative)
            if private_layout and name == '.portable' and entry.name not in PRIVATE_ENTRIES and not PRIVATE_ARCHIVES.fullmatch(entry.name):
                raise PortableError('La carpeta privada contiene un elemento que no se reconoce: ' + relative)
            before = entry.stat(follow_symlinks=False)
            if before.st_dev != device:
                raise PortableError('El elemento se encuentra en otro volumen: ' + relative)
            if before.st_uid != os.getuid():
                raise PortableError('Hay un elemento que pertenece a otro usuario: ' + relative)
            if not any(check(before.st_mode) for check in (stat.S_ISDIR, stat.S_ISREG, stat.S_ISLNK, stat.S_ISSOCK)):
                raise PortableError('Tipo de archivo no administrado: ' + relative)
            result[relative] = before
            if stat.S_ISDIR(before.st_mode):
                child = os.open(entry.name, DIRECTORY, dir_fd=fd)
                try:
                    if not _same_entry(before, os.fstat(child)) or mount_id(child) != root_mount:
                        raise PortableError('Cambió un directorio o su montaje: ' + relative)
                    _scan(child, name=relative, root_mount=root_mount, result=result,
                          private_layout=private_layout, include_ephemeral=include_ephemeral)
                finally:
                    os.close(child)
    return result


def _check_release(entries, record):
    known_files = set(record['managed_files']) | {IDENTITY_NAME}
    known_dirs = set(record['managed_dirs'])
    for file in known_files:
        known_dirs.update(str(parent) for parent in Path(file).parents if parent != Path('.'))
    for name, info in entries.items():
        component = name.split('/', 1)[0]
        if component in record['managed_dirs']:
            if name == component and not stat.S_ISDIR(info.st_mode):
                raise PortableError('No se seguirá un directorio de datos enlazado: ' + name)
            continue
        if (name in known_dirs and stat.S_ISDIR(info.st_mode)) or (name in known_files and stat.S_ISREG(info.st_mode)):
            continue
        raise PortableError('Se encontró un elemento no reconocido. Consérvalo fuera antes de borrar: ' + name)


def _live_state_fd(root_fd):
    flags = DIRECTORY
    try:
        private = os.open('.portable', flags, dir_fd=root_fd)
    except FileNotFoundError:
        return {}
    try:
        try:
            run = os.open('run', flags, dir_fd=private)
        except FileNotFoundError:
            return {}
        try:
            if mount_id(run) != mount_id(root_fd):
                raise PortableError('El directorio de procesos está en otro montaje.')
            try:
                return _read_document(run, 'instance.json')[0]
            except FileNotFoundError:
                return {}
        finally:
            os.close(run)
    finally:
        os.close(private)


def _updates_state(root_fd):
    try:
        private = os.open('.portable', DIRECTORY, dir_fd=root_fd)
    except FileNotFoundError:
        return {}, None
    try:
        try:
            return _read_document(private, 'update.json', private=True)
        except FileNotFoundError:
            return {}, None
    finally:
        os.close(private)


def _setup_active(root_fd):
    try:
        private = os.open('.portable', DIRECTORY, dir_fd=root_fd)
    except FileNotFoundError:
        return False
    try:
        try:
            lock = os.open('setup.lock', DIRECTORY, dir_fd=private)
        except FileNotFoundError:
            return False
        try:
            try:
                with os.fdopen(os.open('pid', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=lock),
                               'r', encoding='ascii') as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise PortableError('El bloqueo de preparación no es un archivo regular.')
                    owner = stream.read(32).strip()
            except FileNotFoundError:
                return False
            if not owner.isdecimal():
                raise PortableError('No se pudo verificar el bloqueo de preparación.')
            return process_identity(int(owner)) is not None
        finally:
            os.close(lock)
    finally:
        os.close(private)


def _inventory(entries, *, keep_projects):
    selected = {name: info for name, info in entries.items()
                if not keep_projects or name == '.portable' or name.startswith('.portable/')}
    logical = 0
    inode_entries = {}
    for info in selected.values():
        logical += info.st_size
        key = identity_tuple(info)
        linked = inode_entries.setdefault(key, [info, 0])
        linked[1] += 1
    allocated = sum(info.st_blocks * 512 for info, _ in inode_entries.values())
    shared = sum(info.st_blocks * 512 for info, count in inode_entries.values()
                 if not stat.S_ISDIR(info.st_mode) and info.st_nlink > count)
    return {'logical_bytes': logical, 'allocated_bytes': allocated, 'shared_link_bytes': shared,
            'recoverable_upper_bytes': allocated-shared}


def _signature(info):
    directory_entry = stat.S_ISDIR(info.st_mode)
    return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            None if directory_entry else info.st_size, None if directory_entry else info.st_mtime_ns]


def _inventory_digest(entries):
    result = hashlib.sha256()
    for name, info in sorted(entries.items()):
        if name == RUNTIME_STATE and stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o077:
            # The supervisor writes this exact private file atomically and unlinks it when it exits.
            continue
        signature = _signature(info)
        if name in VOLATILE_LOGS and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            # Existing managed logs may grow. A new path or replacement inode invalidates the plan.
            signature = signature[:-2]
        result.update(json.dumps((name, signature), ensure_ascii=True).encode() + b'\n')
    return result.hexdigest()


@dataclass(frozen=True)
class Snapshot:
    root: Path
    record: dict
    anchor: str
    generation: str
    inventory: dict
    processes: tuple


def _snapshot(root, parent, fd):
    assert_no_mounts(root)
    record, digest = read_open_installation(root, parent, fd)
    entries = _scan(fd)
    _check_release(entries, record)
    state = _live_state_fd(fd)
    owned = owned_process_records(layout(root, create=False), state)
    processes = tuple({'pid': process['identity']['pid'], 'role': process['role']} for process in owned)
    updates, update_digest = _updates_state(fd)
    content = (digest, update_digest, _inventory_digest(entries))
    anchor = hashlib.sha256(json.dumps(content).encode()).hexdigest()
    return Snapshot(root, record, anchor, updates.get('active', 'base'), entries, processes)


def _issue(root, *, keep_projects=False):
    root = Path(root)
    try:
        with root_descriptors(root) as (parent, fd):
            state = _snapshot(root, parent, fd)
            inventory = _inventory(state.inventory, keep_projects=keep_projects)
            target = root / '.portable' if keep_projects else root
            return {
                'schema': 1, 'application': 'Ollama Studio', 'root': str(root),
                'installation_id': state.record['installation_id'], 'generation': state.record['generation'],
                'active_generation': state.generation,
                'version': state.record['version'], 'mode': 'keep-projects' if keep_projects else 'all',
                'operation_id': secrets.token_urlsafe(24), 'expires_at': time.time() + PLAN_TTL,
                'anchor': state.anchor, 'processes': state.processes,
                'remove': [str(target)] if not keep_projects or '.portable' in state.inventory else [],
                'keep': [str(root / 'projects'), 'Código de la aplicación'] if keep_projects else [],
                'never_remove': ['Proyectos externos', 'Ollama del sistema', 'Controladores GPU', 'Perfil del navegador'],
                'estimated_bytes': inventory['recoverable_upper_bytes'], **inventory,
            }
    except (IdentityError, OSError) as exc:
        raise PortableError(str(exc)) from exc


def plan(root, *, keep_projects=False):
    """Vista previa de sólo lectura. El plan válido sólo se conserva explícitamente."""
    return _issue(root, keep_projects=keep_projects)


def _matches_plan(proposal, root, confirmation, keep_projects):
    mode = 'keep-projects' if keep_projects else 'all'
    if (proposal.get('root') != os.fspath(root) or confirmation != os.fspath(root)
            or proposal.get('mode') != mode or proposal.get('expires_at', 0) < time.time()):
        raise PortableError('La confirmación no corresponde al plan vigente. Genera un plan nuevo.')


class UninstallPlans:
    """Capacidades cortas de un solo uso y ligadas al destino y a su inventario."""
    def __init__(self):
        self._lock = threading.Lock()
        self._plans = {}

    def issue(self, root, keep_projects=False):
        proposal = _issue(root, keep_projects=keep_projects)
        with self._lock:
            self._plans = {key: old for key, old in self._plans.items() if old['expires_at'] >= time.time()}
            if len(self._plans) >= 8:
                self._plans.pop(next(iter(self._plans)))
            self._plans[proposal['operation_id']] = proposal
        # La huella de estado permanece en memoria.
        return {key: value for key, value in proposal.items() if key != 'anchor'}

    def consume(self, operation_id, target, confirmation, keep_projects=False):
        if not isinstance(operation_id, str):
            raise PortableError('Falta el identificador del plan. Abre la vista previa.')
        with self._lock:
            proposal = self._plans.pop(operation_id, None)
        if proposal is None:
            raise PortableError('El plan caducó o ya fue utilizado. Genera uno nuevo.')
        _matches_plan(proposal, target, confirmation, keep_projects)
        return _uninstall(target, proposal, keep_projects=keep_projects)


def running_with_root_marker(root):
    found = []
    expected = b'STUDIO_PORTABLE_ROOT=' + os.fsencode(root)
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            if proc.stat().st_uid == os.getuid() and expected in (proc/'environ').read_bytes().split(b'\0'):
                if process_identity(int(proc.name)):
                    found.append(int(proc.name))
        except OSError:
            continue
    return found


def _open_resources(target):
    target = str(target)
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            for item in (proc/'fd').iterdir():
                with contextlib.suppress(OSError):
                    path = os.readlink(item).removesuffix(' (deleted)')
                    if path == target or path.startswith(target + '/'):
                        return int(proc.name)
        except OSError:
            continue
    return None


def _ports_owned(paths, state):
    records = owned_process_records(paths, state)
    ports = []
    for service, key in (('studio', 'ui_url'), ('ollama', 'ollama_url')):
        url = urlsplit(state.get(key) or '')
        if (url.hostname == '127.0.0.1' and url.port
                and any(item['role'] == service and process_listens(item['identity']['pid'], url.port)
                        for item in records)):
            ports.append(url.port)
    return ports


def _listens(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(.2)
        return connection.connect_ex(('127.0.0.1', port)) == 0


def _stop_bound(paths, state):
    supervisor = state.get('supervisor')
    if (state.get('app_root') == str(paths['app']) and identity_matches(supervisor)
            and _owned_command(paths, supervisor, 'supervisor')):
        if supervisor['pid'] == os.getpid():
            raise PortableError('El supervisor no se puede desinstalar a sí mismo.')
        with contextlib.suppress(ProcessLookupError):
            os.kill(supervisor['pid'], signal.SIGTERM)
        deadline = time.monotonic() + 18
        while identity_matches(supervisor) and time.monotonic() < deadline:
            time.sleep(.05)
        if identity_matches(supervisor):
            raise PortableError('El supervisor propio sigue activo. Ejecuta DETENER.sh e inténtalo de nuevo.')
    terminate_owned_processes(paths, state)


@contextlib.contextmanager
def _guard(fd):
    guard = os.open(GUARD_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
    try:
        mode = os.fstat(guard)
        if not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_nlink != 1 or (mode.st_mode & 0o022 and os.fstat(fd).st_mode & 0o077):
            raise PortableError('El bloqueo de desinstalación no es exclusivo del propietario.')
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PortableError('Otra desinstalación está activa.') from exc
        if not _same_entry(mode, os.stat(GUARD_NAME, dir_fd=fd, follow_symlinks=False)):
            raise PortableError('Cambió el bloqueo de la instalación.')
        fields = os.read(guard, 128).split()
        if fields:
            if len(fields) != 2 or not all(field.isdigit() for field in fields):
                raise PortableError('No se reconoce el bloqueo de desinstalación pendiente.')
            owner = process_identity(int(fields[0]))
            if owner and owner['start_ticks'] == fields[1].decode('ascii'):
                raise PortableError('Otra desinstalación está activa.')
        # A process killed after creating an empty guard does not leave an active flock.
        identity = process_identity(os.getpid())
        os.pwrite(guard, f"{os.getpid()} {identity['start_ticks']}\n".encode().ljust(64), 0)
        try:
            yield
        finally:
            with contextlib.suppress(FileNotFoundError):
                current = os.stat(GUARD_NAME, dir_fd=fd, follow_symlinks=False)
                if _same_entry(current, mode):
                    os.unlink(GUARD_NAME, dir_fd=fd)
    finally:
        os.close(guard)


@contextlib.contextmanager
def _lock(fd):
    marker = os.open('PORTABLE', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        try:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PortableError('Esta carpeta sigue en uso. Detén Studio o espera a que acabe la preparación.') from exc
        if not _same_entry(os.fstat(marker), os.stat('PORTABLE', dir_fd=fd, follow_symlinks=False)):
            raise PortableError('Cambió el bloqueo de mantenimiento. Se conservó la instalación.')
        yield
    finally:
        os.close(marker)


def _delete_entries(fd, entries, current_mount, prefix='', *, preserve=()):
    delayed = {GUARD_NAME: 1, PLAN_NAME: 1, 'PORTABLE': 2, 'RELEASE.json': 3, IDENTITY_NAME: 4}
    for name in sorted(os.listdir(fd), key=lambda value: delayed.get(value, 0) if not prefix else 0):
        path = f'{prefix}/{name}' if prefix else name
        expected = entries.get(path)
        actual = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if expected != _signature(actual):
            raise PortableError('Cambió un elemento durante la eliminación. Se conservó: ' + path)
        if name in preserve:
            continue
        opened = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
        try:
            if expected != _signature(os.fstat(opened)) or mount_id(opened) != current_mount:
                raise PortableError('Cambió un elemento o su montaje durante la eliminación: ' + path)
            if stat.S_ISDIR(actual.st_mode):
                child = os.open('.', DIRECTORY, dir_fd=opened)
                try:
                    _delete_entries(child, entries, current_mount, path)
                finally:
                    os.close(child)
            if expected != _signature(os.stat(name, dir_fd=fd, follow_symlinks=False)):
                raise PortableError('Cambió un elemento antes del retiro: ' + path)
            if stat.S_ISDIR(actual.st_mode):
                os.rmdir(name, dir_fd=fd)
            else:
                os.unlink(name, dir_fd=fd)
        finally:
            os.close(opened)


def _write_journal(qfd, record):
    value = json.dumps(record, separators=(',', ':'), ensure_ascii=True).encode()
    if len(value) > JOURNAL_LIMIT:
        raise PortableError('El inventario excede el límite del diario. Se conservó la instalación.')
    with os.fdopen(os.open('diario.json', os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW,
                           0o600, dir_fd=qfd), 'wb') as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(qfd)


def _read_journal(parent, qfd, quarantine, confirmation):
    with os.fdopen(os.open('diario.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=qfd), 'rb') as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1
                or stat.S_IMODE(meta.st_mode) != 0o600 or not 0 < meta.st_size <= JOURNAL_LIMIT):
            raise PortableError('El diario de retirada no es exclusivo o es inválido.')
        value = json.loads(stream.read(JOURNAL_LIMIT + 1))
    if not isinstance(value, dict) or not isinstance(value.get('original'), str):
        raise PortableError('El diario de retirada es inválido.')
    root = Path(value['original'])
    if (value.get('schema') != 1 or value.get('quarantine') != str(quarantine)
            or value.get('owner') != os.getuid() or value.get('parent') != list(identity_tuple(os.fstat(parent)))
            or value.get('container') != list(identity_tuple(os.fstat(qfd)))
            or value.get('mode') not in ('all', 'keep-projects') or not isinstance(value.get('entries'), dict)
            or not isinstance(value.get('installation_id'), str)
            or not isinstance(value.get('ports'), list)
            or any(type(port) is not int or not 1024 <= port <= 65535 for port in value['ports'])
            or root.parent != quarantine.parent or _protected_path(root) or str(root) != confirmation):
        raise PortableError('El diario o la confirmación no corresponden a esta retirada.')
    return value, root


def _resume_payload(qfd, quarantine, record, *, inspect_remaining):
    mount = mount_id(qfd)
    with contextlib.ExitStack() as cleanup:
        payload = os.open('payload', DIRECTORY, dir_fd=qfd)
        cleanup.callback(os.close, payload)
        if _signature(os.fstat(payload)) != record['target'] or mount_id(payload) != mount:
            raise PortableError('El contenido de la cuarentena cambió de identidad.')
        assert_no_mounts(quarantine)
        if holder := _open_resources(quarantine/'payload'):
            raise PortableError(f'El proceso local {holder} mantiene un archivo en la cuarentena.')
        entries = record['entries']
        if inspect_remaining:
            current = _scan(payload, private_layout=False, include_ephemeral=True)
            if any(entries.get(name) != _signature(info) for name, info in current.items()):
                raise PortableError('Queda contenido fuera del diario confirmado. Se conservó la cuarentena.')
        _delete_entries(payload, entries, mount)
        if record['target'] != _signature(os.stat('payload', dir_fd=qfd, follow_symlinks=False)):
            raise PortableError('La carpeta en cuarentena cambió durante la retirada.')
        os.rmdir('payload', dir_fd=qfd)
    os.fsync(qfd)


def _finish_journal(parent, qfd, quarantine):
    if set(os.listdir(qfd)) != {'diario.json'} or not _same_entry(
            os.fstat(qfd), os.stat(quarantine.name, dir_fd=parent, follow_symlinks=False)):
        raise PortableError('La cuarentena contiene elementos ajenos a la retirada. Se conservó.')
    os.unlink('diario.json', dir_fd=qfd)
    os.rmdir(quarantine.name, dir_fd=parent)
    os.fsync(parent)


def _quarantine(root, parent, source, name, target, entries, record, ports, *, keep_projects):
    quarantine = root.parent / ('.studio-retirada-' + uuid.uuid4().hex)
    # All selected paths are relative to the payload, never to a user-supplied destination.
    if keep_projects:
        entries = {key.removeprefix('.portable/'): info for key, info in entries.items()
                   if key.startswith('.portable/')}
    os.mkdir(quarantine.name, mode=0o700, dir_fd=parent)
    qfd = os.open(quarantine.name, DIRECTORY, dir_fd=parent)
    published = False
    try:
        fcntl.flock(qfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = {
            'schema': 1, 'original': str(root), 'quarantine': str(quarantine), 'owner': os.getuid(),
            'parent': list(identity_tuple(os.fstat(parent))), 'container': list(identity_tuple(os.fstat(qfd))),
            'mode': 'keep-projects' if keep_projects else 'all', 'target': _signature(target),
            'installation_id': record['installation_id'], 'ports': ports,
            'entries': {key: _signature(info) for key, info in entries.items()},
        }
        _write_journal(qfd, saved)
        os.fsync(parent)
        if _signature(os.stat(name, dir_fd=source, follow_symlinks=False)) != saved['target']:
            raise PortableError('La carpeta cambió antes de entrar en cuarentena.')
        os.rename(name, 'payload', src_dir_fd=source, dst_dir_fd=qfd)
        published = True
        os.fsync(source)
        if keep_projects:
            os.fsync(parent)
        os.fsync(qfd)
        _resume_payload(qfd, quarantine, saved, inspect_remaining=False)
        _finish_journal(parent, qfd, quarantine)
    except (OSError, PortableError, IdentityError) as exc:
        if published:
            raise PortableError(f'Retirada interrumpida. Conserva el diario en {quarantine} y usa --recover. {exc}') from exc
        with contextlib.suppress(OSError):
            os.unlink('diario.json', dir_fd=qfd)
        with contextlib.suppress(OSError):
            os.rmdir(quarantine.name, dir_fd=parent)
        raise
    finally:
        os.close(qfd)


def recover(quarantine, confirmation):
    quarantine = Path(quarantine)
    if os.geteuid() == 0 or not quarantine.is_absolute() or not QUARANTINE_NAME.fullmatch(quarantine.name):
        raise PortableError('Indica la ruta absoluta de la cuarentena registrada, sin sudo.')
    try:
        with directory(quarantine.parent, block_repositories=True) as parent, contextlib.ExitStack() as cleanup:
            qfd = os.open(quarantine.name, DIRECTORY, dir_fd=parent)
            cleanup.callback(os.close, qfd)
            meta = os.fstat(qfd)
            if meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o700 or mount_id(qfd) != mount_id(parent):
                raise PortableError('La cuarentena no es una carpeta privada del mismo montaje.')
            fcntl.flock(qfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert_no_mounts(quarantine)
            record, root = _read_journal(parent, qfd, quarantine, confirmation)
            keep = record['mode'] == 'keep-projects'
            remaining_root = _stat_at(parent, root.name)
            current = remaining_root
            if keep and remaining_root is not None:
                try:
                    root_parent, root_fd = cleanup.enter_context(root_descriptors(root))
                    identity, _ = read_open_installation(root, root_parent, root_fd)
                except (IdentityError, OSError):
                    current = None
                else:
                    current = _stat_at(root_fd, '.portable')
                    if identity['installation_id'] == record['installation_id']:
                        cleanup.enter_context(_guard(root_fd))
                        cleanup.enter_context(_lock(root_fd))
            if _stat_at(qfd, 'payload') is not None:
                _resume_payload(qfd, quarantine, record, inspect_remaining=True)
            elif current is not None and _signature(current) == record['target']:
                raise PortableError('La carpeta original sigue intacta. Genera una nueva vista previa para retirarla.')
            _finish_journal(parent, qfd, quarantine)
        still_listening = [port for port in record['ports'] if _listens(port)]
        # A later installation at the same path belongs to a different operation.
        original_absent = not os.path.lexists(root if not keep else root/'.portable')
        return {'recovered': True, 'removed': str(root if not keep else root/'.portable'),
                'installation_id': record['installation_id'], 'target_absent': original_absent,
                'root_absent': original_absent and not keep, 'quarantine_absent': True,
                'ports_still_listening': still_listening, 'complete': not still_listening}
    except (OSError, IdentityError, ValueError, TypeError) as exc:
        raise PortableError('No se pudo verificar o completar el diario de retirada: ' + str(exc)) from exc



def remove_owned_tree(target, *, preserve=()):
    """Helper acotado para una categoría autorizada por el centro de mantenimiento."""
    target = Path(target)
    with directory(target.parent) as parent:
        try:
            fd = os.open(target.name, DIRECTORY, dir_fd=parent)
        except FileNotFoundError:
            return
        try:
            if mount_id(fd) != mount_id(parent):
                raise PortableError('La categoría seleccionada es un punto de montaje.')
            original = os.fstat(fd)
            entries = _scan(fd, private_layout=False)
            _delete_entries(fd, {name: _signature(info) for name, info in entries.items()}, mount_id(fd), preserve=preserve)
            if not _same_entry(original, os.stat(target.name, dir_fd=parent, follow_symlinks=False)):
                raise PortableError('Cambió el destino durante la limpieza.')
            if not preserve:
                os.rmdir(target.name, dir_fd=parent)
        finally:
            os.close(fd)


def _uninstall(root, proposal, *, keep_projects):
    if os.geteuid() == 0:
        raise PortableError('Desinstala con el mismo usuario que instaló Studio, sin sudo.')
    root = Path(root)
    target = root / '.portable' if keep_projects else root
    try:
        with setup_lease(root, allow_current=True), root_descriptors(root) as (parent, fd):
            before = _snapshot(root, parent, fd)
            if (proposal.get('installation_id') != before.record['installation_id']
                    or proposal.get('generation') != before.record['generation'] or proposal.get('anchor') != before.anchor):
                raise PortableError('Cambió la identidad o el contenido del plan. Abre una vista previa nueva.')
            paths = layout(root, create=False)
            state = _live_state_fd(fd)
            ports = _ports_owned(paths, state)
            with _guard(fd):
                _stop_bound(paths, state)
                with _lock(fd):
                    if _setup_active(fd):
                        raise PortableError('Hay una instalación o reparación en curso. Espera a que termine.')
                    remaining = running_with_root_marker(root)
                    if remaining or owned_process_records(paths, state):
                        raise PortableError('Quedan procesos propios activos. No se retiraron archivos.')
                    holder = _open_resources(target)
                    if holder:
                        raise PortableError(f'El proceso local {holder} mantiene un archivo abierto. Ciérralo antes de reintentar.')
                    # Verificar padre y raíz otra vez, desde nombres y descriptores.
                    with root_descriptors(root) as (fresh_parent, fresh):
                        if (identity_tuple(os.fstat(fd)) != identity_tuple(os.fstat(fresh))
                                or identity_tuple(os.fstat(parent)) != identity_tuple(os.fstat(fresh_parent))):
                            raise PortableError('La ubicación cambió durante el cierre. Se conservó la carpeta.')
                    after = _snapshot(root, parent, fd)
                    if before.anchor != after.anchor:
                        raise PortableError('Cambió el contenido al cerrar Studio. Abre una vista previa nueva.')
                    entries = after.inventory
                    volume = os.fstatvfs(fd)
                    free_before = volume.f_bavail * volume.f_frsize
                    if keep_projects and '.portable' in entries:
                        _quarantine(root, parent, fd, '.portable', entries['.portable'], entries,
                                    after.record, ports, keep_projects=True)
                    elif not keep_projects:
                        for name in EPHEMERAL:
                            with contextlib.suppress(FileNotFoundError):
                                entries[name] = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        _quarantine(root, parent, parent, root.name, os.fstat(fd), entries,
                                    after.record, ports, keep_projects=False)
                    volume = os.fstatvfs(parent)
                    free_after = volume.f_bavail * volume.f_frsize
                    try:
                        os.stat(target.name, dir_fd=fd if keep_projects else parent, follow_symlinks=False)
                    except FileNotFoundError:
                        absent = True
                    else:
                        absent = False
    except (ValueError, OSError) as exc:
        if isinstance(exc, PortableError):
            raise
        raise PortableError(str(exc)) from exc
    still_listening = [port for port in ports if _listens(port)]
    alive = running_with_root_marker(root)
    return {'removed': str(target), 'installation_id': before.record['installation_id'],
            'kept_projects': keep_projects, 'root_absent': absent and not keep_projects,
            'target_absent': absent, 'own_processes_alive': alive,
            'observed_ports': ports, 'ports_still_listening': still_listening,
            'observed_free_delta_bytes': free_after-free_before,
            'complete': absent and not still_listening and not alive}


def _store_cli_plan(root, proposal):
    with root_descriptors(root) as (_, fd):
        with os.fdopen(os.open(PLAN_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                               0o600, dir_fd=fd), 'w', encoding='utf-8') as stream:
            json.dump(proposal, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())


def _consume_cli_plan(root, operation_id, confirmation, keep_projects):
    with root_descriptors(root) as (parent, fd):
        read_open_installation(root, parent, fd)
        plan_fd = os.open(PLAN_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            fcntl.flock(plan_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not _same_entry(os.fstat(plan_fd), os.stat(PLAN_NAME, dir_fd=fd, follow_symlinks=False)):
                raise PortableError('El plan cambió durante la confirmación.')
            value, _ = _read_document(fd, PLAN_NAME, private=True)
            if value.get('operation_id') != operation_id:
                raise PortableError('El identificador no corresponde al plan guardado.')
            os.unlink(PLAN_NAME, dir_fd=fd)
        finally:
            os.close(plan_fd)
    _matches_plan(value, root, confirmation, keep_projects)
    return _uninstall(root, value, keep_projects=keep_projects)


def _cancel_cli_plan(root):
    with root_descriptors(root) as (parent, fd):
        read_open_installation(root, parent, fd)
        with contextlib.suppress(FileNotFoundError):
            _read_document(fd, PLAN_NAME, private=True)
            os.unlink(PLAN_NAME, dir_fd=fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Desinstala exclusivamente una copia registrada de Ollama Studio.')
    parser.add_argument('--preview', action='store_true', help='Mostrar el plan sin cambiar archivos ni detener procesos.')
    parser.add_argument('--save-plan', action='store_true', help='Guardar la vista previa para confirmar por CLI durante cinco minutos.')
    parser.add_argument('--cancel-plan', action='store_true', help='Descartar un plan guardado.')
    parser.add_argument('--recover', type=Path, help='Terminar una retirada interrumpida desde su cuarentena registrada.')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--all', action='store_true', help='Eliminar toda la raíz, incluidos proyectos internos.')
    modes.add_argument('--keep-projects', action='store_true', help='Eliminar .portable y conservar código y projects/.')
    parser.add_argument('--yes', action='store_true', help='Confirmación automatizada de un plan previamente guardado.')
    parser.add_argument('--confirm-root', help='Ruta absoluta exacta que figura en el plan.')
    parser.add_argument('--plan-id', help='Identificador de la vista previa guardada.')
    args = parser.parse_args(argv)
    try:
        if args.recover:
            result = recover(args.recover, args.confirm_root)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result['complete'] else 2
        if args.cancel_plan:
            _cancel_cli_plan(APP_ROOT)
            print('Plan descartado.')
            return 0
        if args.preview or args.save_plan:
            proposal = _issue(APP_ROOT, keep_projects=args.keep_projects)
            if args.save_plan:
                _store_cli_plan(APP_ROOT, proposal)
            print(json.dumps({key: value for key, value in proposal.items() if key != 'anchor'}, ensure_ascii=False, indent=2))
            return 0
        if args.yes:
            if not args.plan_id or not args.confirm_root or not (args.all or args.keep_projects):
                raise PortableError('--yes requiere --plan-id, --confirm-root y el alcance de una vista previa guardada.')
            result = _consume_cli_plan(APP_ROOT, args.plan_id, args.confirm_root, args.keep_projects)
        else:
            if not sys.stdin.isatty():
                raise PortableError('Abre una terminal o guarda el plan y usa su identificador.')
            if not args.all and not args.keep_projects:
                answer = input('1: eliminar esta instalación\n2: conservar código y proyectos\n0: cancelar\nElige: ').strip()
                if answer not in {'1', '2'}:
                    return 0
                args.keep_projects = answer == '2'
            plans = UninstallPlans()
            proposal = plans.issue(APP_ROOT, keep_projects=args.keep_projects)
            print(json.dumps(proposal, ensure_ascii=False, indent=2))
            confirmation = input('Escribe la ruta absoluta de la instalación para confirmar: ').strip()
            if confirmation != str(APP_ROOT):
                print('Cancelado. Se conservó la instalación.')
                return 0
            result = plans.consume(proposal['operation_id'], APP_ROOT, confirmation, args.keep_projects)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['complete'] and not result['own_processes_alive'] else 2
    except (IdentityError, OSError, PortableError, ValueError, TypeError) as exc:
        print('Desinstalación detenida: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
