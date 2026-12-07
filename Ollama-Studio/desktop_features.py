"""Project portability and explicit, local integration settings."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import time
from urllib.parse import urlsplit
import uuid
import zipfile

from workspace_tools import MAX_DOCUMENT, SKIP_DIRS, safe_component
from archive_limits import (MAX_ARCHIVE_BYTES, MAX_EXPANDED_BYTES, MAX_FILES,
                            MAX_ENTRIES, MAX_RATIO, MAX_PATH_DEPTH, MAX_COMPONENT_CHARS)
from cobol_runner import availability as cobol_availability
from web_tools import WebTools

DDGS_VERSION = '9.16.1'


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix='.studio-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _ddgs_installed():
    try:
        return importlib.metadata.version('ddgs') == DDGS_VERSION
    except importlib.metadata.PackageNotFoundError:
        return False


class DesktopFeatures:
    def installation_report(self):
        root = Path(__file__).resolve().parent
        path = root / ('.portable/logs/setup.json' if (root / 'PORTABLE').is_file() else '.installation/latest.json')
        try:
            if path.is_symlink():
                raise ValueError('El informe es un enlace.')
            with path.open('rb') as source:
                raw = source.read(65537)
            if len(raw) > 65536:
                raise ValueError('Informe demasiado grande.')
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get('format') not in {'ollama-studio-installation', 'ollama-studio-portable-setup'}:
                raise ValueError('Formato de informe desconocido.')
            return {key: result.get(key) for key in ('status', 'timestamp', 'message', 'actions', 'tools', 'os', 'architecture', 'log')}
        except FileNotFoundError:
            return {'status': 'unrecorded', 'message': 'Sin informe de instalación en esta carpeta. INICIAR.sh comprueba las dependencias antes de abrir.'}
        except (OSError, ValueError):
            return {'status': 'unknown', 'message': 'No se pudo leer el informe. Ejecuta bash INSTALAR.sh --check desde la carpeta del programa.'}

    def web_config(self, enabled=False):
        options = self.config.get('integrations', {})
        return {'enabled': enabled is True, 'provider': options.get('web_provider', 'ddgs'),
                'searxng_url': options.get('searxng_url', '')}

    def web_diagnose(self):
        """Exercise the exact search/reader transport used by actual tasks.

        Invoked only by an authenticated explicit button press. No project
        files, conversation text, credentials, or arbitrary URLs are accepted.
        """
        if not self.web_diagnosis_lock.acquire(blocking=False):
            raise ValueError('Ya hay un diagnóstico web en marcha. Espera a que termine.')
        tests = []
        try:
            backend = WebTools(self.web_config(True))
            checks = [
                ('reader', 'Lectura HTTP(S)', 'web_read',
                 {'url': 'https://example.com/', 'limit': 1000}),
                ('search', 'Proveedor de búsqueda', 'web_search',
                 {'query': 'documentación oficial Python', 'kind': 'text', 'max_results': 2}),
            ]
            for test_id, label, name, arguments in checks:
                started = time.monotonic()
                try:
                    result = backend.execute(name, arguments)
                    ok = bool(result.get('ok') and result.get('verified'))
                    if test_id == 'reader':
                        ok = ok and bool(result.get('text', '').strip())
                        summary = f"Página recibida; {result.get('chars', len(result.get('text', '')))} caracteres extraídos." if ok else result.get('message', 'No se pudo extraer texto de la página de prueba.')
                    else:
                        found = len(result.get('results') or [])
                        summary = f'El buscador respondió con {found} resultados para la consulta pública de prueba.' if ok else result.get('message', 'El buscador no devolvió una respuesta válida.')
                    tests.append({'id': test_id, 'label': label, 'ok': ok,
                                  'summary': summary, 'details': {'seconds': round(time.monotonic() - started, 2)}})
                except Exception as exc:
                    tests.append({'id': test_id, 'label': label, 'ok': False,
                                  'summary': str(exc)[:3000],
                                  'details': {'seconds': round(time.monotonic() - started, 2)}})
            return {'ok': all(test['ok'] for test in tests), 'tests': tests,
                    'tested_at': datetime.now(timezone.utc).isoformat(),
                    'notes': ['La prueba usa el mismo lector y proveedor que tus tareas.',
                              'Se consulta example.com y se busca «documentación oficial Python». No se envían tus archivos ni tus conversaciones.',
                              'Un resultado correcto comprueba estas solicitudes; otras páginas pueden bloquear acceso, requerir JavaScript o no publicar una fecha utilizable.']}
        finally:
            self.web_diagnosis_lock.release()

    def integrations(self):
        config = self.web_config()
        search = _ddgs_installed() if config['provider'] == 'ddgs' else bool(config['searxng_url'])
        cobol = cobol_availability()
        try:
            unicode_pdf = importlib.metadata.version('reportlab').split('.', 1)[0] == '4'
        except importlib.metadata.PackageNotFoundError:
            unicode_pdf = False
        font_root = Path(__file__).resolve().parent / 'vendor' / 'fonts'
        unicode_pdf = unicode_pdf and all((font_root / filename).is_file() for filename in (
            'DejaVuSans.ttf', 'DejaVuSans-Bold.ttf', 'DejaVuSans-Oblique.ttf',
            'DejaVuSansMono.ttf', 'NotoSansSymbols2-Regular.ttf'))
        tools = [
            {'id': 'web', 'name': 'Búsqueda web', 'available': search,
             'detail': 'DDGS ' + DDGS_VERSION + ' · DuckDuckGo' if config['provider'] == 'ddgs' else 'SearXNG configurado; conexión comprobada al buscar.',
             'install_hint': 'bash INSTALAR_WEB.sh' if config['provider'] == 'ddgs' else 'Configura la URL de tu instancia SearXNG con formato JSON habilitado.'},
            {'id': 'pdf', 'name': 'Lectura de PDF con texto', 'available': bool(shutil.which('pdftotext')),
             'detail': 'Extracción local de texto mediante Poppler.', 'install_hint': 'sudo apt install poppler-utils'},
            {'id': 'pdf_unicode', 'name': 'Exportación PDF Unicode', 'available': unicode_pdf,
             'detail': 'Fuentes incrustadas para acentos, símbolos y emojis compatibles. Los caracteres sin glifo se identifican con su código y un aviso.',
             'install_hint': 'bash INSTALAR.sh --repair'},
            {'id': 'ocr', 'name': 'OCR de imágenes y PDF escaneado', 'available': bool(shutil.which('tesseract')),
             'detail': 'Motor Tesseract detectado si está disponible. Requiere datos de idioma español o inglés; para PDF también pdfinfo y pdftoppm de Poppler.',
             'install_hint': 'sudo apt install tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng'},
            {'id': 'gpu', 'name': 'Monitor NVIDIA', 'available': bool(shutil.which('nvidia-smi')),
             'detail': 'Nombre, VRAM, uso y temperatura proporcionados por el controlador.',
             'install_hint': 'Comprueba nvidia-smi. Usa el controlador recomendado por Ubuntu para tu GPU; Studio no cambia controladores.'},
            {'id': 'javascript', 'name': 'Comprobación de JavaScript', 'available': bool(shutil.which('node')),
             'detail': 'Comprueba sintaxis; no demuestra el funcionamiento completo de una aplicación.', 'install_hint': 'sudo apt install nodejs'},
            {'id': 'php', 'name': 'Comprobación de PHP', 'available': bool(shutil.which('php')),
             'detail': 'Comprueba sintaxis de archivos PHP.', 'install_hint': 'sudo apt install php-cli'},
            {'id': 'cobol', 'name': 'Compilar y probar COBOL',
             'available': cobol['available'],
             'detail': 'GnuCOBOL para ejemplos de consola; compilación y ejecución separadas en aislamiento. El sistema debe permitir Bubblewrap.' + (' Faltan: ' + ', '.join(cobol['missing']) + '.' if cobol['missing'] else '') + (' Abre Studio con tu usuario normal, sin sudo.' if cobol['requires_unprivileged_user'] else ''),
             'install_hint': 'bash INSTALAR.sh --repair'},
            {'id': 'tests', 'name': 'Pruebas en aislamiento', 'available': self.tests_available(),
             'detail': 'Bubblewrap sin red y con proyecto de solo lectura; depende de los permisos del sistema.',
             'install_hint': 'sudo apt install bubblewrap'},
        ]
        if (Path(__file__).resolve().parent / 'PORTABLE').is_file():
            for item in tools:
                if item['id'] in {'web', 'pdf', 'pdf_unicode', 'javascript'}:
                    item['install_hint'] = 'bash INSTALAR.sh --repair (solo dentro de esta carpeta)'
                elif item['id'] == 'ocr':
                    item['install_hint'] = 'bash INSTALAR.sh --ocr (solo dentro de esta carpeta)'
                elif item['id'] in {'php', 'cobol'}:
                    item['install_hint'] = 'bash INSTALAR.sh --developer-tools (solo dentro de esta carpeta)'
                elif item['id'] == 'tests':
                    item['install_hint'] = 'bash INSTALAR.sh --repair. Comprueba después el diagnóstico: el aislamiento necesita namespaces permitidos por el kernel; Studio no cambia políticas ni permisos del sistema.'
                if item['id'] == 'php':
                    item['detail'] += ' El perfil de herramientas adicionales incluye PHP 8.5; contrasta con la versión de tu proyecto.'
        return {'web': {**config, 'enabled_available': True, 'search_available': search, 'read_available': True,
                        'message': 'Web se activa por tarea. Solo las consultas y las páginas solicitadas usan Internet; los adjuntos no se envían automáticamente al buscador.'},
                'tools': tools, 'installation': self.installation_report()}

    def update_integrations(self, data):
        provider = data.get('web_provider', 'ddgs')
        if provider not in {'ddgs', 'searxng'}:
            raise ValueError('Selecciona DDGS o SearXNG.')
        url = data.get('searxng_url', '')
        if not isinstance(url, str) or len(url) > 1000:
            raise ValueError('La dirección de SearXNG no es válida.')
        url = url.strip().rstrip('/')
        if url:
            parsed = urlsplit(url)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError('Usa una URL HTTP(S) de SearXNG sin credenciales, parámetros ni fragmentos.')
            try:
                parsed.port
            except ValueError:
                raise ValueError('El puerto de SearXNG no es válido.') from None
        if provider == 'searxng' and not url:
            raise ValueError('Indica la URL de tu instancia SearXNG.')
        with self.lock:
            self.config['integrations'] = {'web_provider': provider, 'searxng_url': url}
            self.save_config()
        return self.integrations()

    def _idle(self):
        self.compute.guard()
        if self.active_job and not self.jobs[self.active_job].done:
            raise ValueError('Espera a que termine la tarea o pulsa Detener.')
        if self.active_probe:
            raise ValueError('Espera a que termine la prueba del modelo.')

    def _inventory(self, project_id):
        ws = self.workspace(project_id, readonly=True)
        todo, files, warnings, total = ['.'], {}, [], 0
        limited = False
        started = time.monotonic()
        while todo:
            if len(files) >= 2000 or total >= 100 * 1024 * 1024 or time.monotonic() - started > 12:
                limited = True
                warnings.append('Revisión limitada a 2.000 archivos, 100 MiB y 12 segundos. Elige una carpeta más concreta.')
                break
            current = todo.pop()
            try:
                parts = ws.parts(current)
                with ws.directory(parts) as directory:
                    names = sorted(os.listdir(directory))
                    for name in names:
                        if not safe_component(name):
                            continue
                        rel = '/'.join(parts + (name,))
                        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            if name not in SKIP_DIRS:
                                todo.append(rel)
                        elif stat.S_ISREG(info.st_mode):
                            if len(files) >= 2000 or total + info.st_size > 100 * 1024 * 1024:
                                limited = True
                                break
                            try:
                                raw, _ = ws._read_bytes(ws.parts(rel), MAX_DOCUMENT)
                                files[rel] = {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
                                total += len(raw)
                            except (ValueError, OSError) as exc:
                                limited = True
                                warnings.append(rel + ': ' + str(exc))
            except (ValueError, OSError) as exc:
                limited = True
                warnings.append(current + ': ' + str(exc))
        if limited and not warnings:
            warnings.append('La revisión superó los límites. No se pueden confirmar eliminaciones ni crear un estado de referencia completo.')
        return {'root': str(ws.root), 'files': files, 'at': time.time(), 'limited': limited,
                'warnings': warnings[:20], 'bytes': total, 'scope': 'Archivos permitidos; excluye credenciales, enlaces y carpetas de dependencias.'}

    def _checkpoint_path(self, project_id):
        project = self.project(project_id)
        key = hashlib.sha256(project['path'].encode()).hexdigest()
        return self.state_dir / 'checkpoints' / (key + '.json')

    def checkpoint(self, project_id):
        with self.lock:
            self._idle()
            snapshot = self._inventory(project_id)
            if snapshot['limited']:
                raise ValueError('No se marcó el estado: la lectura no fue completa. ' + '; '.join(snapshot['warnings'][:3]))
            _atomic_json(self._checkpoint_path(project_id), snapshot)
            return {'ok': True, 'baseline_at': snapshot['at'], 'files': len(snapshot['files']),
                    'message': 'Estado actual registrado. Ahora puedes detectar cambios posteriores.'}

    def project_changes(self, project_id):
        path = self._checkpoint_path(project_id)
        if not path.exists():
            return {'baseline_exists': False, 'baseline_at': None, 'counts': {'created': 0, 'modified': 0, 'deleted': 0},
                    'changes': [], 'limited': False, 'warnings': [], 'message': 'Marca un estado de referencia antes de comparar.'}
        baseline = json.loads(path.read_text(encoding='utf-8'))
        now = self._inventory(project_id)
        old, current = baseline['files'], now['files']
        changes = []
        for name, data in current.items():
            if name not in old:
                changes.append({'path': name, 'status': 'created'})
            elif data['sha256'] != old[name]['sha256']:
                changes.append({'path': name, 'status': 'modified'})
        if not now['limited']:
            # Missing from the inventory may mean excluded, not absent. Confirm
            # absence through directory FDs without following replacement links.
            ws = self.workspace(project_id, readonly=True)
            deleted = []
            for name in old:
                if name in current:
                    continue
                try:
                    parts = ws.parts(name)
                    if not parts:
                        raise ValueError('Ruta de archivo inválida.')
                    with ws.directory(parts[:-1]) as directory:
                        os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    deleted.append({'path': name, 'status': 'deleted'})
                except (ValueError, OSError):
                    now['limited'] = True
                    if len(now['warnings']) < 19:
                        now['warnings'].append(name + ': no se pudo comprobar si la ruta sigue existiendo.')
                else:
                    if len(now['warnings']) < 19:
                        now['warnings'].append(name + ': la ruta existe pero quedó fuera del inventario; no se informa como eliminada.')
            if not now['limited']:
                changes += deleted
        if now['limited'] and old:
            now['warnings'].append('No se informan eliminaciones porque parte del proyecto no pudo examinarse.')
        changes.sort(key=lambda item: (item['status'], item['path'].casefold()))
        return {'baseline_exists': True, 'baseline_at': baseline['at'], 'checked_at': now['at'],
                'counts': {kind: sum(c['status'] == kind for c in changes) for kind in ('created', 'modified', 'deleted')},
                'changes': changes, 'limited': now['limited'], 'warnings': now['warnings'], 'scope': now['scope']}

    def import_project(self, data):
        encoded = data.get('data')
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_ARCHIVE_BYTES + 2) // 3):
            raise ValueError('Selecciona un ZIP de hasta 10 MiB.')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('No se pudo leer el ZIP.') from None
        if len(raw) > MAX_ARCHIVE_BYTES:
            raise ValueError('El ZIP supera 10 MiB.')
        extracted, names, total, skipped, files = [], set(), 0, [], 0
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries) > MAX_ENTRIES:
                    raise ValueError('El ZIP supera 4.000 entradas.')
                for info in entries:
                    name = info.filename
                    parts = name.rstrip('/').split('/')
                    mode = info.external_attr >> 16
                    if not name or len(parts) > MAX_PATH_DEPTH or any(len(p) > MAX_COMPONENT_CHARS for p in parts) or name.startswith(('/', '\\')) or '\\' in name or any(p in {'', '.', '..'} or ':' in p for p in parts):
                        raise ValueError('El ZIP contiene una ruta no permitida.')
                    if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
                        raise ValueError('El ZIP contiene enlaces o archivos especiales.')
                    canonical = '/'.join(parts).casefold()
                    if canonical in names:
                        raise ValueError('El ZIP contiene nombres repetidos o ambiguos.')
                    names.add(canonical)
                    if not all(safe_component(p) for p in parts) or any(p in SKIP_DIRS for p in (parts if info.is_dir() else parts[:-1])):
                        skipped.append(name)
                        continue
                    if info.flag_bits & 1:
                        raise ValueError('No se admiten ZIP cifrados.')
                    if info.is_dir():
                        extracted.append((parts, None))
                        continue
                    if info.file_size > MAX_DOCUMENT or info.file_size > max(1, info.compress_size) * MAX_RATIO:
                        raise ValueError('Un archivo del ZIP supera el tamaño o la proporción de compresión permitidos.')
                    total += info.file_size
                    files += 1
                    if total > MAX_EXPANDED_BYTES or files > MAX_FILES:
                        raise ValueError('El ZIP supera 2.000 archivos o 100 MiB descomprimidos.')
                    payload = archive.read(info)
                    if len(payload) != info.file_size:
                        raise ValueError('El ZIP está incompleto.')
                    extracted.append((parts, payload))
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise ValueError('El ZIP no es válido o usa una compresión no admitida.') from exc
        if not extracted:
            raise ValueError('El ZIP no contiene archivos ni carpetas importables.')
        # Detect a file used as another entry's parent before any writes.
        file_names = {'/'.join(parts).casefold() for parts, content in extracted if content is not None}
        for parts, _ in extracted:
            if any('/'.join(parts[:i]).casefold() in file_names for i in range(1, len(parts))):
                raise ValueError('Un archivo del ZIP se utiliza también como carpeta.')
        stem = re.sub(r'[^\w.-]+', '-', Path(str(data.get('name', 'proyecto.zip'))).stem, flags=re.UNICODE).strip('.-')[:40] or 'proyecto'
        folder = 'importado-' + stem + '-' + uuid.uuid4().hex[:8]
        with self.lock:
            self._idle()
            ws = self.workspace(data.get('project'))
            created = False
            try:
                with ws.directory(()) as root:
                    os.mkdir(folder, mode=0o700, dir_fd=root)
                    created = True
                    for parts, payload in extracted:
                        directory_parts = (folder,) + tuple(parts if payload is None else parts[:-1])
                        with ws.directory(directory_parts, create=True) as parent:
                            if payload is not None:
                                fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                                with os.fdopen(fd, 'wb') as target:
                                    target.write(payload)
                                    target.flush()
                                    os.fsync(target.fileno())
            except (ValueError, OSError) as exc:
                if created:
                    raise ValueError(f'La importación no terminó. Revisa la carpeta nueva {folder}; tus archivos anteriores no se reemplazaron. {exc}') from exc
                raise
        return {'ok': True, 'folder': folder, 'files': len(file_names), 'bytes': total, 'skipped': skipped[:30],
                'message': f'Importados {len(file_names)} archivos en {folder}.' + (f' Se omitieron {len(skipped)} entradas protegidas o de dependencias.' if skipped else '')}

    def export_conversation(self, cid):
        conv = self.get_conversation(cid)
        messages = []
        for item in conv.get('messages', []):
            if item.get('role') in {'user', 'assistant'}:
                messages.append({k: item[k] for k in ('role', 'content', 'model', 'mode', 'created_at') if k in item})
        return {'format': 'ollama-studio-conversation', 'format_version': 1, 'exported_at': time.time(),
                'conversation': {'title': conv.get('title', 'Conversación'), 'messages': messages},
                'notice': 'Copia portable del texto. No incluye adjuntos, archivos del proyecto ni comprobantes ejecutables de herramientas.'}

    def import_conversation(self, data):
        value = data.get('data')
        if not isinstance(value, dict) or value.get('format') != 'ollama-studio-conversation' or value.get('format_version') != 1:
            raise ValueError('Selecciona una conversación JSON exportada por Ollama Studio.')
        source = value.get('conversation')
        if not isinstance(source, dict) or not isinstance(source.get('messages'), list) or not 1 <= len(source['messages']) <= 200:
            raise ValueError('La conversación debe contener de 1 a 200 mensajes.')
        title = source.get('title', 'Conversación importada')
        if not isinstance(title, str):
            raise ValueError('El título no es válido.')
        messages, total = [], 0
        for item in source['messages']:
            if not isinstance(item, dict) or item.get('role') not in {'user', 'assistant'} or not isinstance(item.get('content'), str):
                raise ValueError('Solo se admiten mensajes de usuario y asistente con texto.')
            total += len(item['content'])
            if total > 500000:
                raise ValueError('La conversación supera 500.000 caracteres.')
            # Imported claims must never become verified tool receipts.
            msg = {'id': uuid.uuid4().hex, 'role': item['role'], 'content': item['content'], 'created_at': time.time(), 'imported': True}
            if item.get('mode') in {'agent', 'plan', 'chat'}:
                msg['mode'] = item['mode']
            if isinstance(item.get('model'), str):
                msg['model'] = item['model'][:200]
            messages.append(msg)
        with self.lock:
            self._idle()
            project = self.project(data.get('project'))
            cid = uuid.uuid4().hex
            conv = {'id': cid, 'title': ('Importada · ' + title)[:72], 'project_id': project['id'], 'messages': messages,
                    'created_at': time.time(), 'imported': True}
            self.save_conversation(conv)
        return {'id': cid, 'conversation_id': cid, 'title': conv['title'], 'project_id': project['id'],
                'message': 'Conversación importada como texto. Adjuntos, verificaciones y archivos de la otra instalación no se importan.'}
