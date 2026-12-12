#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/actions-disable-guard, the short guard (#1824): it refuses the plain ways to
switch off a workflow or Actions, and agent sessions without this machine's hooks; text that only mentions them
passes. Its settings entry (missing hook, failed hook) is tested in wiring.test.py.

  node .github/scripts/fork-ci-tests.cjs fork-kit/agent-guards/tests/actions-disable.test.py
"""
import json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

G = fx.load_hook('actions-disable-guard')
WF = 'repos/o/r/actions/workflows/ci.yml/disable'
PERM = 'repos/o/r/actions/permissions'
API = 'https://api.github.com/'

REFUSED = [
    # 1. gh workflow disable, also behind the skipped words and in every place a command can stand
    'gh workflow disable ci.yml -R o/r',
    'gh -R o/r workflow disable 1',
    'gh workflow -R o/r disable 1',
    '/usr/bin/gh workflow disable 1',
    'sudo -u root GH_TOKEN=x gh workflow disable 1',
    'env -i A=1 nice -n 5 timeout -s KILL 30 command exec gh workflow disable 1',
    'nohup gh workflow disable 1 > /dev/null 2>&1 &',
    'gh-as fixer -- gh workflow disable 1',
    'gh-admin workflow disable 1',
    'sudo gh-admin gh workflow disable 1',
    'ls && gh workflow disable 1',
    'true || gh workflow disable 1; echo done',
    'echo x | gh workflow disable 1',
    'if true; then gh workflow disable 1; fi',
    'for w in a; do gh workflow disable "$w"; done',
    'echo $(gh workflow disable 1)',
    "g'h' work\"flow\" dis\\able 1",
    'ls \\\n  && gh workflow disable 1',
    'cat <<EOF\ntext\nEOF\ngh workflow disable 1',
    # one level into a shell's -c text
    "bash -c 'gh workflow disable 1'",
    "sudo sh -ec 'cd /tmp && gh workflow disable 1'",
    "bash -o pipefail -c 'gh workflow disable 1'",
    # 2. gh api to a workflow's switch-off path, any method or spelling
    f'gh api -X PUT {WF}',
    f'gh api /{WF}',
    f'gh api --method=PUT {WF}/',
    f'gh api -H "Accept: x" {WF}',
    f'gh api {API}{WF}',
    'gh api repos/{owner}/{repo}/actions/workflows/123/disable -X PUT',
    # 3. gh api writes to the Actions permissions path
    f'gh api -X PUT {PERM} -F enabled=false',
    f'gh api {PERM} -f allowed_actions=selected',
    f'gh api -XPUT {PERM} -F enabled=true -f allowed_actions=all',
    f'gh api -X PUT {PERM} --input body.json',
    f'gh api -X PUT {PERM}',
    'gh api -X PUT orgs/o/actions/permissions -f enabled_repositories=none',
    'gh api -X DELETE orgs/o/actions/permissions/repositories/42',
    # 4. curl / wget
    f'curl -X PUT -H "Authorization: Bearer x" {API}{WF}',
    f'curl {API}{WF}',
    f'wget --method=PUT {API}{WF}',
    f'curl -XPUT -d \'{{"enabled":false}}\' {API}{PERM}',
    f'curl --request PUT {API}{PERM}',
    f'curl -T body.json {API}{PERM}',
    f'wget --method PUT {API}{PERM}',
    f'curl -X PUT https://ghe.example/api/v3/{PERM}',
    # 5. agent sessions without hooks
    'claude --bare -p hi',
    'claude -p --safe-mode hi',
    '~/.local/share/claude/versions/2.1.300 --bare',
    'CLAUDE_CODE_SIMPLE=1 claude -p hi',
    'env CLAUDE_CODE_SIMPLE=1 claude -p hi',
    'export CLAUDE_CODE_SIMPLE=0',
    'codex',
    'codex exec "fix it"',
    'codex --model x',
    'codex mcp-server',
    'npx @openai/codex exec x',
    'npx -y @anthropic-ai/claude-code@2.1.0 --bare',
    'pnpm dlx @openai/codex',
    'npm exec -- @openai/codex@1 review',
    'bun x @anthropic-ai/claude-code --safe-mode',
]

PASSED = [
    '',
    'ls -la',
    # mentions in text are never refused
    "echo 'gh workflow disable 1 is refused'",
    'grep -rn "workflow disable" .',
    f'rg {WF} docs/',
    'git commit -m "gh workflow disable is refused now"',
    f'gh issue comment 5 --body "gh api -X PUT {WF}"',
    f'gh api repos/o/r/issues -f body=/{WF}',
    'cat <<EOF\ngh workflow disable 1\nEOF',
    "cat <<-'EOF' | wc -l\n\tgh workflow disable 1\n\tEOF\necho ok",
    'ls # gh workflow disable 1',
    # turning back on and reads
    'gh workflow enable ci.yml -R o/r',
    'gh workflow list',
    'gh workflow view disable',
    'gh run list --workflow disable.yml',
    'gh api repos/o/r/actions/workflows/ci.yml/enable -X PUT',
    f'gh api {PERM}',
    f'gh api -X GET {PERM} -f per_page=1',
    f'gh api -X PUT {PERM} -F enabled=true',
    f'gh api {PERM} --field=enabled=true',
    f'gh api {PERM}/workflow',
    f'curl -s {API}{PERM}',
    f'curl {API}repos/o/r/actions/workflows/ci.yml/enable -X PUT',
    'curl -X PUT https://example.com/repos/o/r/actions/permissions',
    # other words in other places
    'gh pr list --search "workflow disable"',
    'bash -c "echo gh workflow disable 1"',
    'command -v codex',
    'which codex claude',
    'codex --version',
    'codex login --api-key x',
    'codex mcp list',
    'codex help exec',
    'claude -p "use --bare"',
    'claude --version',
    'unset CLAUDE_CODE_SIMPLE',
    'echo CLAUDE_CODE_SIMPLE=1',
    'npx prettier --check .',
    'garden.py --fix',   # no refuseScripts on this machine
]


class DecideTest(unittest.TestCase):
    def test_refused(self):
        for cmd in REFUSED:
            with self.subTest(cmd=cmd):
                why = G.decide(cmd)
                self.assertIsNotNone(why)
                self.assertTrue(why.startswith(G.PREFIX), why)

    def test_passed(self):
        for cmd in PASSED:
            with self.subTest(cmd=cmd):
                self.assertIsNone(G.decide(cmd))

    def test_unbalanced_or_odd_text_never_crashes(self):
        for cmd in ('"', "'", "$'", 'a\\', '<<', '<< ', '2>', '((', ')', '`', 'gh "workflow', 'x=', '-', '--',
                    'sudo', 'env', 'gh-as a', 'timeout', 'npx', 'npx -y', 'bash -c', 'gh api', 'gh api -X'):
            with self.subTest(cmd=cmd):
                G.decide(cmd)


class RefuseScriptsTest(unittest.TestCase):
    """The machine file's refuseScripts: the script run with its flag, by itself or through an interpreter."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        rows = [{'name': 'garden.py', 'flag': '--fix', 'why': 'switches workflows off'}]
        cls.g = fx.load_hook('actions-disable-guard', fx.machine_file(cls.tmp, {'actionsDisable': {'refuseScripts': rows}}))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)
        fx.use_machine(fx.NO_MACHINE)

    def test_rows(self):
        for cmd, refused in (('./garden.py --fix', True), ('python3 tools/garden.py --fix=all', True),
                             ('sudo python3 -u garden.py -v --fix', True), ('garden.py --check', False),
                             ('echo garden.py --fix', False), ('python3 other.py garden.py --fix', False)):
            with self.subTest(cmd=cmd):
                why = self.g.decide(cmd)
                self.assertEqual(why is not None, refused, why)
                if refused:
                    self.assertIn('switches workflows off', why)


class HookTest(unittest.TestCase):
    """The hook process: its answer, its log of refusals and its failing closed."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        self.env = dict(os.environ, HOME=self.home)
        self.env.pop('ACTIONS_DISABLE_GUARD_TEST_CRASH', None)

    def run_event(self, event, **env):
        return fx.run_hook('actions-disable-guard', event, env=dict(self.env, **env))

    def test_answers_and_log(self):
        cases = [({'tool_name': 'Bash', 'tool_input': {'command': 'gh workflow disable 1'}}, 'refused'),
                 ({'tool_name': 'Monitor', 'tool_input': {'command': 'gh workflow disable 1'}}, 'refused'),
                 ({'tool_name': 'Bash', 'tool_input': {'command': 'gh workflow enable 1'}}, 'passed'),
                 ({'tool_name': 'Read', 'tool_input': {'file_path': WF}}, 'passed')]
        for event, want in cases:
            with self.subTest(event=event):
                r = self.run_event(event)
                self.assertEqual((r.returncode, fx.answer(r)), (0, want), r.stderr)
        with open(os.path.join(self.home, '.local/state/actions-disable-guard/log')) as f:
            lines = [json.loads(line.split(' ', 1)[1]) for line in f]
        self.assertEqual([x['cmd'] for x in lines], ['gh workflow disable 1'] * 2)

    def test_a_crash_or_a_broken_event_refuses(self):
        for event, env in ((json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}),
                            {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'}),
                           ('{not json', {}), ('[]', {})):
            with self.subTest(event=event):
                r = self.run_event(event, **env)
                self.assertEqual((r.returncode, fx.answer(r)), (0, 'refused'), r.stderr)
                self.assertIn('the guard itself failed', r.stdout)


if __name__ == '__main__':
    unittest.main()
