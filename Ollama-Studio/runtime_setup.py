#!/usr/bin/env python3
"""Optional user-local Ollama installation and first-run setup for Linux.

Uses Ollama's official binary archive, without a remote shell script, root,
driver changes, or overwriting an existing Ollama installation.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit

DEFAULT_URL = 'http://127.0.0.1:11434'
DEFAULT_MODEL = 'qwen2.5-coder:3b'
MAX_DOWNLOAD = 4 * 1024 ** 3
MAX_UNPACKED = 10 * 1024 ** 3


def data_root():
    return Path.home() / '.local/share/ollama-studio-v3'


def endpoint(url):
    value = urlsplit(url)
    if (value.scheme != 'http' or value.hostname not in {'localhost', '127.0.0.1', '::1'}
            or value.username or value.password or value.path not in {'', '/'} or value.query or value.fragment):
        raise ValueError('La configuración inicial admite solo Ollama en esta PC, mediante HTTP y un puerto local.')
    port = 80 if value.port is None else value.port
    if not 1 <= port <= 65535:
        raise ValueError('Puerto de Ollama inválido.')
    return ('127.0.0.1' if value.hostname == 'localhost' else value.hostname), port


def local_api(url, route='/api/tags'):
    host, port = endpoint(url)
    connection = http.client.HTTPConnection(host, port, timeout=2)
    try:
        connection.request('GET', route)
        response = connection.getresponse()
        content = response.read(2 * 1024 ** 2 + 1)
        if response.status != 200 or len(content) > 2 * 1024 ** 2:
            return None
        value = json.loads(content)
        if not isinstance(value, dict) or value.get('error'):
            return None
        if route == '/api/tags' and not isinstance(value.get('models'), list):
            return None
        return value
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def executable(root=None):
    installed = shutil.which('ollama')
    if installed:
        return Path(installed)
    candidate = (root or data_root()) / 'runtime/ollama/bin/ollama'
    return candidate if candidate.is_file() and os.access(candidate, os.X_OK) else None


def archive_names(machine=None, amd=False):
    architecture = {'x86_64': 'amd64', 'amd64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(machine or platform.machine())
    if architecture is None:
        raise ValueError('La instalación automática de Ollama admite Linux x86_64 y ARM64.')
    names = [f'ollama-linux-{architecture}.tar.zst']
    if amd and architecture == 'amd64':
        names.append('ollama-linux-amd64-rocm.tar.zst')
    return names


def has_amd_gpu():
    for path in Path('/sys/class/drm').glob('card[0-9]*/device/vendor'):
        try:
            if path.read_text().strip().lower() == '0x1002':
                return True
        except OSError:
            pass
    return False


def _safe_target(root, name):
    parts = PurePosixPath(name).parts
    if not parts or PurePosixPath(name).is_absolute() or '..' in parts or '\\' in name or any(ord(c) < 32 for c in name):
        raise ValueError('El archivo de instalación contiene una ruta no permitida.')
    target = root.joinpath(*parts)
    try:
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError('El archivo de instalación intenta salir de su carpeta.')
    except RuntimeError:
        raise ValueError('El archivo de instalación contiene un ciclo de enlaces.') from None
    for parent in target.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError('El archivo intenta escribir a través de un enlace.')
    return target


def extract_archive(stream, destination, *, byte_limit=MAX_UNPACKED):
    """Write only confined regular files, directories and internal links."""
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    total, count, links = 0, 0, []
    with tarfile.open(fileobj=stream, mode='r|') as archive:
        for member in archive:
            count += 1
            if count > 50000 or member.size < 0:
                raise ValueError('El paquete de Ollama excede el límite de entradas.')
            # Official tar packages may include an explicit ./ root entry.
            if member.name.rstrip('/') in {'.', ''} and member.isdir():
                continue
            target = _safe_target(root, member.name)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True, mode=0o755)
            elif member.isfile():
                total += member.size
                if total > byte_limit:
                    raise ValueError('El paquete supera el límite de extracción de Ollama.')
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700 if member.mode & 0o111 else 0o600)
                source = archive.extractfile(member)
                if source is None:
                    os.close(fd)
                    raise ValueError('Entrada incompleta en el paquete de Ollama.')
                with source, os.fdopen(fd, 'wb') as out:
                    shutil.copyfileobj(source, out, 1024 * 1024)
            elif member.issym() or member.islnk():
                if target.exists() or target.is_symlink():
                    raise ValueError('El paquete contiene rutas duplicadas.')
                link = PurePosixPath(member.linkname)
                if link.is_absolute() or '\\' in member.linkname or any(ord(c) < 32 for c in member.linkname):
                    raise ValueError('Enlace externo en el paquete de Ollama.')
                resolved = (target.parent / member.linkname if member.issym() else root / member.linkname).resolve()
                if not resolved.is_relative_to(root.resolve()):
                    raise ValueError('Enlace que sale de la instalación de Ollama.')
                links.append((target, member.linkname, member.issym(), resolved))
            else:
                raise ValueError('El paquete contiene dispositivos o tipos especiales.')
    # No link is present while regular files are extracted.
    for target, name, symbolic, resolved in links:
        if not symbolic:
            continue
        _safe_target(root, target.relative_to(root).as_posix())
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        os.symlink(name, target)
    # A link may change another link's meaning (a -> '.', b -> a/../outside).
    # Check the final graph, including forward references, before publishing it.
    for target, name, symbolic, resolved in links:
        if symbolic:
            try:
                if not target.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
                    raise ValueError('Una cadena de enlaces sale de la instalación.')
            except RuntimeError:
                raise ValueError('La instalación contiene un ciclo de enlaces.') from None
    for target, name, symbolic, resolved in links:
        if symbolic:
            continue
        _safe_target(root, target.relative_to(root).as_posix())
        source = resolved.resolve()
        if not source.is_relative_to(root.resolve()) or not source.is_file() or resolved.is_symlink():
            raise ValueError('Enlace duro inválido en la instalación.')
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        os.link(source, target)
    return {'bytes': total, 'entries': count}


def download(name, target):
    if name not in archive_names('x86_64', True) + archive_names('aarch64'):
        raise ValueError('Paquete de descarga desconocido.')
    url = 'https://ollama.com/download/' + name
    print('Descargando paquete oficial: ' + name, flush=True)
    result = subprocess.run(['curl', '--fail', '--show-error', '--location', '--progress-bar',
        '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '20', '--max-time', '3600',
        '--max-filesize', str(MAX_DOWNLOAD), '--output', str(target), url], check=False)
    if result.returncode or not target.is_file() or not 0 < target.stat().st_size <= MAX_DOWNLOAD:
        raise ValueError('No se completó la descarga de Ollama. Puedes reintentar el instalador; no se cambió una instalación existente.')


def install(url=DEFAULT_URL, *, root=None):
    endpoint(url)
    root = root or data_root()
    if executable(root) or local_api(url) is not None:
        print('Ollama ya está disponible; se conserva la instalación existente.')
        return False
    if sys.platform != 'linux':
        raise ValueError('Este instalador automático es para Linux. Instala Ollama para tu sistema.')
    if os.geteuid() == 0:
        raise ValueError('Ejecuta el iniciador como usuario, sin sudo. Solo los paquetes del sistema requieren contraseña.')
    for tool in ('curl', 'zstd'):
        if not shutil.which(tool):
            raise ValueError('Falta ' + tool + '; ejecuta INSTALAR.sh para completar las dependencias.')
    runtime = root / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = runtime / 'ollama'
    if target.exists() or target.is_symlink():
        raise ValueError('Existe una instalación local incompleta en ' + str(target) + '. Se conserva para revisarla; no se sobrescribe automáticamente.')
    if shutil.disk_usage(runtime).free < 8 * 1024 ** 3:
        raise ValueError('Se requieren al menos 8 GiB libres para descargar y preparar Ollama; los modelos requieren espacio adicional.')
    records = []
    with tempfile.TemporaryDirectory(prefix='.install-', dir=runtime) as folder:
        temporary = Path(folder)
        stage = temporary / 'stage'
        stage.mkdir(mode=0o700)
        for name in archive_names(amd=has_amd_gpu()):
            package = temporary / name
            download(name, package)
            digest = hashlib.sha256()
            with package.open('rb') as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    digest.update(chunk)
            proc = subprocess.Popen(['zstd', '-d', '-c', str(package)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                details = extract_archive(proc.stdout, stage)
                if proc.wait(timeout=15) != 0:
                    raise ValueError('El paquete comprimido de Ollama está dañado.')
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)
                proc.stdout.close()
            records.append({'package': name, 'download_sha256': digest.hexdigest(), **details})
            package.unlink()
        binary = stage / 'bin/ollama'
        if not binary.is_file() or binary.is_symlink() or not binary.resolve().is_relative_to(stage.resolve()) or not os.access(binary, os.X_OK):
            raise ValueError('El paquete oficial no contiene el ejecutable esperado.')
        (stage / 'studio-install.json').write_text(json.dumps({'installed_at': time.time(), 'packages': records}, indent=2), encoding='utf-8')
        stage.rename(target)
    print('Ollama instalado para tu usuario en ' + str(target) + '. No se modificaron controladores ni servicios del sistema.')
    return True


def _system_service():
    if not shutil.which('systemctl'):
        return False
    try:
        result = subprocess.run(['systemctl', 'show', 'ollama.service', '--property=LoadState', '--value'], capture_output=True, text=True, timeout=3)
        return result.returncode == 0 and result.stdout.strip() == 'loaded'
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_server(url=DEFAULT_URL, *, root=None):
    host, port = endpoint(url)
    root = root or data_root()
    if local_api(url) is not None:
        return True
    binary = executable(root)
    if binary is None:
        raise ValueError('Ollama no está instalado; ejecuta bash INSTALAR.sh con Internet.')
    if _system_service() and port == 11434:
        if not sys.stdin.isatty():
            raise ValueError('Ollama está instalado como servicio pero no responde. Inicia su servicio o ejecuta el iniciador desde una terminal.')
        print('Iniciando el servicio Ollama existente; sudo puede pedir tu contraseña.', flush=True)
        result = subprocess.run(['sudo', '--', 'systemctl', 'start', 'ollama.service'], check=False)
        if result.returncode:
            raise ValueError('No se pudo iniciar el servicio Ollama existente. No se inició una segunda instancia.')
    else:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        log = root / 'ollama-runtime.log'
        print('Iniciando Ollama en esta PC. Registro: ' + str(log), flush=True)
        env = {k: v for k, v in os.environ.items() if k not in {'OLLAMA_HOST', 'OLLAMA_ORIGINS', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'}}
        env['OLLAMA_HOST'] = ('[' + host + ']' if ':' in host else host) + ':' + str(port)
        with log.open('ab') as output:
            os.chmod(log, 0o600)
            subprocess.Popen([str(binary), 'serve'], env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(30):
        if local_api(url) is not None:
            return True
        time.sleep(.5)
    raise ValueError('Ollama no respondió a tiempo. Revisa su registro; Studio puede abrirse para diagnosticar la conexión.')


def pull_model(url, name):
    if name not in {'qwen2.5-coder:3b', 'qwen2.5-coder:7b', 'qwen2.5-coder:14b'}:
        raise ValueError('El asistente inicial admite qwen2.5-coder:3b, :7b o :14b. Otros modelos se administran desde Ollama.')
    host, port = endpoint(url)
    connection = http.client.HTTPConnection(host, port, timeout=120)
    started, last = time.monotonic(), None
    try:
        connection.request('POST', '/api/pull', json.dumps({'model': name, 'stream': True}), {'Content-Type': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('Ollama no pudo iniciar la descarga: HTTP ' + str(response.status))
        while time.monotonic() - started < 3600:
            raw = response.readline(65537)
            if not raw:
                break
            if len(raw) > 65536:
                raise ValueError('Respuesta de descarga demasiado grande.')
            value = json.loads(raw)
            if value.get('error'):
                raise ValueError('Ollama: ' + str(value['error'])[:500])
            status = str(value.get('status', 'Descargando'))
            total, completed = value.get('total'), value.get('completed')
            if isinstance(total, (int, float)) and total > 0 and isinstance(completed, (int, float)):
                status += ' · ' + str(min(100, int(completed / total * 100))) + '%'
            if status != last:
                print(status, flush=True)
                last = status
            if value.get('status') == 'success':
                print('Modelo local descargado: ' + name)
                return
        raise ValueError('La descarga no llegó a completarse. Ollama puede reanudarla al volver a solicitar el mismo modelo.')
    finally:
        connection.close()


def initial_model(url, *, offline=False, no_model=False, model=None, root=None):
    root = root or data_root()
    if offline or no_model:
        return
    state = local_api(url)
    if state is None:
        return
    models = [item for item in state['models'] if isinstance(item, dict) and ':cloud' not in str(item.get('name', '')).lower() and not item.get('remote_host') and not item.get('remote_model')]
    if models and not model:
        return
    if model:
        if any((item.get('name') or item.get('model')) == model for item in models):
            print('Se reutiliza el modelo local instalado: ' + model)
            return
        pull_model(url, model)
        return
    marker = root / 'initial-model-choice.json'
    if marker.exists() or not sys.stdin.isatty():
        print('No hay modelos locales. Puedes descargar el inicial con: python3 runtime_setup.py --ensure --model ' + DEFAULT_MODEL)
        return
    print('Primera configuración: no hay modelos locales. El ejemplo inicial qwen2.5-coder:3b descarga aproximadamente 1.9 GB y utiliza disco adicional.', flush=True)
    answer = input('¿Descargarlo ahora? [S/n]: ').strip().lower()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if answer in {'n', 'no'}:
        marker.write_text(json.dumps({'declined_at': time.time()}), encoding='utf-8')
        print('Descarga omitida. Puedes elegir un modelo después desde Ollama.')
        return
    pull_model(url, DEFAULT_MODEL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--install', action='store_true')
    mode.add_argument('--ensure', action='store_true')
    parser.add_argument('--url', default=DEFAULT_URL)
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--no-model', action='store_true')
    parser.add_argument('--model')
    args = parser.parse_args()
    if (Path(__file__).resolve().parent / 'PORTABLE').is_file():
        print('Esta edición instala todo en su propia carpeta. Usa bash INICIAR.sh o bash INSTALAR.sh; el instalador antiguo por usuario está deshabilitado.', file=sys.stderr)
        return 2
    try:
        endpoint(args.url)
        if args.check:
            present = executable() is not None or local_api(args.url) is not None
            print('Ollama disponible.' if present else 'Falta Ollama; el instalador puede añadirlo para este usuario.')
            return 0 if present else 2
        if os.geteuid() == 0:
            raise ValueError('No ejecutes Studio ni su configuración como root. Utiliza tu usuario normal.')
        if args.install:
            if args.offline:
                raise ValueError('La instalación de Ollama requiere Internet.')
            install(args.url)
        else:
            ensure_server(args.url)
            initial_model(args.url, offline=args.offline, no_model=args.no_model, model=args.model)
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, http.client.HTTPException, tarfile.TarError) as exc:
        print('Configuración de Ollama: ' + str(exc), file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print('\nConfiguración interrumpida; no se marcó como completada.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
