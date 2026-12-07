"""Small, validated preferences stored with the application's private data."""
from __future__ import annotations

import json
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def validate_preferences(value):
    if not isinstance(value, dict) or len(json.dumps(value, ensure_ascii=False).encode()) > 32768:
        raise ValueError('Las preferencias deben ser un objeto de hasta 32 KiB.')
    result = {}
    for key, choices in {'theme': {'light', 'dark'}, 'fontSize': {'normal', 'large', 'larger'},
                         'profile': {'custom', 'efficient', 'balanced', 'context'}}.items():
        if key in value:
            if not isinstance(value[key], str) or value[key] not in choices:
                raise ValueError(f'Preferencia inválida: {key}.')
            result[key] = value[key]
    if 'model' in value:
        name = value['model']
        if not isinstance(name, str) or len(name) > 200 or any(ord(c) < 32 for c in name):
            raise ValueError('Nombre de modelo inválido.')
        result['model'] = name
    if 'favoriteModels' in value:
        favorites = value['favoriteModels']
        if not isinstance(favorites, list) or len(favorites) > 200 or any(
                not isinstance(s, str) or not s or len(s) > 200 or any(ord(c) < 32 for c in s)
                for s in favorites):
            raise ValueError('La lista de favoritos no es válida.')
        result['favoriteModels'] = list(dict.fromkeys(favorites))
    if 'options' in value:
        options = value['options']
        if not isinstance(options, dict):
            raise ValueError('Los ajustes de generación deben ser un objeto.')
        clean = {}
        for key, low, high in [('num_ctx', 2048, 131072), ('num_predict', 128, 32768), ('max_steps', 1, 48)]:
            if key in options:
                n = options[key]
                if isinstance(n, bool) or not isinstance(n, int) or not low <= n <= high:
                    raise ValueError(f'{key} debe estar entre {low} y {high}.')
                clean[key] = n
        if 'temperature' in options:
            n = options['temperature']
            if isinstance(n, bool) or not isinstance(n, (float, int)) or not math.isfinite(n) or not 0 <= n <= 2:
                raise ValueError('La temperatura debe estar entre 0 y 2.')
            clean['temperature'] = n
        for key, choices in {'protocol': {'auto', 'native', 'json'},
                             'think': {'auto', 'off', 'on', 'low', 'medium', 'high', 'max'}}.items():
            if key in options:
                if not isinstance(options[key], str) or options[key] not in choices:
                    raise ValueError(f'Ajuste inválido: {key}.')
                clean[key] = options[key]
        if 'allow_tests' in options:
            if not isinstance(options['allow_tests'], bool):
                raise ValueError('Permitir pruebas debe ser verdadero o falso.')
            clean['allow_tests'] = options['allow_tests']
        result['options'] = clean
    if 'research' in value:
        research = value['research']
        if not isinstance(research, dict):
            raise ValueError('La configuración de investigación no es válida.')
        kind, period = research.get('kind', 'news'), research.get('period', 'today')
        count, zone = research.get('count', 5), research.get('timezone', 'America/Mexico_City')
        formats = research.get('export_formats', [])
        if not isinstance(kind, str) or kind not in {'news', 'general'} or not isinstance(period, str) or period not in {'today', 'week', 'month', 'any'}:
            raise ValueError('Tipo o periodo de investigación inválido.')
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 10:
            raise ValueError('Elige de 1 a 10 fuentes.')
        try:
            if not isinstance(zone, str) or len(zone) > 80:
                raise ValueError()
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError('Zona horaria desconocida.') from exc
        if not isinstance(formats, list) or any(not isinstance(f, str) or f not in {'pdf', 'xlsx'} for f in formats):
            raise ValueError('Formato de investigación inválido.')
        result['research'] = {'kind': kind, 'period': period, 'count': count, 'timezone': zone,
                              'export_formats': list(dict.fromkeys(formats))}
    # Model probes already have their own server-side journal. Never accept
    # client-provided success receipts as if the server had verified them.
    return result
