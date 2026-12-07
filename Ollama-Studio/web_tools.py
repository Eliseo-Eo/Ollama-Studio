"""Optional web tools. Local inference never sends its conversation to search.

Network work runs in a bounded child process. The reader uses direct, validated
IP connections, hostname-verified TLS, and a newly validated target on every
redirect. It does not use browser sessions, proxies, cookies or JavaScript.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import http.client
import importlib.metadata
import importlib.util
import ipaddress
import io
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import ssl
import subprocess
import sys
import time
import zlib
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

DDGS_VERSION = "9.16.1"
MAX_BODY = 2 * 1024 * 1024
MAX_TEXT = 150000
MAX_FRAGMENT = 12000
WORKER_TIMEOUT = 22
MAX_WORKER_OUTPUT = 1200000
WEB_NAMES = frozenset({"web_search", "web_read"})


class WebError(ValueError):
    def __init__(self, message, *, code=None, phase=None, attempts=None, http_status=None):
        super().__init__(message)
        self.code = code
        self.phase = phase
        self.attempts = list(attempts or [])
        self.http_status = http_status

    def details(self):
        return {key: value for key, value in {
            "code": self.code, "phase": self.phase, "attempts": self.attempts,
            "http_status": self.http_status}.items() if value is not None and value != []}


def _schema(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required, "additionalProperties": False}}}


WEB_SCHEMAS = [
    _schema("web_search", "Busca en Internet. Devuelve enlaces y fragmentos, no páginas leídas; cita sus URLs. Envía solo una consulta pública breve.",
            {"query": {"type": "string", "minLength": 1, "maxLength": 500},
             "kind": {"type": "string", "enum": ["text", "news"]},
             "time_range": {"type": "string", "enum": ["day", "week", "month"]},
             "max_results": {"type": "integer", "minimum": 1, "maximum": 6}}, ["query"]),
    _schema("web_read", "Lee texto público de una URL HTTP(S), sin JavaScript ni inicio de sesión. Usa offset para continuar.",
            {"url": {"type": "string", "maxLength": 4096},
             "offset": {"type": "integer", "minimum": 0},
             "limit": {"type": "integer", "minimum": 256, "maximum": MAX_FRAGMENT}}, ["url"]),
]


def _cancelled(stop):
    if stop is not None and stop.is_set():
        raise InterruptedError("Consulta web detenida.")


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _public_ip(value):
    try:
        addr = ipaddress.ip_address(value)
    except ValueError as exc:
        raise WebError("La dirección de red no es válida.") from exc
    if isinstance(addr, ipaddress.IPv4Address):
        # Cover special-purpose ranges whose classification differs between
        # Python releases, including deprecated relay and dummy addresses.
        if addr in ipaddress.ip_network("192.0.0.0/24") or addr in ipaddress.ip_network("192.88.99.0/24"):
            raise WebError("No se permiten direcciones de red de uso especial.")
    else:
        # Reject transition mechanisms that can embed a different IPv4 target.
        if addr.ipv4_mapped or addr.sixtofour or addr.teredo or addr in ipaddress.ip_network("64:ff9b::/96") or addr in ipaddress.ip_network("64:ff9b:1::/48") or addr in ipaddress.ip_network("2001::/23") or addr in ipaddress.ip_network("3fff::/20"):
            raise WebError("La lectura web no admite direcciones IPv6 de transición.")
    if not addr.is_global or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        raise WebError("La lectura web solo admite direcciones públicas; se bloqueó una dirección local, privada o reservada.")
    return addr


def normalize_url(url, *, configured_endpoint=False):
    """Validate syntax without DNS. Only a trusted configured endpoint may loop back."""
    if not isinstance(url, str) or not 1 <= len(url) <= 4096:
        raise WebError("Usa una URL HTTP(S) de hasta 4096 caracteres.")
    if any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url:
        raise WebError("La URL contiene espacios, controles o barras no válidas.")
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise WebError("La URL no es válida.") from exc
    if scheme not in {"http", "https"} or not host or parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise WebError("Solo se permiten URLs HTTP(S) sin usuario ni contraseña.")
    if "%" in host:
        raise WebError("No se permiten zonas IPv6 ni nombres de servidor codificados.")
    host = host.rstrip(".").lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise WebError("El nombre del sitio no es válido.") from exc
        if len(host) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            raise WebError("El nombre del sitio no es válido.")
    local_endpoint = configured_endpoint and host in {"127.0.0.1", "::1", "localhost"}
    if literal is not None and not local_endpoint:
        _public_ip(str(literal))
    if literal is None and not local_endpoint and ("." not in host or host.endswith((".localhost", ".local", ".internal", ".lan", ".home"))):
        raise WebError("No se permite leer nombres de la red local.")
    port = port if port is not None else (443 if scheme == "https" else 80)
    if not 1 <= port <= 65535 or (not configured_endpoint and port not in {80, 443}):
        raise WebError("La lectura pública solo admite los puertos HTTP 80 y HTTPS 443.")
    display_host = "[" + host + "]" if ":" in host else host
    authority = display_host + (":" + str(port) if port != (443 if scheme == "https" else 80) else "")
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
    normalized = urlunsplit((scheme, authority, path, query, ""))
    if len(normalized) > 4096:
        raise WebError("La URL codificada supera 4096 caracteres.")
    return normalized


def searxng_endpoint(base):
    value = normalize_url(base, configured_endpoint=True)
    parts = urlsplit(value)
    if parts.query:
        raise WebError("Configura la URL de SearXNG sin parámetros de consulta.")
    path = parts.path.rstrip("/")
    if not path.endswith("/search"):
        path += "/search"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


class _DeadlineReader(io.RawIOBase):
    """HTTPResponse's buffered input, with an absolute deadline on every recv."""
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.closed:
            raise ValueError("Lectura sobre una respuesta cerrada.")
        self.owner._timeout()
        return self.owner.socket.recv_into(buffer)

    def close(self):
        if not self.closed:
            super().close()
            self.owner._reader_closed()


class _DeadlineSocket:
    """Keep the validated socket alive until its response reader is closed.

    HTTPConnection.getresponse() closes its connection for HTTP/1.0 or a
    Connection: close response. Ownership of the body then belongs to the file
    returned by makefile(). Unlike a stale raw-socket loop, this adapter never
    calls settimeout after the last reader has closed the actual descriptor.
    """
    def __init__(self, sock, deadline):
        self.socket = sock
        self.deadline = deadline
        self.readers = 0
        self.closing = False

    def _timeout(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Se agotó el presupuesto total de lectura.")
        self.socket.settimeout(min(4, remaining))

    def sendall(self, data):
        self._timeout()
        return self.socket.sendall(data)

    def makefile(self, mode):
        if mode != 'rb' or self.closing:
            raise ValueError("Modo de lectura HTTP no permitido.")
        self.readers += 1
        return io.BufferedReader(_DeadlineReader(self))

    def _reader_closed(self):
        self.readers -= 1
        if self.closing and self.readers == 0:
            self.socket.close()

    def close(self):
        self.closing = True
        if self.readers == 0:
            self.socket.close()


def _decode_http_body(body, encoding):
    """Bound both compressed input and expanded output; reject partial streams."""
    encoding = encoding.strip().lower()
    if encoding in {'', 'identity'}:
        return body
    if encoding not in {'gzip', 'x-gzip', 'deflate'}:
        raise WebError("El sitio usa una compresión no compatible; solo se admiten gzip y deflate.", code='unsupported_encoding', phase='decode')
    modes = [zlib.MAX_WBITS | 16] if encoding in {'gzip', 'x-gzip'} else [zlib.MAX_WBITS, -zlib.MAX_WBITS]
    last_error = None
    for mode in modes:
        try:
            decoder = zlib.decompressobj(mode)
            expanded = decoder.decompress(body, MAX_BODY + 1)
            if len(expanded) > MAX_BODY or decoder.unconsumed_tail:
                raise WebError("El contenido descomprimido supera el límite de 2 MiB.", code='body_limit', phase='decode')
            if not decoder.eof:
                raise WebError("La respuesta comprimida está incompleta.", code='incomplete_body', phase='decode')
            if decoder.unused_data:
                raise WebError("La respuesta contiene datos adicionales o varias secuencias comprimidas; no se pudo validar como una sola página.", code='invalid_compression', phase='decode')
            return expanded
        except zlib.error as exc:
            last_error = exc
    raise WebError("No se pudo descomprimir la página: " + str(last_error)[:160], code='invalid_compression', phase='decode')


class SafeHTTP:
    """Small direct HTTP transport; public destinations are resolved exactly once."""
    def __init__(self, *, timeout=15, resolver=None, socket_factory=None, tls_context=None):
        self.timeout = timeout
        self.resolver = resolver or socket.getaddrinfo
        self.socket_factory = socket_factory or socket.socket
        self.tls_context = tls_context

    def _addresses(self, host, port, local):
        if local:
            # Never let DNS change the meaning of a configured localhost name.
            if host == "::1":
                return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::1", port, 0, 0))]
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]
        values = self.resolver(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        if not values or len(values) > 32:
            raise WebError("El sitio no devolvió una dirección pública utilizable.")
        checked = []
        for family, kind, proto, canonical, address in values:
            if family not in {socket.AF_INET, socket.AF_INET6} or kind != socket.SOCK_STREAM:
                continue
            _public_ip(address[0])  # Reject mixed public/private responses too.
            item = (family, kind, proto, canonical, address)
            if item not in checked:
                checked.append(item)
        if not checked:
            raise WebError("No hay una dirección pública compatible para ese sitio.")
        # Validate ALL answers before choosing an address. Prefer IPv4 on
        # desktops with an advertised but unusable IPv6 route.
        return sorted(checked, key=lambda item: item[0] != socket.AF_INET)

    def _request(self, url, *, configured=False, deadline=None):
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
        local = configured and host in {"127.0.0.1", "::1", "localhost"}
        try:
            addresses = self._addresses(host, port, local)
        except OSError as exc:
            raise WebError("No se pudo resolver el sitio (DNS): " + str(exc)[:200], code='dns_error', phase='dns') from exc
        ipv4 = [item for item in addresses if item[0] == socket.AF_INET]
        ipv6 = [item for item in addresses if item[0] == socket.AF_INET6]
        addresses = (ipv4[:3] + ipv6[:3]) if ipv4 and ipv6 else addresses[:6]
        attempts = []
        for family, kind, proto, _, address in addresses:
            connection = None
            sock = None
            owned = None
            response = None
            phase = 'connect'
            started = time.monotonic()
            attempt = {"address": address[0], "family": "IPv4" if family == socket.AF_INET else "IPv6"}
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                sock = self.socket_factory(family, kind, proto)
                sock.settimeout(min(2, remaining))
                sock.connect(address)  # Validated numeric address: no second DNS lookup.
                if ipaddress.ip_address(sock.getpeername()[0]) != ipaddress.ip_address(address[0]):
                    raise WebError("La conexión no coincide con la dirección pública validada.")
                if parts.scheme == "https":
                    phase = 'tls'
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Se agotó el presupuesto antes de establecer TLS.')
                    sock.settimeout(min(4, remaining))
                    context = self.tls_context or ssl.create_default_context()
                    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
                        raise WebError("Se requiere validación TLS y del nombre del sitio.")
                    sock = context.wrap_socket(sock, server_hostname=host)
                phase = 'request'
                connection = http.client.HTTPConnection(host, port, timeout=min(4, remaining))
                owned = _DeadlineSocket(sock, deadline)
                connection.sock = owned
                target = parts.path or "/"
                if parts.query:
                    target += "?" + parts.query
                connection.request("GET", target, headers={"Host": parts.netloc,
                    "User-Agent": "OllamaStudio/3.4 (public-text-reader)",
                    "Accept": "text/html,text/plain,application/xhtml+xml,application/json;q=0.8",
                    "Accept-Encoding": "gzip, deflate", "Connection": "close"})
                phase = 'headers'
                response = connection.getresponse()
                headers = {key.lower(): value for key, value in response.getheaders()}
                if sum(len(key) + len(value) for key, value in response.getheaders()) > 65536:
                    raise WebError("El sitio devolvió demasiados encabezados.")
                if response.status in {301, 302, 303, 307, 308}:
                    return {"status": response.status, "headers": headers, "body": b""}
                if response.status < 200 or response.status >= 300:
                    raise WebError(f"El sitio respondió HTTP {response.status}. No se intenta evitar bloqueos ni iniciar sesión.", code='http_status', phase=phase, http_status=response.status)
                length = headers.get("content-length")
                if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
                    raise WebError("La página supera el límite de lectura de 2 MiB.")
                chunks, count = [], 0
                phase = 'body'
                while not response.isclosed():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("El sitio agotó el presupuesto total de lectura.")
                    block = response.read1(min(65536, MAX_BODY + 1 - count))
                    if not block:
                        break
                    count += len(block)
                    if count > MAX_BODY:
                        raise WebError("La página supera el límite de lectura de 2 MiB.")
                    chunks.append(block)
                if response.length not in {None, 0}:
                    raise http.client.IncompleteRead(b''.join(chunks), response.length)
                phase = 'decode'
                body = _decode_http_body(b''.join(chunks), headers.get('content-encoding', 'identity'))
                attempts.append({**attempt, 'phase': 'done', 'ok': True, 'elapsed': round(time.monotonic() - started, 3)})
                return {"status": response.status, "headers": headers, "body": body,
                        'transport': {'attempts': attempts, 'encoded_bytes': count, 'decoded_bytes': len(body)}}
            except WebError as exc:
                attempts.append({**attempt, 'phase': exc.phase or phase, 'error': str(exc)[:240], 'elapsed': round(time.monotonic() - started, 3)})
                if not exc.attempts:
                    exc.attempts = attempts
                if not exc.phase:
                    exc.phase = phase
                raise
            except ssl.SSLError as exc:
                attempts.append({**attempt, 'phase': phase, 'error': str(exc)[:240], 'elapsed': round(time.monotonic() - started, 3)})
                raise WebError("La conexión TLS falló; no se desactivó la verificación ni se reintentó en otra dirección: " + str(exc)[:240],
                               code='tls_error', phase=phase, attempts=attempts) from exc
            except (OSError, http.client.HTTPException) as exc:
                attempts.append({**attempt, 'phase': phase, 'error': str(exc)[:240], 'errno': getattr(exc, 'errno', None),
                                 'elapsed': round(time.monotonic() - started, 3)})
                # Another address of this same validated host is a connection
                # fallback, never a different provider or a way around a 403.
            finally:
                if response is not None:
                    response.close()
                if connection is not None:
                    connection.close()
                if owned is not None:
                    owned.close()
                elif sock is not None:
                    sock.close()
        exhausted = time.monotonic() >= deadline
        detail = '; '.join(f"{item['family']} {item['address']} [{item['phase']}]: {item['error']}" for item in attempts)
        raise WebError(("El sitio agotó el presupuesto de lectura. " if exhausted else "No se completó la lectura del sitio. ") + (detail or "Sin respuesta utilizable."),
                       code='timeout' if exhausted else 'transport_error', phase=attempts[-1]['phase'] if attempts else 'dns', attempts=attempts)

    def fetch(self, url, *, endpoint=None):
        # A SearXNG exception is restricted to one exact trusted endpoint and
        # its generated query. It never grants web_read access to local URLs.
        configured = endpoint is not None
        current = normalize_url(url, configured_endpoint=configured)
        if configured:
            parsed = urlsplit(current)
            requested = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            if requested != searxng_endpoint(endpoint):
                raise WebError("La consulta no coincide con el endpoint SearXNG configurado.")
        deadline = time.monotonic() + self.timeout
        visited = set()
        for _ in range(4):
            if current in visited:
                raise WebError("El sitio devolvió un ciclo de redirecciones.")
            visited.add(current)
            response = self._request(current, configured=configured, deadline=deadline)
            if response["status"] not in {301, 302, 303, 307, 308}:
                return {**response, "url": current}
            if configured:
                raise WebError("SearXNG redirigió la consulta. Configura su URL directa; no se siguen redirecciones del endpoint.")
            location = response["headers"].get("location")
            if not location:
                raise WebError("La redirección no indicó una URL.")
            following = normalize_url(urljoin(current, location))
            if current.startswith("https:") and not following.startswith("https:"):
                raise WebError("Se rechazó una redirección que retiraba la protección HTTPS.")
            current = following
        raise WebError("La página tiene demasiadas redirecciones.")


def _publication_date(value):
    """Normalize declared dates without guessing missing dates or time zones."""
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100:
        return None
    value = value.strip()
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            datetime.fromisoformat(value)
            return value
        if re.match(r'^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}', value):
            parsed = datetime.fromisoformat(value.replace('z', '+00:00').replace('Z', '+00:00'))
        else:
            parsed = parsedate_to_datetime(value)
        return parsed.isoformat().replace('+00:00', 'Z')
    except (ValueError, TypeError, OverflowError):
        return None


def _clean_text(parts):
    return '\n'.join(line for line in (' '.join(line.split()) for line in ''.join(parts).splitlines()) if line)


class PageText(HTMLParser):
    """Bounded semantic HTML extraction, with body fallback and declared dates."""
    SKIP = {'head', 'script', 'style', 'noscript', 'template', 'svg', 'canvas', 'iframe', 'object', 'embed',
            'nav', 'footer', 'aside', 'form', 'button'}
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
    BREAKS = {'p', 'div', 'section', 'article', 'main', 'h1', 'h2', 'h3', 'h4', 'li', 'tr', 'br', 'hr', 'blockquote'}
    PUB_META = {'article:published_time', 'og:published_time', 'datepublished', 'pubdate', 'publishdate',
                'publication_date', 'parsely-pub-date', 'sailthru.date', 'dc.date.issued', 'dcterms.issued'}
    MOD_META = {'article:modified_time', 'og:updated_time', 'datemodified', 'last-modified', 'dc.date.modified'}

    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.parts, self.title_parts, self.links = [], [], []
        self.stack, self.candidates, self.dates, self.jsonld = [], [], [], []
        self.total_chars = 0
        self.og_title = ''

    def _append(self, text):
        room = max(0, MAX_TEXT + 1 - self.total_chars)
        if room:
            self.parts.append(text[:room])
        self.total_chars += len(text)
        for frame in self.stack:
            candidate = frame.get('candidate')
            if candidate is not None:
                room = max(0, MAX_TEXT + 1 - candidate['chars'])
                if room:
                    candidate['parts'].append(text[:room])
                candidate['chars'] += len(text)

    def _date(self, raw, source, kind='published', priority=2, inferred=False):
        value = _publication_date(raw)
        if value:
            self.dates.append({'value': value, 'source': source, 'kind': kind, 'priority': priority, 'inferred': inferred})

    def handle_starttag(self, tag, attrs):
        if tag == 'body' and any(frame['tag'] == 'head' for frame in self.stack):
            self.handle_endtag('head')
        attr = {key: value or '' for key, value in attrs}
        name = (attr.get('property') or attr.get('name') or attr.get('itemprop') or '').lower()
        if tag == 'meta':
            if name in self.PUB_META:
                self._date(attr.get('content'), 'meta', priority=5)
            elif name in self.MOD_META:
                self._date(attr.get('content'), 'meta', 'modified', 5)
            elif name == 'og:title':
                self.og_title = ' '.join(attr.get('content', '').split())[:300]
        parent_skipped = bool(self.stack and self.stack[-1]['skip'])
        hidden = 'hidden' in attr or attr.get('aria-hidden', '').lower() == 'true' or re.search(r'(?:display\s*:\s*none|visibility\s*:\s*hidden)', attr.get('style', ''), re.I)
        skipped = parent_skipped or tag in self.SKIP or bool(hidden) or attr.get('role') in {'navigation', 'banner', 'complementary'}
        frame = {'tag': tag, 'skip': skipped}
        if tag == 'script' and attr.get('type', '').split(';')[0].strip().lower() == 'application/ld+json' and len(self.jsonld) < 8:
            frame['jsonld'] = []
            frame['json_chars'] = 0
        if not skipped:
            label = (attr.get('id', '') + ' ' + attr.get('class', '')).lower()
            main = tag == 'main' or attr.get('role') == 'main'
            article_body = 'articlebody' in attr.get('itemprop', '').lower().split() or re.search(r'\b(?:article[-_]body|article[-_]content|entry[-_]content|post[-_]content|story[-_]body)\b', label)
            priority = 4 if article_body else 3 if tag == 'article' else 2 if main else 0
            if priority and len(self.candidates) < 32 and sum('candidate' in item for item in self.stack) < 4:
                candidate = {'parts': [], 'chars': 0, 'priority': priority, 'id': len(self.candidates), 'method': 'article' if priority >= 3 else 'main'}
                frame['candidate'] = candidate
                self.candidates.append(candidate)
            if tag == 'time' and attr.get('datetime'):
                properties = attr.get('itemprop', '').lower()
                if 'datemodified' in properties or re.search(r'\b(?:updated|modified)\b', label):
                    self._date(attr['datetime'], 'time', 'modified', 3)
                elif 'datepublished' in properties or re.search(r'\b(?:published|pubdate)\b', label):
                    self._date(attr['datetime'], 'time', priority=3)
                elif any('candidate' in item for item in self.stack):
                    self._date(attr['datetime'], 'time', priority=1, inferred=True)
            if tag == 'a' and len(self.links) < 80 and attr.get('href'):
                try:
                    frame['link'] = {'url': normalize_url(urljoin(self.url, attr['href'])), 'title': '',
                                     '_scopes': [item['candidate']['id'] for item in self.stack if 'candidate' in item]}
                except WebError:
                    pass
        if tag not in self.VOID and len(self.stack) < 256:
            self.stack.append(frame)
        if not skipped and tag in self.BREAKS:
            self._append('\n')

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        matching = next((index for index in range(len(self.stack) - 1, -1, -1) if self.stack[index]['tag'] == tag), None)
        if matching is None:
            return
        if not self.stack[-1]['skip'] and tag in self.BREAKS:
            self._append('\n')
        for frame in self.stack[matching:]:
            if 'link' in frame and len(self.links) < 80:
                self.links.append(frame['link'])
            if 'jsonld' in frame and frame['json_chars'] <= 128000 and len(self.jsonld) < 8:
                self.jsonld.append(''.join(frame['jsonld']))
        del self.stack[matching:]

    def handle_data(self, data):
        if self.stack and 'jsonld' in self.stack[-1]:
            frame = self.stack[-1]
            frame['json_chars'] += len(data)
            if frame['json_chars'] <= 128000:
                frame['jsonld'].append(data)
            return
        if any(item['tag'] == 'title' for item in self.stack):
            if sum(map(len, self.title_parts)) < 1000:
                self.title_parts.append(data[:1000])
            return
        if self.stack and self.stack[-1]['skip']:
            return
        self._append(data)
        for frame in self.stack:
            if 'link' in frame:
                frame['link']['title'] = (frame['link']['title'] + data)[:200]

    def article(self):
        candidates = [(item, _clean_text(item['parts'])) for item in self.candidates]
        usable = [(item, text) for item, text in candidates if len(text) >= 160]
        if usable:
            item, text = max(usable, key=lambda pair: (pair[0]['priority'], len(pair[1])))
            links = [link for link in self.links if item['id'] in link['_scopes']]
            method, truncated = item['method'], item['chars'] > MAX_TEXT
        else:
            text, links = _clean_text(self.parts), self.links
            method, truncated = 'body', self.total_chars > MAX_TEXT
        return text[:MAX_TEXT], [{key: value for key, value in link.items() if not key.startswith('_')} for link in links[:40]], method, truncated

    def metadata(self):
        current = urlsplit(self.url)
        same_page = lambda value: (value.hostname, value.path.rstrip('/')) == (current.hostname, current.path.rstrip('/'))
        for block in self.jsonld:
            try:
                todo = [json.loads(block)]
            except (ValueError, RecursionError):
                continue
            visited = 0
            while todo and visited < 1000:
                node = todo.pop()
                visited += 1
                if isinstance(node, list):
                    todo.extend(node[:100])
                    continue
                if not isinstance(node, dict):
                    continue
                todo.extend(value for value in node.values() if isinstance(value, (dict, list)))
                types = node.get('@type', [])
                if isinstance(types, str):
                    types = [types]
                types = {str(value).rsplit('/', 1)[-1].lower() for value in types} if isinstance(types, list) else set()
                relevant = types & {'article', 'newsarticle', 'blogposting', 'report', 'techarticle', 'scholarlyarticle', 'webpage'}
                if not relevant:
                    continue
                identity = node.get('mainEntityOfPage') or node.get('url')
                if isinstance(identity, dict):
                    identity = identity.get('@id') or identity.get('url')
                if isinstance(identity, str):
                    try:
                        if not same_page(urlsplit(normalize_url(urljoin(self.url, identity)))):
                            continue
                    except WebError:
                        continue
                priority = 7 if relevant != {'webpage'} else 6
                self._date(node.get('datePublished'), 'jsonld', priority=priority)
                self._date(node.get('dateModified'), 'jsonld', 'modified', priority)
        values = {}
        for kind, key in [('published', 'published_at'), ('modified', 'modified_at')]:
            matches = [item for item in self.dates if item['kind'] == kind]
            if matches:
                selected = max(matches, key=lambda item: item['priority'])
                values[key] = selected['value']
                values['publication_source' if kind == 'published' else 'modification_source'] = selected['source']
                if kind == 'published' and selected['inferred']:
                    values['publication_inferred'] = True
        return values


def extract_page(response):
    typ = response["headers"].get("content-type", "").lower()
    media = typ.split(";", 1)[0].strip()
    if media not in {"text/html", "application/xhtml+xml", "text/plain", "text/markdown", "application/json"}:
        raise WebError("La URL no devolvió HTML o texto compatible. Para PDF, Word o Excel, descarga y adjunta el documento.")
    charset = re.search(r"charset\s*=\s*[\"']?([\w.-]+)", typ)
    try:
        text = response["body"].decode(charset.group(1) if charset else "utf-8", errors="replace")
    except LookupError:
        text = response["body"].decode("utf-8", errors="replace")
    title, links = urlsplit(response["url"]).hostname, []
    metadata, method, truncated = {}, 'plain_text', False
    if media in {"text/html", "application/xhtml+xml"}:
        parser = PageText(response["url"])
        parser.feed(text)
        parser.close()
        title = parser.og_title or " ".join("".join(parser.title_parts).split())[:300] or title
        text, links, method, truncated = parser.article()
        metadata = parser.metadata()
    text = text.replace("\x00", "")
    if not text.strip():
        raise WebError("La página no contiene texto legible sin JavaScript o inicio de sesión.")
    return {"url": response["url"], "title": title, "text": text[:MAX_TEXT], "links": links,
            "source_truncated": truncated or len(text) > MAX_TEXT, "accessed_at": _utc(),
            "extraction_method": method, **metadata,
            **({'transport': response['transport']} if response.get('transport') else {})}


def run_worker(payload, stop=None):
    """Bound optional imports, DNS, socket I/O and parsing in one killable process."""
    _cancelled(stop)
    worker = Path(__file__).with_name("web_search_worker.py")
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONUTF8": "1"}
    process = subprocess.Popen([sys.executable, "-I", "-B", str(worker)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
    selector = selectors.DefaultSelector()
    output, errors = bytearray(), bytearray()
    try:
        process.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        process.stdin.close()
        for stream in (process.stdout, process.stderr):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        deadline = time.monotonic() + WORKER_TIMEOUT
        while selector.get_map():
            _cancelled(stop)
            if time.monotonic() > deadline:
                raise WebError("La consulta web agotó su límite de tiempo. No se probó otro proveedor automáticamente.")
            for key, _ in selector.select(.1):
                block = os.read(key.fd, 65536)
                if not block:
                    selector.unregister(key.fileobj)
                    continue
                target = output if key.fileobj is process.stdout else errors
                target.extend(block)
                if len(output) > MAX_WORKER_OUTPUT or len(errors) > 16000:
                    raise WebError("El proveedor devolvió una respuesta excesiva.")
        process.wait(timeout=1)
        try:
            value = json.loads(output.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise WebError("La integración web no devolvió una respuesta válida.") from exc
        if not isinstance(value, dict) or not value.get("ok"):
            if isinstance(value, dict):
                details = {key: value[key] for key in ('code', 'phase', 'http_status', 'attempts') if key in value}
                raise WebError(str(value.get("error", "No se pudo completar la consulta web."))[:1800], **details)
            raise WebError("Respuesta web inválida.")
        return value
    finally:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=2)
        selector.close()
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()
        for stream in (process.stdout, process.stderr):
            stream.close()


class WebTools:
    def __init__(self, config=None, *, stop=None):
        config = dict(config or {})
        self.enabled = config.get("enabled") is True
        self.provider = config.get("provider", "ddgs")
        self.searxng_url = config.get("searxng_url", "")
        self.stop = stop
        self.pages, self.queries = {}, {}
        self.search_calls = self.read_calls = 0
        if self.provider not in {"ddgs", "searxng"}:
            raise WebError("Proveedor web desconocido.")
        if self.enabled and self.provider == "searxng":
            self.searxng_url = searxng_endpoint(self.searxng_url)

    def status(self):
        installed = None
        try:
            if importlib.util.find_spec("ddgs"):
                installed = importlib.metadata.version("ddgs")
        except (ImportError, ValueError, importlib.metadata.PackageNotFoundError):
            pass
        available = installed == DDGS_VERSION if self.provider == "ddgs" else bool(self.searxng_url)
        return {"enabled": self.enabled, "provider": self.provider, "available": available,
                "ddgs_version": installed, "required_ddgs_version": DDGS_VERSION,
                "reader_available": True, "javascript": False, "login": False,
                "time_ranges": ['day', 'week', 'month'] if self.provider == 'ddgs' else ['day', 'month']}

    def tools(self):
        result = copy.deepcopy(WEB_SCHEMAS) if self.enabled else []
        if result and self.provider == 'searxng':
            result[0]['function']['parameters']['properties']['time_range']['enum'] = ['day', 'month']
        return result

    def _require_enabled(self, stop=None):
        _cancelled(stop if stop is not None else self.stop)
        if not self.enabled:
            raise WebError("Web está desactivada. No se realizó ninguna conexión externa.")

    def search(self, query, kind="text", max_results=5, *, time_range=None, stop=None):
        self._require_enabled(stop)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500 or any(ord(c) < 32 for c in query):
            raise WebError("La consulta web debe ser texto breve de 1 a 500 caracteres, sin controles.")
        if kind not in {"text", "news"} or type(max_results) is not int or not 1 <= max_results <= 6:
            raise WebError("Usa kind text/news y entre 1 y 6 resultados.")
        if time_range not in {None, 'day', 'week', 'month'}:
            raise WebError("time_range admite day, week o month; omítelo para buscar sin filtro temporal.")
        if time_range == 'week' and self.provider != 'ddgs':
            raise WebError('SearXNG no documenta el rango week. Usa month y comprueba las fechas de las páginas para acotar a una semana.')
        query = query.strip()
        key = (query, kind, max_results, time_range)
        if key in self.queries:
            return copy.deepcopy({**self.queries[key], "cached": True})
        if self.search_calls >= 8:
            raise WebError("Se alcanzó el límite de 8 búsquedas web en esta tarea.")
        self.search_calls += 1
        payload = {"operation": "search", "provider": self.provider, "searxng_url": self.searxng_url,
                   "query": query, "kind": kind, "max_results": max_results}
        if time_range is not None:
            payload['time_range'] = time_range
        signal = stop if stop is not None else self.stop
        provider = self.provider
        fallback = False
        value = None
        try:
            value = run_worker(payload, signal)
        except WebError:
            if provider != 'ddgs' or not self.searxng_url or time_range == 'week':
                raise
        if (not value or not value.get('results')) and provider == 'ddgs' and self.searxng_url and time_range != 'week':
            self._require_enabled(stop)
            if self.search_calls >= 8:
                raise WebError('Se alcanzó el límite de búsquedas antes de consultar el proveedor de respaldo.')
            self.search_calls += 1
            provider, fallback = 'searxng', True
            value = run_worker({**payload, 'provider': provider}, signal)
        results, seen = [], set()
        accessed = _utc()
        for row in value.get("results", [])[:30]:
            if not isinstance(row, dict):
                continue
            try:
                url = normalize_url(row.get("url") or row.get("href") or "")
            except WebError:
                continue
            if url in seen:
                continue
            seen.add(url)
            item = {"url": url, "title": str(row.get("title") or url)[:300],
                    "snippet": str(row.get("body") or row.get("content") or row.get("snippet") or "")[:1000]}
            date = row.get("publishedDate") or row.get("published_at") or row.get("date")
            if date:
                item["published_at"] = _publication_date(str(date)) or str(date)[:100]
                item['publication_source'] = 'search_provider'
            results.append(item)
            if len(results) >= max_results:
                break
        sources = [{**{k: v for k, v in item.items() if k != "snippet"}, "kind": "news" if kind == "news" else "search",
                    "accessed_at": accessed, "evidence": "search_snippet"} for item in results]
        result = {"ok": True, "verified": True, "changed": False, "query": query, "kind": kind,
                  "provider": provider, "fallback": fallback, "results": results, "sources": sources,
                  "time_range": time_range, "accessed_at": accessed,
                  "time_range_note": "Filtro solicitado al proveedor; comprueba la fecha declarada de cada página." if time_range else None,
                  "message": (("SearXNG de respaldo: " if fallback else "") + f"{len(results)} resultados. Son fragmentos; usa web_read para leer una página.") if results else "El proveedor no devolvió resultados utilizables. No se verificó ninguna fuente."}
        self.queries[key] = result
        return copy.deepcopy(result)

    def read(self, url, offset=0, limit=6000, *, stop=None):
        self._require_enabled(stop)
        url = normalize_url(url)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 256 <= limit <= MAX_FRAGMENT:
            raise WebError("Usa offset no negativo y limit entre 256 y 12000 caracteres.")
        page = self.pages.get(url)
        if page is None:
            if self.read_calls >= 12:
                raise WebError("Se alcanzó el límite de 12 páginas por tarea.")
            self.read_calls += 1
            value = run_worker({"operation": "read", "url": url}, stop if stop is not None else self.stop)
            page = value["page"]
            self.pages[url] = page
        text = page["text"]
        end = min(len(text), offset + limit)
        source = {"url": page["url"], "title": page["title"], "kind": "page",
                  "accessed_at": page["accessed_at"], "evidence": "page_text"}
        metadata = {key: page[key] for key in ('published_at', 'publication_source', 'publication_inferred',
                     'modified_at', 'modification_source', 'extraction_method') if key in page}
        source.update(metadata)
        return {"ok": True, "verified": True, "changed": False, "url": page["url"], "title": page["title"],
                "text": text[offset:end], "offset": offset, "chars": len(text),
                "next_offset": end if end < len(text) else None,
                "complete": offset == 0 and end == len(text) and not page.get("source_truncated"),
                "source_truncated": bool(page.get("source_truncated")), "links": page.get("links", [])[:20],
                "accessed_at": page['accessed_at'], **metadata,
                **({'transport': page['transport']} if page.get('transport') else {}),
                "sources": [source], "message": "Texto público leído; no se ejecutó JavaScript ni se inició sesión."}

    def execute(self, name, args, stop=None):
        self._require_enabled(stop)
        if not isinstance(args, dict):
            raise WebError("Los argumentos web deben ser un objeto.")
        if name == "web_search" and set(args) <= {"query", "kind", "max_results", "time_range"} and "query" in args:
            return self.search(**args, stop=stop)
        if name == "web_read" and set(args) <= {"url", "offset", "limit"} and "url" in args:
            return self.read(**args, stop=stop)
        raise WebError("Herramienta web o argumentos no permitidos.")
