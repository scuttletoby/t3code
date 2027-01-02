#!/usr/bin/python3
"""Tests for fork-kit/common/guard_override.py (issue #2382)."""
import hashlib
import http.server
import glob
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
COMMON = os.path.dirname(TESTS)
FORK_KIT = os.path.dirname(COMMON)
sys.path.insert(0, TESTS)
import guard_env  # noqa: E402,F401
sys.path.insert(0, COMMON)
import guard_override  # noqa: E402


class FakeT3Server:
    """In-memory fake of T3's /api/fork/guard-approvals/consume endpoint."""

    def __init__(self):
        self.approvals = {}   # (guard, threadId, sha) -> dict
        self.requests_seen = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.path != guard_override.CONSUME_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get('content-length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                outer.requests_seen.append(body)
                key = (body.get('guard'), body.get('threadId'), body.get('inputSha256'))
                entry = outer.approvals.get(key)
                now_ms = int(time.time() * 1000)
                if entry is None:
                    ans = {'approved': False, 'reason': 'none'}
                elif entry.get('decision') == 'declined':
                    ans = {'approved': False, 'reason': 'declined', 'id': entry['id']}
                elif entry['expiresAt'] <= now_ms:
                    ans = {'approved': False, 'reason': 'expired', 'id': entry['id']}
                elif entry.get('used'):
                    tu = body.get('toolUseId')
                    if tu and entry.get('usedBy') == tu:
                        ans = {
                            'approved': True,
                            'id': entry['id'],
                            'guard': entry['guard'],
                            'title': entry['title'],
                            'approvedAt': entry['approvedAt'],
                            'expiresAt': entry['expiresAt'],
                        }
                    else:
                        ans = {'approved': False, 'reason': 'used', 'id': entry['id']}
                else:
                    entry['used'] = True
                    entry['usedBy'] = body.get('toolUseId') or None
                    ans = {
                        'approved': True,
                        'id': entry['id'],
                        'guard': entry['guard'],
                        'title': entry['title'],
                        'approvedAt': entry['approvedAt'],
                        'expiresAt': entry['expiresAt'],
                    }
                raw = json.dumps(ans).encode('utf-8')
                self.send_response(200)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def grant(self, guard, thread_id, sha, *, oid='abcdef0123456789', title='Fix bug',
              decision='approved', ttl_ms=15 * 60 * 1000):
        now_ms = int(time.time() * 1000)
        self.approvals[(guard, thread_id, sha)] = {
            'id': oid,
            'guard': guard,
            'title': title,
            'decision': decision,
            'approvedAt': now_ms,
            'expiresAt': now_ms + ttl_ms,
            'used': False,
            'usedBy': None,
        }


class GuardOverrideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.userdata = os.path.join(self.tmp.name, 'userdata')
        self.approvals_dir = os.path.join(self.userdata, 'guard-approvals')
        os.makedirs(self.approvals_dir, mode=0o700)
        self.machine = os.path.join(self.tmp.name, 'machine.json')
        self.log_path = os.path.join(self.tmp.name, 'uses.jsonl')
        self.srv = FakeT3Server()
        self._write_machine({'version': 1, 'guard-override': {'serverUrl': self.srv.url, 'log': self.log_path}})
        self.env = {
            'T3CODE_GUARD_APPROVALS_DIR': self.approvals_dir,
            'T3CODE_THREAD_ID': 'thread-1',
        }
        self.tool_input = {'title': 'Fix #2382', 'target': {'providerInstanceId': 'claudeAgent'}}

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def _write_machine(self, data):
        with open(self.machine, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.chmod(self.machine, 0o600)

    def test_a_kept_refusal_then_single_use_pass_and_audit_log(self):
        st, note, rid = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input,
            'account claudeAgent is at 96%', {'cwd': self.tmp.name, 'tool_use_id': 'tu_1'},
            self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st, 'refused')
        self.assertIn(f'`request` {rid}', note)
        # #3377: the agent is told, the owner is not asked.
        self.assertFalse(os.path.exists(os.path.join(self.approvals_dir, 'requests')))
        req_file = os.path.join(self.approvals_dir, 'refused', f'{rid}.json')
        with open(req_file, encoding='utf-8') as f:
            req = json.load(f)
        self.assertEqual(req['kind'], 'override')
        self.assertEqual(req['guard'], 'usage-guard')
        self.assertEqual(req['threadId'], 'thread-1')
        self.assertEqual(req['title'], 'Fix #2382')
        self.assertEqual(hashlib.sha256(req['command'].encode('utf-8')).hexdigest(), req['commandSha256'])

        # Calling again keeps the same id.
        st2, _, rid2 = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input,
            'account claudeAgent is at 96%', {'cwd': self.tmp.name, 'tool_use_id': 'tu_2'},
            self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st2, 'refused')
        self.assertEqual(rid2, rid)

        # Asked by the agent (T3 moves the file and adds what it said): the same call hears that it waits.
        asked = os.path.join(self.approvals_dir, 'requests', f'{rid}.json')
        os.makedirs(os.path.dirname(asked))
        os.unlink(req_file)
        for ask, want in ((None, 'refused'), ({'blocks': 'this_task'}, 'pending')):   # None: an older kit's own
            with open(asked, 'w', encoding='utf-8') as f:
                json.dump(dict(req, **({'ask': ask} if ask else {})), f)
            got = guard_override.check_or_request(
                'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input, 'at 96%', {'cwd': self.tmp.name},
                self.env, machine_path=self.machine, owner_uid=os.getuid())
            self.assertEqual((got[0], got[2]), (want, rid))
        os.unlink(asked)

        # Owner clicks Allow once in T3 UI -> single-use pass and audit log written.
        self.srv.grant('usage-guard', 'thread-1', req['commandSha256'], oid=rid, title='Fix #2382')
        st3, note3, info3 = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input,
            'account claudeAgent is at 96%', {'cwd': self.tmp.name, 'tool_use_id': 'tu_3'},
            self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st3, 'pass')
        self.assertIsNone(note3)
        self.assertEqual(info3['id'], rid)
        with open(self.log_path, encoding='utf-8') as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0]['guard'], 'usage-guard')
        self.assertEqual(logged[0]['title'], 'Fix #2382')
        self.assertEqual(logged[0]['event'], 'used')
        self.assertIn('approvedAt', logged[0])
        self.assertIn('expiresAt', logged[0])

        # Second call with a new tool_use_id is refused (single use).
        st4, _, _ = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input,
            'account claudeAgent is at 96%', {'cwd': self.tmp.name, 'tool_use_id': 'tu_4'},
            self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st4, 'refused')

    def test_withdraw_takes_only_the_threads_own_requests(self):
        def call(guard, thread):
            return guard_override.check_or_request(
                guard, 'Agent', {'prompt': 'work'}, 'full', {'cwd': self.tmp.name},
                dict(self.env, T3CODE_THREAD_ID=thread), machine_path=self.machine, owner_uid=os.getuid())

        folder = os.path.join(self.approvals_dir, 'requests')
        _, _, mine = call('usage-guard', 'thread-1')
        kept = {call('usage-guard', 'thread-2')[2], call('model-guard', 'thread-1')[2]}
        os.rename(os.path.join(self.approvals_dir, 'refused'), folder)   # all asked
        broken = 'f' * 16
        with open(os.path.join(folder, f'{broken}.json'), 'w', encoding='utf-8') as f:
            json.dump({'version': 1, 'id': broken, 'kind': 'override', 'guard': 'usage-guard',
                       'threadId': 'thread-1', 'command': 'not json'}, f)
        kept.add(broken)

        guard_override.withdraw_requests('usage-guard', lambda inp: False, self.env)
        self.assertEqual({n[:-5] for n in os.listdir(folder)}, kept | {mine})
        for _ in range(2):   # again: nothing left to take
            guard_override.withdraw_requests('usage-guard', lambda inp: inp == {'prompt': 'work'}, self.env)
            self.assertEqual({n[:-5] for n in os.listdir(folder)}, kept)

    def test_same_work_takes_back_only_what_the_passing_call_starts(self):
        def ask(text):
            return guard_override.check_or_request(
                'model-guard', 'create_threads', {'threads': [{'prompt': t} for t in text]}, 'full',
                {'cwd': self.tmp.name}, dict(self.env, T3CODE_THREAD_ID='thread-1'), machine_path=self.machine,
                owner_uid=os.getuid())[2]

        same, wider = ask(['do  it']), ask(['do it', 'and more'])
        folder = os.path.join(self.approvals_dir, 'requests')
        os.rename(os.path.join(self.approvals_dir, 'refused'), folder)   # both asked
        for passing in ({'message': ''}, 'not an object', {'task': 'do\nit'}):
            guard_override.withdraw_same_work('model-guard', passing, env=self.env)
        self.assertEqual({n[:-5] for n in os.listdir(folder)}, {wider})
        self.assertNotEqual(same, wider)

    def test_agent_cannot_self_grant_via_disk_files_or_runtime_redirect(self):
        canonical = guard_override.canonical_payload('mcp__t3-code__delegate_task', self.tool_input)
        sha = guard_override.input_sha256(canonical)
        # Agent writes a fake decision file on disk: completely ignored.
        dec_dir = os.path.join(self.approvals_dir, 'decisions')
        os.makedirs(dec_dir, mode=0o700, exist_ok=True)
        with open(os.path.join(dec_dir, 'aaaaaaaaaaaaaaaa.json'), 'w', encoding='utf-8') as f:
            json.dump({'version': 1, 'id': 'aaaaaaaaaaaaaaaa', 'decision': 'approved',
                       'commandSha256': sha, 'cwd': self.tmp.name,
                       'decidedAt': '2026-12-21T12:00:00Z', 'until': '2026-12-22T12:00:00Z'}, f)
        st, _, _ = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input, 'at 96%',
            {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertNotEqual(st, 'pass')

        # Agent starts its own rogue loopback server and edits server-runtime.json:
        # root-owned machine.json serverUrl wins, so rogue server is never contacted.
        rogue = FakeT3Server()
        try:
            rogue.grant('usage-guard', 'thread-1', sha)
            with open(os.path.join(self.userdata, 'server-runtime.json'), 'w', encoding='utf-8') as f:
                json.dump({'pid': os.getpid(), 'host': '127.0.0.1', 'port': rogue.port}, f)
            st2, _, _ = guard_override.check_or_request(
                'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input, 'at 96%',
                {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
            )
            self.assertNotEqual(st2, 'pass')
            self.assertEqual(rogue.requests_seen, [])

            # Without the machine file's pin the rogue server is not asked either: no override at all.
            for machine in ({'version': 1}, {'version': 1, 'guard-override': {'log': self.log_path}}):
                self._write_machine(machine)
                st3, _, _ = guard_override.check_or_request(
                    'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input, 'at 96%',
                    {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
                )
                self.assertEqual(st3, 'unavailable')
                self.assertIsNotNone(guard_override.pin_problem(self.machine, os.getuid()))
            self.assertEqual(rogue.requests_seen, [])
        finally:
            rogue.close()

    def test_expired_and_declined_and_disallowed_guards_fail_closed(self):
        canonical = guard_override.canonical_payload('mcp__t3-code__delegate_task', self.tool_input)
        sha = guard_override.input_sha256(canonical)
        # Expired override -> refused (not pass).
        self.srv.grant('usage-guard', 'thread-1', sha, ttl_ms=-1000)
        st, _, _ = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input, 'at 96%',
            {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st, 'refused')

        # Declined override -> refused without filing a new request.
        self.srv.grant('model-guard', 'thread-1', sha, decision='declined')
        st2, note2, _ = guard_override.check_or_request(
            'model-guard', 'mcp__t3-code__delegate_task', self.tool_input, 'model not allowed',
            {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st2, 'declined')
        self.assertIn('declined', note2)

        # Security / leak / destructive guards are refused by defense-in-depth denylist.
        for bad_guard in ('leak-guard', 'rule-guard', 'actions-disable-guard'):
            self.srv.grant(bad_guard, 'thread-1', sha)
            st3, _, _ = guard_override.check_or_request(
                bad_guard, 'Bash', {'command': 'echo hi'}, 'secret',
                {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
            )
            self.assertEqual(st3, 'unavailable')

    def test_unreachable_server_or_bad_machine_file_fails_closed(self):
        # Corrupt machine.json -> fail closed.
        with open(self.machine, 'w', encoding='utf-8') as f:
            f.write('{broken')
        st, _, _ = guard_override.check_or_request(
            'usage-guard', 'Agent', {'prompt': 'hi'}, 'reserve',
            {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st, 'unavailable')

        # Missing thread id -> fail closed.
        self._write_machine({'version': 1, 'guard-override': {'serverUrl': self.srv.url}})
        st2, _, _ = guard_override.check_or_request(
            'usage-guard', 'Agent', {'prompt': 'hi'}, 'reserve',
            {'cwd': self.tmp.name}, {'T3CODE_GUARD_APPROVALS_DIR': self.approvals_dir},
            machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st2, 'unavailable')

        # Non-loopback URL in machine.json -> rejected (fail closed).
        self._write_machine({'version': 1, 'guard-override': {'serverUrl': 'http://192.0.2.1:3773'}})
        st3, _, _ = guard_override.check_or_request(
            'usage-guard', 'Agent', {'prompt': 'hi'}, 'reserve',
            {'cwd': self.tmp.name}, self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st3, 'unavailable')


class GuardEnvTests(unittest.TestCase):
    """guard_env.py (issue #2407): no guard suite can reach the T3 an agent runs it in."""

    # argv: the folder of guard_env.py, then the attempt. Each attempt swallows the error, as a guard under test may.
    RUN = """import json, os, subprocess, sys
live = dict(os.environ)
sys.path[:0] = [sys.argv[1], os.path.dirname(sys.argv[1])]
import guard_env, guard_override
refuse = lambda env: guard_override.check_or_request('model-guard', 'Agent', {'prompt': 'x'}, 'why', {}, env)[0]
own = dict(os.environ, T3CODE_THREAD_ID='own-thread')
child = lambda env: subprocess.run([sys.executable, '-c', ''], env=env)
try:
    exec(sys.argv[2])
except BaseException as e:
    print(type(e).__name__)
"""

    def attempt(self, code):
        """(exit status, stdout, requests the fake live server saw, files the live T3 and the real home got)."""
        srv = FakeT3Server()
        self.addCleanup(srv.close)
        with tempfile.TemporaryDirectory() as tmp:
            t3, home = os.path.join(tmp, 't3', 'userdata'), os.path.join(tmp, 'home')
            os.makedirs(os.path.join(t3, 'guard-approvals'))
            os.makedirs(home)
            with open(os.path.join(t3, 'server-runtime.json'), 'w', encoding='utf-8') as f:
                json.dump({'pid': os.getpid(), 'host': '127.0.0.1', 'port': srv.port}, f)
            env = {'PATH': os.environ.get('PATH', ''), 'HOME': home, 'T3CODE_HOME': os.path.dirname(t3),
                   'T3CODE_THREAD_ID': 'live-thread', 'T3CODE_THREAD_ROLE': 'orchestrator',
                   guard_env.MACHINE_VAR: 'dropped by the child'}
            r = subprocess.run([sys.executable, '-B', '-c', self.RUN, TESTS, code], env=env, capture_output=True,
                               text=True, timeout=60)
            left = [f for d in (home, os.path.join(t3, 'guard-approvals')) for _, _, fs in os.walk(d) for f in fs]
        return r.returncode, r.stdout.strip(), srv.requests_seen, left

    def test_a_refusal_in_a_live_thread_asks_no_one(self):
        self.assertEqual(self.attempt('print(refuse(None), [n for n in os.environ if n.startswith("T3CODE_")])'),
                         (0, "unavailable ['T3CODE_GUARD_APPROVALS_DIR']", [], []))
        self.assertEqual(self.attempt('child(own | {guard_env.MACHINE_VAR: "/x"}); print("ran")'), (0, 'ran', [], []))

    def test_a_way_to_the_live_t3_fails_the_run(self):
        for what, code in (
            ('the live environment put back', 'guard_override.check_or_request("model-guard", "Agent", {}, "why", {}, '
             'live, server_url_override="http://127.0.0.1:%d" % json.load(open(live["T3CODE_HOME"] + '
             '"/userdata/server-runtime.json"))["port"])'),
            ('a file in the live approvals folder',
             'guard_override._keep_refusal(live["T3CODE_HOME"] + "/userdata/guard-approvals", "g", "t", "x", "x", "x", '
             '"x", "/", "x", 0)'),
            ('the real override log', 'guard_override._log_use(live["HOME"] + "/.local/state/guard-overrides/'
                                      'uses.jsonl", {})'),
            ('a hook with the live environment', 'child(live)'),
            ('a hook with the live thread id', 'child({"T3CODE_THREAD_ID": "live-thread"})'),
            ('a hook that logs to the real home', 'child(own | {"HOME": live["HOME"], guard_env.MACHINE_VAR: "/x"})'),
            ('a hook that reads the real machine file', 'child(own)'),
        ):
            with self.subTest(what):
                self.assertEqual(self.attempt(code), (1, 'LiveT3', [], []))

    def test_every_guard_suite_uses_it(self):
        """Every suite of a guard kit, and any other that names the override code: a new one is held to it too."""
        guard_kits = ('agent-guards', 'model-guard', 'turn-end-guard')
        suites = 0
        for path in sorted(glob.glob(os.path.join(FORK_KIT, '*', 'tests', '*.test.py'))):
            with open(path, encoding='utf-8') as f:
                text = f.read()
            if path.split(os.sep)[-3] in guard_kits or 'guard_override' in text:
                suites += 1
                with self.subTest(os.path.relpath(path, FORK_KIT)):
                    self.assertRegex(text, r'(?m)^import (guard_env|guards_fixture)\b')
        self.assertGreater(suites, 20)


if __name__ == '__main__':
    unittest.main()
