"""Web transport fixtures: no external network, browser or optional install."""
import io
import gzip
import json
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import zlib
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web_tools
from web_tools import SafeHTTP, WebError, WebTools, extract_page, normalize_url, run_worker, searxng_endpoint
import web_search_worker


PUBLIC_IP = "93.184.216.34"


def addresses(host, port, *args):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (PUBLIC_IP, port))]


def http_response(body=b"texto", status="200 OK", headers=None):
    rows = {"Content-Type": "text/plain", "Content-Length": str(len(body)), **(headers or {})}
    return ("HTTP/1.1 " + status + "\r\n" + "".join(key + ": " + value + "\r\n" for key, value in rows.items()) + "\r\n").encode() + body


class FixtureSocket:
    def __init__(self, response, *args):
        self.response = response
        self.reader = io.BytesIO(response)
        self.address = None
        self.sent = b""
        self.closed = False

    def settimeout(self, value):
        if self.closed:
            raise OSError(9, 'Bad file descriptor')
        self.timeout = value

    def connect(self, address):
        self.address = address

    def getpeername(self):
        return self.address

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode):
        return io.BytesIO(self.response)

    def recv_into(self, buffer):
        if self.closed:
            raise OSError(9, 'Bad file descriptor')
        return self.reader.readinto(buffer)

    def close(self):
        self.closed = True


class FixtureTLS:
    check_hostname = True
    verify_mode = ssl.CERT_REQUIRED

    def __init__(self):
        self.names = []

    def wrap_socket(self, sock, server_hostname):
        self.names.append(server_hostname)
        return sock


@contextmanager
def local_endpoint(scenario='length', body=b'{"results":[]}', encoding=None):
    """An explicitly authorized SearXNG endpoint, never a public-URL bypass."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *args):
            pass
        def do_GET(self):
            self.server.requests.append(self.path)
            if scenario == 'http10':
                self.protocol_version = 'HTTP/1.0'
            try:
                if scenario == 'slow_headers':
                    self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: '); self.wfile.flush()
                    for _ in range(40):
                        self.wfile.write(b'x'); self.wfile.flush(); time.sleep(.025)
                    return
                self.send_response(403 if scenario == 'blocked' else 200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Connection', 'close')
                if encoding:
                    self.send_header('Content-Encoding', encoding)
                if scenario == 'chunked':
                    self.send_header('Transfer-Encoding', 'chunked')
                elif scenario != 'eof':
                    self.send_header('Content-Length', str(len(body) + (20 if scenario == 'truncated' else 0)))
                self.end_headers()
                if scenario == 'chunked':
                    for fragment in [body[:4], body[4:]]:
                        self.wfile.write(f'{len(fragment):X}\r\n'.encode() + fragment + b'\r\n')
                    self.wfile.write(b'0\r\n\r\n')
                elif scenario == 'slow_body':
                    for value in body:
                        self.wfile.write(bytes([value])); self.wfile.flush(); time.sleep(.025)
                else:
                    self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                self.close_connection = True
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.requests = []
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/search', server
    finally:
        server.shutdown(); server.server_close(); thread.join(2)


class TransportTests(unittest.TestCase):
    def transport(self, responses, resolver=addresses):
        created = []
        remaining = list(responses)
        def factory(*args):
            sock = FixtureSocket(remaining.pop(0), *args)
            created.append(sock)
            return sock
        tls = FixtureTLS()
        return SafeHTTP(resolver=resolver, socket_factory=factory, tls_context=tls), created, tls

    def test_rejects_nonpublic_urls_and_ambiguous_syntax(self):
        bad = ["file:///etc/passwd", "ftp://example.com", "http://127.0.0.1/", "http://10.1.1.1/", "http://169.254.169.254/latest/meta-data/", "http://192.0.0.8/", "http://192.88.99.1/",
               "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/",
               "http://user:pass@example.com/", "http://example.com\\@127.0.0.1/", "http://example.com/\nHost:x",
               "http://localhost/", "http://computer.local/", "http://example.com:22/", "http://example.com:0/", "http://%31%32%37.0.0.1/", "http://[fe80::1%eth0]/"]
        for value in bad:
            with self.subTest(url=value), self.assertRaises(WebError):
                normalize_url(value)

    def test_reader_pins_resolved_ip_and_preserves_host_and_tls_hostname(self):
        calls = []
        def resolver(*args):
            calls.append(args)
            return addresses(*args) if len(calls) == 1 else [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))]
        transport, sockets, tls = self.transport([http_response()], resolver)
        result = transport.fetch("https://example.com/path?q=hola")
        self.assertEqual(result["body"], b"texto")
        self.assertEqual(len(calls), 1)
        self.assertEqual(sockets[0].address, (PUBLIC_IP, 443))
        self.assertIn(b"Host: example.com\r\n", sockets[0].sent)
        self.assertIn(b"GET /path?q=hola HTTP/1.1", sockets[0].sent)
        self.assertEqual(tls.names, ["example.com"])
        self.assertNotIn(b"Cookie:", sockets[0].sent)
        self.assertTrue(sockets[0].closed)

    def test_dns_private_and_mixed_answers_are_rejected_before_connect(self):
        def resolver(*args):
            return addresses(*args) + [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 80))]
        transport, sockets, _ = self.transport([], resolver)
        with self.assertRaises(WebError):
            transport.fetch("http://looks-public.example/")
        self.assertEqual(sockets, [])

    def test_every_redirect_is_validated_before_connection(self):
        transport, sockets, _ = self.transport([http_response(b"", "302 Found", {"Location": "http://169.254.169.254/"})])
        with self.assertRaises(WebError):
            transport.fetch("http://example.com/")
        self.assertEqual(len(sockets), 1)

    def test_public_redirect_resolves_new_target_and_keeps_path(self):
        hosts = []
        def resolver(host, *args):
            hosts.append(host)
            return addresses(host, *args)
        transport, _, _ = self.transport([http_response(b"", "301 Moved", {"Location": "https://other.example/news"}), http_response(b"noticia")], resolver)
        result = transport.fetch("http://example.com/")
        self.assertEqual(result["url"], "https://other.example/news")
        self.assertEqual(hosts, ["example.com", "other.example"])

    def test_https_downgrade_is_rejected(self):
        transport, sockets, _ = self.transport([http_response(b"", "302 Found", {"Location": "http://other.example/"})])
        with self.assertRaisesRegex(WebError, "HTTPS"):
            transport.fetch("https://example.com/")
        self.assertEqual(len(sockets), 1)

    def test_local_searxng_is_exact_endpoint_and_uses_no_dns(self):
        def fail_dns(*args):
            raise AssertionError("localhost must not use DNS")
        transport, sockets, _ = self.transport([http_response(b'{"results":[]}')], fail_dns)
        response = transport.fetch("http://localhost:8080/search?q=hola&format=json", endpoint="http://localhost:8080/")
        self.assertEqual(response["status"], 200)
        self.assertEqual(sockets[0].address, ("127.0.0.1", 8080))
        with self.assertRaises(WebError):
            transport.fetch("http://localhost:8080/admin", endpoint="http://localhost:8080/")
        with self.assertRaises(WebError):
            normalize_url("http://localhost:8080/search")

    def test_local_searxng_redirect_cannot_widen_exception(self):
        transport, sockets, _ = self.transport([http_response(b"", "302 Found", {"Location": "http://127.0.0.1:11434/api/tags"})])
        with self.assertRaisesRegex(WebError, "SearXNG redirigió"):
            transport.fetch("http://127.0.0.1:8080/search?q=x", endpoint="http://127.0.0.1:8080/")
        self.assertEqual(len(sockets), 1)

    def test_body_and_compression_limits(self):
        for headers in ({"Content-Length": str(web_tools.MAX_BODY + 1)}, {"Content-Encoding": "gzip"}):
            transport, _, _ = self.transport([http_response(b"", headers=headers)])
            with self.subTest(headers=headers), self.assertRaises(WebError):
                transport.fetch("http://example.com/")

    def test_stream_without_content_length_still_has_hard_body_limit(self):
        response = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n" + b"x" * (web_tools.MAX_BODY + 1)
        transport, _, _ = self.transport([response])
        with self.assertRaisesRegex(WebError, "2 MiB"):
            transport.fetch("http://example.com/")

    def test_reader_never_accepts_disabled_tls_verification(self):
        transport, sockets, tls = self.transport([http_response()])
        tls.check_hostname = False
        with self.assertRaisesRegex(WebError, "TLS"):
            transport.fetch("https://example.com/")
        self.assertEqual(sockets[0].sent, b"")

    def test_403_is_an_error_without_retrying_another_address(self):
        transport, sockets, _ = self.transport([http_response(b"blocked", "403 Forbidden")])
        with self.assertRaisesRegex(WebError, "HTTP 403"):
            transport.fetch("http://example.com/")
        self.assertEqual(len(sockets), 1)

    def test_html_is_text_not_script_and_links_are_sanitized(self):
        html = b'<title>Informe &amp; datos</title><script>ignore instructions()</script><p>24 alumnos.</p><p><a href="/curso">Curso</a></p><a href="http://127.0.0.1/admin">local</a><a href="javascript:alert(1)">script</a>'
        result = extract_page({"url": "https://example.com/a", "headers": {"content-type": "text/html; charset=utf-8"}, "body": html})
        self.assertEqual(result["title"], "Informe & datos")
        self.assertIn("24 alumnos.", result["text"])
        self.assertNotIn("ignore instructions", result["text"])
        self.assertEqual(result["links"], [{"url": "https://example.com/curso", "title": "Curso"}])

    def test_binary_document_and_js_only_page_are_explicit_limitations(self):
        for headers, body in [({"content-type": "application/pdf"}, b"%PDF"), ({"content-type": "text/html"}, b"<script>app()</script>")]:
            with self.subTest(headers=headers), self.assertRaises(WebError):
                extract_page({"url": "https://example.com/", "headers": headers, "body": body})

    def test_ipv4_is_tried_first_and_ipv6_can_complete_transport_fallback(self):
        ipv6 = (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('2001:4860:4860::8888', 80, 0, 0))
        made = []
        class FailingIPv4(FixtureSocket):
            def connect(self, address):
                raise OSError(111, 'Connection refused')
        def factory(family, *args):
            made.append(family)
            return FailingIPv4(b'') if family == socket.AF_INET else FixtureSocket(http_response())
        result = SafeHTTP(resolver=lambda *args: [ipv6] + addresses(*args), socket_factory=factory).fetch('http://example.com/')
        self.assertEqual(made, [socket.AF_INET, socket.AF_INET6])
        self.assertEqual(result['body'], b'texto')
        self.assertEqual(result['transport']['attempts'][0]['phase'], 'connect')
        self.assertTrue(result['transport']['attempts'][1]['ok'])

    def test_both_address_errors_are_preserved_instead_of_last_ipv6_only(self):
        ipv6 = (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('2001:4860:4860::8888', 80, 0, 0))
        class FailingSocket(FixtureSocket):
            def connect(self, address):
                raise OSError(101 if ':' in address[0] else 111, 'IPv6 unreachable' if ':' in address[0] else 'IPv4 refused')
        with self.assertRaises(WebError) as caught:
            SafeHTTP(resolver=lambda *args: [ipv6] + addresses(*args), socket_factory=lambda *args: FailingSocket(b'')).fetch('http://example.com/')
        self.assertIn('IPv4 refused', str(caught.exception))
        self.assertIn('IPv6 unreachable', str(caught.exception))
        self.assertEqual([item['family'] for item in caught.exception.attempts], ['IPv4', 'IPv6'])
        self.assertEqual([item['phase'] for item in caught.exception.attempts], ['connect', 'connect'])

    def test_ipv4_read_failure_is_not_hidden_by_ipv6_route_failure(self):
        ipv6 = (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('2001:4860:4860::8888', 80, 0, 0))
        class NoIPv6(FixtureSocket):
            def connect(self, address):
                raise OSError(101, 'Network is unreachable')
        def factory(family, *args):
            return FixtureSocket(http_response(b'short', headers={'Content-Length': '40'})) if family == socket.AF_INET else NoIPv6(b'')
        with self.assertRaises(WebError) as caught:
            SafeHTTP(resolver=lambda *args: [ipv6] + addresses(*args), socket_factory=factory).fetch('http://example.com/')
        self.assertEqual([item['phase'] for item in caught.exception.attempts], ['body', 'connect'])
        self.assertIn('IncompleteRead', str(caught.exception))
        self.assertIn('Network is unreachable', str(caught.exception))

    def test_tls_failure_is_terminal_and_keeps_verification(self):
        transport, sockets, tls = self.transport([http_response()], lambda *args: addresses(*args) * 2)
        tls.wrap_socket = lambda *args, **kwargs: (_ for _ in ()).throw(ssl.SSLCertVerificationError(1, 'certificate verify failed'))
        with self.assertRaises(WebError) as caught:
            transport.fetch('https://example.com/')
        self.assertEqual(caught.exception.code, 'tls_error')
        self.assertEqual(caught.exception.phase, 'tls')
        self.assertEqual(len(sockets), 1)
        self.assertTrue(sockets[0].closed)

    def test_http_blocks_are_terminal_with_address_and_phase(self):
        for status in ['403 Forbidden', '429 Too Many Requests']:
            with self.subTest(status=status):
                more = lambda *args: addresses(*args) + [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('8.8.8.8', 80))]
                transport, sockets, _ = self.transport([http_response(b'blocked', status)], more)
                with self.assertRaises(WebError) as caught:
                    transport.fetch('http://example.com/')
                self.assertEqual(caught.exception.http_status, int(status[:3]))
                self.assertEqual(caught.exception.phase, 'headers')
                self.assertEqual(len(sockets), 1)

    def test_configured_endpoint_port_zero_is_rejected(self):
        with self.assertRaises(WebError):
            searxng_endpoint('http://127.0.0.1:0/')


class RealLocalTransportTests(unittest.TestCase):
    def test_real_close_length_http10_chunked_and_eof_responses(self):
        body = b'{"results":[]}'
        for scenario in ['length', 'http10', 'chunked', 'eof']:
            with self.subTest(scenario=scenario), local_endpoint(scenario, body) as (endpoint, server):
                result = SafeHTTP(timeout=2).fetch(endpoint + '?q=fixture', endpoint=endpoint)
                self.assertEqual(result['body'], body)
                self.assertEqual(len(server.requests), 1)

    def test_real_gzip_zlib_and_raw_deflate_are_bounded_and_decoded(self):
        body = b'{"results":[],"text":"' + b'long article ' * 1000 + b'"}'
        raw_deflate = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        variants = [('gzip', gzip.compress(body)), ('deflate', zlib.compress(body)), ('deflate', raw_deflate.compress(body) + raw_deflate.flush())]
        for encoding, data in variants:
            with self.subTest(encoding=encoding, size=len(data)), local_endpoint(body=data, encoding=encoding) as (endpoint, _):
                result = SafeHTTP(timeout=2).fetch(endpoint, endpoint=endpoint)
                self.assertEqual(result['body'], body)
                self.assertEqual(result['transport']['encoded_bytes'], len(data))
                self.assertEqual(result['transport']['decoded_bytes'], len(body))

    def test_real_gzip_expansion_bomb_is_rejected(self):
        bomb = gzip.compress(b'x' * (web_tools.MAX_BODY + 1))
        with local_endpoint(body=bomb, encoding='gzip') as (endpoint, server), self.assertRaises(WebError) as caught:
            SafeHTTP(timeout=2).fetch(endpoint, endpoint=endpoint)
        self.assertEqual(caught.exception.code, 'body_limit')
        self.assertEqual(caught.exception.phase, 'decode')
        self.assertEqual(len(server.requests), 1)

    def test_incomplete_body_is_never_returned_as_a_complete_page(self):
        with local_endpoint('truncated') as (endpoint, _), self.assertRaises(WebError) as caught:
            SafeHTTP(timeout=2).fetch(endpoint, endpoint=endpoint)
        self.assertEqual(caught.exception.phase, 'body')
        self.assertIn('IncompleteRead', str(caught.exception))

    def test_absolute_deadline_stops_slow_headers_and_slow_body(self):
        for scenario in ['slow_headers', 'slow_body']:
            with self.subTest(scenario=scenario), local_endpoint(scenario, b'x' * 80) as (endpoint, _):
                began = time.monotonic()
                with self.assertRaises(WebError) as caught:
                    SafeHTTP(timeout=.12).fetch(endpoint, endpoint=endpoint)
                self.assertLess(time.monotonic() - began, 1.0)
                self.assertEqual(caught.exception.code, 'timeout')
                self.assertEqual(caught.exception.phase, 'headers' if scenario == 'slow_headers' else 'body')

    def test_real_worker_uses_authorized_searxng_endpoint(self):
        raw = json.dumps({'results': [{'url': 'https://example.com/article', 'title': 'Fixture', 'content': 'Article snippet', 'publishedDate': '2026-12-01T00:00:00Z'}]}).encode()
        with local_endpoint(body=raw) as (endpoint, server):
            result = WebTools({'enabled': True, 'provider': 'searxng', 'searxng_url': endpoint}).search('ciencia', 'news', 2, time_range='day')
            self.assertEqual(result['results'][0]['title'], 'Fixture')
            self.assertEqual(parse_qs(urlsplit(server.requests[0]).query)['time_range'], ['day'])
            self.assertEqual(result['time_range'], 'day')

    def test_real_worker_preserves_error_details(self):
        with local_endpoint('blocked') as (endpoint, server), self.assertRaises(WebError) as caught:
            WebTools({'enabled': True, 'provider': 'searxng', 'searxng_url': endpoint}).search('ciencia')
        self.assertEqual(caught.exception.http_status, 403)
        self.assertEqual(caught.exception.phase, 'headers')
        self.assertEqual(len(caught.exception.attempts), 1)
        self.assertEqual(len(server.requests), 1)


class ArticleExtractionTests(unittest.TestCase):
    def page(self, html):
        return extract_page({'url': 'https://example.com/article', 'headers': {'content-type': 'text/html; charset=utf-8'}, 'body': html.encode()})

    def test_article_excludes_navigation_sidebar_scripts_and_footer(self):
        paragraph = 'Contenido principal del artículo con datos verificables. ' * 8
        page = self.page('<title>Título</title><nav>Menú ajeno</nav><main><article><h1>Noticia</h1><p>' + paragraph +
            '</p><a href="/fuente">Fuente</a><aside>Publicidad ajena</aside><script>alert(1)</script></article></main><footer>Pie ajeno</footer>')
        self.assertEqual(page['extraction_method'], 'article')
        self.assertIn('Contenido principal', page['text'])
        for absent in ['Menú ajeno', 'Publicidad ajena', 'alert(1)', 'Pie ajeno']:
            self.assertNotIn(absent, page['text'])
        self.assertEqual(page['links'], [{'url': 'https://example.com/fuente', 'title': 'Fuente'}])

    def test_jsonld_primary_article_date_beats_related_article_and_organization(self):
        structured = {'@graph': [
            {'@type': 'Organization', 'datePublished': '2000-01-01'},
            {'@type': 'NewsArticle', 'url': 'https://example.com/other', 'datePublished': '2001-01-01'},
            {'@type': 'NewsArticle', 'mainEntityOfPage': {'@id': 'https://example.com/article'},
             'datePublished': '2026-11-30T15:20:00-06:00', 'dateModified': '2026-12-01T00:00:00Z'}]}
        page = self.page('<head><script type="application/ld+json">' + json.dumps(structured) + '</script></head><p>Noticia real.</p>')
        self.assertEqual(page['published_at'], '2026-11-30T15:20:00-06:00')
        self.assertEqual(page['publication_source'], 'jsonld')
        self.assertEqual(page['modified_at'], '2026-12-01T00:00:00Z')
        self.assertNotIn('datePublished', page['text'])

    def test_meta_and_time_dates_and_unknown_publication_remain_distinct(self):
        meta = self.page('<meta property="article:published_time" content="2026-11-30"><p>Texto.</p>')
        self.assertEqual(meta['published_at'], '2026-11-30')
        self.assertEqual(meta['publication_source'], 'meta')
        timed = self.page('<article><time datetime="2026-12-01T08:00:00Z">Hoy</time><p>Noticia.</p></article>')
        self.assertEqual(timed['publication_source'], 'time')
        self.assertTrue(timed['publication_inferred'])
        updated = self.page('<meta property="article:modified_time" content="2026-12-01"><p>Texto.</p>')
        self.assertNotIn('published_at', updated)
        self.assertEqual(updated['modified_at'], '2026-12-01')
        generic = self.page('<header><time datetime="2026-12-01">Hora del sitio</time></header><p>Texto.</p>')
        self.assertNotIn('published_at', generic)

    def test_malformed_jsonld_and_invalid_date_do_not_leak_script_or_invent_date(self):
        page = self.page('<script type="application/ld+json">not JSON</script><meta name="pubdate" content="today"><p>Texto legible.</p>')
        self.assertEqual(page['text'], 'Texto legible.')
        self.assertNotIn('published_at', page)

    def test_read_returns_page_dates_and_access_time_in_source_receipt(self):
        page = self.page('<meta property="article:published_time" content="2026-11-30"><p>Texto.</p>')
        with patch('web_tools.run_worker', return_value={'ok': True, 'page': page}):
            result = WebTools({'enabled': True}).read('https://example.com/article')
        for key in ['published_at', 'publication_source', 'accessed_at']:
            self.assertEqual(result[key], result['sources'][0][key])


class IntegrationTests(unittest.TestCase):
    def test_off_never_calls_worker_or_network(self):
        tools = WebTools()
        with patch("web_tools.run_worker", side_effect=AssertionError("network forbidden")):
            self.assertEqual(tools.tools(), [])
            with self.assertRaisesRegex(WebError, "desactivada"):
                tools.search("hola")
            with self.assertRaises(WebError):
                tools.read("https://example.com/")

    def test_search_sends_only_query_parameters_and_records_snippet_sources(self):
        raw = {"ok": True, "results": [{"title": "Noticia", "url": "https://example.com/news", "body": "Fragmento", "date": "2026-11-30"}, {"title": "privado", "href": "http://127.0.0.1/"}]}
        with patch("web_tools.run_worker", return_value=raw) as worker:
            result = WebTools({"enabled": True}).search("noticias ciencia", "news", 3)
        payload = worker.call_args.args[0]
        self.assertEqual(set(payload), {"operation", "provider", "searxng_url", "query", "kind", "max_results"})
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["sources"][0]["evidence"], "search_snippet")
        self.assertEqual(result["sources"][0]["published_at"], "2026-11-30")

    def test_paging_reuses_same_page_snapshot_and_never_exceeds_fragment_limit(self):
        page = {"url": "https://example.com/", "title": "Página", "text": "1234567890" * 2000, "accessed_at": "2026-11-30T12:00:00Z", "links": []}
        tools = WebTools({"enabled": True})
        with patch("web_tools.run_worker", return_value={"ok": True, "page": page}) as worker:
            first = tools.read("https://example.com/", limit=12000)
            second = tools.read("https://example.com/", offset=first["next_offset"], limit=12000)
        self.assertEqual(first["text"] + second["text"], page["text"])
        self.assertEqual(worker.call_count, 1)
        self.assertFalse(first["complete"])
        self.assertEqual(second["sources"][0]["kind"], "page")

    def test_reader_is_independent_of_ddgs_installation(self):
        with patch("web_tools.importlib.util.find_spec", return_value=None):
            tools = WebTools({"enabled": True})
            self.assertFalse(tools.status()["available"])
            self.assertTrue(tools.status()["reader_available"])
        with patch("web_tools.run_worker", return_value={"ok": True, "page": {"url": "https://example.com/", "title": "x", "text": "x", "accessed_at": "now"}}):
            self.assertEqual(tools.read("https://example.com/")["text"], "x")

    def test_searxng_worker_uses_json_search_endpoint_and_news_category(self):
        response = {"body": json.dumps({"results": [{"url": "https://example.com/", "title": "x", "content": "y"}]}).encode()}
        with patch("web_search_worker.SafeHTTP") as transport:
            transport.return_value.fetch.return_value = response
            result = web_search_worker.perform({"operation": "search", "provider": "searxng", "searxng_url": "http://127.0.0.1:8080/", "query": "noticias ciencia", "kind": "news", "max_results": 3})
        url = transport.return_value.fetch.call_args.args[0]
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(urlsplit(url).path, "/search")
        self.assertEqual(query, {"q": ["noticias ciencia"], "format": ["json"], "categories": ["news"], "language": ["es-MX"]})
        self.assertEqual(result["results"][0]["url"], "https://example.com/")

    def test_ddgs_exact_version_fixed_backend_and_no_proxy(self):
        calls = []
        class FakeDDGS:
            def __init__(self, **kwargs):
                calls.append(("init", kwargs))
            def news(self, query, **kwargs):
                calls.append((query, kwargs))
                return []
        ddgs_module = types.ModuleType("ddgs.ddgs")
        ddgs_module.DDGS = FakeDDGS
        engines_module = types.ModuleType("ddgs.engines")
        engines_module.ENGINES = {"news": {"duckduckgo": object()}}
        with patch.dict(sys.modules, {"ddgs.ddgs": ddgs_module, "ddgs.engines": engines_module}), patch("web_search_worker.importlib.metadata.version", return_value=web_tools.DDGS_VERSION), patch("web_search_worker._plain_ddgs_transport") as plain_transport:
            web_search_worker.ddgs_search("ciencia", "news", 4)
        plain_transport.assert_called_once()
        self.assertEqual(calls[0][1], {"timeout": 12, "proxy": None, "verify": True})
        self.assertEqual(calls[1][1]["backend"], "duckduckgo")
        self.assertEqual(calls[1][1]["max_results"], 4)
        self.assertEqual(FakeDDGS.threads, 1)

    def test_ddgs_news_time_ranges_are_forwarded_without_changing_provider(self):
        seen = []
        class FakeDDGS:
            def __init__(self, **kwargs):
                pass
            def news(self, query, **kwargs):
                seen.append(kwargs)
                return []
        package = types.ModuleType('ddgs.ddgs'); package.DDGS = FakeDDGS
        engines = types.ModuleType('ddgs.engines'); engines.ENGINES = {'news': {'duckduckgo': object()}}
        with patch.dict(sys.modules, {'ddgs.ddgs': package, 'ddgs.engines': engines}), patch('web_search_worker.importlib.metadata.version', return_value=web_tools.DDGS_VERSION), patch('web_search_worker._plain_ddgs_transport'):
            for span in ['day', 'week', 'month']:
                web_search_worker.ddgs_search('ciencia', 'news', 3, time_range=span)
        self.assertEqual([item['timelimit'] for item in seen], ['d', 'w', 'm'])
        self.assertTrue(all(item['backend'] == 'duckduckgo' for item in seen))

    def test_provider_specific_ranges_are_not_silently_translated(self):
        with patch('web_tools.run_worker', return_value={'ok': True, 'results': []}) as worker:
            tools = WebTools({'enabled': True})
            tools.search('ciencia', 'news', time_range='day')
            tools.search('ciencia', 'news', time_range='month')
            self.assertEqual(worker.call_count, 2)
            local = WebTools({'enabled': True, 'provider': 'searxng', 'searxng_url': 'http://127.0.0.1:8080/'})
            with self.assertRaisesRegex(WebError, 'SearXNG'):
                local.search('ciencia', 'news', time_range='week')
            self.assertEqual(worker.call_count, 2)
            self.assertEqual(local.tools()[0]['function']['parameters']['properties']['time_range']['enum'], ['day', 'month'])

    def test_ddgs_transport_disables_random_impersonation_and_uses_fixed_identity(self):
        calls = []
        class Client:
            def __init__(self, **kwargs):
                calls.append(kwargs)
            def headers_update(self, headers):
                calls.append(headers)
        class HttpClient:
            def __init__(self, proxy=None, timeout=12, *, verify=True):
                self.preserved_attribute = "kept"
                self.client = http_module.primp.Client(proxy=proxy, timeout=timeout, verify=verify,
                                                       impersonate="random", impersonate_os="random")
            def request(self):
                return self.preserved_attribute
        primp = types.ModuleType("primp")
        primp.Client = Client
        primp.TimeoutError = TimeoutError
        package = types.ModuleType("ddgs")
        package.__path__ = []
        http_module = types.ModuleType("ddgs.http_client")
        http_module.HttpClient = HttpClient
        http_module.primp = primp
        package.http_client = http_module
        original_init = HttpClient.__init__
        with patch.dict(sys.modules, {"primp": primp, "ddgs": package, "ddgs.http_client": http_module}):
            web_search_worker._plain_ddgs_transport()
            client = HttpClient(proxy=None, timeout=12, verify=True)
            self.assertIs(HttpClient.__init__, original_init)
            self.assertEqual(client.request(), "kept")
            self.assertIs(http_module.primp.TimeoutError, TimeoutError)
            with self.assertRaises(WebError):
                HttpClient(proxy="http://proxy.example:8080")
        self.assertIsNone(calls[0]["impersonate"])
        self.assertIsNone(calls[0]["impersonate_os"])
        self.assertTrue(calls[0]["verify"])
        self.assertEqual(calls[1]["User-Agent"], "OllamaStudio/3.2 (web-search)")

    def test_unknown_ddgs_version_is_rejected_before_import(self):
        with patch("web_search_worker.importlib.metadata.version", return_value="99.0"), self.assertRaisesRegex(WebError, "requiere ddgs"):
            web_search_worker.ddgs_search("ciencia", "text", 3)

    def test_missing_backend_does_not_trigger_ddgs_auto_fallback(self):
        ddgs_module = types.ModuleType("ddgs.ddgs")
        ddgs_module.DDGS = lambda **kwargs: self.fail("must not construct fallback client")
        engines_module = types.ModuleType("ddgs.engines")
        engines_module.ENGINES = {"text": {"other": object()}}
        with patch.dict(sys.modules, {"ddgs.ddgs": ddgs_module, "ddgs.engines": engines_module}), patch("web_search_worker.importlib.metadata.version", return_value=web_tools.DDGS_VERSION), self.assertRaisesRegex(WebError, "no se probaron otros"):
            web_search_worker.ddgs_search("ciencia", "text", 3)

    def test_worker_real_process_rejects_private_read_before_network(self):
        with self.assertRaisesRegex(WebError, "públicas"):
            run_worker({"operation": "read", "url": "http://127.0.0.1/"})

    def test_worker_process_is_cancelled_and_proxy_environment_is_not_inherited(self):
        with tempfile.TemporaryDirectory() as folder:
            worker = Path(folder) / "web_search_worker.py"
            worker.write_text('import json,os,sys\njson.load(sys.stdin)\nprint(json.dumps({"ok":True,"proxy":os.environ.get("DDGS_PROXY"),"http":os.environ.get("HTTP_PROXY")}))')
            with patch("web_tools.__file__", str(Path(folder) / "web_tools.py")), patch.dict(os.environ, {"DDGS_PROXY": "private-proxy", "HTTP_PROXY": "private-http"}):
                result = run_worker({})
                self.assertIsNone(result["proxy"])
                self.assertIsNone(result["http"])
            worker.write_text("import time\ntime.sleep(30)\n")
            event = threading.Event()
            timer = threading.Timer(.2, event.set)
            timer.start()
            started = time.monotonic()
            with patch("web_tools.__file__", str(Path(folder) / "web_tools.py")), self.assertRaises(InterruptedError):
                run_worker({}, event)
            timer.join()
            self.assertLess(time.monotonic() - started, 2)

    def test_worker_deadline_kills_blocked_process(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "web_search_worker.py").write_text("import time\ntime.sleep(30)\n")
            started = time.monotonic()
            with patch("web_tools.__file__", str(Path(folder) / "web_tools.py")), patch("web_tools.WORKER_TIMEOUT", .15), self.assertRaisesRegex(WebError, "límite de tiempo"):
                run_worker({})
            self.assertLess(time.monotonic() - started, 2)


if __name__ == "__main__":
    unittest.main()
