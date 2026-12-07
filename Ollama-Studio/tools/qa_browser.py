#!/usr/bin/env python3
"""Optional browser regression. Uses a controlled model and temporary files.

Requires Python Playwright and a Chromium executable. It does not download a
browser/model or contact Internet. This test verifies application behavior,
not the reasoning ability of a real LLM.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from ollama_studio import App, Server
from test_http import ModelFixture, text_response


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', default=shutil.which('chromium') or shutil.which('google-chrome'))
    args = parser.parse_args()
    if not args.browser:
        parser.error('Indica --browser /ruta/a/chromium. No se descarga ningún navegador.')
    from playwright.sync_api import sync_playwright
    args.output.mkdir(parents=True, exist_ok=True)
    errors, checks = [], []
    with tempfile.TemporaryDirectory(prefix='studio-ui-') as folder:
        base = Path(folder)
        project = base / 'project'
        project.mkdir()
        client = ModelFixture()
        app = App(base / 'state', client, project)
        app.test_capability = False
        server = Server(('127.0.0.1', 0), app)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=args.browser, headless=True,
                                                      args=['--no-sandbox'])
                page = browser.new_page(viewport={'width': 1440, 'height': 1000}, device_scale_factor=1)
                page.on('pageerror', lambda exc: errors.append(str(exc)))
                origin = 'http://127.0.0.1:' + str(server.server_address[1])
                page.goto(server.sessions.launch_url(origin), wait_until='networkidle')
                assert not page.evaluate('location.hash'), 'The access grant must leave the URL immediately.'
                page.wait_for_function("document.getElementById('connectionText').textContent.includes('conectado')")
                page.locator('#topSettings').click()
                page.locator('#interfaceFont').select_option('large')
                page.locator('#contextSize').select_option('8192')
                page.wait_for_function("document.getElementById('preferencesStatus').textContent.startsWith('Preferencias guardadas')")
                page.locator('[data-close="settingsDialog"]').click()
                page.reload(wait_until='networkidle')
                assert page.locator('html').get_attribute('data-font') == 'large'
                assert app.preferences()['options']['num_ctx'] == 8192
                assert page.evaluate('Object.keys(localStorage).length') == 0
                checks.append('Preferences persist across page reload in private server data; no localStorage.')
                page.locator('[data-mode="chat"]').click()
                client.responses.append(text_response('## Prueba local\n\n| Archivo | Estado |\n|---|---|\n| demo.py | Listo |\n\n[Documentación](https://example.com/docs?q=uno&x=dos)\n\n<script>window.bad=true</script> [No abrir](javascript:alert(1))\n\n```python\nprint("Hola")\n```'))
                page.locator('#prompt').fill('Muestra una tabla y un ejemplo de código.')
                page.locator('#submitButton').click()
                page.locator('.result-badge').last.wait_for(timeout=15000)
                assert page.locator('.markdown-table tbody tr').count() == 1
                link = page.locator('a[href="https://example.com/docs?q=uno&x=dos"]')
                assert link.count() == 1
                assert link.get_attribute('rel') == 'noopener noreferrer'
                assert page.locator('a[href^="javascript:"]').count() == 0
                assert page.evaluate('window.bad === undefined')
                assert page.locator('.code-block code').inner_text() == 'print("Hola")'
                checks.append('Chat renders tables, HTTP links and copyable code while escaping active HTML/unsafe links.')
                composer = page.locator('#composer').bounding_box()
                assert composer and composer['y'] > 500
                page.screenshot(path=str(args.output / 'desktop.png'), full_page=True)
                page.set_viewport_size({'width': 390, 'height': 844})
                page.wait_for_timeout(250)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                composer = page.locator('#composer').bounding_box()
                assert composer and composer['x'] >= 0 and composer['x'] + composer['width'] <= 391
                assert page.locator('#prompt').is_visible()
                page.screenshot(path=str(args.output / 'mobile.png'), full_page=True)
                checks.append('Composer stays below conversation and mobile viewport has no document-level horizontal overflow.')
                assert not errors, errors
                browser.close()
        finally:
            for job in app.jobs.values():
                job.stop.set()
            server.shutdown()
            server.server_close()
            thread.join(3)
    report = {'ok': True, 'model': 'controlled fixture; not real Ollama inference', 'checks': checks, 'browser_errors': errors}
    (args.output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
