"""Resolve installer destinations and copy the verified distribution."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import stat
import tempfile

from release_activation import active_code, release_label, release_state


def recognized(root):
    return root.is_dir() and not root.is_symlink() and all(
        (root / name).is_file() and not (root / name).is_symlink()
        for name in ('PORTABLE', 'VERSION', 'INSTALAR.sh', 'DESINSTALAR.sh'))


def chooser_home():
    hint = os.environ.get('STUDIO_USER_HOME')
    return Path(hint).resolve() if hint and Path(hint).is_absolute() else Path.home()


def destination(source, folder):
    if folder in (None, ''):
        from installation_identity import classify
        if classify(source) in ('dedicated', 'adopted'):
            return source
        folder = str(chooser_home())
    if not isinstance(folder, str) or len(folder) > 4096 or any(ord(c) < 32 for c in folder):
        raise ValueError('Indica una carpeta de destino válida.')
    parent = Path(folder).expanduser()
    if not parent.is_absolute() or parent.resolve(strict=True) != parent:
        raise ValueError('La carpeta de destino debe ser absoluta, existente y sin enlaces.')
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise ValueError('Elige una carpeta existente donde puedas escribir.')
    if recognized(parent):
        return parent
    protected = tuple(map(Path, ('/etc', '/usr', '/proc', '/dev', '/sys', '/boot', '/var/lib')))
    if (parent == Path('/') or source in parent.parents
            or any(parent == item or item in parent.parents for item in protected)):
        raise ValueError('Elige una carpeta de usuario o una unidad de datos.')
    target = parent / 'Ollama-Studio'
    if target.is_symlink() or (target.exists() and not recognized(target)):
        raise ValueError('Ya existe un elemento ajeno en el destino. Elige otra carpeta.')
    return target


def prepare(source, target, *, import_from=None, cancel=None):
    from installation_identity import read_installation, register_staged
    from project_operations import rename_without_overwrite
    if recognized(target):
        if import_from:
            raise ValueError('La migración necesita un destino nuevo para conservar la instalación anterior.')
        read_installation(target)
        return target
    if target == source or target in source.parents:
        raise ValueError('Elige una raíz dedicada fuera de la distribución.')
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
        if import_from:
            from legacy_transfer import transfer
            transfer(import_from, staged, cancel)
        register_staged(staged, target, manifest)
        parent_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        staging_fd = os.open(staged.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            rename_without_overwrite(staging_fd, staged.name, parent_fd, target.name)
            os.fsync(parent_fd)
        finally:
            os.close(staging_fd)
            os.close(parent_fd)
        read_installation(target)
    return target


def folders(raw):
    current = Path(raw or chooser_home()).expanduser().resolve(strict=True)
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
    models = model_storage(target)
    from installation_identity import classify
    from release_activation import BASE
    size_root = target if target.is_dir() else target.parent
    usage = shutil.disk_usage(size_root)
    kind = classify(target)
    code = active_code(target) if recognized(target) else None
    state = release_state(target) if code else {'active': BASE, 'previous': None}
    return {'target': str(target), 'version': (code/'VERSION').read_text().strip() if code else None,
            'release': release_label(code) if code else None,
            'identity_kind': kind, 'generation': state['active'],
            'rollback_available': state['previous'] is not None, 'volume_bytes': usage.total,
            'components': components, 'installed_models': [item['tag'] for item in models],
            'model_details': models,
            'free_bytes': usage.free,
            'system': {name: bool(shutil.which(name)) for name in ('python3', 'ollama', 'node', 'git', 'php', 'tesseract')}}


def model_storage(root):
    base = root/'.portable/models'
    manifests = base/'manifests'
    if not manifests.is_dir() or manifests.resolve() != manifests:
        return []
    entries = []
    references = Counter()
    for manifest in manifests.glob('*/*/*/*'):
        if len(entries) >= 1000:
            break
        if manifest.resolve() != manifest or not manifest.is_file() or manifest.stat().st_size > 2**20:
            continue
        raw = manifest.read_bytes()
        try:
            data = json.loads(raw)
            objects = [data['config'], *data.get('layers', [])]
            digests = {obj['digest']:obj['size'] for obj in objects
                       if isinstance(obj.get('digest'), str) and re.fullmatch(r'sha256:[0-9a-f]{64}',obj['digest'])
                       and type(obj.get('size')) is int and obj['size'] >= 0}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        host, namespace, name, tag = manifest.relative_to(manifests).parts
        short = f'{name}:{tag}' if host=='registry.ollama.ai' and namespace=='library' else f'{host}/{namespace}/{name}:{tag}'
        references.update(digests.keys())
        entries.append((short, hashlib.sha256(raw).hexdigest(), digests))
    from portable_runtime import layout, owned_instance, local_api, verify_owned_ollama
    paths = layout(root, create=False)
    state = owned_instance(paths)
    active = {}
    if state:
        try:
            url = verify_owned_ollama(paths, state)
            active = {item['name']:item for item in (local_api(url, '/api/ps') or {}).get('models',[]) if 'name' in item}
        except (OSError, ValueError):
            pass
    return [{'tag':tag,'digest':digest,'size':sum(blobs.values()),
             'exclusive_layer_bytes':sum(size for key,size in blobs.items() if references[key]==1),
             'running': tag in active, 'vram_bytes': active.get(tag,{}).get('size_vram'),
             'unavailable_layers':sum(not (base/'blobs'/key.replace(':','-',1)).is_file() for key in blobs)}
            for tag,digest,blobs in sorted(entries)]


def unload_model(target, tag, cancel):
    import http.client
    import time
    from portable_runtime import layout, owned_instance, local_api, verify_owned_ollama
    paths = layout(target, create=False)
    state = owned_instance(paths)
    if not state:
        return
    url = verify_owned_ollama(paths, state)
    loaded = lambda: {item['name'] for item in (local_api(url, '/api/ps') or {}).get('models',[]) if 'name' in item}
    if tag not in loaded():
        return
    connection = http.client.HTTPConnection('127.0.0.1', int(url.rsplit(':',1)[1]), timeout=8)
    try:
        connection.request('POST','/api/generate',json.dumps({'model':tag,'keep_alive':0,'stream':False}),
                           {'Content-Type':'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('Ollama no aceptó la descarga de memoria.')
        response.read(8192)
    finally:
        connection.close()
    deadline = time.monotonic()+12
    while tag in loaded():
        if cancel.wait(.2):
            raise InterruptedError('Se detuvo la espera. Comprueba si el motor ya liberó el modelo.')
        if time.monotonic() >= deadline:
            raise ValueError('El modelo sigue cargado. Espera a que terminen las solicitudes activas y vuelve a intentarlo.')


CATEGORY_DIRS = {
    'settings': ('data/config.json', 'config'),
    'env': ('env', 'mamba', 'bin', 'cache/conda'), 'engine': ('ollama',), 'models': ('models',),
    'conversations': ('data/conversations',), 'attachments': ('data/attachments',),
    'cache': ('cache',), 'downloads': ('downloads',), 'logs': ('logs',),
    'tmp': ('tmp',), 'trash': ('data/trash',), 'backups': ('data/backups',),
    'generations': ('generations',), 'data': ('data', 'home', 'config', 'run', 'xdg-runtime'),
}
CLEANABLE = {'cache': 'cache', 'downloads': 'downloads', 'logs': 'logs', 'tmp': 'tmp',
             'trash': 'data/trash', 'conversations': 'data/conversations',
             'attachments': 'data/attachments', 'backups': 'data/backups', 'benchmarks': 'data/benchmarks'}
RUNTIME_RECORDS = frozenset({'environment.json', 'environment.prefix', 'environment.spec.sha256',
                             'environment.lock.sha256', 'install.profile'})


def storage_category(path):
    if path.parts[0] == 'projects':
        return 'projects'
    if path.parts[0] != '.portable':
        return 'application'
    relative = str(Path(*path.parts[1:]))
    if relative == 'data/benchmarks' or relative.startswith('data/benchmarks/'):
        return 'benchmarks'
    if relative.startswith('env-before-'):
        return 'environment_backups'
    if relative.startswith('models/') and '-partial' in path.name:
        return 'downloads'
    return next((group for group, prefixes in CATEGORY_DIRS.items()
                 if any(relative == name or relative.startswith(name+'/') for name in prefixes)), 'data')


def managed_storage(target, cancel=None):
    root = Path(target)
    volumes = os.statvfs(root)
    root_device = root.stat().st_dev
    from portable_uninstall import assert_no_mounts
    assert_no_mounts(root)
    records = {}
    logical = {}
    for here, folders, files, directory_fd in os.fwalk(root, follow_symlinks=False):
        for filename in folders + files:
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Análisis de almacenamiento cancelado.')
            path = (Path(here)/filename).relative_to(root)
            try:
                item = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if item.st_dev != root_device or not stat.S_ISREG(item.st_mode):
                continue
            category = storage_category(path)
            logical[category] = logical.get(category, 0) + item.st_size
            key = (item.st_dev, item.st_ino)
            entry = records.setdefault(key, {'blocks':item.st_blocks*512, 'links':item.st_nlink, 'count':0, 'categories':set()})
            entry['count'] += 1
            entry['categories'].add(category)
    counts = {cat: {'logical_bytes': size, 'allocated_bytes': 0, 'shared_bytes': 0, 'exclusive_bytes': 0}
              for cat, size in logical.items()}
    for entry in records.values():
        items = entry['categories']
        primary = sorted(items)[0]
        counts[primary]['allocated_bytes'] += entry['blocks']
        if len(items) == 1 and entry['count'] == entry['links']:
            counts[primary]['exclusive_bytes'] += entry['blocks']
        else:
            counts[primary]['shared_bytes'] += entry['blocks']
    return {'categories':counts,
            'logical_bytes':sum(logical.values()),
            'allocated_bytes':sum(e['blocks'] for e in records.values()),
            'recoverable_upper_bytes':sum(e['blocks'] for e in records.values() if e['count']==e['links']),
            'free_bytes':volumes.f_bavail*volumes.f_frsize,
            'capacity_bytes':volumes.f_blocks*volumes.f_frsize,
            'measured_at':datetime.now(timezone.utc).isoformat(),
            'note':'Los bloques se cuentan una vez por inodo. CoW, snapshots y archivos abiertos pueden reducir la recuperación real.'}


def clean_storage(target, what):
    from portable_runtime import FolderLock, PortableError, layout
    from portable_uninstall import remove_owned_tree, validate_root
    try:
        root = validate_root(target)
        base = root/'.portable'
        with FolderLock(layout(root, create=False)):
            validate_root(root)
            if what in CLEANABLE:
                selected = [base / CLEANABLE[what]]
            elif what == 'environment_backups':
                selected = list(base.glob('env-before-*'))
            elif what == 'old_generations':
                from tools.update_release import _recover_locked
                from installation_identity import read_installation
                _recover_locked(root, read_installation(root)['installation_id'])
                state = release_state(root)
                selected = [p for p in (base/'generations').glob('gen-*')
                            if p.name not in {state['active'], state['previous']}]
            else:
                raise ValueError('Recurso de almacenamiento desconocido.')
            before = shutil.disk_usage(root).free
            for path in selected:
                if path.exists() and path.resolve(strict=True) != path:
                    raise ValueError('La limpieza encontró una ruta enlazada.')
                remove_owned_tree(path, preserve=RUNTIME_RECORDS if what == 'logs' else ())
            return shutil.disk_usage(root).free-before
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
