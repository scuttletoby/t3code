#!/usr/bin/python3
"""Tests for fork-kit/common/guard_override.py (issue #2382)."""
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest

COMMON = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
                    entry['usedBy'] = body.get('toolUseId') or '<consumed>'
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

    def test_pending_request_then_single_use_pass_and_audit_log(self):
        st, note, rid = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input,
            'account claudeAgent is at 96%', {'cwd': self.tmp.name, 'tool_use_id': 'tu_1'},
            self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st, 'pending')
        self.assertIsNotNone(rid)
        self.assertIn('Allow this once?', note)
        req_file = os.path.join(self.approvals_dir, 'requests', f'{rid}.json')
        with open(req_file, encoding='utf-8') as f:
            req = json.load(f)
        self.assertEqual(req['kind'], 'override')
        self.assertEqual(req['guard'], 'usage-guard')
        self.assertEqual(req['threadId'], 'thread-1')
        self.assertEqual(req['title'], 'Fix #2382')
        self.assertEqual(hashlib.sha256(req['command'].encode('utf-8')).hexdigest(), req['commandSha256'])

        # Calling again before approval deduplicates to the same pending request.
        st2, _, rid2 = guard_override.check_or_request(
            'usage-guard', 'mcp__t3-code__delegate_task', self.tool_input,
            'account claudeAgent is at 96%', {'cwd': self.tmp.name, 'tool_use_id': 'tu_2'},
            self.env, machine_path=self.machine, owner_uid=os.getuid(),
        )
        self.assertEqual(st2, 'pending')
        self.assertEqual(rid2, rid)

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
        self.assertEqual(st4, 'pending')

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
        self.assertEqual(st, 'pending')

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


if __name__ == '__main__':
    unittest.main()
