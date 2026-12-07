"""Read user-provided attachments locally, with bounded extraction.

Attachments are context; none is imported into a project or executed here.
"""
from __future__ import annotations

import base64
import io
import os
import posixpath
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
import xml.etree.ElementTree as ET

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 40 * 1024 * 1024
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_CHARS = 250_000
MAX_ZIP_ENTRIES = 2_000
MAX_SHEET_ROWS = 10_000
MAX_SHEET_CELLS = 100_000

TEXT_EXTENSIONS = {
    '.txt', '.text', '.md', '.markdown', '.csv', '.tsv', '.json', '.jsonl',
    '.ndjson', '.xml', '.html', '.htm', '.css', '.scss', '.sass', '.less',
    '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.py', '.pyi', '.php',
    '.sql', '.yaml', '.yml', '.c', '.h', '.cpp', '.hpp', '.cc', '.java',
    '.rs', '.go', '.rb', '.sh', '.bash', '.zsh', '.ps1', '.bat', '.r',
    '.ini', '.conf', '.cfg', '.log', '.toml', '.tex', '.vue', '.svelte',
    '.kt', '.swift', '.dart', '.cs', '.vb', '.properties', '.ipynb', '.svg',
    '.rst', '.env', '.config', '.gitignore', '.dockerignore', '.lock',
    '.cob', '.cbl', '.cpy', '.f', '.f90', '.f95', '.pas', '.pl', '.lua',
    '.ex', '.exs', '.erl', '.hrl', '.scala', '.gradle', '.cmake', '.make',
}
OFFICE_EXTENSIONS = {'.docx', '.xlsx', '.pptx', '.odt'}
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp'}


def _fail(message: str) -> None:
    raise ValueError(message)


def _clean_text(text: str) -> str:
    """Reject binary/control-laden input without silently replacing characters."""
    if any((ord(c) < 32 and c not in '\t\n\r') or 127 <= ord(c) <= 159
           for c in text):
        _fail('El archivo contiene datos binarios o caracteres de control. Sube texto UTF-8.')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if len(text) > MAX_CHARS:
        _fail('El documento supera 250,000 caracteres. Divídelo en partes más pequeñas.')
    return text


def _decode_text(data: bytes) -> str:
    try:
        if data.startswith((b'\xff\xfe', b'\xfe\xff')):
            return _clean_text(data.decode('utf-16'))
        return _clean_text(data.decode('utf-8-sig'))
    except UnicodeError as exc:
        raise ValueError('No se pudo leer como texto. Guárdalo en UTF-8 o UTF-16 con BOM.') from exc


class _Text:
    """Count output incrementally instead of assembling unbounded strings."""
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.chars = 0

    def add(self, value: str) -> None:
        self.chars += len(value)
        if self.chars > MAX_CHARS:
            _fail('El documento supera 250,000 caracteres. Divídelo en partes más pequeñas.')
        self.parts.append(value)

    def result(self) -> str:
        return _clean_text(''.join(self.parts)).strip()


class _Office:
    def __init__(self, data: bytes):
        try:
            self.archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, OSError) as exc:
            raise ValueError('El documento está dañado o no tiene el formato indicado.') from exc
        entries = self.archive.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) > MAX_ZIP_ENTRIES or sum(e.file_size for e in entries) > MAX_UNPACKED_BYTES:
            self.archive.close()
            _fail('El documento descomprimido es demasiado grande (máximo 40 MiB).')
        if len(set(names)) != len(names):
            self.archive.close()
            _fail('El documento contiene entradas duplicadas; vuelve a guardarlo antes de subirlo.')
        if any(e.flag_bits & 1 for e in entries):
            self.archive.close()
            _fail('No se admiten documentos cifrados o protegidos con contraseña.')
        self.names = set(names)
        self.metadata: dict = {}

    def xml(self, name: str) -> ET.Element:
        if name not in self.names:
            _fail('Falta una sección del documento: ' + name)
        try:
            info = self.archive.getinfo(name)
            if info.file_size > MAX_XML_BYTES:
                _fail('Una sección del documento supera el límite de lectura (16 MiB).')
            with self.archive.open(info) as src:
                raw = src.read(MAX_XML_BYTES + 1)
            if len(raw) > MAX_XML_BYTES:
                _fail('Una sección del documento supera el límite de lectura (16 MiB).')
            # Office XML is normally UTF-8. Decode BOM variants before checking
            # declarations so UTF-16 cannot bypass the entity/doctype guard.
            encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
            source = raw.decode(encoding)
            if '\x00' in source or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', source, re.I):
                _fail('El XML del documento contiene entidades o declaraciones no admitidas.')
            return ET.fromstring(source)
        except (zipfile.BadZipFile, ET.ParseError, UnicodeError, RuntimeError, OSError) as exc:
            raise ValueError('No se pudo leer una sección del documento: ' + name) from exc

    def close(self) -> None:
        self.archive.close()


def _tag(node: ET.Element) -> str:
    return node.tag.rsplit('}', 1)[-1]


def _attribute(node: ET.Element, name: str, default='') -> str:
    return next((value for key, value in node.attrib.items()
                 if key.rsplit('}', 1)[-1] == name), default)


def _word_blocks(root: ET.Element, text: _Text) -> None:
    """Keep paragraphs and table cells in document order, without textbox duplication."""
    kind = _tag(root)
    if kind == 'p':
        nested = []

        def inline(node):
            tag = _tag(node)
            if tag in {'del', 'moveFrom', 'altChunk', 'object'}:
                return
            if node is not root and tag == 'p':
                nested.append(node)
                return
            if tag == 't':
                text.add(node.text or '')
            elif tag == 'tab':
                text.add('\t')
            elif tag in {'br', 'cr'}:
                text.add('\n')
            for child in node:
                inline(child)

        inline(root)
        text.add('\n')
        for para in nested:
            _word_blocks(para, text)
        return
    if kind == 'tr':
        cells = [child for child in root if _tag(child) == 'tc']
        for index, cell in enumerate(cells):
            content = _Text()
            for child in cell:
                _word_blocks(child, content)
            if index:
                text.add('\t')
            text.add(content.result())
        text.add('\n')
        return
    # Revision deletions and embedded object payloads are not current body text.
    if kind in {'del', 'moveFrom', 'altChunk', 'object'}:
        return
    for child in root:
        _word_blocks(child, text)


def _word(office: _Office) -> str:
    """Read body plus related stories; report content that cannot be interpreted."""
    text, warnings, skipped, read = _Text(), [], [], []
    root = office.xml('word/document.xml')
    parts = [('word/document.xml', '', root)]
    references = {_attribute(node, 'id') for node in root.iter()
                  if _tag(node) in {'headerReference', 'footerReference'}}
    labels = {'header': 'Encabezado', 'footer': 'Pie de página',
              'footnotes': 'Notas al pie', 'endnotes': 'Notas finales', 'comments': 'Comentarios'}
    relationships = 'word/_rels/document.xml.rels'
    found_references = set()
    if relationships in office.names:
        for rel in office.xml(relationships):
            ident, relation = rel.attrib.get('Id', ''), rel.attrib.get('Type', '').rsplit('/', 1)[-1]
            if relation not in labels:
                continue
            if relation in {'header', 'footer'} and ident not in references:
                continue
            if ident in references:
                found_references.add(ident)
            target = rel.attrib.get('Target', '')
            location = posixpath.normpath(target.lstrip('/') if target.startswith('/')
                                         else posixpath.join('word', target))
            if (rel.attrib.get('TargetMode', '').lower() == 'external' or not target
                    or '\\' in target or ':' in target or not location.startswith('word/')
                    or not location.endswith('.xml')):
                skipped.append({'part': relation, 'reason': 'relación externa o ruta no admitida'})
                continue
            if any(name == location for name, _, _ in parts):
                continue
            try:
                section = office.xml(location)
            except ValueError as exc:
                skipped.append({'part': location, 'reason': str(exc)})
                continue
            parts.append((location, labels[relation], section))
    for ident in sorted(references - found_references):
        skipped.append({'part': ident or 'sin identificador', 'reason': 'falta la relación de encabezado/pie'})
    supported_parts = {name for name, _, _ in parts}
    for name in sorted(office.names):
        if re.fullmatch(r'word/(?:header\d+|footer\d+|footnotes|endnotes|comments)\.xml', name) and name not in supported_parts:
            if not any(item['part'] == name for item in skipped):
                skipped.append({'part': name, 'reason': 'parte sin una relación utilizable; no se mezcla texto antiguo con el documento'})
    tags = set()
    for name, label, section in parts:
        if label:
            text.add('\n[' + label + ']\n')
        if label in {'Notas al pie', 'Notas finales', 'Comentarios'}:
            for note in section:
                if _attribute(note, 'type') in {'separator', 'continuationSeparator'}:
                    continue
                text.add('[' + _attribute(note, 'id', '?') + '] ')
                _word_blocks(note, text)
        else:
            _word_blocks(section, text)
        read.append(name)
        tags.update(_tag(node) for node in section.iter())
    if skipped:
        warnings.append('La extracción DOCX es parcial: ' + '; '.join(
            item['part'] + ' (' + item['reason'] + ')' for item in skipped[:8]) + '.')
    unsupported = []
    if tags & {'drawing', 'pict', 'object'} or any(name.startswith(('word/media/', 'word/embeddings/', 'word/charts/')) for name in office.names):
        unsupported.append('imágenes, gráficos u objetos incrustados (sus píxeles y datos no se analizan)')
    if 'altChunk' in tags:
        unsupported.append('contenido importado mediante altChunk')
    if tags & {'oMath', 'oMathPara'}:
        unsupported.append('estructura de ecuaciones')
    if tags & {'del', 'ins', 'moveFrom', 'moveTo'}:
        unsupported.append('historial de control de cambios; se conserva el texto actual, no una revisión comparativa')
    if unsupported:
        warnings.append('Cobertura parcial de Word: ' + '; '.join(unsupported) + '.')
    if tags & {'fldSimple', 'instrText'}:
        warnings.append('Los campos dinámicos de Word se leen por su valor guardado; no se recalculan páginas, fechas ni referencias.')
    complete = not skipped and not unsupported
    office.metadata = {'text_complete': complete,
                       'coverage': {'format': 'docx', 'parts_read': read, 'parts_skipped': skipped,
                                    'complete': complete, 'layout_preserved': False,
                                    'scope': 'Texto almacenado de cuerpo, tablas, encabezados, pies, notas y comentarios relacionados.'},
                       'warnings': warnings}
    return text.result()


def _powerpoint(office: _Office) -> str:
    text = _Text()
    slides = sorted(
        (name for name in office.names if re.fullmatch(r'ppt/slides/slide\d+\.xml', name)),
        key=lambda name: int(re.search(r'(\d+)\.xml$', name).group(1)),
    )
    if not slides:
        _fail('El PowerPoint no contiene diapositivas legibles.')
    for index, name in enumerate(slides, 1):
        text.add(f'\nDiapositiva {index}\n')
        for node in office.xml(name).iter():
            if _tag(node) == 't':
                text.add((node.text or '') + '\n')
    return text.result()


def _opendocument(office: _Office) -> str:
    text = _Text()
    root = office.xml('content.xml')
    for node in root.iter():
        if _tag(node) in {'p', 'h'}:
            text.add(''.join(node.itertext()) + '\n')
    return text.result()


def _excel(office: _Office) -> str:
    """Extract cell values, sheet names, and uncached formulas without evaluation."""
    shared: list[str] = []
    if 'xl/sharedStrings.xml' in office.names:
        for item in office.xml('xl/sharedStrings.xml'):
            if _tag(item) == 'si':
                shared.append(''.join(n.text or '' for n in item.iter() if _tag(n) == 't'))
    relationships: dict[str, str] = {}
    for rel in office.xml('xl/_rels/workbook.xml.rels'):
        if rel.attrib.get('TargetMode', '').lower() == 'external':
            continue
        target = rel.attrib.get('Target', '')
        if '\\' in target or ':' in target:
            continue
        location = posixpath.normpath(target.lstrip('/') if target.startswith('/') else posixpath.join('xl', target))
        if not location.startswith('xl/worksheets/') or not location.endswith('.xml'):
            continue
        relationships[rel.attrib.get('Id', '')] = location
    output = _Text()
    rows = 0
    cells = 0
    sheets = 0
    for sheet in office.xml('xl/workbook.xml').iter():
        if _tag(sheet) != 'sheet':
            continue
        rel_id = next((v for k, v in sheet.attrib.items() if k.rsplit('}', 1)[-1] == 'id'), '')
        location = relationships.get(rel_id)
        if not location:
            continue
        sheets += 1
        output.add('\nHoja: ' + sheet.attrib.get('name', f'Hoja {sheets}') + '\n')
        for row in office.xml(location).iter():
            if _tag(row) != 'row':
                continue
            rows += 1
            if rows > MAX_SHEET_ROWS:
                _fail('El Excel supera 10,000 filas. Exporta las hojas necesarias como CSV o divide el archivo.')
            values = []
            for cell in row:
                if _tag(cell) != 'c':
                    continue
                cells += 1
                if cells > MAX_SHEET_CELLS:
                    _fail('El Excel supera 100,000 celdas. Divide el archivo.')
                value = next((n.text or '' for n in cell if _tag(n) == 'v'), '')
                formula = next((n.text or '' for n in cell if _tag(n) == 'f'), '')
                kind = cell.attrib.get('t', '')
                if kind == 's':
                    try:
                        index = int(value)
                        if index < 0:
                            raise IndexError
                        value = shared[index]
                    except (ValueError, IndexError) as exc:
                        raise ValueError('El Excel contiene un índice de texto compartido inválido.') from exc
                elif kind == 'inlineStr':
                    value = ''.join(n.text or '' for n in cell.iter() if _tag(n) == 't')
                elif kind == 'b':
                    value = 'VERDADERO' if value == '1' else 'FALSO'
                if formula:
                    value = (value + ' ' if value else '') + '[fórmula: =' + formula + ']'
                # Cell addresses retain empty-column placement without generating
                # millions of tabs for a sparse cell such as XFD1048576.
                values.append(cell.attrib.get('r', '?') + ': ' + value)
            output.add('\t'.join(values) + '\n')
    if not sheets:
        _fail('El Excel no contiene hojas de cálculo legibles.')
    return output.result()


def _pdf(data: bytes) -> str:
    binary = shutil.which('pdftotext')
    if not binary:
        if (Path(__file__).resolve().parent / 'PORTABLE').is_file():
            _fail('Falta Poppler (poppler-utils) en el entorno privado. Ejecuta bash INSTALAR.sh --repair desde Ollama-Studio; no necesitas instalar paquetes globales.')
        _fail('Para leer PDF instala poppler-utils, o exporta el documento como TXT y vuelve a adjuntarlo.')
    if not data.lstrip().startswith(b'%PDF-'):
        _fail('El archivo no contiene una cabecera PDF válida.')
    with tempfile.TemporaryDirectory(prefix='ollama-document-') as folder:
        source = Path(folder) / 'document.pdf'
        source.write_bytes(data)
        process = subprocess.Popen(
            [binary, '-enc', 'UTF-8', '-layout', str(source), '-'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=(os.name == 'posix'),
        )
        chunks: list[bytes] = []
        errors: list[bytes] = []
        total = 0
        error_total = 0
        deadline = time.monotonic() + 25
        selector = selectors.DefaultSelector()
        try:
            selector.register(process.stdout, selectors.EVENT_READ, 'out')
            selector.register(process.stderr, selectors.EVENT_READ, 'err')
            while selector.get_map():
                if time.monotonic() > deadline:
                    _fail('La lectura del PDF superó 25 segundos. Divide el documento o conviértelo a TXT.')
                for key, _ in selector.select(timeout=0.1):
                    block = os.read(key.fileobj.fileno(), 65_536)
                    if not block:
                        selector.unregister(key.fileobj)
                        continue
                    if key.data == 'out':
                        total += len(block)
                        if total > MAX_CHARS * 4:
                            _fail('El PDF genera demasiado texto. Divídelo en documentos más pequeños.')
                        chunks.append(block)
                    else:
                        error_total += len(block)
                        if error_total > 16_384:
                            _fail('El PDF contiene demasiados errores y no se puede leer de forma fiable.')
                        errors.append(block)
            return_code = process.wait(timeout=max(0.1, deadline - time.monotonic()))
            if return_code:
                _fail('No se pudo leer el PDF. Puede estar cifrado, dañado o protegido con contraseña.')
        finally:
            selector.close()
            if process.poll() is None:
                if os.name == 'posix':
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                process.wait(timeout=2)
            process.stdout.close()
            process.stderr.close()
        # pdftotext emits form-feed page separators; convert those explicit
        # separators before the common control-character validation.
        text = _clean_text(b''.join(chunks).decode('utf-8', errors='strict').replace('\f', '\n\n')).strip()
        if not text:
            _fail('El PDF no tiene texto extraíble. Si es un escaneo, necesita OCR antes de adjuntarlo.')
        return text


def _check_image(ext: str, data: bytes) -> None:
    signatures = {
        '.png': data.startswith(b'\x89PNG\r\n\x1a\n') and len(data) >= 33,
        '.jpg': data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'),
        '.jpeg': data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'),
        '.webp': len(data) >= 20 and data.startswith(b'RIFF') and data[8:12] == b'WEBP',
    }
    if not signatures.get(ext):
        _fail('La imagen está incompleta o su contenido no coincide con la extensión.')
    if ext == '.png':
        width = int.from_bytes(data[16:20], 'big')
        height = int.from_bytes(data[20:24], 'big')
        if width <= 0 or height <= 0 or width * height > 50_000_000:
            _fail('La imagen PNG es demasiado grande. Redúcela a menos de 50 megapíxeles.')


def extract_attachment(name: str, data: bytes, *, ocr: bool = False) -> dict:
    """Return safe display metadata and the extracted model input.

    Raises ValueError for unsupported, corrupted or oversized inputs. Optional
    document features fail explicitly instead of returning an empty analysis.
    """
    if not isinstance(name, str) or not name.strip() or len(name) > 1024:
        _fail('El adjunto necesita un nombre de archivo válido.')
    name = PurePosixPath(name.replace('\\', '/')).name
    if not name or name in {'.', '..'} or len(name) > 240 or any(ord(c) < 32 for c in name):
        _fail('El nombre del archivo no es válido.')
    if not isinstance(data, bytes):
        _fail('El contenido del archivo no es válido.')
    if not data:
        _fail('El archivo está vacío. Adjunta un archivo que contenga información.')
    if len(data) > MAX_FILE_BYTES:
        _fail('El archivo supera 10 MiB. Adjunta una versión más pequeña.')
    if not isinstance(ocr, bool):
        _fail('La opción OCR debe estar activada o desactivada.')
    extension = Path(name).suffix.lower()
    base = {'name': name, 'size': len(data)}
    metadata = {}
    if ocr and extension in IMAGE_EXTENSIONS | {'.pdf'}:
        if extension in IMAGE_EXTENSIONS:
            _check_image(extension, data)
        elif not data.lstrip().startswith(b'%PDF-'):
            _fail('El archivo no contiene una cabecera PDF válida.')
        from ocr_tools import extract_ocr
        recognized = extract_ocr(data, extension)
        text = _clean_text(recognized['text'])
        return {**base, 'kind': 'text', 'text': text, 'chars': len(text), 'preview': text[:600],
                'source_format': extension.lstrip('.'), 'extraction': 'tesseract',
                'text_complete': True, 'preview_chars': min(len(text), 600),
                'preview_truncated': len(text) > 600, 'ocr': True,
                'ocr_pages': recognized['pages'], 'ocr_languages': recognized['languages'],
                'warning': recognized['warning'], 'warnings': recognized['warnings']}
    if extension in IMAGE_EXTENSIONS:
        _check_image(extension, data)
        return {**base, 'kind': 'image', 'image': base64.b64encode(data).decode('ascii'),
                'chars': 0, 'preview': 'Imagen adjunta. El modelo debe admitir visión.',
                'source_format': extension.lstrip('.'), 'extraction': 'image',
                'preview_chars': 0, 'preview_truncated': False}
    if extension == '.pdf':
        text = _pdf(data)
    elif extension in OFFICE_EXTENSIONS:
        office = _Office(data)
        try:
            extractor = {'.docx': _word, '.xlsx': _excel, '.pptx': _powerpoint, '.odt': _opendocument}[extension]
            text = extractor(office)
            metadata = office.metadata
        finally:
            office.close()
        if not text:
            _fail('El documento no contiene texto legible. Si contiene solo imágenes, adjúntalas con un modelo de visión.')
    elif extension in TEXT_EXTENSIONS or not extension:
        text = _decode_text(data)
        if not text.strip():
            _fail('El archivo solo contiene espacios; no hay texto que analizar.')
    elif extension in {'.doc', '.xls', '.ppt'}:
        _fail('Este formato antiguo no se admite. Guárdalo como DOCX, XLSX, PPTX o TXT.')
    else:
        _fail('Formato no admitido. Puedes adjuntar texto, código, CSV, PDF, DOCX, XLSX, PPTX, ODT, PNG, JPG o WEBP.')
    return {**base, 'kind': 'text', 'text': text, 'chars': len(text), 'preview': text[:600],
            'source_format': extension.lstrip('.') or 'text',
            'extraction': 'pdftotext' if extension == '.pdf' else 'office_xml' if extension in OFFICE_EXTENSIONS else 'plain_text',
            'text_complete': True, 'preview_chars': min(len(text), 600), 'preview_truncated': len(text) > 600,
            **metadata}
