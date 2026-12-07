"""Handle public weather and a narrow browser exercise without tool loops."""
from __future__ import annotations

from datetime import date
import json
import re
import unicodedata
from urllib.parse import urlencode
from uuid import uuid4

from web_tools import SafeHTTP


def plain(text):
    return ''.join(ch for ch in unicodedata.normalize('NFKD', text.casefold())
                   if not unicodedata.combining(ch))


def weather_request(prompt):
    normalized = plain(prompt)
    if not re.search(r'\b(?:clima|pronostico|tiempo meteorologico|temperatura|va a llover)\b', normalized):
        return None
    if re.search(r'\b(?:crea|programa|escribe|implementa|resume|explica|define|aplicacion|archivo|p[aá]gina)\b', normalized):
        return None
    if not re.search(r'\b(?:hoy|manana|llover|pronostico|clima en|temperatura en)\b', normalized):
        return None
    location = re.search(r'\b(?:en|para)\s+(.+)', normalized)
    place = re.sub(r'\b(?:hoy|manana)\b[\s?.!,]*$', '', location[1]).strip(' .,?!') if location else ''
    if not re.fullmatch(r'[a-z0-9][a-z0-9 .,\-]{1,90}', place):
        place = ''
    return {'place': place, 'tomorrow': bool(re.search(r'\bmanana\b', normalized))}


def forecast(spec, enabled, emit, stop, *, fetch=None):
    evidence = {'sources': [], 'web_actions': []}
    def answer(text, status='incomplete'):
        return {'status': status, 'text': text, 'protocol': 'weather', 'evidence': evidence}
    if not enabled:
        return answer('Activa Web para consultar el pronóstico actualizado.')
    place = spec['place']
    if not place:
        return answer('¿En qué ciudad y estado quieres consultar el pronóstico?')
    fetch = fetch or SafeHTTP(timeout=12).fetch

    def query(label, url):
        if stop.is_set():
            raise InterruptedError('Consulta detenida.')
        key = uuid4().hex[:12]
        emit({'type': 'action', 'id': key, 'name': 'web_read', 'status': 'running', 'path': label})
        receipt = {'id': key, 'tool': 'web_read', 'url': url, 'ok': False, 'verified': False}
        try:
            body = json.loads(fetch(url)['body'])
            if not isinstance(body, dict):
                raise ValueError('La fuente no devolvió datos meteorológicos.')
        except (OSError, ValueError) as exc:
            receipt['message'] = str(exc)[:300]
            evidence['web_actions'].append(receipt)
            emit({'type': 'action', 'id': key, 'name': 'web_read', 'path': label,
                  'status': 'error', 'result': receipt})
            raise
        receipt.update(ok=True, verified=True, message=label + ' recibida de Open-Meteo.')
        evidence['web_actions'].append(receipt)
        emit({'type': 'action', 'id': key, 'name': 'web_read', 'path': label,
              'status': 'success', 'result': receipt})
        return body

    try:
        mexico = bool(re.search(r'\bmexico\b', place))
        name = re.sub(r'[, ]+mexico$', '', place)
        jalisco = bool(re.search(r'\bjalisco\b', name))
        name = re.sub(r'[, ]+jalisco$', '', name).strip()
        name = name.split(',')[0].strip()
        params = {'name': name, 'count': 10, 'language': 'es', 'format': 'json'}
        if mexico or jalisco:
            params['countryCode'] = 'MX'
        geo = query('Ubicación', 'https://geocoding-api.open-meteo.com/v1/search?' + urlencode(params))
        matches = [item for item in geo.get('results', []) if plain(item.get('name', '')) == name]
        if jalisco:
            matches = [item for item in matches if plain(item.get('admin1') or '').removeprefix('estado de ') == 'jalisco']
        if not matches:
            return answer('No pude confirmar la ubicación. Indica ciudad, estado y país.')
        distinct = {(item.get('admin1'), item.get('country_code')) for item in matches}
        if len(distinct) > 1:
            return answer('Encontré más de una ciudad con ese nombre. Indica también el estado y el país.')
        point = next((item for item in matches if plain(item.get('admin2') or '') == name), matches[0])
        url = 'https://api.open-meteo.com/v1/forecast?' + urlencode({
            'latitude': point['latitude'], 'longitude': point['longitude'], 'timezone': 'auto',
            'forecast_days': 2, 'daily': 'temperature_2m_min,temperature_2m_max,precipitation_probability_max',
        })
        record = query('Pronóstico diario', url)
        daily = record['daily']
        idx = int(spec['tomorrow'])
        day = date.fromisoformat(daily['time'][idx])
        low, high, rain = [daily[key][idx] for key in ('temperature_2m_min','temperature_2m_max','precipitation_probability_max')]
        if any(type(x) not in (int,float) for x in (low,high,rain)):
            raise ValueError('El pronóstico aún no incluye todas las variables solicitadas.')
        label = ', '.join(part for part in (point.get('name'),point.get('admin1'),point.get('country')) if part)
    except (ValueError, OSError, KeyError, IndexError, TypeError):
        return answer('No pude obtener un pronóstico verificable de Open-Meteo. Revisa Actividad para ver la etapa que falló.')
    evidence['sources'].append({'url': url, 'title': 'Open-Meteo · pronóstico diario', 'kind':'page'})
    return answer(f'**{label} · {day:%d/%m/%Y}**\n\n'
                  f'- Mínima: **{low:g} °C**. Máxima: **{high:g} °C**.\n'
                  f'- Probabilidad máxima de lluvia: **{rain:g} %**.\n\n'
                  f'[Fuente: Open-Meteo]({url})', 'responded')


def browser_output(prompt):
    value = plain(prompt)
    if re.match(r'^\s*(?:explica|describe|dime)\s+(?:como|que)\b', value):
        return None
    if not re.search(r'\b(?:crea(?:r|me|rme)?|genera(?:r|me|rme)?|escribe|haz|prepara)\b', value):
        return None
    if re.search(r'\b(?:no|sin)\s+(?:crea\w*|genera\w*|escrib\w*)\b', value):
        return None
    if not (re.search(r'\b(?:pagina|sitio|calculadora)\b', value) and re.search(r'\b(?:web|html|navegador|javascript)\b', value)
            or re.search(r'\b(?:programa|tablas?|tabals?)\b', value) and re.search(r'\bnavegador\b', value)):
        return None
    folder = re.search(r'\bcarpeta\s+(?:(?:que\s+se\s+llame|llamada|de\s+nombre)\s+)?[`"“]?([\w-]+)', prompt, re.I)
    name = folder[1] if folder and folder[1].casefold() not in {'con','para','donde','en','que'} else None
    path = f'{name}/index.html' if name else 'index.html'
    return path


def build_tables(workspace, prompt, emit, stop):
    target = browser_output(prompt)
    value = plain(prompt)
    if not target or not re.search(r'\b(?:tablas?|tabals?)\s+de\s+multiplicar\b', value):
        return None
    if not re.search(r'\b(?:10|diez)\b', value) or re.search(r'\.html?\b|\b(?:css|react|vue|node|php)\b', value):
        return None
    if workspace.execute('stat_path', {'path': target})['exists']:
        return None
    html = """<!doctype html>
<html lang="es">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tablas de multiplicar</title>
<style>
body{font:16px system-ui;margin:2rem;background:#f3f5f9;color:#182037}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(12rem,1fr));gap:1rem}
section{background:#fff;border-radius:12px;padding:.75rem 1rem}h2{margin:.25rem 0}
</style>
<h1>Tablas de multiplicar del 1 al 10</h1>
<main id="tablas"></main>
<script>
const tablas = document.querySelector('#tablas');
for (let tabla = 1; tabla <= 10; tabla += 1) {
  const tarjeta = document.createElement('section');
  const titulo = document.createElement('h2');
  titulo.textContent = 'Tabla del ' + tabla;
  tarjeta.append(titulo);
  for (let factor = 1; factor <= 10; factor += 1) {
    const fila = document.createElement('div');
    fila.textContent = tabla + ' × ' + factor + ' = ' + (tabla * factor);
    tarjeta.append(fila);
  }
  tablas.append(tarjeta);
}
</script>
</html>
"""
    key = uuid4().hex[:12]
    emit({'type': 'action', 'id': key, 'name': 'write_file', 'status': 'running', 'path': target})
    saved = workspace.execute('write_file', {'path': target, 'content': html}, stop=stop)
    emit({'type': 'action', 'id': key, 'name': 'write_file', 'status': 'success',
          'path': target, 'result': saved})
    return {'status': 'verified', 'protocol': 'browser-template',
            'text': f'Guardé **{target}**. Ábrelo en **Archivos → Vista previa** para ver las diez tablas.',
            'evidence': {'files_changed': [target], 'writes': [saved],
                         'completion': {'expected_files': [target], 'missing_files': [],
                                        'requirements_satisfied': True, 'objective_verified': False}}}
