"""agent_guards.wiring and agent_guards.check: the settings entries of the kit's hooks, run as Claude Code runs them
(`/bin/sh -c COMMAND`, the event on stdin). A missing or failing actions-disable-guard refuses (exit 2) and says so;
the other hooks then let the call run (exit 1) and say so. `agent-guards check` passes on the kit's own entries and
names a hook that is missing, broken or not wired. The hooks run from a folder of stand-ins that read no machine
file (their defaults), with HOME in a temporary folder and without the runner's FACTS_DIRS, so nothing of the machine
is read or changed.

  python3 -I -B fork-kit/agent-guards/tests/wiring.test.py
"""
import io, json, os, shutil, stat, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402
from guards_fixture import wiring  # noqa: E402
from agent_guards import check, issuedup, jobrules, leak  # noqa: E402

RUNS_JOBS = jobrules.runs_jobs

BASH = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'session_id': 's'}
STAND_IN = '''import runpy, sys
sys.path.insert(0, {lib!r})
from agent_guards import config
config.MACHINE_PATH, config.OWNER_UID = {machine!r}, {uid}
sys.argv = [{hook!r}] + sys.argv[1:]
runpy.run_path({hook!r}, run_name='__main__')
'''


class Entries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='agent-guards-wiring-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, 'bin')
        os.makedirs(self.bin)
        self.machine = fx.own_machine(self.tmp)   # the built-in defaults, without the machine's own pattern file
        for hook in wiring.HOOKS:      # each one: the kit's hook with the built-in defaults
            self.stand_in(hook)
        self.home = os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        # an overseer session's marker: overseer-guard's entry runs its hook only with it
        self.env = dict(os.environ, HOME=self.home, T3CODE_THREAD_ROLE='overseer')
        self.settings = {'hooks': wiring.hooks(self.bin, sys.executable)}

    def stand_in(self, hook, text=None):
        with open(os.path.join(self.bin, hook), 'w') as f:
            f.write(text if text is not None else STAND_IN.format(
                lib=fx.LIB, machine=self.machine, uid=os.geteuid(), hook=os.path.join(fx.BIN, hook)))

    def sh(self, hook, event, command=None, timeout=60):
        cmd = command or wiring.command(hook, self.bin, sys.executable)
        return subprocess.run(['/bin/sh', '-c', cmd], input=json.dumps(event), capture_output=True, text=True,
                              timeout=timeout, env=self.env, cwd=self.tmp)

    def test_the_entries_are_the_ones_settings_had(self):
        self.assertEqual(sorted((e, x.get('matcher') or '', [h['timeout'] for h in x['hooks']])
                                for e, xs in wiring.hooks().items() for x in xs),
                         sorted([('PreToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', [60]),   # memory-index-guard
                                 ('PreToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', [60]),   # budgeted-files-guard
                                 ('PreToolUse', 'Bash|Monitor', [600]),
                                 ('PreToolUse', 'Bash|Monitor', [60]),
                                 ('PreToolUse', 'Bash|Monitor', [600]),   # leak-guard: a big push is read whole
                                 ('PreToolUse', 'Bash|Monitor|Read|Grep', [60]),   # rule-guard (#1220, #870)
                                 ('PreToolUse', issuedup.TOOL_MATCHER, [60]),   # rule-guard (#1769)
                                 ('PreToolUse', wiring.LOAD_GATE_MATCHER, [60]),   # rule-guard (loadGate, #2387)
                                 ('PreToolUse', 'Bash|Monitor', [60]),   # issues-named-guard (#2484)
                                 ('PreToolUse', wiring.PR_BODY_MATCHER, [60]),
                                 ('PreToolUse', issuedup.TOOL_MATCHER, [60]),   # issues-named-guard (#3435)
                                 ('PreToolUse', wiring.REVIEW_START_MATCHER, [60]),   # review-guard (owner 12-19)
                                 ('PreToolUse', wiring.USAGE_GUARD_MATCHER, [600]),   # usage-guard (Agent|Task + MCP)
                                 ('PreToolUse', leak.POST_TOOLS_MATCHER, [600]),
                                 ('PreToolUse', 'Bash', [60]), ('PreToolUse', 'Read', [60]),
                                 ('PreToolUse', '', [60]), ('PostToolUse', '', [60]),   # overseer-guard
                                 ('PostToolUseFailure', '', [60]),
                                 ('PostToolUseFailure', 'Write|Edit|MultiEdit|Bash|Monitor', [60]),
                                 ('PermissionDenied', 'Write|Edit|MultiEdit|Bash|Monitor', [60]),
                                 ('PostToolBatch', '', [60]), ('Stop', '', [60]), ('Stop', '', [60]),
                                 ('SessionEnd', '', [60]),
                                 ('PostToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', [60]),
                                 ('PostToolUse', 'Read|Grep|Glob|LS|NotebookRead|Bash', [60]),
                                 ('PostToolUse', 'Write|Edit|MultiEdit|Bash|Monitor', [60]),   # budgeted-files-guard
                                 ('UserPromptSubmit', '', [60, 60]), ('Stop', '', [60, 60, 60]),
                                 ('SessionStart', '', [60, 60]), ('SessionStart', '', [60]),   # overseer-guard
                                 ('PreCompact', '', [60])]))
        for _e, _m, cmd in wiring.commands_in({'hooks': wiring.hooks()}):
            self.assertIn('/usr/local/bin/', cmd)
            fast = any(f'g=/usr/local/bin/{h};' in cmd for h in wiring.FAST_HOOKS)
            self.assertIn('/usr/bin/python3 -IBS ${f:+"$f"} "$g"' if fast else '/usr/bin/python3 -IB "$g"', cmd)
            self.assertEqual('f=/usr/local/bin/agent-guards-fast; [ -r "$f" ] && [ -s "$f" ] || f=; ' in cmd, fast)
        self.assertTrue(wiring.ours(json.loads(wiring.drop_in_text())))
        self.assertFalse(wiring.ours({'hooks': wiring.hooks(), 'permissions': {}}))
        self.assertFalse(wiring.ours({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/other'}]}]}}))
        self.assertFalse(wiring.ours({'hooks': {}}))
        env = {'API_TIMEOUT_MS': '180000'}
        self.assertEqual(json.loads(wiring.drop_in_text(env=env)), {'hooks': wiring.hooks(), 'env': env})
        self.assertEqual(json.loads(wiring.drop_in_text(env={})), {'hooks': wiring.hooks()})
        self.assertTrue(wiring.ours(json.loads(wiring.drop_in_text(env=env))))
        self.assertFalse(wiring.ours({'hooks': wiring.hooks(), 'env': {'X': 1}}))       # only text values
        self.assertFalse(wiring.ours({'hooks': wiring.hooks(), 'env': ['X=1']}))
        self.assertFalse(wiring.ours({'env': env}))
        # lens B nit: a command that only names a kit hook somewhere is not the kit's
        other = {'type': 'command', 'command': 'echo /usr/local/bin/bg-guard; g=/usr/local/bin/bg-guard; x'}
        self.assertFalse(wiring.ours({'hooks': {'Stop': [{'hooks': [other]}]}}))
        self.assertFalse(wiring.ours({'hooks': {'Stop': [{'hooks': [
            {'type': 'command', 'command': 'g=/usr/local/bin/bg-guard-old; exec x'}]}]}}))

    def test_every_tool_that_runs_shell_text_is_matched(self):
        """Lens B major: Monitor runs shell text like Bash; a guard wired for Bash only let it through."""
        for event, hook in (('PreToolUse', 'actions-disable-guard'), ('PreToolUse', 'capacity-pipe-guard'),
                            ('PostToolUse', 'memory-index-guard')):
            for tool in ('Bash', 'Monitor'):
                with self.subTest(hook=hook, tool=tool):
                    self.assertIsNotNone(wiring.find({'hooks': wiring.hooks()}, hook, event, tool))
        self.assertIsNone(wiring.find({'hooks': wiring.hooks()}, 'actions-disable-guard', 'PreToolUse', 'Read'))
        for tool in ('Agent', 'Task', 'mcp__t3-code__delegate_task', 'mcp__t3-code__t3_thread_launch',
                     'mcp__t3-code__create_threads'):
            with self.subTest(usage_guard=tool):
                self.assertIsNotNone(wiring.find({'hooks': wiring.hooks()}, 'usage-guard', 'PreToolUse', tool))
        for tool in ('TaskCreate', 'Bash', 'Read'):
            with self.subTest(usage_guard_skip=tool):
                self.assertIsNone(wiring.find({'hooks': wiring.hooks()}, 'usage-guard', 'PreToolUse', tool))

    def test_matches_reads_the_matcher_as_claude_code_does(self):
        for matcher, tool, want in ((None, 'Monitor', True), ('', 'Monitor', True), ('*', 'Monitor', True),
                                    ('Bash', 'Monitor', False), ('Bash|Monitor', 'Monitor', True),
                                    ('Bash|Monitor', 'Mon', False), ('Mon.*', 'Monitor', True),
                                    ('(', 'Monitor', False), ('Bash', None, True)):
            with self.subTest(matcher=matcher, tool=tool):
                self.assertEqual(wiring.matches(matcher, tool), want)

    def test_the_closed_hook_blocks_on_a_timeout(self):
        """Lens B minor: Claude Code lets the call run when a hook times out, unless the entry says
        "onFailure": "block". The closed hook says it; the open ones do not."""
        for _event, entries in wiring.hooks().items():
            for e in entries:
                for h in e['hooks']:
                    closed = any(f'/{c};' in h['command'] for c in wiring.CLOSED)
                    self.assertEqual(h.get('onFailure'), 'block' if closed else None, h['command'])
                    # #1891: a closed hook is told its timeout, so its own budget always fits the entry it runs under
                    self.assertEqual(f'{wiring.SECONDS_ENV}={h["timeout"]} ' in h['command'], closed, h['command'])

    def test_find_matches_whole_names_only(self):
        s = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/my-bg-guard-2'},
                                           {'type': 'command', 'command': 'bg-guard 2>/dev/null || true'}]}]}}
        self.assertEqual(wiring.find(s, 'bg-guard', 'Stop'), 'bg-guard 2>/dev/null || true')
        self.assertIsNone(wiring.find(s, 'bg-guard', 'PreToolUse'))
        self.assertIsNone(wiring.find({'hooks': {'Stop': 'x'}}, 'bg-guard', 'Stop'))
        self.assertIsNone(wiring.find(None, 'bg-guard', 'Stop'))

    def test_a_present_hook_answers_through_its_entry(self):
        r = self.sh('actions-disable-guard', dict(BASH, tool_input={'command': 'gh workflow disable 1 -R a/b'}))
        self.assertEqual(fx.answer(r), 'refused', r.stderr)
        r = self.sh('actions-disable-guard', BASH)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        r = self.sh('capacity-pipe-guard', dict(BASH, tool_input={'command': 't3-capacity 1 | tail'}))
        self.assertEqual(r.returncode, 2)
        self.assertIn('Refused by capacity-pipe-guard', r.stderr)

    def test_a_missing_hook_fails_its_way_and_says_so(self):
        for hook in wiring.HOOKS:
            with self.subTest(hook):
                os.unlink(os.path.join(self.bin, hook))
                r = self.sh(hook, BASH)
                self.assertEqual(r.returncode, 2 if hook in wiring.CLOSED else 1)
                gone = 'is missing or empty' if hook in wiring.CLOSED else 'is missing'
                self.assertIn(f'{hook}: {self.bin}/{hook} {gone}: {wiring.WHAT_IS_LOST[hook]}', r.stderr)
                self.stand_in(hook)

    def fast_stand_in(self, text=None):
        """<bin>/agent-guards-fast: the fast path with the stand-ins' config (no machine file), or that text."""
        path = os.path.join(self.bin, wiring.FAST)
        with open(path, 'w') as f:
            f.write(text if text is not None else
                    f'import sys\nsys.argv[1:1] = [{fx.LIB!r}, {self.machine!r}, "{os.geteuid()}"]\n' + fx.FAST_RUNNER)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))

    def test_the_fast_path_answers_as_the_hook_and_is_left_out_when_it_is_not_there(self):
        """#1094: with agent-guards-fast there, without it, and with an empty one (which would answer nothing and
        let every call run): the same answers."""
        cases = [('actions-disable-guard', dict(BASH, tool_input={'command': 'gh workflow disable 1 -R a/b'})),
                 ('actions-disable-guard', BASH), ('actions-disable-guard', dict(BASH, tool_input={'command': 'make'})),
                 ('capacity-pipe-guard', dict(BASH, tool_input={'command': 't3-capacity 1 | tail'})),
                 ('capacity-pipe-guard', BASH), ('memory-index-guard', dict(BASH, hook_event_name='PostToolUse'))]
        before = [(r.returncode, fx.answer(r)) for r in (self.sh(h, e) for h, e in cases)]
        self.assertEqual([a for _c, a in before], ['refused', 'passed', 'passed', 'refused', 'passed', 'passed'])
        for text in (None, ''):
            self.fast_stand_in(text)
            with self.subTest(fast='empty' if text == '' else 'there'):
                self.assertEqual([(r.returncode, fx.answer(r)) for r in (self.sh(h, e) for h, e in cases)], before)
        self.fast_stand_in('import sys\nprint("FAST", sys.argv[1:])\n')   # it is what runs, with the hook file
        r = self.sh('capacity-pipe-guard', BASH)
        self.assertEqual(r.stdout, f"FAST ['{self.bin}/capacity-pipe-guard']\n")
        self.assertNotIn('FAST', self.sh('bg-guard', BASH).stdout)   # the other hooks do not use it

    def test_a_hook_that_cannot_be_read_counts_as_missing(self):
        if os.geteuid() == 0:
            self.skipTest('root reads every file')
        os.chmod(os.path.join(self.bin, 'actions-disable-guard'), 0)
        r = self.sh('actions-disable-guard', BASH)
        self.assertEqual(r.returncode, 2)
        self.assertIn('is missing', r.stderr)

    def test_a_failing_hook_fails_its_way(self):
        """A crash, a hook cut half-way, an exit of its own: the closed one refuses, the others let it run.
        A refusal on purpose (exit 2) is no failure: every hook refuses with only its own message."""
        refusal = 'import sys\nsys.stderr.write("Refused by the stand-in\\n")\nraise SystemExit(2)\n'
        broken = {'refuses': refusal, 'crash': 'raise SystemExit(3)', 'cut half-way': 'import json\ndef main(:\n',
                  'empty': ''}
        for name, text in broken.items():
            for hook in wiring.HOOKS:
                with self.subTest(hook=hook, broken=name):
                    self.stand_in(hook, text)
                    r = self.sh(hook, BASH)
                    if name == 'refuses':
                        self.assertEqual((r.returncode, r.stderr), (2, 'Refused by the stand-in\n'))
                    elif hook in wiring.CLOSED:
                        self.assertEqual(r.returncode, 2, r.stderr)   # lens A nit: empty refuses too
                        self.assertIn('is missing or empty' if name == 'empty'
                                      else f'{hook}: the guard failed (exit', r.stderr)
                        if name != 'empty':
                            self.assertIn('the command is refused', r.stderr)
                    else:
                        self.assertNotEqual(r.returncode, 2)
                    self.stand_in(hook)

    def test_the_overseer_guard_fails_open(self):
        """#1525 review: overseer-guard limits an overseer's turn; it is not a security guard. A missing python3, a
        crash or Claude Code's timeout must not refuse every call (replies, delegate_task and send_to_user too), so
        none of its entries blocks: no "onFailure": "block", no exit 2 of its own."""
        entries = [(e, h) for e, xs in wiring.hooks(self.bin, sys.executable).items() for x in xs for h in x['hooks']
                   if '/overseer-guard;' in h['command']]
        self.assertEqual(sorted(e for e, _h in entries),
                         ['PostToolUse', 'PostToolUseFailure', 'PreToolUse', 'SessionStart', 'Stop',
                          'UserPromptSubmit'])
        for event, h in entries:
            with self.subTest(event):
                self.assertNotIn('onFailure', h)
                self.assertNotIn('exit 2', h['command'])
        pre = next(h['command'] for e, h in entries if e == 'PreToolUse')
        for name, text in {'crash': 'raise SystemExit(3)', 'traceback': 'raise RuntimeError("broken")',
                           'cut half-way': 'import json\ndef main(:\n'}.items():
            with self.subTest(name):
                self.stand_in('overseer-guard', text)
                r = self.sh('overseer-guard', BASH, pre)
                self.assertNotEqual(r.returncode, 2, r.stderr)
        self.stand_in('overseer-guard')
        r = self.sh('overseer-guard', BASH, wiring.command('overseer-guard', self.bin, '/nonexistent/python3'))
        self.assertNotEqual(r.returncode, 2, r.stderr)

    def test_a_hook_killed_by_a_timeout_refuses_only_the_closed_one(self):
        """Killed by a signal on its own (the machine ran out of memory, say), the closed entry still refuses.
        Claude Code's own timeout is the entry's "onFailure" (test_the_closed_hook_blocks_on_a_timeout)."""
        for hook in ('actions-disable-guard', 'capacity-pipe-guard'):
            with self.subTest(hook):
                self.stand_in(hook, 'import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n')
                r = self.sh(hook, BASH)
                self.assertEqual(r.returncode == 2, hook in wiring.CLOSED, r.stderr)
                self.stand_in(hook)


class Check(unittest.TestCase):
    """agent-guards check, on the kit's entries (stand-ins with the defaults) and on broken wiring."""

    def setUp(self):
        Entries.setUp(self)
        self.old_env = {k: os.environ.get(k) for k in ('HOME', 'FACTS_DIRS')}
        self.addCleanup(self.restore_env)
        os.environ['HOME'] = self.home     # check.run's clean-up of its made-up session, in this process
        # the runner's FACTS_DIRS would replace the machine file's places (in the wanted answer and in the hook)
        os.environ.pop('FACTS_DIRS', None)
        fx.use_machine(self.machine)

    def restore_env(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    stand_in = Entries.stand_in

    def run_check(self, settings):
        lines = []
        code = check.run(settings, 'test settings', say=lines.append)
        return code, lines

    def test_the_kit_entries_pass(self):
        code, lines = self.run_check(self.settings)
        self.assertEqual(code, 0, '\n'.join(lines))
        self.assertEqual(sum(ln.startswith('PASS') for ln in lines), 32, '\n'.join(lines))
        self.assertEqual(lines[-1], 'check: test settings: OK')
        # lens A nit: the hooks ran with HOME in check's own temporary folder; nothing (log, cache, state) is
        # written in the caller's HOME
        self.assertEqual(os.listdir(self.home), [])

    def test_the_leak_cases_follow_the_pattern_file_not_the_machines(self):
        """Fix round 1 of #1118: the count above holds on a machine with a pattern file too (the test's machine file
        points at a missing one); with a pattern file of its own, check adds the refused case and it passes."""
        patterns = os.path.join(self.tmp, 'leak-patterns')
        with open(patterns, 'w') as f:
            f.write('# made up\nExample Person\n')
        machine = fx.own_machine(self.tmp, {'leakGuard': {'patternsFile': patterns}})
        fx.use_machine(machine)
        self.stand_in('leak-guard', STAND_IN.format(lib=fx.LIB, machine=machine, uid=os.geteuid(),
                                                    hook=os.path.join(fx.BIN, 'leak-guard')))
        code, lines = self.run_check(self.settings)
        self.assertEqual(code, 0, '\n'.join(lines))
        self.assertEqual(sum(ln.startswith('PASS') for ln in lines), 33, '\n'.join(lines))
        self.assertIn('PASS leak-guard (PreToolUse) a comment that holds pattern line 2', '\n'.join(lines))

    def test_facts_hook_with_a_home_folder_table_wants_and_gets_context(self):
        # review round 1: the wanted answer and the hook read "~/" under the same HOME (a false FAIL before)
        os.makedirs(os.path.join(self.home, 'facts'))
        with open(os.path.join(self.home, 'facts', 'STATE.md'), 'w') as f:
            f.write('| Thing | State now | Updated |\n|---|---|---|\n| Example thing | on | 11-23 |\n')
        machine = fx.own_machine(self.tmp, {'facts': {'dirs': ['~/facts']}})
        fx.use_machine(machine)
        with open(os.path.join(self.bin, 'facts-hook'), 'w') as f:
            f.write(STAND_IN.format(lib=fx.LIB, machine=machine, uid=os.geteuid(),
                                    hook=os.path.join(fx.BIN, 'facts-hook')))
        code, lines = self.run_check(self.settings)
        self.assertEqual(code, 0, '\n'.join(lines))
        self.assertEqual([ln.split(':')[0] for ln in lines if 'facts-hook' in ln],
                         ['PASS facts-hook (SessionStart) a new session'])
        self.assertIn('context', [ln for ln in lines if 'facts-hook' in ln][0])

    def test_a_facts_dirs_of_the_runner_does_not_count(self):
        # #1729: FACTS_DIRS in the environment of the one who runs the tests replaced the test's "~/facts" (in the
        # wanted answer and in the hook), so the check above failed on that machine and passed in CI
        old = os.environ.get('FACTS_DIRS')
        self.addCleanup(lambda: os.environ.pop('FACTS_DIRS', None) if old is None else
                        os.environ.__setitem__('FACTS_DIRS', old))
        os.environ['FACTS_DIRS'] = os.path.join(self.tmp, 'no-tables')
        self.setUp()      # the test starts again, as it does under a runner with FACTS_DIRS set
        self.test_facts_hook_with_a_home_folder_table_wants_and_gets_context()

    def test_a_hook_not_wired_is_missing(self):
        s = json.loads(json.dumps(self.settings))
        s['hooks']['Stop'] = [{'hooks': [h for h in s['hooks']['Stop'][0]['hooks'] if 'bg-guard' not in h['command']]}]
        code, lines = self.run_check(s)
        self.assertEqual(code, 1)
        self.assertEqual([ln for ln in lines if ln.startswith('MISSING')],
                         ['MISSING bg-guard (Stop): not wired in test settings'])
        self.assertEqual(self.run_check({})[0], 1)

    def test_a_guard_wired_for_bash_only_is_missing_for_monitor(self):
        s = json.loads(json.dumps(self.settings))
        for e in s['hooks']['PreToolUse']:
            if e.get('matcher'):
                e['matcher'] = e['matcher'].replace('|Monitor', '')
        code, lines = self.run_check(s)
        self.assertEqual(code, 1)
        self.assertIn('MISSING actions-disable-guard (PreToolUse, Monitor): not wired in test settings', lines)

    def test_a_missing_or_broken_hook_fails_the_check(self):
        os.unlink(os.path.join(self.bin, 'capacity-pipe-guard'))
        code, lines = self.run_check(self.settings)
        self.assertEqual(code, 1)
        self.assertIn('FAIL capacity-pipe-guard (PreToolUse) t3-capacity piped: failed (exit 1)',
                      ' '.join(lines))
        self.stand_in('capacity-pipe-guard')
        self.stand_in('memory-index-guard', 'import sys\nsys.exit(0)\n')     # a hook that lets everything through
        code, lines = self.run_check(self.settings)
        self.assertEqual(code, 1)
        self.assertTrue([ln for ln in lines if ln.startswith('FAIL memory-index-guard')])

    def test_a_hook_that_hangs_is_a_failure_not_a_hang(self):
        self.stand_in('bg-guard', 'import time\ntime.sleep(600)\n')
        real = check._run
        check._run = lambda *a, **k: real(*a, **dict(k, timeout=2))
        self.addCleanup(setattr, check, '_run', real)
        code, lines = self.run_check(self.settings)
        self.assertEqual(code, 1)
        self.assertTrue([ln for ln in lines if ln.startswith('FAIL bg-guard')], '\n'.join(lines))

    def test_the_command(self):
        """agent-guards hooks / check --settings / --help, as a command."""
        cli = os.path.join(fx.BIN, 'agent-guards')
        r = subprocess.run([sys.executable, '-I', '-B', cli, 'hooks', '--bin', '/opt/x'], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {'hooks': wiring.hooks('/opt/x')})
        r = subprocess.run([sys.executable, '-I', '-B', cli, '--help'], capture_output=True, text=True, timeout=60)
        self.assertIn('self-check', r.stdout)
        path = os.path.join(self.tmp, 'settings.json')
        with open(path, 'w') as f:
            f.write('{not json')
        r = subprocess.run([sys.executable, '-I', '-B', cli, 'check', '--settings', path], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn('cannot read', r.stderr)


GH_STAND_IN = '''#!{python}
import json, sys
with open({log!r}, 'a') as f:
    f.write(' '.join(sys.argv[1:]) + '\\n')
answers = {answers!r}
repo = sys.argv[2][len('repos/'):]
if repo not in answers:
    sys.exit('gh: Not Found (HTTP 404)')
print(json.dumps(answers[repo]))
'''


class AgentLogin(unittest.TestCase):
    """agent-guards check, its agent-login part (#1824): a warning while the login this user's gh uses is an admin
    of a repo in actionsDisable.notAdminRepos. A stand-in gh answers `gh api repos/O/R` and logs each call."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='agent-guards-login-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        self.addCleanup(setattr, check, 'GH', check.GH)
        self.log = os.path.join(self.tmp, 'gh.log')

    def run_login(self, repos, answers):
        fx.use_machine(fx.own_machine(self.tmp, {'actionsDisable': {'notAdminRepos': repos}} if repos else None))
        check.GH = os.path.join(self.tmp, 'gh')
        with open(check.GH, 'w') as f:
            f.write(GH_STAND_IN.format(python=sys.executable, log=self.log, answers=answers))
        os.chmod(check.GH, 0o700)
        lines = []
        warned = check.agent_login(say=lines.append)
        return warned, lines

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def test_an_admin_login_on_a_listed_repo_is_a_warning_naming_it(self):
        warned, lines = self.run_login(['owner/guarded'], {'owner/guarded': {'permissions': {'admin': True}}})
        self.assertEqual(warned, 1, lines)
        self.assertEqual([ln for ln in lines if ln.startswith('WARN')], lines, lines)
        self.assertIn('owner/guarded', lines[0])
        self.assertIn('admin', lines[0])
        self.assertEqual(self.calls(), ['api repos/owner/guarded'])

    def test_a_login_that_is_not_admin_gives_no_warning(self):
        warned, lines = self.run_login(['owner/guarded'], {'owner/guarded': {'permissions': {'admin': False}}})
        self.assertEqual(warned, 0, lines)
        self.assertFalse([ln for ln in lines if ln.startswith('WARN')], lines)
        self.assertEqual(lines, ['PASS agent login: not an admin of owner/guarded'])

    def test_no_listed_repos_is_no_warning_and_no_call(self):
        warned, lines = self.run_login([], {})
        self.assertEqual((warned, lines, self.calls()), (0, [], []))

    def test_an_answer_that_cannot_tell_is_a_warning(self):
        # a failed call (404), and an answer without permissions.admin: never read as "not admin"
        warned, lines = self.run_login(['owner/unseen', 'owner/bare'], {'owner/bare': {'name': 'bare'}})
        self.assertEqual(warned, 2, lines)
        self.assertEqual(len(lines), 2, lines)
        for repo, line in zip(('owner/unseen', 'owner/bare'), lines):
            self.assertTrue(line.startswith('WARN') and repo in line and 'cannot tell' in line, line)


def load_cli():
    import importlib.machinery, importlib.util
    loader = importlib.machinery.SourceFileLoader('agent_guards_cli', os.path.join(fx.BIN, 'agent-guards'))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


class Command(unittest.TestCase):
    """bin/agent-guards as a module: root is this test's user (ROOT_UID)."""

    def setUp(self):
        # not this machine's own heavy: with one that runs jobs, a missing machine file is a problem (#3444)
        no_jobs = mock.patch.object(jobrules, 'runs_jobs', lambda *a, **k: (False, 'a test'))
        no_jobs.start()
        self.addCleanup(no_jobs.stop)
        self.cli = load_cli()
        self.tmp = tempfile.mkdtemp(prefix='agent-guards-cli-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cli.ROOT_UID = os.geteuid()
        self.cli.subprocess = mock.Mock(SubprocessError=subprocess.SubprocessError)
        self.sudo = self.cli.subprocess.run.return_value
        self.sudo.returncode, self.sudo.stdout, self.sudo.stderr = 0, '(root) ALL', ''
        self.machine = fx.own_machine(self.tmp)   # not the machine's own pattern file
        fx.use_machine(self.machine)

    def main(self, *argv):
        import contextlib
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def settings_file(self, mode=0o644, name='s.json'):
        path = os.path.join(self.tmp, name)
        with open(path, 'w') as f:
            f.write('{"hooks": {}}')
        os.chmod(path, mode)
        return path

    def test_check_as_root_runs_only_a_settings_file_only_root_can_write(self):
        """Lens B minor: as root, `check --settings F` runs F's commands; a file another user can write (or a link
        to one) would run that user's commands as root."""
        good = self.settings_file()
        self.assertEqual(self.cli.read_settings(good), '{"hooks": {}}')
        for path in (self.settings_file(0o666, 'w.json'), self.settings_file(0o620, 'g.json')):
            with self.subTest(path):
                with self.assertRaises(OSError) as e:
                    self.cli.read_settings(path)
                self.assertIn('not safe to run as root', str(e.exception))
                code, _out, err = self.main('check', '--settings', path)
                self.assertEqual(code, 1)
                self.assertIn('not safe to run as root', err)
        link = os.path.join(self.tmp, 'link.json')
        os.symlink(good, link)
        with self.assertRaises(OSError):
            self.cli.read_settings(link)
        self.cli.ROOT_UID = os.geteuid() + 1          # not root: the user's own file, as it is
        self.assertEqual(self.cli.read_settings(os.path.join(self.tmp, 'w.json')), '{"hooks": {}}')

    def test_sudo_warns_unless_every_passwordless_rule_is_narrow(self):
        helper = '/usr/local/sbin/site-helper'
        prefix = '(root) NOPASSWD: '
        self.cli.grp = mock.Mock()
        self.cli.grp.getgrnam.side_effect = KeyError
        self.cli.pwd = mock.Mock()
        self.cli.pwd.getpwnam.return_value.pw_uid = 99
        modes = {helper: stat.S_IFREG | 0o755}

        def entry(path):
            kind = stat.S_IFREG if path.startswith('/usr/local/bin/') else stat.S_IFDIR
            return mock.Mock(st_uid=self.cli.ROOT_UID, st_mode=modes.get(path, kind | 0o755))

        with mock.patch.object(os, 'lstat', entry):
            for args in (' status', ' ""', ' on, ' + helper + ' off'):
                self.sudo.stdout = prefix + helper + args + '\n    (ghrun) NOPASSWD: /usr/local/libexec/gh-apps/gh-as'
                self.assertEqual(self.cli.root_ways('agent'), [])
            for command in ('ALL', '/bin/sh -i', '/usr/local/bin/python3.12 -', '/usr/local/bin/vim secret',
                            helper, helper + ' *', helper + ' [a-z]', helper + ' on, ALL', 'ALIAS', 'SETENV: ' + helper):
                with self.subTest(command=command):
                    self.sudo.stdout = prefix + helper + ' on\n' + prefix + command
                    self.assertTrue(self.cli.root_ways('agent'))
            self.sudo.stdout = prefix + helper + ' secret'
            for path, mode in ((helper, stat.S_IFREG | 0o775), (helper, stat.S_IFLNK | 0o777),
                               ('/usr/local', stat.S_IFDIR | 0o777)):
                with mock.patch.dict(modes, {path: mode}):
                    warnings = self.cli.root_ways('agent')
                    self.assertTrue(warnings)
                    self.assertNotIn('secret', str(warnings))
            with mock.patch.object(os, 'lstat', side_effect=OSError('secret')):
                warnings = self.cli.root_ways('agent')
                self.assertTrue(warnings)
                self.assertNotIn('secret', str(warnings))
            self.sudo.stdout = '(ALL : ALL) NOPASSWD: ALL'
            self.assertTrue(self.cli.root_ways('agent'))
            self.sudo.stdout, self.sudo.returncode = '', 1
            self.assertTrue(self.cli.root_ways('agent'))

    def test_self_check_names_links_and_root_ways(self):
        self.cli.root_ways = lambda user: [f'{user} is in the docker group (a container can write any root file)']
        links = os.path.join(self.tmp, 'links')
        os.makedirs(links)
        drop_in = os.path.join(self.tmp, 'agent-guards.json')
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.cli.self_check(fx.BIN, drop_in, links)          # not wired: a link elsewhere is a note
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn(f'note: {links}/bg-guard is not this kit\'s bg-guard (missing)', text)
        self.assertIn('WARNING:', text)
        self.assertIn('docker group', text)
        with open(drop_in, 'w') as f:                                    # wired: the same is a problem
            f.write(wiring.drop_in_text(env=fx.config.harness_env({})[0]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.cli.self_check(fx.BIN, drop_in, links)
        text = out.getvalue()
        self.assertEqual(code, 1, text)
        self.assertIn(f'PROBLEM: {links}/bg-guard is not this kit\'s bg-guard', text)
        for hook in wiring.HOOKS:
            os.symlink(os.path.join(fx.BIN, hook), os.path.join(links, hook))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.cli.self_check(fx.BIN, drop_in, links), 0, out.getvalue())

    def test_self_check_takes_a_drop_in_with_env(self):
        drop_in = os.path.join(self.tmp, 'agent-guards.json')
        for hook in wiring.HOOKS:
            os.symlink(os.path.join(fx.BIN, hook), os.path.join(self.tmp, hook))
        import contextlib
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        defaults = fx.config.harness_env({})[0]
        mine = [{'name': 'API_TIMEOUT_MS', 'value': '240000'}]
        sibling = os.path.join(self.tmp, 'zz-site.json')
        for name, env, rows, other, want in (
                ('the defaults', defaults, None, None, 0),
                ('not text', {'API_TIMEOUT_MS': 300000}, None, None, 1),
                ('an old drop-in without env', None, None, None, 1),
                ('a machine file edit without a reinstall', defaults, mine, None, 1),
                ('after the reinstall', dict(defaults, API_TIMEOUT_MS='240000'), mine, None, 0),
                ('a variable another managed file sets', dict(defaults, BASH_MAX_OUTPUT_LENGTH=None), None,
                 {'env': {'BASH_MAX_OUTPUT_LENGTH': '1'}}, 0)):
            with self.subTest(name):
                fx.use_machine(fx.own_machine(self.tmp, {'harnessEnv': rows} if rows else None))
                if other:
                    with open(sibling, 'w') as f:
                        json.dump(other, f)
                elif os.path.exists(sibling):
                    os.unlink(sibling)
                data = {'hooks': wiring.hooks()}
                if env is not None:
                    data['env'] = {k: v for k, v in env.items() if v is not None}
                with open(drop_in, 'w') as f:
                    f.write(json.dumps(data))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(self.cli.self_check(fx.BIN, drop_in, self.tmp), want, out.getvalue())
                if name == 'a machine file edit without a reinstall':
                    self.assertIn('API_TIMEOUT_MS is 300000 in the drop-in, the machine file gives 240000',
                                  out.getvalue())
                if not want:
                    self.assertIn('managed settings env: ', out.getvalue())

    def test_self_check_names_an_unknown_key(self):
        machine = fx.own_machine(self.tmp, {'gardener': {}})
        fx.use_machine(machine)
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.cli.self_check(fx.BIN, os.path.join(self.tmp, 'none.json'), self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM: machine file: agent-guards: unknown key 'gardener'", out.getvalue())

    def test_self_check_and_the_job_rules(self):
        """#3444: with a heavy that runs jobs, a job rule the kit's example has on and the machine file leaves out is a
        problem (also in an old, empty or missing file), true and false are decisions; with one that only answers
        facts, a rule left out is fine and one that is on is refused."""
        import contextlib
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        jobrules.runs_jobs = RUNS_JOBS
        systemd = mock.patch.object(jobrules, 'SYSTEMD', self.tmp)   # a CI container has none
        systemd.start()
        self.addCleanup(systemd.stop)
        heavy = os.path.join(self.tmp, 'heavy')
        runs, facts_only = '#!/bin/sh\necho \'{"inHeavy": false}\'\n', '#!/bin/sh\necho "heavy: no cgroup" >&2\nexit 1\n'
        on, off = dict.fromkeys(jobrules.JOBS, True), dict.fromkeys(jobrules.JOBS, False)
        old = {'ruleGuard': {'testJobs': True, 'renderJobs': True}}   # from before typecheckJobs
        none, every = 'missing', ['testJobs', 'typecheckJobs', 'renderJobs']
        for name, says, section, want in (
                ('old file', runs, old, ['typecheckJobs']), ('empty section', runs, {}, every),
                ('no section', runs, None, every), ('no file', runs, none, every),
                ('left out, a heavy from before the question', '#!/bin/sh\nexit 127\n', {}, every),
                ('off on purpose', runs, {'ruleGuard': off}, []), ('on', runs, {'ruleGuard': on}, []),
                ('left out, facts only', facts_only, {}, []), ('off, facts only', facts_only, {'ruleGuard': off}, []),
                ('on, facts only', facts_only, old, 'refused')):
            with self.subTest(name):
                with open(heavy, 'w') as f:
                    f.write(says)
                os.chmod(heavy, 0o755)
                fx.use_machine(fx.NO_MACHINE if section == none else fx.machine_file(self.tmp, section))
                out = io.StringIO()
                with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {'PATH': f'{self.tmp}:/usr/bin:/bin'}), \
                        mock.patch.object(os, 'geteuid', lambda: 1000):
                    self.cli.self_check(fx.BIN, os.path.join(self.tmp, 'none.json'), self.tmp)
                said = [li for li in out.getvalue().splitlines() if li.startswith('PROBLEM: machine file: ruleGuard.')]
                if want == 'refused':
                    self.assertEqual(len(said), 1, said)
                    self.assertIn('ruleGuard.testJobs, ruleGuard.renderJobs cannot be on here', said[0])
                else:
                    self.assertEqual([li.split('ruleGuard.')[1].split(' ')[0] for li in said], want)

    def test_compare_names_the_rules_one_machine_file_lacks(self):
        """#3444: a host move compares the two files: rules apart from host facts, names only; exit 1 while a rule of the
        other file is missing here."""
        self.addCleanup(fx.use_machine, fx.NO_MACHINE)
        other = os.path.join(self.tmp, 'other.json')
        with open(other, 'w') as f:
            json.dump({'version': 1, 'agent-guards': {'ruleGuard': {'testJobs': True, 't3Binaries': ['/opt/old/t3']}},
                       'heavy': {'disk': {'floorGb': 25}, 'sweep': {'stop': False}}}, f)
        fx.use_machine(fx.machine_file(self.tmp, {'ruleGuard': {'renderJobs': False}}))
        said = []
        self.assertEqual(jobrules.compare(other, said.append), 1)
        self.assertEqual(said, [
            'Rules missing here:', '  agent-guards.ruleGuard.testJobs', '  heavy.sweep.stop',
            f'Rules missing in {other}:', '  agent-guards.ruleGuard.renderJobs',
            'Host facts missing here:', '  agent-guards.ruleGuard.t3Binaries', '  heavy.disk.floorGb',
            f'Host facts missing in {other}:', '  none'])
        fx.use_machine(fx.machine_file(self.tmp, text=open(other).read()))
        self.assertEqual(jobrules.compare(other, said.append), 0)
        fx.use_machine(fx.NO_MACHINE)                                     # no file here yet: every rule is missing
        self.assertEqual(jobrules.compare(other, said.append), 1)
        self.assertEqual(jobrules.compare(other + '.none', said.append), 2)


if __name__ == '__main__':
    unittest.main()
