#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/overseer-guard (the Claude Code hook that keeps T3's overseer sessions, the
assistant and project orchestrators, from running long work). Its settings entry (the marker gate, closed only
before a tool call) is tested in wiring.test.py.

  python3 -I -B fork-kit/agent-guards/tests/overseer.test.py
"""
import json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

SID, PROMPT = 'overseer-session', 'prompt-1'


def pre(tool, mode='bypassPermissions', prompt=PROMPT, **tool_input):
    return {'hook_event_name': 'PreToolUse', 'session_id': SID, 'prompt_id': prompt, 'permission_mode': mode,
            'tool_name': tool, 'tool_input': tool_input, 'cwd': '/repo'}


def bash(command, **more):
    return pre('Bash', command=command, **more)


def post(ms, prompt=PROMPT):
    return {'hook_event_name': 'PostToolUse', 'session_id': SID, 'prompt_id': prompt, 'tool_name': 'Read',
            'tool_input': {}, 'tool_response': {}, 'duration_ms': ms}


SHORT = {'timeout': 1000}
BUDGET_SPENT = [post(70_000), post(60_000)]          # 130 s of the 120 s budget
# (name, events before, the call, its answer: passed | refused | rewritten, what the answer says, options)
#   options: marker (default True), machine ('garbled': a file that does not parse), state (the turn file's text)
ROWS = [
    ('no marker: not an overseer', [], bash('vp run build'), 'passed', '', {'marker': False}),
    ('a sub-agent of an overseer', [], dict(bash('vp run build'), agent_id='a1'), 'passed', '', {}),
    ('a foreground sub-agent', [], pre('Agent', prompt_text='x'), 'refused', 'foreground sub-agent', {}),
    ('a background sub-agent', [], pre('Agent', run_in_background=True), 'passed', '', {}),
    ('root', [], bash('sudo apt-get install jq', **SHORT), 'refused', 'runs as root', {}),
    ('a test run after cd', [], bash('cd /repo && vp test run a.test.ts', **SHORT), 'refused', 'builds or tests', {}),
    ('an install inside sh -c', [], bash("bash -c 'pnpm install'", **SHORT), 'refused', 'installs', {}),
    ('a dev server', [], bash('vp run dev', **SHORT), 'refused', 'starts a server', {}),
    ('a long sleep', [], bash('sleep 300', **SHORT), 'refused', 'waits on other work', {}),
    ('a CI watch', [], bash('gh run watch 12 -R o/r', **SHORT), 'refused', 'waits on other work', {}),
    ('a transcript in a command', [], bash('tail -5 ~/.claude/projects/p/abc.jsonl', **SHORT), 'refused',
     'agent transcripts', {}),
    ('a transcript Read', [], pre('Read', file_path='/home/u/.claude-two/projects/p/s.jsonl'), 'refused',
     'agent transcripts', {}),
    ('a project row from the config', [], bash('guest-run update', **SHORT), 'refused', 'runs a VM guest script', {}),
    ('words only quoted', [], bash('echo "npm test"', **SHORT), 'passed', '', {}),
    ('a short command', [], bash('git status', **SHORT), 'passed', '', {}),
    ('no timeout, bypassPermissions: cut', [], bash('git log'), 'rewritten', '30000', {}),
    ('no timeout, approvals on: refused', [], dict(bash('git log'), permission_mode='default'), 'refused',
     'timeout: 30000', {}),
    ('a background command keeps its time', [], bash('git log', run_in_background=True), 'passed', '', {}),
    ('an edit in its own folder', [], pre('Edit', file_path='{own}/STATE.md'), 'passed', '', {}),
    ('an edit of the repo', [], pre('Edit', file_path='/repo/src/a.ts'), 'refused', 'edits only its own folders', {}),
    ('past the budget: a read', BUDGET_SPENT, pre('Read', file_path='/repo/a.ts'), 'refused',
     'over the overseer budget of 120 s', {}),
    ('past the budget: delegate', BUDGET_SPENT, pre('mcp__t3-code__delegate_task', task='x'), 'passed', '', {}),
    ('past the budget: reply', BUDGET_SPENT, pre('mcp__t3-code__send_to_user', message='x'), 'passed', '', {}),
    ('the budget of an earlier prompt', BUDGET_SPENT, pre('Read', prompt='prompt-2', file_path='/repo/a.ts'),
     'passed', '', {}),
    ('a new message resets it (no prompt ids)', [post(130_000, None), {'hook_event_name': 'UserPromptSubmit',
     'session_id': SID, 'prompt': 'hi'}], pre('Read', prompt=None, file_path='/repo/a.ts'), 'passed', '', {}),
    ('half the budget is not past it', [post(60_000)], pre('Read', file_path='/repo/a.ts'), 'passed', '', {}),
    ('an empty turn state: spent', [], pre('Read', file_path='/repo/a.ts'), 'refused', 'cannot read this turn',
     {'state': ''}),
    ('an old turn state of another prompt', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'state': json.dumps({'prompt': 'prompt-0', 'spentMs': 999_000})}),
    ('config unreadable: a read', [], pre('Read', file_path='/repo/a.ts'), 'refused', 'config cannot be used',
     {'machine': 'garbled'}),
    ('config unreadable: delegate', [], pre('mcp__t3-code__delegate_task', task='x'), 'passed', '',
     {'machine': 'garbled'}),
    ('config unreadable: queue', [], pre('mcp__t3-code__t3_queue'), 'passed', '', {'machine': 'garbled'}),
]


class Table(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='overseer-guard-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_row(self, before, call, opts):
        tmp = tempfile.mkdtemp(dir=self.tmp)
        own, state, home = (os.path.join(tmp, d) for d in ('own', 'state', 'home'))
        for d in (own, state, home):
            os.makedirs(d)
        if opts.get('machine') == 'garbled':
            machine = fx.machine_file(tmp, text='{"version": 1, "agent-guards": ')
        else:
            machine = fx.own_machine(tmp, {'overseerGuard': {
                'stateDir': state, 'editDirs': [own],
                'refuseCommands': [{'match': r'guest-run\b', 'why': 'runs a VM guest script'}]}})
        if 'state' in opts:
            with open(os.path.join(state, SID + '.json'), 'w') as f:
                f.write(opts['state'])
        env = dict(os.environ, HOME=home)
        env.pop('T3CODE_THREAD_ROLE', None)
        if opts.get('marker', True):
            env['T3CODE_THREAD_ROLE'] = 'overseer'
        for event in before:
            r = fx.run_hook('overseer-guard', event, machine, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        call = json.loads(json.dumps(call).replace('{own}', own))
        return fx.run_hook('overseer-guard', call, machine, env=env)

    def test_rows(self):
        """Each row: what an overseer's call gets, and every refusal says to delegate instead."""
        for name, before, call, want, says, opts in ROWS:
            with self.subTest(name):
                r = self.run_row(before, call, opts)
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


if __name__ == '__main__':
    unittest.main()
