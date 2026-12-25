#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/overseer-guard (the Claude Code hook that keeps T3's overseer sessions, the
assistant and project orchestrators, from running long work). Its settings entry (the marker gate, open on every
failure) is tested in wiring.test.py.

  python3 -I -B fork-kit/agent-guards/tests/overseer.test.py
"""
import fcntl, json, os, runpy, shutil, subprocess, sys, tempfile, time, unittest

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
DROP, DIR = object(), object()                          # settings: leave this key out of the machine file
NO_SESSION = {'session_id': None}
BUDGET_SPENT = [post(130_000)]          # 130 s of the 120 s budget
STOP = {'hook_event_name': 'Stop', 'session_id': SID, 'prompt_id': PROMPT}
# many quick calls: 1 s of tool time, and the turn began 700 s ago
LONG_TURN = {'state': json.dumps({'prompt': PROMPT, 'spentMs': 1000, 'at': time.time(),
                                  'startedAt': time.time() - 700})}
PY_EDIT = "python3 - <<'EOF'\np = 'src/a.ts'\ns = open(p).read()\nopen(p, 'w').write(s.replace('a', 'b'))\nEOF"
# a comment or commit message as agents write it: "$(cat <<'EOF' ... EOF)", its text with an apostrophe or a lone )
def message(text, start='gh issue comment 1 --body', word="'EOF'", end='EOF\n)'):
    return f'{start} "$(cat <<{word}\n{text}\n{end}"'


COMMIT = message("don't count twice", 'git -C {out} commit -m')
OPTIONS = 'Options:\n1) merge now\n2) wait\n\nChecks: `vp run check:changed` passed.'
HEREDOC = "cat > {own}/STATE.md <<'EOF'\nwait for the merge\nsu note: vp test run\nEOF"
# (name, events before, the call, its answer: passed | refused | rewritten, what the answer says, options)
#   options: marker (default True), machine ('garbled': a file that does not parse), nolib (a copy without the kit's
#   lib), state (the turn file's text, or DIR: a folder), stateDir ('file': a path that is a file), settings (more
#   overseerGuard keys; logOnly is false unless a row sets it, DROP leaves it out), held (the turn state's lock is held
#   by another process during the call), logged (what the last line of the guard's log says it did), logged_once (and
#   no other line of the log says that), old ({path in stateDir: kept}: files made 10 days old before the call, and
#   whether each is still there after it)
# {repo} is a checkout with src/a.ts, {own} (editDirs) a folder of another one with link -> {repo}/src, {out} a folder in none, {state} stateDir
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
    # the text of a heredoc inside "$( )" is no command, whatever quotes and parentheses it holds
    *((f'a comment from a heredoc in quotes: {name}', [], bash(c, **SHORT), 'passed', '', {}) for name, c in (
        ('an apostrophe', message("It's fixed (we don't need a second round). `pnpm test` passed on the head.")),
        ('a lone )', message(OPTIONS)), ('no parentheses', message(OPTIONS.replace(')', '.'))),
        ('a lone "', message('a 5" disk; $(pnpm test) (')), ('a tab before the end', message(
            "don't\n\t`pnpm test`", word="-'EOF'", end='\tEOF\n)')),
        ('ended by EOF)', message("don't `pnpm test`", end='EOF)')),
        ('an escaped delimiter', message("don't `pnpm test`", word='\\EOF')),
        ('not in quotes', "git log --grep $(cat <<'EOF'\nit's a) `pnpm test`\nEOF\n)"),
        ('two of them', message("don't `pnpm test`") + ' && ' + message("can't; 1) `pnpm test`")),
        ('a short command after it', COMMIT + ' && git status'))),
    # ... and what comes after that text is still read
    *((f'{name}: the build is seen', [], bash(c, **SHORT), 'refused', 'builds or tests', {}) for name, c in (
        ('a commit, then a build', message('fix the row', 'git commit -m') + ' && pnpm test'),
        ("a commit with don't, then a build", COMMIT + ' && pnpm test'),
        ('a commit with a lone ), then a build', message(OPTIONS, 'git commit -m') + '\npnpm test'),
        ('a build after EOF) and an apostrophe', message("don't", end='EOF)') + ' && pnpm test'),
        ('a build after an escaped delimiter', message("don't", word='\\EOF') + '; pnpm test'),
        ('a build after the heredoc, in the same $( )', message("don't", end='EOF\npnpm test)')),
        ('a build after two of them', message("don't") + '; ' + message('1) x') + '; pnpm test'),
        ('a nested $( ) with a build', 'echo "$(echo "$(echo \')\'; pnpm test)")"'),
        ('a bare delimiter: the shell runs $( ) in the text', message("it's $(pnpm test)", word='EOF')),
        ('a bare delimiter: the shell runs backticks in the text', 'cat <<EOF\nit\'s `pnpm test`\nEOF'),
        ('a build after a sum with <<', 'echo $((1 << 3))\npnpm test'),
        ('a build in a sum', 'echo $(( $(pnpm test) + 1 ))'),
        ('a here-string fed to a shell', 'bash <<< "pnpm test"'),
        ('a build after a here-string', 'cat <<< "a b"\npnpm test'))),
    ("a commit with don't, then sed -i in a checkout", [], bash(COMMIT + '; sed -i s/x/y/ a.ts', **SHORT), 'refused',
     'writes a.ts', {}),
    ('escaped backticks in a bare heredoc are text', [], bash('cat <<EOF\n\\`pnpm test\\`\nEOF', **SHORT), 'passed',
     '', {}),
    # commands that only look, and an & or | that starts nothing in the background
    *((f'{c}: only looks', [], bash(c, **SHORT), 'passed', '', {}) for c in (
        'command -v vitest', 'command -V tmux', 'git log |& head', 'echo $((3 & 1))', 'docker compose ps',
        'docker compose -f x.yml ps', 'tmux ls', 'pytest --version', 'make -n all', 'yarn --version')),
    *((f'{c}: is work', [], bash(c, **SHORT), 'refused', 'builds or tests', {}) for c in (
        'command make all', 'docker compose up', 'pytest -q --version-x', 'git log |& pnpm test', 'uv run pytest',
        'uv run --with x -m pytest', 'poetry run pytest -q', 'uvx pytest', 'bash scripts/run.test.sh', 'npm t',
        'dotnet test', 'swift build')),
    ('a bare yarn installs', [], bash('yarn', **SHORT), 'refused', 'installs', {}),
    ('tmux new', [], bash('tmux new -d x', **SHORT), 'refused', 'starts a server', {}),
    # transcripts by path, not by a mention of one in a text
    *((f'{c}: names no transcript', [], bash(c, **SHORT), 'passed', '', {}) for c in (
        'gh issue comment 1 --body "the hook reads ~/.claude and more"',
        'git commit -m "skip ~/.claude/projects/ here"', 'grep -rn x src/subagents/list.ts',
        'tail -3 ~/.claude/projects/p/s1/tool-results/b1.txt')),
    *((f'{c}: names a transcript', [], bash(c, **SHORT), 'refused', 'agent transcripts', {}) for c in (
        'gh issue comment 1 --body-file ~/.claude/projects/p/s.jsonl', 'echo "$(cat ~/.claude/projects/p/s.jsonl)"',
        'cat s1/subagents/agent-1.jsonl', 'cat ~/.claude/projects/p/s1/tool-results/../../s.jsonl',
        "python3 -c \"print(open('/home/u/.claude/projects/p/s.jsonl').read())\"")),
    ('a Read of source code in a subagents folder', [], pre('Read', file_path='/repo/src/subagents/list.ts'), 'passed',
     '', {}),
    ("a Read of Claude Code's saved output", [],
     pre('Read', file_path='/home/u/.claude/projects/p/s1/tool-results/b.txt'), 'passed', '', {}),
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
    # 5: a garbled, empty or older state starts a fresh turn (fail open), and says so in the log
    ('an empty turn state: a fresh turn', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'state': '', 'logged': 'reset'}),
    ('a turn state that is not JSON: a fresh turn', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'state': '{"prompt": "prompt-1", "spe', 'logged': 'reset'}),
    ('a turn state without spentMs: a fresh turn', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'state': json.dumps({'prompt': PROMPT, 'at': time.time()}), 'logged': 'reset'}),
    ("an older kit's locked state: its turn is not locked", [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'state': json.dumps({'prompt': PROMPT, 'spentMs': 0, 'locked': True, 'at': time.time()})}),
    ('a garbled turn state still counts the calls after it', [post(130_000)], pre('Read', file_path='/repo/a.ts'),
     'refused', 'over the overseer budget of 120 s', {'state': ''}),
    # 6: a turn state that is a folder: no turn limits, logged once in the turn
    ('a turn state that is a folder: no limits, logged once', [pre('Read', file_path='/repo/a.ts')],
     pre('Read', file_path='/repo/a.ts'), 'passed', '', {'state': DIR, 'logged_once': 'no-limit'}),
    # 3: the state lock is waited on LOCK_WAIT_SECONDS at most, well under the entry's timeout
    ('a turn state lock held by another call: no limits, no hang', [], pre('Read', file_path='/repo/a.ts'), 'passed',
     '', {'held': True, 'logged': 'no-limit'}),
    # 3: the guard's own error lets the call run, and is logged (a path it cannot place is no error: issue 2705)
    ("the guard's own error: the call runs", [], dict(pre('Edit', file_path='{own}/a.ts'), tool_name=['Edit']),
     'passed', '', {'logged': 'error'}),
    ('a path with a NUL byte is unknown, not an error', [], pre('Edit', file_path='{own}/a\u0000b'), 'refused',
     'edits only its own folders', {'logged': 'refuse'}),
    # 7: events without a session id do not share one turn state
    ('no session id: no shared turn', [dict(post(130_000), **NO_SESSION)],
     dict(pre('Read', file_path='/repo/a.ts'), **NO_SESSION), 'passed', '', {}),
    ('no session id: no limits, logged once in the turn', [dict(pre('Read', file_path='/repo/a.ts'), **NO_SESSION)],
     dict(pre('Read', file_path='/repo/a.ts'), **NO_SESSION), 'passed', '', {'logged_once': 'no-limit'}),
    ('no session id: the other rules stand', [], dict(bash('vp run build', **SHORT), **NO_SESSION), 'refused',
     'builds or tests', {}),
    ('an empty turn state, then a new prompt', [pre('Read', file_path='/repo/a.ts')],
     pre('Read', prompt='prompt-2', file_path='/repo/a.ts'), 'passed', '', {'state': ''}),
    *((f'a turn state with spentMs {n[:9]}: a fresh turn, the rules stand', [], bash('vp run build', **SHORT),
       'refused', 'builds or tests', {'state': f'{{"prompt": "{PROMPT}", "spentMs": {n}, "at": {time.time()}}}'})
      for n in ('Infinity', 'NaN', '1' + '0' * 400)),
    # a call of the turn before that ends late does not undo the new turn's time
    ('a late end of an earlier call: the new turn keeps its time', [post(130_000, 'prompt-2'), post(200_000)],
     pre('Read', prompt='prompt-2', file_path='/repo/a.ts'), 'refused', 'over the overseer budget of 120 s', {}),
    ('a state folder it cannot use does not lock it', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'stateDir': 'file'}),
    ('a state folder it cannot use: the other rules stand', [], bash('vp run build', **SHORT), 'refused',
     'builds or tests', {'stateDir': 'file'}),
    ('a garbled machine file: built-in defaults, not locked', [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'machine': 'garbled'}),
    # 1: every fallback is log-only; only an explicit "logOnly": false refuses
    ('a garbled machine file: log-only, a build runs and is logged', [], bash('vp run build', **SHORT), 'passed', '',
     {'machine': 'garbled', 'logged': 'refuse'}),
    ('a lib that cannot load: log-only, a build runs and is logged', [], bash('vp run build', **SHORT), 'passed', '',
     {'nolib': True, 'logged': 'refuse'}),
    ('a lib that cannot load: a read', [], pre('Read', file_path='/repo/a.ts'), 'passed', '', {'nolib': True}),
    ('no logOnly key: log-only, a build runs and is logged', [], bash('vp run build', **SHORT), 'passed', '',
     {'settings': {'logOnly': DROP}, 'logged': 'refuse'}),
    ('logOnly "false" as text: a bad key, log-only', [], bash('vp run build', **SHORT), 'passed', '',
     {'settings': {'logOnly': 'false'}, 'logged': 'refuse'}),
    ('logOnly false: a build is refused', [], bash('vp run build', **SHORT), 'refused', 'builds or tests',
     {'settings': {'logOnly': False}}),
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
    # a Stop that agent-slots or bg-guard blocks goes on under the same prompt id: it keeps the time it spent
    ('a Stop another hook blocks: the same turn goes on', [*BUDGET_SPENT, STOP], pre('Read', file_path='/repo/a.ts'),
     'refused', 'over the overseer budget of 120 s', {}),
    ('a turn that ended, woken by a task notification (a new prompt id)', [*BUDGET_SPENT, STOP],
     pre('Read', prompt='prompt-2', file_path='/repo/a.ts'), 'passed', '', {}),
    ('a Stop without prompt ids ends the turn', [post(130_000, None), dict(STOP, prompt_id=None)],
     pre('Read', prompt=None, file_path='/repo/a.ts'), 'passed', '', {}),
    # the prune removes only the guard's own idle files, in its own folder
    ("a new turn prunes only the guard's own idle files", [], pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'old': {'notes.md': True, 'queue.json': True, 'turns/notes.md': True, 'turns/s2.json': False,
              'turns/s2.json.lock': False, 'turns/s2.json.77.tmp': False}}),
    # the turn states cannot be undone from the session, even when editDirs covers stateDir
    ('a command that removes its turn state', [], bash('rm -f {state}/turns/overseer-session.json', **SHORT),
     'refused', 'turn states', {}),
    *((f'a command that removes the folder of its turn state: {c}', [], bash(c, **SHORT), 'refused', 'turn states', {})
      for c in ('rm -rf {state}', 'cd {state} && rm -rf turns', 'rm -rf {state}/*', 'mv {state} {out}/x',
                "find {state} -name '*.json' -delete", 'find {state} -type f -exec rm {} +', 'chmod 000 {state}',
                'cd {state}; cd turns; echo x > s.json', 'S={state}; rm -rf "${S:?}"')),
    ("a command that writes Claude Code's settings", [], bash('echo {} > ~/.claude/settings.json', **SHORT), 'refused',
     "Claude Code's own settings", {}),
    *((f'{c}: its turn state stays', [], bash(c, **SHORT), 'passed', '', {})
      for c in ('rm -f {state}/brief.md', 'mv {out}/brief.md {state}/', 'ls {state}')),
    ('a Write of its turn state, stateDir in editDirs', [],
     pre('Write', file_path='{state}/turns/overseer-session.json', content='{}'), 'refused', 'turn states',
     {'settings': {'editDirs': ['{state}']}}),
    ('a brief in stateDir, stateDir in editDirs', [], bash('cat > {state}/brief.md <<EOF\nx\nEOF', **SHORT), 'passed',
     '', {'settings': {'editDirs': ['{state}']}}),
    # wrappers with a value before the command, and env -S / flock -c text
    *((f'a build behind {c.split()[0]} {c.split()[1]}', [], bash(c, **SHORT), 'refused', 'builds or tests', {})
      for c in ('flock /tmp/l pnpm test', 'taskset 0x1 make all', 'taskset -c 0-3 make all', 'chrt -f 10 make all',
                'env -S "pnpm test"', "flock /tmp/l -c 'vp run build'")),
    # more ways to change a checkout
    *((f'{c.split()[0]} {c.split()[1]} in a checkout', [], bash(f'cd {{repo}} && {c}', **SHORT), 'refused',
       'in a git checkout', {}) for c in ('rm src/a.ts', 'git checkout main', 'git stash pop', 'truncate -s0 src/a.ts')),
    *((f'{c} in a checkout', [], bash(f'cd {{repo}} && {c}', **SHORT), 'refused', 'in a git checkout', {}) for c in (
        'git -c a.b=c merge --stat topic', 'git revert -n HEAD', 'git clean -fd', 'mv src/a.ts {out}/',
        'find src -name "*.ts" -delete', 'find src -name "*.ts" -exec rm {} +', 'rsync -a host:/srv/x/ src/',
        'gh pr checkout 5', 'curl -sSLo a.ts http://x', 'curl -O http://x/a.ts', 'wget -O a.ts http://x',
        'wget http://x/a', 'tar xf {out}/a.tar', 'unzip {out}/a.zip', 'cp -t . {out}/x', 'mv -t {out} src/a.ts',
        'sort -o a.ts a.ts', 'ln -f {out}/x a.ts', 'ln src/a.ts {out}/x.ts', 'cp -l src/a.ts {out}/x.ts',
        'git submodule update', 'npx prettier --write src', '(cd {out}); echo x > a.ts', 'echo $(cd {out}); echo x > a.ts')),
    *((f'{c}: the checkout stays as it is', [], bash(f'cd {{repo}} && {c}', **SHORT), 'passed', '', {}) for c in (
        'curl -s -o /dev/null http://x', 'curl -so {out}/a http://x', 'wget -qO- http://x', 'wget -P {out} http://x',
        'tar tf {out}/a.tar', 'tar xf {out}/a.tar -C {out}', 'unzip -l {out}/a.zip', 'unzip {out}/a.zip -d {out}',
        'cp -t {out} src/a.ts', 'sort src/a.ts', 'ln -s {repo}/src/a.ts {out}/x.ts', 'git submodule status',
        'npx prettier --check src', '(cd {out}; echo x > a.ts)', 'gh pr view 5')),
    # git is read by its subcommand: a word that only looks like one, a dry run or --help changes nothing
    *((f'{c} in a checkout', [], bash(f'cd {{repo}} && {c}', **SHORT), 'passed', '', {}) for c in (
        'git stash list', 'git log --grep merge', 'git log -S reset', 'git show stash', 'git help merge',
        'git rebase --help', 'git clean -nd', 'git rm --dry-run src/a.ts', 'git apply --check {out}/x.patch',
        'rsync -a src/ host:/srv/x', 'rsync -a src/ me@host::mod/x')),
    ("the time a question waits for its answer", [post(900_000, tool='AskUserQuestion')],
     pre('Read', file_path='/repo/a.ts'), 'passed', '', {}),
    ('log-only: a build runs and is logged', [], bash('vp run build', **SHORT), 'passed', '',
     {'settings': {'logOnly': True}, 'logged': 'refuse'}),
    ('log-only: past the budget', BUDGET_SPENT, pre('Read', file_path='/repo/a.ts'), 'passed', '',
     {'settings': {'logOnly': True}, 'logged': 'refuse'}),
    ('log-only: nothing is cut, a call that ran over is logged', [post(40_000, tool='Bash', command='git log')],
     bash('git log'), 'passed', '', {'settings': {'logOnly': True}, 'logged': 'cut'}),
    ('a refusal is logged too', [], bash('vp run build', **SHORT), 'refused', 'builds or tests', {'logged': 'refuse'}),
    # 2: a locked overseer still writes its own notes, briefs and queue files, so it can hand the work on
    ('past the budget: a Write into editDirs', BUDGET_SPENT, pre('Write', file_path='{own}/notes.md', content='x'),
     'passed', '', {}),
    ('past the budget: an Edit of a queue file in editDirs', BUDGET_SPENT,
     pre('Edit', file_path='{own}/queue/w-1.json', old_string='a', new_string='b'), 'passed', '', {}),
    # Claude Code edits a file only after a Read of it in the session
    ('past the budget: a Read in editDirs', BUDGET_SPENT, pre('Read', file_path='{own}/queue/w-1.json'), 'passed', '',
     {}),
    # a path counts by where it really leads
    ('past the budget: a NotebookEdit in editDirs', BUDGET_SPENT, pre('NotebookEdit', notebook_path='{own}/n.ipynb'),
     'passed', '', {}),
    *((f'{tool} that leaves editDirs by {how}', [], pre(tool, **{key: path}), 'refused', 'edits only its own folders',
       {}) for how, path in (('..', '{own}/../x.md'), ('a link', '{own}/link/a.ts'))
      for tool, key in (('Edit', 'file_path'), ('NotebookEdit', 'notebook_path'))),
    ('past the budget: a Read that leaves editDirs by a link', BUDGET_SPENT, pre('Read', file_path='{own}/link/a.ts'),
     'refused', 'over the overseer budget of 120 s', {}),
    ('past the budget: a Write outside editDirs', BUDGET_SPENT, pre('Write', file_path='{out}/notes.md', content='x'),
     'refused', 'over the overseer budget of 120 s', {}),
    # 4: pass tools by their exact names: another MCP server's tool of the same name does not pass a locked turn
    *((f"past the budget: another server's {t}", BUDGET_SPENT, pre(f'mcp__other__{t}', run_in_background=True),
       'refused', 'over the overseer budget of 120 s', {}) for t in ('send_to_user', 'delegate_task', 'Agent', 'Task',
                                                                     'ToolSearch', 'wait_for')),
    ("another server's Task is not a sub-agent", [], pre('mcp__other__Task'), 'passed', '', {}),
]


def codex(event, turn=PROMPT):
    """The event as Codex sends it: its turn is turn_id, there is no prompt_id."""
    return dict({k: v for k, v in event.items() if k != 'prompt_id'}, turn_id=turn)


# Codex and Antigravity (issue 1510 S4): provider-hooks runs the guard with PROVIDER_HOOKS set, and the role comes
# from T3's overseer-threads.json, by the Codex session id or by the thread id in the hook's env
O_THREAD = 'thread:orchestrator'
CODEX_ROLE = {'name': 'codex', 'file': {'threads': {O_THREAD: 'orchestrator'}, 'sessions': {SID: O_THREAD}}}
AGY_ROLE = {'name': 'antigravity', 'file': {'threads': {O_THREAD: 'orchestrator'}, 'sessions': {}},
            'thread': O_THREAD}
ROWS += [
    ('codex overseer, by its session: a build is refused', [], codex(bash('vp run build')), 'refused',
     'builds or tests', {'provider': CODEX_ROLE, 'marker': False}),
    ('codex thread without a role: a build passes', [], codex(bash('vp run build')), 'passed', '',
     {'provider': dict(CODEX_ROLE, file={'threads': {}, 'sessions': {}}), 'marker': False}),
    ('codex overseer: no overseer-threads.json, the guard stays out', [], codex(bash('vp run build')), 'passed', '',
     {'provider': dict(CODEX_ROLE, file=None), 'marker': False}),
    ('codex overseer: a sub-agent passes', [], dict(codex(bash('vp run build')), agent_id='a1'), 'passed', '',
     {'provider': CODEX_ROLE, 'marker': False}),
    ('antigravity overseer, by the thread in its env: a build is refused', [],
     dict(bash('vp run build'), prompt_id=None), 'refused', 'builds or tests', {'provider': AGY_ROLE, 'marker': False}),
    # the timeout is Claude Code's input: the other CLIs keep their own, nothing is cut or refused for it
    ('codex overseer: no Bash timeout cap', [], codex(bash('ls')), 'passed', '',
     {'provider': CODEX_ROLE, 'marker': False}),
    ("codex overseer: its turn_id is the turn, so the wall limit holds", [], codex(pre('Read', file_path='/repo/a.ts')),
     'refused', 'over the overseer limit of 600 s', {'provider': CODEX_ROLE, 'marker': False, **LONG_TURN}),
    ('antigravity overseer: no turn id, so no turn limits', [],
     dict(pre('Read', file_path='/repo/a.ts'), prompt_id=None), 'passed', '',
     {'provider': AGY_ROLE, 'marker': False, **LONG_TURN}),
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

    def run_row(self, before, call, opts):  # noqa: C901 - one row's whole set-up
        tmp = tempfile.mkdtemp(dir=self.tmp)
        own, state, home, repo, out = (os.path.join(tmp, d) for d in ('ops/own', 'state', 'home', 'repo', 'out'))
        for d in (own, home, out, os.path.join(tmp, 'ops', '.git'), os.path.join(repo, 'src')):
            os.makedirs(d)
        for name in ('.git', 'src/a.ts'):          # .git is a file in a worktree
            open(os.path.join(repo, name), 'w').close()
        os.symlink(os.path.join(repo, 'src'), os.path.join(own, 'link'))
        if opts.get('stateDir') == 'file':
            open(state, 'w').close()
        else:
            os.makedirs(state)
        logs = state
        if opts.get('machine') == 'garbled' or opts.get('nolib'):    # the built-in stateDir, under HOME
            logs = os.path.join(home, '.local', 'state', 'overseer-guard')
        if opts.get('machine') == 'garbled':
            machine = fx.machine_file(tmp, text='{"version": 1, "agent-guards": ')
        else:
            section = {'logOnly': False, 'stateDir': state, 'editDirs': [own],
                       **({'t3ServerState': os.path.join(tmp, 't3', 'server-runtime.json')}
                          if opts.get('provider') else {}),
                       'refuseCommands': [{'match': r'guest-run\b', 'why': 'runs a VM guest script'}],
                       **{k: [state if x == '{state}' else x for x in v] if k == 'editDirs' else v
                          for k, v in opts.get('settings', {}).items()}}
            machine = fx.own_machine(tmp, {'overseerGuard': {k: v for k, v in section.items() if v is not DROP}})
        turns = os.path.join(state, 'turns')
        if opts.get('state') is DIR:
            os.makedirs(os.path.join(turns, SID + '.json'))
        elif 'state' in opts:
            os.makedirs(turns)
            with open(os.path.join(turns, SID + '.json'), 'w') as f:
                f.write(opts['state'])
        for name in opts.get('old', {}):
            os.makedirs(os.path.dirname(os.path.join(state, name)), exist_ok=True)
            open(os.path.join(state, name), 'w').close()
            os.utime(os.path.join(state, name), (time.time() - 10 * 86400,) * 2)
        hook = None
        if opts.get('nolib'):
            os.makedirs(os.path.join(tmp, 'bare', 'bin'))
            hook = shutil.copy(os.path.join(fx.BIN, 'overseer-guard'), os.path.join(tmp, 'bare', 'bin'))
        env = dict(os.environ, HOME=home)
        for name in ('T3CODE_THREAD_ROLE', 'PROVIDER_HOOKS', 'T3CODE_THREAD_ID'):
            env.pop(name, None)
        provider = opts.get('provider')
        if provider:      # T3's server state folder: server-runtime.json and overseer-threads.json beside it
            server = os.path.join(tmp, 't3', 'server-runtime.json')
            os.makedirs(os.path.dirname(server))
            if provider['file'] is not None:
                with open(os.path.join(tmp, 't3', 'overseer-threads.json'), 'w') as f:
                    json.dump(dict(provider['file'], version=1, pid=1), f)
            env['PROVIDER_HOOKS'] = provider['name']
            if provider.get('thread'):
                env['T3CODE_THREAD_ID'] = provider['thread']
        if opts.get('marker', True):
            env['T3CODE_THREAD_ROLE'] = 'overseer'
        def run(event):
            if hook:     # as installed without its lib: the test runner would put the kit's lib on the path
                return subprocess.run([sys.executable, '-I', '-B', hook], input=json.dumps(event), capture_output=True,
                                      text=True, timeout=60, env=env)
            return fx.run_hook('overseer-guard', event, machine, env=env)

        def real(event):
            text = json.dumps(event)
            for name, path in (('{own}', own), ('{repo}', repo), ('{out}', out), ('{state}', state)):
                text = text.replace(name, path)
            return json.loads(text)

        for event in before:
            r = run(real(event))
            if event['hook_event_name'] != 'PreToolUse':
                self.assertEqual(r.returncode, 0, r.stderr)
        call = real(call)
        if opts.get('held'):     # another call of the session holds the turn state's lock (and never lets go)
            os.makedirs(turns, exist_ok=True)
            lock = open(os.path.join(turns, SID + '.json.lock'), 'a')
            self.addCleanup(lock.close)
            fcntl.flock(lock, fcntl.LOCK_EX)
        r = run(call)
        for name, kept in opts.get('old', {}).items():
            self.assertEqual(os.path.exists(os.path.join(state, name)), kept, name)
        if 'logged' in opts or 'logged_once' in opts:
            with open(os.path.join(logs, 'log.jsonl')) as f:
                lines = [json.loads(x) for x in f]
            want = opts.get('logged') or opts['logged_once']
            self.assertEqual((lines[-1]['what'], lines[-1]['session']), (want, call.get('session_id')), lines)
            if 'logged_once' in opts:
                self.assertEqual([x['what'] for x in lines].count(want), 1, lines)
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

    def test_paths_it_cannot_place(self):
        """Issue 2705: a path the guard cannot resolve (another user's /proc/<pid>/cwd: PermissionError; a process that
        ended: its cwd link is gone, FileNotFoundError; a folder without read access) is an unknown path: alone it
        passes, and the rest of the command is still checked; the guard never fails open on it."""
        locked = os.path.join(self.tmp, 'locked')
        os.makedirs(os.path.join(locked, 'sub'))
        os.symlink('/', os.path.join(locked, 'link'))
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o700)
        ended = subprocess.Popen(['true'])          # a zombie: /proc/<pid> stays, its cwd link cannot be read
        self.addCleanup(ended.wait)
        for _ in range(500):
            with open(f'/proc/{ended.pid}/stat') as f:
                if f.read().rsplit(')', 1)[1].split()[0] == 'Z':
                    break
            time.sleep(0.01)
        paths = [f'/proc/{ended.pid}/cwd', f'/proc/{ended.pid}/cwd/x', f'{locked}/link/x', f'{locked}/sub/x']
        other = next((p for p in (f'/proc/{d}/cwd' for d in os.listdir('/proc') if d.isdigit())
                      if self._denied(p)), None)
        if other:   # none as root, or where every process is ours; the zombie's link fails the same way then
            paths += [other, other + '/x']
        for path in paths:
            for command, want, says in ((f'readlink {path}', 'passed', ''),
                                        (f'cd {path} && echo x > a.ts', 'passed', ''),
                                        (f'readlink {path}; vp run build', 'refused', 'builds or tests'),
                                        (f'cat {path} {{state}}/turns/s.json', 'refused', 'turn states')):
                with self.subTest(command):
                    r, _ = self.run_row([], bash(command, **SHORT), {})
                    self.assertNotIn('unchecked', r.stdout + r.stderr)
                    self.assertEqual(r.returncode, 2 if want == 'refused' else 0, r.stderr)
                    self.assertIn(says, r.stderr)

    @staticmethod
    def _denied(path):
        try:
            os.readlink(path)
        except PermissionError:
            return True
        except OSError:
            pass
        return False

    def test_session_start_note(self):
        """Antigravity (issue 1510): SessionStart gives the note T3 wrote for the thread's role; a thread without one,
        an older overseer-threads.json without notes, or a Claude session (its note comes from T3): nothing."""
        start = {'hook_event_name': 'SessionStart', 'session_id': SID, 'cwd': '/'}
        noted = dict(AGY_ROLE, file=dict(AGY_ROLE['file'], notes={'orchestrator': 'the note'}))
        for name, opts, want in (
                ('antigravity role thread', {'provider': noted, 'marker': False}, 'the note'),
                ('antigravity thread without a role', {'provider': dict(noted, thread='thread:other'),
                                                       'marker': False}, None),
                ('an older file without notes', {'provider': AGY_ROLE, 'marker': False}, None),
                ('claude overseer', {}, None)):
            with self.subTest(name):
                r, _ = self.run_row([], start, opts)
                self.assertEqual(r.returncode, 0, r.stderr)
                out = json.loads(r.stdout) if r.stdout.strip() else {}
                self.assertEqual((out.get('hookSpecificOutput') or {}).get('additionalContext'), want)

    def test_same_defaults(self):
        """The hook's own defaults (for a lib that cannot load) are the config's."""
        spec = {k: v[1] for k, v in config.SPEC['overseerGuard'].items()}
        self.assertEqual(runpy.run_path(os.path.join(fx.BIN, 'overseer-guard'))['DEFAULTS'], spec)


# #2386 rules 3 and 4, judged at Stop on the transcript: transcript rows as Claude Code writes them
def said(*blocks):
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'text', 'text': b} if isinstance(b, str) else b for b in blocks]}}


def called(name='Bash', **tool_input):
    return {'type': 'tool_use', 'id': 'toolu_1', 'name': name, 'input': tool_input}


def result(text):
    return {'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': text}]}}


def asked(text, **more):
    return dict({'type': 'user', 'message': {'role': 'user', 'content': text}}, **more)


ANSWER = 'Done. ' + 'The fix is merged, the checks are green and the gardener picked it up. ' * 6
POSTED = 'Filed the follow-up: https://github.com/o/r/issues/77'
COMMENT = 'Posted the state on #50: https://github.com/o/r/issues/50#issuecomment-123456'
FEEDBACK = asked('Stop hook feedback:\n[bg-guard]: a background command runs')
# (name, transcript rows, Stop event keys, settings, want: passed | blocked | logged, what the reason says)
REPLY_ROWS = [
    # rule 3: no tools after the answer
    ('3: the answer, then a tool call', [asked('status?'), said(ANSWER, called('Write', file_path='/x')),
                                         result('ok'), said('Saved.')], {}, {}, 'blocked', 'before tool calls'),
    ('3: short narration, tools, then the answer', [asked('status?'), said('Checking CI.', called()), result('ok'),
                                                    said(ANSWER)], {}, {}, 'passed', ''),
    ('3: the answer comes first in a tool-free turn', [asked('status?'), said(ANSWER)], {}, {}, 'passed', ''),
    ('3: tools and no reply text', [asked('status?'), said('Looking.', called()), result('ok'), said('')],
     {'last_assistant_message': ''}, {}, 'blocked', 'no reply'),
    ('3: no reply in the transcript yet, and the event does not say: not judged',
     [asked('status?'), said('Looking.', called()), result('ok')], {}, {}, 'passed', ''),
    ('3: the final reply comes in the event', [asked('status?'), said('Looking.', called()), result('ok')],
     {'last_assistant_message': ANSWER}, {}, 'passed', ''),
    ('3: an earlier turn broke it, this one did not',
     [asked('a'), said(ANSWER, called()), result('ok'), said('x'), asked('b'), said(ANSWER)], {}, {}, 'passed', ''),
    ('3: a task notification starts a new turn',
     [asked('a'), said(ANSWER, called()), result('ok'), said('x'), asked('<task-notification>done</task-notification>'),
      said('Seen.')], {}, {}, 'passed', ''),
    ('3: a reminder or a summary does not start a turn',
     [asked('a'), said(ANSWER, called()), asked('reminder', isMeta=True), result('ok'), said('x')], {}, {},
     'blocked', 'before tool calls'),
    ('3: t3_submit_output carries the reply', [asked('go'), said('Working.', called()), result('ok'),
                                               said(called('mcp__t3-code__t3_submit_output', output=ANSWER))],
     {'last_assistant_message': ''}, {}, 'passed', ''),
    ('3: a shorter answerChars', [asked('status?'), said('Merged #12, all green.', called()), result('ok'),
                                  said('Done.')], {}, {'answerChars': 10}, 'blocked', 'before tool calls'),
    # a turn a Stop hook sends back must be able to finish
    ('3: a stop that a Stop hook sent back is not judged',
     [asked('status?'), said(ANSWER, called()), result('ok'), said('x')], {'stop_hook_active': True}, {}, 'passed', ''),
    ('3: the work after a Stop hook\'s feedback is judged on its own',
     [asked('status?'), said(ANSWER, called()), result('ok'), said('x'), FEEDBACK, said(ANSWER)], {}, {}, 'passed', ''),
    # rule 4: post a link only after the post returned it
    ('4: a link to a post no tool result carries', [asked('file it'), said(POSTED)], {}, {}, 'blocked',
     'https://github.com/o/r/issues/77'),
    ('4: the post returned the link', [asked('file it'), said('Filing.', called(command='gh issue create')),
                                       result('https://github.com/o/r/issues/77\n'), said(POSTED)], {}, {}, 'passed', ''),
    ('4: the post returned its number', [asked('file it'), said('Filing.', called()), result('{"number": 77}'),
                                         said(POSTED)], {}, {}, 'passed', ''),
    ('4: a link given earlier in the thread', [asked('look at #77'), said('ok'), asked('and?'), said(POSTED)], {}, {},
     'passed', ''),
    ('4: a link the agent itself wrote into a call is no proof',
     [asked('file it'), said('Filing.', called(command='gh issue create --body "see o/r/issues/77"')), result('error'),
      said(POSTED)], {}, {}, 'blocked', 'issues/77'),
    ('4: a link it does not claim to have posted', [asked('?'), said('See https://github.com/o/r/issues/77 for that.')],
     {}, {}, 'passed', ''),
    ('4: a comment link whose comment no result carries', [asked('post it'), said('Posting.', called()),
                                                           result('https://github.com/o/r/issues/50'), said(COMMENT)],
     {}, {}, 'blocked', 'issuecomment-123456'),
    ('4: a comment link its post returned',
     [asked('post it'), said('Posting.', called()), result('https://github.com/o/r/issues/50#issuecomment-123456'),
      said(COMMENT)], {}, {}, 'passed', ''),
    ('4: a link in the final reply of the event', [asked('file it')], {'last_assistant_message': POSTED}, {}, 'blocked',
     'issues/77'),
    ('4: a stop that a Stop hook sent back is not judged', [asked('file it'), said(POSTED)],
     {'stop_hook_active': True}, {}, 'passed', ''),
    # log-only (the default) and the edges
    ('log-only: written to the log, the stop goes through', [asked('file it'), said(POSTED)], {},
     {'replyLogOnly': DROP}, 'logged', 'unposted-link'),
    ('log-only: rule 3 too', [asked('status?'), said(ANSWER, called()), result('ok'), said('x')], {},
     {'replyLogOnly': DROP}, 'logged', 'after-answer'),
    ('no transcript: nothing to judge', None, {}, {}, 'passed', ''),
    ('an empty transcript', [], {}, {}, 'passed', ''),
    ('garbled lines are skipped', ['{"type": "assist', 42, asked('file it'), said(POSTED)], {}, {}, 'blocked',
     'issues/77'),
]


class Reply(unittest.TestCase):
    """#2386 rules 3 and 4 at Stop: all tool calls before the reply text, and a link to a post only after the post
    returned it. Log-only unless replyLogOnly is false; a stop a Stop hook sent back always passes."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='overseer-reply-')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def stop(self, rows, more, settings, marker=True):
        tmp = tempfile.mkdtemp(dir=self.tmp)
        state, home = os.path.join(tmp, 'state'), os.path.join(tmp, 'home')
        os.makedirs(home)
        section = {'replyLogOnly': False, 'stateDir': state, **settings}
        machine = fx.own_machine(tmp, {'overseerGuard': {k: v for k, v in section.items() if v is not DROP}})
        event = dict(STOP, **more)
        if rows is not None:
            event['transcript_path'] = os.path.join(tmp, 'session.jsonl')
            with open(event['transcript_path'], 'w') as f:
                f.write(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows))
        env = dict(os.environ, HOME=home)
        env.pop('T3CODE_THREAD_ROLE', None)
        if marker:
            env['T3CODE_THREAD_ROLE'] = 'overseer'
        r = fx.run_hook('overseer-guard', event, machine, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = os.path.join(state, 'log.jsonl')
        lines = [json.loads(x) for x in open(log)] if os.path.exists(log) else []
        return (json.loads(r.stdout) if r.stdout.strip() else {}), lines

    def test_rows(self):
        for name, rows, more, settings, want, says in REPLY_ROWS:
            with self.subTest(name):
                out, lines = self.stop(rows, more, settings)
                if want == 'blocked':
                    self.assertEqual(out.get('decision'), 'block', out)
                    self.assertIn(says, out['reason'])
                    self.assertEqual(lines[-1]['logOnly'], False, lines)
                else:
                    self.assertNotIn('decision', out)
                if want == 'logged':
                    self.assertEqual((lines[-1]['what'], lines[-1]['logOnly']), (says, True), lines)
                if want == 'passed':
                    self.assertEqual(lines, [])

    def test_not_an_overseer(self):
        """Other sessions and an overseer's sub-agents are not judged."""
        rows = [asked('file it'), said(POSTED)]
        self.assertEqual(self.stop(rows, {}, {}, marker=False), ({}, []))
        self.assertEqual(self.stop(rows, {'agent_id': 'a1'}, {}), ({}, []))


if __name__ == '__main__':
    unittest.main()
