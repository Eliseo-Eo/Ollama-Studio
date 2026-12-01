"""Regression cases for the 3.5 audit: real containers and round trips."""
import base64
import io
from pathlib import Path
import shutil
import unittest
import zipfile

from attachments import extract_attachment
from document_exports import render_document
import test_http


def package(parts):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    return buffer.getvalue()


W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def word_parts(extra=''):
    return {'word/document.xml': f'''<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>
      <w:p><w:r><w:t>Cuerpo visible</w:t></w:r></w:p>
      <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Nombre</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>María</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
      {extra}<w:sectPr><w:headerReference w:type="default" r:id="head"/><w:footerReference w:type="default" r:id="foot"/></w:sectPr>
      </w:body></w:document>''',
      'word/_rels/document.xml.rels': f'''<Relationships>
        <Relationship Id="head" Type="{R}/header" Target="header1.xml"/>
        <Relationship Id="foot" Type="{R}/footer" Target="footer1.xml"/>
        <Relationship Id="notes" Type="{R}/footnotes" Target="footnotes.xml"/>
        <Relationship Id="comments" Type="{R}/comments" Target="comments.xml"/>
      </Relationships>''',
      'word/header1.xml': f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:t>CONTRATO-93821 FECHA-2026-11-30</w:t></w:r></w:p></w:hdr>',
      'word/footer1.xml': f'<w:ftr xmlns:w="{W}"><w:p><w:r><w:t>Firma de José</w:t></w:r></w:p></w:ftr>',
      'word/footnotes.xml': f'<w:footnotes xmlns:w="{W}"><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:t>Separador interno</w:t></w:r></w:p></w:footnote><w:footnote w:id="1"><w:p><w:r><w:t>Importe confirmado</w:t></w:r></w:p></w:footnote></w:footnotes>',
      'word/comments.xml': f'<w:comments xmlns:w="{W}"><w:comment w:id="2"><w:p><w:r><w:t>Revisar domicilio</w:t></w:r></w:p></w:comment></w:comments>'}


class DocumentIntegrityTests(unittest.TestCase):
    def test_docx_related_header_footer_notes_and_comments_reach_context(self):
        result = extract_attachment('contrato.docx', package(word_parts()))
        for value in ['Cuerpo visible', 'Nombre\tMaría', 'CONTRATO-93821', 'FECHA-2026-11-30',
                      'Firma de José', 'Importe confirmado', 'Revisar domicilio']:
            self.assertIn(value, result['text'])
        self.assertNotIn('Separador interno', result['text'])
        self.assertTrue(result['text_complete'])
        self.assertEqual(len(result['coverage']['parts_read']), 5)
        self.assertFalse(result['warnings'])

    def test_docx_missing_header_is_partial_not_complete(self):
        parts = word_parts()
        del parts['word/header1.xml']
        result = extract_attachment('incompleto.docx', package(parts))
        self.assertIn('Cuerpo visible', result['text'])
        self.assertFalse(result['text_complete'])
        self.assertFalse(result['coverage']['complete'])
        self.assertTrue(result['coverage']['parts_skipped'])
        self.assertTrue(any('header1.xml' in warning for warning in result['warnings']))

    def test_docx_external_relationship_and_escaping_target_never_read(self):
        for target, attribute in [('https://example.invalid/secret', 'TargetMode="External"'),
                                  ('../secret.xml', '')]:
            with self.subTest(target=target):
                parts = word_parts()
                parts['word/_rels/document.xml.rels'] = f'<Relationships><Relationship Id="head" Type="{R}/header" Target="{target}" {attribute}/></Relationships>'
                parts['secret.xml'] = '<p><t>SHOULD-NOT-BE-CONTEXT</t></p>'
                result = extract_attachment('externo.docx', package(parts))
                self.assertNotIn('SHOULD-NOT-BE-CONTEXT', result['text'])
                self.assertFalse(result['text_complete'])

    def test_docx_embedded_image_and_revision_limits_are_visible(self):
        parts = word_parts('<w:p><w:r><w:t>Actual</w:t><w:drawing/></w:r><w:del><w:r><w:t>Obsoleto</w:t></w:r></w:del></w:p>')
        parts['word/media/image1.png'] = b'not-opened-by-text-extractor'
        result = extract_attachment('imagen.docx', package(parts))
        self.assertIn('Actual', result['text'])
        self.assertNotIn('Obsoleto', result['text'])
        self.assertFalse(result['text_complete'])
        self.assertTrue(any('imágenes' in warning for warning in result['warnings']))
        self.assertTrue(any('control de cambios' in warning for warning in result['warnings']))

    def test_docx_nested_textbox_text_is_not_duplicated(self):
        parts = {'word/document.xml': f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Antes</w:t><w:txbxContent><w:p><w:r><w:t>Nota única</w:t></w:r></w:p></w:txbxContent></w:r></w:p></w:body></w:document>'}
        result = extract_attachment('caja.docx', package(parts))
        self.assertEqual(result['text'].count('Nota única'), 1)

    def test_cobol_extensions_are_text_attachments(self):
        content = b'       IDENTIFICATION DIVISION.\n       PROGRAM-ID. HOLA.\n'
        for suffix in ['cob', 'cbl', 'cpy', 'COB']:
            with self.subTest(suffix=suffix):
                result = extract_attachment('hola.' + suffix, content)
                self.assertEqual(result['text'], content.decode())
                self.assertEqual(result['kind'], 'text')

    @unittest.skipUnless(shutil.which('pdftotext'), 'Poppler required for independent PDF readback')
    def test_unicode_pdf_keeps_accents_symbols_and_astral_text(self):
        result = render_document('pdf', title='Informe ✅', content='María: información, niño.\n\nResultado: ✅ 🛠 😀 α Ж.')
        text = extract_attachment('informe.pdf', result['data'])['text']
        for value in ['Informe ✅', 'María', 'información', 'niño', '✅', '🛠', '😀', 'α', 'Ж']:
            self.assertIn(value, text)

    @unittest.skipUnless(shutil.which('pdftotext'), 'Poppler required for independent PDF readback')
    def test_missing_unicode_glyphs_are_explicit_in_pdf_and_warnings(self):
        result = render_document('pdf', content='中文 🧑')
        text = extract_attachment('informe.pdf', result['data'])['text']
        for point in ['[U+4E2D]', '[U+6587]', '[U+1F9D1]']:
            self.assertIn(point, text)
        self.assertTrue(any('[U+XXXX]' in warning for warning in result['warnings']))


class ArchiveRoundTripTests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request

    def roundtrip(self):
        exported = self.app.project_archive(self.project_id)
        return self.app.import_project({'project': self.project_id, 'name': exported['name'],
                                        'data': base64.b64encode(exported['data']).decode()})

    def test_1001_file_export_can_be_imported_without_loss(self):
        for index in range(1001):
            (self.project / f'archivo-{index}.txt').write_text(str(index))
        result = self.roundtrip()
        self.assertEqual(result['files'], 1001)
        imported = self.project / result['folder']
        for index in [0, 999, 1000]:
            self.assertEqual((imported / f'archivo-{index}.txt').read_text(), str(index))

    def test_own_export_does_not_trip_zip_ratio_guard(self):
        original = '0' * 2_000_000
        (self.project / 'repetido.txt').write_text(original)
        result = self.roundtrip()
        self.assertEqual((self.project / result['folder'] / 'repetido.txt').read_text(), original)

    def test_empty_directories_roundtrip(self):
        (self.project / 'carpeta-vacia').mkdir()
        result = self.roundtrip()
        self.assertEqual(result['files'], 0)
        self.assertTrue((self.project / result['folder'] / 'carpeta-vacia').is_dir())

    def test_export_rejects_case_ambiguous_names_before_returning_archive(self):
        (self.project / 'Nombre.txt').write_text('uno')
        (self.project / 'nombre.txt').write_text('dos')
        with self.assertRaisesRegex(ValueError, 'ambiguo'):
            self.app.project_archive(self.project_id)

    def test_docx_partial_coverage_survives_upload_preview_and_project_tools(self):
        parts = word_parts()
        del parts['word/header1.xml']
        data = package(parts)
        code, uploaded = self.request('POST', '/api/upload', {'name': 'parcial.docx',
                                                            'data': base64.b64encode(data).decode()})
        self.assertEqual(code, 200, uploaded)
        self.assertFalse(uploaded['text_complete'])
        self.assertTrue(uploaded['coverage']['parts_skipped'])
        code, preview = self.request('GET', '/api/attachments/' + uploaded['id'])
        self.assertEqual(code, 200, preview)
        self.assertEqual(preview['warnings'], uploaded['warnings'])
        self.assertFalse(preview['coverage']['complete'])
        (self.project / 'parcial.docx').write_bytes(data)
        workspace = self.app.workspace(self.project_id)
        read = workspace.execute('read_document', {'path': 'parcial.docx'})
        self.assertFalse(read['text_complete'])
        self.assertTrue(read['warnings'])
        self.assertIn('Cuerpo visible', read['text'])

    @unittest.skipUnless(shutil.which('pdftotext'), 'Poppler required for independent PDF readback')
    def test_workspace_pdf_export_is_verified_and_can_be_read(self):
        workspace = self.app.workspace(self.project_id)
        changed = workspace.execute('export_document', {'format': 'pdf', 'path': 'informe.pdf',
                                                        'title': 'Revisión ✅', 'content': 'María programó 🛠 en Arandas.'})
        self.assertTrue(changed['verified'])
        read = workspace.execute('read_document', {'path': 'informe.pdf'})
        self.assertIn('Revisión ✅', read['text'])
        self.assertIn('María programó 🛠 en Arandas.', read['text'])


if __name__ == '__main__':
    unittest.main()
