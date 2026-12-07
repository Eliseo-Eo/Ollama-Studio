"""Small dependency-free Ollama HTTP client restricted to the local machine."""
from __future__ import annotations
import http.client
import json
import socket
import threading
from urllib.parse import urlsplit


class OllamaError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status
        self.status_code = status


class OllamaClient:
    def __init__(self, base_url='http://127.0.0.1:11434', *, private_target=None):
        url = urlsplit(base_url)
        if url.scheme != 'http' or url.hostname not in {'localhost', '127.0.0.1', '::1'} or url.path not in {'', '/'} or url.query or url.username:
            raise ValueError('Ollama debe ser local: http://127.0.0.1:11434 (se permite cambiar el puerto).')
        self.host, self.port = url.hostname, url.port or 80
        self.base_url = base_url.rstrip('/')
        self.private_target = private_target

    def _connection(self, timeout=30):
        if self.private_target is None:
            return http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            target = self.private_target()
        except (OSError, ValueError) as exc:
            raise OllamaError('El motor privado de Studio no está disponible.') from exc
        return PrivateConnection(target, self.private_target, timeout)

    @staticmethod
    def _error(response):
        raw = response.read(16384).decode('utf-8', 'replace')
        try:
            raw = json.loads(raw).get('error', raw)
        except (ValueError, AttributeError):
            pass
        return OllamaError(f'Ollama respondió HTTP {response.status}: {raw}', response.status)

    def json(self, path, data=None, *, timeout=30):
        if path not in {'/api/tags', '/api/show', '/api/ps', '/api/version', '/api/chat', '/api/generate'}:
            raise ValueError('Ruta de Ollama no permitida.')
        conn = self._connection(timeout=timeout)
        response = None
        try:
            encoded = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
            conn.request('POST' if data is not None else 'GET', path, body=encoded, headers={'Content-Type': 'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                raise self._error(response)
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise OllamaError('La respuesta de Ollama supera el límite esperado.')
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise OllamaError('Ollama devolvió una respuesta inválida.')
            if value.get('error'):
                raise OllamaError(str(value['error']))
            return value
        except (OSError, http.client.HTTPException) as exc:
            raise OllamaError('No se pudo conectar con Ollama local. Comprueba que esté iniciado en ' + self.base_url + '. ' + str(exc)) from exc
        finally:
            if response is not None:
                response.close()
            conn.close()

    def stream_chat(self, payload, stop):
        conn = self._connection(timeout=300)
        finished = threading.Event()
        wire_socket = None
        response = None
        def watch_cancel():
            while not finished.wait(0.1):
                if stop.is_set():
                    # With Connection: close, getresponse() transfers the socket
                    # to HTTPResponse and clears conn.sock before readline().
                    sock = conn.sock or wire_socket
                    if sock:
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                    conn.close()
                    return
        watcher = threading.Thread(target=watch_cancel, daemon=True)
        watcher.start()
        try:
            if stop.is_set():
                raise InterruptedError('Tarea detenida.')
            data = json.dumps({**payload, 'stream': True}, ensure_ascii=False).encode()
            conn.request('POST', '/api/chat', data, {'Content-Type': 'application/json', 'Accept': 'application/x-ndjson'})
            wire_socket = conn.sock
            response = conn.getresponse()
            if response.status != 200:
                raise self._error(response)
            seen_done = False
            while not stop.is_set():
                line = response.readline(2 * 1024 * 1024 + 1)
                if stop.is_set():
                    raise InterruptedError('Tarea detenida.')
                if not line:
                    break
                if len(line) > 2 * 1024 * 1024:
                    raise OllamaError('Ollama produjo un fragmento demasiado grande.')
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError as exc:
                    raise OllamaError('La transmisión de Ollama no contiene JSON válido.') from exc
                if item.get('error'):
                    raise OllamaError(str(item['error']))
                yield item
                if item.get('done'):
                    seen_done = True
                    break
            if stop.is_set():
                raise InterruptedError('Tarea detenida.')
            if not seen_done:
                raise OllamaError('Ollama cerró la transmisión antes de completarla; no se ejecutó una orden parcial.')
        except (OSError, http.client.HTTPException) as exc:
            if stop.is_set():
                raise InterruptedError('Tarea detenida.') from exc
            raise OllamaError('Se interrumpió la conexión con Ollama: ' + str(exc)) from exc
        finally:
            finished.set()
            if response is not None:
                response.close()
            conn.close()
            watcher.join(timeout=0.3)


class PrivateConnection(http.client.HTTPConnection):
    def __init__(self, target, resolver, timeout):
        self.target, self.resolver = target, resolver
        port = urlsplit(target[0]).port
        super().__init__('127.0.0.1', port, timeout=timeout)

    def connect(self):
        # An endpoint can be reused by another process between attempts.
        # Recheck after the TCP handshake and before transmitting application data.
        super().connect()
        try:
            if self.resolver() != self.target:
                raise OSError('La identidad del motor privado cambió durante la conexión.')
        except (OSError, ValueError) as exc:
            self.close()
            raise OSError('No se confirmó la identidad del motor privado.') from exc
