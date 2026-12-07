"""Optional local OCR in a resource-limited worker, with no Python packages.

Only synthetic tests need Pillow. Runtime uses Tesseract and, for PDF, Poppler.
The worker owns a private temporary directory; it never writes to the project.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time

MAX_INPUT = 10 * 1024 * 1024
MAX_CHARS = 250_000
MAX_PAGES = 10
MAX_RASTER = 20 * 1024 * 1024
MAX_RESULT = MAX_CHARS * 6 + 10000
WORKER_SECONDS = 60
PARENT_SECONDS = 65
WORKER_PATH = Path(__file__).resolve()
FORMATS = {'.pdf', '.png', '.jpg', '.jpeg', '.webp'}
WARNING = 'El texto fue reconocido mediante OCR local y puede contener errores. Revisa nombres, cifras, fechas y tablas contra el original.'


def _kill_group(process):
    try:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGKILL)
        elif process.poll() is None:
            process.kill()
    except ProcessLookupError:
        pass


def _wait_worker(process, stop=None, timeout=PARENT_SECONDS):
    chunks, errors = [], []
    sizes = {'out': 0, 'err': 0}
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    try:
        selector.register(process.stdout, selectors.EVENT_READ, 'out')
        selector.register(process.stderr, selectors.EVENT_READ, 'err')
        while selector.get_map() or process.poll() is None:
            if stop is not None and stop.is_set():
                raise InterruptedError('OCR cancelado; se detuvieron sus procesos.')
            if time.monotonic() >= deadline:
                raise ValueError('El OCR superó 65 segundos. Divide el documento en partes más pequeñas.')
            for key, _ in selector.select(timeout=.1):
                block = os.read(key.fileobj.fileno(), 65536)
                if not block:
                    selector.unregister(key.fileobj)
                    continue
                sizes[key.data] += len(block)
                if sizes[key.data] > (MAX_RESULT if key.data == 'out' else 16384):
                    raise ValueError('El OCR produjo demasiada salida. Divide el documento.')
                (chunks if key.data == 'out' else errors).append(block)
        if process.returncode != 0:
            raise ValueError('El proceso OCR se detuvo por un error o un límite de recursos. Reduce el tamaño de la imagen o las páginas.')
        try:
            result = json.loads(b''.join(chunks).decode('utf-8'))
        except (UnicodeError, ValueError):
            raise ValueError('El OCR no devolvió un resultado válido.') from None
        if not isinstance(result, dict) or not result.get('ok'):
            raise ValueError(str(result.get('error', 'No se pudo completar el OCR.'))[:1000] if isinstance(result, dict) else 'Respuesta OCR inválida.')
        return result
    finally:
        selector.close()
        # Also remove any descendant that survived a failing external command.
        _kill_group(process)
        if process.poll() is None:
            process.wait(timeout=2)
        process.stdout.close()
        process.stderr.close()


def extract_ocr(data: bytes, extension: str, *, stop=None) -> dict:
    """Return text/pages/languages/warnings; cancellation is optional for callers."""
    if not isinstance(extension, str) or extension.lower() not in FORMATS:
        raise ValueError('OCR solo admite PDF, PNG, JPG y WEBP.')
    extension = extension.lower()
    if not isinstance(data, bytes) or not data:
        raise ValueError('El OCR necesita un archivo con contenido.')
    if len(data) > MAX_INPUT:
        raise ValueError('El archivo para OCR supera 10 MiB.')
    if stop is not None and stop.is_set():
        raise InterruptedError('OCR cancelado.')
    with tempfile.TemporaryDirectory(prefix='ollama-ocr-') as folder:
        source = Path(folder) / ('source' + extension)
        source.write_bytes(data)
        process = subprocess.Popen(
            [sys.executable, '-I', '-B', str(WORKER_PATH), '--worker', str(source), extension],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=(os.name == 'posix'))
        result = _wait_worker(process, stop=stop)
        text = result.get('text')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('El OCR no encontró texto legible. Usa una imagen más nítida.')
        if len(text) > MAX_CHARS:
            raise ValueError('El OCR supera 250,000 caracteres. Divide el documento.')
        return result


def _set_limits():
    if sys.platform.startswith('linux'):
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (1024 ** 3, 1024 ** 3))
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
        resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024 ** 2, 32 * 1024 ** 2))


def _command(arguments, folder, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError('El OCR superó su límite global de 60 segundos. Divide el documento.')
    environment = dict(os.environ, OMP_THREAD_LIMIT='2', OMP_NUM_THREADS='2', LC_ALL='C')
    output, errors = folder / 'command.stdout', folder / 'command.stderr'
    try:
        with output.open('wb') as out, errors.open('wb') as err:
            result = subprocess.run(arguments, stdout=out, stderr=err, timeout=remaining,
                                    env=environment, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError('El OCR superó su límite global de 60 segundos. Divide el documento.') from None
    if output.stat().st_size > 65536 or errors.stat().st_size > 65536:
        raise ValueError('La herramienta OCR produjo demasiados mensajes; el archivo puede estar dañado.')
    stdout = output.read_text(encoding='utf-8', errors='replace')
    stderr = errors.read_text(encoding='utf-8', errors='replace')
    if result.returncode:
        detail = re.sub(r'[\x00-\x1f\x7f]', ' ', stderr).strip()[:300]
        raise ValueError('No se pudo procesar el archivo con OCR. Puede estar dañado, cifrado o superar los recursos disponibles. ' + detail)
    return stdout


def _languages(output):
    available = {line.strip() for line in output.splitlines()}
    selected = [language for language in ('spa', 'eng') if language in available]
    if not selected:
        raise ValueError('Tesseract necesita los datos de idioma español o inglés. Instala tesseract-ocr-spa o tesseract-ocr-eng.')
    return '+'.join(selected)


def _page_count(output):
    match = re.search(r'^Pages:\s*(\d+)\s*$', output, re.M)
    if not match or int(match.group(1)) < 1:
        raise ValueError('No se pudo comprobar cuántas páginas tiene el PDF.')
    pages = int(match.group(1))
    if pages > MAX_PAGES:
        raise ValueError(f'El PDF tiene {pages} páginas; OCR admite hasta 10. Divide el documento: no se omiten páginas automáticamente.')
    return pages


def _worker(source, extension):
    _set_limits()
    deadline = time.monotonic() + WORKER_SECONDS
    folder = source.parent
    if extension not in FORMATS or not source.is_file() or not 0 < source.stat().st_size <= MAX_INPUT:
        raise ValueError('El archivo para OCR no es válido o supera 10 MiB.')
    tesseract = shutil.which('tesseract')
    if not tesseract:
        raise ValueError('OCR necesita Tesseract instalado localmente. En Ubuntu: tesseract-ocr y los idiomas tesseract-ocr-spa o tesseract-ocr-eng.')
    languages = _languages(_command([tesseract, '--list-langs'], folder, deadline))
    pages, rasterizer = 1, None
    if extension == '.pdf':
        pdfinfo, rasterizer = shutil.which('pdfinfo'), shutil.which('pdftoppm')
        if not pdfinfo or not rasterizer:
            raise ValueError('OCR de PDF necesita pdfinfo y pdftoppm, incluidos en poppler-utils.')
        pages = _page_count(_command([pdfinfo, str(source)], folder, deadline))
    chunks, count, empty = [], 0, []
    for page in range(1, pages + 1):
        image = source
        if rasterizer:
            prefix = folder / 'page'
            _command([rasterizer, '-f', str(page), '-l', str(page), '-scale-to', '1800',
                      '-singlefile', '-png', str(source), str(prefix)], folder, deadline)
            image = folder / 'page.png'
            if not image.is_file() or not 0 < image.stat().st_size <= MAX_RASTER:
                raise ValueError('Una página rasterizada supera el límite de 20 MiB o no se pudo generar.')
        output = folder / 'recognized'
        text_file = folder / 'recognized.txt'
        text_file.unlink(missing_ok=True)
        _command([tesseract, str(image), str(output), '-l', languages, '--psm', '3'], folder, deadline)
        if not text_file.is_file() or text_file.stat().st_size > MAX_CHARS * 4:
            raise ValueError('El OCR no produjo texto válido o superó 250,000 caracteres. Divide el documento.')
        text = text_file.read_text(encoding='utf-8').replace('\f', '\n\n').strip()
        if not text:
            empty.append(page)
        if text:
            fragment = (f'Página {page}\n' if extension == '.pdf' else '') + text
            count += len(fragment) + (2 if chunks else 0)
            if count > MAX_CHARS:
                raise ValueError('El OCR supera 250,000 caracteres. Divide el documento.')
            chunks.append(fragment)
        if rasterizer:
            image.unlink(missing_ok=True)
    if not chunks:
        raise ValueError('El OCR no encontró texto legible. Prueba con una imagen más nítida, recta y con buen contraste.')
    if time.monotonic() > deadline:
        raise ValueError('El OCR superó su límite global de 60 segundos.')
    warnings = [WARNING]
    if 'spa' not in languages.split('+'):
        warnings.append('Solo se usó el idioma inglés disponible. Instala el idioma español para mejorar textos en español.')
    if empty:
        warnings.append('No se detectó texto en las páginas: ' + ', '.join(map(str, empty)) + '.')
    return {'ok': True, 'text': '\n\n'.join(chunks), 'pages': pages,
            'languages': languages, 'warnings': warnings, 'warning': ' '.join(warnings)}


if __name__ == '__main__':
    try:
        if len(sys.argv) != 4 or sys.argv[1] != '--worker':
            raise ValueError('El trabajador OCR solo se inicia desde Ollama Studio.')
        result = _worker(Path(sys.argv[2]), sys.argv[3])
    except Exception as exc:
        result = {'ok': False, 'error': str(exc)[:1000] or 'El OCR agotó sus recursos.'}
    print(json.dumps(result, ensure_ascii=False))
