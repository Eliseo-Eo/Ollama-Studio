"""Local document export, with optional bundled-font Unicode PDF support.

render_document returns bytes; it never accepts a filesystem path or performs
network requests. DOCX/XLSX are real OpenXML packages, PDF is a paginated PDF
using standard fonts for Latin text and embedded fonts for Unicode text.
"""
from __future__ import annotations

import csv
from contextvars import ContextVar
import io
import json
import math
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET

MAX_CHARS = 250_000
MAX_ROWS = 10_000
MAX_COLUMNS = 64
MAX_CELLS = 100_000
MAX_PAGES = 100
MAX_BYTES = 15 * 1024 * 1024
_PDF_METRICS = ContextVar('studio_pdf_metrics', default=None)
MIME_TYPES = {
    'txt': 'text/plain; charset=utf-8',
    'md': 'text/markdown; charset=utf-8',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'pdf': 'application/pdf',
    'csv': 'text/csv; charset=utf-8',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
P = 'http://schemas.openxmlformats.org/package/2006/relationships'
S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
C = 'http://schemas.openxmlformats.org/package/2006/content-types'
XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'
ET.register_namespace('w', W)
ET.register_namespace('r', R)


def _text(value, label='contenido'):
    if not isinstance(value, str):
        raise ValueError(f'El {label} debe ser texto.')
    if len(value) > MAX_CHARS:
        raise ValueError('El documento supera 250,000 caracteres; divídelo en varios archivos.')
    if any((ord(c) < 32 and c not in '\n\r\t') or 0xD800 <= ord(c) <= 0xDFFF or ord(c) in {0xFFFE, 0xFFFF} for c in value):
        raise ValueError('El texto contiene caracteres de control o Unicode inválido.')
    return value.replace('\r\n', '\n').replace('\r', '\n')


def _xml(node):
    return ET.tostring(node, encoding='utf-8', xml_declaration=True)


def _zip(parts):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            info = zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    return output.getvalue()


def _relations(items):
    root = ET.Element('Relationships', xmlns=P)
    for ident, kind, target in items:
        ET.SubElement(root, 'Relationship', Id=ident, Type=R + '/' + kind, Target=target)
    return _xml(root)


def _types(items):
    root = ET.Element('Types', xmlns=C)
    ET.SubElement(root, 'Default', Extension='rels', ContentType='application/vnd.openxmlformats-package.relationships+xml')
    ET.SubElement(root, 'Default', Extension='xml', ContentType='application/xml')
    for part, kind in items:
        ET.SubElement(root, 'Override', PartName='/' + part, ContentType=kind)
    return _xml(root)


def _plain_inline(text):
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1 (\2)', text)
    text = re.sub(r'\*\*([^*]+)\*\*', r'\1', text)
    text = re.sub(r'`([^`]+)`', r'\1', text)
    text = re.sub(r'(?<!\*)\*([^*\n]+)\*(?!\*)', r'\1', text)
    return text


def _inline(text):
    """Small, predictable Markdown subset. Everything else stays visible text."""
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1 (\2)', text)
    result = []
    position = 0
    for match in re.finditer(r'\*\*([^*]+)\*\*|`([^`]+)`|(?<!\*)\*([^*\n]+)\*(?!\*)', text):
        if match.start() > position:
            result.append((text[position:match.start()], 'regular'))
        kind = 'bold' if match.group(1) is not None else 'code' if match.group(2) is not None else 'italic'
        result.append((next(g for g in match.groups() if g is not None), kind))
        position = match.end()
    if position < len(text):
        result.append((text[position:], 'regular'))
    return result or [('', 'regular')]


def _table_cells(line):
    value = line.strip().strip('|')
    return [cell.strip().replace('\\|', '|') for cell in re.split(r'(?<!\\)\|', value)]


def _table_separator(line):
    return '|' in line and all(re.fullmatch(r':?-{3,}:?', cell) for cell in _table_cells(line))


def parse_blocks(content, max_table_columns=12):
    """Parse headings, paragraphs, lists, fenced code and Markdown tables."""
    lines = content.split('\n')
    blocks = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        fence = re.match(r'^\s*(```|~~~)(.*)$', line)
        if fence:
            code = []
            index += 1
            while index < len(lines) and not lines[index].lstrip().startswith(fence.group(1)):
                code.append(lines[index])
                index += 1
            if index < len(lines):
                index += 1
            blocks.append({'kind': 'code', 'text': '\n'.join(code)})
            continue
        heading = re.match(r'^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$', line)
        if heading:
            blocks.append({'kind': 'heading', 'level': min(len(heading.group(1)), 3), 'text': heading.group(2)})
            index += 1
            continue
        if '|' in line and index + 1 < len(lines) and _table_separator(lines[index + 1]):
            rows = [_table_cells(line)]
            index += 2
            while index < len(lines) and lines[index].strip() and '|' in lines[index]:
                rows.append(_table_cells(lines[index]))
                index += 1
            width = max(map(len, rows))
            if width > max_table_columns:
                if max_table_columns == 12:
                    raise ValueError('La tabla tiene más de 12 columnas. Expórtala como XLSX o divídela para el documento.')
                raise ValueError(f'La tabla supera {max_table_columns} columnas; divide los datos entre varios archivos.')
            blocks.append({'kind': 'table', 'rows': [row + [''] * (width - len(row)) for row in rows]})
            continue
        item = re.match(r'^\s{0,8}([-*+]|\d+[.)])\s+(.+)$', line)
        if item:
            numbered = item.group(1)[0].isdigit()
            items = []
            start = int(re.match(r'\d+', item.group(1)).group()) if numbered else 1
            while index < len(lines):
                match = re.match(r'^\s{0,8}([-*+]|\d+[.)])\s+(.+)$', lines[index])
                if not match or match.group(1)[0].isdigit() != numbered:
                    break
                items.append(match.group(2))
                index += 1
            blocks.append({'kind': 'list', 'numbered': numbered, 'start': start, 'items': items})
            continue
        if re.fullmatch(r'\s*(?:---+|\*\*\*+)\s*', line):
            index += 1
            continue
        paragraph = [line.strip()]
        index += 1
        while index < len(lines) and lines[index].strip():
            next_line = lines[index]
            if re.match(r'^\s{0,3}(?:#{1,6}\s|```|~~~|[-*+]\s|\d+[.)]\s)', next_line):
                break
            if '|' in next_line and index + 1 < len(lines) and _table_separator(lines[index + 1]):
                break
            paragraph.append(next_line.strip())
            index += 1
        blocks.append({'kind': 'paragraph', 'text': ' '.join(paragraph)})
    return blocks


def _col_weights(rows):
    count = max((len(row) for row in rows), default=1)
    maxima = [5.0] * count
    for row in rows[:200]:
        for index, value in enumerate(row):
            maxima[index] = max(maxima[index], min(55.0, len(str(value))))
    weights = [math.sqrt(value) for value in maxima]
    return [value / sum(weights) for value in weights]


def _w(parent, name, attrs=None, text=None):
    item = ET.SubElement(parent, '{' + W + '}' + name,
                         {'{' + W + '}' + key: str(value) for key, value in (attrs or {}).items()})
    if text is not None:
        item.text = text
    return item


def _docx_run(para, text, kind='regular', white=False, size=None):
    run = _w(para, 'r')
    props = _w(run, 'rPr')
    if kind == 'bold':
        _w(props, 'b')
    elif kind == 'italic':
        _w(props, 'i')
    elif kind == 'code':
        _w(props, 'rFonts', {'ascii': 'Courier New', 'hAnsi': 'Courier New'})
    if white:
        _w(props, 'color', {'val': 'FFFFFF'})
    if size:
        _w(props, 'sz', {'val': size})
    pieces = re.split(r'(\n|\t)', text)
    for piece in pieces:
        if piece == '\n':
            _w(run, 'br')
        elif piece == '\t':
            _w(run, 'tab')
        elif piece:
            node = _w(run, 't', text=piece)
            node.set(XML_SPACE, 'preserve')


def _docx_paragraph(parent, text, style=None, *, num_id=None, white=False, header=False, raw=False):
    para = _w(parent, 'p')
    props = _w(para, 'pPr')
    if style:
        _w(props, 'pStyle', {'val': style})
    if num_id:
        num = _w(props, 'numPr')
        _w(num, 'ilvl', {'val': 0})
        _w(num, 'numId', {'val': num_id})
    if header:
        _w(props, 'spacing', {'after': 80, 'before': 80, 'line': 260, 'lineRule': 'auto'})
    for value, kind in ([(text, 'code')] if raw else _inline(text)):
        _docx_run(para, value, 'bold' if header else kind, white=white)
    return para


def _docx_styles():
    root = ET.Element('{' + W + '}styles')
    defaults = _w(root, 'docDefaults')
    rp = _w(_w(defaults, 'rPrDefault'), 'rPr')
    _w(rp, 'rFonts', {'ascii': 'Arial', 'hAnsi': 'Arial', 'cs': 'Arial'})
    _w(rp, 'sz', {'val': 22})
    _w(rp, 'lang', {'val': 'es-MX'})
    for name, label, size, before, after, bold in [
        ('Normal', 'Normal', 22, 0, 140, False),
        ('Title', 'Title', 48, 0, 260, True),
        ('Heading1', 'heading 1', 34, 280, 150, True),
        ('Heading2', 'heading 2', 28, 220, 120, True),
        ('Heading3', 'heading 3', 24, 160, 100, True),
        ('ListParagraph', 'List Paragraph', 22, 0, 90, False),
        ('Code', 'Code', 20, 0, 40, False),
        ('TableText', 'Table Text', 21, 70, 70, False),
    ]:
        style = _w(root, 'style', {'type': 'paragraph', 'styleId': name, **({'default': 1} if name == 'Normal' else {})})
        _w(style, 'name', {'val': label})
        if name != 'Normal':
            _w(style, 'basedOn', {'val': 'Normal'})
        _w(style, 'next', {'val': 'Normal'})
        pp = _w(style, 'pPr')
        _w(pp, 'spacing', {'before': before, 'after': after, 'line': 300, 'lineRule': 'auto'})
        _w(pp, 'widowControl')
        if name.startswith('Heading') or name == 'Title':
            _w(pp, 'keepNext')
            if name.startswith('Heading'):
                _w(pp, 'outlineLvl', {'val': int(name[-1]) - 1})
        if name == 'Code':
            _w(pp, 'shd', {'fill': 'F3F5F8'})
            _w(pp, 'ind', {'left': 140, 'right': 140})
        rp = _w(style, 'rPr')
        _w(rp, 'sz', {'val': size})
        _w(rp, 'color', {'val': '000000'})
        if bold:
            _w(rp, 'b')
        if name == 'Code':
            _w(rp, 'rFonts', {'ascii': 'Courier New', 'hAnsi': 'Courier New'})
    return _xml(root)


def _docx(title, blocks):
    doc = ET.Element('{' + W + '}document')
    body = _w(doc, 'body')
    numbering = ET.Element('{' + W + '}numbering')
    for ident, format_, text in [(0, 'bullet', '•'), (1, 'decimal', '%1.')]:
        abstract = _w(numbering, 'abstractNum', {'abstractNumId': ident})
        level = _w(abstract, 'lvl', {'ilvl': 0})
        _w(level, 'start', {'val': 1})
        _w(level, 'numFmt', {'val': format_})
        _w(level, 'lvlText', {'val': text})
        _w(level, 'lvlJc', {'val': 'left'})
        pp = _w(level, 'pPr')
        _w(pp, 'ind', {'left': 420, 'hanging': 240})
    next_num = 1
    if title:
        _docx_paragraph(body, title, 'Title')
    for block in blocks:
        kind = block['kind']
        if kind in {'paragraph', 'heading'}:
            _docx_paragraph(body, block['text'], 'Heading' + str(block['level']) if kind == 'heading' else 'Normal')
        elif kind == 'list':
            number = _w(numbering, 'num', {'numId': next_num})
            _w(number, 'abstractNumId', {'val': 1 if block['numbered'] else 0})
            if block['numbered']:
                override = _w(number, 'lvlOverride', {'ilvl': 0})
                _w(override, 'startOverride', {'val': block['start']})
            for item in block['items']:
                _docx_paragraph(body, item, 'ListParagraph', num_id=next_num)
            next_num += 1
        elif kind == 'code':
            for line in block['text'].split('\n'):
                _docx_paragraph(body, line or ' ', 'Code', raw=True)
            _docx_paragraph(body, '', 'Normal')
        elif kind == 'table':
            rows = block['rows']
            widths = [round(weight * 10080) for weight in _col_weights(rows)]
            widths[-1] += 10080 - sum(widths)
            table = _w(body, 'tbl')
            props = _w(table, 'tblPr')
            _w(props, 'tblW', {'w': 10080, 'type': 'dxa'})
            _w(props, 'tblLayout', {'type': 'fixed'})
            borders = _w(props, 'tblBorders')
            for edge in ['top', 'left', 'bottom', 'right', 'insideH', 'insideV']:
                _w(borders, edge, {'val': 'single', 'sz': 5, 'color': 'D9D9D9'})
            margins = _w(props, 'tblCellMar')
            for side in ['top', 'left', 'bottom', 'right']:
                _w(margins, side, {'w': 120, 'type': 'dxa'})
            grid = _w(table, 'tblGrid')
            for width in widths:
                _w(grid, 'gridCol', {'w': width})
            for row_index, row in enumerate(rows):
                tr = _w(table, 'tr')
                rowprops = _w(tr, 'trPr')
                if row_index == 0:
                    _w(rowprops, 'tblHeader')
                    _w(rowprops, 'cantSplit')
                for col, value in enumerate(row):
                    cell = _w(tr, 'tc')
                    cp = _w(cell, 'tcPr')
                    _w(cp, 'tcW', {'w': widths[col], 'type': 'dxa'})
                    _w(cp, 'vAlign', {'val': 'center'})
                    _w(cp, 'shd', {'fill': '183E64' if row_index == 0 else 'F2F6FA' if row_index % 2 == 0 else 'FFFFFF'})
                    _docx_paragraph(cell, str(value), 'TableText', white=row_index == 0, header=row_index == 0)
            _docx_paragraph(body, '', 'Normal')
    section = _w(body, 'sectPr')
    _w(section, 'footerReference', {'type': 'default'}).set('{' + R + '}id', 'rIdFooter')
    _w(section, 'pgSz', {'w': 12240, 'h': 15840})
    _w(section, 'pgMar', {'top': 1080, 'right': 1080, 'bottom': 1080, 'left': 1080, 'header': 360, 'footer': 420})
    footer = ET.Element('{' + W + '}ftr')
    para = _w(footer, 'p')
    pp = _w(para, 'pPr')
    _w(pp, 'jc', {'val': 'right'})
    _docx_run(para, 'Página ', size=18)
    field = _w(para, 'fldSimple', {'instr': ' PAGE '})
    _docx_run(field, '1', size=18)
    types = [
        ('word/document.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'),
        ('word/styles.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml'),
        ('word/numbering.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml'),
        ('word/footer1.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml'),
    ]
    return _zip({
        '[Content_Types].xml': _types(types),
        '_rels/.rels': _relations([('rIdDocument', 'officeDocument', 'word/document.xml')]),
        'word/document.xml': _xml(doc),
        'word/styles.xml': _docx_styles(),
        'word/numbering.xml': _xml(numbering),
        'word/footer1.xml': _xml(footer),
        'word/_rels/document.xml.rels': _relations([
            ('rIdStyles', 'styles', 'styles.xml'), ('rIdNumbering', 'numbering', 'numbering.xml'), ('rIdFooter', 'footer', 'footer1.xml')]),
    })


# Standard Type 1 font metrics are inserted below at authoring time. They are
# numeric data embedded in the program, not a dependency on reportlab.
_FONT_WIDTHS = {'regular': (278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, 350, 556, 350, 222, 556, 333, 1000, 556, 556, 333, 1000, 667, 333, 1000, 350, 611, 350, 350, 222, 222, 333, 333, 350, 556, 1000, 333, 1000, 500, 333, 944, 350, 500, 667, 278, 333, 556, 556, 556, 556, 260, 556, 333, 737, 370, 556, 584, 333, 737, 333, 400, 584, 333, 333, 333, 556, 537, 278, 333, 333, 365, 556, 834, 834, 834, 611, 667, 667, 667, 667, 667, 667, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278, 722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611, 556, 556, 556, 556, 556, 556, 889, 500, 556, 556, 556, 556, 278, 278, 278, 278, 556, 556, 556, 556, 556, 556, 556, 584, 611, 556, 556, 556, 556, 500, 556, 500), 'bold': (278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584, 350, 556, 350, 278, 556, 500, 1000, 556, 556, 333, 1000, 667, 333, 1000, 350, 611, 350, 350, 278, 278, 500, 500, 350, 556, 1000, 333, 1000, 556, 333, 944, 350, 500, 667, 278, 333, 556, 556, 556, 556, 280, 556, 333, 737, 370, 556, 584, 333, 737, 333, 400, 584, 333, 333, 333, 611, 556, 278, 333, 333, 365, 556, 834, 834, 834, 611, 722, 722, 722, 722, 722, 722, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278, 722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611, 556, 556, 556, 556, 556, 556, 889, 556, 556, 556, 556, 556, 278, 278, 278, 278, 611, 611, 611, 611, 611, 611, 611, 584, 611, 611, 611, 611, 611, 556, 611, 556), 'italic': (278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, 350, 556, 350, 222, 556, 333, 1000, 556, 556, 333, 1000, 667, 333, 1000, 350, 611, 350, 350, 222, 222, 333, 333, 350, 556, 1000, 333, 1000, 500, 333, 944, 350, 500, 667, 278, 333, 556, 556, 556, 556, 260, 556, 333, 737, 370, 556, 584, 333, 737, 333, 400, 584, 333, 333, 333, 556, 537, 278, 333, 333, 365, 556, 834, 834, 834, 611, 667, 667, 667, 667, 667, 667, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278, 722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611, 556, 556, 556, 556, 556, 556, 889, 500, 556, 556, 556, 556, 278, 278, 278, 278, 556, 556, 556, 556, 556, 556, 556, 584, 611, 556, 556, 556, 556, 500, 556, 500), 'code': (600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600, 600)}


def _pdf_bytes(text):
    # Canonical composition covers Spanish accents without degrading characters.
    value = unicodedata.normalize('NFC', text)
    try:
        return value.encode('cp1252')
    except UnicodeEncodeError as exc:
        unsupported = value[exc.start:exc.end]
        points = ', '.join(f'U+{ord(char):04X}' for char in unsupported[:5])
        raise ValueError(f'El PDF básico no puede representar {unsupported!r} ({points}). Usa DOCX, TXT o MD para conservar esos caracteres, o quita los emojis/símbolos no latinos.') from exc


def _pdf_escape(text):
    value = _pdf_bytes(text)
    return b'(' + value.replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)') + b')'


def _width(text, font, size):
    metrics = _PDF_METRICS.get()
    if metrics is not None:
        return metrics.width(text, font, size)
    data = _pdf_bytes(text)
    widths = _FONT_WIDTHS[font]
    return sum(widths[char - 32] if 32 <= char <= 255 else 600 for char in data) * size / 1000


def _wrap(runs, width, size, default='regular', preserve=False):
    lines = []
    current = []
    used = 0.0
    for text, kind in runs:
        font = kind if kind != 'regular' else default
        for part in re.findall(r'\s+|\S+', text.replace('\t', '    ')):
            if part.isspace():
                part = part if preserve else ' '
                if not current and not preserve:
                    continue
            part_width = _width(part, font, size)
            if used + part_width <= width:
                current.append((part, font))
                used += part_width
                continue
            if current:
                lines.append(current)
                current = []
                used = 0
                if part.isspace() and not preserve:
                    continue
            # A long URL/identifier is wrapped character-wise without deletion.
            if part_width > width:
                for char in part:
                    char_width = _width(char, font, size)
                    if used + char_width > width and current:
                        lines.append(current)
                        current = []
                        used = 0
                    current.append((char, font))
                    used += char_width
            else:
                current.append((part, font))
                used = part_width
    if current or not lines:
        lines.append(current)
    return lines


class _PDF:
    width = 612.0
    height = 792.0
    margin = 54.0
    bottom = 54.0

    def __init__(self, title):
        self.title = title
        self.pages = []
        self.commands = []
        self.y = self.height - self.margin
        self.new_page()

    @property
    def body_width(self):
        return self.width - self.margin * 2

    def new_page(self):
        if self.commands:
            self.pages.append(b'\n'.join(self.commands))
        if len(self.pages) >= MAX_PAGES:
            raise ValueError('El PDF supera 100 páginas. Divide el documento.')
        self.commands = []
        self.y = self.height - self.margin
        if self.pages and self.title:
            short = _plain_inline(self.title)
            while _width(short, 'regular', 8) > self.body_width and short:
                short = short[:-1]
            self.draw_text(short, self.margin, self.y + 16, 8, color=(.36, .4, .46))

    def ensure(self, height):
        if self.y - height < self.bottom:
            self.new_page()

    def draw_text(self, text, x, baseline, size, font='regular', color=(0, 0, 0)):
        names = {'regular': 'F1', 'bold': 'F2', 'italic': 'F3', 'code': 'F4'}
        color_cmd = ' '.join(f'{number:.3f}' for number in color)
        prefix = f'BT /{names[font]} {size:.2f} Tf {color_cmd} rg 1 0 0 1 {x:.2f} {baseline:.2f} Tm '.encode()
        self.commands.append(prefix + _pdf_escape(text) + b' Tj ET')

    def draw_line(self, runs, x, baseline, size, color=(0, 0, 0)):
        for text, font in runs:
            self.draw_text(text, x, baseline, size, font, color)
            x += _width(text, font, size)

    def rectangle(self, x, top, width, height, fill, border=False):
        rgb = ' '.join(f'{c:.3f}' for c in fill)
        self.commands.append(f'q {rgb} rg {x:.2f} {top-height:.2f} {width:.2f} {height:.2f} re f Q'.encode())
        if border:
            self.commands.append(f'q 0.85 0.85 0.85 RG 0.5 w {x:.2f} {top-height:.2f} {width:.2f} {height:.2f} re S Q'.encode())

    def paragraph(self, text, *, size=11, font='regular', before=0, after=8, indent=0, marker=None, keep_next=0):
        lines = _wrap(_inline(text), self.body_width - indent, size, font)
        leading = size * 1.42
        page_height = self.height - self.margin - self.bottom
        # A heading stays together with the actual minimum start of the next
        # block, including consecutive headings. A fixed 30-point allowance
        # was smaller than even two body lines (31.24 points).
        required = before + leading * (len(lines) if keep_next else min(len(lines), 2))
        if keep_next:
            required += after + keep_next
        self.ensure(min(required, page_height))
        self.y -= before
        first = True
        for index, line in enumerate(lines):
            tail = after + keep_next if keep_next and index == len(lines) - 1 else 0
            self.ensure(min(leading + tail, page_height))
            if marker and first:
                self.draw_text(marker, self.margin + indent - _width(marker, 'regular', size) - 6, self.y - size, size)
            self.draw_line(line, self.margin + indent, self.y - size, size)
            self.y -= leading
            first = False
        self.y -= after

    def code(self, text):
        self.ensure(28)
        for raw in text.split('\n'):
            lines = _wrap([(raw or ' ', 'code')], self.body_width - 18, 9.5, preserve=True)
            for line in lines:
                self.ensure(15)
                self.rectangle(self.margin, self.y, self.body_width, 15, (.95, .96, .98))
                self.draw_line(line, self.margin + 9, self.y - 11.5, 9.5, color=(.12, .17, .25))
                self.y -= 15
        self.y -= 10

    def table(self, rows):
        if not rows:
            return
        widths = [w * self.body_width for w in _col_weights(rows)]
        size = 9.5 if len(widths) > 5 else 10
        line_height = size * 1.4
        padding = 7
        header = [_wrap(_inline(str(cell)), widths[i] - 2 * padding, size, 'bold') for i, cell in enumerate(rows[0])]
        header_lines = max(map(len, header), default=1)
        header_height = header_lines * line_height + 2 * padding
        if header_height > 180:
            raise ValueError('El encabezado de la tabla es demasiado largo para PDF. Abrevia los títulos o usa DOCX/XLSX.')

        def draw(cells, offset, count, header_row=False, shaded=False):
            height = count * line_height + 2 * padding
            x = self.margin
            for index, lines in enumerate(cells):
                fill = (.094, .243, .392) if header_row else ((.95, .965, .98) if shaded else (1, 1, 1))
                self.rectangle(x, self.y, widths[index], height, fill, border=True)
                for line_number, line in enumerate(lines[offset:offset + count]):
                    self.draw_line(line, x + padding, self.y - padding - size - line_number * line_height, size,
                                   color=(1, 1, 1) if header_row else (0, 0, 0))
                x += widths[index]
            self.y -= height

        self.ensure(header_height + line_height + 2 * padding)
        draw(header, 0, header_lines, header_row=True)
        for row_index, row in enumerate(rows[1:], 1):
            cells = [_wrap(_inline(str(cell)), widths[i] - 2 * padding, size) for i, cell in enumerate(row)]
            count = max(map(len, cells), default=1)
            offset = 0
            while offset < count:
                available = int((self.y - self.bottom - 2 * padding) // line_height)
                if available < 1:
                    self.new_page()
                    draw(header, 0, header_lines, header_row=True)
                    available = int((self.y - self.bottom - 2 * padding) // line_height)
                portion = min(count - offset, available)
                draw(cells, offset, portion, shaded=row_index % 2 == 0)
                offset += portion
        self.y -= 12

    def finish(self):
        if self.commands:
            self.pages.append(b'\n'.join(self.commands))
        if not self.pages:
            self.pages = [b'']
        objects = [None, None]
        def add(value):
            objects.append(value)
            return len(objects)
        fonts = []
        for font in ['Helvetica', 'Helvetica-Bold', 'Helvetica-Oblique', 'Courier']:
            fonts.append(add(f'<< /Type /Font /Subtype /Type1 /BaseFont /{font} /Encoding /WinAnsiEncoding >>'.encode()))
        page_ids = []
        for index, stream in enumerate(self.pages, 1):
            footer = f'Página {index} de {len(self.pages)}'
            footer_x = self.width - self.margin - _width(footer, 'regular', 8)
            stream += f'\nBT /F1 8 Tf 0.4 0.4 0.4 rg 1 0 0 1 {footer_x:.2f} 30 Tm '.encode() + _pdf_escape(footer) + b' Tj ET'
            stream_id = add(b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream')
            resources = ' '.join(f'/F{i + 1} {font_id} 0 R' for i, font_id in enumerate(fonts))
            page_ids.append(add(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.width} {self.height}] /Resources << /Font << {resources} >> >> /Contents {stream_id} 0 R >>'.encode()))
        objects[0] = b'<< /Type /Catalog /Pages 2 0 R >>'
        objects[1] = ('<< /Type /Pages /Count ' + str(len(page_ids)) + ' /Kids [' + ' '.join(f'{i} 0 R' for i in page_ids) + '] >>').encode()
        info_id = add(b'<< /Title ' + _pdf_escape(self.title or 'Documento') + b' /Creator (Ollama Studio) >>')
        output = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
        offsets = [0]
        for index, obj in enumerate(objects, 1):
            offsets.append(len(output))
            output.extend(f'{index} 0 obj\n'.encode() + obj + b'\nendobj\n')
        xref = len(output)
        output.extend(f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode())
        for offset in offsets[1:]:
            output.extend(f'{offset:010d} 00000 n \n'.encode())
        output.extend(f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {info_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
        return bytes(output)


_PDF_HEADING_SIZES = {1: 17, 2: 14, 3: 12}


def _pdf_start_height(block, width):
    """Minimum space the renderer reserves before beginning this block."""
    kind = block['kind']
    if kind == 'heading':
        size = _PDF_HEADING_SIZES[block['level']]
        lines = _wrap(_inline(block['text']), width, size, 'bold')
        return 12 + len(lines) * size * 1.42 + 7
    if kind in {'paragraph', 'list'}:
        text = block['text'] if kind == 'paragraph' else block['items'][0]
        lines = _wrap(_inline(text), width - (24 if kind == 'list' else 0), 11)
        return min(len(lines), 2) * 11 * 1.42
    if kind == 'code':
        return 28
    if kind == 'table':
        widths = [weight * width for weight in _col_weights(block['rows'])]
        size = 9.5 if len(widths) > 5 else 10
        lines = max(len(_wrap(_inline(str(cell)), widths[index] - 14, size, 'bold'))
                    for index, cell in enumerate(block['rows'][0]))
        return (lines + 1) * size * 1.4 + 28
    return 0


def _pdf_layout(doc, title, blocks):
    # Work backwards so a run of headings also stays with its first content.
    following = [0] * (len(blocks) + 1)
    for index in range(len(blocks) - 1, -1, -1):
        following[index] = _pdf_start_height(blocks[index], doc.body_width)
        if blocks[index]['kind'] == 'heading':
            following[index] += following[index + 1]
    if title:
        doc.paragraph(title, size=24, font='bold', after=18, keep_next=following[0])
    for index, block in enumerate(blocks):
        kind = block['kind']
        if kind == 'heading':
            doc.paragraph(block['text'], size=_PDF_HEADING_SIZES[block['level']], font='bold', before=12, after=7, keep_next=following[index + 1])
        elif kind == 'paragraph':
            doc.paragraph(block['text'])
        elif kind == 'list':
            for index, item in enumerate(block['items'], block['start']):
                doc.paragraph(item, indent=24, marker=(str(index) + '.') if block['numbered'] else '•', after=4)
            doc.y -= 4
        elif kind == 'code':
            doc.code(block['text'])
        elif kind == 'table':
            doc.table(block['rows'])
    return doc.finish()


def _pdf(title, blocks, warnings):
    # Preserve the small dependency-free path for Latin-only documents.
    try:
        _pdf_bytes(title)
        _pdf_bytes(json.dumps(blocks, ensure_ascii=False))
    except ValueError:
        from unicode_pdf import FontSet, unicode_renderer
        fonts = FontSet()
        title, blocks = fonts.prepare(title, blocks, warnings)
        token = _PDF_METRICS.set(fonts)
        try:
            doc = unicode_renderer(_PDF, fonts)(title)
            return _pdf_layout(doc, title, blocks)
        finally:
            _PDF_METRICS.reset(token)
    return _pdf_layout(_PDF(title), title, blocks)


def _validate_rows(rows, warnings):
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise ValueError('rows debe ser una lista de 1 a 10,000 filas; la primera fila contiene encabezados.')
    normalized = []
    total = 0
    chars = 0
    for row in rows:
        if not isinstance(row, list) or len(row) > MAX_COLUMNS:
            raise ValueError('Cada fila debe ser una lista de hasta 64 celdas.')
        output = []
        for cell in row:
            total += 1
            if total > MAX_CELLS:
                raise ValueError('La hoja supera 100,000 celdas; divide los datos.')
            if cell is None or isinstance(cell, bool):
                value = cell
            elif isinstance(cell, int):
                if abs(cell) >= 10**15:
                    value = str(cell)
                    message = 'Los enteros de más de 15 dígitos se guardaron como texto para conservar su precisión.'
                    if message not in warnings:
                        warnings.append(message)
                else:
                    value = cell
            elif isinstance(cell, float):
                if not math.isfinite(cell):
                    raise ValueError('Las celdas no pueden contener NaN ni infinito.')
                value = cell
            elif isinstance(cell, str):
                value = _text(cell, 'contenido de la celda')
                if len(value) > 32767:
                    raise ValueError('Una celda supera 32,767 caracteres. Divide el texto entre varias filas.')
            else:
                raise ValueError('Las celdas admiten texto, números, booleanos o null; no objetos ni listas anidadas.')
            chars += len(str(value))
            if chars > MAX_CHARS:
                raise ValueError('Los datos superan 250,000 caracteres. Divide la hoja.')
            output.append(value)
        normalized.append(output)
    width = max(map(len, normalized), default=0)
    if width == 0:
        raise ValueError('La hoja necesita al menos una celda.')
    return [row + [None] * (width - len(row)) for row in normalized]


def _text_rows(content):
    """Split source text into visible rows without dropping characters."""
    rows = [['Texto']]
    for line in content.splitlines():
        # A note row is intentionally short enough for Excel's height limit.
        rows.extend([[line[index:index + 600]] for index in range(0, len(line), 600)] or [['']])
    return rows


def _rows_from_content(content):
    blocks = parse_blocks(content, max_table_columns=MAX_COLUMNS)
    tables = [block for block in blocks if block['kind'] == 'table']
    if tables:
        # Preserve all source context (including additional tables) in Notes.
        return tables[0]['rows'], content if len(blocks) > 1 else ''
    lines = content.splitlines()
    if not lines:
        return [['Texto']], ''
    try:
        dialect = csv.Sniffer().sniff(content[:4096], delimiters=',;\t')
        rows = list(csv.reader(io.StringIO(content), dialect))
        if rows and max(map(len, rows), default=0) > 1:
            return rows, ''
    except csv.Error:
        pass
    return _text_rows(content), ''


def _column(number):
    result = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _s(parent, name, attrs=None, text=None):
    node = ET.SubElement(parent, '{' + S + '}' + name, {key: str(value) for key, value in (attrs or {}).items()})
    if text is not None:
        node.text = text
    return node


def _display_units(text):
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {'W', 'F'} else 1 for char in text)


def _xlsx_sheet(rows, title):
    root = ET.Element('{' + S + '}worksheet')
    properties = _s(root, 'sheetPr')
    _s(properties, 'pageSetUpPr', {'fitToPage': 1, 'autoPageBreaks': 0})
    col_count = len(rows[0])
    start_row = 3 if title else 1
    end_row = start_row + len(rows) - 1
    _s(root, 'dimension', {'ref': f'A1:{_column(col_count)}{end_row}'})
    views = _s(root, 'sheetViews')
    view = _s(views, 'sheetView', {'workbookViewId': 0, 'showGridLines': 0})
    _s(view, 'pane', {'ySplit': start_row, 'topLeftCell': 'A' + str(start_row + 1), 'activePane': 'bottomLeft', 'state': 'frozen'})
    _s(root, 'sheetFormatPr', {'defaultRowHeight': 18})
    widths = []
    columns = _s(root, 'cols')
    for index in range(col_count):
        longest = max((_display_units(str(row[index] if row[index] is not None else '')) for row in rows[:200]), default=8)
        width = max(12, min(54, longest + 3))
        widths.append(width)
        _s(columns, 'col', {'min': index + 1, 'max': index + 1, 'width': width, 'customWidth': 1})
    sheet_data = _s(root, 'sheetData')

    def cell(parent, address, value, style):
        node = _s(parent, 'c', {'r': address, 's': style})
        if value is None:
            return
        if isinstance(value, bool):
            node.set('t', 'b')
            _s(node, 'v', text='1' if value else '0')
        elif isinstance(value, (int, float)):
            _s(node, 'v', text=str(value))
        else:
            node.set('t', 'inlineStr')
            text_node = _s(_s(node, 'is'), 't', text=str(value))
            text_node.set(XML_SPACE, 'preserve')

    if title:
        title_units = _display_units(title)
        title_lines = max(1, math.ceil(title_units / max(1, sum(widths) * .5 - 2)))
        title_height = max(34, title_lines * 26 + 8)
        if title_height > 409:
            raise ValueError('El título es demasiado largo para esta hoja. Acórtalo o utiliza más columnas.')
        title_row = _s(sheet_data, 'row', {'r': 1, 'ht': title_height, 'customHeight': 1})
        cell(title_row, 'A1', title, 1)
    for index, values in enumerate(rows):
        row_number = start_row + index
        line_count = max((sum(max(1, math.ceil(_display_units(line) / max(1, widths[col] - 2))) for line in str(value if value is not None else '').split('\n')) for col, value in enumerate(values)), default=1)
        height = max(28 if index == 0 else 23, line_count * 15 + 8)
        if height > 409:
            raise ValueError('Una celda requiere más altura de la que Excel permite mostrar. Divide ese texto entre varias filas o expórtalo como DOCX.')
        row = _s(sheet_data, 'row', {'r': row_number, 'ht': height, 'customHeight': 1})
        for col, value in enumerate(values):
            style = 2 if index == 0 else 4 if index % 2 == 0 else 3
            if isinstance(value, (int, float)) and not isinstance(value, bool) and index:
                style = 6 if index % 2 == 0 else 5
            cell(row, _column(col + 1) + str(row_number), value, style)
    if len(rows) > 1:
        _s(root, 'autoFilter', {'ref': f'A{start_row}:{_column(col_count)}{end_row}'})
    if title and col_count > 1:
        merges = _s(root, 'mergeCells', {'count': 1})
        _s(merges, 'mergeCell', {'ref': 'A1:' + _column(col_count) + '1'})
    _s(root, 'pageMargins', {'left': .35, 'right': .35, 'top': .5, 'bottom': .5, 'header': .2, 'footer': .2})
    _s(root, 'pageSetup', {'paperSize': 1, 'orientation': 'landscape' if col_count > 5 else 'portrait', 'fitToWidth': 1, 'fitToHeight': 0})
    return _xml(root)


def _xlsx_styles():
    root = ET.Element('{' + S + '}styleSheet')
    fonts = _s(root, 'fonts', {'count': 3})
    for size, bold, color in [(11, False, 'FF172033'), (20, True, 'FF000000'), (11, True, 'FFFFFFFF')]:
        font = _s(fonts, 'font')
        _s(font, 'sz', {'val': size})
        _s(font, 'name', {'val': 'Arial'})
        _s(font, 'color', {'rgb': color})
        if bold:
            _s(font, 'b')
    fills = _s(root, 'fills', {'count': 4})
    _s(_s(fills, 'fill'), 'patternFill', {'patternType': 'none'})
    _s(_s(fills, 'fill'), 'patternFill', {'patternType': 'gray125'})
    for color in ['FF183E64', 'FFF2F6FA']:
        pattern = _s(_s(fills, 'fill'), 'patternFill', {'patternType': 'solid'})
        _s(pattern, 'fgColor', {'rgb': color})
        _s(pattern, 'bgColor', {'indexed': 64})
    borders = _s(root, 'borders', {'count': 2})
    _s(borders, 'border')
    border = _s(borders, 'border')
    for side in ['left', 'right', 'top', 'bottom']:
        _s(_s(border, side, {'style': 'thin'}), 'color', {'rgb': 'FFD9D9D9'})
    _s(_s(root, 'cellStyleXfs', {'count': 1}), 'xf', {'numFmtId': 0, 'fontId': 0, 'fillId': 0, 'borderId': 0})
    xfs = _s(root, 'cellXfs', {'count': 7})
    for font, fill, border, numeric in [(0, 0, 0, False), (1, 0, 0, False), (2, 2, 1, False), (0, 0, 1, False), (0, 3, 1, False), (0, 0, 1, True), (0, 3, 1, True)]:
        xf = _s(xfs, 'xf', {'numFmtId': 0, 'fontId': font, 'fillId': fill, 'borderId': border, 'xfId': 0, 'applyAlignment': 1})
        _s(xf, 'alignment', {'vertical': 'center', 'horizontal': 'right' if numeric else 'left', 'wrapText': 1})
    _s(_s(root, 'cellStyles', {'count': 1}), 'cellStyle', {'name': 'Normal', 'xfId': 0, 'builtinId': 0})
    return _xml(root)


def _xlsx(title, content, rows, warnings):
    if rows is None:
        rows, notes = _rows_from_content(content)
    else:
        notes = content
    rows = _validate_rows(rows, warnings)
    sheets = [('Datos', rows, title)]
    if notes.strip():
        note_rows = _validate_rows(_text_rows(notes), warnings)
        sheets.append(('Notas', note_rows, 'Información de origen'))
    workbook = ET.Element('{' + S + '}workbook')
    bookviews = _s(workbook, 'bookViews')
    _s(bookviews, 'workbookView', {'activeTab': 0})
    sheet_root = _s(workbook, 'sheets')
    types = [('xl/workbook.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'), ('xl/styles.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml')]
    rels = [('rIdStyles', 'styles', 'styles.xml')]
    parts = {'_rels/.rels': _relations([('rIdWorkbook', 'officeDocument', 'xl/workbook.xml')]), 'xl/styles.xml': _xlsx_styles()}
    for index, (name, values, heading) in enumerate(sheets, 1):
        part = f'xl/worksheets/sheet{index}.xml'
        sheet = _s(sheet_root, 'sheet', {'name': name, 'sheetId': index})
        sheet.set('{' + R + '}id', 'rIdSheet' + str(index))
        rels.append(('rIdSheet' + str(index), 'worksheet', f'worksheets/sheet{index}.xml'))
        types.append((part, 'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'))
        parts[part] = _xlsx_sheet(values, heading)
    parts['xl/workbook.xml'] = _xml(workbook)
    parts['xl/_rels/workbook.xml.rels'] = _relations(rels)
    parts['[Content_Types].xml'] = _types(types)
    return _zip(parts)


def _csv(content, rows, warnings):
    if rows is None:
        rows, notes = _rows_from_content(content)
        if notes:
            warnings.append('El CSV contiene la primera tabla. El texto y las tablas adicionales quedan en la respuesta original.')
    rows = _validate_rows(rows, warnings)
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    escaped = False
    for row in rows:
        for index, value in enumerate(row):
            if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
                row[index] = "'" + value
                escaped = True
        writer.writerow(row)
    if escaped:
        warnings.append('Se agregó un apóstrofo a celdas que una hoja de cálculo podría interpretar como fórmulas.')
    return stream.getvalue().encode('utf-8')


def render_document(format, title='', content='', rows=None):
    """Return {data: bytes, mime_type, extension, warnings}; write no user files.

    PDF/DOCX consume basic Markdown. XLSX rows are arrays of scalar cells with
    the first row used as column headings. Strings beginning '=' remain text.
    """
    if not isinstance(format, str):
        raise ValueError('El formato debe ser txt, md, docx, pdf, csv o xlsx.')
    format = format.lower().lstrip('.')
    if format not in MIME_TYPES:
        raise ValueError('Formato de exportación no admitido. Usa txt, md, docx, pdf, csv o xlsx.')
    title = _text(title, 'título').strip()
    content = _text(content)
    if len(title) > 300:
        raise ValueError('El título supera 300 caracteres; usa un título más corto.')
    if not title and not content.strip() and rows is None:
        raise ValueError('Escribe contenido antes de exportar.')
    if rows is not None and format not in {'xlsx', 'csv'}:
        raise ValueError('rows solo está disponible para CSV y XLSX. Para DOCX/PDF, incluye una tabla Markdown en content.')
    warnings = []
    if format == 'xlsx':
        data = _xlsx(title, content, rows, warnings)
    elif format == 'csv':
        data = _csv(content, rows, warnings)
    elif format in {'txt', 'md'}:
        prefix = (('# ' if format == 'md' else '') + title + '\n\n') if title else ''
        data = (prefix + content + ('' if content.endswith('\n') else '\n')).encode('utf-8')
    else:
        blocks = parse_blocks(content)
        if title and blocks and blocks[0]['kind'] == 'heading' and _plain_inline(blocks[0]['text']).casefold() == _plain_inline(title).casefold():
            blocks.pop(0)
        data = _docx(title, blocks) if format == 'docx' else _pdf(title, blocks, warnings)
    if len(data) > MAX_BYTES:
        raise ValueError('El archivo exportado supera 15 MiB. Divide el contenido.')
    return {'data': data, 'mime_type': MIME_TYPES[format], 'extension': '.' + format, 'warnings': warnings}
