"""Move portable metadata without ever opening paths from the old location.

Only structured path fields beneath the previous application's projects or data
prefix are rewritten. Project/document contents and historical prose are left
intact. The config root marker changes last so interrupted migrations can retry.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import stat

PATH_FIELDS = {'root', 'path', 'absolute_path', 'backup', 'state_dir', 'state_path', 'state_directory'}
METADATA_DIRS = ('conversations', 'jobs', 'checkpoints')
MAX_FILE = 128 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
MAX_FILES = 20000


class MigrationError(ValueError):
    pass


def _absolute(value):
    if not isinstance(value, str) or not value.startswith('/') or value == '/' or '\\' in value:
        return None
    if any(ord(char) < 32 for char in value) or '..' in value.split('/') or '.' in value.split('/'):
        return None
    result = str(PurePosixPath(value))
    return result if result == value.rstrip('/') else None


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('claves repetidas')
        value[key] = item
    return value


def _parse(raw, label):
    try:
        return json.loads(raw, object_pairs_hook=_pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError('número no válido')))
    except (ValueError, UnicodeError) as exc:
        raise MigrationError('No se movieron las rutas: metadatos JSON dañados en ' + label + '. Conserva el archivo para revisarlo.') from exc


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')


@contextlib.contextmanager
def _directory(base, parts=()):
    handles = []
    try:
        descriptor = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        handles.append(descriptor)
        for part in parts:
            if not part or part in {'.', '..'} or '/' in part:
                raise MigrationError('Ruta de metadatos no permitida.')
            descriptor = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            handles.append(descriptor)
        yield descriptor
    except OSError as exc:
        raise MigrationError('No se puede acceder a una carpeta de metadatos sin seguir enlaces. Conserva los datos y revisa la ruta.') from exc
    finally:
        for descriptor in reversed(handles):
            os.close(descriptor)


def _read(base, parts, *, optional=False, limit=MAX_FILE):
    with _directory(base, parts[:-1]) as descriptor:
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=descriptor)
        except FileNotFoundError:
            if optional:
                return None
            raise MigrationError('Falta un archivo de metadatos: ' + '/'.join(parts)) from None
        except OSError as exc:
            raise MigrationError('No se leerá un enlace o archivo no válido: ' + '/'.join(parts)) from exc
        with os.fdopen(fd, 'rb') as source:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
                raise MigrationError('Los metadatos no son un archivo regular o superan el límite: ' + '/'.join(parts))
            raw = source.read(limit + 1)
            if len(raw) > limit:
                raise MigrationError('Los metadatos superan el límite: ' + '/'.join(parts))
            return raw


def _atomic_write(base, parts, raw):
    with _directory(base, parts[:-1]) as descriptor:
        try:
            metadata = os.stat(parts[-1], dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            metadata = None
        if metadata is not None and not stat.S_ISREG(metadata.st_mode):
            raise MigrationError('No se reemplazará un enlace o archivo especial: ' + '/'.join(parts))
        temporary = '.relocation-' + secrets.token_hex(12)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=descriptor)
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, parts[-1], src_dir_fd=descriptor, dst_dir_fd=descriptor)
            os.fsync(descriptor)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=descriptor)


def _unlink_metadata(base, parts):
    with _directory(base, parts[:-1]) as descriptor:
        try:
            metadata = os.stat(parts[-1], dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISREG(metadata.st_mode):
            raise MigrationError('No se eliminará un enlace de metadatos: ' + '/'.join(parts))
        os.unlink(parts[-1], dir_fd=descriptor)
        os.fsync(descriptor)


def _metadata_files(state):
    output = []
    with _directory(state) as directory:
        for name in METADATA_DIRS:
            try:
                metadata = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(metadata.st_mode):
                raise MigrationError('La carpeta de metadatos no es un directorio normal: ' + name)
            todo = [(name,)]
            while todo:
                parts = todo.pop()
                if len(parts) > 16:
                    raise MigrationError('La carpeta de metadatos contiene demasiados niveles.')
                with _directory(state, parts) as folder:
                    for entry in sorted(os.listdir(folder)):
                        item = os.stat(entry, dir_fd=folder, follow_symlinks=False)
                        if stat.S_ISLNK(item.st_mode):
                            raise MigrationError('No se migrarán enlaces dentro de los metadatos: ' + '/'.join(parts + (entry,)))
                        if stat.S_ISDIR(item.st_mode):
                            todo.append(parts + (entry,))
                        elif entry.endswith('.json'):
                            if not stat.S_ISREG(item.st_mode):
                                raise MigrationError('Archivo de metadatos no regular: ' + entry)
                            output.append(parts + (entry,))
                        if len(output) + len(todo) > MAX_FILES:
                            raise MigrationError('Hay demasiados archivos para la migración automática; no se modificaron los datos.')
    return output


def _legacy_root(root):
    """Use only bootstrap's confined relocation record, never an old path."""
    portable = root / '.portable'
    if not portable.is_dir() or portable.is_symlink() or not (portable / 'logs').exists():
        return None
    raw = _read(portable, ('logs', 'setup.json'), optional=True, limit=65536)
    if raw is None:
        return None
    record = _parse(raw, '.portable/logs/setup.json')
    if not isinstance(record, dict) or record.get('format') != 'ollama-studio-portable-setup':
        return None
    backup = _absolute(record.get('relocation_backup'))
    if backup is None:
        return None
    lexical = PurePosixPath(backup)
    # The returned old prefix is descriptive text, not a filesystem authority.
    if str(lexical.parent) != str(portable) or not lexical.name.startswith('env-before-move-'):
        raise MigrationError('El registro de reubicación apunta fuera de esta carpeta. No se siguió esa ruta.')
    raw_prefix = _read(portable, (lexical.name, 'environment.prefix'), optional=True, limit=16384)
    if raw_prefix is None:
        return None
    try:
        prefix = _absolute(raw_prefix.decode('utf-8').rstrip('\r\n'))
    except UnicodeError:
        prefix = None
    if prefix is None or not prefix.endswith('/.portable/env'):
        raise MigrationError('El registro anterior del entorno portable no tiene una ruta válida.')
    return prefix[:-len('/.portable/env')]


def _remap(value, old_root, new_root, state):
    absolute = _absolute(value)
    if absolute is None:
        return value
    for current in (str(new_root / 'projects'), str(state)):
        if absolute == current or absolute.startswith(current + '/'):
            return value
    for previous, current in ((old_root + '/projects', str(new_root / 'projects')),
                              (old_root + '/.portable/data', str(state))):
        if absolute == previous or absolute.startswith(previous + '/'):
            return current + absolute[len(previous):]
    return value


def _rewrite(value, old_root, new_root, state):
    if isinstance(value, dict):
        return {key: (_remap(item, old_root, new_root, state) if key in PATH_FIELDS and isinstance(item, str)
                      else _rewrite(item, old_root, new_root, state)) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite(item, old_root, new_root, state) for item in value]
    return value


def migrate_portable_state(root, state_dir, config):
    """Return (updated_config, summary); atomically persist the root marker last.

    `state_dir` is the caller-selected current metadata authority. No path read
    from old metadata is opened. Every metadata read/write uses no-follow dirfds.
    """
    root = Path(root).resolve()
    state = Path(state_dir)
    if state.is_symlink():
        raise MigrationError('La carpeta de datos es un enlace; no se migró.')
    state = state.absolute()
    if not state.is_dir():
        raise MigrationError('No existe la carpeta actual de datos portables.')
    if not isinstance(config, dict):
        raise MigrationError('La configuración portable no es un objeto JSON.')
    stored_config = _read(state, ('config.json',), optional=True)
    if stored_config is not None and not isinstance(_parse(stored_config, 'config.json'), dict):
        raise MigrationError('La configuración guardada no es un objeto JSON.')
    updated = copy.deepcopy(config)
    previous = config.get('portable_root')
    if previous is None:
        previous = _legacy_root(root)
    if previous is not None and _absolute(previous) is None:
        raise MigrationError('La ubicación anterior de Studio no es válida. No se accedió a esa ruta.')
    previous = _absolute(previous) if previous is not None else None
    summary = {'migrated': bool(previous and previous != str(root)), 'files_rewritten': 0,
               'from_root': previous, 'to_root': str(root)}
    if not previous or previous == str(root):
        if updated.get('portable_root') != str(root):
            updated['portable_root'] = str(root)
            _atomic_write(state, ('config.json',), _json_bytes(updated))
        return updated, summary

    # Preflight every relevant record before the first mutation. Keep modest,
    # bounded metadata plans; source/project content is never copied or parsed.
    plans = {}
    deletes = []
    total = 0
    for parts in _metadata_files(state):
        raw = _read(state, parts)
        total += len(raw)
        if total > MAX_TOTAL:
            raise MigrationError('Los metadatos superan 256 MiB; la migración automática no modificó los datos.')
        data = _parse(raw, '/'.join(parts))
        rewritten = _rewrite(data, previous, root, state)
        target = parts
        if parts[0] == 'checkpoints' and len(parts) == 2 and isinstance(rewritten, dict):
            checkpoint_root = rewritten.get('root')
            if isinstance(checkpoint_root, str) and checkpoint_root != data.get('root'):
                target = ('checkpoints', hashlib.sha256(checkpoint_root.encode()).hexdigest() + '.json')
                deletes.append(parts)
        if rewritten != data or target != parts:
            output = _json_bytes(rewritten)
            if target in plans and plans[target] != output:
                raise MigrationError('Dos registros de estado de referencia entrarían en conflicto. Se conservaron los datos.')
            existing = _read(state, target, optional=True) if target != parts else None
            if existing is not None and _rewrite(_parse(existing, '/'.join(target)), previous, root, state) != rewritten:
                raise MigrationError('Ya existe un estado de referencia distinto en la nueva ruta. Se conservaron ambos archivos.')
            plans[target] = output

    ledger = _read(state, ('changes.jsonl',), optional=True)
    if ledger is not None:
        total += len(ledger)
        if total > MAX_TOTAL:
            raise MigrationError('Los metadatos superan 256 MiB; la migración automática no modificó los datos.')
        lines, changed = [], False
        for number, line in enumerate(ledger.splitlines(keepends=True), 1):
            if not line.strip():
                lines.append(line)
                continue
            value = _parse(line, f'changes.jsonl (registro {number})')
            if not isinstance(value, dict):
                raise MigrationError('changes.jsonl contiene un registro que no es un objeto; no se modificaron los datos.')
            rewritten = _rewrite(value, previous, root, state)
            if rewritten != value:
                changed = True
                lines.append((json.dumps(rewritten, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8'))
            else:
                lines.append(line)
        if changed:
            plans[('changes.jsonl',)] = b''.join(lines)

    updated = _rewrite(updated, previous, root, state)
    updated['portable_root'] = str(root)
    # A legacy migration without a marker first records the old prefix, so a
    # retry can finish even if bootstrap later replaces its relocation report.
    if config.get('portable_root') is None:
        pending = copy.deepcopy(config)
        pending['portable_root'] = previous
        _atomic_write(state, ('config.json',), _json_bytes(pending))
    for parts, raw in plans.items():
        _atomic_write(state, parts, raw)
        summary['files_rewritten'] += 1
    for parts in deletes:
        _unlink_metadata(state, parts)
    _atomic_write(state, ('config.json',), _json_bytes(updated))
    summary['files_rewritten'] += 1
    return updated, summary
