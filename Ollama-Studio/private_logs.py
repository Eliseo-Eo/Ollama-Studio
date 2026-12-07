"""Open rotating installation-owned logs without following filesystem links."""
from __future__ import annotations

import os
from pathlib import Path
import stat

LIMIT = 8 * 1024 * 1024
GENERATIONS = 3


def rotate_log(path, *, limit=LIMIT, generations=GENERATIONS):
    path = Path(path)
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1:
        raise ValueError('El registro privado no es un archivo exclusivo de esta instalación.')
    if meta.st_size < limit:
        return
    for old in reversed(range(1, generations)):
        backup = path.with_name(f'{path.name}.{old}')
        if backup.is_symlink():
            raise ValueError('Un respaldo de logs es un enlace inesperado.')
        if backup.is_file():
            os.replace(backup, path.with_name(f'{path.name}.{old+1}'))
    if generations:
        os.replace(path, path.with_name(f'{path.name}.1'))


def open_log(path):
    rotate_log(path)
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    meta = os.fstat(fd)
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1:
        os.close(fd)
        raise ValueError('El registro debe ser un archivo regular exclusivo.')
    return os.fdopen(fd, 'ab')
