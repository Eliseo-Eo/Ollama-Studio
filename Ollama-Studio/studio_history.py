"""Índice derivado de metadatos que conserva la compatibilidad con historiales JSON."""
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import unicodedata

_ID = re.compile(r'^[a-zA-Z0-9_-]{1,80}$')


def _search_key(value):
    normalized = unicodedata.normalize('NFKD', value.casefold())
    return ''.join(c for c in normalized if not unicodedata.combining(c))


def _sort_key(item):
    return item['updated_at'], item['id']


def _signature(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def _cursor_key(cursor):
    if not cursor:
        return None
    try:
        if len(cursor) > 150:
            raise ValueError()
        timestamp, ident = json.loads(cursor)
        if type(timestamp) not in (float, int) or not math.isfinite(timestamp) or not _ID.fullmatch(ident):
            raise ValueError()
        return timestamp, ident
    except (ValueError, TypeError, OverflowError):
        raise ValueError('Cursor de historial inválido. Vuelve a la primera página.') from None


class ConversationIndex:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = threading.Lock()
        self.cache = {}

    def _refresh(self):
        # Atomic replacements, legacy files, direct edits and deletions are detected
        # without reparsing transcript text during further queries.
        current = {}
        for path in self.directory.glob('*.json'):
            if not _ID.fullmatch(path.stem):
                continue
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                signature = _signature(info)
                previous = self.cache.get(path.name)
                if previous and previous[0] == signature:
                    current[path.name] = previous
                    continue
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, encoding='utf-8') as source:
                    if _signature(os.fstat(source.fileno())) != signature:
                        continue
                    value = json.load(source)
                item = {'id': path.stem, 'title': 'Nueva tarea', 'project_id': None, 'updated_at': 0}
                if not isinstance(value, dict) or value.get('id') != path.stem:
                    continue
                for key in ('title', 'project_id'):
                    if isinstance(value.get(key), str):
                        item[key] = value[key]
                stamp = value.get('updated_at')
                if type(stamp) in (int, float) and math.isfinite(stamp):
                    item['updated_at'] = stamp
                current[path.name] = signature, item, _search_key(item['title'])
            except (OSError, ValueError, OverflowError):
                continue
        self.cache = current

    def page(self, *, project=None, q='', limit=40, cursor=''):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('El límite del historial debe estar entre 1 y 200.')
        if not isinstance(q, str) or len(q) > 120:
            raise ValueError('La búsqueda debe tener hasta 120 caracteres.')
        query = _search_key(q.strip())
        before = _cursor_key(cursor)
        with self.lock:
            self._refresh()
            items = [item for _, item, title in self.cache.values()
                     if (not project or not item['project_id'] or item['project_id'] == project)
                     and query in title]
        total = len(items)
        ordered = sorted((item for item in items if before is None or _sort_key(item) < before),
                         key=_sort_key, reverse=True)
        result = ordered[:limit]
        next_cursor = json.dumps(_sort_key(result[-1]), separators=(',', ':')) if len(ordered) > limit else None
        return {'conversations': result, 'total': total, 'next_cursor': next_cursor}
