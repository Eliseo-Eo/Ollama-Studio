"""Local, per-origin browser sessions granted by the owner of a Studio process."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
from dataclasses import dataclass
import hashlib
import json
import os
import re
import secrets
import socket
import struct
import sys
import threading
import time
import webbrowser

HEADER = 'X-Studio-Session'
LOGIN_PATH = '/api/session'
REVOKE_PATH = '/api/session/revoke'
LOGIN_MESSAGE = 'Abre Studio desde su lanzador para recuperar el acceso local.'
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
ORIGIN = re.compile(r'http://127\.0\.0\.1:(\d{1,5})')
PEER = struct.Struct('3i')


def token_digest(value):
    if isinstance(value, str) and TOKEN.fullmatch(value):
        return hashlib.sha256(value.encode('ascii')).digest()
    return None


def local_origin(headers, hosts, *, public_navigation=False):
    """Require a single expected Host and reject browsers from another origin."""
    values = headers.get_all('Host', [])
    if len(values) != 1 or values[0] not in hosts:
        return None
    origin = f'http://{values[0]}'
    supplied = headers.get_all('Origin', [])
    if supplied not in ([], [origin]):
        return None
    site = headers.get('Sec-Fetch-Site')
    if site in ('cross-site', 'same-site'):
        if not public_navigation or headers.get('Sec-Fetch-Mode') != 'navigate':
            return None
    return origin


def request_length(headers):
    lengths = headers.get_all('Content-Length', [])
    if (len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,10}', lengths[0])
            or headers.get('Transfer-Encoding') is not None):
        raise ValueError('Longitud de solicitud inválida.')
    return int(lengths[0])


def read_login_code(handler):
    size = request_length(handler.headers)
    if not 0 < size <= 256 or handler.headers.get_content_type() != 'application/json':
        raise ValueError('Solicitud de acceso inválida.')
    payload = json.loads(handler.rfile.read(size))
    if not isinstance(payload, dict) or set(payload) != {'code'}:
        raise ValueError('Solicitud de acceso inválida.')
    return payload['code']


@dataclass
class Session:
    origin: str
    absolute_until: float
    idle_until: float


class SessionStore:
    """Keep only digests, bound all state, and atomically consume launch grants."""
    def __init__(self, *, clock=time.monotonic, grant_seconds=300, idle_seconds=1800,
                 absolute_seconds=43200, maximum=64):
        self._clock = clock
        self._grant_seconds = grant_seconds
        self._idle_seconds = idle_seconds
        self._absolute_seconds = absolute_seconds
        self._maximum = maximum
        self._grants = {}
        self._sessions = {}
        self._lock = threading.Lock()

    def issue(self, origin):
        code = secrets.token_urlsafe(32)
        digest = token_digest(code)
        with self._lock:
            now = self._clock()
            for old, (_, deadline) in tuple(self._grants.items()):
                if deadline <= now:
                    self._grants.pop(old)
            if len(self._grants) >= self._maximum:
                self._grants.pop(next(iter(self._grants)))
            self._grants[digest] = (origin, now + self._grant_seconds)
        return code

    def launch_url(self, origin):
        return f'{origin}/#studio-access={self.issue(origin)}'

    def exchange(self, code, origin):
        digest = token_digest(code)
        with self._lock:
            grant = self._grants.get(digest)
            now = self._clock()
            if not grant or grant[0] != origin or grant[1] <= now:
                return None
            del self._grants[digest]
            for old, item in tuple(self._sessions.items()):
                if min(item.absolute_until, item.idle_until) <= now:
                    self._sessions.pop(old)
            if len(self._sessions) >= self._maximum:
                oldest = min(self._sessions, key=lambda key: self._sessions[key].idle_until)
                self._sessions.pop(oldest)
            token = secrets.token_urlsafe(32)
            self._sessions[token_digest(token)] = Session(
                origin, now + self._absolute_seconds, now + self._idle_seconds)
        return token

    def authorize(self, presented, origin):
        digest = token_digest(presented)
        return digest if self.active(digest, origin, touch=True) else None

    def active(self, digest, origin, *, touch=False):
        with self._lock:
            entry = self._sessions.get(digest)
            if entry is None:
                return False
            now = self._clock()
            if min(entry.absolute_until, entry.idle_until) <= now:
                self._sessions.pop(digest)
                return False
            if entry.origin != origin:
                return False
            if touch:
                entry.idle_until = now + self._idle_seconds
            return True

    def revoke(self, digest):
        with self._lock:
            self._sessions.pop(digest, None)

    @contextmanager
    def local_access(self, origin):
        """Grant relaunches over a kernel-authenticated local owner channel."""
        match = ORIGIN.fullmatch(origin)
        if not match:
            raise ValueError('Origen de acceso local inválido.')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(socket_address(int(match[1])))
            listener.listen(4)
            listener.settimeout(.2)
            stopped = threading.Event()

            def serve():
                while not stopped.is_set():
                    try:
                        client, _ = listener.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    with client:
                        client.settimeout(.25)
                        try:
                            if same_os_user(client):
                                client.sendall(self.launch_url(origin).encode('ascii'))
                        except OSError:
                            continue

            worker = threading.Thread(target=serve, name='studio-local-access', daemon=True)
            worker.start()
            try:
                yield
            finally:
                stopped.set()
                worker.join(timeout=1)


_setup_leases = set()


@contextmanager
def setup_lease(root, *, allow_current=False):
    """Exclusive lifetime of the maintenance assistant or terminal removal for a root."""
    location = os.fsencode(os.path.realpath(root))
    address = f'\0ollama-studio-setup-{os.geteuid()}-{hashlib.sha256(location).hexdigest()}'
    identity = (os.getpid(), address)
    if allow_current and identity in _setup_leases:
        yield
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as lock:
        try:
            lock.bind(address)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise ValueError('Esta copia ya tiene un asistente de mantenimiento. Ciérralo o termina la operación allí.') from exc
        _setup_leases.add(identity)
        try:
            yield
        finally:
            _setup_leases.remove(identity)


def socket_address(port):
    if not 1024 <= port <= 65535:
        raise ValueError('Usa un puerto local válido.')
    return f'\0ollama-studio-access-{os.geteuid()}-{port}'


def same_os_user(connection):
    _, uid, _ = PEER.unpack(connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER.size))
    return uid == os.geteuid()


def local_launch_url(port):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(2.0)
        connection.connect(socket_address(port))
        if not same_os_user(connection):
            raise PermissionError('El acceso no pertenece al mismo usuario.')
        with connection.makefile('rb') as source:
            raw = source.read(160)
    url = raw.decode('ascii')
    if not re.fullmatch(rf'http://127\.0\.0\.1:{port}/#studio-access=[A-Za-z0-9_-]{{43}}', url):
        raise ValueError('Respuesta inválida del acceso local.')
    return url


def main():
    parser = argparse.ArgumentParser(description='Recupera una sesión local de Ollama Studio o del instalador.')
    parser.add_argument('--port', type=int, required=True, help='Puerto que muestra el lanzador.')
    parser.add_argument('--mostrar-url', action='store_true', help='Muestra un enlace de un uso sólo en una terminal interactiva.')
    args = parser.parse_args()
    if args.mostrar_url and not sys.stdout.isatty():
        parser.error('La URL de acceso sólo se puede mostrar en una terminal interactiva.')
    try:
        url = local_launch_url(args.port)
        if args.mostrar_url:
            print(url)
        elif not webbrowser.open(url):
            raise OSError('No se pudo abrir el navegador. Puedes solicitar el enlace desde una terminal interactiva.')
    except (OSError, ValueError) as exc:
        print(f'No se pudo recuperar el acceso local al puerto {args.port}: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
