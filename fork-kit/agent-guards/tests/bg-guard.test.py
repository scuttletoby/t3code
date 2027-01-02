"""Tests of fork-kit/agent-guards/bin/bg-guard (Stop hook: block a stop while a Bash command the agent started in
the background still runs, at most maxBlocks times per session). The hook runs under a stand-in parent named
`claude` (a copy of /bin/sh) that starts a command looking like a Claude Code Bash tool command in the background,
as agent_guards.check does. Each test has its own HOME and state folder.

  python3 -I -B fork-kit/agent-guards/tests/bg-guard.test.py
"""
import itertools, json, os, shutil, subprocess, sys, tempfile, threading, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

HOOK = 'bg-guard'
# The hook starts once the command has written a line to `ready` from past its exec: before the exec, its /proc
# cmdline is the stand-in's script, which also holds the snapshot marker (the guard then named the script, #2506).
BUSY = ("sh -c 'echo >&3; sleep 30; true' shell-snapshots/snapshot-bg-test >{out} 2>&1 3>{ready} & B=$!; "
        'read _ <{ready}; ')


def result(text, **record):
    """A transcript line with a tool's result, as Claude Code writes it."""
    return json.dumps({'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': text}]}, **record}) + '\n'


def started(tid, text='Command running in background with ID: {}. Output is being written to: tasks/{}.output.',
            own=True):
    """The result of a call that started `tid` in the background. A subagent's transcript has no toolUseResult."""
    return result(text.format(tid, tid), **({'toolUseResult': {'stdout': '', 'backgroundTaskId': tid}} if own else {}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='bg-guard-test-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        self.claude = os.path.join(self.tmp, 'claude')
        shutil.copy('/bin/sh', self.claude)
        self.machine = fx.NO_MACHINE
        self.state = os.path.join(self.home, '.local', 'state', 'bg-guard')
        self.runs = itertools.count()

    def stop(self, sid='s1', busy=True, parent=True, event=None, out='/dev/null'):
        """One Stop hook run; (code, stdout, stderr). `out`: where the background command writes (Claude Code: its
        task's …/tasks/<id>.output)."""
        ev = json.dumps(event if event is not None else {'hook_event_name': 'Stop', 'session_id': sid})
        argv = [sys.executable, '-I', '-B', '-c', fx.RUNNER, fx.LIB, self.machine, str(os.geteuid()),
                os.path.join(fx.BIN, HOOK)]
        env = dict(os.environ, HOME=self.home, BG_EVENT=ev, BG_PY=argv[0], BG_RUNNER=argv[4], BG_LIB=argv[5],
                   BG_MACHINE=argv[6], BG_UID=argv[7], BG_HOOK=argv[8])
        if not parent:      # no `claude` above it, also when an agent runs this test
            return fx.run_hook(HOOK, ev, self.machine, env=env, parent=None)
        # a simple command in a pipeline: the shell forks and execs it, so the hook's parent is `claude`
        script = (self.busy(out) if busy else '') + 'printf "%s" "$BG_EVENT" | "$BG_PY" -I -B -c "$BG_RUNNER" "$BG_LIB" ' \
            '"$BG_MACHINE" "$BG_UID" "$BG_HOOK"; r=$?; ' \
            + ('kill $B 2>/dev/null; ' if busy else '') + 'exit $r'
        return self.under_claude(script, env)

    def busy(self, out='/dev/null'):
        """The script's start that runs the background command (see BUSY)."""
        ready = os.path.join(self.tmp, f'ready-{next(self.runs)}')
        os.mkfifo(ready)
        return BUSY.format(out=out, ready=ready)

    def under_claude(self, script, env):
        """`script` run by the stand-in `claude`, in a process group of its own, ended whole afterwards."""
        p = subprocess.Popen([self.claude, '-c', script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=env, start_new_session=True)
        try:
            out, err = p.communicate(timeout=60)
        finally:
            try:
                os.killpg(p.pid, 9)
            except OSError:
                pass
        return subprocess.CompletedProcess(p.args, p.returncode, out, err)

    def assert_blocked(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('still running', out['reason'])
        self.assertIn("sleep 30; true", out['reason'])      # it names the command

    def assert_passed(self, r):
        self.assertEqual((r.returncode, r.stdout), (0, ''), r.stderr)


class Stop(Base):
    def test_a_background_command_blocks_none_passes(self):
        self.assert_blocked(self.stop())
        self.assert_passed(self.stop(busy=False))

    def session(self, sid='s1'):
        """A session with an in-process subagent: (its Stop event, its folder of task output files). Its transcript
        has the start of the background command bown1."""
        tasks, session = os.path.join(self.tmp, 'tmp', sid, 'tasks'), os.path.join(self.tmp, 'project', sid)
        os.makedirs(tasks)
        os.makedirs(os.path.join(session, 'subagents'))
        open(os.path.join(session, 'subagents', 'agent-a1.jsonl'), 'w').close()
        with open(session + '.jsonl', 'w') as f:
            f.write(started('bown1'))
        return {'hook_event_name': 'Stop', 'session_id': sid, 'transcript_path': session + '.jsonl'}, tasks

    def test_a_command_of_an_in_process_subagent_does_not_block(self):
        ev, tasks = self.session()
        child, agent = os.path.join(tasks, 'bchild7.output'), os.path.join(self.tmp, 'project', 's1', 'subagents',
                                                                           'agent-a1.jsonl')
        os.unlink(agent)
        self.assert_blocked(self.stop(event=ev, out=child))          # no subagent yet: an unknown id still counts
        open(agent, 'w').close()
        self.assert_passed(self.stop(event=ev, out=child))
        self.assert_blocked(self.stop(event=ev, out=os.path.join(tasks, 'bown1.output')))   # its own command
        self.assert_blocked(self.stop(event=dict(ev, transcript_path=ev['transcript_path'] + '.gone'), out=child))

    def test_only_the_result_of_its_own_call_makes_a_command_the_sessions(self):
        """#3443: an id that the session's transcript only quotes is not the session's own command."""
        ev, tasks = self.session()
        B, parent = fx.load_hook(HOOK), ev['transcript_path']
        agent = os.path.join(self.tmp, 'project', 's1', 'subagents', 'agent-a1.jsonl')
        timeout = ('Command did not complete within its 120s timeout and was moved to the background (ID: {}). Output '
                   'is being written to: tasks/{}.output.')
        notice = json.dumps({'type': 'queue-operation', 'operation': 'enqueue', 'content':
                             '<task-notification>\n<task-id>bother2</task-id>\n<summary>Background command "cat '
                             'tasks/bchild7.output" completed</summary>'}) + '\n'
        sentence = 'Command running in background with ID: bchild7. Output'
        lookup = result('tasks/bchild7.output', toolUseResult={'stdout': 'tasks/bchild7.output'})
        quoted = result(sentence, toolUseResult={'stdout': sentence})
        summary = json.dumps({'type': 'user', 'isCompactSummary': True, 'message': {
            'role': 'user', 'content': 'bchild7 still runs'}}) + '\n'

        def write(path, text):
            with open(path, 'w') as f:
                f.write(text)

        # a real stop: the notice alone does not hold it, the session's own start does
        write(parent, notice)
        self.assert_passed(self.stop(event=ev, out=os.path.join(tasks, 'bchild7.output')))
        write(parent, notice + started('bchild7'))
        self.assert_blocked(self.stop(event=ev, out=os.path.join(tasks, 'bchild7.output')))

        B.task_id = lambda pid, session: 'bchild7'
        childs = {7}
        background, moved = started('bchild7', own=False), started('bchild7', 'out\n' + timeout, own=False)
        by_person = started('bchild7', 'Command was manually backgrounded by user with ID: {}. Output: {}', own=False)
        at_most = started('bchild7', 'Command was moved to the background (ID: {}) after running for 600s. {}',
                          own=False)
        for name, own, child, want in (
                ('a lookup of a command a child started', lookup, background, childs),
                ('of one a timeout moved', lookup, moved, childs),
                ('of one the person moved', lookup, by_person, childs),
                ('of one the longest foreground time moved', lookup, at_most, childs),
                ('a quoted start', quoted, background, childs),
                ("a compaction's summary that names a child's", summary, background, childs),
                ('a half line', notice + lookup[:-9], background, childs),
                ('its own, moved by a timeout', started('bchild7', 'out\n' + timeout), '', set()),
                ('its own, before a compaction', started('bchild7') + summary + notice, '', set()),
                ('its own, which a child quotes', started('bchild7'), background, set()),
                ('a result of a kind it does not know', result('went on as bchild7'), '', set()),
                ('a summary, and the start is in no file', summary, '', set()),
                ('a half line, and the start is in no file', started('bchild7')[:-9], '', set()),
                ('an empty transcript', '', '', childs)):
            with self.subTest(name):
                write(parent, own)
                write(agent, child)
                self.assertEqual(B.subagents_commands([(7, 'x')], parent), want)
                self.assertEqual(B.subagents_commands([(7, 'x')], parent), want)      # again: the same answer
        write(parent, lookup)
        os.unlink(agent)
        os.mkdir(agent)                                              # a child's transcript it cannot read: it counts
        self.assertEqual(B.subagents_commands([(7, 'x')], parent), set())

    def test_a_command_started_before_clear_blocks(self):
        # /clear starts a new transcript, which does not name the commands that run on from the old session
        _, before = self.session('s0')
        ev, _ = self.session('s1')
        self.assert_blocked(self.stop(event=ev, out=os.path.join(before, 'bold3.output')))

    def test_at_most_max_blocks_per_session(self):
        for _ in range(3):
            self.assert_blocked(self.stop())
        self.assert_passed(self.stop())
        self.assert_blocked(self.stop(sid='s2'))          # each session counts its own
        self.machine = fx.machine_file(self.tmp, {'bgGuard': {'maxBlocks': 5}})
        self.assert_blocked(self.stop())                   # a higher limit from the machine file
        self.machine = fx.machine_file(self.tmp, {'bgGuard': {'maxBlocks': 1}})
        self.assert_passed(self.stop(sid='s2'))

    def test_listed_sessions_are_never_blocked(self):
        listed = os.path.join(self.tmp, 'sessions.txt')
        with open(listed, 'w') as f:
            f.write('# orchestrators\ns-orch\n\n')
        self.machine = fx.machine_file(self.tmp, {'bgGuard': {'skipSessionsFiles': [
            listed, os.path.join(self.tmp, 'not-there.txt'), '~/also-not-there.txt']}})
        self.assert_passed(self.stop(sid='s-orch'))
        self.assert_blocked(self.stop(sid='s1'))          # a missing file skips no one
        self.assert_blocked(self.stop(sid='# orchestrators'))

    def test_no_claude_parent_or_no_session_passes(self):
        self.assert_passed(self.stop(parent=False))
        self.assert_passed(self.stop(sid=''))
        self.assert_passed(self.stop(event={'hook_event_name': 'Stop'}))

    def test_a_state_folder_it_cannot_write_blocks_no_stop(self):
        with open(os.path.join(self.tmp, 'a-file'), 'w') as f:
            f.write('x')
        self.machine = fx.machine_file(self.tmp, {'bgGuard': {'stateDir': os.path.join(self.tmp, 'a-file', 'x')}})
        self.assert_passed(self.stop())

    def test_an_odd_session_id_stays_in_the_state_folder(self):
        self.assert_blocked(self.stop(sid='../../escape'))
        self.assertEqual(os.listdir(self.state), ['escape.count'])

    def test_odd_input_passes(self):
        for text in ('', 'not json', '[]'):
            with self.subTest(text):
                r = fx.run_hook(HOOK, text, env=dict(os.environ, HOME=self.home))
                self.assert_passed(r)


class Marker(Base):
    """#2381: a reply that starts with T3's handoff marker outside T3's handoff request turn is blocked once."""
    M = '[T3 handoff notes]'

    def turn(self, prompt, reply, *between):
        path = os.path.join(self.tmp, 'session.jsonl')
        rows = [{'type': 'user', 'message': {'role': 'user', 'content': 'earlier'}},
                {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'ok'}]}},
                {'type': 'user', 'message': {'role': 'user', 'content': prompt}},
                *between,
                {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': reply}]}}]
        with open(path, 'w') as f:
            f.write(''.join(json.dumps(r) + '\n' for r in rows))
        return {'hook_event_name': 'Stop', 'session_id': 's1', 'transcript_path': path}

    def test_marker_outside_a_handoff_turn_blocks_once(self):
        tool = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': 'x'}]}}
        meta = {'type': 'user', 'isMeta': True, 'message': {'content': 'reminder'}}
        ev = self.turn('How is the build going?', f'{self.M}\nGoal: ship X.', tool, meta)
        r = self.stop(busy=False, event=ev)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out['decision'], 'block')
        self.assertIn('not T3\'s handoff request', out['reason'])
        self.assert_passed(self.stop(busy=False, event=dict(ev, stop_hook_active=True)))

    def test_notes_asked_by_a_refused_call_pass_and_a_quote_of_it_does_not(self):
        """#3250: T3 moves a long turn by refusing its tool calls; the refusal asks for the notes."""
        said = f'PreToolUse:Read hook error: T3 did not run this.\n\nStart the reply with this line, alone: {self.M}'
        call = lambda **more: {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': said, **more}]}}
        notes = ('Read the parts.', f'{self.M}\nRead 1 to 4.')
        self.assert_passed(self.stop(busy=False, event=self.turn(*notes, call(is_error=True))))
        r = self.stop(busy=False, event=self.turn(*notes, call()))
        self.assertEqual(json.loads(r.stdout)['decision'], 'block', r.stderr)

    def test_the_handoff_turn_and_normal_replies_pass(self):
        ask = f'T3 is about to move this thread.\n\nStart your reply with this line, alone: {self.M}'
        feedback = {'type': 'user', 'message': {'content': 'Stop hook feedback: a background command runs'}}
        for ev in (self.turn(ask, f'{self.M}\nGoal: ship X.'),
                   self.turn(ask, f'{self.M}\nGoal: ship X.', feedback),
                   self.turn('How is it going?', 'Fine, the build is green.'),
                   {'hook_event_name': 'Stop', 'session_id': 's1', 'transcript_path': '/nonexistent'}):
            with self.subTest(ev.get('transcript_path')):
                self.assert_passed(self.stop(busy=False, event=ev))


class UnderAnAgent(Base):
    """config.test.py failed 4 of 15 when an agent ran the suites with another command of its own in the background:
    the shared fixture ran each hook as a child of the test, so bg-guard walked up to that agent's Claude Code, found
    the other command and blocked. Here the tests themselves run under such an agent (the stand-in `claude` with a
    background command): a hook run as the fixture once ran it blocks; the fixture's runs now never see that agent."""

    CHILD = '''import json, os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import guards_fixture as fx
ev = {"hook_event_name": "Stop", "session_id": "under-an-agent"}
old = subprocess.run([sys.executable, "-I", "-B", "-c", fx.RUNNER, fx.LIB, fx.NO_MACHINE, str(os.geteuid()),
                      os.path.join(fx.BIN, "bg-guard")], input=json.dumps(ev), capture_output=True, text=True,
                     timeout=60)
runs = [old] + [fx.run_hook("bg-guard", ev, parent=p) for p in ("claude", None)]
print(json.dumps([[r.returncode, r.stdout, r.stderr] for r in runs]))
'''

    def test_the_fixtures_hook_runs_never_see_the_agent_that_runs_the_tests(self):
        script = self.busy() + '"$BG_PY" -I -B -c "$BG_CHILD" "$BG_TESTS"; r=$?; kill $B 2>/dev/null; exit $r'
        env = dict(os.environ, HOME=self.home, BG_PY=sys.executable, BG_CHILD=self.CHILD,
                   BG_TESTS=os.path.dirname(os.path.abspath(__file__)))
        r = self.under_claude(script, env)
        self.assertEqual(r.returncode, 0, r.stderr)
        old, standin, orphan = (subprocess.CompletedProcess([], *x) for x in json.loads(r.stdout))
        self.assert_blocked(old)              # the agent and its background command are there
        self.assert_passed(standin)
        self.assert_passed(orphan)


class Count(Base):
    """count_block itself: the lock, and a count file that is garbled."""

    def setUp(self):
        super().setUp()
        self.g = fx.load_hook(HOOK)
        self.c = {'skipSessionsFiles': [], 'maxBlocks': 3, 'stateDir': self.state}

    def test_two_at_once_count_two(self):
        results, start = [], threading.Barrier(12)

        def one():
            start.wait()
            results.append(self.g.count_block(self.c, 'same'))
        threads = [threading.Thread(target=one) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(results), [False] * 9 + [True] * 3)
        with open(os.path.join(self.state, 'same.count')) as f:
            self.assertEqual(f.read(), '3')

    def test_a_garbled_count_starts_again(self):
        os.makedirs(self.state)
        for text in ('garbled', '', '\0\0'):
            with self.subTest(text):
                with open(os.path.join(self.state, 'g.count'), 'w') as f:
                    f.write(text)
                self.assertTrue(self.g.count_block(self.c, 'g'))
                with open(os.path.join(self.state, 'g.count')) as f:
                    self.assertEqual(f.read(), '1')


if __name__ == '__main__':
    unittest.main()
