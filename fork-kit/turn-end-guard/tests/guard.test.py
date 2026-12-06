"""turn-end-guard's Stop hook, run as Claude Code runs it (Stop JSON on stdin) in a fake home: a fake gh on PATH, the
wait list a JSON file read by cat, real processes for arm and bg refs. No network, no T3.

  python3 -I -B fork-kit/turn-end-guard/tests/guard.test.py
"""
import fcntl, hashlib, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(KIT, 'bin', 'turn-end-guard')
sys.path.insert(0, os.path.join(KIT, 'lib'))
from turn_end_guard import guard  # noqa: E402

THREAD = 'thread-orch-1'
FAKE_GH = """#!/bin/sh
echo x >> "$FAKE_GH_CALLS"
[ -z "$FAKE_GH_SLEEP" ] || sleep "$FAKE_GH_SLEEP"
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

    def stop(self, active=False, env=None, transcript=None, session='s1'):
        event = {'session_id': session, 'hook_event_name': 'Stop'}
        if active is not None:                                  # None: an event without the key
            event['stop_hook_active'] = active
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
        # python itself sleeps (no forked child left behind by kill) and shows argv in its command line
        p = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)', *argv])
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

    def test_a_note_line_added_before_each_stop_cannot_keep_the_loop_guard_off(self):
        self.ledger('- [ ] stuck item\n')
        outs = []
        for i in range(8):
            outs.append(self.stop(active=i > 0))
            with open(os.path.join(self.state, THREAD + '.md')) as f:
                text = f.read()
            self.ledger('note\n' + text)                       # the item's line number changes every time
        self.assertEqual([(o or {}).get('decision') for o in outs[:4]], ['block'] * 3 + [None])
        self.assertIn('ESCALATED', outs[3]['systemMessage'])

    def test_alternating_open_items_are_let_through_after_five_blocks_in_a_row(self):
        outs = []
        for i in range(8):
            self.ledger('- [ ] one\n' if i % 2 else '- [ ] two\n')
            outs.append(self.stop(active=i > 0))
        self.assertEqual([(o or {}).get('decision') for o in outs[:6]], ['block'] * 5 + [None])
        self.assertIn('5 stops in a row were blocked', outs[5]['systemMessage'])
        with open(os.path.join(self.state, 'escalations.log')) as f:
            self.assertIn('one', f.read())

    def test_stops_without_stop_hook_active_are_counted_too(self):
        self.ledger('- [ ] stuck item\n')
        outs = [self.stop(active=None) for _ in range(4)]
        self.assertEqual([(o or {}).get('decision') for o in outs], ['block'] * 3 + [None])
        self.assertIn('ESCALATED', outs[3]['systemMessage'])

    def test_each_session_of_a_thread_has_its_own_loop_count(self):
        self.ledger('- [ ] stuck item\n')
        for _ in range(3):
            self.blocked(active=True)
        self.blocked(session='s2')                             # another session: its own count starts at one
        self.assertIn('ESCALATED', self.stop(active=True)['systemMessage'])

    def fake_proc(self, chain):
        """A /proc of the hook's own process (this test's pid) and the given ancestors [(pid, comm, environ)]."""
        proc = os.path.join(self.root, 'proc')
        rows = [(os.getpid(), 'python3', {'T3CODE_THREAD_ID': THREAD, 'CLAUDECODE': '1'})] + chain
        for i, (pid, comm, env) in enumerate(rows):
            d = os.path.join(proc, str(pid))
            os.makedirs(d)
            ppid = rows[i + 1][0] if i + 1 < len(rows) else 1
            with open(os.path.join(d, 'stat'), 'w') as f:
                f.write(f'{pid} ({comm}) S {ppid} 0 0')
            with open(os.path.join(d, 'comm'), 'w') as f:
                f.write(comm + '\n')
            with open(os.path.join(d, 'cmdline'), 'wb') as f:
                f.write(comm.encode() + b'\0')
            with open(os.path.join(d, 'environ'), 'wb') as f:
                f.write(b''.join(f'{k}={v}'.encode() + b'\0' for k, v in env.items()))
        return proc

    def decide_in(self, proc):
        self.config(repo=None, author=None)
        env = {'HOME': self.home, 'T3CODE_THREAD_ID': THREAD}
        return guard.decide({'session_id': 's1', 'stop_hook_active': False}, env, paths=guard.Paths(env, proc=proc))

    def test_a_claude_session_started_inside_the_thread_is_not_judged(self):
        self.ledger('- [ ] the orchestrator item\n')
        top = {'T3CODE_THREAD_ID': THREAD}                    # T3 starts the top-level claude without CLAUDECODE
        shell = dict(top, CLAUDECODE='1')
        nested = self.fake_proc([(900, 'sh', shell), (901, 'claude', shell), (902, 'bash', shell),
                                 (903, 'claude', top), (904, 'node-MainThread', {})])
        self.assertIsNone(self.decide_in(nested))
        self.assertFalse(os.path.exists(os.path.join(self.state, THREAD + '.loop.json')), 'no loop count touched')
        shutil.rmtree(nested)
        orphan = self.fake_proc([(900, 'sh', shell), (901, 'claude', shell), (905, 'systemd', {})])
        self.assertIsNone(self.decide_in(orphan), 'a nested claude whose parent shell has gone')
        shutil.rmtree(orphan)
        real = self.fake_proc([(900, 'sh', shell), (903, 'claude', top), (904, 'node-MainThread', {})])
        self.assertEqual(self.decide_in(real)['decision'], 'block', 'the top-level session is judged')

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

    def pr_cache(self):
        key = hashlib.sha256(b'owner/repo\0bot').hexdigest()[:16]
        return os.path.join(self.state, f'pr-cache-{key}.json')

    def test_stops_at_once_make_one_gh_call_even_with_a_zero_cache_time(self):
        self.config(prCacheSeconds=0)
        outs, errors = [], []

        def run():
            try:
                outs.append(self.stop(env={'FAKE_GH_SLEEP': '1.1'}))
            except Exception as e:  # noqa: BLE001 - reported below
                errors.append(e)
        runs = [threading.Thread(target=run) for _ in range(4)]
        for t in runs:
            t.start()
        for t in runs:
            t.join()
        self.assertEqual(errors, [])
        self.assertIn('"prCacheSeconds" must be a number from 30', outs[0]['systemMessage'])
        with open(self.calls) as f:
            self.assertEqual(len(f.readlines()), 1)

    def test_a_held_cache_lock_uses_the_last_answer_with_a_warning(self):
        self.prs([42])
        self.blocked()                                         # caches [42]
        with open(self.pr_cache()) as f:
            c = json.load(f)
        c['at'] -= 300                                         # past prCacheSeconds, inside the fallback bound
        with open(self.pr_cache(), 'w') as f:
            json.dump(c, f)
        fd = os.open(self.pr_cache() + '.lock', os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        out = self.stop()
        self.assertEqual(out['decision'], 'block')
        self.assertIn('#42', out['reason'])
        self.assertIn('holds the pull request cache lock', out['systemMessage'])
        c['at'] -= 2 * 86400                                   # two days old: #42 may be merged long since
        with open(self.pr_cache(), 'w') as f:
            json.dump(c, f)
        out = self.stop()
        self.assertNotIn('decision', out)
        self.assertIn('open pull requests not checked: another stop holds', out['systemMessage'])

    def test_a_pr_cache_of_the_wrong_shape_is_fetched_again(self):
        self.assertIsNone(self.stop())
        with open(self.pr_cache(), 'w') as f:
            json.dump({'at': time.time(), 'prs': 'ab', 'error': None}, f)
        self.assertIsNone(self.stop())
        with open(self.calls) as f:
            self.assertEqual(len(f.readlines()), 2)

    def test_a_ledger_over_the_size_cap_warns(self):
        self.ledger('note\n' * 60000 + '- [ ] late item\n')
        out = self.stop()
        self.assertNotIn('decision', out)
        self.assertIn('larger than 256 KiB', out['systemMessage'])

    def test_removing_a_registered_thread_leaves_a_trace(self):
        self.assertIsNone(self.stop())                         # the registered set is recorded
        with open(os.path.join(self.home, '.config', 'turn-end-guard', 'config.json'), 'w') as f:
            json.dump({'version': 1, 'threads': {}, 'projects': {}}, f)
        self.ledger('- [ ] x\n')
        out = self.stop()
        self.assertIn('this thread was removed', out['systemMessage'])
        with open(os.path.join(self.state, 'escalations.log')) as f:
            self.assertIn('registered threads changed', f.read())
        r = subprocess.run([sys.executable, '-I', '-B', HOOK, 'status'], capture_output=True, text=True,
                           env=self.env, timeout=20)
        self.assertEqual(json.loads(r.stdout)['registrationChanges'][-1]['removed'], [THREAD])

    def test_a_broken_config_warns_only_the_exact_thread_id(self):
        with open(os.path.join(self.home, '.config', 'turn-end-guard', 'config.json'), 'w') as f:
            f.write('{"version": 1, "threads": {"' + THREAD + '": ')
        self.assertIsNone(self.stop(env={'T3CODE_THREAD_ID': '1'}), '"1" is in the file, but not as a thread id')

    def test_wait_text_in_a_reason_is_one_short_line(self):
        self.waits([self.wait('w_cccccccccc', 'thread_stopped', kind='file', spec={'path': '/x\n' + 'y' * 5000})])
        reason = self.blocked()
        self.assertLess(len(reason), 1200)
        self.assertNotIn('/x\n', reason)

    def test_the_bg_scan_is_bounded_and_cached(self):
        self.config(repo=None, author=None)
        self.ledger('- [ ] read it | wake: bg:task-gone-1\n')
        env = {'HOME': self.home, 'T3CODE_THREAD_ID': THREAD}
        budget = guard.BG_SCAN_BUDGET
        guard.BG_SCAN_BUDGET = 0
        try:
            out = guard.decide({'session_id': 's1'}, env)
        finally:
            guard.BG_SCAN_BUDGET = budget
        self.assertNotIn('decision', out, 'an unfinished scan never blocks')
        self.assertIn('not checked: the process scan took over', out['systemMessage'])
        self.assertEqual(guard.decide({'session_id': 's1'}, env)['decision'], 'block')
        scans = []
        alive = guard.bg_alive
        guard.bg_alive = lambda *a: scans.append(a) or alive(*a)
        try:
            self.assertEqual(guard.decide({'session_id': 's1'}, env)['decision'], 'block')
        finally:
            guard.bg_alive = alive
        self.assertEqual(scans, [], 'the verdict of a moment ago is reused')

    # -- round 2 ------------------------------------------------------------------------------------------------------

    def test_an_unregistered_thread_writes_nothing_and_never_errors(self):
        readonly = os.path.join(self.root, 'readonly')
        os.makedirs(readonly, mode=0o500)
        self.addCleanup(os.chmod, readonly, 0o700)
        env = {'T3CODE_THREAD_ID': 'not-registered', 'XDG_STATE_HOME': os.path.join(readonly, 'state')}
        self.assertIsNone(self.stop(env=env), 'a config that names other threads, a state folder it cannot write')
        self.assertIsNone(self.stop(env={'T3CODE_THREAD_ID': 'not-registered'}))
        self.assertFalse(os.path.exists(self.state), 'no state written for a thread the guard does not guard')
        os.unlink(os.path.join(self.home, '.config', 'turn-end-guard', 'config.json'))
        self.assertIsNone(self.stop(env=env), 'no config at all')
        self.assertEqual(os.listdir(readonly), [])
        self.assertFalse(os.path.exists(self.state))

    def test_claudecode_handed_on_by_the_t3_server_still_judges_the_top_level_session(self):
        self.ledger('- [ ] the orchestrator item\n')
        leaked = {'T3CODE_THREAD_ID': THREAD, 'CLAUDECODE': '1'}
        for server in ({'CLAUDECODE': '1'}, {'CLAUDECODE': '1', 'T3CODE_THREAD_ID': 'the-thread-that-restarted-t3'}):
            proc = self.fake_proc([(900, 'sh', leaked), (903, 'claude', leaked), (904, 'node-MainThread', server)])
            out = self.decide_in(proc)
            shutil.rmtree(proc)
            self.assertEqual(out['decision'], 'block', server)
            self.assertIn('CLAUDECODE=1 from the process that started it (pid 904', out['systemMessage'])

    def test_an_interrupted_turn_does_not_carry_its_block_count_on(self):
        self.ledger('- [ ] stuck item\n')
        self.blocked()
        self.blocked(active=True)
        self.blocked(active=True)                              # then Esc, a usage limit or an API error
        self.blocked()                                         # the next turn: stop_hook_active false again
        self.blocked(active=True)

    def test_every_wait_of_a_run_fits_in_the_hook_budget(self):
        self.config(waitListCommand=[sys.executable, '-I', '-c', 'import time; time.sleep(5)'])
        self.ledger('- [ ] stuck item\n')
        held = []
        for lock in (os.path.join(self.state, 'state.lock'), self.pr_cache() + '.lock'):
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            held.append(fd)
        env = dict(self.env)
        budget, guard.HOOK_BUDGET = guard.HOOK_BUDGET, 0.5
        try:
            start = time.monotonic()
            out = guard.decide({'session_id': 's1', 'stop_hook_active': False}, env)
            took = time.monotonic() - start
        finally:
            guard.HOOK_BUDGET = budget
        self.assertLess(took, 1.2, 'a slow wait list and two held locks wait one budget in all')
        self.assertEqual(out['decision'], 'block')
        self.assertIn('waits not checked', out['systemMessage'])
        self.assertIn('open pull requests not checked', out['systemMessage'])
        self.assertLessEqual(budget, 4.5, 'the budget stays under the settings entry\'s 5 s timeout')

    def test_a_loop_entry_that_is_no_number_is_dropped(self):
        self.ledger('- [ ] stuck item\n')
        self.blocked()
        loop = os.path.join(self.state, THREAD + '.loop.json')
        with open(loop, 'w') as f:
            f.write('{"sessions": {"s1": {"fp": "x", "same": 1e309, "streak": 1e309, "at": %f}}}' % time.time())
        self.blocked(active=True)
        with open(loop) as f:
            self.assertEqual(json.load(f)['sessions']['s1']['streak'], 1)

    def test_a_config_missing_for_a_moment_logs_no_change(self):
        self.config(repo=None, author=None)
        env = {'HOME': self.home, 'T3CODE_THREAD_ID': THREAD}
        self.assertIsNone(guard.decide({'session_id': 's1'}, env))       # the registered set is recorded
        cfg = os.path.join(self.home, '.config', 'turn-end-guard', 'config.json')
        os.rename(cfg, cfg + '.save')
        back = threading.Timer(0.05, os.rename, (cfg + '.save', cfg))
        back.start()
        self.addCleanup(back.join)                             # before the temp folder goes
        self.assertIsNone(guard.decide({'session_id': 's1'}, env))
        back.join()
        self.assertFalse(os.path.exists(os.path.join(self.state, 'escalations.log')), 'nothing removed or added')
        os.unlink(cfg)                                         # gone for good: logged, and this thread is told
        self.assertIn('this thread was removed', guard.decide({'session_id': 's1'}, env)['systemMessage'])

    def test_status_shows_the_verdict_without_counting_it(self):
        self.ledger('- [ ] x\n')
        r = subprocess.run([sys.executable, '-I', '-B', HOOK, 'status'], capture_output=True, text=True,
                           env=self.env, timeout=20)
        self.assertEqual(json.loads(r.stdout)['decision'], 'block')
        self.assertFalse(os.path.exists(os.path.join(self.state, THREAD + '.loop.json')))


if __name__ == '__main__':
    unittest.main()
