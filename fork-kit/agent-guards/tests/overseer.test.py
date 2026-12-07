#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/overseer-guard (the Claude Code hook that keeps T3's overseer sessions, the
assistant and project orchestrators, from running long work). Its settings entry (the marker gate, closed only
before a tool call) is tested in wiring.test.py.

  python3 -I -B fork-kit/agent-guards/tests/overseer.test.py
"""
import json, os, runpy, shutil, subprocess, sys, tempfile, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402
from agent_guards import config  # noqa: E402

SID, PROMPT = 'overseer-session', 'prompt-1'


def pre(tool, mode='bypassPermissions', prompt=PROMPT, **tool_input):
    return {'hook_event_name': 'PreToolUse', 'session_id': SID, 'prompt_id': prompt, 'permission_mode': mode,
            'tool_name': tool, 'tool_input': tool_input, 'cwd': '{repo}'}


def bash(command, **more):
    return pre('Bash', command=command, **more)


def post(ms, prompt=PROMPT, tool='Read', **tool_input):
    return {'hook_event_name': 'PostToolUse', 'session_id': SID, 'prompt_id': prompt, 'tool_name': tool,
            'tool_input': tool_input, 'tool_response': {}, 'duration_ms': ms}


SHORT = {'timeout': 1000}
BUDGET_SPENT = [post(130_000)]          # 130 s of the 120 s budget
STOP = {'hook_event_name': 'Stop', 'session_id': SID, 'prompt_id': PROMPT}
# many quick calls: 1 s of tool time, and the turn began 700 s ago
LONG_TURN = {'state': json.dumps({'prompt': PROMPT, 'spentMs': 1000, 'at': time.time(),
                                  'startedAt': time.time() - 700})}
PY_EDIT = "python3 - <<'EOF'\np = 'src/a.ts'\ns = open(p).read()\nopen(p, 'w').write(s.replace('a', 'b'))\nEOF"
HEREDOC = "cat > {own}/STATE.md <<'EOF'\nwait for the merge\nsu note: vp test run\nEOF"
# (name, events before, the call, its answer: passed | refused | rewritten, what the answer says, options)
#   options: marker (default True), machine ('garbled': a file that does not parse), nolib (a copy without the kit's
#   lib), state (the turn file's text), stateDir ('file': a path that is a file), settings (more overseerGuard keys),
#   logged (what the last line of the guard's log says it did)
# {repo} is a checkout with src/a.ts, {own} (editDirs) a folder of another one, {out} a folder in none
ROWS = [
    ('no marker: not an overseer', [], bash('vp run build'), 'passed', '', {'marker': False}),
    ('a sub-agent of an overseer', [], dict(bash('vp run build'), agent_id='a1'), 'passed', '', {}),
    ('a foreground sub-agent', [], pre('Agent', prompt_text='x'), 'refused', 'foreground sub-agent', {}),
    ('a background sub-agent', [], pre('Agent', run_in_background=True), 'passed', '', {}),
    ('a tool that waits', [], pre('WaitForMcpServers'), 'refused', 'waits on other work', {}),
    ('root, by its path after a shell keyword', [], bash('if true; then /usr/bin/sudo id; fi', **SHORT), 'refused',
     'runs as root', {}),
    ('a runner with flags before its script', [], bash('pnpm -C apps/server test', **SHORT), 'refused',
     'builds or tests', {}),
    ('wrappers and their options', [], bash('timeout 25 nice -n 10 make all', **SHORT), 'refused', 'builds or tests',
     {}),
    ('a build after an assignment that holds a path', [], bash('OUT=/a/b make all', **SHORT), 'refused',
     'builds or tests', {}),
    ('a test module', [], bash('python3 -m pytest tests/', **SHORT), 'refused', 'builds or tests', {}),
    ('an install inside sh -c', [], bash("bash -c 'pnpm install'", **SHORT), 'refused', 'installs', {}),
    ('a command substitution inside quotes runs', [], bash('echo "built at $(vp run build)"', **SHORT), 'refused',
     'builds or tests', {}),
    ('a heredoc fed to a shell runs', [], bash('bash <<EOF\nvp test run a.test.ts\nEOF', **SHORT), 'refused',
     'builds or tests', {}),
    ('a dev server', [], bash('vp run dev', **SHORT), 'refused', 'starts a server', {}),
    ('background work with &', [], bash('node server.js & echo started', **SHORT), 'refused',
     'starts work in the background', {}),
    ('a long sleep', [], bash('sleep 300', **SHORT), 'refused', 'waits on other work', {}),
    ('a CI watch', [], bash('gh run watch 12 -R o/r', **SHORT), 'refused', 'waits on other work', {}),
    ('a transcript folder search', [], bash('grep -r needle ~/.claude/projects/', **SHORT), 'refused',
     'agent transcripts', {}),
    ('a transcript Read', [], pre('Read', file_path='/home/u/.claude-two/projects/p/s.jsonl'), 'refused',
     'agent transcripts', {}),
    ('a Grep of transcripts by glob', [], pre('Grep', pattern='x', path='/home/u/.claude/projects/p', glob='*.jsonl'),
     'refused', 'agent transcripts', {}),
    ("an overseer's own memory file", [], pre('Read', file_path='/home/u/.claude/projects/p/memory/MEMORY.md'),
     'passed', '', {}),
    ('a project row from the config', [], bash('guest-run update', **SHORT), 'refused', 'runs a VM guest script', {}),
    ('words in quotes are not commands', [], bash('git commit -m "docs; su note" && gh issue comment 1 --body '
                                                  "'Ran (vp test run a.test.ts): pass'", **SHORT), 'passed', '', {}),
    ('a heredoc body into a file is not commands', [], bash(HEREDOC, **SHORT), 'passed', '', {}),
    ('read-only commands near the rows', [], bash('apt list --installed; python3 scripts/latest.py; pnpm ls',
                                                  **SHORT), 'passed', '', {}),
    ('a short command', [], bash('git status', **SHORT), 'passed', '', {}),
    ('no timeout, bypassPermissions: cut', [], bash('git log'), 'rewritten', '30000', {}),
    ('no timeout, approvals on: refused', [], dict(bash('git log'), permission_mode='default'), 'refused',
     'timeout: 30000', {}),
    ('a background command', [], bash('git log', run_in_background=True), 'refused', 'background command', {}),
    ('an edit in its own folder', [], pre('Edit', file_path='{own}/STATE.md'), 'passed', '', {}),
    ('an edit of the repo', [], pre('Edit', file_path='/repo/src/a.ts'), 'refused', 'edits only its own folders', {}),
    ('past the budget: a read', BUDGET_SPENT, pre('Read', file_path='/repo/a.ts'), 'refused',
     'over the overseer budget of 120 s', {}),
    ('past the budget: delegate', BUDGET_SPENT, pre('mcp__t3-code__delegate_task', task='x'), 'passed', '', {}),
    ('past the budget: ToolSearch loads the pass tools', BUDGET_SPENT, pre('ToolSearch', query='select:x'), 'passed',
     '', {}),
    ('the budget of an earlier prompt', BUDGET_SPENT, pre('Read', prompt='prompt-2', file_path='/repo/a.ts'),
     'passed', '', {}),
    ('a new message resets it (no prompt ids)', [post(130_000, None), {'hook_event_name': 'UserPromptSubmit',
     'session_id': SID, 'prompt': 'hi'}], pre('Read', prompt=None, file_path='/repo/a.ts'), 'passed', '', {}),
    ('half the budget is not past it', [post(60_000)], pre('Read', file_path='/repo/a.ts'), 'passed', '', {}),
    ('parallel calls count once', [post(70_000), post(70_000)], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {}),
    ('a turn idle for 10 minutes starts afresh', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'state': json.dumps({'prompt': PROMPT, 'spentMs': 999_000, 'at': 1})}),
    ('an empty turn state: spent', [], pre('Read', file_path='/repo/a.ts'), 'refused', "cannot read this turn's time",
     {'state': ''}),
    ('an empty turn state, then a new prompt', [pre('Read', file_path='/repo/a.ts')],
     pre('Read', prompt='prompt-2', file_path='/repo/a.ts'), 'passed', '', {'state': ''}),
    ('a state folder it cannot use does not lock it', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'stateDir': 'file'}),
    ('a state folder it cannot use: the other rules stand', [], bash('vp run build', **SHORT), 'refused',
     'builds or tests', {'stateDir': 'file'}),
    ('a garbled machine file: built-in defaults, not locked', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'machine': 'garbled'}),
    ('a garbled machine file: the defaults still refuse', [], bash('vp run build', **SHORT), 'refused',
     'builds or tests', {'machine': 'garbled'}),
    ('a lib that cannot load: a read', [], pre('Read', file_path='/repo/a.ts'), 'refused', 'until the kit is fixed',
     {'nolib': True}),
    ('a lib that cannot load: delegate', [], pre('mcp__t3-code__delegate_task', task='x'), 'passed', '',
     {'nolib': True}),
    ('a bad pass list: the built-in one stands', BUDGET_SPENT, pre('mcp__t3-code__send_to_user', message='x'),
     'passed', '', {'settings': {'passTools': 'none'}}),
    # an orchestrator that worked in a checkout for half an hour while its owner's messages waited
    ('a test under heavy in the foreground', [], bash('cd {repo} && heavy --wait 250 -- vp test run src/a.test.ts',
                                                      timeout=600_000), 'refused', 'runs a heavy job', {}),
    ('heavy by its path, any job', [], bash('~/bin/heavy --mb 900 node x.mjs', **SHORT), 'refused', 'runs a heavy job',
     {}),
    ('what heavy runs now', [], bash('heavy queue', **SHORT), 'passed', '', {}),
    ('a linter', [], bash('npx oxlint src', **SHORT), 'refused', 'builds or tests', {}),
    ('sed -i in a checkout', [], bash("cd {repo}/src && sed -i 's/a/b/' a.ts", **SHORT), 'refused', 'writes a.ts', {}),
    ('sed without -i', [], bash("sed -n '1,9p' src/a.ts 2>/dev/null", **SHORT), 'passed', '', {}),
    ('a Python heredoc that writes a checkout', [], bash(PY_EDIT, **SHORT), 'refused', 'writes src/a.ts', {}),
    ('a Python heredoc that only reads', [], bash(PY_EDIT.replace("open(p, 'w').write", 'print'), **SHORT), 'passed',
     '', {}),
    ('Python that reads a checkout and writes outside it', [], bash(
        "python3 -c \"s = open('src/a.ts', 'r').read(); open('{out}/n.txt', 'w').write(s)\"", **SHORT), 'passed', '',
     {}),
    ('a redirect into a checkout, by a variable', [], bash('R={repo}; export W=$R/src; echo x >> "$W/a.ts"',
                                                           **SHORT), 'refused',
     'in a git checkout', {}),
    ('find -exec sed -i', [], bash("find src -name '*.ts' -exec sed -i s/a/b/ {} +", **SHORT), 'refused',
     'in a git checkout', {}),
    ('a brief outside any checkout', [], bash("cat > {out}/brief.md 2>&1 <<'EOF'\nsed -i x src/a.ts\nEOF", **SHORT),
     'passed', '', {}),
    ('a file made at run time', [], bash('F=$(mktemp); git diff > "$F"; git log > "$(mktemp)"', **SHORT), 'passed',
     '', {}),
    ('a long turn of quick calls', [], bash('git status', **SHORT), 'refused', 'over the overseer limit of 600 s',
     LONG_TURN),
    ('a long turn: reply', [], pre('mcp__t3-code__send_to_user', message='x'), 'passed', '', LONG_TURN),
    ('a turn that ended, woken with the same prompt id', [*BUDGET_SPENT, STOP], pre('Read', file_path='/repo/a.ts'),
     'passed', '', {}),
    ("the time a question waits for its answer", [post(900_000, tool='AskUserQuestion')],
     pre('Read', file_path='/repo/a.ts'), 'passed', '', {}),
    ('log-only: a build runs and is logged', [], bash('vp run build', **SHORT), 'passed', '',
     {'settings': {'logOnly': True}, 'logged': 'refuse'}),
    ('log-only: past the budget', BUDGET_SPENT, pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'settings': {'logOnly': True}, 'logged': 'refuse'}),
    ('log-only: nothing is cut, a call that ran over is logged', [post(40_000, tool='Bash', command='git log')],
     bash('git log'), 'passed', '', {'settings': {'logOnly': True}, 'logged': 'cut'}),
    ('a refusal is logged too', [], bash('vp run build', **SHORT), 'refused', 'builds or tests', {'logged': 'refuse'}),
]
# what a locked overseer needs to reply, hand work on and end its turn
ROWS += [(f'past the budget: {tool}', BUDGET_SPENT, pre(tool, **more), 'passed', '', {}) for tool, more in (
    ('Agent', {'run_in_background': True}), *((f'mcp__t3-code__{t}', {}) for t in (
        'send_to_user', 't3_queue', 't3_thread_send', 'wait_for', 'watch_pull_request', 'schedule_task',
        'lens_start', 'task_cancel', 'needs_you_step', 'handoff_now')))]


class Table(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='overseer-guard-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_row(self, before, call, opts):
        tmp = tempfile.mkdtemp(dir=self.tmp)
        own, state, home, repo, out = (os.path.join(tmp, d) for d in ('ops/own', 'state', 'home', 'repo', 'out'))
        for d in (own, home, out, os.path.join(tmp, 'ops', '.git'), os.path.join(repo, 'src')):
            os.makedirs(d)
        for name in ('.git', 'src/a.ts'):          # .git is a file in a worktree
            open(os.path.join(repo, name), 'w').close()
        if opts.get('stateDir') == 'file':
            open(state, 'w').close()
        else:
            os.makedirs(state)
        if opts.get('machine') == 'garbled':
            machine = fx.machine_file(tmp, text='{"version": 1, "agent-guards": ')
        else:
            machine = fx.own_machine(tmp, {'overseerGuard': {
                'stateDir': state, 'editDirs': [own],
                'refuseCommands': [{'match': r'guest-run\b', 'why': 'runs a VM guest script'}],
                **opts.get('settings', {})}})
        if 'state' in opts:
            with open(os.path.join(state, SID + '.json'), 'w') as f:
                f.write(opts['state'])
        hook = None
        if opts.get('nolib'):
            os.makedirs(os.path.join(tmp, 'bare', 'bin'))
            hook = shutil.copy(os.path.join(fx.BIN, 'overseer-guard'), os.path.join(tmp, 'bare', 'bin'))
        env = dict(os.environ, HOME=home)
        env.pop('T3CODE_THREAD_ROLE', None)
        if opts.get('marker', True):
            env['T3CODE_THREAD_ROLE'] = 'overseer'
        def run(event):
            if hook:     # as installed without its lib: the test runner would put the kit's lib on the path
                return subprocess.run([sys.executable, '-I', '-B', hook], input=json.dumps(event), capture_output=True,
                                      text=True, timeout=60, env=env)
            return fx.run_hook('overseer-guard', event, machine, env=env)

        def real(event):
            text = json.dumps(event)
            for name, path in (('{own}', own), ('{repo}', repo), ('{out}', out)):
                text = text.replace(name, path)
            return json.loads(text)

        for event in before:
            r = run(real(event))
            if event['hook_event_name'] != 'PreToolUse':
                self.assertEqual(r.returncode, 0, r.stderr)
        call = real(call)
        r = run(call)
        if 'logged' in opts:
            with open(os.path.join(state, 'log.jsonl')) as f:
                line = json.loads(f.readlines()[-1])
            self.assertEqual((line['what'], line['session']), (opts['logged'], SID))
        return r, call

    def test_rows(self):
        """Each row: what an overseer's call gets, and every refusal says to delegate instead."""
        for name, before, call, want, says, opts in ROWS:
            with self.subTest(name):
                r, call = self.run_row(before, call, opts)
                out = json.loads(r.stdout) if r.stdout.strip() else {}
                spec = out.get('hookSpecificOutput') or {}
                got = 'refused' if r.returncode == 2 else 'rewritten' if 'updatedInput' in spec else \
                    'passed' if r.returncode == 0 and 'permissionDecision' not in spec else f'exit {r.returncode}'
                self.assertEqual(got, want, r.stderr)
                if want == 'refused':
                    self.assertTrue(r.stderr.startswith('Refused by overseer-guard: '), r.stderr)
                    self.assertIn('Delegate this to a child or a sub-orchestrator', r.stderr)
                    self.assertIn(says, r.stderr)
                if want == 'rewritten':
                    self.assertEqual(spec['permissionDecision'], 'allow')
                    self.assertEqual(spec['updatedInput'], dict(call['tool_input'], timeout=int(says)))

    def test_same_defaults(self):
        """The hook's own defaults (for a lib that cannot load) are the config's."""
        spec = {k: v[1] for k, v in config.SPEC['overseerGuard'].items()}
        self.assertEqual(runpy.run_path(os.path.join(fx.BIN, 'overseer-guard'))['DEFAULTS'], spec)


if __name__ == '__main__':
    unittest.main()
