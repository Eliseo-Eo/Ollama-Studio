"""Unicode PDF drawing using packaged free fonts and private-runtime ReportLab.

The layout stays in document_exports. Missing glyphs are explicit code points
with a warning, never invisible squares or silently discarded information.
"""
from __future__ import annotations

import io
from pathlib import Path
import threading
import unicodedata

_FONT_FILES = {'regular': 'DejaVuSans.ttf', 'bold': 'DejaVuSans-Bold.ttf',
               'italic': 'DejaVuSans-Oblique.ttf', 'code': 'DejaVuSansMono.ttf',
               'symbols': 'NotoSansSymbols2-Regular.ttf'}
_LOCK = threading.RLock()
_READY = False
_CHECK = '\u2705'


class FontSet:
    def __init__(self):
        try:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
        except ImportError as exc:
            raise ValueError('El PDF Unicode necesita ReportLab del entorno privado. Ejecuta bash INSTALAR.sh --repair; DOCX, TXT y Markdown conservan el texto mientras tanto.') from exc
        self.metrics = pdfmetrics
        global _READY
        with _LOCK:
            if not _READY:
                root = Path(__file__).resolve().parent / 'vendor' / 'fonts'
                for kind, filename in _FONT_FILES.items():
                    path = root / filename
                    if not path.is_file() or path.is_symlink():
                        raise ValueError('Falta una fuente PDF incluida con Ollama Studio. Vuelve a extraer el paquete completo, conservando .portable.')
                    pdfmetrics.registerFont(TTFont('StudioUnicode-' + kind, str(path)))
                _READY = True
        self.coverage = {kind: pdfmetrics.getFont('StudioUnicode-' + kind).face.charToGlyph
                         for kind in _FONT_FILES}

    def select(self, char, kind):
        if char == _CHECK:
            return 'check'
        point = ord(char)
        for candidate in (kind, 'regular', 'symbols'):
            if point in self.coverage[candidate]:
                return candidate
        return None

    def runs(self, text, kind):
        buffer, selected = [], None
        for char in text:
            font = self.select(char, kind) or 'regular'
            if font != selected and buffer:
                yield ''.join(buffer), selected
                buffer = []
            selected = font
            buffer.append(char)
        if buffer:
            yield ''.join(buffer), selected

    def width(self, text, kind, size):
        return sum(len(value) * size if font == 'check' else
                   self.metrics.stringWidth(value, 'StudioUnicode-' + font, size)
                   for value, font in self.runs(text, kind))

    def prepare(self, title, blocks, warnings):
        missing, presentation, astral = set(), False, False

        def clean(value):
            nonlocal presentation, astral
            if isinstance(value, str):
                result = []
                for char in unicodedata.normalize('NFC', value):
                    if char in {'\ufe0f', '\ufe0e', '\u200d'}:
                        presentation = True
                        continue
                    if ord(char) >= 0x1F000:
                        astral = True
                    if char in '\t\n\r' or self.select(char, 'regular'):
                        result.append(char)
                    else:
                        missing.add(ord(char))
                        result.append(f'[U+{ord(char):04X}]')
                return ''.join(result)
            if isinstance(value, list):
                return [clean(item) for item in value]
            if isinstance(value, dict):
                return {key: clean(item) for key, item in value.items()}
            return value

        result = clean(title), clean(blocks)
        if missing:
            points = ', '.join(f'U+{point:04X}' for point in sorted(missing)[:16])
            warnings.append('La fuente PDF no contiene algunos caracteres (' + points +
                            '). Se muestran como [U+XXXX] para identificarlos; DOCX, TXT y Markdown conservan sus caracteres originales.')
        if presentation or astral:
            warnings.append('Los símbolos y emojis del PDF usan fuentes monocromas; las secuencias compuestas pueden mostrarse como símbolos separados.')
        return result


def unicode_renderer(base, fonts):
    """Use the existing paragraph/table pagination with a Unicode drawing backend."""
    class UnicodePDF(base):
        def new_page(self):
            if self.commands:
                self.pages.append(self.commands)
            if len(self.pages) >= 100:
                raise ValueError('El PDF supera 100 páginas. Divide el documento.')
            self.commands = []
            self.y = self.height - self.margin
            if self.pages and self.title:
                from document_exports import _plain_inline
                short = _plain_inline(self.title)
                while fonts.width(short, 'regular', 8) > self.body_width and short:
                    short = short[:-1]
                self.draw_text(short, self.margin, self.y + 16, 8, color=(.36, .4, .46))

        def draw_text(self, text, x, baseline, size, font='regular', color=(0, 0, 0)):
            self.commands.append(('text', text, x, baseline, size, font, color))

        def rectangle(self, x, top, width, height, fill, border=False):
            self.commands.append(('rect', x, top, width, height, fill, border))

        def finish(self):
            from reportlab.pdfgen.canvas import Canvas
            if self.commands:
                self.pages.append(self.commands)
            pages = self.pages or [[]]
            output = io.BytesIO()
            canvas = Canvas(output, pagesize=(self.width, self.height), pageCompression=1,
                            invariant=1, pdfVersion=(1, 4))
            canvas.setTitle(self.title or 'Documento')
            canvas.setCreator('Ollama Studio')

            def draw(text, x, y, size, kind, color):
                canvas.setFillColorRGB(*color)
                for value, font in fonts.runs(text, kind):
                    if font == 'check':
                        for char in value:
                            # A checked square is drawn as vectors with its real
                            # Unicode ActualText, so copying/extracting keeps ✅.
                            canvas._code.append('/Span << /ActualText <FEFF2705> >> BDC')
                            canvas.saveState()
                            canvas.setFillColorRGB(.12, .48, .25)
                            canvas.roundRect(x + size * .06, y - size * .04,
                                             size * .86, size * .86, size * .1, fill=1, stroke=0)
                            canvas.setStrokeColorRGB(1, 1, 1)
                            canvas.setLineWidth(size * .09)
                            path = canvas.beginPath()
                            path.moveTo(x + size * .23, y + size * .38)
                            path.lineTo(x + size * .42, y + size * .18)
                            path.lineTo(x + size * .76, y + size * .64)
                            canvas.drawPath(path)
                            invisible = canvas.beginText(x, y)
                            invisible.setFont('StudioUnicode-regular', size)
                            invisible.setTextRenderMode(3)
                            invisible.textOut(' ')
                            canvas.drawText(invisible)
                            canvas.restoreState()
                            canvas._code.append('EMC')
                            x += size
                    else:
                        name = 'StudioUnicode-' + font
                        canvas.setFont(name, size)
                        # Some ReportLab releases serialize astral ToUnicode
                        # entries as >4-digit BMP values. ActualText retains the
                        # real UTF-16 surrogate pair when copying/extracting.
                        astral = any(ord(char) > 0xFFFF for char in value)
                        if astral:
                            actual = ('\ufeff' + value).encode('utf-16-be').hex().upper()
                            canvas._code.append('/Span << /ActualText <' + actual + '> >> BDC')
                        canvas.drawString(x, y, value)
                        if astral:
                            canvas._code.append('EMC')
                        x += fonts.metrics.stringWidth(value, name, size)

            for number, commands in enumerate(pages, 1):
                for command in commands:
                    if command[0] == 'text':
                        draw(*command[1:])
                    else:
                        _, x, top, width, height, fill, border = command
                        canvas.setFillColorRGB(*fill)
                        canvas.setStrokeColorRGB(.85, .85, .85)
                        canvas.setLineWidth(.5)
                        canvas.rect(x, top - height, width, height, fill=1, stroke=int(border))
                footer = f'Página {number} de {len(pages)}'
                draw(footer, self.width - self.margin - fonts.width(footer, 'regular', 8),
                     30, 8, 'regular', (.4, .4, .4))
                canvas.showPage()
            canvas.save()
            return output.getvalue()

    return UnicodePDF
