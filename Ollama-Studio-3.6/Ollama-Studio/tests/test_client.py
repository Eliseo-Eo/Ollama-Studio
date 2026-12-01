"""Real local HTTP transport tests; these fixtures do not run a language model."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import unittest

from ollama_client import OllamaClient, OllamaError


class WireHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def send_json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def do_GET(self):
        if self.path == '/api/tags':
            self.send_json({'models': [{'name': 'prueba:3b', 'details': {'label': 'Español · visión'}}]})
        else:
            self.send_json({'error': 'not found'}, 404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        scenario = payload.get('scenario', 'split')
        self.server.received.append(payload)
        if scenario == 'error':
            self.send_json({'error': 'fixture does not support tools'}, 400)
            return
        if scenario == 'before_headers':
            self.server.blocked.set()
            self.server.release.wait(1.8)
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson')
        self.send_header('Connection', 'close' if scenario in {'blocked_close', 'split', 'truncated'} else 'keep-alive')
        self.end_headers()
        self.wfile.flush()
        try:
            if scenario in {'blocked_close', 'blocked_keepalive'}:
                self.wfile.write(b'{"message":{"content":"')
                self.wfile.flush()
                self.server.blocked.set()
                self.server.release.wait(1.8)
                self.wfile.write(b'finished"}}\n{"done":true}\n')
                self.wfile.flush()
            elif scenario == 'truncated':
                self.wfile.write(b'{"message":{"content":"partial"}}\n')
                self.wfile.flush()
            else:
                raw = ('\n' + json.dumps({'message': {'content': 'Hola, niño 🛠'}}, ensure_ascii=False) + '\n' + json.dumps({'done': True, 'prompt_eval_count': 12, 'eval_count': 5}) + '\n').encode('utf-8')
                # Split in the middle of ñ and the emoji, as well as across lines.
                cuts = [1, raw.index('ñ'.encode()) + 1, raw.index('🛠'.encode()) + 2, len(raw) - 5, len(raw)]
                position = 0
                for cut in cuts:
                    self.wfile.write(raw[position:cut])
                    self.wfile.flush()
                    position = cut
                    time.sleep(.005)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.close_connection = True


class WireServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self):
        self.blocked = threading.Event()
        self.release = threading.Event()
        self.received = []
        super().__init__(('127.0.0.1', 0), WireHandler)


class ClientWireTests(unittest.TestCase):
    def setUp(self):
        self.server = WireServer()
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.01), daemon=True)
        self.thread.start()
        self.client = OllamaClient(f'http://127.0.0.1:{self.server.server_address[1]}')
        self.addCleanup(self.cleanup_server)

    def cleanup_server(self):
        self.server.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)

    def payload(self, scenario):
        return {'model': 'fixture:3b', 'messages': [{'role': 'user', 'content': 'Prueba áéí'}], 'scenario': scenario}

    def test_json_response_preserves_utf8(self):
        result = self.client.json('/api/tags')
        self.assertEqual(result['models'][0]['details']['label'], 'Español · visión')

    def test_stream_handles_split_ndjson_unicode_and_blank_lines(self):
        output = list(self.client.stream_chat(self.payload('split'), threading.Event()))
        self.assertEqual(output[0]['message']['content'], 'Hola, niño 🛠')
        self.assertTrue(output[-1]['done'])
        self.assertEqual(output[-1]['prompt_eval_count'], 12)
        self.assertTrue(self.server.received[0]['stream'])
        self.assertEqual(self.server.received[0]['messages'][0]['content'], 'Prueba áéí')

    def test_unsupported_tools_status_is_preserved_for_fallback(self):
        with self.assertRaises(OllamaError) as caught:
            list(self.client.stream_chat(self.payload('error'), threading.Event()))
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn('does not support tools', str(caught.exception))

    def test_eof_without_done_is_reported_as_incomplete(self):
        with self.assertRaisesRegex(OllamaError, 'antes de completarla'):
            list(self.client.stream_chat(self.payload('truncated'), threading.Event()))

    def assert_cancel_unblocks(self, scenario):
        stop = threading.Event()
        finished = threading.Event()
        result = []
        def collect():
            try:
                list(self.client.stream_chat(self.payload(scenario), stop))
            except Exception as exc:
                result.append(exc)
            finally:
                finished.set()
        thread = threading.Thread(target=collect, daemon=True)
        thread.start()
        self.assertTrue(self.server.blocked.wait(timeout=1), 'Fixture did not reach blocked response')
        started = time.monotonic()
        stop.set()
        completed = finished.wait(timeout=1)
        # Always release the fixture so a failing cancellation regression cannot
        # leave a live client blocked for the production 300-second timeout.
        self.server.release.set()
        thread.join(timeout=1)
        self.assertTrue(completed, f'Cancellation did not unblock {scenario} within 1 second')
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertTrue(result)
        self.assertIsInstance(result[0], InterruptedError)

    def test_cancel_interrupts_waiting_for_headers(self):
        self.assert_cancel_unblocks('before_headers')

    def test_cancel_interrupts_incomplete_line_keepalive(self):
        self.assert_cancel_unblocks('blocked_keepalive')

    def test_cancel_interrupts_incomplete_line_connection_close(self):
        self.assert_cancel_unblocks('blocked_close')


if __name__ == '__main__':
    unittest.main()
