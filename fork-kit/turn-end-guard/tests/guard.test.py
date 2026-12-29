"""turn-end-guard's Stop hook, run as Claude Code runs it (Stop JSON on stdin) in a fake home: a fake gh on PATH, the
wait list a JSON file read by cat, real processes for arm and bg refs. No network, no T3.

  python3 -I -B fork-kit/turn-end-guard/tests/guard.test.py
"""
import fcntl, hashlib, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(KIT, 'bin', 'turn-end-guard')
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common', 'tests'))
import guard_env  # noqa: E402,F401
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

    def prs(self, numbers, bodies=None):
        with open(self.prs_file, 'w') as f:
            json.dump([dict({'number': n}, **({'body': bodies[n]} if n in (bodies or {}) else {})) for n in numbers], f)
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

    def stop(self, active=False, env=None, transcript=None, session='s1', reply=None):
        event = {'session_id': session, 'hook_event_name': 'Stop'}
        if reply is not None:
            event['last_assistant_message'] = reply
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

    CHILD_PRS = {45: 'Child work.\n\n## Issues\nFixes #2537\n', 46: '## Issues\nPart of #2538: done S2\n'}

    def test_a_pull_request_of_a_running_child_is_covered_by_its_agent_line(self):
        self.prs([45, 46], self.CHILD_PRS)
        self.ledger('- [ ] fix #2537 | wake: agent:writer-1\n'
                    '- [ ] S2 and S3 of #2538 | wake: owner | wake: agent:writer-2\n')
        self.assertIsNone(self.stop())

    def test_a_child_pull_request_blocks_again_once_the_childs_line_is_closed(self):
        self.prs([45], self.CHILD_PRS)
        self.ledger('- [ ] fix #2537 | wake: agent:writer-1\n')
        self.assertIsNone(self.stop())
        self.ledger('- [x] fix #2537 | wake: agent:writer-1\n')       # the child reported back and ended
        self.assertIn('open pull request #45', self.blocked())

    def test_a_pull_request_whose_owner_is_unknown_still_blocks(self):
        self.prs([45, 47, 48, 49], {**self.CHILD_PRS, 47: 'Fixes #2539\n', 48: 'See #2537\n', 49: 'Fixes #2540\n'})
        self.ledger('- [ ] fix #2537 | wake: agent:writer-1\n- [ ] fix #2539 | wake: thread:other-orch\n')
        reason = self.blocked()
        self.assertNotIn('#45', reason, 'its child runs')
        for n in (47, 48, 49):
            self.assertIn(f'open pull request #{n}', reason, 'no open agent: line names an issue it fixes')

    def test_a_t3_pull_request_watch_is_a_wake_for_that_pull_request(self):
        self.prs([42, 43])
        self.ledger('- [ ] land it once green | wake: watch:#42\n- [ ] land #43 | wake: watch:43\n')
        self.assertIsNone(self.stop())
        self.assertIsNone(self.stop(reply=self.OWED), 'a watch is live: owed work with it does not block')
        self.ledger('- [ ] land it | wake: watch:soon\n')
        reason = self.blocked()
        self.assertIn('"watch:soon" is no wake', reason)
        self.assertIn('open pull request #42', reason)

    def test_a_watch_of_a_pull_request_no_longer_open_is_dead(self):
        self.prs([42])
        self.ledger('- [ ] land #43 | wake: watch:#43\n- [ ] land #9 | wake: watch:other/repo#9\n'
                    '- [ ] land #42 | wake: watch:#42\n')
        reason = self.blocked()
        self.assertIn('#43 is no longer open in owner/repo, so its watch has ended', reason)
        self.assertNotIn('#9', reason.replace('land #9', ''), 'another repo is taken on trust')
        self.assertNotIn('open pull request #42', reason)
        self.ledger('- [x] land #43 | wake: watch:#43\n- [ ] land #42 | wake: watch:#42\n')
        self.assertIsNone(self.stop(active=False))
        # a list read before the line was written is read again, once: the pull request may be newer than it
        with open(os.path.join(self.root, 'prs.json'), 'w') as f:
            json.dump([{'number': 42}, {'number': 44}], f)
        open(self.calls, 'w').close()
        self.ledger('- [ ] land #44 | wake: watch:#44\n- [ ] land #42 | wake: watch:#42\n')
        self.assertIsNone(self.stop(active=False))
        self.assertIsNone(self.stop(active=False))
        with open(self.calls) as f:
            self.assertEqual(len(f.readlines()), 1, 'fetched again once, then the cache is used')
        self.prs([])
        self.assertIn('#44 is no longer open', self.blocked(active=False), 'merged: a new answer kills the watch')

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

    def test_several_wait_sources_are_merged_and_the_status_thread_shape_is_read(self):
        other = os.path.join(self.root, 'skyrpg-waits.json')
        with open(other, 'w') as f:              # the shape of `skyrpg wait list --json`
            json.dump({'running': True, 'waits': [
                {'id': 'aaaaaaaaaaaa', 'status': 'waiting', 'thread': THREAD, 'event': ['ci', 'pr', '9']},
                {'id': 'bbbbbbbbbbbb', 'status': 'firing', 'thread': THREAD, 'event': ['pr-merged', '9']},
                {'id': 'cccccccccccc', 'status': 'done', 'thread': THREAD, 'event': ['lease-free'],
                 'result': 'delivered', 'done_at': time.time()}], 'done': []}, f)
        self.config(waitListCommand=[['cat', self.waits_file], ['cat', other]])
        self.waits([self.wait('w_aaaaaaaaaa', 'waiting')])
        self.ledger('- [ ] merge #9 | wake: wait:aaaaaaaaaaaa\n- [ ] deploy | wake: wait:bbbbbbbbbbbb\n'
                    '- [ ] review #7 | wake: wait:w_aaaaaaaaaa\n')
        self.assertIsNone(self.stop(), 'a waiting or firing record of either source is a live wake')
        self.ledger('- [ ] x | wake: wait:cccccccccccc\n')
        reason = self.blocked()
        self.assertIn('wait cccccccccccc already ended (done', reason)
        self.assertNotIn('ended without waking you', reason, 'a done record without endedAt never counts as that')
        self.config(waitListCommand=[['cat', self.waits_file], ['false']])
        out = self.stop(active=False)
        self.assertIn('waits not checked', out['systemMessage'], 'one source failing: the waits are unknown')
        self.assertNotEqual(out.get('decision'), 'block')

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

    def fake_proc(self, chain, started=0):
        """A /proc of the hook's own process (this test's pid) and the given ancestors [(pid, comm, environ)]; each
        process started `started` seconds after boot, and the machine booted at the epoch."""
        proc = os.path.join(self.root, 'proc')
        os.makedirs(proc, exist_ok=True)
        with open(os.path.join(proc, 'stat'), 'w') as f:
            f.write('cpu 0 0 0\nbtime 0\n')
        rows = [(os.getpid(), 'python3', {'T3CODE_THREAD_ID': THREAD, 'CLAUDECODE': '1'})] + chain
        for i, (pid, comm, env) in enumerate(rows):
            d = os.path.join(proc, str(pid))
            os.makedirs(d)
            ppid = rows[i + 1][0] if i + 1 < len(rows) else 1
            with open(os.path.join(d, 'stat'), 'w') as f:
                f.write(f'{pid} ({comm}) S {ppid} 0 0' + ' 0' * 15 + f' {int(started * os.sysconf("SC_CLK_TCK"))}')
            with open(os.path.join(d, 'comm'), 'w') as f:
                f.write(comm + '\n')
            with open(os.path.join(d, 'cmdline'), 'wb') as f:
                f.write(comm.encode() + b'\0')
            with open(os.path.join(d, 'environ'), 'wb') as f:
                f.write(b''.join(f'{k}={v}'.encode() + b'\0' for k, v in env.items()))
        return proc

    def decide_in(self, proc, **event):
        self.config(repo=None, author=None)
        env = {'HOME': self.home, 'T3CODE_THREAD_ID': THREAD}
        return guard.decide(dict({'session_id': 's1', 'stop_hook_active': False}, **event), env,
                            paths=guard.Paths(env, proc=proc))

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

    def in_process_agents(self, agents, started=100):
        """A session whose in-process agents are {id: (meta file entries, seconds since it last wrote)}, under a Claude
        Code process that started `started` seconds ago: (its /proc, its transcript)."""
        session = os.path.join(self.root, 'project', 's1')
        os.makedirs(os.path.join(session, 'subagents'))
        now = time.time()
        for ref, (meta, age) in agents.items():
            path = self.agent_meta(ref)
            with open(path, 'w') as f:
                json.dump(dict({'requestShape': 'background'}, **meta), f)
            os.utime(path, (now - age,) * 2)
        open(session + '.jsonl', 'w').close()
        top = {'T3CODE_THREAD_ID': THREAD}
        return self.fake_proc([(900, 'sh', dict(top, CLAUDECODE='1')), (903, 'claude', top),
                               (904, 'node-MainThread', {})], started=now - started), session + '.jsonl'

    def agent_meta(self, ref):
        return os.path.join(self.root, 'project', 's1', 'subagents', f'agent-{ref}.meta.json')

    def assert_no_longer_runs(self, out, ref):
        self.assertIn(f'bg {ref} is an in-process agent of this session that no longer runs', (out or {}).get('reason', ''))

    def test_a_bg_wake_naming_an_in_process_agent_lives_while_it_runs_in_this_process(self):
        proc, transcript = self.in_process_agents(
            {'a1running': ({}, 0), 'a2restart': ({}, 1000), 'a3finished': ({'finished': True}, 0)})
        self.ledger('- [ ] read the lens | wake: bg:a1running\n')
        self.assertIsNone(self.decide_in(proc, transcript_path=transcript))
        self.ledger('- [ ] read the lens | wake: bg:a1running\n- [ ] old | wake: bg:a2restart\n'
                    '- [ ] done | wake: bg:a3finished\n')
        out = self.decide_in(proc, transcript_path=transcript)
        self.assertNotIn('a1running', out['reason'])
        for ref in ('a2restart', 'a3finished'):     # written before this process started, or finished
            self.assert_no_longer_runs(out, ref)

    def test_a_stopped_in_process_agent_is_no_live_wake(self):
        agents = {'a1stopped': {'stoppedByUser': True}, 'a2swept': {'sweptByStop': True},
                  'a3both': {'stoppedByUser': True, 'sweptByStop': True}}
        proc, transcript = self.in_process_agents({ref: (meta, 0) for ref, meta in agents.items()})
        for ref in agents:
            with self.subTest(ref):
                self.ledger(f'- [ ] read the lens | wake: bg:{ref}\n')
                self.assert_no_longer_runs(self.decide_in(proc, transcript_path=transcript), ref)

    def test_an_in_process_agent_stopped_right_after_a_stop_is_no_live_wake(self):
        proc, transcript = self.in_process_agents({'a1running': ({}, 0)})
        self.ledger('- [ ] read the lens | wake: bg:a1running\n')
        self.assertIsNone(self.decide_in(proc, transcript_path=transcript))
        with open(self.agent_meta('a1running'), 'w') as f:
            json.dump({'stoppedByUser': True}, f)
        self.assert_no_longer_runs(self.decide_in(proc, transcript_path=transcript), 'a1running')

    def test_a_stopped_in_process_agent_a_process_still_names_is_no_live_wake(self):
        proc, transcript = self.in_process_agents({'a1stopped': ({'stoppedByUser': True}, 0)})
        os.makedirs(os.path.join(proc, '950'))
        with open(os.path.join(proc, '950', 'cmdline'), 'wb') as f:
            f.write(b'tail\0-f\0/tmp/tasks/a1stopped.output\0')
        self.ledger('- [ ] read the lens | wake: bg:a1stopped\n')
        self.assert_no_longer_runs(self.decide_in(proc, transcript_path=transcript), 'a1stopped')

    def test_an_end_notice_far_back_in_the_transcript_ends_an_in_process_agent(self):
        proc, transcript = self.in_process_agents({'a1ended': ({}, 0)})
        notice = json.dumps({'message': '<task-notification><task-id>a1ended</task-id></task-notification>'}) + '\n'
        with open(transcript, 'w') as f:
            f.write(notice)
            for _ in range(5):
                f.write(json.dumps({'message': 'k' * (1 << 20)}) + '\n')
        self.ledger('- [ ] read the lens | wake: bg:a1ended\n')
        self.assertIn('bg a1ended has ended and its result is in this conversation',
                      (self.decide_in(proc, transcript_path=transcript) or {}).get('reason', ''))

    def test_an_unreadable_transcript_makes_no_in_process_agent_a_live_wake(self):
        proc, transcript = self.in_process_agents({'a1running': ({}, 0)})
        self.ledger('- [ ] read the lens | wake: bg:a1running\n')
        os.unlink(transcript)
        self.assert_no_longer_runs(self.decide_in(proc, transcript_path=transcript), 'a1running')

    def test_an_in_process_agent_that_wrote_just_before_a_quick_restart_is_no_live_wake(self):
        # /proc gives the boot time in whole seconds: the computed start can be up to a second too early
        proc, transcript = self.in_process_agents({'a1before': ({}, 99.5), 'a2after': ({}, 98)}, started=100)
        self.ledger('- [ ] new | wake: bg:a2after\n')
        self.assertIsNone(self.decide_in(proc, transcript_path=transcript))
        self.ledger('- [ ] old | wake: bg:a1before\n')
        self.assert_no_longer_runs(self.decide_in(proc, transcript_path=transcript), 'a1before')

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

    def test_a_pr_cache_dated_a_few_seconds_ahead_is_used_after_a_clock_step_back(self):
        self.prs([])
        key = hashlib.sha256(b'owner/repo\0bot').hexdigest()[:16]
        cache = os.path.join(self.state, f'pr-cache-{key}.json')
        os.makedirs(self.state, exist_ok=True)
        for ahead, calls in ((3, 0), (3600, 1)):        # the clock stepped back 3 s; a cache from far ahead is not used
            with open(cache, 'w') as f:
                json.dump({'at': time.time() + ahead, 'prs': [], 'error': None}, f)
            open(self.calls, 'w').close()
            with self.subTest(ahead=ahead):
                self.assertIsNone(self.stop())
                with open(self.calls) as f:
                    self.assertEqual(len(f.readlines()), calls)

    def test_a_pr_cache_of_the_wrong_shape_is_fetched_again(self):
        self.assertIsNone(self.stop())
        with open(self.pr_cache(), 'w') as f:
            json.dump({'at': time.time(), 'prs': 'ab', 'error': None}, f)
        self.assertIsNone(self.stop())
        with open(self.calls) as f:
            self.assertEqual(len(f.readlines()), 2)

    def test_an_oversized_ledger_that_cannot_shrink_blocks_with_the_size_in_the_reason(self):
        self.ledger('note\n' * 60000 + '- [ ] late item\n')
        self.assertIn('256 KiB', self.blocked())

    def test_archiving_brings_the_last_wake_and_pr_back_into_view(self):
        self.prs([42])
        self.ledger('- [x] old work\n' * 20000 + '- [ ] merge #42 | wake: owner\n- [ ] late | wake: typo\n')
        reason = self.blocked()
        self.assertIn('ledger line 20002 "late"', reason)
        self.assertNotIn('#42', reason)
        self.assertNotIn('256 KiB', reason)

    def test_archiving_before_the_cap_preserves_open_lines_notes_and_line_numbers(self):
        path = Path(self.state, THREAD + '.md')
        self.ledger('')
        closed = b'- [x] ' + b'a' * (210 << 10) + b'\r\n'
        first, last = b'  - [ ] one | wake: owner  \r\n', b'\xff note\n- [ ] two | wake: owner'
        path.write_bytes(first + closed + last)
        self.assertIsNone(self.stop())
        self.assertEqual(path.read_bytes(), first + b'- [x]\r\n' + last)
        self.assertIsNone(self.stop())
        archive, = Path(str(path) + '.archive').glob('*.md')
        self.assertRegex(archive.name, r'^\d{4}-\d{2}-\d{2}-')
        self.assertEqual(archive.read_bytes(), b'2: ' + closed)

    def test_an_archived_acknowledgement_still_covers_a_silent_wait(self):
        self.waits([self.wait('w_cccccccccc', 'dropped')])
        self.ledger('- [x] handled w_cccccccccc\n' + '- [x] old work\n' * 20000)
        self.assertIsNone(self.stop())
        self.assertIsNone(self.stop())

    def test_an_open_appender_defers_archiving_without_orphaning_its_write(self):
        self.ledger('- [x] old work\n' * 20000)
        with open(os.path.join(self.state, THREAD + '.md'), 'a') as writer:
            self.assertIn('256 KiB', self.blocked())
            writer.write('- [ ] appended\n')
        self.assertIn('ledger line 20001 "appended"', self.blocked())

    def test_interrupted_archive_recovers_with_an_append_and_no_duplicate_history(self):
        self.ledger('- [x] old work\n' * 20000 + '- [ ] original\n')
        path = Path(self.state, THREAD + '.md')
        with mock.patch.object(os, 'ftruncate', side_effect=OSError('interrupted')):
            self.assertIn('interrupted', guard.archive.compact(str(path)))
        with path.open('a') as writer:
            writer.write('- [ ] appended\n')
        reason = self.blocked()
        self.assertIn('ledger line 20001 "original"', reason)
        self.assertIn('ledger line 20002 "appended"', reason)
        self.assertEqual(path.read_text(), '- [x]\n' * 20000 + '- [ ] original\n- [ ] appended\n')
        self.assertEqual(len(list(Path(str(path) + '.archive').glob('*.md'))), 1)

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
        self.assertLessEqual(budget, 4.5, 'without the entry\'s word, the budget of the old 5 s entry')

    def test_an_entry_that_names_its_timeout_gives_the_checks_time(self):
        # #1891: a wait list that takes 1.5 s (a loaded machine) is read, not skipped as it is under the old 5 s entry
        self.config(waitListCommand=[sys.executable, '-I', '-c',
                                     'import json, time; time.sleep(1.5); print(json.dumps({"waits": []}))'])
        self.ledger('- [ ] stuck item\n')
        for seconds, unread in ((None, True), ('60', False)):
            with self.subTest(seconds=seconds):
                out = self.stop(env={guard.SECONDS_ENV: seconds} if seconds else {})
                self.assertEqual('waits not checked' in out.get('systemMessage', ''), unread, out)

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

    def test_status_warns_when_the_watchdog_timer_is_off_or_lingering_is_off(self):
        env = dict(self.env, USER='orch')
        paths = guard.Paths(env)
        paths.system_unit_dir = os.path.join(self.root, 'etc-systemd-user')
        paths.linger_dir = os.path.join(self.root, 'linger')
        os.makedirs(paths.linger_dir)
        warns = guard.status(env, paths=paths)['watchdog']['warnings']
        self.assertEqual(len(warns), 2, warns)
        self.assertIn('turn-end-guard-watchdog.timer is not enabled', warns[0])
        self.assertIn('lingering is off for orch', warns[1])
        wants = os.path.join(self.home, '.config', 'systemd', 'user', 'timers.target.wants')
        os.makedirs(wants)
        os.symlink('/etc/systemd/user/turn-end-guard-watchdog.timer',
                   os.path.join(wants, 'turn-end-guard-watchdog.timer'))
        open(os.path.join(paths.linger_dir, 'orch'), 'w').close()
        self.assertIn('has not run in the last 10 minutes', guard.status(env, paths=paths)['watchdog']['warnings'][0])
        os.makedirs(self.state, exist_ok=True)
        open(paths.watchdog_lock(), 'w').close()                # a run just now
        self.assertEqual(guard.status(env, paths=paths)['watchdog']['warnings'], [])

    # -- work still owed, named only in the final reply ----------------------------------------------------------

    OWED = 'Merged #40.\n\nI still need to send this to the reviewer, and the release notes are still to do.'

    def test_a_reply_naming_owed_work_with_nothing_live_blocks_once(self):
        reason = self.blocked(reply=self.OWED)
        self.assertIn('your final reply says work is still owed ("I still need to send this to the reviewer', reason)
        self.assertIsNone(self.stop(active=True, reply=self.OWED), 'asked once: the next stop goes through')
        self.assertIn('still owed', self.blocked(active=False, reply=self.OWED), 'a new turn asks again')
        self.ledger('- [ ] a thing with no wake\n')                  # blocked by the ledger, owed was asked
        reason = self.blocked(active=True, reply=self.OWED)
        self.assertNotIn('still owed', reason)

    def test_owed_work_with_a_live_wake_stops(self):
        self.ledger('- [ ] send to the reviewer | wake: agent:writer-1\n')
        self.assertIsNone(self.stop(reply=self.OWED))
        self.ledger('')
        self.waits([self.wait('w_aaaaaaaaaa', 'waiting')])
        self.assertIsNone(self.stop(reply=self.OWED))
        self.waits([])
        self.spawn('arm-pr-test', '--pr', '40')
        self.assertIsNone(self.stop(reply=self.OWED))

    def test_owed_phrases_outside_the_reply_proper_never_block(self):
        for reply in ('All done.\nStill waiting on you:\n- I still need your token\n- TODO: pick a name\n\nThanks.',
                      '> I still need to send this\n\nSent it.',
                      'Fixed the `TODO` marker.\n```\n# TODO later\n```',
                      'Nothing is still to do. Owed: none.',
                      "I'll check next week if the owner asks."):
            with self.subTest(reply=reply):
                self.assertIsNone(self.stop(reply=reply))
        self.assertIn('still owed', self.blocked(reply="Opened #41. I'll merge it next."))

    def test_an_owner_list_runs_to_the_next_heading_and_questions_are_never_owed(self):
        for reply in ("Still waiting on you:\n\n- whether I'll merge #13 next\n\n- do I still need to rebase #14?",
                      'Merged #12.\n\n**Waiting on you:**\n- the token\n\n  I still need it before I can push.\n',
                      'Open questions for you:\n1. the name\n\n2. TODO: pick one\n',
                      '## Still waiting on you\n\n- the go-ahead: then I still need to merge #13\n',
                      'Done. Do I still need to rebase #14?'):
            with self.subTest(reply=reply):
                self.assertIsNone(self.stop(reply=reply))
        reply = 'Waiting on you:\n- the token\n\n## Next\n\nI still need to push #15.'
        self.assertIn('("I still need to push #15.")', self.blocked(reply=reply), 'a heading ends the owner list')
        self.config(ownerHeadings=['Your call'])
        self.assertIsNone(self.stop(active=False, reply='**Your call:**\n- a\n\n- I still need to ask for the token'))
        reply = 'Waiting on you:\n- I still need to ask for the token'
        self.assertIn('still owed', self.blocked(active=False, reply=reply), 'the list replaces the default one')

    def test_an_owner_block_ends_at_the_first_plain_paragraph_and_starts_only_at_a_line_start(self):
        for reply, line in (('Merged #12.\n\nStill waiting on you:\n- approve #13?\n\nI still need to send the notes',
                             'I still need to send the notes'),
                            ("Still waiting on you:\n- approve #13\n\nNext I'll post the release notes.",
                             "Next I'll post the release notes."),
                            ('Merged #12. Waiting on you: nothing.\n\nI still need to post the release notes.',
                             'I still need to post the release notes.'),
                            ('**Waiting on you:** none\nI still need to push #15.', 'I still need to push #15.'),
                            ('Merged #12. Still waiting on you:\n- the token\n- TODO: pick a name',
                             '- TODO: pick a name')):
            with self.subTest(reply=reply):
                self.assertIn(f'("{line}', self.blocked(reply=reply))

    def test_reports_quotes_and_indented_code_are_not_owed_and_a_negation_must_govern_the_promise(self):
        for reply in ('Ledger: owed items closed, all done.', 'The reviewer owed me a reply; it came in.',
                      'Removed the TODO from guard.py.', "Yesterday I said I'll merge it next; it is merged now.",
                      'He wrote "I still need to push it" before he pushed it.',
                      'The log:\n\n    TODO: fix\n    I still need to send it\n\nAll done.',
                      'There is nothing I still need to do.', "I don't think I still need to rebase #14."):
            with self.subTest(reply=reply):
                self.assertIsNone(self.stop(reply=reply))
        for reply, line in (('No CI yet, so I still need to push the fix.', 'No CI yet, so I still need to push'),
                            ('I still need to merge #12, not #13.', 'I still need to merge #12, not #13.'),
                            ('Done:\n- TODO: send the notes', '- TODO: send the notes'),
                            ('The release notes are still owed.', 'The release notes are still owed.'),
                            ('Owed: the notes for #12.', 'Owed: the notes for #12.'),
                            ('- a list item\n\n    I still need to send it', 'I still need to send it')):
            with self.subTest(reply=reply):
                self.assertIn(f'("{line}', self.blocked(reply=reply))

    def test_a_negation_or_question_of_another_clause_and_as_planned_do_not_hide_a_promise(self):
        for reply in ('Once CI is no longer red I still need to merge #12.',
                      "Since #13 can't land before #12 I still need to merge #12 first.",
                      "As planned I'll merge #12 next.", 'I still need to merge #12 after CI - ok?',
                      "Next: I'll merge #12.", "Next: I'll merge #12?", "I'll merge #12 next?"):
            with self.subTest(reply=reply):
                self.assertIn(f'("{reply}', self.blocked(reply=reply))
        for reply in ('Do I still need to rebase #14? Probably not.', 'What is still to do?',
                      "I'm not sure I still need to rebase.", "If I still need to rebase, I'll say so.",
                      'The reviewer wrote that I still need to push it.', 'Question: do I still need to rebase #14?'):
            with self.subTest(reply=reply):
                self.assertIsNone(self.stop(reply=reply))

    def test_the_reply_is_read_from_the_transcript_when_the_event_lacks_it(self):
        transcript = os.path.join(self.root, 't.jsonl')
        entries = [{'type': 'user', 'message': {'role': 'user', 'content': 'go'}},
                   {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Done with #40.'}]}},
                   {'type': 'system', 'content': 'note'},
                   {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Next I\'ll post it.'}]}}]
        with open(transcript, 'w') as f:
            f.write('\n'.join(json.dumps(e) for e in entries) + '\n')
        self.assertIn('("Next I\'ll post it.")', self.blocked(transcript=transcript))

    def test_a_let_through_stop_records_when_the_turn_ended(self):
        self.assertIsNone(self.stop(transcript='/t.jsonl'))
        with open(os.path.join(self.state, THREAD + '.stop.json')) as f:
            rec = json.load(f)
        self.assertEqual((rec['session'], rec['transcript']), ('s1', '/t.jsonl'))
        self.assertLess(abs(rec['at'] - time.time()), 30)


if __name__ == '__main__':
    unittest.main()
