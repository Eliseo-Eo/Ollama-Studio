"""Bounded SQLite snapshots, checked file management and isolated web previews."""
from __future__ import annotations

from contextlib import closing
import ctypes
import errno
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
import uuid

from workspace_tools import MAX_DOCUMENT, digest

DATABASE_SUFFIXES = {'.db', '.sqlite', '.sqlite3'}
PREVIEW_TYPES = {
    '.html': 'text/html; charset=utf-8', '.htm': 'text/html; charset=utf-8',
    '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
}
_SQLITE_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE}


def sqlite_read(workspace, path, sql=None, *, stop=None):
    parts = workspace.parts(path)
    if not parts or Path(parts[-1]).suffix.lower() not in DATABASE_SUFFIXES:
        raise ValueError('Selecciona una base .db, .sqlite o .sqlite3 en el proyecto.')
    if sql is not None and (not isinstance(sql, str) or not sql.strip() or len(sql) > 8000):
        raise ValueError('Introduce una consulta de lectura de hasta 8.000 caracteres.')
    with workspace.directory(parts[:-1]) as fd:
        for suffix in ('-wal', '-journal'):
            try:
                pending = os.stat(parts[-1] + suffix, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if pending.st_size:
                raise ValueError('La base tiene cambios pendientes. Cierra el programa que la usa o exporta una copia consistente.')
    data, _ = workspace._read_bytes(parts, MAX_DOCUMENT)
    if not data.startswith(b'SQLite format 3\x00'):
        raise ValueError('El archivo no es una base de datos SQLite.')
    limit_at = time.monotonic() + 2
    with closing(sqlite3.connect(':memory:')) as connection:
        try:
            connection.deserialize(data)
            connection.execute('PRAGMA query_only = ON')
            connection.execute('PRAGMA trusted_schema = OFF')
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 256 * 1024)

            def authorize(action, arg1, arg2, db, source):
                if action in _SQLITE_ACTIONS:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() not in {'load_extension', 'readfile', 'writefile'}:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            connection.set_authorizer(authorize)
            connection.set_progress_handler(lambda: int(time.monotonic() > limit_at or bool(stop and stop.is_set())), 1000)
            if sql is None:
                sql = ("SELECT name, type, sql FROM sqlite_schema "
                       "WHERE type IN ('table','view') AND substr(name,1,7) <> 'sqlite_' ORDER BY name")
            cursor = connection.execute(sql)
            rows = cursor.fetchmany(201)
            columns = [column[0] for column in cursor.description]
        except sqlite3.Error as exc:
            raise ValueError('SQLite solo permite una consulta de lectura acotada. ' + str(exc)) from exc
        finally:
            connection.set_progress_handler(None, 0)
    def cell(value):
        if isinstance(value, bytes):
            return f'[BLOB de {len(value)} bytes]'
        return value[:1500] if isinstance(value, str) else value
    clean = []
    count = 0
    for row in rows[:200]:
        values = [cell(value) for value in row[:64]]
        count += sum(len(str(value)) for value in values)
        if count > 45000:
            break
        clean.append(values)
    return {'ok': True, 'verified': True, 'changed': False, 'path': '/'.join(parts),
            'columns': columns[:64], 'rows': clean,
            'truncated': len(rows) > len(clean) or len(columns) > 64 or
                         any(isinstance(value, str) and len(value) > 1500 for row in rows[:len(clean)] for value in row[:64]),
            'message': f'{len(clean)} filas leídas de SQLite.'}


def rename_without_overwrite(source_fd, source, destination_fd, destination):
    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename is None:
        raise ValueError('Esta plataforma no proporciona movimientos seguros sin sobrescribir.')
    if rename(source_fd, os.fsencode(source), destination_fd, os.fsencode(destination), 1) == 0:
        return
    error = ctypes.get_errno()
    if error == errno.EEXIST:
        raise ValueError('Ya existe un elemento con ese nombre.')
    if error == errno.EXDEV:
        raise ValueError('Para mover entre unidades, descarga el archivo y conserva el original hasta verificar la copia.')
    raise OSError(error, os.strerror(error))


def manage_file(workspace, action, path, expected_sha256, destination=None):
    if workspace.readonly or action not in {'move', 'trash'}:
        raise ValueError('Operación de archivo no permitida.')
    parts = workspace.parts(path)
    if not parts:
        raise ValueError('Selecciona un archivo del proyecto.')
    relative = '/'.join(parts)
    if action == 'move':
        target = workspace.parts(destination)
        if not target or target == parts:
            raise ValueError('El destino debe ser un archivo con otra ruta.')
    identifier = uuid.uuid4().hex
    with workspace.lock, workspace.directory(parts[:-1]) as source_fd:
        raw, before = workspace._read_bytes(parts, MAX_DOCUMENT)
        if digest(raw) != expected_sha256:
            raise ValueError('El archivo cambió. Vuelve a abrirlo antes de continuar.')
        workspace.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = workspace.backup_dir / (identifier + '.bak')
        with backup.open('xb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        current = os.stat(parts[-1], dir_fd=source_fd, follow_symlinks=False)
        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size) != (
                before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size):
            raise ValueError('El archivo cambió durante la operación. Se conservó el respaldo.')
        if action == 'move':
            with workspace.directory(target[:-1]) as target_fd:
                rename_without_overwrite(source_fd, parts[-1], target_fd, target[-1])
            moved, _ = workspace._read_bytes(target, MAX_DOCUMENT)
            if digest(moved) != expected_sha256:
                raise ValueError('El destino cambió durante la verificación. Se conserva el respaldo.')
        else:
            os.unlink(parts[-1], dir_fd=source_fd)
    receipt = {'ok': True, 'verified': True, 'changed': True, 'tool': action + '_file',
               'kind': 'file', 'path': relative, 'change_id': identifier,
               'destination': '/'.join(target) if action == 'move' else None,
               'before_sha256': expected_sha256, 'backup': str(backup), 'bytes': len(raw),
               'message': 'Archivo movido y verificado.' if action == 'move' else 'Archivo enviado a la papelera de Studio.'}
    workspace.changes.append(receipt)
    workspace._log_change(receipt)
    return receipt


def create_preview(app, project, path, session):
    workspace = app.workspace(project, readonly=True)
    parts = workspace.parts(path)
    if not parts or Path(parts[-1]).suffix.lower() not in {'.html', '.htm'}:
        raise ValueError('Elige un archivo HTML.')
    workspace._read_bytes(parts, MAX_DOCUMENT)
    key = secrets.token_urlsafe(24)
    with app.lock:
        store = app.web_previews
        now = time.monotonic()
        for expired in [name for name, item in store.items() if item[2] < now]:
            del store[expired]
        if len(store) >= 24:
            del store[next(iter(store))]
        store[key] = (workspace, parts[:-1], now + 600, session)
    from urllib.parse import quote
    return {'url': '/preview/' + key + '/' + '/'.join(quote(part) for part in parts)}
