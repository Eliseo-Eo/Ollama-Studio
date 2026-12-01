"""Resolve installer destinations and copy the verified distribution."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile


def recognized(root):
    return root.is_dir() and not root.is_symlink() and all(
        (root / name).is_file() and not (root / name).is_symlink()
        for name in ('PORTABLE', 'VERSION', 'INSTALAR.sh', 'DESINSTALAR.sh'))


def destination(source, folder):
    if folder in (None, ''):
        return source
    if not isinstance(folder, str) or len(folder) > 4096 or any(ord(c) < 32 for c in folder):
        raise ValueError('Indica una carpeta de destino válida.')
    parent = Path(folder).expanduser()
    if not parent.is_absolute():
        raise ValueError('La carpeta de destino debe ser una ruta absoluta.')
    parent = parent.resolve(strict=True)
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise ValueError('Elige una carpeta existente donde puedas escribir.')
    if parent == source or source in parent.parents:
        raise ValueError('Elige una carpeta fuera de la copia que ejecuta el instalador.')
    sensitive = tuple(map(Path, ('/etc', '/usr', '/proc', '/dev', '/sys', '/boot', '/var/lib')))
    if parent == Path('/') or any(parent == item or item in parent.parents for item in sensitive):
        raise ValueError('Elige una carpeta de usuario o una unidad de datos.')
    target = parent / 'Ollama-Studio'
    if target.is_symlink() or (target.exists() and not recognized(target)):
        raise ValueError('Ya existe un elemento que no es una copia reconocida de Ollama Studio.')
    return target


def prepare(source, target):
    if target == source or recognized(target):
        return target
    manifest_path = source / 'RELEASE.json'
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError('Falta el manifiesto de distribución. Extrae el ZIP completo.')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest.get('application') != 'Ollama Studio' or manifest.get('version') != (source/'VERSION').read_text().strip():
        raise ValueError('La versión del manifiesto no coincide.')
    if not isinstance(manifest.get('files'), list) or not manifest['files']:
        raise ValueError('No hay archivos de distribución verificables.')
    with tempfile.TemporaryDirectory(prefix='.studio-instalacion-', dir=target.parent) as tmp:
        staged = Path(tmp) / 'Ollama-Studio'
        staged.mkdir(mode=0o700)
        for entry in manifest['files']:
            name = Path(entry['path'])
            if name.is_absolute() or not name.parts or '..' in name.parts or any(
                    part in {'.portable', 'projects', '.git', '.venv', 'models'} for part in name.parts):
                raise ValueError('El manifiesto contiene una ruta fuera de la distribución.')
            original = source / name
            if original.resolve(strict=True) != original or not original.is_file():
                raise ValueError(f'Archivo enlazado o inválido: {name}')
            raw = original.read_bytes()
            if len(raw) != entry['bytes'] or hashlib.sha256(raw).hexdigest() != entry['sha256']:
                raise ValueError(f'Error de integridad en {name}.')
            output = staged / name
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open('xb') as handle:
                handle.write(raw)
            output.chmod(0o755 if entry['mode'] == '0o755' else 0o644)
        shutil.copy2(manifest_path, staged/'RELEASE.json')
        if not recognized(staged):
            raise ValueError('La distribución está incompleta.')
        if target.exists() or target.is_symlink():
            raise ValueError('La carpeta de destino cambió durante la copia.')
        staged.rename(target)
    return target


def folders(raw):
    current = Path(raw or Path.home()).expanduser().resolve(strict=True)
    if not current.is_dir():
        raise ValueError('La ruta no es una carpeta.')
    children = []
    for child in sorted(current.iterdir(), key=lambda item: item.name.casefold()):
        if not child.name.startswith('.') and child.is_dir() and not child.is_symlink():
            children.append({'name': child.name, 'path': str(child)})
        if len(children) == 120:
            break
    return {'path': str(current), 'parent': str(current.parent), 'folders': children}


def inventory(target):
    base = target/'.portable'
    if base.is_symlink():
        raise ValueError('El entorno privado es un enlace.')
    bins = base/'env/bin'
    requirements = {'base': ('python', 'pdftotext', 'node'), 'ocr': ('tesseract',),
                    'developer_tools': ('git', 'php')}
    components = {key: all((bins/name).is_file() for name in names)
                  for key, names in requirements.items()}
    components['engine'] = (base/'ollama/bin/ollama').is_file()
    manifest_root = base/'models/manifests/registry.ollama.ai/library'
    models = []
    if manifest_root.is_dir() and base.resolve() == base and manifest_root.resolve() == manifest_root:
        for file in manifest_root.glob('*/*'):
            if file.is_file() and file.resolve() == file:
                models.append(file.parent.name + ':' + file.name)
    size_root = target if target.is_dir() else target.parent
    return {'target': str(target), 'version': (target/'VERSION').read_text().strip() if recognized(target) else None,
            'components': components, 'installed_models': models,
            'free_bytes': shutil.disk_usage(size_root).free,
            'system': {name: bool(shutil.which(name)) for name in ('python3', 'ollama', 'node', 'git', 'php', 'tesseract')}}


def managed_storage(target):
    base = target/'.portable'
    candidates = {name: base/name for name in ('env', 'ollama', 'models', 'data', 'cache')}
    candidates['environment_backups'] = [
        child for child in base.glob('env-before-*')
        if child.is_dir() and not child.is_symlink()
    ]
    totals = {}
    seen = set()
    for name, roots in candidates.items():
        allocated = 0
        for root in roots if isinstance(roots, list) else [roots]:
            if root.is_symlink() or not root.is_dir():
                continue
            root_device = root.stat().st_dev
            for here, folders, files in os.walk(root, followlinks=False):
                within = Path(here)
                folders[:] = [sub for sub in folders if not (within/sub).is_symlink()]
                for filename in files:
                    path = within/filename
                    try:
                        info = path.lstat()
                    except OSError:
                        continue
                    import stat
                    key = (info.st_dev, info.st_ino)
                    if info.st_dev == root_device and stat.S_ISREG(info.st_mode) and key not in seen:
                        seen.add(key)
                        allocated += info.st_blocks * 512
        totals[name] = allocated
    return totals


def clean_storage(target, what):
    from portable_runtime import FolderLock, PortableError, layout
    from portable_uninstall import remove_owned_tree, validate_root
    try:
        root = validate_root(target)
        base = root/'.portable'
        with FolderLock(layout(root, create=False)):
            before = shutil.disk_usage(root).free
            if what == 'cache':
                remove_owned_tree(base/'cache')
            elif what == 'environment_backups':
                for item in base.glob('env-before-*'):
                    remove_owned_tree(item)
            else:
                raise ValueError('Recurso de almacenamiento desconocido.')
            return max(0, shutil.disk_usage(root).free-before)
    except PortableError as exc:
        raise ValueError(str(exc)) from exc


def remove_model(target, tag):
    import http.client
    from portable_runtime import InstanceLock, PortableError, Supervisor, layout, local_api
    from portable_uninstall import validate_root
    try:
        root = validate_root(target)
        paths = layout(root)
        with InstanceLock(paths), Supervisor(paths) as supervisor:
            port = supervisor.start_ollama()
            url = f'http://127.0.0.1:{port}'
            tags = (local_api(url) or {}).get('models', [])
            if tag not in {item.get('name') for item in tags}:
                raise ValueError('El modelo no está instalado en esta copia.')
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
            try:
                connection.request('DELETE', '/api/delete', json.dumps({'model': tag}),
                                   {'Content-Type': 'application/json'})
                response = connection.getresponse()
                response.read(4096)
                if response.status != 200:
                    raise ValueError(f'Ollama no retiró el modelo (HTTP {response.status}).')
            finally:
                connection.close()
            fresh = local_api(url)
            if fresh is None or any(item.get('name') == tag for item in fresh.get('models', [])):
                raise ValueError('No se pudo confirmar que el modelo se retiró.')
    except PortableError as exc:
        raise ValueError(str(exc)) from exc
