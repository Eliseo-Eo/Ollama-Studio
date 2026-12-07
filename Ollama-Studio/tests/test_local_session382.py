"""Authentication contracts exercised using temporary servers and invented data."""
from concurrent.futures import ThreadPoolExecutor
import unittest

from local_session import SessionStore, local_launch_url
import test_http


class SessionStoreTests(unittest.TestCase):
    ORIGIN = 'http://127.0.0.1:31282'

    def test_grant_has_one_winner_and_cannot_cross_origin(self):
        store = SessionStore()
        grant = store.issue(self.ORIGIN)
        self.assertIsNone(store.exchange(grant, 'http://127.0.0.1:31283'))
        with ThreadPoolExecutor(max_workers=4) as workers:
            previous = list(workers.map(lambda _: store.exchange(grant, self.ORIGIN), range(4)))
        active = [entry for entry in previous if entry is not None]
        self.assertEqual(len(active), 1)
        self.assertIsNotNone(store.authorize(active[0], self.ORIGIN))

    def test_expiry_and_revocation_distinguish_sessions(self):
        now = [0]
        store = SessionStore(clock=lambda: now[0], grant_seconds=4, idle_seconds=3,
                             absolute_seconds=8)
        forgotten_grant = store.issue(self.ORIGIN)
        now[0] = 4
        self.assertIsNone(store.exchange(forgotten_grant, self.ORIGIN))
        first = store.exchange(store.issue(self.ORIGIN), self.ORIGIN)
        second = store.exchange(store.issue(self.ORIGIN), self.ORIGIN)
        now[0] = 6
        original = store.authorize(first, self.ORIGIN)
        self.assertIsNotNone(original)
        self.assertIsNone(store.authorize(first, 'http://127.0.0.1:31283'))
        now[0] = 7
        self.assertIsNone(store.authorize(second, self.ORIGIN))  # no activity
        now[0] = 8
        self.assertIsNotNone(store.authorize(first, self.ORIGIN))
        store.revoke(original)
        self.assertIsNone(store.authorize(first, self.ORIGIN))
        third = store.exchange(store.issue(self.ORIGIN), self.ORIGIN)
        for tick in range(9, 16):
            now[0] = tick
            self.assertIsNotNone(store.authorize(third, self.ORIGIN))
        now[0] = 16
        self.assertIsNone(store.authorize(third, self.ORIGIN))  # absolute lease

    def test_local_owner_socket_disappears_when_server_closes(self):
        store = SessionStore()
        # Ask the OS for a free port rather than assuming one can be reserved.
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
            tcp.bind(('127.0.0.1', 0))
            port = tcp.getsockname()[1]
            origin = 'http://127.0.0.1:' + str(port)
            with store.local_access(origin):
                url = local_launch_url(port)
                code = url.split('#studio-access=', 1)[1]
                self.assertIsNotNone(store.exchange(code, origin))
            with self.assertRaises(OSError):
                local_launch_url(port)


class PrivateHTTPTests(unittest.TestCase):
    setUp = test_http.HttpTests.setUp
    close_server = test_http.HttpTests.close_server
    request = test_http.HttpTests.request

    def test_private_reads_and_writes_require_same_session(self):
        routes = ('/api/bootstrap', '/api/conversations', '/api/files', '/api/download',
                  '/api/preferences', '/api/jobs/not-started', '/api/runtime')
        self.assertEqual(self.request('GET', '/api/health', token=False)[0], 200)
        for path in routes:
            with self.subTest(path=path):
                self.assertEqual(self.request('GET', path, token=False)[0], 401)
                self.assertEqual(self.request('GET', path, headers={'X-Studio-Session': 'incorrecta'})[0], 401)
        self.assertEqual(self.request('GET', '/api/bootstrap')[0], 200)
        self.assertEqual(self.request('POST', '/api/preferences', {'theme': 'light'})[0], 200)
        self.assertEqual(self.request('POST', '/api/preferences', {'theme': 'dark'},
                                      token=False)[0], 401)
        self.assertEqual(self.request('POST', '/api/preferences', {'theme': 'dark'},
                                      headers={'Origin': 'http://127.0.0.1:1234', 'Sec-Fetch-Site': 'same-site'})[0], 403)
        self.assertEqual(self.app.preferences()['theme'], 'light')
        self.assertEqual(self.request('GET', '/api/bootstrap')[0], 200)  # authenticated reload

    def test_protected_download_and_preview_end_with_session(self):
        (self.project / 'page.html').write_text('<h1>copia local</h1>', encoding='utf-8')
        _, preview = self.request('POST', '/api/project/preview',
                                  {'project': self.project_id, 'path': 'page.html'})
        download = '/api/download?project=' + self.project_id + '&path=page.html'
        self.assertEqual(self.request('GET', download, token=False)[0], 401)
        self.assertEqual(self.request('GET', download)[1], b'<h1>copia local</h1>')
        # Normal browser iframe navigation cannot add an application header;
        # the short-lived preview capability authorizes only this preview.
        self.assertEqual(self.request('GET', preview['url'], token=False)[0], 200)
        self.assertEqual(self.request('POST', '/api/session/revoke', {})[0], 200)
        self.assertEqual(self.request('GET', '/api/session')[0], 401)
        self.assertEqual(self.request('GET', preview['url'], token=False)[0], 404)

    def test_launch_is_atomic_and_independent_of_ordinary_get(self):
        code = self.server.sessions.issue(self.origin)
        status, access = self.request('POST', '/api/session', {'code': code}, token=False)
        self.assertEqual(status, 200)
        self.assertEqual(self.request('POST', '/api/session', {'code': code}, token=False)[0], 401)
        suffix = {'X-Studio-Session': access['session']}
        self.assertEqual(self.request('GET', '/api/session', headers=suffix)[0], 200)
        self.assertEqual(self.request('POST', '/api/session/revoke', {}, headers=suffix)[0], 200)
        self.assertEqual(self.request('GET', '/api/session', headers=suffix)[0], 401)
        self.assertEqual(self.request('GET', '/api/session')[0], 200)
