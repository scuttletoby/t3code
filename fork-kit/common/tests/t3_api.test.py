"""Tests for fork-kit/common/t3_api.py: the client of T3's fork routes the slot filler and unit-watch share. A loopback
HTTP server in a thread answers as T3. RedCheck breaks each rule in a copy of t3_api.py and shows its test then fails.

  python3 -I -B fork-kit/common/tests/t3_api.test.py
"""
import http.client, http.server, json, os, shutil, sys, tempfile, threading, types, unittest
from unittest import mock

COMMON = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(COMMON, 't3_api.py')


def load(source=None):
    mod = types.ModuleType('t3_api')
    with open(SOURCE, encoding='utf-8') as f:
        exec(compile(source if source is not None else f.read(), SOURCE, 'exec'), mod.__dict__)
    return mod


class FakeT3(http.server.BaseHTTPRequestHandler):
    answer = (200, {'state': 'sent'})
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        type(self).seen.append((self.path, self.headers['authorization'], body))
        status, data = type(self).answer
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class Client(unittest.TestCase):
    t3_api = load()

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='t3-api-test-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.token = os.path.join(self.dir, 'token')
        with open(self.token, 'w') as f:
            f.write('secret-token-value\n')
        os.chmod(self.token, 0o600)
        FakeT3.seen, FakeT3.answer = [], (200, {'state': 'sent'})
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeT3)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = self.t3_api.Client(f'http://127.0.0.1:{self.server.server_address[1]}/', self.token, 5)

    def test_the_token_file_must_be_private(self):
        os.chmod(self.token, 0o644)
        with self.assertRaises(self.t3_api.ApiError) as e:
            self.client._token()
        self.assertIn('can be read by group or others (mode 644); run chmod 600', str(e.exception))
        self.assertNotIn('secret-token-value', str(e.exception))
        os.chmod(self.token, 0o600)
        self.assertEqual(self.client._token(), 'secret-token-value')

    def test_notify_posts_one_message_with_the_token_and_reads_a_refusal_as_an_answer(self):
        self.assertEqual(self.client.notify('thread-1', 'req-1', 'hello'), {'state': 'sent'})
        self.assertEqual(FakeT3.seen, [('/api/fork/delegate/notify', 'Bearer secret-token-value',
                                        {'parentThreadId': 'thread-1', 'requestId': 'req-1', 'text': 'hello'})])
        FakeT3.answer = (404, {'state': 'refused', 'code': 'parent_missing', 'message': 'gone'})
        self.assertEqual(self.client.notify('thread-1', 'req-2', 'hello')['code'], 'parent_missing')
        FakeT3.answer = (500, {})
        with self.assertRaises(self.t3_api.ApiError):
            self.client.notify('thread-1', 'req-3', 'hello')

    def test_t3_down_is_an_api_error_never_an_answer(self):
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaises(self.t3_api.ApiError) as e:
            self.client.notify('thread-1', 'req-1', 'hello')
        self.assertTrue(e.exception.transient)

    def test_only_an_error_a_retry_can_mend_is_transient(self):
        def error(client=self.client):
            with self.assertRaises(self.t3_api.ApiError) as e:
                client.notify('thread-1', 'req-1', 'hello')
            return e.exception
        for status, transient in ((500, True), (503, True), (401, False), (403, False), (404, False)):
            FakeT3.answer = (status, {})
            self.assertIs(error().transient, transient, status)
        for raised, transient in ((TimeoutError('timed out'), True), (http.client.IncompleteRead(b'{'), True),
                                  (http.client.BadStatusLine('x'), True), (ValueError('not JSON'), False)):
            with mock.patch.object(self.client, 'open', side_effect=raised):
                self.assertIs(error().transient, transient, raised)
        for url in ('http://127.0.0.1:port', 'nonsense://127.0.0.1'):       # a URL no retry mends
            self.assertIs(error(self.t3_api.Client(url, self.token, 5)).transient, False, url)
        os.chmod(self.token, 0o644)
        self.assertIs(error().transient, False, 'a token file that cannot be used')

    def test_a_proxy_in_the_environment_never_sees_a_call_to_loopback(self):
        proxy_seen = []

        class Proxy(FakeT3):
            def do_POST(self):
                proxy_seen.append(self.path)
                super().do_POST()
        proxy = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        url = f'http://127.0.0.1:{proxy.server_address[1]}'
        with mock.patch.dict(os.environ, {'http_proxy': url, 'HTTP_PROXY': url, 'no_proxy': '', 'NO_PROXY': ''}):
            self.assertEqual(self.client.notify('thread-1', 'req-1', 'hello'), {'state': 'sent'})
        self.assertEqual(proxy_seen, [])
        self.assertEqual(len(FakeT3.seen), 1)

MUTATIONS = {
    'token file mode': (
        "                if mode & 0o077:\n", "                if False:\n",
        'test_the_token_file_must_be_private'),
    'a refusal is an answer': (
        "            if e.code in (400, 404, 409) and", "            if False and",
        'test_notify_posts_one_message_with_the_token_and_reads_a_refusal_as_an_answer'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        with open(SOURCE, encoding='utf-8') as f:
            source = f.read()
        for rule, (text, broken, test) in MUTATIONS.items():
            with self.subTest(rule=rule):
                self.assertEqual(source.count(text), 1, f'the red check for {rule!r} no longer matches the code')
                cls = type('Broken', (Client,), {'t3_api': load(source.replace(text, broken))})
                result = unittest.TestResult()
                cls(test).run(result)
                self.assertFalse(result.wasSuccessful(), f'{test} still passes with the rule {rule!r} broken')


if __name__ == '__main__':
    unittest.main(verbosity=2)
