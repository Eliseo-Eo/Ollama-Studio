"""Conservative routing of an explicit news request to the research pipeline.

No model decides whether local content may be sent to a search engine. Requests
with selected files or attachments remain in the existing local agent path.
"""
from __future__ import annotations

import re
import unicodedata


def is_greeting(prompt):
    """Only route stand-alone greetings; a greeting followed by a task is a request."""
    text = ''.join(c for c in unicodedata.normalize('NFKD', prompt.casefold())
                   if not unicodedata.combining(c))
    words = ' '.join(re.findall(r'\w+', text))
    return bool(re.fullmatch(
        r'(?:hola|buen dia|buenos dias|buenas(?: tardes| noches)?|que tal|como estas|hello|hi)'
        r'(?: (?:que tal|como estas|buen dia|buenos dias|buenas tardes|buenas noches))?',
        words))


def infer_news_research(prompt, *, mode, web_enabled, has_local_sources=False):
    if mode not in {'agent', 'chat'} or not web_enabled or has_local_sources:
        return None
    text = ''.join(c for c in unicodedata.normalize('NFKD', prompt.casefold())
                   if not unicodedata.combining(c))
    if not re.search(r'\bnoticias\b', text):
        return None
    # Only an explicit leading command may opt into this specialized pipeline.
    # Quoted examples, local filenames, and capability questions stay with the
    # ordinary agent. The visible research mode is always available explicitly.
    if not re.match(r'^(?:por favor[,\s]+)?(?:busca(?:r|me)?|investiga(?:r)?|encuentra|dame|traeme|muestrame|lista(?:me)?|recopila)\b', text.strip()):
        return None
    if re.search(r'\bsin (?:internet|navegar|buscar)|\bno (?:busques|buscar|navegues|consultes|uses|utilices)\b', text):
        return None
    if re.search(r'\b(?:ejemplo|redactar|redacta|frase|sintaxis|adjuntos?|archivos?|documentos?)\b|[\w-]+\.(?:txt|md|pdf|docx?|xlsx?|csv|json|py|php|jsx?|tsx?|html)\b', text):
        return None
    # Source-code/project instructions must retain the full workspace toolset.
    if re.search(r'\b(?:programa|programar|codigo|script|funcion|clase|rss|api|html|javascript|python|cobol|proyecto|carpeta|aplicacion|webapp)\b', text):
        return None
    if re.search(r'\b(?:puedes|sabes|capaz|capacidad)\b', text):
        return None
    number = re.search(r'\b(\d{1,3})\s+(?:(?:ultimas|principales|nuevas|diferentes|recientes)\s+)?noticias?\b', text)
    count = int(number.group(1)) if number else 5
    if count > 10 or count < 1:
        # The UI has a clear bounded 1–10 control. Never silently turn 20 into 10.
        raise ValueError('Una investigación admite de 1 a 10 noticias. Divide la búsqueda en varias tareas o elige el modo Investigar.')
    words = {'una': 1, 'dos': 2, 'tres': 3, 'cuatro': 4, 'cinco': 5,
             'seis': 6, 'siete': 7, 'ocho': 8, 'nueve': 9, 'diez': 10}
    for word, value in words.items():
        if re.search(r'\b' + word + r'\s+(?:(?:ultimas|principales|recientes)\s+)?noticias?\b', text):
            count = value
            break
    period = 'any'
    if re.search(r'\b(?:hoy|del dia|este dia)\b', text):
        period = 'today'
    elif re.search(r'\b(?:mes|30 dias|treinta dias)\b', text):
        period = 'month'
    elif re.search(r'\b(?:semana|7 dias|siete dias|ultimas|recientes)\b', text):
        period = 'week'
    exports = []
    if mode == 'agent' and not re.search(r'\b(?:sin|no|ni)\b', text):
        # A topic such as Microsoft Excel is not permission to create a file.
        # Keep automatic exports deliberately narrow; the explicit research
        # controls cover all other cases without guessing at negation scope.
        formats = re.findall(r'\b(?:en|como|formato)\s+(?:formato\s+)?((?:pdf|excel|xlsx)(?:\s*(?:y|e|o|,|\+)\s*(?:pdf|excel|xlsx))*)\b', text)
        requested_formats = ' '.join(formats)
        if re.search(r'\bpdf\b', requested_formats):
            exports.append('pdf')
        if re.search(r'\b(?:excel|xlsx)\b', requested_formats):
            exports.append('xlsx')
    return {'kind': 'news', 'count': count, 'period': period,
            'timezone': 'America/Mexico_City', 'export_formats': exports}
