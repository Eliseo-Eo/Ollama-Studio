#!/usr/bin/env python3
"""Folder-contained Ollama supervisor. No system service or shared Ollama is used.

Managed processes receive a private user home. The caller's environment, shell
configuration and installed services are never changed.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from runtime_setup import extract_archive, local_api
from engine_profile import effective_profile, load_profile, normalize_selection, save_profile
from engine_control import engine_activity, receive, request, send
from local_session import local_launch_url
from process_limits import signal_identity
from release_activation import active_code, installation_root
from private_logs import open_log

CODE_ROOT = Path(__file__).resolve().parent
APP_ROOT = installation_root(CODE_ROOT)
OLLAMA_VERSION = 'v0.40.19'
OLLAMA_RELEASES = {
    'x86_64': {'arch': 'amd64', 'bytes': 1649689331,
               'sha256': '8eb99f9dd91c82f4c51a2c891415bfbdf07bd43f627d82514c47dfd613d2070f'},
    'aarch64': {'arch': 'arm64', 'bytes': 1705316386,
                'sha256': '29e1dd8826628d73c49655b497c70cb3f3c40f7d0d43ca8f8a150a4e6e4dbc72'},
}
MAX_METADATA = 2 * 1024 * 1024
MANAGED_DIRS = ('models', 'data', 'home', 'cache', 'config', 'tmp', 'logs', 'run', 'downloads', 'xdg-runtime')
VERSION = (CODE_ROOT / 'VERSION').read_text(encoding='utf-8').strip()


class PortableError(ValueError):
    pass


class AlreadyRunning(PortableError):
    pass


def atomic_json(path, value):
    path = Path(path)
    if path.is_symlink():
        raise PortableError('Un archivo de estado es un enlace; se conserva sin modificar: ' + str(path))
    fd, temporary = tempfile.mkstemp(prefix='.writing-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path):
    try:
        path = Path(path)
        if path.is_symlink() or path.stat().st_size > MAX_METADATA:
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def layout(root=APP_ROOT, *, create=True):
    root = Path(root).resolve()
    base = root / '.portable'
    paths = {'app': root, 'code': active_code(root), 'base': base, 'python': base / 'env/bin/python',
             'ollama': base / 'ollama', 'binary': base / 'ollama/bin/ollama',
             'projects': root / 'projects', 'project': root / 'projects/Inicio'}
    paths.update({name: base / name for name in MANAGED_DIRS})
    directories = [base, *[paths[n] for n in MANAGED_DIRS], paths['projects'], paths['project']]
    for target in directories:
        if target.is_symlink():
            raise PortableError('La edición portable no admite enlaces en sus carpetas de datos: ' + str(target))
        if target.exists() and not target.is_dir():
            raise PortableError('La ruta no es una carpeta: ' + str(target))
        if create:
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
    return paths


def write_install_manifest(paths):
    """Descriptive inventory only; deletion never trusts paths from this file."""
    target = paths['base'] / 'install-manifest.json'
    previous = read_json(target) or {}
    atomic_json(target, {
        'format': 'ollama-studio-private-installation', 'schema': 1,
        'version': VERSION, 'updated_at': time.time(),
        'created_at': previous.get('created_at', time.time()),
        'global_changes': False,
        'managed_installation': '.portable',
        'components': {
            'python_and_tools': '.portable/env', 'package_manager': '.portable/bin',
            'ollama': '.portable/ollama', 'models': '.portable/models',
            'conversations_and_preferences': '.portable/data',
            'caches_and_downloads': ['.portable/cache', '.portable/downloads', '.portable/mamba'],
            'private_home': '.portable/home', 'logs': '.portable/logs',
            'runtime_state': '.portable/run', 'temporary_files': '.portable/tmp',
        },
        'internal_projects': 'projects',
        'external_projects_managed': False,
        'system_components_not_installed': ['GPU driver', 'kernel', 'browser'],
    })


def sha256_file(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def release_info(machine=None):
    machine = machine or platform.machine()
    machine = {'AMD64': 'x86_64', 'arm64': 'aarch64'}.get(machine, machine)
    if machine not in OLLAMA_RELEASES:
        raise PortableError('Esta edición admite Linux x86_64 o ARM64 con glibc.')
    result = dict(OLLAMA_RELEASES[machine])
    result['version'] = OLLAMA_VERSION
    result['name'] = 'ollama-linux-' + result['arch'] + '.tar.zst'
    result['url'] = 'https://github.com/ollama/ollama/releases/download/' + OLLAMA_VERSION + '/' + result['name']
    return result


class SecureRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.username or parsed.password:
            raise PortableError('Se rechazó una redirección de descarga que no usa HTTPS.')
        if parsed.hostname not in {'github.com', 'release-assets.githubusercontent.com',
                                    'objects.githubusercontent.com', 'github-releases.githubusercontent.com'}:
            raise PortableError('La descarga redirigió fuera de los servidores oficiales de GitHub.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_archive(info, target):
    """Resume against a single verified inode and validate its SHA before extraction."""
    target = Path(target)
    try:
        fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as exc:
        raise PortableError('No se pudo abrir el archivo privado de descarga sin seguir enlaces.') from exc
    with os.fdopen(fd, 'r+b') as local:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1:
            raise PortableError('El archivo de descarga no es exclusivo de la instalación.')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def verify_path():
            current = target.lstat()
            if (current.st_dev, current.st_ino, current.st_nlink) != (before.st_dev, before.st_ino, 1):
                raise PortableError('Cambió la ubicación de la descarga. Se conservaron los archivos para revisar.')

        expected = info['bytes']
        offset = before.st_size
        digest = hashlib.sha256()
        if offset == expected:
            for block in iter(lambda: local.read(1024 * 1024), b''):
                digest.update(block)
            if digest.hexdigest() == info['sha256']:
                verify_path()
                print('Se reutiliza la descarga oficial ya verificada.', flush=True)
                return
        if offset >= expected:
            local.seek(0)
            local.truncate(0)
            offset = 0
            digest = hashlib.sha256()

        # Honor a configured HTTPS proxy. TLS and the pinned SHA-256 remain mandatory.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(), SecureRedirect())
        headers = {'User-Agent': 'Ollama-Studio-Portable/' + VERSION, 'Accept': 'application/octet-stream'}
        if offset:
            headers['Range'] = 'bytes=' + str(offset) + '-'
            print(f'Reanudando el paquete de Ollama desde {offset / 1e9:.2f} GB.', flush=True)
        request = urllib.request.Request(info['url'], headers=headers)
        print(f"Descargando Ollama {info['version']} ({expected / 1e9:.2f} GB). Solo se prepara esta carpeta.", flush=True)
        last_progress = -1
        with opener.open(request, timeout=60) as response:
            if response.status == 206 and offset:
                content_range = response.headers.get('Content-Range', '')
                if content_range != f'bytes {offset}-{expected - 1}/{expected}':
                    raise PortableError('El servidor devolvió un rango de descarga inesperado. No se instaló el paquete.')
                for block in iter(lambda: local.read(1024 * 1024), b''):
                    digest.update(block)
            elif response.status == 200:
                # A server can ignore Range; restart cleanly instead of appending.
                offset = 0
            else:
                raise PortableError('Descarga de Ollama: HTTP ' + str(response.status))
            length = response.headers.get('Content-Length')
            if length is not None and int(length) != expected - offset:
                raise PortableError('El tamaño de la descarga oficial no coincide con esta versión.')
            if offset == 0:
                local.seek(0)
                local.truncate(0)
            received = offset
            while block := response.read(1024 * 1024):
                received += len(block)
                if received > expected:
                    raise PortableError('La descarga supera el tamaño esperado.')
                local.write(block)
                digest.update(block)
                progress = int(received * 100 / expected)
                if progress >= last_progress + 5:
                    print(f'  Ollama: {progress}% · {received / 1e9:.2f} GB', flush=True)
                    if os.environ.get('STUDIO_SETUP_PROGRESS') == '1':
                        print(f'STUDIO_DOWNLOAD {received} {expected}', flush=True)
                    last_progress = progress
            local.flush()
            os.fsync(fd)
        if received != expected:
            raise PortableError('La descarga de Ollama quedó incompleta. Vuelve a iniciar para reanudarla; el paquete no se ejecutó.')
        verify_path()
        if digest.hexdigest() != info['sha256']:
            target.unlink()
            raise PortableError('El paquete de Ollama no coincide con su SHA-256 oficial; no se ejecutó ni instaló.')


def installed_ollama(paths, *, verify=True):
    binary = paths['binary']
    manifest = read_json(paths['ollama'] / 'studio-install.json')
    info = release_info()
    if (paths['ollama'].is_symlink() or binary.is_symlink() or not binary.is_file()
            or not binary.resolve().is_relative_to(paths['ollama'].resolve()) or not os.access(binary, os.X_OK)):
        return False
    if not manifest or manifest.get('version') != info['version'] or manifest.get('archive_sha256') != info['sha256']:
        return False
    return not verify or manifest.get('binary_sha256') == sha256_file(binary)


def install_ollama(paths, *, offline=False, repair=False):
    if installed_ollama(paths):
        print('Ollama portable verificado: ' + OLLAMA_VERSION + '. No se descarga de nuevo.', flush=True)
        return False
    if offline:
        raise PortableError('Falta el Ollama privado de esta carpeta. El primer arranque requiere Internet; no se usa el Ollama del sistema.')
    if paths['ollama'].is_symlink():
        raise PortableError('La carpeta privada de Ollama es un enlace. Se conserva sin seguirlo ni reemplazarlo.')
    previous = paths['ollama'].exists()
    if previous and not paths['ollama'].is_dir():
        raise PortableError('La ruta privada de Ollama no es una carpeta. Se conserva sin modificar.')
    if previous and not repair:
        raise PortableError('La instalación privada de Ollama necesita reparación o actualización. Ejecuta bash INICIAR.sh --repair; se conservarán modelos, datos y un respaldo del motor anterior.')
    zstd = paths['base'] / 'env/bin/zstd'
    if not zstd.is_file() or not os.access(zstd, os.X_OK):
        raise PortableError('Falta zstd dentro del entorno privado. Ejecuta bash INSTALAR.sh para repararlo.')
    if shutil.disk_usage(paths['base']).free < 9 * 1024 ** 3:
        raise PortableError('Se necesitan al menos 9 GiB libres para preparar Ollama. Los modelos requieren espacio adicional.')
    info = release_info()
    archive = paths['downloads'] / info['name']
    download_archive(info, archive)
    print('Verificando y descomprimiendo Ollama…', flush=True)
    with tempfile.TemporaryDirectory(prefix='ollama-stage-', dir=paths['tmp']) as temporary:
        stage = Path(temporary) / 'stage'
        stage.mkdir(mode=0o700)
        env = child_environment(paths, 11435, ollama=True)
        with (paths['logs'] / 'ollama-extract.log').open('wb') as errors:
            process = subprocess.Popen([str(zstd), '-d', '-c', str(archive)], env=env,
                stdout=subprocess.PIPE, stderr=errors)
            try:
                details = extract_archive(process.stdout, stage)
                if process.wait(timeout=30) != 0:
                    raise PortableError('El paquete comprimido de Ollama no se pudo abrir. Consulta .portable/logs/ollama-extract.log.')
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
                process.stdout.close()
        binary = stage / 'bin/ollama'
        if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise PortableError('El paquete no contiene el ejecutable oficial esperado.')
        atomic_json(stage / 'studio-install.json', {'version': info['version'], 'architecture': info['arch'],
            'archive_sha256': info['sha256'], 'binary_sha256': sha256_file(binary),
            'source': info['url'], 'installed_at': time.time(), **details})
        # Publish only a fully extracted and verified engine. An interrupted
        # download leaves the previous engine untouched; a publish error rolls
        # it back. Backups remain inside this installation for diagnostics.
        backup = None
        if previous:
            backup = Path(tempfile.mkdtemp(prefix='ollama-before-repair-', dir=paths['base']))
            paths['ollama'].rename(backup / 'runtime')
        try:
            stage.rename(paths['ollama'])
        except BaseException:
            if backup is not None and not paths['ollama'].exists():
                (backup / 'runtime').rename(paths['ollama'])
            raise
        if backup is not None:
            print('Motor anterior conservado en ' + str(backup) + '. Modelos y datos intactos.', flush=True)
    archive.unlink()
    print('Ollama instalado dentro de .portable/ollama; sin servicios ni cambios en el sistema.', flush=True)
    write_install_manifest(paths)
    return True


def child_environment(paths, port, *, ollama=False):
    # Only the explicit file chooser receives a hint about the real user home.
    # Runtime/library defaults must all write inside the installation.
    excluded = {'HTTP_PROXY', 'ALL_PROXY', 'http_proxy', 'all_proxy',
                'PYTHONPATH', 'PYTHONHOME', 'LD_PRELOAD', 'LD_LIBRARY_PATH', 'BASH_ENV', 'ENV',
                'SSLKEYLOGFILE', 'PYTHONPYCACHEPREFIX', 'NODE_OPTIONS', 'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_SYSTEM',
                'PHPRC', 'PHP_INI_SCAN_DIR', 'STUDIO_ENGINE_TOKEN'}
    env = {key: value for key, value in os.environ.items()
           if key not in excluded and not key.startswith(('OLLAMA_', 'CONDA_', 'MAMBA_'))}
    env.update({
        'PATH': os.pathsep.join([str(paths['base'] / 'env/bin'), str(paths['ollama'] / 'bin'), '/usr/bin', '/bin']),
        'HOME': str(paths['home']),
        'STUDIO_USER_HOME': os.environ.get('STUDIO_USER_HOME') or os.environ.get('HOME', str(paths['home'])),
        'STUDIO_PORTABLE_ROOT': str(paths['app']),
        'STUDIO_PORTABLE_OLLAMA': f'http://127.0.0.1:{port}',
        'XDG_CACHE_HOME': str(paths['cache']), 'XDG_CONFIG_HOME': str(paths['config']),
        'XDG_DATA_HOME': str(paths['data'] / 'xdg'), 'XDG_STATE_HOME': str(paths['data'] / 'xdg-state'),
        'XDG_RUNTIME_DIR': str(paths['xdg-runtime']),
        'TMPDIR': str(paths['tmp']), 'TMP': str(paths['tmp']), 'TEMP': str(paths['tmp']),
        'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
        'PIP_CACHE_DIR': str(paths['cache'] / 'pip'), 'PIP_CONFIG_FILE': os.devnull,
        'OLLAMA_HOST': f'127.0.0.1:{port}', 'OLLAMA_MODELS': str(paths['models']),
        'OLLAMA_NO_CLOUD': '1', 'OLLAMA_NOHISTORY': '1',
        'OLLAMA_NUM_PARALLEL': '1', 'OLLAMA_MAX_LOADED_MODELS': '1',
        'OLLAMA_CONTEXT_LENGTH': '4096', 'OLLAMA_KEEP_ALIVE': '5m',
        'NO_PROXY': '127.0.0.1,localhost,::1', 'no_proxy': '127.0.0.1,localhost,::1',
        'CUDA_CACHE_PATH': str(paths['cache'] / 'cuda'),
        'TRITON_CACHE_DIR': str(paths['cache'] / 'triton'),
        'TORCHINDUCTOR_CACHE_DIR': str(paths['cache'] / 'torchinductor'),
        'NUMBA_CACHE_DIR': str(paths['cache'] / 'numba'),
        'MESA_SHADER_CACHE_DIR': str(paths['cache'] / 'mesa'),
        'HISTFILE': str(paths['data'] / 'shell-history'),
        'HF_HOME': str(paths['cache'] / 'huggingface'),
        'TORCH_HOME': str(paths['cache'] / 'torch'),
        'MPLCONFIGDIR': str(paths['config'] / 'matplotlib'),
        'npm_config_cache': str(paths['cache'] / 'npm'),
        'npm_config_userconfig': str(paths['config'] / 'npmrc'),
    })
    if ollama:
        # Filters set by a scheduler are part of Auto. OLLAMA_* unrelated to compute stay private.
        if 'OLLAMA_VULKAN' in os.environ:
            env['OLLAMA_VULKAN'] = os.environ['OLLAMA_VULKAN']
        for key in ('HTTPS_PROXY', 'https_proxy'):
            proxy = urlsplit(env.get(key, ''))
            if proxy.username or proxy.password:
                env.pop(key, None)
    tessdata = paths['base'] / 'env/share/tessdata'
    if tessdata.is_dir():
        env['TESSDATA_PREFIX'] = str(tessdata)
    return env


def process_identity(pid):
    """Linux PID identity includes start ticks, uid, executable and command hash."""
    try:
        proc = Path('/proc') / str(int(pid))
        raw = (proc / 'stat').read_text()
        fields = raw[raw.rfind(')') + 2:].split()
        if fields[0] == 'Z':
            return None
        cmdline = (proc / 'cmdline').read_bytes()
        return {'pid': int(pid), 'start_ticks': fields[19], 'uid': proc.stat().st_uid,
                'executable': os.readlink(proc / 'exe'), 'command_sha256': hashlib.sha256(cmdline).hexdigest()}
    except (OSError, ValueError, TypeError, IndexError):
        return None


def identity_matches(record):
    return bool(isinstance(record, dict) and record.get('uid') == os.getuid()
                and process_identity(record.get('pid')) == record)


def process_listens(pid, port):
    """Do not mistake a competing process's HTTP response for our child."""
    try:
        sockets = set()
        for entry in (Path('/proc') / str(pid) / 'fd').iterdir():
            with contextlib.suppress(OSError):
                target = os.readlink(entry)
                if target.startswith('socket:['):
                    sockets.add(target[8:-1])
        table = (Path('/proc') / str(pid) / 'net/tcp').read_text()
        for line in table.splitlines()[1:]:
            fields = line.split()
            if len(fields) > 9 and fields[3] == '0A' and fields[9] in sockets:
                address, hexport = fields[1].split(':')
                if address == '0100007F' and int(hexport, 16) == port:
                    return True
    except (OSError, ValueError):
        return False
    return False


def choose_port(start=11435, *, count=100):
    if not 1024 <= start <= 65535:
        raise PortableError('El puerto debe estar entre 1024 y 65535.')
    for port in range(start, min(65536, start + count)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(('127.0.0.1', port))
            except OSError:
                continue
            return port
    raise PortableError('No se encontró un puerto local libre cerca de ' + str(start) + '.')


class FolderLock:
    """Lock an existing source marker: never recreate a removed installation."""
    def __init__(self, paths, *, allow_uninstall=False):
        self.paths, self.file, self.allow_uninstall = paths, None, allow_uninstall

    def __enter__(self):
        marker = self.paths['app'] / 'PORTABLE'
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW)
        self.file = os.fdopen(fd, 'r')
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = marker.stat(follow_symlinks=False)
            opened = os.fstat(fd)
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise PortableError('La carpeta cambió durante el arranque; no se modificó.')
            if not self.allow_uninstall and (self.paths['app'] / '.studio-uninstalling').exists():
                raise PortableError('Hay una desinstalación en curso. No se iniciaron procesos.')
        except BlockingIOError:
            self.file.close(); self.file = None
            raise AlreadyRunning('Esta carpeta está en ejecución, preparación o desinstalación. Espera a que termine o usa DETENER.sh.') from None
        except BaseException:
            self.file.close(); self.file = None
            raise
        return self

    def __exit__(self, *_):
        if self.file:
            self.file.close()


class InstanceLock:
    def __init__(self, paths, *, allow_uninstall=False):
        self.paths, self.file = paths, None
        self.folder_lock = FolderLock(paths, allow_uninstall=allow_uninstall)

    def __enter__(self):
        self.folder_lock.__enter__()
        try:
            return self._acquire()
        except BaseException:
            self.folder_lock.__exit__()
            raise

    def _acquire(self):
        installer_pid = self.paths['base'] / 'setup.lock/pid'
        try:
            installer = int(installer_pid.read_text().strip())
        except (OSError, ValueError):
            installer = None
        if installer and process_identity(installer):
            raise PortableError('Hay una instalación o reparación en curso para esta carpeta. Espera a que termine.')
        if self.paths['run'].is_symlink():
            raise PortableError('La carpeta de ejecución es un enlace inesperado.')
        self.paths['run'].mkdir(mode=0o700, exist_ok=True)
        target = self.paths['run'] / 'studio.lock'
        fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        self.file = os.fdopen(fd, 'a+')
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.file.close()
            self.file = None
            raise AlreadyRunning('Esta copia de Studio ya está en marcha. Usa su ventana o bash DETENER.sh.') from None
        return self

    def __exit__(self, *_):
        if self.file:
            self.file.close()
        self.folder_lock.__exit__()


def _command_arguments(identity):
    try:
        if not identity_matches(identity):
            return []
        return (Path('/proc') / str(identity['pid']) / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
    except (OSError, KeyError, TypeError):
        return []


def _python_script_position(paths, identity, arguments, expected):
    """A filename supplied after -c/-m is data, never evidence of ownership."""
    if not arguments:
        return None
    try:
        executable = Path(identity['executable']).resolve()
        trusted_python = {paths['python'].resolve(), Path(sys.executable).resolve()}
        if executable not in trusted_python:
            return None
    except (KeyError, OSError, TypeError):
        return None
    index = 1
    while index < len(arguments) and arguments[index] in {b'-s', b'-B', b'-I', b'-E', b'-u'}:
        index += 1
    if index < len(arguments) and arguments[index] == b'--':
        index += 1
    if index < len(arguments) and arguments[index] == os.fsencode(expected):
        return index
    return None


def _owned_command(paths, identity, role):
    arguments = _command_arguments(identity)
    if role in {'supervisor', 'studio'}:
        name = 'portable_runtime.py' if role == 'supervisor' else 'ollama_studio.py'
        # The stable root remains an accepted location for older releases.
        roots = {paths['app'], paths.get('code', paths['app'])}
        return any(_python_script_position(paths, identity, arguments, root / name) is not None
                   for root in roots)
    if role == 'ollama':
        expected = paths['binary']
        if (len(arguments) >= 2 and arguments[0] == os.fsencode(expected)
                and arguments[1] == b'serve' and Path(identity['executable']).resolve() == expected.resolve()):
            return True
        # Controlled script-based local fixtures/adapters obey the same strict
        # interpreter position rule; an unrelated -c or -m is never accepted.
        index = _python_script_position(paths, identity, arguments, expected)
        return bool(index is not None and arguments[index + 1:index + 2] == [b'serve'])
    return False


def owned_instance(paths):
    state = read_json(paths['run'] / 'instance.json')
    if not state or state.get('app_root') != str(paths['app']):
        return None
    if not identity_matches(state.get('supervisor')):
        return None
    if not _owned_command(paths, state['supervisor'], 'supervisor'):
        return None
    return state


def owned_child_records(paths, state):
    if not isinstance(state, dict) or state.get('app_root') != str(paths['app']):
        return []
    result = []
    for entry in state.get('children', []):
        if not isinstance(entry, dict) or entry.get('role') not in {'ollama', 'studio'}:
            continue
        identity = entry.get('identity')
        if not identity_matches(identity):
            continue
        try:
            pid = identity['pid']
            if os.getpgid(pid) == pid and _owned_command(paths, identity, entry['role']):
                result.append(entry)
        except (OSError, KeyError):
            pass
    return result


def owned_process_records(paths, state, *, engine_token=None):
    """Find verified leaders and descendants, even after the leader exited.

    Every child gets an unpredictable per-instance environment marker before
    exec. Descendants inherit it. PID start identities are checked again before
    signalling, so neither stale PIDs nor reused process groups are targets.
    Version 3.5 leader records remain readable for a safe upgrade.
    """
    leaders = [] if engine_token is not None else owned_child_records(paths, state)
    found = {entry['identity']['pid']: entry for entry in leaders}
    if not isinstance(state, dict) or state.get('app_root') != str(paths['app']):
        return list(found.values())
    token = state.get('instance_token')
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
        return list(found.values())
    expected = {b'STUDIO_INSTANCE_TOKEN=' + token.encode(),
                b'STUDIO_PORTABLE_ROOT=' + os.fsencode(paths['app'])}
    if engine_token is not None:
        expected.add(b'STUDIO_ENGINE_TOKEN=' + engine_token.encode())
    roles = {(entry.get('identity') or {}).get('pid'): entry.get('role')
             for entry in state.get('children', []) if isinstance(entry, dict)}
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            with (proc / 'environ').open('rb') as stream:
                environment = set(stream.read(256 * 1024).split(b'\0'))
            if not expected.issubset(environment):
                continue
            identity = process_identity(int(proc.name))
            if identity and identity['pid'] != os.getpid():
                role = roles.get(identity['pid']) or roles.get(os.getsid(identity['pid'])) or 'worker'
                found[identity['pid']] = {'role': role, 'identity': identity}
        except (OSError, ValueError):
            continue
    return list(found.values())


def terminate_owned_processes(paths, state, *, timeout=10, engine_token=None):
    """Close exactly the still-owned processes, including newly found children."""
    deadline = time.monotonic() + timeout
    signalled = set()
    while True:
        records = owned_process_records(paths, state, engine_token=engine_token)
        if not records:
            return
        for entry in records:
            identity = entry['identity']
            key = (identity['pid'], identity['start_ticks'])
            if key not in signalled and identity_matches(identity):
                signal_identity(identity['pid'], int(identity['start_ticks']),
                                signal.SIGINT if entry['role'] == 'studio' else signal.SIGTERM)
                signalled.add(key)
        if time.monotonic() >= deadline:
            break
        time.sleep(.05)
    # A second bounded phase is needed for descendants ignoring TERM. Never
    # signal a process solely by its numeric group id after a leader has exited.
    deadline = time.monotonic() + 3
    while True:
        records = owned_process_records(paths, state, engine_token=engine_token)
        if not records:
            return
        for entry in records:
            if identity_matches(entry['identity']):
                signal_identity(entry['identity']['pid'], int(entry['identity']['start_ticks']), signal.SIGKILL)
        if time.monotonic() >= deadline:
            raise PortableError('Quedan procesos privados sin cerrar. Se conservó el registro; no borres la carpeta hasta ejecutar DETENER.sh correctamente.')
        time.sleep(.05)


def verify_owned_ollama(paths, state):
    if not state:
        raise PortableError('No hay una instancia privada identificada.')
    value = urlsplit(state.get('ollama_url') or '')
    if value.scheme != 'http' or value.hostname != '127.0.0.1' or not value.port:
        raise PortableError('El servidor privado todavía no tiene una dirección válida.')
    if not any(item['role'] == 'ollama' and process_listens(item['identity']['pid'], value.port)
               for item in owned_child_records(paths, state)):
        raise PortableError('El proceso Ollama propio ya no está escuchando. No se conectó a un servidor ajeno.')
    return state['ollama_url']


def private_engine(paths):
    state = owned_instance(paths)
    url = verify_owned_ollama(paths, state)
    leaders = [item['identity'] for item in owned_child_records(paths, state) if item['role'] == 'ollama']
    if len(leaders) != 1:
        raise PortableError('No se identificó un único motor privado.')
    return url, leaders[0]


def stop_instance(paths):
    state = owned_instance(paths)
    if state is None:
        stale = read_json(paths['run'] / 'instance.json')
        children = owned_process_records(paths, stale)
        if not children:
            print('No hay un supervisor portable propio activo. No se detuvo ningún Ollama del sistema.')
            return False
        terminate_owned_processes(paths, stale)
        with contextlib.suppress(OSError):
            (paths['run'] / 'instance.json').unlink()
        print('Se cerraron los procesos propios que quedaron tras un cierre interrumpido.')
        return True
    identity = state['supervisor']
    if identity_matches(identity):
        os.kill(identity['pid'], signal.SIGTERM)
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline and identity_matches(identity):
        time.sleep(.1)
    if identity_matches(identity):
        raise PortableError('El cierre sigue pendiente. Consulta la terminal de Studio; no se forzó un proceso ajeno.')
    terminate_owned_processes(paths, state)
    print('Studio y su Ollama privado se detuvieron. La carpeta se puede mover o eliminar después de guardar tus trabajos.')
    return True


class Supervisor:
    def __init__(self, paths):
        self.paths = paths
        self.children = []
        self.record = {'app_root': str(paths['app']), 'supervisor': process_identity(os.getpid()),
                       'instance_token': secrets.token_hex(32),
                       'started_at': time.time(), 'children': [], 'version': VERSION}
        self.previous_signals = {}
        self.engine = None
        self.profile_file = paths['config'] / 'engine-profile.json'

    def publish(self):
        atomic_json(self.paths['run'] / 'instance.json', self.record)

    def __enter__(self):
        # Handlers raise into normal cleanup, including a download in progress.
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                self.previous_signals[signum] = signal.getsignal(signum)
                signal.signal(signum, lambda _s, _f: (_ for _ in ()).throw(KeyboardInterrupt()))
        self.publish()
        return self

    def launch(self, args, env, *, role, log=None, pass_fds=()):
        output = log if log is not None else None
        env = {**env, 'STUDIO_INSTANCE_TOKEN': self.record['instance_token'],
               'STUDIO_PORTABLE_ROOT': str(self.paths['app'])}
        child = subprocess.Popen(args, cwd=self.paths['app'], env=env, stdin=subprocess.DEVNULL,
                                 stdout=output, stderr=subprocess.STDOUT if log else None,
                                 start_new_session=True, pass_fds=pass_fds)
        self.children.append(child)
        identity = None
        for _ in range(20):
            identity = process_identity(child.pid)
            if identity or child.poll() is not None:
                break
            time.sleep(.01)
        self.record['children'].append({'role': role, 'identity': identity})
        self.publish()
        return child

    def refresh_child_identity(self, child):
        current = process_identity(child.pid)
        if current is None:
            raise PortableError('Un proceso privado terminó durante el arranque.')
        for entry in self.record['children']:
            if (entry.get('identity') or {}).get('pid') == child.pid:
                entry['identity'] = current
                return
        raise PortableError('No se encontró la identidad del proceso iniciado.')

    def wait_for_ui(self, child, requested_port):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise PortableError('Studio terminó antes de abrir su puerto. Revisa el mensaje de su terminal.')
            for candidate in range(requested_port, min(65536, requested_port + 20)):
                if process_listens(child.pid, candidate):
                    origin = f'http://127.0.0.1:{candidate}'
                    if local_api(origin, '/api/health') == {'ok': True,
                                                           'version': VERSION.lstrip('v')}:
                        self.refresh_child_identity(child)
                        return candidate
            time.sleep(.1)
        raise PortableError('La interfaz de Studio no confirmó su salud en 30 segundos.')

    def start_ollama(self, requested_port=11435, *, selection=None, strict=False):
        port = choose_port(requested_port)
        env = child_environment(self.paths, port, ollama=True)
        if selection is None:
            saved = load_profile(self.profile_file)
            selection = saved['applied'] or saved['requested']
        profile = effective_profile(env, selection)
        token = secrets.token_hex(32)
        env['STUDIO_ENGINE_TOKEN'] = token
        self.record['engine_token'] = token
        log_path = self.paths['logs'] / 'ollama.log'
        with open_log(log_path) as output:
            self.engine = self.launch([str(self.paths['binary']), 'serve'], env, role='ollama', log=output)
        child = self.engine
        deadline = time.monotonic() + 60
        url = f'http://127.0.0.1:{port}'
        try:
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise PortableError('Ollama privado terminó al iniciar. Consulta el registro de la instalación.')
                if process_listens(child.pid, port) and local_api(url) is not None:
                    version = (local_api(url, '/api/version') or {}).get('version')
                    if strict and version != OLLAMA_VERSION.removeprefix('v'):
                        raise PortableError('El motor privado respondió con una versión inesperada.')
                    self.refresh_child_identity(child)
                    candidate = {**self.record, 'ollama_url': url}
                    verify_owned_ollama(self.paths, candidate)
                    self.record.update(ollama_url=url, compute_profile=profile, engine_version=version)
                    self.publish()
                    print('Ollama privado listo: ' + url + ' · modelos en ' + str(self.paths['models']), flush=True)
                    return port
                time.sleep(.2)
            raise PortableError('Ollama no respondió dentro de 60 segundos.')
        except (OSError, ValueError):
            self.stop_engine()
            raise

    def stop_engine(self):
        token = self.record.get('engine_token')
        if token:
            self.record.pop('ollama_url', None)
            self.record.pop('compute_profile', None)
            self.record.pop('engine_version', None)
            self.publish()
            terminate_owned_processes(self.paths, self.record, engine_token=token)
        if self.engine is not None:
            self.engine.wait(timeout=3)
            self.children.remove(self.engine)
            self.engine = None
        self.record.pop('engine_token', None)
        self.record['children'] = [entry for entry in self.record['children'] if entry['role'] != 'ollama']
        self.publish()

    def boot_engine(self, port):
        saved = load_profile(self.profile_file)
        wanted = saved['applied'] if saved['status'] in {'applying', 'recovered', 'failed'} else saved['requested']
        wanted = wanted or normalize_selection({'mode': 'cpu'})
        try:
            port = self.start_ollama(port, selection=wanted, strict=True)
        except (OSError, ValueError):
            if wanted['mode'] == 'cpu':
                raise
            wanted = normalize_selection({'mode': 'cpu'})
            port = self.start_ollama(port, selection=wanted, strict=True)
            saved['error'] = 'El perfil solicitado falló al iniciar. Se recuperó el motor con CPU.'
        status = 'applied' if saved['requested'] == wanted else 'recovered'
        save_profile(self.profile_file, {**saved, 'applied': wanted, 'status': status,
                                         'error': None if status == 'applied' else saved['error']},
                     atomic_json, effective=self.record['compute_profile'])
        return port

    def change_engine(self, operation, selection, *, persist, default_port):
        from installation_identity import read_installation

        read_installation(self.paths['app'])
        if active_code(self.paths['app']) != self.paths['code'] or not installed_ollama(self.paths):
            raise PortableError('No se verificó el motor o la generación activa. Usa Reparar componentes.')
        lock = engine_activity(self.paths['run'], exclusive=True) if persist else contextlib.nullcontext()
        with lock:
            saved = load_profile(self.profile_file)
            old = (self.record.get('compute_profile') or {}).get('selection') or saved['applied']
            old = old or normalize_selection({'mode': 'cpu'})
            old_url = self.record.get('ollama_url')
            port = (urlsplit(old_url).port if old_url else None) or default_port
            pending = {**saved, 'requested': selection, 'status': 'applying', 'operation': operation, 'error': None}
            try:
                effective_profile(child_environment(self.paths, port, ollama=True), selection)
            except ValueError as exc:
                if persist:
                    save_profile(self.profile_file, {**pending, 'status': 'recovered' if old_url else 'failed',
                                                    'error': str(exc)[:500]}, atomic_json)
                raise
            if persist:
                save_profile(self.profile_file, pending, atomic_json)
            try:
                self.stop_engine()
                port = self.start_ollama(port, selection=selection, strict=True)
                if persist:
                    save_profile(self.profile_file, {**pending, 'applied': selection, 'status': 'applied'},
                                 atomic_json, effective=self.record['compute_profile'])
                return {'ok': True, 'port': port, 'status': 'applied'}
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                error = str(exc)[:350]
                try:
                    self.stop_engine()
                    self.start_ollama(port, selection=old, strict=True)
                except (OSError, ValueError, subprocess.SubprocessError):
                    status, message = 'failed', 'No se recuperó el motor. Selecciona CPU o abre Reparar componentes.'
                else:
                    status, message = 'recovered', 'Se recuperó el último perfil funcional.'
                if persist:
                    saved_failure = {**pending, 'status': status, 'error': error + ' ' + message}
                    save_profile(self.profile_file, saved_failure, atomic_json,
                                 effective=self.record.get('compute_profile'))
                return {'ok': False, 'status': status, 'error': error + ' ' + message}

    def serve_control(self, channel, port):
        operation = None
        try:
            operation, selection, persist = request(receive(channel))
            result = self.change_engine(operation, selection, persist=persist, default_port=port)
        except EOFError:
            return False
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            result = {'ok': False, 'status': 'rejected', 'error': str(exc)[:500]}
        try:
            send(channel, {**result, 'id': operation})
            return True
        except OSError:
            return False

    def close(self):
        terminate_owned_processes(self.paths, self.record)
        for child in reversed(self.children):
            child.wait(timeout=3)
        target = self.paths['run'] / 'instance.json'
        record = read_json(target)
        if record and record.get('supervisor') == self.record['supervisor']:
            with contextlib.suppress(OSError):
                target.unlink()

    def __exit__(self, *_):
        # Ignore a second terminal Ctrl+C while reaping our own processes.
        for signum in self.previous_signals:
            signal.signal(signum, signal.SIG_IGN)
        try:
            self.close()
        finally:
            for signum, handler in self.previous_signals.items():
                signal.signal(signum, handler)


def catalogue():
    from portable_catalog import CATALOG
    return tuple(CATALOG)


def selection_tokens(answer):
    tokens = re.split(r'[\s,;]+', answer.strip())
    if not answer.strip() or answer.strip() == '0':
        return []
    available = {str(item['id']): item['tag'] for item in catalogue()}
    available.update({item['tag']: item['tag'] for item in catalogue()})
    selected = []
    for token in tokens:
        if token not in available:
            raise PortableError(f'Elige los números 1 a {len(catalogue())} del catálogo, separados por espacios; 0 omite la descarga.')
        if available[token] not in selected:
            selected.append(available[token])
    return selected


def display_catalogue(installed=()):
    from hardware_monitor import HardwareMonitor
    from portable_catalog import catalogue_for_hardware
    sample = HardwareMonitor().sample()
    gpus = sample.get('gpus') or []
    ram = sample.get('ram', {}).get('total')
    print('\nELIGE TUS MODELOS LOCALES · las descargas se guardan solo en esta carpeta')
    print('GPU: ' + (', '.join(str(gpu.get('name', 'Desconocida')) for gpu in gpus) or 'Sin GPU detectada; se puede usar CPU, más lento.'))
    if ram:
        print(f'RAM total: {ram / 1024 ** 3:.1f} GiB')
    for item in catalogue_for_hardware(gpus, installed_names=installed):
        installed_label = ' · YA INSTALADO' if item['tag'] in installed else ''
        print(f"  {item['id']:2}. {item['tag']:24} {item.get('size_label', str(item['size_gb']) + ' GB'):14} {item['purpose']}{installed_label}")
        recommendation = item.get('recommendation') or {}
        print('      ' + str(recommendation.get('label', 'Compatibilidad estimada')) + ': ' + str(recommendation.get('detail', 'Comprueba el uso real con tu contexto.')))
    print('Los tamaños son orientativos. La VRAM necesaria aumenta con el contexto; las GPU no suman su memoria automáticamente.')


def pull_model(url, tag, paths, *, emit=print):
    allowed = {item['tag']: item for item in catalogue()}
    if tag not in allowed:
        raise PortableError('El asistente portable solo descarga modelos del catálogo local.')
    state = local_api(url)
    if state is None:
        raise PortableError('No responde el Ollama privado.')
    for model in state.get('models', []):
        if model.get('name') == tag and not model.get('remote_model') and not model.get('remote_host'):
            emit('Se reutiliza el modelo local: ' + tag)
            return model
    required = int(float(allowed[tag]['size_gb']) * 1e9 * 1.15) + 512 * 1024 ** 2
    if shutil.disk_usage(paths['models']).free < required:
        raise PortableError(f'No hay espacio suficiente para {tag}. Libera aproximadamente {required / 1e9:.1f} GB antes de descargarlo.')
    parsed = urlsplit(url)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port:
        raise PortableError('La descarga requiere el servidor privado local.')
    connection = http.client.HTTPConnection('127.0.0.1', parsed.port, timeout=120)
    started, last = time.monotonic(), None
    emit('Descargando ' + tag + '. Ollama reanuda sus bloques incompletos al volver a solicitar el modelo.')
    try:
        connection.request('POST', '/api/pull', json.dumps({'model': tag, 'stream': True}), {'Content-Type': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise PortableError('Descarga del modelo: HTTP ' + str(response.status))
        while time.monotonic() - started < 4 * 3600:
            line = response.readline(65537)
            if not line:
                break
            if len(line) > 65536:
                raise PortableError('El servidor devolvió una línea de progreso demasiado grande.')
            try:
                value = json.loads(line)
            except ValueError:
                raise PortableError('El servidor devolvió un progreso de descarga inválido.') from None
            if not isinstance(value, dict):
                raise PortableError('Respuesta de descarga inválida.')
            if value.get('error'):
                raise PortableError('Ollama: ' + str(value['error'])[:500])
            message = str(value.get('status', 'Descargando'))[:200]
            total, completed = value.get('total'), value.get('completed')
            if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0 and isinstance(completed, (int, float)):
                message += f' · {min(100, max(0, int(completed / total * 100)))}%'
            if message != last:
                emit(message)
                last = message
            if value.get('status') == 'success':
                state = local_api(url)
                for model in (state or {}).get('models', []):
                    if model.get('name') == tag and not model.get('remote_model') and not model.get('remote_host'):
                        size = model.get('size')
                        emit('Descarga verificada: ' + tag + (f' · {size / 1e9:.2f} GB en disco' if isinstance(size, (int, float)) else ''))
                        return model
                raise PortableError('Ollama anunció el final, pero el modelo no aparece en su catálogo local.')
        raise PortableError('La descarga quedó incompleta. Vuelve a elegir el mismo modelo para reanudarla.')
    finally:
        connection.close()


def choose_models(paths, url, *, explicit=None, force_menu=False, no_model=False, offline=False):
    state = local_api(url)
    if state is None:
        raise PortableError('No se pudo consultar el catálogo del Ollama privado.')
    installed = [model.get('name') for model in state.get('models', [])
                 if isinstance(model, dict) and not model.get('remote_model') and not model.get('remote_host')]
    selected = []
    if explicit:
        selected = selection_tokens(' '.join(explicit))
    elif not no_model and not offline and (force_menu or not installed):
        display_catalogue(installed)
        if sys.stdin.isatty():
            while True:
                try:
                    selected = selection_tokens(input('\nNúmeros para descargar (por ejemplo 2 6), o 0 para elegir después: '))
                    break
                except PortableError as exc:
                    print(str(exc))
        else:
            print('Sin entrada interactiva: no se descargó ningún modelo. Usa bash MODELOS.sh o --model qwen2.5-coder:3b.')
    if offline and any(tag not in installed for tag in selected):
        raise PortableError('Modo sin Internet: los modelos pedidos deben estar descargados antes.')
    if not selected:
        if not installed:
            print('Todavía no hay modelos. Descarga uno desde Modelos y equipo o con bash MODELOS.sh.')
        return
    for tag in selected:
        pull_model(url, tag, paths, emit=lambda line: print(line, flush=True))
    config = paths['data'] / 'config.json'
    # Existing app settings are never rewritten from a concurrent model-manager.
    if not config.exists():
        from ollama_studio import DEFAULTS
        atomic_json(config, {'projects': [], 'selected_project': None,
                            'defaults': {**DEFAULTS, 'model': selected[0], 'num_ctx': 4096}})


def report(paths):
    state = owned_instance(paths)
    return {'edition': 'portable', 'app_root': str(paths['app']), 'data': str(paths['data']),
            'models': str(paths['models']), 'python_exists': paths['python'].is_file(),
            'ollama_verified': installed_ollama(paths), 'ollama_version': OLLAMA_VERSION,
            'running': bool(state), 'ollama_url': (state or {}).get('ollama_url'),
            'installation_manifest': read_json(paths['base'] / 'install-manifest.json'),
            'ui_url': (state or {}).get('ui_url'),
            'note': 'El controlador de GPU, el kernel y el navegador pertenecen al sistema. Los proyectos abiertos fuera de esta carpeta permanecen fuera.'}


def parser():
    result = argparse.ArgumentParser(description='Ollama Studio · Python, motor, modelos y datos separados del sistema')
    result.add_argument('--offline', action='store_true', help='No descargar; requiere una instalación preparada y modelos locales')
    result.add_argument('--repair', action='store_true', help='Reparar o actualizar el motor privado, conservando modelos y datos')
    result.add_argument('--install-only', action='store_true', help='Preparar únicamente el Ollama privado, sin iniciar servidores')
    result.add_argument('--check', action='store_true', help='Mostrar diagnóstico sin instalar ni iniciar nada')
    result.add_argument('--stop', action='store_true', help='Detener exclusivamente esta copia portable')
    result.add_argument('--models', action='store_true', help='Abrir el selector de modelos; puede usarse con Studio en marcha')
    result.add_argument('--model', action='append', help='Modelo o número del catálogo a descargar; se puede repetir')
    result.add_argument('--no-model', action='store_true', help='Omitir el selector inicial')
    result.add_argument('--no-open', '--no-browser', action='store_true', dest='no_open', help='No abrir el navegador (útil por SSH)')
    result.add_argument('--port', type=int, default=8765, help='Puerto local de la interfaz')
    result.add_argument('--ollama-port', type=int, default=11435, help='Primer puerto libre para el Ollama privado')
    result.add_argument('--workdir', help='Abrir un proyecto externo explícito; no se copiará ni borrará al desinstalar')
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    os.umask(0o077)
    try:
        if sys.platform != 'linux':
            raise PortableError('Esta edición portable es para Linux con glibc; no se ha empaquetado para Windows ni macOS.')
        if args.stop or args.check:
            paths = layout(create=False)
            if args.stop:
                stop_instance(paths)
                return 0
            info = report(paths)
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0 if info['python_exists'] and info['ollama_verified'] else 2
        if os.geteuid() == 0:
            raise PortableError('Ejecuta esta edición con tu usuario normal, sin sudo.')
        if (APP_ROOT / '.studio-uninstalling').exists() or (APP_ROOT / '.studio-uninstalling').is_symlink():
            raise PortableError('Hay una desinstalación en curso o pendiente. No se iniciarán procesos nuevos.')
        paths = layout(create=False)
        if not paths['python'].is_file():
            raise PortableError('Falta Python en el entorno privado. Inicia con bash INICIAR.sh.')
        # Validate user requests before installation or process side effects.
        if args.model:
            selection_tokens(' '.join(args.model))
        if not 1024 <= args.port <= 65535 or not 1024 <= args.ollama_port <= 65535:
            raise PortableError('Los puertos deben estar entre 1024 y 65535.')
        existing = owned_instance(paths)
        if existing:
            if args.models or args.model:
                with engine_activity(paths['run'], exclusive=False):
                    url = private_engine(paths)[0]
                    choose_models(paths, url, explicit=args.model, force_menu=args.models,
                                  no_model=args.no_model, offline=args.offline)
                return 0
            address = existing.get('ui_url')
            if not args.no_open and isinstance(address, str):
                parsed = urlsplit(address)
                port = parsed.port
                if (parsed.scheme == 'http' and parsed.hostname == '127.0.0.1' and port
                        and any(process_listens(entry['identity']['pid'], port)
                                for entry in owned_child_records(paths, existing) if entry['role'] == 'studio')):
                    import webbrowser
                    try:
                        opened = webbrowser.open(local_launch_url(port))
                    except (OSError, ValueError):
                        opened = False
                    if opened:
                        print('Se abrió una sesión nueva para esta copia de Studio.', flush=True)
                        return 0
            raise AlreadyRunning('Esta copia ya está abierta en ' + str(address or 'su terminal') + '. Usa bash DETENER.sh para cerrarla.')
        with InstanceLock(paths):
            paths = layout()
            if paths['code'] != CODE_ROOT:
                raise PortableError('La generación cambió durante el inicio. Abre Studio nuevamente.')
            write_install_manifest(paths)
            stale = read_json(paths['run'] / 'instance.json')
            if owned_process_records(paths, stale):
                raise PortableError('Quedan procesos de un cierre interrumpido. Ejecuta bash DETENER.sh antes de abrir otra instancia.')
            with Supervisor(paths) as supervisor:
                install_ollama(paths, offline=args.offline, repair=args.repair)
                if args.install_only:
                    return 0
                port = supervisor.boot_engine(args.ollama_port)
                url = f'http://127.0.0.1:{port}'
                choose_models(paths, url, explicit=args.model, force_menu=args.models,
                              no_model=args.no_model, offline=args.offline)
                if args.models:
                    return 0
                ui_port = choose_port(args.port, count=20)
                requested_workdir = args.workdir
                if requested_workdir and (requested_workdir == '~' or requested_workdir.startswith('~/')):
                    user_home = os.environ.get('STUDIO_USER_HOME') or str(Path.home())
                    requested_workdir = str(Path(user_home) / requested_workdir[2:])
                workdir = Path(requested_workdir).expanduser().resolve() if requested_workdir else None
                if workdir is not None and not workdir.is_dir():
                    raise PortableError('La carpeta de proyecto no existe: ' + str(workdir))
                child_args = [str(paths['python']), '-B', str(paths.get('code', paths['app']) / 'ollama_studio.py'),
                              '--port', str(ui_port), '--ollama', url, '--data-dir', str(paths['data'])]
                if workdir is not None:
                    child_args.extend(['--workdir', str(workdir)])
                if not args.no_open:
                    child_args.append('--open')
                parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with parent, child:
                    child_args.extend(['--compute-fd', str(child.fileno())])
                    ui = supervisor.launch(child_args, child_environment(paths, port), role='studio',
                                           pass_fds=(child.fileno(),))
                    child.close()
                    ui_port = supervisor.wait_for_ui(ui, ui_port)
                    supervisor.record['ui_url'] = f'http://127.0.0.1:{ui_port}'
                    supervisor.publish()
                    print('\nOllama Studio: ' + supervisor.record['ui_url'], flush=True)
                    print('Mantén esta terminal abierta. Ctrl+C o bash DETENER.sh cierra Studio y su Ollama privado.', flush=True)
                    control_open = True
                    while ui.poll() is None:
                        if supervisor.engine is not None and supervisor.engine.poll() is not None:
                            supervisor.stop_engine()
                        ready, _, _ = select.select([parent] if control_open else [], [], [], .2)
                        if ready:
                            control_open = supervisor.serve_control(parent, args.ollama_port)
                    return ui.returncode or 0
    except AlreadyRunning as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('\nCierre solicitado. Los procesos privados de esta copia se detuvieron.', flush=True)
        return 130
    except (PortableError, OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException, urllib.error.URLError) as exc:
        print('Studio Portable: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    try:
        code = active_code(APP_ROOT)
        if CODE_ROOT == APP_ROOT and code != CODE_ROOT:
            script = code / 'portable_runtime.py'
            os.execv(sys.executable, [sys.executable, '-s', '-B', str(script), *sys.argv[1:]])
        if CODE_ROOT != APP_ROOT and code != CODE_ROOT:
            raise PortableError('Esta generación ya no está activa. Inicia Studio desde la raíz instalada.')
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    raise SystemExit(main())
