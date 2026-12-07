"""Verify actual file containers, Unicode behavior and round-trip contents."""
import csv
import io
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from attachments import extract_attachment
from document_exports import render_document

SAMPLE = '''# Objetivo
Preparar una actividad para **María López** y José. Acción, información, pingüino y niño.

## Pasos
- Leer las instrucciones.
- Guardar el documento.

1. Crear el archivo.
2. Revisar el resultado.

| Persona | Entrega | Estado |
| --- | --- | --- |
| María | 3 | Completa |
| José | 2 | En revisión |

```python
print("Hola, niño")
```
'''
W = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
S = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


class ExportTests(unittest.TestCase):
    def test_csv_preserves_delimited_cells_and_marks_formula_like_text(self):
        result = render_document('csv', title='Inventario', rows=[
            ['Nombre', 'Detalle', 'Cantidad'],
            ['María', 'Incluye coma, comillas "y" salto\nde línea', -2],
            ['José', ' =1+1', None],
        ])
        decoded = list(csv.reader(io.StringIO(result['data'].decode('utf-8'))))
        self.assertEqual(decoded, [
            ['Nombre', 'Detalle', 'Cantidad'],
            ['María', 'Incluye coma, comillas "y" salto\nde línea', '-2'],
            ['José', "' =1+1", ''],
        ])
        self.assertEqual(result['mime_type'], 'text/csv; charset=utf-8')
        self.assertTrue(result['warnings'])

    def test_csv_exports_markdown_headers_without_the_title(self):
        result = render_document('csv', title='Mi informe',
                                 content='| Nombre | Total |\n| --- | --- |\n| Ana | 3 |')
        self.assertEqual(list(csv.reader(io.StringIO(result['data'].decode()))),
                         [['Nombre', 'Total'], ['Ana', '3']])

    def test_text_markdown_are_utf8_and_preserve_unicode(self):
        for format in ['txt', 'md']:
            with self.subTest(format=format):
                result = render_document(format, title='Título', content='Español 🛠 中文\n')
                text = result['data'].decode('utf-8')
                self.assertIn('Título', text)
                self.assertIn('Español 🛠 中文', text)
                self.assertEqual(result['extension'], '.' + format)
                self.assertEqual(result['warnings'], [])

    def test_docx_is_real_openxml_with_styles_table_and_footer(self):
        result = render_document('docx', title='Planeación semanal', content=SAMPLE)
        self.assertTrue(result['data'].startswith(b'PK'))
        with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                if name.endswith(('.xml', '.rels')):
                    ET.fromstring(archive.read(name))
            self.assertIn('word/document.xml', archive.namelist())
            self.assertIn('word/styles.xml', archive.namelist())
            self.assertIn('word/numbering.xml', archive.namelist())
            doc = ET.fromstring(archive.read('word/document.xml'))
            self.assertTrue(doc.findall('.//w:tbl', W))
            self.assertTrue(doc.findall('.//w:tblHeader', W))
            self.assertTrue(doc.findall('.//w:numPr', W))
            self.assertTrue(doc.findall('.//w:pgSz', W))
            self.assertIn(b'PAGE', archive.read('word/footer1.xml'))
        text = extract_attachment('sample.docx', result['data'])['text']
        for value in ['Planeación semanal', 'María López', 'José', 'pingüino', 'En revisión', 'print("Hola, niño")']:
            self.assertIn(value, text)
        self.assertNotIn('**María', text)

    def test_docx_supports_non_latin_and_does_not_duplicate_title(self):
        result = render_document('docx', title='Título', content='# Título\n\nTexto 中文 🛠')
        text = extract_attachment('sample.docx', result['data'])['text']
        self.assertEqual(text.count('Título'), 1)
        self.assertIn('中文 🛠', text)

    def test_pdf_is_real_paged_pdf_not_renamed_text(self):
        text = '\n\n'.join(f'## Sección {i}\n' + ('Información para José y María. ' * 20) for i in range(1, 25))
        result = render_document('pdf', title='Informe en español', content=text)
        self.assertTrue(result['data'].startswith(b'%PDF-1.4'))
        self.assertTrue(result['data'].endswith(b'%%EOF\n'))
        self.assertIn(b'xref', result['data'])
        count = int(re.search(rb'/Type /Pages /Count (\d+)', result['data']).group(1))
        self.assertGreater(count, 2)
        self.assertEqual(result['mime_type'], 'application/pdf')

    @unittest.skipUnless(shutil.which('pdftotext'), 'pdftotext is optional')
    def test_pdf_roundtrip_accents_tables_and_long_content(self):
        result = render_document('pdf', title='Planeación semanal', content=SAMPLE)
        text = extract_attachment('sample.pdf', result['data'])['text']
        for value in ['Planeación semanal', 'María López', 'José', 'pingüino', 'niño', 'Persona', 'Estado', 'En revisión']:
            self.assertIn(value, text)
        self.assertIn('Página 1 de 1', text)

    @unittest.skipUnless(shutil.which('pdftotext'), 'pdftotext is optional')
    def test_pdf_repeated_table_headers_across_pages(self):
        content = '| Nombre | Información |\n| --- | --- |\n' + '\n'.join(f'| Persona {i} | Comentario de prueba número {i} |' for i in range(100))
        result = render_document('pdf', title='Lista de personas', content=content)
        text = extract_attachment('table.pdf', result['data'])['text']
        self.assertIn('Persona 0', text)
        self.assertIn('Persona 99', text)
        self.assertGreater(text.count('Información'), 1)

    @unittest.skipUnless(shutil.which('pdftotext'), 'pdftotext is optional')
    def test_pdf_headings_stay_with_their_following_content(self):
        # These page boundaries exercise a two-line paragraph, a wrapped
        # heading, a chain of headings and the first row of a table.
        cases = [
            (26, '## Encabezado breve',
             'Contenido posterior. ' + 'Información comprobada para la lectura. ' * 5,
             ['Encabezado breve', 'Contenido posterior.']),
            (24, '## Inicio largo ' + ('investigación con resultados y fuentes verificadas ' * 5) + 'final largo',
             'Contenido posterior. ' + 'Información comprobada para la lectura. ' * 5,
             ['Inicio largo', 'final largo', 'Contenido posterior.']),
            (25, '# Encabezado principal\n\n## Encabezado secundario',
             'Contenido posterior. ' + 'Información comprobada para la lectura. ' * 5,
             ['Encabezado principal', 'Encabezado secundario', 'Contenido posterior.']),
            (25, '## Tabla de consulta',
             '| Nombre | Estado |\n| --- | --- |\n| Entrada posterior | Verificada |',
             ['Tabla de consulta', 'Entrada posterior']),
        ]
        for count, heading, following, expected in cases:
            with self.subTest(heading=heading[:50]), tempfile.TemporaryDirectory() as directory:
                content = ('Relleno.\n\n' * count) + heading + '\n\n' + following
                result = render_document('pdf', content=content)
                path = Path(directory) / 'headings.pdf'
                path.write_bytes(result['data'])
                text = subprocess.run([shutil.which('pdftotext'), '-layout', str(path), '-'],
                                      check=True, capture_output=True).stdout.decode('utf-8')
                pages = [' '.join(page.split()) for page in text.split('\f') if page.strip()]
                locations = [next((i for i, page in enumerate(pages) if phrase in page), None)
                             for phrase in expected]
                self.assertNotIn(None, locations)
                self.assertEqual(len(set(locations)), 1, f'Heading separated from its content: {locations}')

    def test_pdf_unicode_is_rendered_or_explicitly_identified(self):
        for text in ['Texto 🛠', '中文']:
            with self.subTest(text=text):
                result = render_document('pdf', title='Documento', content=text)
                self.assertTrue(result['data'].startswith(b'%PDF-'))
                if text == '中文':
                    self.assertTrue(any('[U+XXXX]' in warning for warning in result['warnings']))
        # Composed Spanish characters work even when pasted as combining marks.
        self.assertTrue(render_document('pdf', title='Ti\u0301tulo', content='Accio\u0301n')['data'])

    def test_xlsx_is_real_workbook_with_typed_cells_and_no_formulas(self):
        rows = [['Nombre', 'Cantidad', 'Activo', 'Texto'], ['María', 12, True, '=HYPERLINK("x")'], ['José', 2.5, False, '00123']]
        result = render_document('xlsx', title='Datos escolares', rows=rows)
        with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                if name.endswith(('.xml', '.rels')):
                    ET.fromstring(archive.read(name))
            doc = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            cells = {cell.attrib['r']: cell for cell in doc.findall('.//s:c', S)}
            self.assertEqual(cells['B4'].find('s:v', S).text, '12')
            self.assertEqual(cells['C4'].attrib.get('t'), 'b')
            self.assertEqual(cells['D4'].attrib.get('t'), 'inlineStr')
            self.assertFalse(doc.findall('.//s:f', S))
            self.assertTrue(doc.findall('.//s:pane', S))
            self.assertTrue(doc.findall('.//s:autoFilter', S))
            self.assertEqual(doc.find('s:sheetPr/s:pageSetUpPr', S).attrib['fitToPage'], '1')
        text = extract_attachment('sample.xlsx', result['data'])['text']
        self.assertIn('María', text)
        self.assertIn('=HYPERLINK', text)
        self.assertIn('00123', text)

    def test_xlsx_reads_markdown_table_and_preserves_context_in_notes(self):
        result = render_document('xlsx', title='Notas', content='Contexto importante\n\n| Nombre | Valor |\n| --- | --- |\n| Ana | 3 |')
        text = extract_attachment('sample.xlsx', result['data'])['text']
        self.assertIn('Hoja: Datos', text)
        self.assertIn('Hoja: Notas', text)
        self.assertIn('Contexto importante', text)
        self.assertIn('Ana', text)

    def test_xlsx_csv_and_large_integer_precision(self):
        csv_export = render_document('xlsx', content='Nombre,Cantidad\nMaría,10\nJosé,20')
        text = extract_attachment('csv.xlsx', csv_export['data'])['text']
        self.assertIn('María', text)
        data = render_document('xlsx', rows=[['ID'], [1234567890123456789]])
        self.assertTrue(data['warnings'])
        with zipfile.ZipFile(io.BytesIO(data['data'])) as archive:
            sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            cell = next(c for c in sheet.findall('.//s:c', S) if c.attrib['r'] == 'A2')
            self.assertEqual(cell.attrib['t'], 'inlineStr')
            self.assertEqual(cell.find('s:is/s:t', S).text, '1234567890123456789')

    def test_xlsx_wide_markdown_and_long_notes_preserve_data(self):
        headers = ['Columna ' + str(i) for i in range(20)]
        table = '| ' + ' | '.join(headers) + ' |\n| ' + ' | '.join(['---'] * 20) + ' |\n| ' + ' | '.join(['Valor'] * 20) + ' |'
        context = 'Información útil ' * 300
        result = render_document('xlsx', content=table + '\n\n' + context)
        with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
            notes = ET.fromstring(archive.read('xl/worksheets/sheet2.xml'))
            self.assertTrue(all(float(row.attrib.get('ht', 18)) <= 409 for row in notes.findall('.//s:row', S)))
            self.assertIn(context, ''.join(node.text or '' for node in notes.findall('.//s:t', S)))
        text = extract_attachment('wide.xlsx', result['data'])['text']
        self.assertIn('Columna 19', text)

    def test_invalid_formats_cells_and_control_characters_fail(self):
        cases = [
            ('exe', {'content': 'bad'}),
            ('pdf', {'content': 'bad\x00text'}),
            ('docx', {'content': 'text', 'rows': [['a']]}),
            ('xlsx', {'rows': [['header'], [math.nan]]}),
            ('xlsx', {'rows': [['header'], [{'nested': 'no'}]]}),
            ('xlsx', {'rows': []}),
            ('txt', {'content': ''}),
        ]
        for format, args in cases:
            with self.subTest(format=format, args=args), self.assertRaises(ValueError):
                render_document(format, **args)

    def test_exports_have_no_external_relationships_or_macros(self):
        for format in ['docx', 'xlsx']:
            result = render_document(format, title='Simple', content='Texto [enlace](https://example.test)')
            with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
                self.assertFalse(any('vba' in name.lower() for name in archive.namelist()))
                for name in archive.namelist():
                    if name.endswith('.rels'):
                        self.assertNotIn(b'TargetMode="External"', archive.read(name))

    def test_attachment_preview_metadata_is_distinct_from_full_text(self):
        data = extract_attachment('long.txt', ('a' * 800).encode())
        self.assertEqual(len(data['text']), 800)
        self.assertEqual(data['preview_chars'], 600)
        self.assertTrue(data['preview_truncated'])
        self.assertTrue(data['text_complete'])
        self.assertEqual(data['extraction'], 'plain_text')


if __name__ == '__main__':
    unittest.main()
