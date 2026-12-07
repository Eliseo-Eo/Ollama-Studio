"""Filesystem tools for Ollama Studio. Scoped paths, atomic writes and real receipts.

Core file operations use directory descriptors and O_NOFOLLOW on Linux, so a
symlink swap cannot turn an authorized relative path into an unrelated write.
"""
from __future__ import annotations
import ast
import contextlib
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from attachments import extract_attachment
from release_activation import installation_root
from cobol_runner import MAX_SNAPSHOT as MAX_COBOL_SNAPSHOT, run_cobol
from process_limits import DEFAULT_LIMITS, TreeBudget, effective_limits, process_start, signal_identity, CLEANUP_SECONDS

MAX_FILE = 1024 * 1024
MAX_READ = 14000
MAX_DOCUMENT = 10 * 1024 * 1024
DOCUMENT_FORMATS = {'.docx', '.xlsx', '.pptx', '.odt', '.pdf'}
SKIP_DIRS = {'node_modules', 'vendor', '__pycache__', '.git', '.venv', 'venv', 'dist', 'build'}
SAFE_DOTFILES = {'.gitignore', '.gitattributes', '.editorconfig', '.env.example', '.env.sample', '.dockerignore', '.prettierrc', '.eslintrc.json'}
SAFE_DOTDIRS = {'.github', '.vscode'}
SECRET_NAMES = {'id_rsa', 'id_ed25519', 'credentials.json', 'secrets.json'}
_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_DIR = getattr(os, 'O_DIRECTORY', 0)


def schema(name, desc, properties, required=()):
    return {'type': 'function', 'function': {'name': name, 'description': desc, 'parameters': {
        'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}}}


def string(desc=''):
    return {'type': 'string', **({'description': desc} if desc else {})}


SCHEMAS = [
    schema('list_files', 'Lista los archivos y carpetas inmediatos del proyecto.', {'path': string('Ruta relativa; . es la raíz')}, ['path']),
    schema('read_file', 'Lee texto antes de modificar un archivo. Usa offset y limit para leer fragmentos que quepan en el contexto.', {'path': string(), 'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 256, 'maximum': MAX_READ}}, ['path']),
    schema('read_document', 'Lee el CONTENIDO de un documento PDF, DOCX, XLSX, PPTX, ODT o texto. Devuelve texto extraído; continúa con next_offset si falta texto.', {'path': string(), 'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 256, 'maximum': MAX_READ}}, ['path']),
    schema('sqlite_read', 'Inspecciona una base SQLite del proyecto. Sin sql resulta en el esquema. Usa una sola consulta de lectura y limita los resultados.', {'path': string(), 'sql': string('SELECT de solo lectura, opcional')}, ['path']),
    schema('find_files', 'Busca NOMBRES de archivos, sin leer su contenido. Usa read_file o read_document después para saber qué dicen.', {'query': string('Parte del nombre; no distingue mayúsculas'), 'path': string('Carpeta relativa; por defecto .')}, ['query']),
    schema('search_text', 'Busca coincidencias literales DENTRO del texto, no nombres de archivo. Cero coincidencias NO significa que el archivo esté vacío. Para resumir o explicar un archivo, usa read_file/read_document.', {'query': string(), 'path': string('Archivo o carpeta relativa; por defecto .')}, ['query']),
    schema('stat_path', 'Comprueba si existe una ruta y si es archivo o carpeta.', {'path': string()}, ['path']),
    schema('make_directory', 'Crea una carpeta real dentro del proyecto; incluye carpetas padre.', {'path': string()}, ['path']),
    schema('write_file', 'Escribe un archivo de texto completo. Si existe, primero léelo. Respalda el original y verifica los bytes escritos.', {'path': string(), 'content': string('Contenido completo UTF-8')}, ['path', 'content']),
    schema('replace_text', 'Modifica una coincidencia exacta en un archivo que hayas leído. Conserva y respalda el resto.', {'path': string(), 'old': string(), 'new': string()}, ['path', 'old', 'new']),
    schema('check_file', 'Comprueba sintaxis de Python, JSON, JS, PHP o COBOL (.cob/.cbl). COBOL usa aislamiento. No ejecuta ni prueba funcionamiento.', {'path': string(), 'source_format': {'type': 'string', 'enum': ['auto', 'free', 'fixed']}}, ['path']),
    schema('run_code', 'Compila y ejecuta COBOL .cob/.cbl en aislamiento sin red, con límites y fuentes de solo lectura. Usa expected_output para probar un caso; código 0 solo no demuestra corrección.', {'path': string(), 'source_format': {'type': 'string', 'enum': ['auto', 'free', 'fixed']}, 'stdin': {'type': 'string', 'maxLength': 16000}, 'expected_output': {'type': 'string', 'maxLength': 16000}}, ['path']),
    schema('export_document', 'Crea un documento real DOCX, PDF, XLSX, CSV, TXT o MD a partir de contenido. Usa esta herramienta para formatos binarios, nunca write_file con extensión .docx/.pdf/.xlsx. Lee antes de reemplazar un archivo existente.', {'path': string('Nombre con extensión, dentro del proyecto'), 'format': {'type': 'string', 'enum': ['txt', 'md', 'docx', 'pdf', 'xlsx', 'csv']}, 'title': string(), 'content': string('Contenido o Markdown; en XLSX y CSV también se admite tabla Markdown o CSV'), 'rows': {'type': 'array', 'items': {'type': 'array', 'items': {'type': ['string','number','boolean','null']}}}}, ['path','format','content']),
]
MOVE_SCHEMA = schema('move_file', 'Mueve o renombra un archivo que hayas leído, sin reemplazar el destino.',
                     {'path': string(), 'destination': string('Nueva ruta relativa')}, ['path', 'destination'])
TEST_SCHEMA = schema('run_test', 'Ejecuta argv en aislamiento sin red, con proyecto de solo lectura. Usa rutas /project o relativas; no instala dependencias.', {
    'path': string('Carpeta de trabajo relativa, por defecto .'), 'argv': {'type': 'array', 'minItems': 1, 'maxItems': 40, 'items': {'type': 'string'}}}, ['argv'])
READ_TOOLS = {'sqlite_read', 'list_files', 'read_file', 'read_document', 'find_files', 'search_text', 'stat_path', 'check_file', 'read_attachment', 'search_attachment'}
ATTACHMENT_SCHEMAS = [
    schema('read_attachment', 'Lee texto extraído del adjunto con este id. offset es posición en caracteres; continúa con next_offset para leer más.', {'id': string(), 'offset': {'type':'integer','minimum':0}, 'limit':{'type':'integer','minimum':256,'maximum':MAX_READ}}, ['id']),
    schema('search_attachment', 'Busca una frase literal dentro de un adjunto; devuelve fragmentos y offsets para continuar leyendo. No busca nombres.', {'id': string(), 'query': string()}, ['id','query']),
]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_component(name):
    if name in {'', '.', '..'} or '\x00' in name or '/' in name or '\\' in name:
        return False
    if name.startswith('.') and name not in SAFE_DOTFILES and name not in SAFE_DOTDIRS:
        return False
    if name.lower() in SECRET_NAMES or name.lower().endswith(('.pem', '.key', '.p12', '.pfx')):
        return False
    return not any(ord(c) < 32 for c in name)


def validate_root(path):
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ValueError('Elige una carpeta con ruta completa, por ejemplo /home/usuario/Proyectos.')
    p = p.resolve(strict=True)
    if not p.is_dir():
        raise ValueError('La ruta no es una carpeta.')
    home = Path.home().resolve()
    user_hint = os.environ.get('STUDIO_USER_HOME')
    original_home = Path(user_hint).resolve() if user_hint and Path(user_hint).is_absolute() else home
    forbidden = [Path('/'), home, original_home, Path('/home'), Path('/var'), Path('/var/www'), Path('/tmp')]
    if p in forbidden or any(p == q or q in p.parents for q in [Path('/etc'), Path('/usr'), Path('/bin'), Path('/sbin'), Path('/lib'), Path('/lib64'), Path('/proc'), Path('/sys'), Path('/dev'), Path('/boot')]):
        raise ValueError('Elige una carpeta de proyecto concreta, el Escritorio o Documentos.')
    return p


class Workspace:
    def __init__(self, root, state_dir, *, readonly=False, allow_tests=False, job_id=None, attachments=None, allow_moves=False):
        self.root = validate_root(root)
        self.state_dir = Path(state_dir).resolve()
        self.readonly = readonly
        self.allow_tests = allow_tests and not readonly
        self.allow_moves = allow_moves and not readonly
        self.job_id = job_id or uuid.uuid4().hex
        self.backup_dir = self.state_dir / 'backups' / self.job_id
        self.seen = {}
        self.lock = threading.RLock()
        self.changes = []
        self.attachments = {item['id']: item for item in (attachments or []) if item.get('id')}
        self.document_cache = {}
        self._root_identity = (self.root.stat().st_dev, self.root.stat().st_ino)

    def tools(self, mode='agent', allow_tests=False):
        if mode == 'chat':
            return []
        items = [s for s in SCHEMAS if mode != 'plan' or s['function']['name'] in READ_TOOLS]
        if self.attachments:
            items += ATTACHMENT_SCHEMAS
        if mode == 'agent' and self.allow_moves:
            items.append(MOVE_SCHEMA)
        if mode == 'agent' and allow_tests and self.allow_tests:
            items += [TEST_SCHEMA]
        return items

    def parts(self, name):
        if not isinstance(name, str) or len(name) > 4096 or '\x00' in name:
            raise ValueError('Ruta inválida.')
        if name in {'', '.'}:
            return ()
        p = Path(name)
        # Absolute paths returned by small models are accepted ONLY inside root.
        if p.is_absolute():
            try:
                p = p.relative_to(self.root)
            except ValueError:
                raise ValueError(f'La ruta está fuera del proyecto {self.root}. Elige otra carpeta en la interfaz si necesitas trabajar allí.') from None
        parts = p.parts
        if len(parts) > 32 or any(not safe_component(x) for x in parts):
            raise ValueError('Ruta no permitida: evita .., archivos de credenciales y directorios ocultos.')
        return parts

    @contextlib.contextmanager
    def directory(self, parts=(), create=False):
        fd = os.open(self.root, os.O_RDONLY | _DIR | _NOFOLLOW)
        try:
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) != self._root_identity:
                raise ValueError('La carpeta del proyecto cambió. Vuelve a seleccionarla.')
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, 0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                nxt = os.open(part, os.O_RDONLY | _DIR | _NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = nxt
            yield fd
        except (NotADirectoryError, OSError) as exc:
            if isinstance(exc, PermissionError):
                raise PermissionError('No tienes permisos para esta carpeta. Elige una carpeta propia; no ejecutes Studio con sudo.') from exc
            if getattr(exc, 'errno', None) in {20, 40}:
                raise ValueError('No se permiten enlaces simbólicos ni rutas que no sean carpetas.') from exc
            raise
        finally:
            os.close(fd)

    def _read_bytes(self, parts, max_bytes=MAX_FILE):
        if not parts:
            raise ValueError('Selecciona un archivo, no la carpeta del proyecto.')
        with self.directory(parts[:-1]) as parent:
            fd = os.open(parts[-1], os.O_RDONLY | _NOFOLLOW | getattr(os, 'O_NONBLOCK', 0), dir_fd=parent)
            with os.fdopen(fd, 'rb') as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise ValueError('Solo se admiten archivos normales, sin enlaces.')
                if st.st_size > max_bytes:
                    raise ValueError(f'El archivo supera {max_bytes // 1024 // 1024} MiB; divídelo antes de procesarlo.')
                data = f.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError('El archivo creció durante la lectura.')
                return data, st

    @staticmethod
    def _decode(data):
        if data.startswith((b'\xff\xfe', b'\xfe\xff')):
            try:
                return data.decode('utf-16')
            except UnicodeDecodeError:
                raise ValueError('El texto UTF-16 está incompleto.') from None
        if b'\x00' in data:
            raise ValueError('Este archivo es binario. Adjunta un documento compatible para analizarlo.')
        try:
            return data.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValueError('El archivo no está en UTF-8. Conviértelo antes de editarlo.') from None

    def read_full(self, path):
        if Path(path).suffix.lower() in DOCUMENT_FORMATS:
            return self.read_document_full(path)
        parts = self.parts(path)
        data, _ = self._read_bytes(parts)
        text = self._decode(data)
        sha = digest(data)
        self.seen['/'.join(parts)] = sha
        return {'path': '/'.join(parts), 'kind': 'text', 'editable': True, 'content': text, 'sha256': sha, 'size': len(data), 'chars': len(text), 'format': Path(path).suffix.lstrip('.')}

    def read_document_full(self, path):
        parts = self.parts(path)
        data, _ = self._read_bytes(parts, MAX_DOCUMENT)
        sha = digest(data)
        rel = '/'.join(parts)
        self.seen[rel] = sha
        cached = self.document_cache.get(rel)
        if not cached or cached['sha256'] != sha:
            extracted = extract_attachment(parts[-1], data)
            if extracted['kind'] == 'image':
                raise ValueError('Este archivo es una imagen. Adjunta la imagen y elige un modelo con visión.')
            cached = {'path': rel, 'kind': 'document', 'editable': False, 'content': extracted['text'], 'sha256': sha, 'size': len(data), 'chars': extracted.get('chars', len(extracted['text'])), 'format': Path(path).suffix.lstrip('.'), 'extraction': extracted.get('extraction', 'local'),
                      **{key: extracted[key] for key in ('coverage', 'warnings', 'text_complete') if key in extracted}}
            self.document_cache[rel] = cached
        return dict(cached)

    @staticmethod
    def excerpt(text, args):
        offset, limit = args.get('offset', 0), args.get('limit', MAX_READ)
        if type(offset) is not int or offset < 0:
            raise ValueError('offset debe ser un entero no negativo.')
        if type(limit) is not int or not 256 <= limit <= MAX_READ:
            raise ValueError(f'limit debe ser un entero entre 256 y {MAX_READ}.')
        end = min(len(text), offset + limit)
        return {'text': text[offset:end], 'offset': offset, 'chars': len(text), 'next_offset': end if end < len(text) else None, 'complete': offset == 0 and end == len(text), 'start_line': text[:offset].count('\n') + 1}

    def _write(self, path, content, expected_sha256=None, require_seen=True):
        if self.readonly:
            raise ValueError('El modo Analizar no permite modificar archivos.')
        if not isinstance(content, str):
            raise ValueError('El contenido debe ser texto.')
        data = content.encode('utf-8')
        if len(data) > MAX_FILE or '\x00' in content:
            raise ValueError('El archivo debe ser texto UTF-8 de hasta 1 MiB.')
        if Path(path).suffix.lower() in DOCUMENT_FORMATS:
            raise ValueError('Usa export_document para generar un documento real de este formato.')
        return self._write_data(path, data, expected_sha256, require_seen, binary=False)

    def _write_data(self, path, data, expected_sha256=None, require_seen=True, *, binary=False):
        if self.readonly:
            raise ValueError('El modo Analizar no permite modificar archivos.')
        if not isinstance(data, bytes) or len(data) > MAX_DOCUMENT:
            raise ValueError('El archivo generado supera el límite de 10 MiB.')
        content = self._decode(data) if not binary else ''
        read_limit = MAX_DOCUMENT if binary else MAX_FILE
        parts = self.parts(path)
        if not parts:
            raise ValueError('Falta el nombre del archivo.')
        rel = '/'.join(parts)
        if len(self.changes) >= 100:
            raise ValueError('Se alcanzó el límite de 100 cambios de esta tarea.')
        with self.lock, self.directory(parts[:-1], create=True) as parent:
            old = None
            old_stat = None
            try:
                old, old_stat = self._read_bytes(parts, read_limit)
            except FileNotFoundError:
                pass
            if old is not None:
                if not binary:
                    self._decode(old)
                current_hash = digest(old)
                expected = expected_sha256 if expected_sha256 is not None else self.seen.get(rel)
                if require_seen and not expected:
                    raise ValueError('Antes de sobrescribir un archivo existente debes leerlo con read_file o read_document.')
                if expected is not None and expected != current_hash:
                    raise ValueError('El archivo cambió desde la última lectura. Léelo otra vez para conservar los cambios nuevos.')
                if old == data:
                    return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'sha256': current_hash, 'message': 'El archivo ya tiene ese contenido.'}
            elif expected_sha256:
                raise ValueError('El archivo fue eliminado o movido después de leerlo.')
            backup = None
            if old is not None:
                backup = self.backup_dir / (uuid.uuid4().hex + '.bak')
                backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with open(backup, 'xb') as bf:
                    bf.write(old)
                os.chmod(backup, 0o600)
            tempname = '.studio-' + uuid.uuid4().hex
            fd = os.open(tempname, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                    os.fchmod(f.fileno(), stat.S_IMODE(old_stat.st_mode) if old_stat else 0o644)
                # Re-check immediately before replacement. Directory FDs prevent symlink escapes.
                if old is not None:
                    latest, _ = self._read_bytes(parts, read_limit)
                    if digest(latest) != digest(old):
                        raise ValueError('Otro programa modificó el archivo. No se sobrescribió.')
                    os.replace(tempname, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
                else:
                    # Atomic create-without-overwrite if another writer created the name meanwhile.
                    os.link(tempname, parts[-1], src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                    os.unlink(tempname, dir_fd=parent)
            finally:
                try:
                    os.unlink(tempname, dir_fd=parent)
                except FileNotFoundError:
                    pass
            verified, _ = self._read_bytes(parts, read_limit)
            if verified != data:
                raise ValueError('La lectura posterior no coincide: otro proceso puede estar editando el archivo.')
            sha = digest(data)
            self.seen[rel] = sha
            old_text = self._decode(old) if old is not None and not binary else ''
            diff = ''.join(difflib.unified_diff(old_text.splitlines(keepends=True), content.splitlines(keepends=True), fromfile=('a/' + rel) if old is not None else '/dev/null', tofile='b/' + rel))
            result = {'ok': True, 'verified': True, 'changed': True, 'change_id': uuid.uuid4().hex, 'kind': 'document' if binary else 'file', 'tool': 'export_document' if binary else 'write_file', 'path': rel, 'absolute_path': str(self.root / rel), 'sha256': sha, 'before_sha256': digest(old) if old is not None else None, 'existed': old is not None, 'bytes': len(data), 'backup': str(backup) if backup else None, 'diff': diff[:24000], 'diff_truncated': len(diff) > 24000, 'message': 'Archivo actualizado y verificado.' if old is not None else 'Archivo creado y verificado.'}
            self.changes.append(result)
            self._log_change(result)
            return result

    def _log_change(self, result):
        log = self.state_dir / 'changes.jsonl'
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        item = {**result, 'root': str(self.root), 'job_id': self.job_id, 'at': time.time()}
        with open(log, 'a', encoding='utf-8') as f:
            f.write(json.dumps(item, ensure_ascii=False) + '\n')

    def restore(self, change_id):
        if self.readonly:
            raise ValueError('Este proyecto está en modo de solo lectura.')
        if not isinstance(change_id, str) or not re.fullmatch(r'[a-f0-9]{32}', change_id):
            raise ValueError('El cambio no tiene un respaldo restaurable de esta versión.')
        found = None
        log = self.state_dir / 'changes.jsonl'
        if log.exists():
            with log.open(encoding='utf-8') as f:
                for line in f:
                    item = json.loads(line)
                    if item.get('change_id') == change_id and item.get('root') == str(self.root):
                        found = item
        if not found or not found.get('backup'):
            raise ValueError('Este cambio no reemplazó un archivo existente. No hay una versión anterior que restaurar.')
        backup = Path(found['backup'])
        backup_root = (self.state_dir / 'backups').resolve()
        if backup.is_symlink() or backup_root not in backup.resolve().parents:
            raise ValueError('El respaldo no pertenece a este programa.')
        raw = backup.read_bytes()
        if digest(raw) != found.get('before_sha256'):
            raise ValueError('El respaldo no coincide con el original registrado.')
        if found.get('tool') == 'move_file':
            from project_operations import manage_file
            result = manage_file(self, 'move', found['destination'], found['before_sha256'], found['path'])
        elif found.get('tool') == 'trash_file':
            result = self._write_data(found['path'], raw, expected_sha256=None,
                                      require_seen=True, binary=True)
        else:
            result = self._write_data(found['path'], raw, expected_sha256=found['sha256'], binary=found.get('kind') == 'document')
        result['restored_from'] = change_id
        result['message'] = 'Versión anterior restaurada; se conservó también un respaldo de la versión reemplazada.'
        return result

    def execute(self, name, args, stop=None):
        if stop is not None and stop.is_set():
            raise InterruptedError('Tarea detenida antes de ejecutar la herramienta.')
        if not isinstance(args, dict):
            raise ValueError('Los argumentos de la herramienta deben ser un objeto JSON.')
        allowed = {x['function']['name']: x['function']['parameters'] for x in self.tools('plan' if self.readonly else 'agent', self.allow_tests)}
        if name not in allowed:
            raise ValueError('Esta herramienta no está disponible en el modo actual.')
        spec = allowed[name]
        missing = [k for k in spec.get('required', []) if k not in args]
        if missing or any(k not in spec['properties'] for k in args):
            raise ValueError('Argumentos incorrectos para ' + name + (': faltan ' + ', '.join(missing) if missing else '.'))
        parts = self.parts(args.get('path', '.'))
        rel = '/'.join(parts) or '.'
        if name == 'move_file':
            from project_operations import manage_file
            if rel not in self.seen:
                raise ValueError('Lee el archivo antes de moverlo.')
            return manage_file(self, 'move', rel, self.seen[rel], args.get('destination'))
        if name == 'sqlite_read':
            from project_operations import sqlite_read
            return sqlite_read(self, rel, args.get('sql'), stop=stop)
        if name == 'list_files':
            with self.directory(parts) as fd:
                entries = []
                for n in os.listdir(fd):
                    if not safe_component(n):
                        continue
                    st = os.stat(n, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISLNK(st.st_mode) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                        continue
                    entries.append({'name': n, 'path': '/'.join(parts + (n,)), 'type': 'directory' if stat.S_ISDIR(st.st_mode) else 'file', 'size': st.st_size})
                entries.sort(key=lambda e: (e['type'] != 'directory', e['name'].casefold()))
            return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'entries': entries[:400], 'limited': len(entries) > 400, 'message': f'{min(len(entries),400)} elementos.'}
        if name == 'stat_path':
            try:
                if not parts:
                    st = self.root.stat()
                else:
                    with self.directory(parts[:-1]) as fd:
                        st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    raise ValueError('No se permiten enlaces simbólicos.')
                return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'exists': True, 'type': 'directory' if stat.S_ISDIR(st.st_mode) else 'file', 'bytes': st.st_size, 'message': 'La ruta existe.'}
            except FileNotFoundError:
                return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'exists': False, 'message': 'La ruta no existe.'}
        if name in {'read_file', 'read_document'}:
            item = self.read_document_full(rel) if name == 'read_document' else self.read_full(rel)
            return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'kind': item['kind'], 'sha256': item['sha256'], **self.excerpt(item['content'], args),
                    **{key: item[key] for key in ('coverage', 'warnings', 'text_complete') if key in item}, 'message': 'Contenido leído del archivo.'}
        if name in {'read_attachment', 'search_attachment'}:
            attachment = self.attachments.get(args['id'])
            if not attachment:
                raise ValueError('Adjunto no disponible en esta tarea. Usa uno de los ids del catálogo de adjuntos.')
            text = attachment.get('text')
            if not isinstance(text, str):
                raise ValueError('Este adjunto es una imagen, no texto extraído. Usa un modelo con visión.')
            base = {'ok': True, 'verified': True, 'changed': False, 'id': attachment['id'], 'name': attachment['name'], 'source': 'attachment', 'path': attachment['name'],
                    **{key: attachment[key] for key in ('coverage', 'warnings', 'text_complete') if key in attachment}}
            if name == 'read_attachment':
                return {**base, **self.excerpt(text, args), 'message': 'Texto del adjunto leído.'}
            query = args['query']
            if not isinstance(query, str) or not 1 <= len(query) <= 500:
                raise ValueError('La búsqueda debe tener de 1 a 500 caracteres.')
            matches, position = [], 0
            while len(matches) < 40:
                at = text.find(query, position)
                if at < 0:
                    break
                start, end = max(0, at - 250), min(len(text), at + len(query) + 500)
                matches.append({'offset': start, 'match_offset': at, 'text': text[start:end], 'next_offset': end if end < len(text) else None})
                position = at + len(query)
            return {**base, 'matches': matches, 'chars': len(text), 'limited': len(matches) == 40, 'message': f'{len(matches)} coincidencias literales. Lee el texto para conocer su contenido completo.'}
        if name == 'make_directory':
            if self.readonly:
                raise ValueError('El modo Analizar no permite crear carpetas.')
            if not parts:
                return {'ok': True, 'verified': True, 'changed': False, 'path': '.', 'message': 'La carpeta del proyecto ya existe.'}
            before = self.execute('stat_path', {'path': rel}).get('exists')
            with self.directory(parts, create=True):
                pass
            result = {'ok': True, 'verified': True, 'changed': not before, 'change_id': uuid.uuid4().hex, 'tool': 'make_directory', 'kind': 'directory', 'path': rel, 'absolute_path': str(self.root / rel), 'message': 'La carpeta ya existía.' if before else 'Carpeta creada y verificada.'}
            if not before:
                self.changes.append(result)
                self._log_change(result)
            return result
        if name == 'write_file':
            return self._write(rel, args['content'])
        if name == 'export_document':
            from document_exports import render_document
            result = render_document(args['format'], title=args.get('title', ''), content=args['content'], rows=args.get('rows'))
            if Path(rel).suffix.lower() != result['extension']:
                raise ValueError('El nombre del archivo debe terminar en ' + result['extension'])
            saved = self._write_data(rel, result['data'], binary=args['format'] not in {'txt','md','csv'})
            saved.update({'format': args['format'], 'mime_type': result['mime_type'], 'warnings': result.get('warnings', [])})
            return saved
        if name == 'replace_text':
            if rel not in self.seen:
                raise ValueError('Lee el archivo con read_file antes de modificarlo.')
            expected = self.seen[rel]
            data, _ = self._read_bytes(parts)
            if digest(data) != expected:
                raise ValueError('El archivo cambió; vuelve a leerlo antes de editarlo.')
            old, new = args['old'], args['new']
            if not isinstance(old, str) or not isinstance(new, str) or not old:
                raise ValueError('old y new deben ser texto y old no puede estar vacío.')
            content = self._decode(data)
            if content.count(old) != 1:
                raise ValueError('El texto old debe coincidir exactamente una vez. Lee y usa un fragmento más específico.')
            return self._write(rel, content.replace(old, new, 1), expected_sha256=expected)
        if name == 'find_files':
            query = args['query']
            if not isinstance(query, str) or not 1 <= len(query) <= 200:
                raise ValueError('Escribe una parte del nombre de archivo (1 a 200 caracteres).')
            matches, scanned, todo = [], 0, [rel]
            while todo and scanned < 2000 and len(matches) < 80:
                if stop is not None and stop.is_set():
                    raise InterruptedError('Búsqueda detenida.')
                for entry in self.execute('list_files', {'path': todo.pop()})['entries']:
                    scanned += 1
                    if query.casefold() in entry['name'].casefold():
                        matches.append(entry)
                        if len(matches) >= 80:
                            break
                    if entry['type'] == 'directory' and entry['name'] not in SKIP_DIRS:
                        todo.append(entry['path'])
                    if scanned >= 2000:
                        break
            return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'matches': matches, 'limited': bool(todo) or len(matches) >= 80, 'message': f'{len(matches)} nombres encontrados. El contenido aún no se ha leído.'}
        if name == 'search_text':
            query = args['query']
            if not isinstance(query, str) or not query or len(query) > 500:
                raise ValueError('La búsqueda debe tener de 1 a 500 caracteres.')
            matches, scanned = [], 0
            target = self.execute('stat_path', {'path': rel})
            if not target['exists']:
                raise ValueError('La ruta no existe. Usa list_files o find_files para obtener su nombre exacto.')
            todo = [rel]
            while todo and scanned < 1200 and len(matches) < 80:
                if stop is not None and stop.is_set():
                    raise InterruptedError('Búsqueda detenida.')
                current = todo.pop()
                is_file = current == rel and target.get('type') == 'file'
                entries = [{'path': rel, 'name': Path(rel).name, 'size': target.get('bytes', 0), 'type': 'file'}] if is_file else self.execute('list_files', {'path': current})['entries']
                for item in entries:
                    if scanned >= 1200 or len(matches) >= 80:
                        break
                    if item['type'] == 'directory':
                        if item['name'] not in SKIP_DIRS:
                            todo.append(item['path'])
                        continue
                    scanned += 1
                    if item['size'] > MAX_DOCUMENT:
                        continue
                    try:
                        if Path(item['path']).suffix.lower() in DOCUMENT_FORMATS:
                            text = self.read_document_full(item['path'])['content']
                        elif item['size'] <= MAX_FILE:
                            text = self._decode(self._read_bytes(self.parts(item['path']))[0])
                        else:
                            continue
                    except (OSError, ValueError):
                        continue
                    for n, line in enumerate(text.splitlines(), 1):
                        if query in line:
                            matches.append({'path': item['path'], 'line': n, 'text': line[:700]})
                            if len(matches) >= 80:
                                break
            return {'ok': True, 'verified': True, 'changed': False, 'path': rel, 'matches': matches, 'scanned': scanned, 'limited': bool(todo) or len(matches) >= 80 or scanned >= 1200, 'message': f'{len(matches)} coincidencias literales. Para saber qué dice un archivo, léelo con read_file o read_document.'}
        if name == 'check_file':
            return self._check_file(rel, stop, source_format=args.get('source_format', 'auto'))
        if name == 'run_code':
            if self.readonly:
                raise ValueError('La ejecución de programas solo está disponible en modo Trabajar.')
            return self._cobol_check(rel, stop=stop, source_format=args.get('source_format', 'auto'),
                                     stdin=args.get('stdin', ''), expected_output=args.get('expected_output'))
        if name == 'run_test':
            return self._run_test(rel, args['argv'], stop)
        raise ValueError('Herramienta desconocida.')

    def _check_file(self, path, stop, source_format='auto'):
        if Path(path).suffix.lower() in {'.cob', '.cbl'}:
            return self._cobol_check(path, stop=stop, syntax_only=True, source_format=source_format)
        item = self.read_full(path)
        ext = Path(path).suffix.lower()
        try:
            if ext == '.py':
                ast.parse(item['content'], filename=path)
                output = 'Sintaxis Python válida (el programa no se ejecutó).'
            elif ext == '.json':
                json.loads(item['content'])
                output = 'JSON válido.'
            elif ext in {'.js', '.mjs', '.cjs', '.php'}:
                name = 'php' if ext == '.php' else 'node'
                executable = shutil.which(name)
                if not executable:
                    raise ValueError(f'No se encontró {name} en este equipo. El archivo se guardó, pero falta comprobar su sintaxis.')
                # Check a copy to avoid config/hooks or races in the project.
                with tempfile.TemporaryDirectory(prefix='studio-check-') as temp:
                    copy = Path(temp) / ('source' + ext)
                    copy.write_text(item['content'], encoding='utf-8')
                    cmd = [executable, '-n', '-l', str(copy)] if name == 'php' else [executable, '--check', str(copy)]
                    result = bounded_process(cmd, temp, stop=stop, timeout=15)
                    if result['exit_code'] != 0:
                        return {'ok': False, 'verified': False, 'changed': False, 'path': path, 'source_sha256': item['sha256'], 'output': result['output'], 'message': 'Se detectaron errores de sintaxis.'}
                    output = result['output'] or 'Sintaxis JavaScript válida (el programa no se ejecutó).'
            else:
                raise ValueError('Sintaxis automática disponible para .py, .json, .js, .mjs, .cjs, .php, .cob y .cbl. HTML/CSS requieren revisión visual.')
        except (SyntaxError, json.JSONDecodeError) as exc:
            return {'ok': False, 'verified': False, 'changed': False, 'path': path, 'source_sha256': item['sha256'], 'output': str(exc), 'message': 'Se detectaron errores de sintaxis.'}
        return {'ok': True, 'verified': True, 'changed': False, 'path': path, 'source_sha256': item['sha256'], 'output': output, 'message': 'Sintaxis comprobada.'}

    def _cobol_check(self, path, *, stop=None, syntax_only=False, source_format='auto', stdin='', expected_output=None):
        if Path(path).suffix.lower() not in {'.cob', '.cbl'}:
            raise ValueError('La prueba interna admite programas de consola COBOL .cob o .cbl.')
        item = self.read_full(path)
        snapshots = {}
        total = len(item['content'].encode('utf-8'))
        # COPY has the same project boundary as ordinary reads. Copybooks are
        # copied with dirfd + O_NOFOLLOW; the real project is never mounted.
        pending = [()]
        visited = 0
        while pending:
            if stop is not None and stop.is_set():
                raise InterruptedError('Prueba detenida antes de preparar las fuentes.')
            parts = pending.pop()
            with self.directory(parts) as directory:
                for name in os.listdir(directory):
                    visited += 1
                    if visited > 3000:
                        raise ValueError('El proyecto tiene demasiadas entradas para recoger COPY de forma segura. Prueba en una carpeta COBOL más pequeña.')
                    if not safe_component(name) or name in SKIP_DIRS:
                        continue
                    metadata = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    target = parts + (name,)
                    if stat.S_ISDIR(metadata.st_mode):
                        if len(target) < 32:
                            pending.append(target)
                    elif stat.S_ISREG(metadata.st_mode) and Path(name).suffix.lower() in {'.cpy', '.copy'}:
                        raw, _ = self._read_bytes(target)
                        self._decode(raw)  # Reject binary/invalid text copybooks.
                        total += len(raw)
                        if len(snapshots) >= 200 or total > MAX_COBOL_SNAPSHOT:
                            raise ValueError('Las fuentes y COPY superan el límite de la prueba interna (200 COPY / 4 MiB).')
                        snapshots['/'.join(target)] = raw
        return run_cobol(path=path, content=item['content'], snapshots=snapshots, source_format_request=source_format,
                         stdin=stdin, expected_output=expected_output, syntax_only=syntax_only, stop=stop)

    def _run_test(self, path, argv, stop):
        if not self.allow_tests or self.readonly:
            raise ValueError('Las pruebas de ejecución no están habilitadas.')
        exe = shutil.which('bwrap')
        if not exe:
            raise ValueError('No está instalado bubblewrap; siguen disponibles la edición y comprobación de sintaxis.')
        if not isinstance(argv, list) or not 1 <= len(argv) <= 40 or any(not isinstance(x, str) or len(x) > 4096 or '\x00' in x for x in argv):
            raise ValueError('argv debe ser una lista de argumentos de texto.')
        parts = self.parts(path)
        with self.directory(parts):
            pass
        cmd = sandbox_prefix(exe) + ['--ro-bind', str(self.root), '/project', '--chdir', str(Path('/project').joinpath(*parts)), '--'] + argv
        result = bounded_process(cmd, str(self.root), stop=stop, timeout=30, limits=DEFAULT_LIMITS)
        ok = result['exit_code'] == 0
        return {'ok': ok, 'verified': ok, 'changed': False, 'path': path, 'message': 'Prueba terminada sin errores.' if ok else 'La prueba falló; revisa su salida.', **result}


def sandbox_prefix(exe):
    cmd = [exe, '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL', '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/tmp', '--setenv', 'PYTHONDONTWRITEBYTECODE', '1', '--ro-bind', '/usr', '/usr']
    for path in ['/bin', '/lib', '/lib64', '/sbin']:
        if Path(path).exists():
            cmd += ['--ro-bind', path, path]
    portable = os.environ.get('STUDIO_PORTABLE_ROOT')
    if portable and Path(portable).resolve() == installation_root(Path(__file__).resolve().parent):
        runtime = Path(portable) / '.portable/env'
        if runtime.is_dir() and not runtime.is_symlink():
            cmd += ['--ro-bind', str(runtime), str(runtime), '--setenv', 'PATH',
                    str(runtime / 'bin') + ':/usr/bin:/bin']
    return cmd + ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--dir', '/project']


def bounded_process(cmd, cwd, *, stop=None, timeout=30, limits=None):
    if stop is not None and stop.is_set():
        raise InterruptedError('Prueba detenida por el usuario.')
    limits = effective_limits(limits)
    env = {'PATH': os.defpath, 'HOME': str(Path.home()), 'LANG': 'C.UTF-8'}
    portable = os.environ.get('STUDIO_PORTABLE_ROOT')
    if portable and Path(portable).resolve() == installation_root(Path(__file__).resolve().parent):
        base = Path(portable) / '.portable'
        env.update({'HOME': str(base / 'home'), 'TMPDIR': str(base / 'tmp'),
                    'XDG_CACHE_HOME': str(base / 'cache'), 'XDG_CONFIG_HOME': str(base / 'config'),
                    'PATH': str(base / 'env/bin') + os.pathsep + os.defpath})
    # A dedicated subreaper owns descendants even if the command exits quickly
    # and its children create new sessions. This also supervises syntax tools
    # whose callers do not request the optional execution resource limits.
    env['STUDIO_LIMIT_PARENT_PID'] = str(os.getpid())
    cmd = [sys.executable, '-I', '-B', str(Path(__file__).with_name('process_limits.py')),
           json.dumps(limits, separators=(',', ':'))] + list(cmd)
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    identity = process_start(proc.pid)
    budget = None
    selector = selectors.DefaultSelector()
    collected = bytearray()
    started = time.monotonic()
    reason = None
    try:
        budget = TreeBudget(proc.pid, limits) if limits else None
        selector.register(proc.stdout, selectors.EVENT_READ)
        while selector.get_map() or proc.poll() is None:
            if stop is not None and stop.is_set():
                reason = 'Prueba detenida por el usuario.'
                break
            if time.monotonic() - started > timeout:
                reason = f'Prueba detenida al superar {timeout} segundos.'
                break
            if budget:
                reason = budget.observe()
                if reason:
                    break
            for key, _ in selector.select(0.1):
                chunk = os.read(key.fileobj.fileno(), 4096)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                collected.extend(chunk)
                if len(collected) > 65536:
                    reason = 'Prueba detenida: salida demasiado grande (64 KiB).'
                    break
            if reason:
                break
        if reason:
            raise InterruptedError(reason) if stop is not None and stop.is_set() else ValueError(reason)
        code = proc.wait(timeout=2)
        return {'exit_code': code, 'output': collected.decode('utf-8', 'replace'),
                'supervision': 'linux_subreaper',
                **({'limits': limits, 'peak_resident_bytes': budget.peak_rss,
                    'peak_processes': budget.peak_processes,
                    'resource_limits_scope': 'inherited_per_process_and_sampled_tree'} if budget else {})}
    finally:
        selector.close()
        # First let the subreaper stop and reap adopted descendants. SIGKILLing
        # it first would destroy the owner we need for safe orphan cleanup.
        if proc.poll() is None:
            signal_identity(proc.pid, identity, signal.SIGTERM)
            deadline = time.monotonic() + CLEANUP_SECONDS + .5
            os.set_blocking(proc.stdout.fileno(), False)
            while proc.poll() is None and time.monotonic() < deadline:
                # Keep its output pipe drained while cleanup reports errors;
                # no additional user output is retained after a stop reason.
                with contextlib.suppress(OSError):
                    os.read(proc.stdout.fileno(), 65536)
                time.sleep(.01)
        if budget:
            budget.terminate()
        if proc.poll() is None and process_start(proc.pid) == identity:
            # This live, unreaped session leader still owns this group ID.
            # Never signal a possibly reused numeric group after reaping it.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=3)
        proc.stdout.close()
