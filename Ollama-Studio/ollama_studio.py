#!/usr/bin/env python3
"""Ollama Studio — a loopback-only workspace agent, Python 3.10+.

Run this edition through: bash INICIAR.sh
No web frameworks, CDN, hosted model or account is required.
"""
from __future__ import annotations
import argparse
import base64
import binascii
import concurrent.futures
import io
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from urllib.parse import parse_qs, quote, urlsplit
import uuid
import webbrowser
import zipfile

from attachments import extract_attachment
from ollama_client import OllamaClient, OllamaError
from workspace_tools import Workspace, validate_root, safe_component, sandbox_prefix, bounded_process, MAX_DOCUMENT, DOCUMENT_FORMATS, SKIP_DIRS
from model_advisor import advise_models, equipment_profile
from studio_features import StudioFeatures
from desktop_features import DesktopFeatures
from hardware_monitor import HardwareMonitor
from studio_history import ConversationIndex
from generation_metrics import GenerationMetrics
from compute_activities import ComputeActivities
from benchmarks import Benchmarks
from performance_sampling import ResourceWindow
from engine_control import ComputeChannel
from research_routing import infer_news_research, is_greeting
from web_tools import WebTools
from release_activation import installation_root, release_label
from portable_features import ModelDownloads, portable_info
from portable_migration import migrate_portable_state
from studio_preferences import advanced_generation, validate_preferences
from local_session import HEADER, LOGIN_MESSAGE, LOGIN_PATH, REVOKE_PATH, SessionStore, local_origin, read_login_code, request_length

ROOT = Path(__file__).resolve().parent
INSTALL_ROOT = installation_root(ROOT)
VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
WEB = ROOT / 'web'
DEFAULTS = {'model': '', 'mode': 'agent', 'temperature': 0.2, 'num_ctx': 4096, 'num_predict': 2048, 'think': 'off', 'protocol': 'auto', 'max_steps': 24, 'allow_tests': False}
ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,80}$')
MAX_BODY = 15 * 1024 * 1024


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix='.studio-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def user_home():
    """Read-only chooser hint; runtime HOME remains inside the portable folder."""
    hint = os.environ.get('STUDIO_USER_HOME', '')
    if os.environ.get('STUDIO_PORTABLE_ROOT') == str(INSTALL_ROOT) and hint:
        candidate = Path(hint)
        if candidate.is_absolute() and candidate.is_dir():
            return candidate.resolve()
    return Path.home()


def folder_hint(kind, fallback):
    home = user_home()
    if home == Path.home() and shutil.which('xdg-user-dir'):
        try:
            value = subprocess.check_output(['xdg-user-dir', kind], text=True, timeout=3).strip()
            p = Path(value)
            if p.is_absolute() and p.is_dir() and p.resolve() != Path.home().resolve():
                return str(p)
        except (subprocess.SubprocessError, OSError):
            pass
    for name in fallback:
        p = home / name
        if p.is_dir():
            return str(p)
    return str(home)


class Job:
    def __init__(self, job_id, conversation_id, request_id, journal_dir=None):
        self.id, self.conversation_id, self.request_id = job_id, conversation_id, request_id
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.events = []
        self.result = None
        self.done = False
        self.started = time.time()
        self.started_monotonic = time.monotonic()
        self.first_output_ms = None
        self.first_text_ms = None
        self.first_thinking_ms = None
        self.journal_dir = Path(journal_dir) if journal_dir else None
        self.mode = 'agent'
        self.model = ''
        self.web_enabled = None
        self.resume_request = None
        self.research_checkpoint = None

    def persist(self):
        if self.journal_dir:
            atomic_json(self.journal_dir / (self.id + '.json'), {'id': self.id, 'conversation_id': self.conversation_id, 'request_id': self.request_id,
                        'events': self.events[-600:], 'result': self.result, 'done': self.done, 'started': self.started, 'mode': self.mode, 'model': self.model, 'web_enabled': self.web_enabled, 'resume_request': self.resume_request,
                        'research_checkpoint': self.research_checkpoint})

    def emit(self, event):
        with self.lock:
            event_type = event.get('type')
            if event_type in {'delta', 'thinking'} and event.get('text'):
                elapsed = round((time.monotonic() - self.started_monotonic) * 1000, 1)
                if self.first_output_ms is None:
                    self.first_output_ms = elapsed
                if event_type == 'delta' and self.first_text_ms is None:
                    self.first_text_ms = elapsed
                if event_type == 'thinking' and self.first_thinking_ms is None:
                    self.first_thinking_ms = elapsed
            if event_type == 'metrics':
                event = {**event, **self.timing()}
            self.events.append({**event, 'seq': len(self.events) + 1,
                                'offset_ms': round((time.monotonic() - self.started_monotonic)*1000, 1)})
            if event.get('type') in {'action', 'done', 'warning', 'status'}:
                self.persist()

    def timing(self):
        return {'elapsed_seconds': round(time.monotonic() - self.started_monotonic, 2),
                'first_output_ms': self.first_output_ms, 'first_text_ms': self.first_text_ms,
                'first_thinking_ms': self.first_thinking_ms}

    def stage_timing(self):
        active, tool_durations = {}, []
        for event in self.events:
            if event.get('type') != 'action' or 'offset_ms' not in event:
                continue
            key = event.get('id')
            if event.get('status') == 'running' and key:
                active.setdefault(key, event['offset_ms'])
            elif key in active:
                tool_durations.append((active.pop(key), event['offset_ms']))
        phases = [event for event in self.events if event.get('type') == 'status' and 'offset_ms' in event]
        def duration(phase):
            return round(sum(b['offset_ms']-a['offset_ms'] for a,b in zip(phases, phases[1:]) if a.get('phase') == phase), 1) if any(row.get('phase') == phase for row in phases) else None
        elapsed = 0
        end = 0
        for start, stop in sorted(tool_durations):
            elapsed += max(0, stop - max(end, start))
            end = max(end, stop)
        return {'tool_observed_ms': round(elapsed, 1) if tool_durations else None,
                'research_observed_ms': duration('researching'), 'verification_observed_ms': duration('verifying')}

    def snapshot(self, after=0):
        with self.lock:
            start = max(0, after)
            caught_up = start + 600 >= len(self.events)
            return {'job_id': self.id, 'conversation_id': self.conversation_id, 'events': self.events[start:start + 600], 'done': self.done and caught_up, 'result': self.result if caught_up else None, 'last_seq': len(self.events), 'more': not caught_up}


class App(DesktopFeatures, StudioFeatures):
    def __init__(self, state_dir, client, initial_project=None, *, compute_paths=None, compute_channel=None):
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.client = client
        self.lock = threading.RLock()
        self.jobs = {}
        self.request_jobs = {}
        self.active_job = None
        self.probes = {}
        self.web_previews = {}
        self.resume_queue = []
        self.active_probe = None
        self.model_cache = {}
        self.model_cache_lock = threading.Lock()
        self.runtime_cache = (0, None)
        self.runtime_models = []
        self.runtime_lock = threading.Lock()
        self.web_diagnosis_lock = threading.Lock()
        from portable_runtime import identity_matches
        self.compute = ComputeActivities(self, compute_paths, compute_channel)
        self.benchmarks = Benchmarks(self)
        self.hardware = HardwareMonitor(targets={'studio': INSTALL_ROOT, 'models': INSTALL_ROOT/'.portable/models'},
                                        ownership=self.compute.ownership if compute_paths else None,
                                        identity=identity_matches)
        self.conversation_index = ConversationIndex(self.state_dir / 'conversations')
        self.portable = portable_info(INSTALL_ROOT, client.base_url)
        self.downloads = ModelDownloads(self, INSTALL_ROOT)
        self.test_capability = None
        self.config_path = self.state_dir / 'config.json'
        try:
            self.config = load_json(self.config_path, {'projects': [], 'selected_project': None, 'defaults': DEFAULTS.copy()})
        except ValueError as exc:
            raise ValueError(f'No se puede leer {self.config_path}. Conserva el archivo y ejecuta DIAGNOSTICO.sh.') from exc
        self.migration_summary = None
        if self.portable['enabled']:
            self.config, self.migration_summary = migrate_portable_state(INSTALL_ROOT, self.state_dir, self.config)
        self.config.setdefault('projects', [])
        self.config.setdefault('defaults', DEFAULTS.copy())
        self.desktop = folder_hint('DESKTOP', ['Desktop', 'Escritorio'])
        self.documents = folder_hint('DOCUMENTS', ['Documents', 'Documentos'])
        if initial_project:
            self.select_project(str(initial_project))
        elif not self.config.get('projects'):
            initial = INSTALL_ROOT / 'projects' / 'Inicio' if self.portable['enabled'] else Path.home() / 'OllamaStudio' / 'Proyectos' / 'Inicio'
            initial.mkdir(parents=True, exist_ok=True)
            self.select_project(str(initial))
        self.recover_jobs()

    def recover_jobs(self):
        paths = sorted((self.state_dir / 'jobs').glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:40]
        for path in paths:
            try:
                saved = load_json(path)
                if not saved or not ID_RE.fullmatch(saved.get('id', '')):
                    continue
                job = Job(saved['id'], saved['conversation_id'], saved['request_id'], self.state_dir / 'jobs')
                job.mode, job.model = saved.get('mode', 'agent'), saved.get('model', '')
                job.web_enabled = saved.get('web_enabled')
                job.started = saved.get('started', time.time())
                # Reindex retained events so pagination remains consistent.
                job.events = [{**event, 'seq': i + 1} for i, event in enumerate(saved.get('events', []))]
                job.result, job.done = saved.get('result'), bool(saved.get('done'))
                if not job.done:
                    changes = []
                    ledger = self.state_dir / 'changes.jsonl'
                    if ledger.exists():
                        with ledger.open(encoding='utf-8') as f:
                            for line in f:
                                item = json.loads(line)
                                if item.get('job_id') == job.id:
                                    changes.append(item)
                    pending = saved.get('resume_request')
                    read_only_actions = {'list_files', 'find_files', 'read_file', 'read_document', 'read_attachment',
                                         'search_text', 'search_files', 'search_attachment', 'stat_path', 'sqlite_read',
                                         'web_search', 'web_read'}
                    safe_retry = not changes and all(
                        event.get('type') != 'action' or event.get('name') in read_only_actions
                        for event in job.events)
                    queued = isinstance(pending, dict) and safe_retry and not self.resume_queue
                    if queued:
                        self.resume_queue.append((pending, saved.get('research_checkpoint')))
                    notice = ('Studio recuperó esta tarea y preparó un intento automático.'
                              if queued else 'Revisa los archivos guardados y envía una indicación para continuar.')
                    job.result = {'status': 'incomplete', 'text': 'El servidor se cerró antes de terminar. ' + notice, 'changes': changes, 'mode': job.mode, 'job_id': job.id, 'metrics': {}, 'interrupted': True}
                    job.done = True
                    job.emit({'type': 'done', 'result': job.result})
                    conv = self.get_conversation(job.conversation_id)
                    if not any(m.get('job_id') == job.id for m in conv['messages']):
                        conv['messages'].append({'id': uuid.uuid4().hex, 'role': 'assistant', 'content': job.result['text'], 'result': job.result, 'mode': job.mode, 'model': job.model, 'job_id': job.id, 'created_at': time.time(), 'actions': [e for e in job.events if e.get('type') == 'action']})
                        self.save_conversation(conv)
                self.jobs[job.id] = job
                self.request_jobs[job.request_id] = job.id
            except (ValueError, KeyError, OSError, TypeError):
                # A damaged journal never authorizes rerunning a past write.
                continue

    def resume_pending(self):
        if self.resume_queue:
            request, checkpoint = self.resume_queue.pop(0)
            request = {**request, 'request_id': uuid.uuid4().hex}
            try:
                self.start_run(request, recovering=True, checkpoint=checkpoint)
            except (ValueError, OSError, OllamaError) as exc:
                print(f'No se pudo reanudar la tarea: {exc}', flush=True)

    def save_config(self):
        atomic_json(self.config_path, self.config)

    def preferences(self):
        try:
            return validate_preferences(self.config.get('preferences', {}))
        except ValueError:
            return {}

    def update_preferences(self, data):
        cleaned = validate_preferences(data)
        with self.lock:
            self.config['preferences'] = cleaned
            self.save_config()
        return {'ok': True, 'preferences': cleaned, 'stored_in': str(self.config_path)}

    def project(self, project_id=None):
        project_id = project_id or self.config.get('selected_project')
        for item in self.config['projects']:
            if item['id'] == project_id:
                return {**item, 'writable': os.access(item['path'], os.W_OK), 'exists': Path(item['path']).is_dir()}
        raise ValueError('Selecciona una carpeta de trabajo con «Elegir carpeta».')

    def select_project(self, path):
        root = validate_root(path)
        project_area = INSTALL_ROOT / 'projects'
        managed_project = (self.portable['enabled'] and not project_area.is_symlink()
                           and project_area.resolve() == project_area
                           and project_area in root.parents)
        if root == self.state_dir or self.state_dir in root.parents or ((root == INSTALL_ROOT or INSTALL_ROOT in root.parents) and not managed_project):
            raise ValueError('Elige una carpeta de trabajo distinta de los archivos internos de Studio.')
        with self.lock:
            current = next((x for x in self.config['projects'] if x['path'] == str(root)), None)
            if not current:
                current = {'id': uuid.uuid4().hex, 'name': root.name, 'path': str(root)}
                self.config['projects'].append(current)
            self.config['selected_project'] = current['id']
            self.save_config()
            return self.project(current['id'])

    def workspace(self, project_id, *, readonly=False, allow_tests=False, job_id=None, attachments=None, allow_moves=False):
        project = self.project(project_id)
        return Workspace(project['path'], self.state_dir, readonly=readonly, allow_tests=allow_tests, job_id=job_id, attachments=attachments, allow_moves=allow_moves)

    def bootstrap(self):
        try:
            project = self.project()
        except ValueError:
            project = None
        history = self.conversation_page(project=project['id'] if project else None)
        return {'version': VERSION, 'release': release_label(ROOT), 'portable': self.portable['enabled'], 'portable_info': self.portable, 'project': project, 'projects': self.config['projects'], 'home': str(user_home()), 'preferences': self.preferences(), 'desktop': self.desktop, 'documents': self.documents, 'defaults': {**DEFAULTS, **self.config.get('defaults', {})}, 'capabilities': {'isolated_tests': self.tests_available(), 'pdf': bool(shutil.which('pdftotext')), 'ocr': bool(shutil.which('tesseract')), 'web': True, 'project_import': True, 'change_detection': True, 'export_formats': ['txt','md','docx','pdf','xlsx','csv'], 'restore': True, 'selected_files': True}, 'conversations': history['conversations'], 'history': history, 'active_job': self.active_job}

    def tests_available(self):
        if self.test_capability is not None:
            return self.test_capability
        exe = shutil.which('bwrap')
        self.test_capability = False
        if exe:
            try:
                result = bounded_process(sandbox_prefix(exe) + ['--', '/bin/true'], '/tmp', timeout=3)
                self.test_capability = result['exit_code'] == 0
            except (ValueError, OSError, subprocess.SubprocessError):
                pass
        return self.test_capability

    def models(self):
        from portable_catalog import find_model

        try:
            items = self.client.json('/api/tags').get('models', [])
            self.runtime_models = [{**m, 'name': m.get('name') or m.get('model')} for m in items]
            output = []
            disk = {}
            if self.compute.paths:
                from tools.setup_target import model_storage
                disk = {entry['tag']: entry for entry in model_storage(INSTALL_ROOT)}
            for item in items:
                name = item.get('name') or item.get('model')
                cached = self.model_cache.get(name, (0, {}))[1]
                remote = bool(item.get('remote_host') or item.get('remote_model') or cached.get('remote_host') or cached.get('remote_model') or ':cloud' in (name or '').lower())
                output.append({**item, 'name': name, 'local': not remote, 'capabilities': cached.get('capabilities', []), 'context_length': self.context_length(cached), 'thinking_levels': self.thinking_levels(cached),
                               'model_info': cached.get('model_info', {}), 'storage': disk.get(name)})
            runtime = self.runtime()
            output, profile = advise_models(output, runtime, self.config.get('defaults', {}).get('num_ctx', 8192))
            loaded = {(m.get('name') or m.get('model')): m for m in runtime['running']}
            favorites = self.preferences().get('favoriteModels', [])
            for model in output:
                current = loaded.get(model['name']) or {}
                model['loaded'] = bool(current)
                model['effective_context'] = current.get('context_length')
                model['vram_bytes'] = current.get('size_vram')
                model['favorite'] = model['name'] in favorites
                catalog_entry = find_model(model['name'])
                if catalog_entry:
                    model['purpose'] = catalog_entry['purpose']
                previous = self.config.get('model_probes', {}).get(model['name'])
                if previous:
                    model['last_probe'] = {**previous, 'stale': bool(previous.get('model_digest') and previous.get('model_digest') != model.get('digest'))}
            return {'connected': True, 'models': output, 'url': self.client.base_url, 'profile': profile}
        except OllamaError as exc:
            return {'connected': False, 'models': [], 'error': str(exc)}

    @staticmethod
    def context_length(info):
        for key, value in info.get('model_info', {}).items():
            if key.endswith('.context_length') and isinstance(value, int):
                return value
        return None

    @staticmethod
    def thinking_levels(info):
        thinking = info.get('thinking')
        if isinstance(thinking, dict):
            for key in ('supported', 'levels', 'values'):
                if isinstance(thinking.get(key), list):
                    return [v for v in thinking[key] if isinstance(v, str)]
        return []

    def model_info(self, name):
        if not isinstance(name, str) or not name or len(name) > 200:
            raise ValueError('Selecciona un modelo instalado.')
        with self.model_cache_lock:
            cached = self.model_cache.get(name)
            if cached and time.monotonic() - cached[0] < 120:
                return cached[1]
        value = self.client.json('/api/show', {'model': name})
        value = {k: v for k, v in value.items() if k in {'capabilities', 'model_info', 'details', 'thinking', 'remote_host', 'remote_model'}}
        value.update({'name': name, 'context_length': self.context_length(value), 'thinking_levels': self.thinking_levels(value)})
        with self.model_cache_lock:
            self.model_cache[name] = (time.monotonic(), value)
        return value

    def runtime(self, context=None):
        context = self.config.get('defaults', {}).get('num_ctx', 8192) if context is None else int(context)
        if not 2048 <= context <= 131072:
            raise ValueError('Contexto fuera de rango.')
        interval = self.preferences().get('monitor_interval', 3) or 5
        with self.runtime_lock:
            if time.monotonic() - self.runtime_cache[0] < interval and self.runtime_cache[1]:
                value = self.runtime_cache[1]
            else:
                sample = self.hardware.sample(interval) if self.compute.paths else self.hardware.sample()
                value = {'running': [], **self.compute.inventory(sample)}
                try:
                    value['running'] = self.client.json('/api/ps', timeout=2).get('models', [])
                except OllamaError as exc:
                    value['error'] = str(exc)
                value['profile'] = equipment_profile(value)
                self.runtime_cache = (time.monotonic(), value)
            recommendations, _ = advise_models(self.runtime_models, value, context)
            return {**value, 'recommendations': {m['name']: m['recommendation'] for m in recommendations}}

    def browse(self, path):
        root = Path(path or user_home()).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError('Selecciona una carpeta.')
        entries = []
        for p in root.iterdir():
            if not p.name.startswith('.') and not p.is_symlink() and p.is_dir():
                entries.append({'name': p.name, 'path': str(p)})
        entries.sort(key=lambda x: x['name'].casefold())
        projects = INSTALL_ROOT / 'projects' if self.portable['enabled'] else Path.home() / 'OllamaStudio' / 'Proyectos'
        return {'path': str(root), 'parent': str(root.parent), 'entries': entries[:500], 'shortcuts': [{'name': 'Escritorio', 'path': self.desktop}, {'name': 'Documentos', 'path': self.documents}, {'name': 'Mis proyectos', 'path': str(projects)}, {'name': 'Carpeta personal', 'path': str(user_home())}]}

    def conversation_path(self, cid):
        if not isinstance(cid, str) or not ID_RE.fullmatch(cid):
            raise ValueError('Conversación inválida.')
        return self.state_dir / 'conversations' / (cid + '.json')

    def get_conversation(self, cid):
        data = load_json(self.conversation_path(cid))
        if data is None:
            raise ValueError('La conversación no existe.')
        return data

    def save_conversation(self, data):
        data['updated_at'] = time.time()
        atomic_json(self.conversation_path(data['id']), data)

    def conversation_page(self, *, project=None, q='', limit=40, cursor=''):
        if project and not ID_RE.fullmatch(project):
            raise ValueError('Proyecto inválido.')
        return self.conversation_index.page(project=project, q=q, limit=limit, cursor=cursor)

    def list_conversations(self):
        return self.conversation_page(limit=200)['conversations']

    def upload(self, payload):
        try:
            raw = base64.b64decode(payload.get('data', ''), validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('No se pudo leer el adjunto. Vuelve a seleccionarlo.') from None
        ocr = payload.get('ocr', False)
        if type(ocr) is not bool:
            raise ValueError('OCR debe estar activado o desactivado.')
        attachment = extract_attachment(payload.get('name', ''), raw, ocr=True) if ocr else extract_attachment(payload.get('name', ''), raw)
        aid = uuid.uuid4().hex
        attachment['id'] = aid
        atomic_json(self.state_dir / 'attachments' / (aid + '.json'), attachment)
        return {k: attachment.get(k) for k in ('id', 'name', 'kind', 'size', 'chars', 'preview', 'source_format', 'extraction', 'ocr', 'ocr_pages', 'ocr_languages', 'warnings', 'coverage', 'text_complete')}

    def attachment(self, aid):
        if not isinstance(aid, str) or not ID_RE.fullmatch(aid):
            raise ValueError('Adjunto inválido.')
        data = load_json(self.state_dir / 'attachments' / (aid + '.json'))
        if not data:
            raise ValueError('El adjunto ya no está disponible. Vuelve a adjuntarlo.')
        return data

    def attachment_preview(self, aid):
        item = self.attachment(aid)
        text = item.get('text', '')
        return {**{k: item.get(k) for k in ('id','name','kind','size','chars','preview','source_format','extraction','ocr','ocr_pages','ocr_languages','warnings','coverage','text_complete')}, 'text': text[:20000], 'preview_truncated': len(text) > 20000}

    @staticmethod
    def named_files(workspace, prompt):
        """Resolve unambiguous names from the user's request, never model guesses."""
        if not re.search(r'\b(lee|leer|dice|dicen|resume|resumen|analiza|analizar|explica|contenido|revisa|revisar|corrige|modifica)\b', prompt, re.I):
            return []
        todo, candidates, inspected, root_files = ['.'], [], 0, []
        while todo and inspected < 600:
            current = todo.pop()
            for entry in workspace.execute('list_files', {'path': current})['entries']:
                inspected += 1
                if inspected > 600:
                    break
                if entry['type'] == 'directory':
                    if entry['name'] not in SKIP_DIRS:
                        todo.append(entry['path'])
                    continue
                if current == '.':
                    root_files.append(entry['path'])
                name = entry['name'].casefold()
                if len(name) > 3 and re.search(r'(?<![\w.-])' + re.escape(name) + r'(?![\w-]|\.[\w])', prompt.casefold()):
                    candidates.append(entry)
        found = []
        for name in dict.fromkeys(c['name'].casefold() for c in candidates):
            matches = [c for c in candidates if c['name'].casefold() == name]
            specific = [c for c in matches if '/' in c['path'] and c['path'].casefold() in prompt.casefold()]
            if specific:
                found.extend(c['path'] for c in specific)
            elif len(matches) == 1:
                found.append(matches[0]['path'])
        if not found and len(root_files) == 1 and re.search(r'\b(archivo|documento|texto)\b', prompt, re.I):
            found = root_files
        return list(dict.fromkeys(found))[:8]

    def start_run(self, data, *, recovering=False, checkpoint=None):
        from applied_research import apply_single_python, collect_context, research_spec
        from code_review import review_selected_python
        from task_helpers import build_tables, forecast, weather_request
        from agent_engine import run_agent
        from research_engine import normalize_research_config, run_research
        rid = data.get('request_id')
        if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
            raise ValueError('Falta el identificador de la tarea. Actualiza la página.')
        with self.lock:
            if rid in self.request_jobs:
                old = self.jobs[self.request_jobs[rid]]
                return {'job_id': old.id, 'conversation_id': old.conversation_id, 'reused': True,
                        'mode': old.mode, 'web_enabled': old.web_enabled}
            if self.active_job and not self.jobs[self.active_job].done:
                raise ValueError('Ya hay una tarea en marcha. Espera a que termine o pulsa Detener.')
            self.compute.guard()
            if self.active_probe:
                raise ValueError('Hay una prueba de modelo en curso. Espera a que termine o detenla.')
            prompt = data.get('prompt', '')
            if not isinstance(prompt, str):
                raise ValueError('La instrucción debe ser texto.')
            prompt = prompt.strip()
            ids = data.get('attachment_ids') or []
            selected_files = data.get('selected_files') or []
            if not isinstance(ids, list) or not isinstance(selected_files, list) or len(selected_files) > 8 or any(not isinstance(p, str) for p in selected_files):
                raise ValueError('Selecciona hasta 8 archivos y 8 adjuntos válidos.')
            if not prompt and not ids and not selected_files:
                raise ValueError('Describe el trabajo o adjunta un archivo.')
            if len(prompt) > 100000 or not isinstance(ids, list) or len(ids) > 8:
                raise ValueError('Usa hasta 8 adjuntos y una instrucción de hasta 100.000 caracteres.')
            attachments = [self.attachment(aid) for aid in ids]
            if sum(a.get('chars', 0) for a in attachments) > 300000:
                raise ValueError('Los adjuntos suman demasiado texto. Divide el trabajo en varias tareas.')
            mode = data.get('mode', 'agent')
            if mode not in {'agent', 'plan', 'chat', 'research'}:
                raise ValueError('Modo de trabajo desconocido.')
            web_enabled = data.get('web_enabled', False)
            if type(web_enabled) is not bool:
                raise ValueError('Web debe estar activada o desactivada.')
            research = None
            if not ids and not selected_files and is_greeting(prompt):
                mode, web_enabled = 'chat', False
            elif mode == 'research':
                if not web_enabled:
                    raise ValueError('Investigar necesita Web activada para consultar fuentes reales.')
                if not prompt:
                    raise ValueError('Escribe el tema que quieres investigar.')
                if ids or selected_files:
                    raise ValueError('Investigar utiliza tu consulta pública. Para analizar adjuntos o archivos del proyecto, usa Analizar o Agente.')
                research = normalize_research_config(data.get('research', {}))
            elif data.get('research') is not None:
                raise ValueError('Los ajustes de investigación solo se admiten en el modo Investigar.')
            else:
                inferred = infer_news_research(prompt, mode=mode, web_enabled=web_enabled,
                                               has_local_sources=bool(ids or selected_files))
                if inferred:
                    research = normalize_research_config(inferred)
            project = self.project(data.get('project'))
            selector = self.workspace(project['id'], readonly=True)
            selected_files = list(dict.fromkeys('/'.join(selector.parts(p)) for p in selected_files))
            if not project['exists']:
                raise ValueError('La carpeta del proyecto ya no existe. Selecciona otra carpeta.')
            if (mode == 'agent' or (research and research['export_formats'])) and not project['writable']:
                raise ValueError('No tienes permiso de escritura en este proyecto. Elige una carpeta propia o usa Analizar.')
            model = data.get('model', '')
            if not isinstance(model, str) or not model:
                raise ValueError('Selecciona un modelo de Ollama.')
            if ':cloud' in model.lower():
                raise ValueError('Esta aplicación utiliza modelos locales. Elige un modelo sin :cloud.')
            if data.get('options') is not None and not isinstance(data['options'], dict):
                raise ValueError('Los ajustes deben ser un objeto JSON.')
            options = {**DEFAULTS, **(data.get('options') or {})}
            options.update(advanced_generation(options))
            for key, low, high in [('num_ctx', 2048, 131072), ('num_predict', 128, 32768), ('max_steps', 1, 48)]:
                value = options[key]
                if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                    raise ValueError(f'{key} debe estar entre {low} y {high}.')
            requested_output = options['num_predict']
            output_budget = options['num_ctx'] // (2 if mode == 'chat' and not web_enabled else 4)
            if options['num_predict'] > output_budget:
                options['num_predict'] = output_budget
            temp = options['temperature']
            if not isinstance(temp, (int, float)) or not 0 <= temp <= 2:
                raise ValueError('La temperatura debe estar entre 0 y 2.')
            if options['protocol'] not in {'auto', 'native', 'json'}:
                raise ValueError('Protocolo desconocido.')
            if options['think'] not in {'auto', 'off', 'on', 'low', 'medium', 'high', 'max'}:
                raise ValueError('Nivel de razonamiento desconocido.')
            allow_tests = options.get('allow_tests') is True and self.tests_available()
            options['allow_tests'] = allow_tests
            cid = data.get('conversation_id')
            if cid:
                conv = self.get_conversation(cid)
                if conv['project_id'] != project['id']:
                    raise ValueError('Esta conversación pertenece a otra carpeta. Crea una conversación nueva para este proyecto.')
            else:
                cid = uuid.uuid4().hex
                title = prompt or (attachments[0]['name'] if attachments else Path(selected_files[0]).name)
                conv = {'id': cid, 'title': title[:72], 'project_id': project['id'], 'messages': [], 'created_at': time.time()}
            history = []
            history_attachments = {}
            for msg in conv['messages'][-30:]:
                if msg.get('role') not in {'user', 'assistant'}:
                    continue
                content = msg.get('content', '')
                # 3.0 appended display receipts to model prose. Do not feed
                # them back as if the model had independently verified them.
                if msg['role'] == 'assistant' and msg.get('result', {}).get('changes'):
                    content = content.split('\n\nRegistro del servidor:', 1)[0]
                if msg['role'] == 'user':
                    for meta in msg.get('attachments', []):
                        try:
                            item = self.attachment(meta['id'])
                            history_attachments[item['id']] = item
                            content += '\n[Referencia anterior: ' + item['name'] + '; id=' + item['id'] + '; usa read_attachment para leerla de nuevo.]'
                        except (ValueError, OSError):
                            content += '\n[Adjunto anterior no disponible]'
                if msg.get('selected_files'):
                    content += '\n[Archivos señalados en esa tarea anterior: ' + ', '.join(msg['selected_files']) + '. Vuelve a leerlos si necesitas su contenido actual.]'
                history.append({'role': msg['role'], 'content': content})
            prompt = prompt or 'Lee los archivos proporcionados y explica lo que contienen.'
            if not research and not selected_files and not attachments:
                selected_files = self.named_files(selector, prompt)
            for path in selected_files:
                check = selector.execute('stat_path', {'path': path})
                if not check.get('exists') or check.get('type') != 'file':
                    raise ValueError(f'El archivo seleccionado no existe: {path}')
            history_omitted = max(0, len(conv['messages']) - 30)
            conv['messages'].append({'id': uuid.uuid4().hex, 'role': 'user', 'content': prompt, 'attachments': [{k: a.get(k) for k in ('id', 'name', 'kind', 'size')} for a in attachments], 'selected_files': selected_files, 'mode': mode, 'research': research, 'web_enabled': web_enabled, 'request_id': rid, 'created_at': time.time()})
            self.save_conversation(conv)
            job_id = uuid.uuid4().hex
            job = Job(job_id, cid, rid, self.state_dir / 'jobs')
            job.mode, job.model, job.web_enabled = mode, model, web_enabled
            if not recovering and mode != 'research':
                job.resume_request = {**data, 'conversation_id': cid, 'project': project['id']}
            self.jobs[job_id] = job
            self.request_jobs[rid] = job_id
            self.active_job = job_id
            self.config['defaults'] = {key: options[key] for key in DEFAULTS if key in options}
            self.config['defaults'].update({'model': model, 'mode': mode})
            self.save_config()
            context_attachments = [] if research else attachments or ([a for a in history_attachments.values() if a.get('text')][-4:] if mode == 'chat' else [])
            source_count = max(1, len(context_attachments) + len(selected_files))
            source_budget = max(1024, min(10000, options['num_ctx']) // source_count)
            current_attachments = []
            for item in context_attachments:
                limited = dict(item)
                if isinstance(item.get('text'), str):
                    limited['text'] = item['text'][:source_budget]
                    limited['total_chars'] = len(item['text'])
                    limited['truncated'] = len(item['text']) > source_budget
                current_attachments.append(limited)
            attachment_map = {**history_attachments, **{a['id']: a for a in attachments}}
            public_plan = None if research or mode != 'agent' else research_spec(
                prompt, web=web_enabled, local_sources=bool(selected_files or attachments))
            request = {'model': model, 'mode': mode, 'prompt': prompt, 'attachments': current_attachments, 'options': options, 'allow_tests': allow_tests, 'selected_files': selected_files, 'history_omitted': history_omitted, 'web': self.web_config(web_enabled), 'research': research}
            configured_context = options['num_ctx']
            def worker():
                started = time.monotonic()
                workspace = None
                digest = None
                measured_client = GenerationMetrics(self.client)
                tracked = ResourceWindow(self)
                with tracked:
                    try:
                        # Reconfirm installed/local model on server; never trust the browser/model name alone.
                        tags = self.client.json('/api/tags').get('models', [])
                        selected = next((m for m in tags if (m.get('name') or m.get('model')) == model), None)
                        if not selected:
                            raise ValueError('Ese modelo no está instalado en Ollama. Actualiza la lista de modelos.')
                        digest = selected.get('digest')
                        info = self.model_info(model)
                        if info.get('remote_host') or info.get('remote_model') or selected.get('remote_host') or selected.get('remote_model'):
                            raise ValueError('Este modelo remite a un servicio remoto. Selecciona un modelo descargado localmente.')
                        if any(a['kind'] == 'image' for a in attachments) and 'vision' not in info.get('capabilities', []):
                            # Keep the chosen model in preferences; select a verified vision model for this job only.
                            for candidate in tags:
                                alternate = candidate.get('name') or candidate.get('model')
                                if not alternate or alternate == model or ':cloud' in alternate.lower() or candidate.get('remote_host') or candidate.get('remote_model'):
                                    continue
                                alternate_info = self.model_info(alternate)
                                if (not alternate_info.get('remote_host') and not alternate_info.get('remote_model')
                                        and 'vision' in alternate_info.get('capabilities', [])):
                                    info = alternate_info
                                    request['model'] = alternate
                                    job.model = alternate
                                    digest = candidate.get('digest')
                                    job.emit({'type': 'warning', 'text': f'La imagen se analizará con {alternate}, que declara visión.'})
                                    break
                            else:
                                raise ValueError('Instala o elige un modelo que declare capacidad de visión para analizar imágenes.')
                        request['project_memory'] = project.get('memory', '')
                        native_limit = self.context_length(info)
                        if native_limit and options['num_ctx'] > native_limit:
                            options['num_ctx'] = native_limit
                            job.emit({'type': 'warning', 'text': f'Contexto ajustado al máximo declarado por el modelo: {native_limit} tokens.'})
                        can_write = mode == 'agent' or bool(research and research['export_formats'])
                        allow_moves = mode == 'agent' and bool(re.match(
                            r'^[\s¿¡]*(?:por favor[, ]+)?(?:mueve|renombra|traslada)\b', prompt, re.I))
                        workspace = self.workspace(project['id'], readonly=not can_write,
                                                   allow_tests=allow_tests and not research, job_id=job_id,
                                                   attachments=[] if research else list(attachment_map.values()), allow_moves=allow_moves)
                        initial_reads = []
                        for path in selected_files:
                            tool = 'read_document' if Path(path).suffix.lower() in DOCUMENT_FORMATS else 'read_file'
                            aid = 'source-' + uuid.uuid4().hex[:12]
                            job.emit({'type': 'action', 'id': aid, 'name': tool, 'path': path, 'status': 'running', 'source': 'selection'})
                            try:
                                read = workspace.execute(tool, {'path': path, 'limit': min(14000, source_budget)}, stop=job.stop)
                            except Exception as exc:
                                job.emit({'type': 'action', 'id': aid, 'name': tool, 'path': path, 'status': 'error', 'result': {'ok': False, 'message': str(exc)}, 'source': 'selection'})
                                raise
                            initial_reads.append({**read, 'tool': tool})
                            job.emit({'type': 'action', 'id': aid, 'name': tool, 'path': path, 'status': 'success', 'result': read, 'source': 'selection'})
                        request['initial_reads'] = initial_reads
                        weather = weather_request(prompt) if mode in {'chat', 'agent'} and not attachments and not selected_files else None
                        template = build_tables(workspace, prompt, job.emit, job.stop) if mode == 'agent' and not attachments and not selected_files and not public_plan else None
                        if weather:
                            result = forecast(weather, web_enabled, job.emit, job.stop)
                        elif template:
                            result = template
                        elif research:
                            job.emit({'type': 'status', 'phase': 'researching', 'text': 'Investigación con lectura de fuentes y cobertura comprobable…'})
                            result = run_research(prompt=prompt, config=research, client=measured_client,
                                                  model=model, options=options, workspace=workspace,
                                                  webtools=WebTools(request['web'], stop=job.stop),
                                                  emit=job.emit, stop=job.stop)
                        else:
                            applied = None
                            if public_plan:
                                job.emit({'type': 'status', 'phase': 'researching',
                                          'text': 'Consultando fuentes públicas antes de editar…'})
                                applied = checkpoint or collect_context(WebTools(request['web'], stop=job.stop),
                                                                        public_plan, job.emit, job.stop)
                                job.research_checkpoint = applied
                                job.persist()
                                request['applied_research'] = applied
                                request['web'] = self.web_config(False)
                                job.emit({'type': 'status', 'phase': 'applying',
                                          'text': 'Aplicando el contexto al proyecto…' if applied['sources'] else
                                                  'Continuando con el contexto disponible…'})
                            result = apply_single_python(measured_client, workspace, request, job.emit, job.stop) if applied and not initial_reads else None
                            if result is None and not web_enabled:
                                result = review_selected_python(measured_client, request, job.stop)
                            if result is None:
                                result = run_agent(client=measured_client, workspace=workspace, request=request,
                                                   history=history, emit=job.emit, stop=job.stop)
                            if applied:
                                evidence = result.setdefault('evidence', {})
                                evidence['sources'] = applied['sources']
                                evidence['web_actions'] = applied['actions']
                                if not applied['sources'] and result.get('status') not in {'cancelled', 'error'}:
                                    result['status'] = 'incomplete'
                                    result['text'] = 'No se pudo verificar una fuente pública.\n\n' + result.get('text', '')
                    except InterruptedError:
                        result = {'text': 'Tarea detenida. Los cambios ya realizados se conservan y aparecen en el registro.', 'status': 'cancelled', 'changes': list(workspace.changes) if workspace else [], 'errors': [], 'metrics': {}}
                    except Exception as exc:
                        result = {'text': str(exc), 'status': 'error', 'changes': list(workspace.changes) if workspace else [], 'errors': [str(exc)], 'metrics': {}}
                # Filesystem ledger is authoritative even if the model misreports completion.
                if workspace:
                    result['changes'] = list(workspace.changes)
                result['mode'] = mode
                result.setdefault('evidence', {})['web_enabled'] = web_enabled
                result['job_id'] = job_id
                result['created_at'] = time.time()
                loaded = {}
                if self.compute.paths is not None and measured_client.calls:
                    try:
                        active = self.client.json('/api/ps', timeout=2).get('models', [])
                        loaded = next((m for m in active if digest and m.get('digest') == digest), {})
                    except (OSError, OllamaError, ValueError):
                        pass
                    tracked.finish()
                result.setdefault('metrics', {}).update({
                    **job.timing(), **job.stage_timing(), **measured_client.snapshot(), **tracked.summary(),
                    'admission_ms': round((started - job.started_monotonic)*1000, 1),
                    'backend_worker_ms': round((time.monotonic() - started)*1000, 1),
                    'model': job.model, 'model_digest': digest, 'configured_context': configured_context,
                    'context_limit': options['num_ctx'], 'effective_context': loaded.get('context_length'),
                    'model_reported_vram_bytes': loaded.get('size_vram'), 'completion': result.get('status')})
                action_events = [e for e in job.events if e.get('type') == 'action']
                finished = {'id': uuid.uuid4().hex, 'role': 'assistant', 'content': result.get('text', ''), 'actions': action_events, 'result': result, 'model': job.model, 'mode': mode, 'job_id': job_id, 'created_at': result['created_at']}
                with self.lock:
                    saved = self.get_conversation(cid)
                    saved['messages'].append(finished)
                    self.save_conversation(saved)
                    job.result = result
                    job.done = True
                    job.emit({'type': 'done', 'result': result})
                    if self.active_job == job_id:
                        self.active_job = None
            job.emit({'type': 'status', 'phase': 'preparing', 'text': 'Preparando tu proyecto…'})
            if requested_output != options['num_predict']:
                job.emit({'type': 'warning', 'text': f"Salida ajustada a {options['num_predict']} tokens por paso para reservar espacio a las herramientas y los archivos. Para respuestas más largas, aumenta también el contexto."})
            threading.Thread(target=worker, daemon=True, name='studio-agent-' + job_id[:8]).start()
            return {'job_id': job_id, 'conversation_id': cid, 'mode': mode, 'web_enabled': web_enabled}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    def __init__(self, address, app):
        self.app = app
        self.sessions = SessionStore()
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = 'OllamaStudio/3'
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(40)

    def log_message(self, fmt, *args):
        # Avoid dumping user content or sensitive filesystem query strings.
        if len(args) > 1 and str(args[1]).startswith(('4', '5')):
            sys.stderr.write('Studio HTTP ' + str(args[1]) + '\n')

    def permitted_origin(self, *, public_navigation=False):
        port = self.server.server_address[1]
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}'}
        return local_origin(self.headers, hosts, public_navigation=public_navigation)

    def session_for(self, origin):
        values = self.headers.get_all(HEADER, [])
        return self.server.sessions.authorize(values[0], origin) if len(values) == 1 else None

    def send_data(self, data, code=200, content_type='application/json; charset=utf-8', headers=None):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def fail(self, message, code=400):
        self.send_data({'error': str(message)}, code)

    def do_OPTIONS(self):
        self.close_connection = True
        self.fail('No se permite acceso desde otra página.', 403)

    def preview_response(self, key, path):
        from project_operations import PREVIEW_TYPES
        from urllib.parse import unquote
        host = f"127.0.0.1:{self.server.server_address[1]}"
        if self.headers.get('Host') != host:
            return self.fail('Vista previa no disponible.', 403)
        app = self.server.app
        with app.lock:
            item = app.web_previews.get(key)
        if not item or time.monotonic() > item[2] or not self.server.sessions.active(item[3], 'http://' + host):
            return self.fail('La vista previa expiró. Vuelve a abrirla.', 404)
        workspace, directory, _, _ = item
        try:
            parts = workspace.parts(unquote(path))
            if not parts or parts[:len(directory)] != directory:
                raise ValueError('El recurso está fuera de la carpeta de la página.')
            mime = PREVIEW_TYPES[Path(parts[-1]).suffix.lower()]
            data, _ = workspace._read_bytes(parts, MAX_DOCUMENT)
        except (OSError, ValueError, KeyError):
            return self.fail('Recurso de la vista previa no disponible.', 404)
        prefix = f'http://{host}/preview/{key}/'
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         f"sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' {prefix}; "
                         f"style-src 'unsafe-inline' {prefix}; img-src data: {prefix}; "
                         "connect-src 'none'; form-action 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        public_preview = re.fullmatch(r'/preview/([a-zA-Z0-9_-]{32})/(.+)', urlsplit(self.path).path)
        if public_preview:
            return self.preview_response(*public_preview.groups())
        parsed = urlsplit(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        navigation = path in {'/', '/index.html', '/Ollama-Studio.html'}
        origin = self.permitted_origin(public_navigation=navigation)
        if not origin:
            self.close_connection = True
            return self.fail('Acceso permitido únicamente desde Ollama Studio local.', 403)
        if path == '/api/health':
            return self.send_data({'ok': True, 'version': VERSION})
        if path.startswith('/api/') and not self.session_for(origin):
            return self.fail(LOGIN_MESSAGE, 401)
        if path == LOGIN_PATH:
            return self.send_data({'ok': True})
        get = lambda key, default=None: query.get(key, [default])[0]
        app = self.server.app
        try:
            if path in {'/', '/index.html', '/Ollama-Studio.html', '/styles.css', '/app.js', '/session.js', '/compute.js'}:
                name = 'index.html' if path in {'/', '/index.html', '/Ollama-Studio.html'} else path[1:]
                typ = {'index.html': 'text/html; charset=utf-8', 'app.js': 'text/javascript; charset=utf-8', 'session.js': 'text/javascript; charset=utf-8', 'compute.js': 'text/javascript; charset=utf-8', 'styles.css': 'text/css; charset=utf-8'}[name]
                return self.send_data((WEB / name).read_bytes(), content_type=typ)
            if path == '/favicon.ico':
                return self.send_data(b'', 204, 'image/x-icon')
            if path == '/api/bootstrap':
                return self.send_data(app.bootstrap())
            if path == '/api/preferences':
                return self.send_data({'preferences': app.preferences()})
            if path == '/api/models':
                return self.send_data(app.models())
            if path == '/api/model-catalog':
                return self.send_data(app.downloads.catalogue())
            match = re.fullmatch(r'/api/model-downloads/([a-f0-9]{32})', path)
            if match:
                return self.send_data(app.downloads.snapshot(match[1]))
            if path == '/api/model':
                return self.send_data(app.model_info(get('name')))
            if path == '/api/compute':
                return self.send_data(app.compute.status())
            if path == '/api/runtime':
                return self.send_data(app.runtime(get('context')))
            if path == '/api/benchmarks':
                return self.send_data({'benchmarks': app.benchmarks.list()})
            if path == '/api/benchmark':
                return self.send_data(app.benchmarks.load(get('id')))
            if path == '/api/benchmark/export':
                kind = get('format')
                data, mime = app.benchmarks.export(get('id'), kind)
                return self.send_data(data, content_type=mime,
                                      headers={'Content-Disposition': f'attachment; filename="benchmark.{kind}"'})
            if path == '/api/integrations':
                return self.send_data(app.integrations())
            if path == '/api/project/trash':
                ws = app.workspace(get('project'), readonly=True)
                receipts = []
                ledger = app.state_dir / 'changes.jsonl'
                if ledger.is_file():
                    with ledger.open(encoding='utf-8') as handle:
                        for line in handle:
                            item = json.loads(line)
                            if item.get('root') == str(ws.root) and item.get('tool') == 'trash_file':
                                if not ws.execute('stat_path', {'path': item['path']}).get('exists'):
                                    receipts.append({'path': item['path'], 'id': item['change_id']})
                return self.send_data({'files': receipts[-100:][::-1]})
            if path == '/api/project/memory':
                project = app.project(get('project'))
                return self.send_data({'memory': project.get('memory', '')})
            if path == '/api/project/changes':
                return self.send_data(app.project_changes(get('project')))
            if path == '/api/conversation/export':
                value = app.export_conversation(get('id'))
                body = json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
                return self.send_data(body, content_type='application/json; charset=utf-8', headers={'Content-Disposition': 'attachment; filename="conversacion-studio.json"'})
            if path == '/api/browse':
                return self.send_data(app.browse(get('path')))
            if path == '/api/files':
                ws = app.workspace(get('project'), readonly=True)
                return self.send_data(ws.execute('list_files', {'path': get('path', '.')}))
            if path == '/api/file':
                return self.send_data(app.workspace(get('project'), readonly=True).read_full(get('path', '')))
            if path == '/api/download':
                ws = app.workspace(get('project'), readonly=True)
                parts = ws.parts(get('path', ''))
                data, _ = ws._read_bytes(parts, MAX_DOCUMENT)
                name = parts[-1]
                return self.send_data(data, content_type='application/octet-stream', headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name)})
            if path == '/api/project/export':
                archive = app.project_archive(get('project'))
                return self.send_data(archive['data'], content_type='application/zip', headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(archive['name'])})
            match = re.fullmatch(r'/api/attachments/([a-zA-Z0-9_-]+)', path)
            if match:
                return self.send_data(app.attachment_preview(match[1]))
            match = re.fullmatch(r'/api/exports/([a-f0-9]{32})', path)
            if match:
                meta, raw = app.exported_file(match[1])
                return self.send_data(raw, content_type=meta['mime_type'], headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(meta['name'])})
            match = re.fullmatch(r'/api/model-probes/([a-f0-9]{32})', path)
            if match:
                return self.send_data(app.probe_snapshot(match[1]))
            if path == '/api/conversations':
                if not query:
                    return self.send_data({'conversations': app.list_conversations()})
                try:
                    limit = int(get('limit', '40'))
                except ValueError:
                    raise ValueError('El límite del historial debe ser un número entero.') from None
                return self.send_data(app.conversation_page(limit=limit, project=get('project'),
                                                            q=get('q', ''), cursor=get('cursor', '')))
            match = re.fullmatch(r'/api/conversations/([a-zA-Z0-9_-]+)', path)
            if match:
                return self.send_data(app.get_conversation(match[1]))
            match = re.fullmatch(r'/api/jobs/([a-zA-Z0-9_-]+)', path)
            if match:
                job = app.jobs.get(match[1])
                if not job:
                    return self.fail('La tarea ya no está activa en este servidor. Abre su conversación para consultar los cambios guardados.', 404)
                return self.send_data(job.snapshot(int(get('after', 0))))
            return self.fail('Ruta no encontrada.', 404)
        except (ValueError, KeyError, OSError, OllamaError) as exc:
            return self.fail(exc)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self):
        origin = self.permitted_origin()
        if not origin:
            self.close_connection = True
            return self.fail('Acceso permitido únicamente desde Ollama Studio local.', 403)
        if self.path == LOGIN_PATH:
            try:
                code = read_login_code(self)
            except (ValueError, OSError):
                self.close_connection = True
                return self.fail('Solicitud de acceso inválida.', 400)
            session = self.server.sessions.exchange(code, origin)
            return self.send_data({'session': session}) if session else self.fail(LOGIN_MESSAGE, 401)
        session = self.session_for(origin)
        if not session:
            self.close_connection = True
            return self.fail(LOGIN_MESSAGE, 401)
        if self.path == REVOKE_PATH:
            self.server.sessions.revoke(session)
            self.close_connection = True
            return self.send_data({'ok': True})
        try:
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                self.close_connection = True
                return self.fail('Se requiere JSON.', 415)
            try:
                length = request_length(self.headers)
            except ValueError as exc:
                self.close_connection = True
                return self.fail(exc, 400)
            if length <= 0 or length > MAX_BODY:
                self.close_connection = True
                return self.fail('La solicitud está vacía o supera 15 MiB.', 413)
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError('Se esperaba un objeto JSON.')
            path = urlsplit(self.path).path
            app = self.server.app
            if path == '/api/open-maintenance':
                if data or not app.portable['enabled']:
                    raise ValueError('Abre Mantenimiento desde una edición portable de Studio.')
                from installation_identity import classify
                if classify(INSTALL_ROOT) not in {'dedicated', 'adopted'}:
                    raise ValueError('Prepara una instalación dedicada antes de usar Mantenimiento.')
                env = {k:v for k,v in os.environ.items()
                       if k not in {'STUDIO_INSTANCE_TOKEN', 'STUDIO_PORTABLE_ROOT', 'STUDIO_PORTABLE_OLLAMA'}}
                subprocess.Popen(['/bin/bash', str(ROOT/'ABRIR_INSTALADOR.sh')], cwd='/',
                                 env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                return self.send_data({'ok': True}, code=202)
            if path == '/api/preferences':
                return self.send_data(app.update_preferences(data))
            if path == '/api/compute':
                return self.send_data(app.compute.start(data), 202)
            if path == '/api/benchmarks':
                return self.send_data(app.benchmarks.start(data), 202)
            match = re.fullmatch(r'/api/compute/([a-f0-9]{32})/cancel', path)
            if match:
                if data:
                    raise ValueError('Cancelar cómputo no admite parámetros.')
                return self.send_data(app.compute.cancel(match[1]))
            if path == '/api/model-catalog/lookup':
                if set(data) != {'tag'}:
                    raise ValueError('Indica únicamente la etiqueta que quieres consultar.')
                return self.send_data(app.downloads.lookup(data['tag']))
            if path == '/api/models/pull':
                if set(data) != {'model'}:
                    raise ValueError('Indica únicamente el modelo del catálogo.')
                with app.lock:
                    app.compute.guard()
                    return self.send_data(app.downloads.start(data['model']), 202)
            match = re.fullmatch(r'/api/model-downloads/([a-f0-9]{32})/cancel', path)
            if match:
                if data:
                    raise ValueError('Cancelar una descarga no admite parámetros.')
                return self.send_data(app.downloads.cancel(match[1]))
            if path == '/api/project/memory':
                memo = data.get('memory')
                if not isinstance(memo, str) or len(memo) > 2500 or '\x00' in memo:
                    raise ValueError('Escribe hasta 2.500 caracteres para la memoria.')
                with app.lock:
                    project = app.project(data.get('project'))
                    entry = next(item for item in app.config['projects'] if item['id'] == project['id'])
                    entry['memory'] = memo
                    app.save_config()
                return self.send_data({'memory': memo})
            if path == '/api/project/preview':
                from project_operations import create_preview
                return self.send_data(create_preview(app, data.get('project'), data.get('path', ''), session))
            if path == '/api/project/sqlite':
                from project_operations import sqlite_read
                ws = app.workspace(data.get('project'), readonly=True)
                value = sqlite_read(ws, data.get('path', ''), data.get('sql'))
                if data.get('format') in {'csv', 'xlsx'}:
                    return self.send_data(app.export_response(
                        {'title': 'Consulta SQLite', 'content': '', 'format': data['format'],
                         'rows': [value['columns'], *value['rows']]}))
                return self.send_data(value)
            if path == '/api/project/file-action':
                from project_operations import manage_file
                with app.lock:
                    if app.active_job and not app.jobs[app.active_job].done:
                        raise ValueError('Espera a que termine la tarea.')
                    ws = app.workspace(data.get('project'))
                    result = manage_file(ws, data.get('action'), data.get('path'),
                                         data.get('sha256'), data.get('destination'))
                return self.send_data(result)
            if path == '/api/project':
                return self.send_data({'project': app.select_project(data.get('path', ''))})
            if path == '/api/project/new':
                name = data.get('name', '')
                if not isinstance(name, str) or not safe_component(name) or len(name) > 100:
                    raise ValueError('Escribe un nombre de carpeta, sin barras ni ..')
                parent = Path(data.get('parent') or app.documents).expanduser().resolve(strict=True)
                if not parent.is_dir():
                    raise ValueError('La carpeta padre no existe.')
                # Parent selection is an explicit UI action, separate from model operations.
                if str(parent).startswith(('/etc', '/usr', '/proc', '/sys', '/dev', '/bin')):
                    raise ValueError('Elige una carpeta dentro de tus documentos.')
                child = parent / name
                child.mkdir(exist_ok=False)
                return self.send_data({'project': app.select_project(str(child))})
            if path == '/api/upload':
                return self.send_data(app.upload(data))
            if path == '/api/integrations':
                return self.send_data(app.update_integrations(data))
            if path == '/api/web/diagnose':
                if data:
                    raise ValueError('El diagnóstico usa consultas públicas de prueba y no acepta contenido del proyecto.')
                return self.send_data(app.web_diagnose())
            if path == '/api/project/checkpoint':
                return self.send_data(app.checkpoint(data.get('project')))
            if path == '/api/project/import':
                return self.send_data(app.import_project(data))
            if path == '/api/conversation/import':
                return self.send_data(app.import_conversation(data))
            if path == '/api/export':
                return self.send_data(app.export_response(data))
            if path == '/api/models/probe':
                return self.send_data(app.start_probe(data), 202)
            match = re.fullmatch(r'/api/model-probes/([a-f0-9]{32})/cancel', path)
            if match:
                probe = app.probes.get(match[1])
                if not probe:
                    raise ValueError('La prueba ya no está disponible.')
                probe['stop'].set()
                return self.send_data({'ok': True})
            if path == '/api/restore':
                with app.lock:
                    if app.active_job and not app.jobs[app.active_job].done:
                        raise ValueError('Detén la tarea antes de restaurar un archivo.')
                    return self.send_data(app.workspace(data.get('project')).restore(data.get('change_id')))
            if path == '/api/file':
                if app.active_job and not app.jobs[app.active_job].done:
                    raise ValueError('Espera a que termine la tarea antes de guardar una edición manual.')
                ws = app.workspace(data.get('project'))
                expected = data.get('expected_sha256')
                if not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected):
                    raise ValueError('Abre el archivo de nuevo antes de guardar.')
                return self.send_data(ws._write(data.get('path', ''), data.get('content'), expected_sha256=expected))
            if path == '/api/run':
                return self.send_data(app.start_run(data), 202)
            match = re.fullmatch(r'/api/jobs/([a-zA-Z0-9_-]+)/cancel', path)
            if match:
                job = app.jobs.get(match[1])
                if not job:
                    raise ValueError('La tarea no existe.')
                job.stop.set()
                job.emit({'type': 'status', 'phase': 'cancelling', 'text': 'Deteniendo la tarea…'})
                return self.send_data({'ok': True})
            match = re.fullmatch(r'/api/conversations/([a-zA-Z0-9_-]+)/delete', path)
            if match:
                if app.active_job and app.jobs[app.active_job].conversation_id == match[1]:
                    raise ValueError('Detén la tarea antes de eliminar la conversación.')
                app.conversation_path(match[1]).unlink()
                return self.send_data({'ok': True})
            return self.fail('Ruta no encontrada.', 404)
        except (ValueError, KeyError, TypeError, OSError, OllamaError) as exc:
            return self.fail(exc)
        except (BrokenPipeError, ConnectionResetError):
            return


def diagnose(client, state_dir):
    from desktop_features import _ddgs_installed
    report = {'studio_version': VERSION, 'python': sys.version.split()[0], 'python_executable': sys.executable, 'ollama_url': client.base_url, 'state_directory': str(state_dir), 'bwrap': bool(shutil.which('bwrap')), 'pdftotext': bool(shutil.which('pdftotext')), 'tesseract': bool(shutil.which('tesseract')), 'pdftoppm': bool(shutil.which('pdftoppm')), 'pdfinfo': bool(shutil.which('pdfinfo')), 'web_ddgs': _ddgs_installed(), 'node': bool(shutil.which('node')), 'php': bool(shutil.which('php')), 'nvidia_smi': bool(shutil.which('nvidia-smi')), 'hardware': HardwareMonitor().sample()}
    try:
        report['ollama'] = client.json('/api/version')
        report['models'] = [{'name': m.get('name'), 'bytes': m.get('size')} for m in client.json('/api/tags').get('models', [])]
    except OllamaError as exc:
        report['error'] = str(exc)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='Ollama Studio ' + VERSION + ' — agente local para tus proyectos')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--ollama', default='http://127.0.0.1:11434')
    parser.add_argument('--data-dir', default=str(INSTALL_ROOT / '.portable/data' if (INSTALL_ROOT / 'PORTABLE').is_file() else Path.home() / '.local' / 'share' / 'ollama-studio-v3'))
    parser.add_argument('--workdir', help='Carpeta inicial del proyecto (opcional)')
    parser.add_argument('--open', action='store_true', help='Abrir el navegador al iniciar')
    parser.add_argument('--diagnose', action='store_true', help='Mostrar diagnóstico sin modificar proyectos')
    parser.add_argument('--compute-fd', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (INSTALL_ROOT / 'PORTABLE').is_file() and os.environ.get('STUDIO_PORTABLE_ROOT') != str(INSTALL_ROOT) and not args.diagnose:
        parser.error('Esta edición usa su entorno privado. Inicia con bash INICIAR.sh; no ejecutes el servidor Python directamente.')
    compute_paths = compute_channel = target = None
    if args.compute_fd is not None and not args.diagnose:
        from portable_runtime import layout, private_engine
        compute_paths = layout(INSTALL_ROOT, create=False)
        if Path(args.data_dir).resolve() != compute_paths['data']:
            parser.error('El selector requiere los datos de la instalación privada.')
        compute_channel = ComputeChannel.inherited(args.compute_fd)

        def target():
            return private_engine(compute_paths)

    client = OllamaClient(args.ollama, private_target=target)
    if args.diagnose:
        diagnose(client, args.data_dir)
        return
    if not 1024 <= args.port <= 65535:
        parser.error('Usa un puerto entre 1024 y 65535.')
    app = App(args.data_dir, client, args.workdir, compute_paths=compute_paths, compute_channel=compute_channel)
    server = None
    for candidate in range(args.port, min(args.port + 20, 65536)):
        try:
            server = Server(('127.0.0.1', candidate), app)
            break
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                print(f'No se pudo iniciar el servidor local: {exc}', file=sys.stderr)
                raise SystemExit(1)
    if server is None:
        print('No hay un puerto libre en el rango solicitado. Cierra la versión anterior o elige --port 8800.', file=sys.stderr)
        raise SystemExit(1)
    port = server.server_address[1]
    if port != args.port:
        print(f'El puerto {args.port} estaba ocupado. Esta versión abrió el puerto {port}.', flush=True)
    app.resume_pending()
    url = f'http://127.0.0.1:{port}'
    print(f'\nOllama Studio {VERSION}\nAbre {url}\nCarpeta: {app.project()["path"]}\nPara cerrar: Ctrl+C\n', flush=True)
    try:
        with server.sessions.local_access(url):
            if args.open:
                threading.Thread(target=lambda: webbrowser.open(server.sessions.launch_url(url)), daemon=True).start()
            server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print('\nCerrando Ollama Studio…')
    finally:
        for job in app.jobs.values():
            job.stop.set()
        for probe in app.probes.values():
            probe['stop'].set()
        app.downloads.close()
        app.compute.close()
        server.server_close()


if __name__ == '__main__':
    main()
