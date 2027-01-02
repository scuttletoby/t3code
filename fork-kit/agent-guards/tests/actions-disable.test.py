#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/actions-disable-guard, the short guard (#1824): it refuses the plain ways to
switch off a workflow or Actions, and agent sessions without this machine's hooks; text that only mentions them, and
scripts whose commands cannot switch anything off, pass. A refusal files a request for the owner's one tap in T3 and
answers at once; an approved command passes once. Its settings entry (missing hook, failed hook) is tested in
wiring.test.py; T3's side of the approvals (the top thread, the wake) in apps/server/src/fork/guardApprovals/guardApprovals.test.ts.

  node .github/scripts/fork-ci-tests.cjs fork-kit/agent-guards/tests/actions-disable.test.py
"""
import datetime, json, os, shutil, sys, tempfile, time, unittest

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
    'echo $((1<<2))\ngh workflow disable 1',
    # inside double quotes, eval, find -exec, xargs and the other wrappers (review of #1824)
    'x="$(gh workflow disable 1)"',
    'echo "done: $(gh workflow disable 1 2>&1)"',
    'echo "`gh workflow disable 1`"',
    f'out="$(gh api -X PUT {WF})"',
    'echo "$(echo "$(gh workflow disable 1)")"',
    'eval "gh workflow disable 1"',
    f"eval 'gh api -X PUT {WF}'",
    'find . -name "*.yml" -exec gh workflow disable {} \\;',
    'gh workflow list --json id -q ".[].id" | xargs -I{} gh workflow disable {}',
    'echo ci.yml | xargs -n 1 -P 4 gh workflow disable',
    'xargs -I % gh api -X PUT repos/o/r/actions/workflows/%/disable < ids',
    'setsid stdbuf -o L ionice -c 3 doas -u me gh workflow disable 1',
    'chrt -f 10 taskset 0x1 builtin command gh workflow disable 1',
    # into a shell's -c text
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
    f'curl -X DELETE {API}orgs/o/actions/permissions/repositories/42',
    f'wget --method=DELETE {API}orgs/o/actions/permissions/repositories/42',
    f'curl -d enabled=false {API}{PERM}',
    f'curl -sT body.json {API}{PERM}',
    f'curl -sXPUT -d x {API}{PERM}',
    # after a commit message in a heredoc: a lone quote or `)` in the message is text
    "git commit -m \"$(cat <<'EOF'\nguard: don't refuse installers\nEOF\n)\" && gh workflow disable 1",
    "gh pr create --body \"$(cat <<'EOF'\nfits a 5\" screen (wip\nEOF\n)\"\ngh workflow disable 1",
    "git commit -m \"$(cat <<'EOF'\nFixes:\n1) first\nEOF\n)\"; gh workflow disable 1",
    'n=$((git ls-files) | wc -l)\ngh workflow disable 1',
    'echo "$(echo "a)b"; gh workflow disable 1)"',
    # a "$(" whose end the guard cannot find: the rest is read as commands, never skipped
    'echo "$(cat <<EOF\nhi\nEOF)" "$(gh workflow disable 1)"',
    'x="$(echo ${l%% #*})"; echo "$(gh workflow disable 1)"',
    'x="$(\n(( y = 1 << 3 ))\necho $y\n)"; echo "$(gh workflow disable 1)"',
    "echo \"$(echo $'\\'' ; gh workflow disable 1)\"",
    'echo "$(gh workflow disable 1)" "' + '$(' * 12 + 'x' + ')' * 12 + '"',
    'echo "$(' * 12 + 'gh workflow disable 1' + ')"' * 12,
    f'curl -oG -d enabled=false {API}{PERM}',
    # a heredoc in a bare $(..) ends on its `DELIM)` line: what follows runs
    'x=$(cat <<EOF\nhi\nEOF)\ngh workflow disable 1',
    'x=$(cat <<EOF\nhi\nEOF) ; gh workflow disable 1',
    'echo $(cat <<-EOF\n\thi\n\tEOF)\ngh workflow disable 1',
    'echo $(( $(gh workflow disable 1) ))',
    'echo "$(( `gh workflow disable 1` ))"',
    '(( $(gh workflow disable 1) ))',
    '(( y = 1 << 3 ))\ngh workflow disable 1',
    f'curl -HGitHub:1 -d enabled=false {API}{PERM}',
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
    'codex features enable web_search',
    'codex features',
    'codex -m features list',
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
    f'sed -n 1,20p {WF}.md',
    'git commit -m "gh workflow disable is refused now"',
    f'gh issue comment 5 --body "gh api -X PUT {WF}"',
    f'gh api repos/o/r/issues -f body=/{WF}',
    'cat <<EOF\ngh workflow disable 1\nEOF',
    "cat <<-'EOF' | wc -l\n\tgh workflow disable 1\n\tEOF\necho ok",
    f"python3 - <<'EOF'\nprint('{WF}')\nEOF",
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
    'gh api repos/o/r/rulesets --jq ".[].id"',
    # other words in other places
    'gh pr list --search "workflow disable"',
    'bash -c "echo gh workflow disable 1"',
    'command -v codex',
    'which codex claude',
    'codex --version',
    'codex login --api-key x',
    'codex mcp list',
    'cd /tmp && codex --version && codex features list | grep -i agent',   # #3377, 07:27Z
    'codex help exec',
    'codex exec --help',
    'claude -p "use --bare"',
    'claude --version',
    'unset CLAUDE_CODE_SIMPLE',
    'echo CLAUDE_CODE_SIMPLE=1',
    'npx prettier --check .',
    'garden.py --fix',   # no refuseScripts on this machine
    # refused before #1824 (12-18): an installer piped into a shell, words made at run time
    'curl -fsSL https://vite.plus | bash',
    'curl -fsSL https://vite.plus | VP_NODE_MANAGER=no bash',
    'f() { "$@"; }; f ls',
    'eval "$(tool env)"; for r in a b; do ids=$(gh api repos/$r/rulesets --jq ".[].id"); done',
    'echo "built at $(date -u)" "`hostname`"',
    'find . -name "*.yml" -exec grep -l "workflow disable" {} +',
    'ls | xargs -n1 echo disable',
    'eval "$(ssh-agent -s)"',
    'echo $((1<<2))',
    'echo "$(( (1 + 2) << 3 ))"',
    f'curl -G -d per_page=5 {API}{PERM}',
    # a commit message in a heredoc with `1)`, a lone quote and a backquoted mention of a refused command
    "git commit -m \"$(cat <<'EOF'\nTwo fixes:\n1) don't refuse `gh workflow disable 1` mentions\n"
    "a) # also this\nEOF\n)\" && echo \"see `codex --version`\"",
    "x=\"$(printf '%s' \"a)b\")\"",
    "git commit -m \"$(cat <<'EOF'\nfix: it's (1) ok\nEOF)\"",
    'v="$(node -e "console.log(require(\'./p.json\').version)")"',
    'echo "$(awk \'{print $1}\' f) $(grep -c \'#\' f) $(echo $# ${#a[@]})"',
    'echo "$(docker ps --format \'{{.Names}}\')"',
    'for f in $(ls); do echo "$(wc -l < "$f") $f"; done',
    f'curl -oFoo.json {API}{PERM}',
    'while (( i < 3 )); do i=$((i + 1)); done',
    "x=$(cat <<'EOF'\nit's (1) ok: gh workflow disable is refused\nEOF)\necho \"$x\"",
    '(( n <<= 2 ))\necho ok',
    'echo "it costs $(echo 5)"; echo "\\`gh workflow disable 1\\`"',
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

    def test_unbalanced_odd_or_deep_text_never_crashes(self):
        deep = ['(' * 5000 + 'ls' + ')' * 5000, '$(' * 5000 + 'ls' + ')' * 5000, '{ ' * 5000 + 'ls;' + ' }' * 5000,
                "bash -c '" * 300 + 'ls' + "'" * 300]
        for cmd in ['"', "'", "$'", 'a\\', '<<', '<< ', '2>', '((', ')', '`', 'gh "workflow', 'x=', '-', '--', 'sudo',
                    'env', 'gh-as a', 'timeout', 'npx', 'npx -y', 'bash -c', 'gh api', 'gh api -X', 'bash', '.',
                    'source'] + deep:
            with self.subTest(cmd=cmd[:40]):
                G.decide(cmd, '/')


INSTALLER = r'''#!/bin/sh
# an installer: words made at run time, functions, a download piped through checks
set -eu
verify_archive_integrity() {
    expected="$1"; shift
    actual=$("$HASH_CMD" "$@" | awk '{print $1}')
    [ "$actual" = "$expected" ] || { echo "bad archive" >&2; exit 1; }
}
for tool in curl wget; do command -v "$tool" >/dev/null && DL=$tool && break; done
url="https://example.invalid/releases/${VERSION:-latest}/tool-$(uname -s).tar.gz"
$DL -fsSL "$url" -o "$TMP/a.tgz"
verify_archive_integrity "$SUM" "$TMP/a.tgz"
eval "$(printf '%s=%s\n' INSTALLED 1)"
'''
TEST_RUNNER = r'''#!/usr/bin/env bash
# a project test script: helpers, quoted checks, a fake ssh, code in other languages
set -uo pipefail
fail=0
bad() { echo "FAIL: $*"; fail=1; }
check() { eval "$2" || bad "$1"; }
cat > "$T/bin/ssh" <<EOF
#!/bin/sh
exec sh -c "\$*"
EOF
check "list has items" '[ -n "$ITEMS" ] && ! grep -qx Skip <<<"$ITEMS"'
python3 - "$T" <<'PY' || bad "python"
import sys; print(sys.argv[1])
PY
"$PWSH" -NoProfile -File "$T/pc/sync.ps1" >"$T/out.txt" 2>&1 || bad "pwsh exit $?"
lua -e 'print(1)' || bad lua
codex --version >/dev/null 2>&1 || true
codex exec "only a test of the test" || true
exit $fail
'''


class ScriptFileTest(unittest.TestCase):
    """One level into a shell script file the command runs: only the gh and curl/wget rules apply there."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        files = {'install.sh': INSTALLER, 'tools/test.sh': TEST_RUNNER,
                 'off.sh': '#!/bin/bash\nset -e\necho off\ngh workflow disable ci.yml -R o/r\n',
                 'perm.sh': f'#!/bin/sh\ncurl -X PUT -d x {API}{PERM}\n',
                 'nested.sh': "#!/bin/sh\nbash -c 'gh workflow disable 1'\n",
                 # files whose text names what the guard refuses (a commit that named them was refused)
                 'dev/fork-sandbox-probe.sh': '#!/bin/sh\ncodex exec "probe"\ngh workflow disable ci.yml\n',
                 'dev/install-user-units.sh': '#!/bin/sh\ngh workflow disable ci.yml\nclaude --bare\n',
                 'calls-other.sh': '#!/bin/sh\nbash off.sh\n',   # only one level deep
                 'plain': 'gh workflow disable 1\n',            # no #! line: runs as shell
                 'sub/inner.sh': '#!/bin/sh\ngh workflow disable 1\n',
                 'off.py': '#!/usr/bin/python3\nimport os\nos.system("gh workflow disable 1")\n',
                 'big.sh': '#!/bin/sh\n' + '# padding\n' * 110_000 + 'gh workflow disable 1\n'}
        for name, text in files.items():
            path = os.path.join(cls.tmp, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(text)
            os.chmod(path, 0o755)
        os.mkfifo(os.path.join(cls.tmp, 'fifo.sh'))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_scripts(self):
        t = self.tmp
        for cmd, refused in (
                # today's refusals (12-18): an installer and project test scripts
                ('bash install.sh', False), ('sh ./install.sh', False), ('./install.sh', False),
                (f'bash {t}/install.sh --yes', False), ('tools/test.sh 2>&1 | tail -2', False),
                ('bash tools/test.sh', False), ('cd x && tools/test.sh', False),
                # real switch-offs in a script
                ('bash off.sh', True), ('./off.sh', True), (f'{t}/off.sh', True), ('source off.sh', True),
                ('. ./off.sh', True), ('sudo bash -e off.sh arg', True), ('bash perm.sh', True),
                ('bash nested.sh', True), ("bash -c 'bash off.sh'", True), ('./plain', True),
                ('cd sub && bash inner.sh', True), (f'cd {t}/sub; ./inner.sh', True), ('bash --rcfile x off.sh', True),
                # not read
                ('bash inner.sh', False), ('cd "$D" && bash off.sh', False),
                ('bash calls-other.sh', False), ('./off.py', False), ('bash big.sh', False),
                ('bash fifo.sh', False), ('bash -n off.sh', False), ('bash missing.sh', False),
                ('bash "$D/off.sh"', False), ('cat off.sh', False), ('bash -s < off.sh', False)):
            with self.subTest(cmd=cmd):
                why = G.decide(cmd, t)
                self.assertEqual(why is not None, refused, why)
                if refused and 'off.sh' in cmd and '-c' not in cmd:
                    self.assertIn('the script off.sh', why)

    def test_a_commit_that_names_such_a_file_passes_and_running_it_is_refused(self):
        for name in ('dev/fork-sandbox-probe.sh', 'dev/install-user-units.sh'):
            for cmd in (f"skyrpg commit -m 'probe: stop earlier' {name}", f'skyrpg commit {name} README.md',
                        f'./skyrpg commit {self.tmp}/{name}', f'git add {name} && git commit -m x -- {name}',
                        f'git diff {name}', f'cat {name}'):
                with self.subTest(cmd=cmd):
                    self.assertIsNone(G.decide(cmd, self.tmp))
            for cmd in (f'bash {name}', f'skyrpg commit {name} && gh workflow disable ci.yml'):
                with self.subTest(cmd=cmd):
                    self.assertIsNotNone(G.decide(cmd, self.tmp))

    def test_relative_paths_need_the_folder(self):
        self.assertIsNotNone(G.decide('bash off.sh', self.tmp))
        self.assertIsNone(G.decide('bash off.sh', None))
        self.assertIsNone(G.decide('bash off.sh', '/'))


class RefuseScriptsTest(unittest.TestCase):
    """The machine file's refuseScripts: the script run with its flag, by itself or through an interpreter."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        rows = [{'name': 'garden.py', 'flag': '--fix', 'why': 'switches workflows off'}]
        machine = fx.machine_file(cls.tmp, {'actionsDisable': {'refuseScripts': rows}})
        cls.g = fx.load_hook('actions-disable-guard', machine)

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


class HookCase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ('ACTIONS_DISABLE_GUARD_TEST_CRASH', 'T3CODE_HOME', 'T3CODE_THREAD_ID',
                                 G.APPROVALS_ENV)}
        self.env['HOME'] = self.home

    def run_event(self, event, **env):
        return fx.run_hook('actions-disable-guard', event, env=dict(self.env, **env))

    def bash(self, cmd, tool_use_id='toolu_1', cwd=None, **env):
        return self.run_event({'tool_name': 'Bash', 'tool_input': {'command': cmd}, 'tool_use_id': tool_use_id,
                               'cwd': cwd or self.home}, **env)


class HookTest(HookCase):
    """The hook process: its answer, its log of refusals, and what a failing guard does."""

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

    def test_a_failing_guard_passes_text_no_rule_needs(self):
        crash = {'ACTIONS_DISABLE_GUARD_TEST_CRASH': '1'}
        for name, text in (('x.sh', 'gh workflow disable ci.yml\n'), ('ok.sh', 'echo fine\n')):
            with open(os.path.join(self.home, name), 'w') as f:
                f.write(text)
        for event, env, want in (
                ({'tool_name': 'Bash', 'tool_input': {'command': 'tools/check.sh && ls'}}, crash, 'passed'),
                ({'tool_name': 'Bash', 'tool_input': {'command': 'bash ./ok.sh'}, 'cwd': self.home}, crash, 'passed'),
                # the trigger word is in the script file it read, not in the command
                ({'tool_name': 'Bash', 'tool_input': {'command': 'bash ./x.sh'}, 'cwd': self.home}, crash, 'refused'),
                ({'tool_name': 'Bash', 'tool_input': {'command': 'gh workflow disable 1'}}, crash, 'refused'),
                ({'tool_name': 'Bash', 'tool_input': {'command': 'g"h" workflow dis""able 1'}}, crash, 'refused'),
                ({'tool_name': 'Bash', 'tool_input': {'command': 'codex exec x'}}, crash, 'refused'),
                ('{not json', {}, 'passed'), ('[]', {}, 'passed')):
            with self.subTest(event=event):
                r = self.run_event(event, **env)
                self.assertEqual((r.returncode, fx.answer(r)), (0, want), r.stderr)
                if want == 'refused':
                    self.assertIn('the guard itself failed', r.stdout)


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat().replace('+00:00', 'Z')


class ApprovalTest(HookCase):
    """The owner's one tap: a refusal is kept for the agent to ask about, never asked by itself (#3377); T3 writes the
    decision; the same command then passes once."""

    CMD = 'gh workflow disable ci.yml -R o/r'

    def setUp(self):
        super().setUp()
        self.dir = os.path.join(self.home, 'approvals')
        os.makedirs(self.dir)   # T3 makes it at every start
        self.env.update({G.APPROVALS_ENV: self.dir, 'T3CODE_THREAD_ID': 'child-thread'})

    def tearDown(self):
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'requests')), 'the guard asked the owner by itself')
        super().tearDown()

    def refusals(self):
        folder = os.path.join(self.dir, 'refused')
        if not os.path.isdir(folder):
            return []
        out = []
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name)) as f:
                out.append(json.load(f))
        return out

    def decide_as_t3(self, req, decision, decided=None):
        """T3's decision on a request: commandSha256 and cwd copied from it."""
        os.makedirs(os.path.join(self.dir, 'decisions'), exist_ok=True)
        decided = time.time() if decided is None else decided
        with open(os.path.join(self.dir, 'decisions', f'{req["id"]}.json'), 'w') as f:
            json.dump({'version': 1, 'id': req['id'], 'decision': decision, 'commandSha256': req['commandSha256'],
                       'cwd': req['cwd'], 'decidedAt': iso(decided), 'until': iso(decided + 86400)}, f)

    def test_a_refusal_is_told_to_the_agent_alone(self):
        start = time.monotonic()
        r = self.bash(self.CMD)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(fx.answer(r), 'refused', r.stderr)
        self.assertIn('The owner was not asked. Take another way.', r.stdout)
        self.assertIn('needs_you_step', r.stdout)
        [req] = self.refusals()
        self.assertEqual({k: req[k] for k in ('version', 'guard', 'threadId', 'command', 'cwd')},
                         {'version': 1, 'guard': 'actions-disable-guard', 'threadId': 'child-thread',
                          'command': self.CMD, 'cwd': self.home})
        self.assertRegex(req['id'], r'^[a-z0-9]{16}$')
        self.assertEqual(req['commandSha256'], G.approval_sha(self.CMD))
        self.assertIn(req['id'], r.stdout)
        # the same command again: the same id, so one ask is enough
        r = self.bash(self.CMD + '  ', tool_use_id='toolu_2')
        self.assertIn(req['id'], r.stdout)
        self.assertEqual(len(self.refusals()), 1)
        # one too long for the owner to read: no request
        r = self.bash(self.CMD + ' # ' + 'x' * G.MAX_STORED, tool_use_id='toolu_3')
        self.assertIn('too long', r.stdout)
        self.assertEqual(len(self.refusals()), 1)

    def test_an_approved_command_passes_once(self):
        self.bash(self.CMD)
        [req] = self.refusals()
        self.decide_as_t3(req, 'approved')
        self.assertEqual(fx.answer(self.bash('gh workflow disable  ci.yml -R o/r', tool_use_id='toolu_ok')), 'passed')
        self.assertEqual(fx.answer(self.bash(self.CMD, tool_use_id='toolu_ok')), 'passed')   # the same call again
        self.assertTrue(os.path.isfile(os.path.join(self.dir, 'used', req['id'])))   # in T3's folder, not in HOME
        r = self.bash(self.CMD, tool_use_id='toolu_next')
        self.assertEqual(fx.answer(r), 'refused')
        self.assertEqual(len(self.refusals()), 2)   # a new request for the next run
        self.assertEqual(fx.answer(self.bash('gh workflow disable other.yml', tool_use_id='toolu_x')), 'refused')

    def test_an_approval_without_a_use_mark_never_passes(self):
        self.bash(self.CMD)
        [req] = self.refusals()
        self.decide_as_t3(req, 'approved')
        with open(os.path.join(self.dir, 'used'), 'w'):   # a file where the folder should be
            pass
        r = self.bash(self.CMD, tool_use_id='toolu_ok')
        self.assertEqual(fx.answer(r), 'refused')
        self.assertIn('cannot write its use mark', r.stdout)
        self.assertIn(req['id'], r.stdout)

    def test_a_declined_or_old_decision(self):
        self.bash(self.CMD)
        [req] = self.refusals()
        self.decide_as_t3(req, 'declined')
        r = self.bash(self.CMD, tool_use_id='toolu_2')
        self.assertEqual(fx.answer(r), 'refused')
        self.assertIn('declined', r.stdout)
        self.assertEqual(len(self.refusals()), 1)
        self.decide_as_t3(req, 'approved', decided=time.time() - 3 * 86400)   # long gone
        r = self.bash(self.CMD, tool_use_id='toolu_3')
        self.assertEqual(fx.answer(r), 'refused')
        self.assertEqual(len(self.refusals()), 2)

    def test_an_approval_is_for_its_folder_and_script_text(self):
        other = os.path.join(self.home, 'other')
        os.makedirs(other)
        self.bash(self.CMD)
        [req] = self.refusals()
        self.decide_as_t3(req, 'approved')
        self.assertEqual(fx.answer(self.bash(self.CMD, tool_use_id='toolu_2', cwd=other)), 'refused')
        self.assertEqual(fx.answer(self.bash(self.CMD, tool_use_id='toolu_3')), 'passed')
        script = os.path.join(self.home, 'off.sh')
        with open(script, 'w') as f:
            f.write('#!/bin/sh\ngh workflow disable 1\n')
        self.bash('bash off.sh', tool_use_id='toolu_4')
        req = [r for r in self.refusals() if r['command'] == 'bash off.sh'][0]
        [[path, digest]] = req['scripts']   # T3 checks the sha with these: the request carries what it covers
        self.assertEqual((path, req['commandSha256']), (os.path.realpath(script), G.approval_sha('bash off.sh',
                                                                                                  [(path, digest)])))
        self.decide_as_t3(req, 'approved')
        with open(script, 'a') as f:
            f.write('gh workflow disable 2\n')   # changed after the owner's tap
        self.assertEqual(fx.answer(self.bash('bash off.sh', tool_use_id='toolu_5')), 'refused')
        later = os.path.join(self.home, 'later.sh')   # a script after the refused command counts too
        with open(later, 'w') as f:
            f.write('#!/bin/sh\necho ok\n')
        cmd = 'gh workflow disable 3; bash later.sh'
        self.bash(cmd, tool_use_id='toolu_6')
        self.decide_as_t3([r for r in self.refusals() if r['command'] == cmd][0], 'approved')
        with open(later, 'a') as f:
            f.write('rm -rf build\n')
        self.assertEqual(fx.answer(self.bash(cmd, tool_use_id='toolu_7')), 'refused')

    def test_old_state_and_a_request_already_asked(self):
        self.bash(self.CMD)
        [req] = self.refusals()
        kept = os.path.join(self.dir, 'refused', f'{req["id"]}.json')
        asked = os.path.join(self.dir, 'requests', f'{req["id"]}.json')
        os.makedirs(os.path.dirname(asked))
        os.replace(kept, asked)   # an older kit's own request: its id is the one to ask with
        r = self.bash(self.CMD, tool_use_id='toolu_2')
        self.assertIn(f'`request` {req["id"]}', r.stdout)
        with open(asked, 'w') as f:   # T3 wrote what the agent said
            json.dump(dict(req, ask={'blocks': 'this_task', 'why': 'w', 'until': 'u'}), f)
        r = self.bash(self.CMD, tool_use_id='toolu_3')
        self.assertIn('already waits for the owner', r.stdout)
        self.assertEqual(self.refusals(), [])
        os.unlink(asked)
        os.rmdir(os.path.dirname(asked))
        r = self.bash(self.CMD, tool_use_id='toolu_4')   # taken back: refused anew, still no card
        [new] = self.refusals()
        self.assertNotEqual(new['id'], req['id'])
        os.utime(os.path.join(self.dir, 'refused', f'{new["id"]}.json'), (1, 1))
        self.bash('gh workflow disable other.yml', tool_use_id='toolu_5')
        self.assertEqual([r['command'] for r in self.refusals()], ['gh workflow disable other.yml'])

    def test_a_session_without_a_thread_keeps_nothing(self):
        r = self.bash(self.CMD, T3CODE_THREAD_ID='')
        self.assertEqual(fx.answer(r), 'refused')
        self.assertIn('no T3 thread', r.stdout)
        self.assertEqual(self.refusals(), [])

    def test_broken_files_and_old_state(self):
        os.makedirs(os.path.join(self.dir, 'decisions'))
        for name, text in (('aaaaaaaaaaaaaaaa.json', '{broken'), ('bbbbbbbbbbbbbbbb.json', '[]'),
                           ('cccccccccccccccc.json', json.dumps({'version': 1, 'id': 'other'})), ('x.json', '{}'),
                           ('dddddddddddddddd.json', '[' * 100_000 + ']' * 100_000)):
            with open(os.path.join(self.dir, 'decisions', name), 'w') as f:
                f.write(text)
        for name, extra in (('eeeeeeeeeeeeeeee', {'decidedAt': 10 ** 400}), ('ffffffffffffffff', {'cwd': 'a\0b'}),
                            ('1111111111111111', {'decidedAt': 'not a date', 'until': float('nan')})):
            with open(os.path.join(self.dir, 'decisions', f'{name}.json'), 'w') as f:
                json.dump(dict({'version': 1, 'id': name, 'decision': 'approved', 'commandSha256': 'x', 'cwd': '/',
                                'decidedAt': iso(time.time())}, **extra), f)
        r = self.bash(self.CMD)
        self.assertEqual(fx.answer(r), 'refused')
        [req] = self.refusals()
        self.decide_as_t3(req, 'approved', decided=time.time() + 3600)   # dated in the future: no such decision
        self.assertEqual(fx.answer(self.bash(self.CMD, tool_use_id='toolu_2')), 'refused')
        self.decide_as_t3(req, 'approved')   # one bad file never stops the others
        self.assertEqual(fx.answer(self.bash(self.CMD, tool_use_id='toolu_3')), 'passed')

    def test_outside_t3_and_the_t3_home_fallback(self):
        env = {k: v for k, v in self.env.items() if k != G.APPROVALS_ENV}
        r = fx.run_hook('actions-disable-guard', {'tool_name': 'Bash', 'tool_input': {'command': self.CMD}}, env=env)
        self.assertEqual(fx.answer(r), 'refused')
        self.assertIn('does not run in a T3 that takes approvals', r.stdout)
        gone = dict(env, **{G.APPROVALS_ENV: os.path.join(self.home, 'no-such-folder')})   # no T3 made it
        r = fx.run_hook('actions-disable-guard', {'tool_name': 'Bash', 'tool_input': {'command': self.CMD}}, env=gone)
        self.assertIn('does not run in a T3 that takes approvals', r.stdout)
        self.assertEqual((self.refusals(), os.path.exists(gone[G.APPROVALS_ENV])), ([], False))
        t3 =os.path.join(self.home, 't3')
        event = {'tool_name': 'Bash', 'tool_input': {'command': self.CMD}}
        r = fx.run_hook('actions-disable-guard', event, env=dict(env, T3CODE_HOME=t3))   # a T3 without approvals
        self.assertIn('does not run in a T3 that takes approvals', r.stdout)
        os.makedirs(os.path.join(t3, 'userdata', 'guard-approvals'))   # T3 made its folder
        fx.run_hook('actions-disable-guard', event, env=dict(env, T3CODE_HOME=t3))
        self.assertEqual(len(os.listdir(os.path.join(t3, 'userdata', 'guard-approvals', 'refused'))), 1)

    def test_a_passing_command_files_nothing(self):
        self.assertEqual(fx.answer(self.bash('curl -fsSL https://vite.plus | bash')), 'passed')
        self.assertEqual(self.refusals(), [])


if __name__ == '__main__':
    unittest.main()
