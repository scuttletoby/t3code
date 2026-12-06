"""turn-end-guard's Stop hook, run as Claude Code runs it (Stop JSON on stdin) in a fake home: a fake gh on PATH, the
wait list a JSON file read by cat, real processes for arm and bg refs. No network, no T3.

  python3 -I -B fork-kit/turn-end-guard/tests/guard.test.py
"""
import json, os, shutil, subprocess, sys, tempfile, time, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(KIT, 'bin', 'turn-end-guard')
THREAD = 'thread-orch-1'
FAKE_GH = """#!/bin/sh
echo x >> "$FAKE_GH_CALLS"
[ "${FAKE_GH_EXIT:-0}" = 0 ] || { echo 'API rate limit exceeded' >&2; exit "$FAKE_GH_EXIT"; }
cat "$FAKE_GH_OUT"
"""


class Guard(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='teg-')
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = os.path.join(self.root, 'home')
        self.state = os.path.join(self.home, '.local', 'state', 'turn-end-guard')
        bin_dir = os.path.join(self.root, 'bin')
        os.makedirs(bin_dir)
        os.makedirs(os.path.join(self.home, '.config', 'turn-end-guard'))
        with open(os.path.join(bin_dir, 'gh'), 'w') as f:
            f.write(FAKE_GH)
        os.chmod(os.path.join(bin_dir, 'gh'), 0o755)
        self.waits_file = os.path.join(self.root, 'waits.json')
        self.prs_file = os.path.join(self.root, 'prs.json')
        self.calls = os.path.join(self.root, 'gh-calls')
        self.env = {'HOME': self.home, 'PATH': bin_dir + ':/usr/bin:/bin', 'T3CODE_THREAD_ID': THREAD,
                    'FAKE_GH_OUT': self.prs_file, 'FAKE_GH_CALLS': self.calls}
        self.prs([])
        self.waits([])
        self.config()

    def config(self, **project):
        p = dict({'repo': 'owner/repo', 'author': 'bot', 'waitListCommand': ['cat', self.waits_file],
                  'armPattern': r'arm-pr-test --pr {pr}( |$)'}, **project)
        with open(os.path.join(self.home, '.config', 'turn-end-guard', 'config.json'), 'w') as f:
            json.dump({'version': 1, 'threads': {THREAD: 'proj'}, 'projects': {'proj': p}}, f)

    def prs(self, numbers):
        with open(self.prs_file, 'w') as f:
            json.dump([{'number': n} for n in numbers], f)
        if os.path.exists(self.state):                       # a new gh answer, not the cached one
            for n in os.listdir(self.state):
                if n.startswith('pr-cache-'):
                    os.unlink(os.path.join(self.state, n))

    def waits(self, records):
        with open(self.waits_file, 'w') as f:
            json.dump({'version': 1, 'waits': records}, f)

    def ledger(self, text):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, THREAD + '.md'), 'w') as f:
            f.write(text)

    def stop(self, active=False, env=None, transcript=None):
        event = {'session_id': 's1', 'hook_event_name': 'Stop', 'stop_hook_active': active}
        if transcript:
            event['transcript_path'] = transcript
        start = time.monotonic()
        r = subprocess.run([sys.executable, '-I', '-B', HOOK], input=json.dumps(event), capture_output=True,
                           text=True, env=dict(self.env, **(env or {})), timeout=20)
        self.assertLess(time.monotonic() - start, 3, 'the hook must answer within 3 s')
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def blocked(self, **kw):
        out = self.stop(**kw)
        self.assertEqual((out or {}).get('decision'), 'block', out)
        self.assertIn('do it now, or add the wake that will bring you back', out['reason'])
        return out['reason']

    def wait(self, wid, state, thread=THREAD, **extra):
        return dict({'id': wid, 'threadId': thread, 'kind': 'pr', 'spec': {'number': 7}, 'state': state,
                     'createdAt': '2026-12-06T10:00:00Z'}, **extra)

    def spawn(self, *argv):
        p = subprocess.Popen(['sh', '-c', 'sleep 30', *argv])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    # -- the brief's core cases --------------------------------------------------------------------------------------

    def test_an_unregistered_thread_or_session_stops_at_once(self):
        self.ledger('- [ ] a thing with no wake\n')
        self.assertIsNone(self.stop(env={'T3CODE_THREAD_ID': 'some-other-thread'}))
        env = dict(self.env)
        del env['T3CODE_THREAD_ID']
        self.env = env
        self.assertIsNone(self.stop())
        self.assertFalse(os.path.exists(self.calls), 'no gh call for a session the guard does not guard')

    def test_a_ledger_item_without_a_wake_blocks(self):
        self.ledger('# notes are fine\n- [x] done thing\n- [ ] rebase the branch\n- [ ] ask about x | wake: owner\n')
        reason = self.blocked()
        self.assertIn('ledger line 3 "rebase the branch": no wake', reason)
        self.assertNotIn('ask about x', reason)
        self.ledger('- [ ] rebase the branch | wake: agent:writer-1\n- [ ] typo | wake: soon\n')
        self.assertIn('"soon" is no wake', self.blocked())

    def test_an_uncovered_pull_request_blocks(self):
        self.prs([41, 42])
        self.waits([self.wait('w_aaaaaaaaaa', 'waiting', spec={'number': 41})])
        reason = self.blocked()
        self.assertIn('open pull request #42 of bot in owner/repo', reason)
        self.assertNotIn('#41', reason)

    def test_a_pull_request_covered_by_a_wait_an_arm_process_or_a_ledger_line_lets_the_stop_through(self):
        self.prs([41, 42, 43, 44])
        self.waits([self.wait('w_aaaaaaaaaa', 'waiting', spec={'number': 41}),
                    self.wait('w_bbbbbbbbbb', 'waiting', kind='check', spec={'name': 'x'}, note='lens for #44')])
        self.spawn('arm-pr-test', '--pr', '42')
        self.ledger('- [ ] merge #43 once green | wake: thread:other-orch\n')
        self.assertIsNone(self.stop())
        self.ledger('- [ ] merge #43 once green\n')            # no wake: the line no longer covers #43
        self.assertIn('#43', self.blocked())

    def test_a_wait_that_ended_without_its_message_blocks_until_the_ledger_names_it(self):
        self.waits([self.wait('w_cccccccccc', 'thread_stopped', endedAt=time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                                                                       time.gmtime())),
                    self.wait('w_dddddddddd', 'delivered'), self.wait('w_eeeeeeeeee', 'dropped', thread='other')])
        reason = self.blocked()
        self.assertIn('wait w_cccccccccc (pr #7) ended without waking you (thread_stopped)', reason)
        self.assertNotIn('w_dddddddddd', reason)
        self.assertNotIn('w_eeeeeeeeee', reason)
        self.ledger('- [x] re-armed after w_cccccccccc stopped\n')
        self.assertIsNone(self.stop())

    def test_a_wait_wake_must_still_be_waiting(self):
        self.waits([self.wait('w_ffffffffff', 'delivered', result={'outcome': 'passed', 'detail': '', 'at': 'x'}),
                    self.wait('w_gggggggggg', 'waiting')])
        self.ledger('- [ ] merge it | wake: wait:w_ffffffffff\n- [ ] other | wake: wait:w_zzzzzzzzzz\n'
                    '- [ ] fine | wake: wait:w_gggggggggg\n')
        reason = self.blocked()
        self.assertIn('wait w_ffffffffff already ended (delivered: passed)', reason)
        self.assertIn('wait w_zzzzzzzzzz is not in the wait list', reason)
        self.assertNotIn('fine', reason)

    def test_the_loop_guard_lets_the_fourth_same_block_through_loudly(self):
        self.ledger('- [ ] stuck item\n')
        self.blocked()
        self.blocked(active=True)
        self.blocked(active=True)
        out = self.stop(active=True)
        self.assertNotIn('decision', out)
        self.assertIn('ESCALATED', out['systemMessage'])
        with open(os.path.join(self.state, 'escalations.log')) as f:
            self.assertIn('stuck item', f.read())
        self.blocked()                                         # a later turn is guarded again

    def test_a_changed_reason_restarts_the_loop_count(self):
        self.ledger('- [ ] one\n')
        self.blocked()
        self.blocked(active=True)
        self.blocked(active=True)
        self.ledger('- [ ] one\n- [ ] two\n')
        self.blocked(active=True)

    def test_a_crash_fails_open_with_a_visible_warning(self):
        shutil.rmtree(os.path.join(self.home, '.local'), ignore_errors=True)
        os.makedirs(os.path.join(self.home, '.local'))
        with open(os.path.join(self.home, '.local', 'state'), 'w') as f:   # the state folder is a file
            f.write('x')
        out = self.stop()
        self.assertNotIn('decision', out)
        self.assertIn('internal error', out['systemMessage'])
        self.assertIn('WITHOUT the check', out['systemMessage'])

    # -- background work, sources down, old state -------------------------------------------------------------------

    def test_a_bg_wake_whose_process_is_gone_blocks(self):
        p = self.spawn('worker')
        self.ledger(f'- [ ] read the build result | wake: bg:{p.pid}\n')
        self.assertIsNone(self.stop())
        p.kill()
        p.wait()
        self.assertIn(f'bg {p.pid} is gone and no result reached you', self.blocked())
        transcript = os.path.join(self.root, 't.jsonl')
        with open(transcript, 'w') as f:
            f.write(json.dumps({'message': '<task-notification><task-id>b7x9k2</task-id></task-notification>'}) + '\n')
        self.ledger('- [ ] read it | wake: bg:b7x9k2\n')
        self.assertIn('bg b7x9k2 has ended and its result is in this conversation',
                      self.blocked(transcript=transcript))

    def test_gh_down_warns_and_is_asked_once_a_minute(self):
        self.prs([42])
        out = self.stop(env={'FAKE_GH_EXIT': '1'})
        self.assertNotIn('decision', out)
        self.assertIn('open pull requests not checked', out['systemMessage'])
        self.assertIn('rate limit', out['systemMessage'])
        self.stop(env={'FAKE_GH_EXIT': '1'})
        with open(self.calls) as f:
            self.assertEqual(len(f.readlines()), 1, 'a failure is cached too')

    def test_a_missing_wait_list_command_warns_and_never_blocks_on_waits(self):
        self.config(waitListCommand=[os.path.join(self.root, 'no-such-command')])
        self.prs([42])
        self.ledger('- [ ] x | wake: wait:w_aaaaaaaaaa\n')
        out = self.stop()
        self.assertNotIn('decision', out)
        self.assertIn('waits not checked', out['systemMessage'])
        self.assertIn('#42 not checked: the waits are unknown', out['systemMessage'])

    def test_no_ledger_yet_and_a_malformed_ledger_or_config(self):
        self.assertIsNone(self.stop())                         # no ledger: nothing open
        self.ledger('\xff\xfe garbage\n- [] not an item\n-[ ]also not\n')
        self.assertIsNone(self.stop())
        with open(os.path.join(self.home, '.config', 'turn-end-guard', 'config.json'), 'w') as f:
            f.write('{"version": 1, "threads": {"' + THREAD + '": ')
        out = self.stop()
        self.assertIn('cannot be used', out['systemMessage'])
        self.assertIsNone(self.stop(env={'T3CODE_THREAD_ID': 'unnamed'}), 'a broken file nags only threads it names')

    def test_status_shows_the_verdict_without_counting_it(self):
        self.ledger('- [ ] x\n')
        r = subprocess.run([sys.executable, '-I', '-B', HOOK, 'status'], capture_output=True, text=True,
                           env=self.env, timeout=20)
        self.assertEqual(json.loads(r.stdout)['decision'], 'block')
        self.assertFalse(os.path.exists(os.path.join(self.state, THREAD + '.loop.json')))


if __name__ == '__main__':
    unittest.main()
