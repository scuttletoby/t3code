"""Generate Codex managed requirements and adapt its events to the existing guards."""
import hashlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
from pathlib import Path

from agent_guards import wiring

REQUIREMENTS = '/etc/codex/requirements.toml'
ADAPTER = 'agent-guards-codex'
MARKER = '# agent-guards generated policy sha256: '
POSIX_SHELLS = frozenset({'sh', 'dash', 'bash', 'zsh', 'ash', 'ksh', 'mksh'})
NON_INTERACTIVE_SHELLS = frozenset({'nologin', 'false', 'sync', 'halt', 'shutdown'})


def launch_shell_problems(shells, sh_bin='/bin/sh'):
    """Verify the outer shell environment Codex 0.172 uses to start command hooks.

    Codex runs command hooks via `$SHELL -lc` (falling back to `/bin/sh -lc`) and treats
    command-runner spawn/parse errors as non-blocking failures, even for closed guards.
    `shells` is an iterable of `(label, path)` pairs (e.g. login shell, `$SHELL`).
    """
    problems = []
    if not os.path.isabs(sh_bin) or not os.path.isfile(sh_bin) or not os.access(sh_bin, os.X_OK):
        problems.append(f'Codex launch shell: {sh_bin} is missing or not executable '
                        '(closed guards depend on /bin/sh)')
    for label, shell in shells:
        if not shell:
            continue
        if not os.path.isabs(shell) or not os.path.isfile(shell) or not os.access(shell, os.X_OK):
            problems.append(f'Codex launch shell: {label} ({shell}) is missing or not executable '
                            '(Codex treats hook spawn errors as non-blocking)')
            continue
        names = {os.path.basename(shell), os.path.basename(os.path.realpath(shell))}
        if not (names & POSIX_SHELLS):
            problems.append(f'Codex launch shell: {label} ({shell}) is not a supported POSIX shell '
                            f'({", ".join(sorted(POSIX_SHELLS))}); Codex runs hooks via $SHELL -lc and '
                            'treats outer shell errors as non-blocking')
    return problems

# The guards Codex runs, with the matchers and timeouts of Claude Code's own entries (wiring.ENTRIES): one list, so
# a timeout or a matcher added there reaches Codex too. Codex calls its shell tool `Bash` and has no Monitor, Read,
# Grep or Write tool; an MCP matcher (a regular expression of mcp__ names) is the same in both.
CODEX_HOOKS = ('actions-disable-guard', 'capacity-pipe-guard', 'poll-loop-guard', 'leak-guard', 'rule-guard',
               'agent-slots', 'facts-hook')
# Claude's Read/Edit, compact instructions, rollout readers and background process
# detector need different inputs in Codex. See CODEX.md.
NOT_IN_CODEX = ('memory-index-guard', 'read-size-guard', 'batch-nudge', 'bg-guard')
CODEX_TOOLS = ('Bash',)
_TOOL_NAMES = re.compile(r'[A-Za-z]+(?:\|[A-Za-z]+)*')


def codex_matcher(matcher):
    """Codex's matcher for one of Claude Code's: None for every tool, '^Bash$' for a list of tool names that holds
    Bash, the same regular expression for MCP tools, or False when Codex has none of the tools."""
    if matcher is None:
        return None
    if _TOOL_NAMES.fullmatch(matcher):
        tools = [t for t in matcher.split('|') if t in CODEX_TOOLS]
        return '^' + '|'.join(tools) + '$' if tools else False
    return matcher


def entries(wired=wiring.ENTRIES):
    """(event, Codex matcher or None, hook, timeout) for every Claude Code entry of a hook Codex runs."""
    out = []
    for event, matcher, hooks in wired:
        m = codex_matcher(matcher)
        if m is False:
            continue
        out.extend((event, m, hook, timeout) for hook, timeout in hooks if hook in CODEX_HOOKS)
    return tuple(out)


ENTRIES = entries()

ALLOWED_EVENTS = frozenset(event for event, _matcher, _hook, _timeout in ENTRIES)
ALLOWED_HOOKS = frozenset(hook for _event, _matcher, hook, _timeout in ENTRIES)


def command(bin_dir, hook, event, timeout, python='/usr/bin/python3'):
    """The command string for one Codex requirements.toml hook entry."""
    adapter = f'{bin_dir}/{ADAPTER}'
    py = shlex.quote(python)
    if hook in wiring.CLOSED:
        # Codex runs command hooks through $SHELL -lc. Delegate to /bin/sh so the
        # missing/empty/error handling works under any login shell.
        script = (
            f'a=$1; shift; [ -r "$a" ] && [ -s "$a" ] && {py} -IBS "$a" "$@" '
            '|| { printf "%s\\n" "$1: Codex guard adapter failed. The tool call was refused." >&2; exit 2; }'
        )
        return shlex.join(['/bin/sh', '-c', script, '_', adapter, hook, event, str(timeout)])
    # Open guards must exit 1 (not Python's ENOENT exit 2, which Codex treats as a PreToolUse block) if missing.
    script = (
        f'a=$1; shift; [ -r "$a" ] || {{ printf "%s\\n" "$1: Codex guard adapter is missing." >&2; exit 1; }}; '
        f'exec {py} -IBS "$a" "$@"'
    )
    return shlex.join(['/bin/sh', '-c', script, '_', adapter, hook, event, str(timeout)])


def requirements_text(bin_dir, python='/usr/bin/python3'):
    """The managed /etc/codex/requirements.toml policy owned by this kit."""
    lines = ['allow_managed_hooks_only = true', '', '[features]', 'hooks = true',
             '', '[hooks]', f'managed_dir = {json.dumps(bin_dir)}']
    for event, matcher, hook, timeout in ENTRIES:
        lines.extend(('', f'[[hooks.{event}]]'))
        if matcher:
            lines.append(f'matcher = {json.dumps(matcher)}')
        lines.extend((f'[[hooks.{event}.hooks]]', 'type = "command"',
                      f'command = {json.dumps(command(bin_dir, hook, event, timeout, python=python))}',
                      f'timeout = {timeout + 5}'))
    body = '\n'.join(lines) + '\n'
    return MARKER + hashlib.sha256(body.encode()).hexdigest() + '\n' + body


def ours(text):
    """True only when text matches the kit's integrity header byte for byte."""
    marker, _, body = text.partition('\n')
    return marker == MARKER + hashlib.sha256(body.encode()).hexdigest()


def _end_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def _run_subprocess(cmd, payload, timeout):
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(payload, timeout=timeout)
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        _end_group(proc)
        proc.communicate()
        raise
    finally:
        _end_group(proc)


def run_hook(bin_dir, hook, event, timeout, data, python='/usr/bin/python3'):
    """Run one existing guard script on a Codex event and return the Codex JSON reply or None."""
    if not isinstance(hook, str) or os.path.basename(hook) != hook or hook in ('', '.', '..'):
        raise ValueError(f'invalid guard name: {hook!r}')
    if event not in ALLOWED_EVENTS:
        raise ValueError(f'unsupported event: {event!r}')
    if not isinstance(timeout, int) or timeout <= 0:
        raise ValueError(f'invalid timeout: {timeout!r}')
    if not isinstance(data, dict) or data.get('hook_event_name') != event:
        raise ValueError(f'expected a {event} event')
    if event == 'PreToolUse':
        tool = data.get('tool_name')
        args = data.get('tool_input')
        if not isinstance(tool, str) or not isinstance(args, dict):
            raise ValueError('missing tool name or arguments')
        if tool == 'Bash' and not isinstance(args.get('command'), str):
            raise ValueError('missing Bash command')

    bin_path = Path(bin_dir)
    path = bin_path / hook
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or not st.st_size:
        raise ValueError('missing or empty guard file')
    cmd = [python, '-IB']
    fast = bin_path / wiring.FAST
    try:
        fst = fast.stat()
        if hook in wiring.FAST_HOOKS and stat.S_ISREG(fst.st_mode) and fst.st_size:
            cmd = [python, '-IBS', str(fast)]
    except OSError:
        pass
    result = _run_subprocess([*cmd, str(path)], json.dumps(data), timeout)
    stderr = result.stderr.strip()
    if result.returncode == 2 and event == 'PreToolUse' and stderr:
        return deny(stderr)
    if result.returncode:
        raise ValueError(stderr or f'guard exited with code {result.returncode}')
    if stderr:
        print(stderr, file=sys.stderr)
    stdout = result.stdout.strip()
    if not stdout:
        return None
    try:
        out = json.loads(stdout)
    except ValueError:
        if event == 'PreCompact':
            # Codex 0.172 does not feed PreCompact hook output to the compactor.
            return {'systemMessage': stdout}
        raise
    if not isinstance(out, dict):
        raise ValueError('expected a JSON object from the guard')
    return out


def deny(reason):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


def main(bin_dir, argv):
    if len(argv) != 3:
        print(f'usage: {ADAPTER} HOOK EVENT TIMEOUT', file=sys.stderr)
        return 1
    hook, event, raw_timeout = argv
    if hook not in ALLOWED_HOOKS:
        print(f'{ADAPTER}: unknown guard {hook!r}', file=sys.stderr)
        return 1
    try:
        timeout = int(raw_timeout)
        out = run_hook(Path(bin_dir), hook, event, timeout, json.load(sys.stdin))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        reason = f'{hook}: Codex guard failed ({exc}).'
        if hook not in wiring.CLOSED:
            print(reason, file=sys.stderr)
            return 1
        out = deny(reason)
    if out:
        print(json.dumps(out))
    return 0
