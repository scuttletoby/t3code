"""agent_guards.check: prove the wired hooks work. Each hook's command, as a settings file has it, is run with one
event it must refuse (block) and one it must let through, the way Claude Code runs it (`/bin/sh -c COMMAND`, the
event on stdin), and the entry's matcher must take the case's tool (Bash, Monitor, Write). Nothing of the machine is
changed: the memory index and the session ids are made up in a temporary folder, the hooks run with HOME there (so
the "~/" state folders, the refusal log and the cache are written there and removed with it; agent-slots and
facts-hook keep the real HOME: they write nothing, and their "~/" paths must mean what the wanted answer read), and
the state files a hook writes in a configured absolute folder for those made-up sessions are removed afterwards.

A hook that is not wired is reported as MISSING (a problem); agent-slots with no sessionsFile only gets its pass
case (it does nothing for any session then); facts-hook wants context when the machine has a state table with a row
or a record repo for the check's folder, else nothing. Last, a warning (not a problem) while the agent login is an
admin of a repo in actionsDisable.notAdminRepos (agent_login).
"""
import datetime, json, os, shutil, signal, subprocess, tempfile

from . import config, facts, wiring

SESSION = 'agent-guards-check-'
READ_ONLY = ('agent-slots', 'facts-hook', 'leak-guard')   # hooks that write nothing: run with the caller's HOME
# (poll-loop-guard, read-size-guard and batch-nudge write nothing either; they run with HOME in the temporary folder)


def _run(cmd, event, cwd, env=None, argv=None, timeout=30):
    """Run one case in a process group of its own, ended whole afterwards: a hook that hangs, or a background
    command of a case, leaves nothing running."""
    p = subprocess.Popen(argv or ['/bin/sh', '-c', cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, cwd=cwd, env=env, start_new_session=True)
    try:
        out, err = p.communicate(json.dumps(event), timeout=timeout)
        return subprocess.CompletedProcess(p.args, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        _end(p)
        p.communicate()
        return subprocess.CompletedProcess(p.args, 124, '', f'timed out after {timeout} s')
    finally:
        _end(p)


def _end(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


def _answer(r):
    """What a hook said: 'refused' (exit 2, a deny or a block), 'context', or 'passed' (exit 0, nothing); any other
    exit is 'failed (exit N)'."""
    try:
        out = json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        out = {}
    out = out if isinstance(out, dict) else {}
    spec = out.get('hookSpecificOutput') if isinstance(out.get('hookSpecificOutput'), dict) else {}
    if r.returncode == 2 or spec.get('permissionDecision') == 'deny' or out.get('decision') == 'block':
        return 'refused'
    if r.returncode != 0:
        return f'failed (exit {r.returncode})'
    ctx = spec.get('additionalContext')
    # a hook that only says its machine file section is broken (config.notice) passed: the self-check names that
    return 'context' if ctx and ctx != out.get('systemMessage') else 'passed'


def _remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def cases(tmp, sid):
    """[(hook, event name, label, event, want, how)]; how: None (plain sh), or for bg-guard 'claude' (under a fake
    claude parent with a background Bash tool command) or 'idle' (the same parent with none)."""
    cap = config.load('capacityPipe')[0]['commands'][0]
    mem = config.load('memoryIndex')[0]
    def project(name, index_text):
        proj = os.path.join(tmp, 'projects', name)
        os.makedirs(os.path.join(proj, 'memory'), exist_ok=True)
        transcript = os.path.join(proj, 'session.jsonl')
        with open(transcript, 'w') as f:
            f.write('{"timestamp":"2000-01-01T00:00:00.000Z"}\n')
        index = os.path.join(proj, 'memory', 'MEMORY.md')
        with open(index, 'w') as f:
            f.write(index_text)
        return transcript, index

    transcript, index = project('pre', '- [a](a.md) - ok\n')                    # within budget
    post_transcript, _ = project('post', '- ' + 'w' * (mem['maxChars'] + 10) + '\n')   # over, changed since start

    def bash(command):
        return {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command},
                'session_id': sid, 'cwd': tmp}

    def write(content):
        return {'hook_event_name': 'PreToolUse', 'tool_name': 'Write', 'session_id': sid,
                'transcript_path': transcript, 'tool_input': {'file_path': index, 'content': content}}

    post = {'hook_event_name': 'PostToolUse', 'tool_name': 'Bash', 'tool_input': {'command': 'true'},
            'session_id': sid, 'transcript_path': post_transcript}
    out = [
        ('actions-disable-guard', 'PreToolUse', 'gh workflow disable', bash('gh workflow disable 1 -R example/example'),
         'refused', None),
        ('actions-disable-guard', 'PreToolUse', 'the same in a Monitor',
         dict(bash('gh workflow disable 1 -R example/example'), tool_name='Monitor'), 'refused', None),
        ('actions-disable-guard', 'PreToolUse', 'echo that only mentions it',
         bash("echo 'gh workflow disable 1 is refused'"), 'passed', None),
        ('capacity-pipe-guard', 'PreToolUse', f'{cap} piped', bash(f'{cap} 2048 | tail -1 && true'), 'refused', None),
        ('capacity-pipe-guard', 'PreToolUse', f'{cap} gating', bash(f'{cap} 2048 && true'), 'passed', None),
        ('rule-guard', 'PreToolUse', 'git stash list', bash('git stash list'), 'passed', None),
        ('memory-index-guard', 'PreToolUse', 'Write of an index over budget',
         write('x' * (mem['maxChars'] + 1)), 'refused', None),
        ('memory-index-guard', 'PreToolUse', 'Write of a small index', write('- [a](a.md) - ok\n'), 'passed', None),
        ('memory-index-guard', 'PostToolUse', 'index over budget, changed', post, 'refused', None),
        ('memory-index-guard', 'PostToolUse', 'same index again (seen)', post, 'passed', None),
        ('memory-index-guard', 'PostToolUse', 'same index after a Monitor (seen)', dict(post, tool_name='Monitor'),
         'passed', None),
        ('bg-guard', 'Stop', 'stop with a background command running', {'hook_event_name': 'Stop', 'session_id': sid},
         'refused', 'claude'),
        ('bg-guard', 'Stop', 'stop with none', {'hook_event_name': 'Stop', 'session_id': sid}, 'passed', 'idle'),
        ('agent-slots', 'Stop', 'a session it does not watch', {'hook_event_name': 'Stop', 'session_id': sid},
         'passed', None),
        # run as an overseer session (run() sets the marker): a build is refused with "logOnly": false (only logged
        # by default), a short command runs
        ('overseer-guard', 'PreToolUse', 'an overseer\'s build', bash('vp run build'),
         'passed' if config.load('overseerGuard')[0]['logOnly'] else 'refused', None),
        ('overseer-guard', 'PreToolUse', 'an overseer\'s short command',
         dict(bash('git status'), tool_input={'command': 'git status', 'timeout': 1000}), 'passed', None),
    ]
    if 'gitStash' not in config.load('ruleGuard')[0]['off']:   # a machine may turn that rule off
        out.append(('rule-guard', 'PreToolUse', 'git stash', bash('git stash'), 'refused', None))
    out += speed_cases(tmp, sid, bash)
    out += leak_cases(bash)
    out += usage_guard_cases(tmp, sid)
    fc = config.load('facts')[0]       # read only: the machine's own tables and record repos, if any; the hook
    projects = facts.projects_for(fc, tmp)   # runs with this process's HOME (READ_ONLY), so "~/" means the same
    text = facts.session_text(facts.places(fc, tmp, projects=projects), projects, fc['indexLines'],
                              fc['indexChars'], facts.records(fc, projects))
    out.append(('facts-hook', 'SessionStart', 'a new session',
                {'hook_event_name': 'SessionStart', 'source': 'startup', 'session_id': sid, 'cwd': tmp},
                'context' if text else 'passed', None))
    slots = config.load('agentSlots')[0]
    watched = []
    try:
        with open(config.expand(slots['sessionsFile'])) as f:
            watched = [ln.strip() for ln in f if ln.strip() and not ln.startswith('#')]
    except (OSError, ValueError):
        pass
    if slots['sessionsFile'] and watched:   # read only: it adds a context line, it writes nothing
        out.append(('agent-slots', 'UserPromptSubmit', 'a prompt of a watched session',
                    {'hook_event_name': 'UserPromptSubmit', 'session_id': watched[0], 'prompt': 'check'}, 'context',
                    None))
    return out


def speed_cases(tmp, sid, bash):
    """The cases of the three speed hooks. A hook turned off in the machine file ("enabled": false), or whose part
    cannot be used (it then lets every call through), only gets its pass case."""
    out = []
    poll, problem = config.load('pollLoop')
    loop = f'while ! gh pr checks 1; do sleep {poll["maxSleepSeconds"] + 1}; done'
    if poll['enabled'] and not problem:
        out.append(('poll-loop-guard', 'PreToolUse', 'a sleep loop on CI', bash(loop), 'refused', None))
    out.append(('poll-loop-guard', 'PreToolUse', 'the same in the background',
                dict(bash(loop), tool_input={'command': loop, 'run_in_background': True}), 'passed', None))
    tasks = os.path.join(tmp, f'claude-{os.getuid()}', 'agent-guards-check', sid, 'tasks')
    os.makedirs(tasks)      # the guard wants the folder there now; run() names tmp as its CLAUDE_CODE_TMPDIR
    own = os.path.join(tasks, 'job.output')   # its background job's output
    out.append(('poll-loop-guard', 'PreToolUse', 'a wait on its own background job',
                bash(f'until [ -s {own} ]; do sleep {poll["maxSleepSeconds"] + 1}; done'), 'passed', None))
    kill = 'pkill -f agent-guards-self-check'
    if poll['enabled'] and not problem:
        out.append(('poll-loop-guard', 'PreToolUse', 'a pkill -f that kills its own shell',
                    dict(bash(kill), tool_input={'command': kill, 'run_in_background': True}), 'refused', None))
    size, problem = config.load('readSize')
    big = os.path.join(tmp, 'big.txt')
    with open(big, 'w') as f:
        f.write(('x' * 99 + '\n') * (size['maxChars'] // 100 + 2))
    read = {'hook_event_name': 'PreToolUse', 'tool_name': 'Read', 'session_id': sid, 'cwd': tmp,
            'tool_input': {'file_path': big}}
    if size['enabled'] and not problem:
        out.append(('read-size-guard', 'PreToolUse', 'a whole-file Read of a big file', read, 'refused', None))
    out.append(('read-size-guard', 'PreToolUse', 'the same with a limit',
                dict(read, tool_input={'file_path': big, 'limit': 50}), 'passed', None))
    review, problem = config.load('reviewGuard')
    agent = {'hook_event_name': 'PreToolUse', 'tool_name': 'Agent', 'session_id': sid, 'cwd': tmp,
             'tool_input': {'description': 'Review PR #1', 'prompt': 'Read-only review of PR #1.'}}
    if review['enabled'] and not problem:
        out.append(('review-guard', 'PreToolUse', 'a daytime review agent', agent, 'refused', None))
    out.append(('review-guard', 'PreToolUse', 'an agent that is no review',
                dict(agent, tool_input={'description': 'Fix the build', 'prompt': 'Fix the build.'}), 'passed', None))
    nudge, problem = config.load('batchNudge')
    turns = max(1, nudge['afterTurns'])
    transcript = os.path.join(tmp, 'batch.jsonl')
    with open(transcript, 'w') as f:
        for k in range(turns):
            f.write(json.dumps({'type': 'assistant', 'message': {'id': f'm{k}', 'content': [
                {'type': 'tool_use', 'id': f't{k}', 'name': 'Read', 'input': {'file_path': big, 'limit': 5}}]}}) + '\n')
    post = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read', 'session_id': sid, 'cwd': tmp,
            'transcript_path': transcript, 'tool_input': {'file_path': big, 'limit': 5}}
    if nudge['enabled'] and not problem and 'Read' in nudge['readOnlyTools']:
        out.append(('batch-nudge', 'PostToolUse', f'{turns} one-read turns in a row', post, 'context', None))
    out.append(('batch-nudge', 'PostToolUse', 'no transcript', dict(post, transcript_path=os.path.join(tmp, 'none')),
                'passed', None))
    return out


def _fake_claude(tmp):
    """A copy of sh named claude: the parent process bg-guard looks for. It starts a command that looks like a
    Bash tool command in the background, runs the hook, and ends the background command."""
    fake = os.path.join(tmp, 'claude')
    shutil.copy('/bin/sh', fake)
    os.chmod(fake, 0o700)
    hook = 'printf "%s" "$AG_EVENT" | /bin/sh -c "$AG_HOOK"; r=$?; '
    busy = ("sh -c 'sleep 30; true' shell-snapshots/snapshot-agent-guards-check >/dev/null 2>&1 & B=$!; "
            + hook + 'kill $B 2>/dev/null; exit $r')
    return fake, {'claude': busy, 'idle': hook + 'exit $r'}


def leak_cases(bash):
    """leak-guard: a post that holds nothing passes; one that holds the first plain pattern of the machine's own
    pattern file is refused. The label names its line number only, never the pattern."""
    import re
    from agent_guards import leak
    settings = config.load('leakGuard')[0]
    pats = leak.load(settings['patternsFile'])
    # a repo the guard reads: one not in leakGuard.privateRepos
    private = {r.lower() for r in settings.get('privateRepos') or [] if isinstance(r, str)}
    repo = next(r for r in (f'example/leak-guard-check{i or ""}' for i in range(len(private) + 1)) if r not in private)
    out = [('leak-guard', 'PreToolUse', 'a comment with nothing personal',
            bash(f"gh issue comment 1 -R {repo} --body 'agent-guards check'"),
            'refused' if pats.problem else 'passed', None)]
    text = None
    try:
        with open(pats.path, encoding='utf-8') as f:
            lines = f.read().splitlines()
        n = next((n for n, _ in pats.rows if not lines[n - 1].strip().startswith('re:')), None)
        text = n and lines[n - 1].strip()
    except (OSError, ValueError):
        n = None
    if text and "'" not in text:
        out.append(('leak-guard', 'PreToolUse', f'a comment that holds pattern line {n}',
                    bash(f"gh issue comment 1 -R {repo} --body 'x {text} x'"), 'refused', None))
    return out


def usage_guard_cases(tmp, sid):
    """usage-guard: with a temporary config and cache under tmp/home (62% Claude used, 60% reserve line), a plain
    Agent is refused, an Explore Agent passes, and a delegate_task targeting another provider passes."""
    home = os.path.join(tmp, 'home')
    cfg_dir = os.path.join(home, '.config', 'usage-guard')
    caches = os.path.join(home, '.t3', 'caches')
    os.makedirs(cfg_dir, exist_ok=True)
    os.makedirs(caches, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    resets = (now + datetime.timedelta(hours=2)).isoformat()
    with open(os.path.join(cfg_dir, 'config.json'), 'w') as f:
        json.dump({'maxUsedPercent': 95, 'maxAgeMinutes': 90, 'cacheDir': caches,
                   'inheritByConfigDir': {os.path.join(home, '.claude'): 'claudeAgent'},
                   'reserve': {'usedPercentByAccount': {'claudeAgent': 60},
                               'log': os.path.join(home, '.local', 'state', 'usage-guard', 'reserve.jsonl')}}, f)
    with open(os.path.join(caches, 'claudeAgent.json'), 'w') as f:
        json.dump({'usageLimits': {'checkedAt': now.isoformat(), 'windows': [
            {'id': 'seven_day', 'kind': 'weekly', 'usedPercent': 62, 'resetsAt': resets}]}}, f)
    agent = {'hook_event_name': 'PreToolUse', 'tool_name': 'Agent', 'session_id': sid, 'cwd': tmp,
             'tool_input': {'description': 'tidy docs', 'prompt': 'Tidy the docs.'}}
    explore = {'hook_event_name': 'PreToolUse', 'tool_name': 'Agent', 'session_id': sid, 'cwd': tmp,
               'tool_input': {'description': 'look', 'prompt': 'Look.', 'subagent_type': 'Explore'}}
    neon = {'hook_event_name': 'PreToolUse', 'tool_name': 'mcp__t3-code__delegate_task', 'session_id': sid, 'cwd': tmp,
            'tool_input': {'task': 'Work.', 'target': {'providerInstanceId': 'antigravity', 'model': 'gemini-4-neon'}}}
    return [
        ('usage-guard', 'PreToolUse', 'plain Agent at reserve', agent, 'refused', None),
        ('usage-guard', 'PreToolUse', 'Explore Agent at reserve', explore, 'passed', None),
        ('usage-guard', 'PreToolUse', 'other provider delegate at reserve', neon, 'passed', None),
    ]


GH = 'gh'    # tests only: a stand-in


def agent_login(say=print):
    """Warn while the login this user's gh uses (with this environment: GH_TOKEN wins over the saved login; git push
    uses it too) is an admin of a repo in actionsDisable.notAdminRepos: an admin can switch Actions off for the
    whole repo, which no guard stops (#1824). Read only, one `gh api repos/O/R` per listed repo, none without a list.
    A failed call or an answer without permissions.admin warns too: it is never read as "not admin". That field is
    the account's role on the repo, so a token of an admin account counts as admin whatever its own permissions.
    The number of warnings."""
    warned = 0
    for repo in config.load('actionsDisable')[0]['notAdminRepos']:
        admin, why = _admin(repo)
        if admin is False:
            say(f'PASS agent login: not an admin of {repo}')
            continue
        warned += 1
        say(f'WARN agent login: an admin of {repo}, so it can switch Actions off there (#1824: an agent login '
            'without Administration)' if admin else f'WARN agent login: cannot tell whether it is an admin of {repo} '
            f'({why})')
    return warned


def _admin(repo):
    """(permissions.admin of the repo for gh's login, or None; why None)."""
    env = dict(os.environ, GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1')
    try:
        r = subprocess.run([GH, 'api', f'repos/{repo}'], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f'gh: {e}'
    if r.returncode != 0:
        return None, f'gh exit {r.returncode}: {r.stderr.strip()[-200:]}'
    try:
        admin = json.loads(r.stdout)['permissions']['admin']
    except (ValueError, KeyError, TypeError):
        admin = None
    return (admin, None) if isinstance(admin, bool) else (None, 'no permissions.admin in its answer')


def run(settings, source, say=print):
    """Run every case against the hooks in `settings` (a settings object read from `source`). 0: all as wanted."""
    tmp = tempfile.mkdtemp(prefix='agent-guards-check-')
    sid = SESSION + str(os.getpid())
    bad = 0
    try:
        fake, scripts = _fake_claude(tmp)
        home = os.path.join(tmp, 'home')
        os.makedirs(home)
        missing = set()
        for hook, event, label, ev, want, how in cases(tmp, sid):
            tool = ev.get('tool_name') if event.endswith('ToolUse') else None
            cmd = wiring.find(settings, hook, event, tool)
            if cmd is None:
                if (hook, event, tool) not in missing:
                    missing.add((hook, event, tool))
                    bad += 1
                    say(f'MISSING {hook} ({event}{", " + tool if tool else ""}): not wired in {source}')
                continue
            env = dict(os.environ, HOME=home) if hook not in READ_ONLY else dict(os.environ)
            if hook in ('actions-disable-guard', 'usage-guard'):   # test refusals file no request in a real T3
                for name in ('T3CODE_GUARD_APPROVALS_DIR', 'T3CODE_HOME', 'T3CODE_THREAD_ID'):
                    env.pop(name, None)
            if hook == 'overseer-guard':    # its entry runs the hook only in a session T3 marked an overseer
                env['T3CODE_THREAD_ROLE'] = 'overseer'
            if hook == 'poll-loop-guard':   # its own-job case waits on a task file under tmp (speed_cases)
                env['CLAUDE_CODE_TMPDIR'] = tmp
            if hook == 'usage-guard':       # read the temp config + cache under tmp/home, never the caller's
                for name in ('USAGE_GUARD_CONFIG', 'CLAUDE_CONFIG_DIR', 'CLAUDE_PROJECT_DIR'):
                    env.pop(name, None)
            if how:
                env.update(AG_EVENT=json.dumps(ev), AG_HOOK=cmd)
                r = _run(cmd, ev, tmp, env=env, argv=[fake, '-c', scripts[how]])
            else:
                r = _run(cmd, ev, tmp, env=env)
            got = _answer(r)
            ok = got == want
            bad += not ok
            note = '' if ok else f' (wanted {want}; stderr: {r.stderr.strip()[-200:]!r})'
            say(f'{"PASS" if ok else "FAIL"} {hook} ({event}) {label}: {got}{note}')
        warned = agent_login(say)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            _remove(os.path.join(config.expand(config.load('memoryIndex')[0]['stateDir']), sid))
            _remove(os.path.join(config.expand(config.load('bgGuard')[0]['stateDir']), sid + '.count'))
        except Exception:  # noqa: BLE001 - leftovers of a made-up session are harmless
            pass
    say(f'check: {source}: ' + ('OK' if not bad else f'{bad} problem(s)')
        + (f', {warned} warning(s)' if warned else ''))
    return 0 if not bad else 1
