"""Contrato de actualización de código sobre un prefijo portable ya instalado."""
from __future__ import annotations

import ast
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import platform
import re
import stat
import subprocess

from installation_identity import _read_document, directory
from tools.verify_dependencies import PLATFORMS, conda_records, wheel_records

RUNTIME_FILES = ('portable-environment.txt', 'requirements-web.txt', 'bootstrap/SOURCES.json', 'portable_bootstrap.sh')
PROFILES = ('base', 'ocr', 'developer', 'extended')
LOCK_DIR = 'bootstrap/locks/'
LOCK_FILES = {
    f'{LOCK_DIR}{platform_tag}-{profile}-lock.yml'
    for platform_tag in PLATFORMS.values() for profile in (*PROFILES, 'launcher')
} | {f'{LOCK_DIR}{platform_tag}-web.txt' for platform_tag in PLATFORMS.values()}
MIGRATION = 'Prepara una instalación separada y conserva tus datos mediante un respaldo.'


class RuntimeMismatch(ValueError):
    """El prefijo instalado no puede reutilizarse de forma demostrable."""


@dataclass
class RuntimeContract:
    files: dict[str, bytes]
    engine: tuple

    @property
    def locked(self):
        return bool(LOCK_FILES & self.files.keys())


def _read_regular(path, limit=1024 * 1024):
    with directory(path.parent) as parent:
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                              dir_fd=parent), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise ValueError('Se esperaba un archivo de runtime regular y de tamaño acotado.')
            result = stream.read(limit + 1)
            if len(result) > limit:
                raise ValueError('Un archivo de runtime excede el tamaño admitido.')
            return result


def _contract(entries, reader, *, requires_locks):
    def read_checked(name):
        raw = reader(name)
        meta = entries.get(name)
        if not meta or len(raw) != meta['bytes'] or hashlib.sha256(raw).hexdigest() != meta['sha256']:
            raise ValueError(f'La integridad del archivo de runtime {name} no coincide con su manifiesto.')
        return raw

    locks = {name for name in entries if name.startswith(LOCK_DIR)}
    if (locks or requires_locks) and locks != LOCK_FILES:
        missing = sorted(LOCK_FILES - locks)
        message = 'Faltan candados de runtime: ' + ', '.join(missing) if missing else 'La distribución contiene candados de runtime desconocidos.'
        raise ValueError(message)
    if not {*RUNTIME_FILES, 'portable_runtime.py'} <= entries.keys():
        raise ValueError('Faltan requisitos de runtime en el manifiesto.')
    files = {name: read_checked(name) for name in sorted(set(RUNTIME_FILES) | locks)}
    for name in locks:
        platform_tag = next(tag for tag in PLATFORMS.values() if name.startswith(f'{LOCK_DIR}{tag}-'))
        try:
            text = files[name].decode('utf-8')
            if name.endswith('.yml'):
                conda_records(text, platform_tag)
            else:
                wheel_records(text, platform_tag)
        except ValueError as exc:
            raise ValueError(f'Candado inválido {name}. {exc}') from exc

    # Compare the declarative engine pins without importing any candidate code.
    names = ('OLLAMA_VERSION', 'OLLAMA_RELEASES')
    pins = {}
    for item in ast.parse(read_checked('portable_runtime.py')).body:
        if not isinstance(item, ast.Assign):
            continue
        for target in item.targets:
            if isinstance(target, ast.Name) and target.id in names:
                if target.id in pins:
                    raise ValueError('Las referencias del motor aparecen duplicadas.')
                pins[target.id] = ast.literal_eval(item.value)
    version, releases = (pins.get(name) for name in names)
    if not isinstance(version, str) or not re.fullmatch(r'v\d+\.\d+\.\d+', version) or not isinstance(releases, dict):
        raise ValueError('El manifiesto del motor Ollama no declara una versión válida.')
    if releases.keys() != PLATFORMS.keys():
        raise ValueError('El manifiesto de Ollama no cubre las arquitecturas del paquete.')
    for machine, arch in (('x86_64', 'amd64'), ('aarch64', 'arm64')):
        info = releases[machine]
        if (not isinstance(info, dict) or set(info) != {'arch','bytes','sha256'} or info['arch'] != arch
                or type(info['bytes']) is not int or info['bytes'] <= 0
                or not re.fullmatch(r'[0-9a-f]{64}', str(info['sha256']))):
            raise ValueError('El manifiesto de Ollama tiene metadatos de plataforma inválidos.')
    return RuntimeContract(files, (version, releases))


def archive_contract(archive, found, manifest, entries):
    return _contract(entries, lambda name: archive.read(found[name]), requires_locks='release' in manifest)


def installed_contract(code):
    from installation_identity import _release_entries
    with directory(code) as fd:
        manifest, _ = _read_document(fd, 'RELEASE.json')
    with directory(code/'bootstrap') as boot:
        try:
            lock_mode = os.stat('locks', dir_fd=boot, follow_symlinks=False).st_mode
        except FileNotFoundError:
            lock_mode = None
    entries = _release_entries(manifest)
    if lock_mode is not None or 'release' in manifest or any(name.startswith(LOCK_DIR) for name in entries):
        with directory(code/'bootstrap/locks') as lock_root:
            actual = {LOCK_DIR + name for name in os.listdir(lock_root)}
        if actual != {name for name in entries if name.startswith(LOCK_DIR)}:
            raise ValueError('El catálogo de candados instalado difiere de su manifiesto.')
    return _contract(entries, lambda name: _read_regular(code/name), requires_locks='release' in manifest)


def compare_contracts(current, candidate):
    if current.locked != candidate.locked:
        raise ValueError('La actualización cambia entre un entorno histórico sin candados y uno fijado.')
    for name in current.files:
        if current.files[name] != candidate.files.get(name):
            raise ValueError(f'Cambian los requisitos del runtime en {name}.')
    if current.engine != candidate.engine:
        raise ValueError('Cambian la versión o los artefactos del motor Ollama.')


def verify_installed_runtime(root, code, identity, contract):
    """Verifica el estado local sin ejecutar código que provenga del ZIP."""
    from portable_runtime import child_environment, installed_ollama, layout

    aliases = {'AMD64':'x86_64', 'arm64':'aarch64'}
    machine = platform.machine()
    machine = aliases.get(machine, machine)
    recorded = identity.get('architecture')
    if (platform.system() != 'Linux' or machine not in PLATFORMS or not isinstance(recorded, str)
            or aliases.get(recorded, recorded) != machine):
        raise ValueError('La arquitectura de la instalación no coincide con la plataforma en ejecución.')

    base = root/'.portable'
    logs = base/'logs'
    prefix = base/'env'
    profile = _read_regular(logs/'install.profile', 128).decode('ascii').strip()
    if profile not in PROFILES or _read_regular(logs/'environment.prefix', 4096).decode().strip() != str(prefix):
        raise ValueError('El perfil o el prefijo del runtime privado no coincide con la instalación.')
    with directory(logs) as fd:
        state, _ = _read_document(fd, 'environment.json')
    if state.get('prefix') != str(prefix) or state.get('status') != 'ready':
        raise ValueError('El inventario del prefijo no describe un entorno listo.')
    python = prefix/'bin/python'
    with directory(prefix):
        if not python.resolve(strict=True).is_relative_to(prefix) or not os.access(python, os.X_OK):
            raise ValueError('El intérprete no pertenece al prefijo privado.')
    with directory(prefix/'conda-meta'):
        pass
    paths = layout(root, create=False)
    if contract.locked:
        tag = PLATFORMS[machine]
        conda = f'{LOCK_DIR}{tag}-{profile}-lock.yml'
        wheels = f'{LOCK_DIR}{tag}-web.txt'
        digest = hashlib.sha256(contract.files[conda] + contract.files[wheels]).hexdigest()
        if _read_regular(logs/'environment.lock.sha256', 128).decode('ascii').strip() != digest:
            raise ValueError('La huella instalada de Conda y PyPI no coincide con el perfil y plataforma declarados.')
        helper = Path(__file__).with_name('verify_dependencies.py')
        result = subprocess.run([str(python), '-I', '-B', str(helper), str(code/conda), str(code/wheels)],
                                env=child_environment(paths, 11435), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=30)
    else:
        result = subprocess.run(['/bin/bash', str(root/'portable_bootstrap.sh'), '--offline'],
                                env=child_environment(paths, 11435), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=30)
    if result.returncode:
        raise ValueError('El inventario instalado no coincide con las dependencias requeridas. Revisa el perfil con Mantenimiento.')

    motor = base/'ollama'
    if os.path.lexists(motor):
        with directory(motor) as fd:
            manifest, _ = _read_document(fd, 'studio-install.json')
        version, releases = contract.engine
        asset = releases[machine]
        if (manifest.get('version') != version or manifest.get('architecture') != asset['arch']
                or manifest.get('archive_sha256') != asset['sha256'] or not installed_ollama(paths)):
            raise ValueError('El motor instalado no coincide con el manifiesto y arquitectura requeridos.')
