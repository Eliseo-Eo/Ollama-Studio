"""Small, validated preferences stored with the application's private data."""
from __future__ import annotations

import json
import math
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def advanced_generation(value):
    clean = {}
    limits = {'top_k': (1, 200), 'seed': (0, 2**31-1), 'num_thread': (1, 256),
              'keep_alive_seconds': (0, 600), 'top_p': (.1, 1), 'repeat_penalty': (.5, 2)}
    for key, (low, high) in limits.items():
        if key not in value:
            continue
        number = value[key]
        kinds = (int, float) if key in {'top_p', 'repeat_penalty'} else (int,)
        if type(number) not in kinds or not low <= number <= high:
            raise ValueError(f'Ajuste de inferencia inválido: {key}.')
        clean[key] = min(number, os.cpu_count() or 1) if key == 'num_thread' else number
    return clean


def ollama_options(options):
    return {key: options[key] for key in ('top_p', 'top_k', 'repeat_penalty', 'seed', 'num_thread') if key in options}


def validate_preferences(value):
    if not isinstance(value, dict) or len(json.dumps(value, ensure_ascii=False).encode()) > 32768:
        raise ValueError('Las preferencias deben ser un objeto de hasta 32 KiB.')
    result = {}
    for key, choices in {'theme': {'light', 'dark'}, 'fontSize': {'normal', 'large', 'larger'},
                         'profile': {'custom', 'efficient', 'balanced', 'context', 'performance'}}.items():
        if key in value:
            if not isinstance(value[key], str) or value[key] not in choices:
                raise ValueError(f'Preferencia inválida: {key}.')
            result[key] = value[key]
    if 'monitor_interval' in value:
        interval = value['monitor_interval']
        if type(interval) is not int or interval not in (0, 1, 3, 5):
            raise ValueError('Selecciona un intervalo de monitor de 1, 3 o 5 segundos, o pausa la vista.')
        result['monitor_interval'] = interval
    if 'monitor_history' in value:
        if type(value['monitor_history']) is not bool:
            raise ValueError('El historial del monitor debe estar activado o desactivado.')
        result['monitor_history'] = value['monitor_history']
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
        clean = advanced_generation(options)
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
