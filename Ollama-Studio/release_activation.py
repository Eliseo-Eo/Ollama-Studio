"""Read-only resolver for the code generation selected by an installation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat

STATE = Path('.portable/update.json')
GENERATIONS = Path('.portable/generations')
GENERATION = re.compile(r'gen-[0-9a-f]{32}\Z')
BASE = 'base'


def generation_path(root, generation):
    root = Path(root)
    if generation == BASE:
        return root
    if not isinstance(generation, str) or not GENERATION.fullmatch(generation):
        raise ValueError('Identificador de generación inválido.')
    result = root / GENERATIONS / generation
    if result.resolve(strict=True) != result or not result.is_dir() or result.stat().st_uid != os.getuid():
        raise ValueError('La generación de aplicación no es una carpeta privada válida.')
    return result


def release_state(root):
    path = Path(root) / STATE
    if not path.exists() and not path.is_symlink():
        return {'schema': 1, 'active': BASE, 'previous': None, 'revision': 0}
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError('El selector de versiones no es un archivo privado válido.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError('Permisos inesperados en el selector de versiones.')
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError('El selector de versiones es inválido.')
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get('schema') != 1
            or type(value.get('revision')) is not int or value['revision'] < 1):
        raise ValueError('No se reconoce el esquema del selector de versiones.')
    generation_path(root, value.get('active'))
    if value.get('previous') is not None:
        generation_path(root, value['previous'])
    return value


def active_code(root):
    return generation_path(root, release_state(root)['active'])


def release_label(code):
    code = Path(code)
    version = (code/'VERSION').read_text(encoding='utf-8').strip()
    try:
        channel = (code/'RELEASE_CHANNEL.txt').read_text(encoding='ascii').strip()
    except FileNotFoundError:
        return version
    if not re.fullmatch(r'RC[1-9][0-9]{0,3}', channel):
        raise ValueError('El canal del lanzamiento no es válido.')
    return f'{version} {channel}'


def installation_root(code):
    code = Path(code)
    if (code.parent.name == 'generations' and code.parent.parent.name == '.portable'
            and GENERATION.fullmatch(code.name)):
        return code.parents[2]
    return code
