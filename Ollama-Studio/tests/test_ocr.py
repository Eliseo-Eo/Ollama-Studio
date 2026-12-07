"""Real OCR of synthetic images plus bounded-worker and limit regressions."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from attachments import extract_attachment
import ocr_tools

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None


def synthetic_image():
    image = Image.new('RGB', (1200, 500), 'white')
    drawing = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype('DejaVuSans.ttf', 60)
    except OSError:
        font = ImageFont.load_default(size=60)
    drawing.text((70, 100), 'Ollama Studio\nLectura local 12345', font=font, fill='black', spacing=35)
    return image


def image_bytes(format='PNG'):
    output = io.BytesIO()
    synthetic_image().save(output, format=format)
    return output.getvalue()


class OCRTests(unittest.TestCase):
    @unittest.skipUnless(Image and shutil.which('tesseract'), 'Optional Tesseract/Pillow unavailable')
    def test_actual_tesseract_image_becomes_text_without_image_payload(self):
        for format, extension in [('PNG', '.png'), ('JPEG', '.jpg'), ('WEBP', '.webp')]:
            with self.subTest(format=format):
                result = extract_attachment('scan' + extension, image_bytes(format), ocr=True)
                self.assertEqual(result['kind'], 'text')
                self.assertEqual(result['extraction'], 'tesseract')
                self.assertNotIn('image', result)
                self.assertIn('Ollama Studio', result['text'])
                self.assertIn('12345', result['text'])
                self.assertEqual(result['ocr_pages'], 1)
                self.assertIn('errores', result['warning'])
                self.assertIn(result['ocr_languages'], {'eng', 'spa', 'spa+eng'})

    @unittest.skipUnless(Image and all(shutil.which(tool) for tool in ('tesseract', 'pdfinfo', 'pdftoppm')), 'Optional OCR/PDF tools unavailable')
    def test_actual_scanned_pdf_is_rasterized_and_recognized(self):
        result = extract_attachment('scan.pdf', image_bytes('PDF'), ocr=True)
        self.assertIn('Ollama Studio', result['text'])
        self.assertIn('12345', result['text'])
        self.assertTrue(result['text'].startswith('Página 1'))
        self.assertEqual(result['source_format'], 'pdf')

    @unittest.skipUnless(Image, 'Optional Pillow unavailable')
    def test_ocr_off_keeps_image_and_plain_text_does_not_need_tesseract(self):
        with patch('ocr_tools.extract_ocr', side_effect=AssertionError('OCR must stay off')):
            image = extract_attachment('picture.png', image_bytes())
            self.assertEqual(image['kind'], 'image')
            self.assertEqual(extract_attachment('notes.txt', b'Already text', ocr=True)['text'], 'Already text')

    def test_languages_prioritize_spanish_and_english_only_when_available(self):
        self.assertEqual(ocr_tools._languages('List of available languages (3):\neng\nosd\nspa\n'), 'spa+eng')
        self.assertEqual(ocr_tools._languages('eng\nosd\n'), 'eng')
        with self.assertRaisesRegex(ValueError, 'idioma'):
            ocr_tools._languages('osd\ndeu\n')

    def test_page_limit_rejects_instead_of_returning_first_ten(self):
        self.assertEqual(ocr_tools._page_count('Pages: 10\n'), 10)
        with self.assertRaisesRegex(ValueError, '11 páginas.*hasta 10'):
            ocr_tools._page_count('Pages: 11\n')
        with self.assertRaisesRegex(ValueError, 'comprobar'):
            ocr_tools._page_count('Pages: unknown\n')

    def test_missing_tesseract_and_pdf_tools_fail_explicitly(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.pdf'
            source.write_bytes(b'%PDF-test')
            with patch('ocr_tools._set_limits'), patch('ocr_tools.shutil.which', return_value=None):
                with self.assertRaisesRegex(ValueError, 'Tesseract'):
                    ocr_tools._worker(source, '.pdf')
            with patch('ocr_tools._set_limits'), patch('ocr_tools._command', return_value='eng\n'), patch('ocr_tools.shutil.which', side_effect=lambda name: '/fake/tesseract' if name == 'tesseract' else None):
                with self.assertRaisesRegex(ValueError, 'poppler-utils'):
                    ocr_tools._worker(source, '.pdf')

    def test_inputs_and_ocr_flag_are_validated_before_worker(self):
        with self.assertRaisesRegex(ValueError, 'solo admite'):
            ocr_tools.extract_ocr(b'x', '.exe')
        with self.assertRaisesRegex(ValueError, '10 MiB'):
            ocr_tools.extract_ocr(b'x' * (ocr_tools.MAX_INPUT + 1), '.png')
        with self.assertRaisesRegex(ValueError, 'opción OCR'):
            extract_attachment('a.txt', b'Text', ocr='yes')
        with self.assertRaisesRegex(ValueError, 'cabecera PDF'):
            extract_attachment('a.pdf', b'not a PDF', ocr=True)

    def test_global_deadline_and_text_limit_are_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.png'
            source.write_bytes(b'image')
            def command(args, directory, deadline):
                if '--list-langs' in args:
                    return 'eng\n'
                (directory / 'recognized.txt').write_text('a' * (ocr_tools.MAX_CHARS + 1))
                return ''
            with patch('ocr_tools._set_limits'), patch('ocr_tools.shutil.which', return_value='/fake/tesseract'), patch('ocr_tools._command', side_effect=command):
                with self.assertRaisesRegex(ValueError, '250,000'):
                    ocr_tools._worker(source, '.png')
            with self.assertRaisesRegex(ValueError, '60 segundos'):
                ocr_tools._command(['unused'], Path(folder), time.monotonic() - 1)

    def test_blank_ocr_does_not_pretend_document_was_analyzed(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.png'
            source.write_bytes(b'image')
            def command(args, directory, deadline):
                if '--list-langs' in args:
                    return 'eng\n'
                (directory / 'recognized.txt').write_text(' \n')
                return ''
            with patch('ocr_tools._set_limits'), patch('ocr_tools.shutil.which', return_value='/fake/tesseract'), patch('ocr_tools._command', side_effect=command):
                with self.assertRaisesRegex(ValueError, 'no encontró texto'):
                    ocr_tools._worker(source, '.png')

    def test_pdf_raster_uses_bounded_scale_and_rejects_oversized_image(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.pdf'
            source.write_bytes(b'%PDF-test')
            calls = []
            def command(args, directory, deadline):
                calls.append(args)
                if '--list-langs' in args:
                    return 'eng\n'
                if args[0].endswith('pdfinfo'):
                    return 'Pages: 1\n'
                if args[0].endswith('pdftoppm'):
                    with (directory / 'page.png').open('wb') as output:
                        output.truncate(ocr_tools.MAX_RASTER + 1)
                    return ''
                raise AssertionError('Tesseract must not receive an oversized raster')
            with patch('ocr_tools._set_limits'), patch('ocr_tools.shutil.which', side_effect=lambda name: '/fake/' + name), patch('ocr_tools._command', side_effect=command):
                with self.assertRaisesRegex(ValueError, '20 MiB'):
                    ocr_tools._worker(source, '.pdf')
            raster_call = next(args for args in calls if args[0].endswith('pdftoppm'))
            self.assertEqual(raster_call[raster_call.index('-scale-to') + 1], '1800')
            self.assertIn('-singlefile', raster_call)

    def test_worker_applies_memory_cpu_and_file_limits_on_linux(self):
        if not sys.platform.startswith('linux'):
            self.skipTest('Linux resource limits')
        import resource
        with patch('resource.setrlimit') as limits:
            ocr_tools._set_limits()
        self.assertEqual(limits.call_args_list[0].args, (resource.RLIMIT_AS, (1024 ** 3, 1024 ** 3)))
        self.assertEqual(limits.call_args_list[1].args, (resource.RLIMIT_CPU, (60, 60)))
        self.assertEqual(limits.call_args_list[2].args, (resource.RLIMIT_FSIZE, (32 * 1024 ** 2, 32 * 1024 ** 2)))

    @unittest.skipUnless(os.name == 'posix', 'Process-group cleanup uses POSIX')
    def test_cancel_kills_worker_and_descendant_process(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'child.pid'
            program = 'import pathlib,subprocess,sys,time; child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]);pathlib.Path(sys.argv[1]).write_text(str(child.pid));time.sleep(30)'
            process = subprocess.Popen([sys.executable, '-c', program, str(marker)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            try:
                deadline = time.monotonic() + 2
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(marker.exists())
                child = int(marker.read_text())
                stop = threading.Event()
                stop.set()
                with self.assertRaises(InterruptedError):
                    ocr_tools._wait_worker(process, stop=stop, timeout=2)
                self.assertIsNotNone(process.poll())
                state = Path(f'/proc/{child}/stat')
                deadline = time.monotonic() + 1
                while state.exists() and state.read_text().split()[2] != 'Z' and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(not state.exists() or state.read_text().split()[2] == 'Z')
            finally:
                ocr_tools._kill_group(process)
                process.wait(timeout=2)

    def test_parent_deadline_terminates_blocked_worker(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=(os.name == 'posix'))
        with self.assertRaisesRegex(ValueError, '65 segundos'):
            ocr_tools._wait_worker(process, timeout=.05)
        self.assertIsNotNone(process.poll())


if __name__ == '__main__':
    unittest.main()
