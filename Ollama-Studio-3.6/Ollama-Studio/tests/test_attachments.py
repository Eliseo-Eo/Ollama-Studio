"""Regression tests for document extraction and hostile/oversized uploads."""
import base64
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import attachments


def package(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as zipped:
        for name, content in files.items():
            zipped.writestr(name, content)
    return output.getvalue()


def small_pdf():
    """A minimal, valid one-page PDF with actual extractable text."""
    stream = b'BT /F1 18 Tf 40 100 Td (Hola Ollama) Tj ET'
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream',
    ]
    output = bytearray(b'%PDF-1.4\n')
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(str(number).encode() + b' 0 obj\n' + obj + b'\nendobj\n')
    xref = len(output)
    output.extend(b'xref\n0 6\n0000000000 65535 f \n')
    for offset in offsets:
        output.extend(f'{offset:010d} 00000 n \n'.encode())
    output.extend(b'trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n' + str(xref).encode() + b'\n%%EOF')
    return bytes(output)


class AttachmentTests(unittest.TestCase):
    def test_text_keeps_unicode_and_normalizes_newlines(self):
        result = attachments.extract_attachment('información.txt', 'Información\r\nNiño\rHola'.encode())
        self.assertEqual(result['kind'], 'text')
        self.assertEqual(result['text'], 'Información\nNiño\nHola')
        self.assertEqual(result['chars'], len(result['text']))

    def test_utf16_bom_is_accepted_but_binary_and_controls_are_not(self):
        self.assertEqual(attachments.extract_attachment('a.txt', 'Hola'.encode('utf-16'))['text'], 'Hola')
        for data in [b'abc\x00foo', b'abc\x1b[31m', b'\xff\x01\xff', 'x\u0081y'.encode()]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                attachments.extract_attachment('a.txt', data)

    def test_upload_and_extracted_text_limits(self):
        with self.assertRaisesRegex(ValueError, '10 MiB'):
            attachments.extract_attachment('huge.txt', b'x' * (10 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, '250,000'):
            attachments.extract_attachment('huge.txt', b'x' * 250001)
        self.assertEqual(attachments.extract_attachment('limit.txt', b'x' * 250000)['chars'], 250000)

    def test_display_name_is_a_basename(self):
        self.assertEqual(attachments.extract_attachment('../../project/a.txt', b'hello')['name'], 'a.txt')
        self.assertEqual(attachments.extract_attachment('C:\\docs\\a.txt', b'hello')['name'], 'a.txt')
        with self.assertRaises(ValueError):
            attachments.extract_attachment('bad\nname.txt', b'hello')

    def test_word_paragraphs_tabs_and_line_breaks(self):
        xml = '<w:document xmlns:w="urn:word"><w:body><w:p><w:r><w:t>Hola</w:t><w:tab/><w:t>mundo</w:t><w:br/><w:t>Segunda línea</w:t></w:r></w:p><w:p><w:r><w:t>Fin</w:t></w:r></w:p></w:body></w:document>'
        result = attachments.extract_attachment('word.docx', package({'word/document.xml': xml}))
        self.assertEqual(result['text'], 'Hola\tmundo\nSegunda línea\nFin')

    def test_excel_sheet_names_shared_strings_inline_cells_and_formulas(self):
        files = {
            'xl/workbook.xml': '<workbook xmlns:r="urn:rel"><sheets><sheet name="Ingresos" r:id="rId1"/></sheets></workbook>',
            'xl/_rels/workbook.xml.rels': '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
            'xl/sharedStrings.xml': '<sst><si><t>Nombre</t></si><si><r><t>María</t></r><r><t> López</t></r></si></sst>',
            'xl/worksheets/sheet1.xml': '<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>Total</t></is></c></row><row r="2"><c r="A2" t="s"><v>1</v></c><c r="C2"><f>2+3</f><v>5</v></c><c r="D2" t="b"><v>1</v></c></row></sheetData></worksheet>',
        }
        text = attachments.extract_attachment('sheet.xlsx', package(files))['text']
        for expected in ['Hoja: Ingresos', 'A1: Nombre', 'C1: Total', 'A2: María López', 'C2: 5 [fórmula: =2+3]', 'D2: VERDADERO']:
            self.assertIn(expected, text)

    def test_excel_does_not_follow_external_relationships(self):
        files = {
            'xl/workbook.xml': '<workbook xmlns:r="urn:rel"><sheets><sheet name="Outside" r:id="rId1"/></sheets></workbook>',
            'xl/_rels/workbook.xml.rels': '<Relationships><Relationship Id="rId1" Target="file:///etc/passwd" TargetMode="External"/></Relationships>',
        }
        with self.assertRaisesRegex(ValueError, 'hojas'):
            attachments.extract_attachment('sheet.xlsx', package(files))

    def test_presentation_slide_order_and_odt_text(self):
        ppt = package({
            'ppt/slides/slide10.xml': '<s><p><t>Diez</t></p></s>',
            'ppt/slides/slide2.xml': '<s><p><t>Dos</t></p></s>',
        })
        text = attachments.extract_attachment('slides.pptx', ppt)['text']
        self.assertLess(text.index('Dos'), text.index('Diez'))
        odt = package({'content.xml': '<doc><h>Título</h><p>Texto <span>con formato</span>.</p></doc>'})
        self.assertEqual(attachments.extract_attachment('notes.odt', odt)['text'], 'Título\nTexto con formato.')

    def test_xml_entity_expansion_is_rejected_in_utf8_and_utf16(self):
        xml = '<!DOCTYPE d [<!ENTITY x "secret">]><document><p><t>&x;</t></p></document>'
        for encoding in ['utf-8', 'utf-16']:
            with self.subTest(encoding=encoding), self.assertRaisesRegex(ValueError, 'entidades'):
                attachments.extract_attachment('bad.docx', package({'word/document.xml': xml.encode(encoding)}))

    def test_zip_bomb_and_duplicate_members_fail(self):
        # The compressed upload is small; its advertised expansion crosses 40 MiB.
        bomb = package({'junk': b'0' * (41 * 1024 * 1024)})
        self.assertLess(len(bomb), attachments.MAX_FILE_BYTES)
        with self.assertRaisesRegex(ValueError, 'descomprimido'):
            attachments.extract_attachment('bomb.docx', bomb)
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('word/document.xml', '<x/>')
            with self.assertWarns(UserWarning):
                archive.writestr('word/document.xml', '<y/>')
        with self.assertRaisesRegex(ValueError, 'duplicadas'):
            attachments.extract_attachment('dup.docx', output.getvalue())

    def test_image_signature_and_metadata(self):
        image = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6tSEAAAAASUVORK5CYII=')
        result = attachments.extract_attachment('sample.png', image)
        self.assertEqual(result['kind'], 'image')
        self.assertEqual(base64.b64decode(result['image']), image)
        with self.assertRaises(ValueError):
            attachments.extract_attachment('fake.png', b'not an image')

    def test_missing_pdf_dependency_is_clear(self):
        with patch('attachments.shutil.which', return_value=None), self.assertRaisesRegex(ValueError, 'poppler-utils'):
            attachments.extract_attachment('paper.pdf', small_pdf())

    @unittest.skipUnless(shutil.which('pdftotext'), 'Optional pdftotext is not installed')
    def test_real_pdf_extraction(self):
        result = attachments.extract_attachment('paper.pdf', small_pdf())
        self.assertIn('Hola Ollama', result['text'])

    def test_pdf_output_limit_is_enforced_while_process_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            program = Path(directory) / 'pdftotext-fake'
            program.write_text('#!/usr/bin/env python3\nimport sys\nsys.stdout.write("x" * 1100000)\n')
            program.chmod(0o755)
            with patch('attachments.shutil.which', return_value=str(program)), self.assertRaisesRegex(ValueError, 'demasiado texto'):
                attachments.extract_attachment('paper.pdf', small_pdf())

    def test_empty_and_legacy_documents_fail_usefully(self):
        for name, data, expected in [('a.txt', b'', 'vacío'), ('a.txt', b'  \n', 'espacios'), ('a.doc', b'old format', 'antiguo'), ('a.zip', b'zip', 'no admitido')]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, expected):
                attachments.extract_attachment(name, data)


if __name__ == '__main__':
    unittest.main()
