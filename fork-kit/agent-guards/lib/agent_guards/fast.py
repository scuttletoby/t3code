"""agent_guards.fast: the fast path of the hooks that run on every Bash call (bin/agent-guards-fast).

Each Bash call runs actions-disable-guard, capacity-pipe-guard, leak-guard, memory-index-guard and rule-guard. Started as a
script, Python compiles a hook's whole file on every call (a script's bytecode is never cached): many ms each on an
idle machine, and many times that under memory pressure. actions-disable-guard has no fast check (it is short since
#1824); it runs from its cached bytecode.

The settings entry of these hooks runs `python3 -IBS agent-guards-fast <the hook file>` (agent_guards.wiring). This
module reads the event, and:
  - answers "pass" itself (exit 0, nothing written) only where the hook would pass without a word, decided by a
    check of a few lines that mirrors the hook's own first step (FAST below);
  - else runs the hook file itself, as __main__, on the same event: from the bytecode the installer wrote beside
    the file the hook really is (versions/<sha>/bin/__pycache__, not beside the /usr/local/bin link), and only a
    checked-hash .pyc of exactly that file's text (hook_code); anything else is compiled from the source as before.
The fast check and its read of stdin have FAST_BUDGET seconds: the read waits for stdin with select() up to that time
and reads only what is ready, so no read is ever cut and no bytes are lost; the check has the rest under an alarm.
Past it the hook runs on what was read and the rest of stdin, on its own clock, and answers (the guard refuses at its
30 s budget; a fast check never refuses).
The hook decides everything the fast check does not; its answer is the answer. Anything unexpected in the fast
check (a broken event, a machine file problem to report, a missing lib part) goes to the hook, never to a pass.
tests/fast.test.py runs every case of the hooks' tests both ways and expects the same answer.
"""
import io, json, os, re, select, signal, sys, time

# Seconds for reading stdin and the fast check (ms when all is well). Past it the hook decides on its own clock: the
# guard counts its 30 s budget from the process start (/proc), so it still answers within it, as without this file.
FAST_BUDGET = 3.0


def _text(data):
    """The event as the hook reads it from its stdin: decoded the same way."""
    return data.decode(sys.stdin.encoding or 'utf-8', sys.stdin.errors or 'strict')


def capacity_pipe(data, env):
    """The guard's own first step: a command that does not hold a capacity check or detach command name."""
    from agent_guards import config
    settings, problem = config.load('capacityPipe')
    checks = tuple(settings['commands'])
    if problem or not checks or not all(isinstance(c, str) and c for c in checks):
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    if ev.get('tool_name') not in {'Bash', 'Monitor'}:   # a set, as the guard's (an unhashable name raises there)
        return True
    cmd = (ev.get('tool_input') or {}).get('command')
    return not isinstance(cmd, str) or not any(c in cmd for c in checks + ('setsid', 'nohup', 'disown'))


def memory_index(data, env):
    """PreToolUse: no Write/Edit/MultiEdit of a file named MEMORY.md or in a memory folder, no Bash or Monitor command
    holding both `memory` and `type` (a rule note written by the shell, #2385), and no Antigravity memory_write.
    PostToolUse: the session's index is not there, or it is unchanged since the state file of this session (the
    guard's own first look, without writing)."""
    from agent_guards import config
    settings, problem = config.load('memoryIndex')
    if problem:
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    name = ev.get('hook_event_name')
    if name == 'PreToolUse':
        tool, ti = ev.get('tool_name'), ev.get('tool_input') or {}
        if tool in ('Bash', 'Monitor'):
            cmd = ti.get('command')
            return not isinstance(cmd, str) or 'memory' not in cmd or 'type' not in cmd.lower()
        if tool == 'memory_write':
            return False
        path = ti.get('file_path') or ''
        if tool not in ('Write', 'Edit', 'MultiEdit'):
            return True
        # the index (budget) and any memory note (rule notes, #2381) go to the hook
        return os.path.basename(path) != 'MEMORY.md' and not any(
            d == 'memory' or d.endswith('-memory')
            for d in (os.path.basename(os.path.dirname(p)) for p in (path, os.path.realpath(path))))
    if name != 'PostToolUse':
        return True
    t = ev.get('transcript_path') or ''
    if not t:
        return True
    try:
        st = os.stat(os.path.join(os.path.dirname(t), 'memory', 'MEMORY.md'))
    except OSError:
        return True
    sid = ''.join(c for c in (ev.get('session_id') or 'none') if c.isalnum() or c == '-')[:64]
    try:
        with open(os.path.join(config.expand(settings['stateDir']), sid)) as f:
            last = f.read().strip()
    except OSError:
        return False
    return last == f'{st.st_mtime_ns} {st.st_size}'


# a gh call that only reads (pr/issue/run/release view or list, pr checks/diff/status, issue status) posts nothing
GH_READS = re.compile(r'(^|(?:[;|\n]|&&)[ \t]*)gh (?:(?:pr|issue|run|release) (?:view|list)|pr (?:checks|diff|status)|'
                      r'issue status)(?=[ \t\n;|&]|$)')
# the programs leak-guard reads as a post or a push: a command without one of these names anywhere in its text (quotes
# and backslashes taken out first, so that g''h and g\\h count) holds no post
LEAK_NAMES = re.compile(r'(?<![A-Za-z0-9_])(gh|git|curl|wget|https?|xhs?)(?![A-Za-z0-9_])')


def leak(data, env):
    """leak-guard's own first step: a Bash or Monitor command that names no posting program (a gh call
    that only reads is none), or another tool than the fork's GitHub post tools."""
    from agent_guards import config
    settings, problem = config.load('leakGuard')
    if problem:   # the guard says so in its answer
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    tool = ev.get('tool_name')
    if tool not in {'Bash', 'Monitor'}:   # the fork's GitHub post tools: the hook reads them
        from agent_guards import leak
        return not (isinstance(tool, str) and leak.POST_TOOLS.match(tool))
    cmd = (ev.get('tool_input') or {}).get('command')
    if not isinstance(cmd, str):
        return True
    cmd = GH_READS.sub(r'\1true', cmd)   # a gh call that only reads posts nothing
    plain = cmd.replace('\\\n', '').replace('\\', '').replace("'", '').replace('"', '')
    return not LEAK_NAMES.search(plain)


# rule-guard's words: a command with none of them anywhere in its text (quotes and backslashes taken out, as for
# leak-guard) and no `<<` (a heredoc) breaks none of its rules. The T3 names and the heavy commands' first words come
# from the machine file; the package runners can start either. rm: rmVar (#870). systemctl, the D-Bus clients and a
# cgroup.freeze file: unitFreeze (12-19). sed: sedLink, sedVar; mv: mvMode (#2389). docker, in any case
# and as a part of a word (Docker, com.docker.backend): dbVolume (#2646), sharedDocker
RULE_WORDS = ('git', 'gh', 'curl', 'wget', 'npx', 'bunx', 'pnpm', 'npm', 'bun', 'yarn', 'vp', 'rm', 'systemctl',
              'busctl', 'gdbus', 'dbus-send', 'cgroup.freeze', 'sed', 'mv')
SEARCH_WORDS = {'find', 'bfs', 'grep', 'egrep', 'fgrep', 'rg', 'fd', 'ag'}
# secretRead (#870): a command or a Read/Grep path with none of these in it (any case) names no secrets or key file
# by its name; a glob or a brace (`.e*`, `{.env,x}`) may name one, in a path or with a program that reads files
SECRET_HINT = re.compile(r'\.env|\.ssh|id_|\.pem|\.key|\.p12|\.pfx|\.ppk|\.jks|keystore|netrc|credentials|pgpass|'
                         r'hosts\.yml', re.I)
GLOB = re.compile(r'[*?\[{]')
# rule-guard's START_TOOL (loadGate, #2387): the tools that start a child (fast.test.py checks they match)
START_TOOL = re.compile(r'^(?:Agent|Task|mcp__.+__(delegate_task|t3_thread_launch|create_threads|schedule_task))$')
# rule-guard's READERS, STDIN_READERS, cp and dd (fast.test.py checks this holds them), and `<`
READ_WORDS = re.compile(r'(?<![A-Za-z0-9_.-])(?:' + '|'.join('''cat tac head tail less more most bat batcat nl od xxd
    hexdump strings base64 base32 grep egrep fgrep zgrep rg ag ack sed awk gawk mawk cut sort uniq jq yq diff column
    fold fmt paste view vim vi nvim nano emacs rev pr expand unexpand iconv look zcat bzcat xzcat zstdcat zless zmore
    tee tr cp dd'''.split()) + r')(?![A-Za-z0-9_-])|<')


# renderJobs (#3131): the hook reads a shell script the command runs. A command starts one with a word that holds a `/`
# (`./render.sh`) or with a shell; behind one of rule-guard's wrappers, keywords and text runners it can be any word
SCRIPT_READERS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'su', 'runuser', 'source', '.'}
CARRIERS = set('''sudo env timeout nice ionice stdbuf exec time command builtin nohup setsid chrt taskset flock numactl
    doas runuser systemd-run unbuffer chronic heavy xargs ! { if then elif else while until do watch find eval
    trap'''.split())
SPLIT = re.compile(r'[;&|(){}`\n]+')
ASSIGN = re.compile(r'[A-Za-z_]\w*\+?=')


def may_run_script(plain):
    """Whether a command of `plain` (the command's text without quotes) may run a shell script file."""
    for part in SPLIT.split(plain):
        words = part.split()
        if not words:
            continue
        first = words[0]
        if first in CARRIERS or first[0] in '<>' or first[0].isdigit() or ASSIGN.match(first):
            if any('/' in w or w in SCRIPT_READERS for w in words):
                return True
        elif '/' in first or first in SCRIPT_READERS:
            return True
    return False


def rule(data, env):
    """rule-guard's own first step, as a word search: a Bash or Monitor command that names none of the programs its
    rules read (git, gh, curl, wget, rm, sed, mv, a T3 name, a heavy command, a package runner; with testJobs on, a test
    command; with typecheckJobs on, a type check command; with renderJobs on, a renderer or what may run a script), holds no heredoc, no hint of a secrets or key file and no glob or brace with a program that reads files;
    a Read or Grep whose path and glob hold no such hint and no glob or brace; any other tool, but create_issue where
    ruleGuard.issueDuplicates (#1769), ruleGuard.issueCheckedRepos (issueFiling) or ruleGuard.issueLabels (#1255)
    names a repo, and a child start while loadGate is on (#2387: its brief is read)."""
    from agent_guards import config
    settings, problem = config.load('ruleGuard')
    if problem:   # the guard says so in its answer
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    tool, tool_input = ev.get('tool_name'), ev.get('tool_input') or {}
    if tool in ('Read', 'Grep'):
        return not (isinstance(tool_input, dict) and any(
            isinstance(tool_input.get(k), str) and (SECRET_HINT.search(tool_input[k]) or GLOB.search(tool_input[k]))
            for k in ('file_path', 'path', 'glob')))
    if tool not in {'Bash', 'Monitor'} and START_TOOL.match(str(tool)):
        return 'loadGate' in settings['off']
    if tool not in {'Bash', 'Monitor'}:
        return not ((settings['issueDuplicates'] or settings['issueCheckedRepos'] or settings['issueLabels'])
                    and str(tool).endswith('__create_issue'))
    cmd = tool_input.get('command') if isinstance(tool_input, dict) else None
    if not isinstance(cmd, str):
        return True
    words = set(RULE_WORDS) | set(settings['t3Names']) | {r['words'][0] for r in settings['heavyCommands']}
    if settings['testJobs']:   # #1538: test runs are read only where they must run as heavy jobs
        words |= {r['words'][0] for r in settings['testCommands']}
    if settings['typecheckJobs']:   # type checks too, where they must run as heavy jobs
        words |= {r['words'][0] for r in settings['typecheckCommands']}
    if settings['renderJobs']:   # #3131: renders too
        words |= {r['words'][0] for r in settings['renderCommands']}
    databases = [os.path.basename(r['file']) for r in settings['liveDatabases']]
    if databases:   # #3459: what copies a file; `cat`, used all the time, only with such a file's name (or a glob, below)
        words |= {'cp', 'install', 'rsync', 'dd', 'xfs_io'} | ({'cat'} if any(d in cmd for d in databases) else set())
    plain = cmd.replace('\\\n', '').replace('\\', '').replace("'", '').replace('"', '')
    # wideSearch (#2783): include the search programs in the same scan only for a possible wide start.
    # A custom root could be a relative child of the working directory.
    if (settings['wideSearchRoots'] != config.SEARCH_ROOTS or '..' in plain
            or ('/' in plain and re.search(r'(?<![\w.-])/', plain))
            or os.path.normpath(ev.get('cwd') or '.').replace('//', '/') in config.SEARCH_ROOTS):
        words.update(SEARCH_WORDS)
    found = re.compile(r'(?<![A-Za-z0-9_.-])(' + '|'.join(re.escape(w) for w in sorted(words)) + r')(?![A-Za-z0-9_-])')
    return ('<<' not in plain and 'docker' not in plain.lower() and not found.search(plain) and not SECRET_HINT.search(plain)
            and not (GLOB.search(plain) and READ_WORDS.search(plain))
            and not (settings['renderJobs'] and may_run_script(plain)))


FAST = {'capacity-pipe-guard': capacity_pipe,
        'memory-index-guard': memory_index, 'leak-guard': leak, 'rule-guard': rule}


class Late(BaseException):
    """FAST_BUDGET is up: the hook decides (a BaseException, so no `except Exception` in a fast check takes it)."""


ARMED = []


def _late(*_):
    if ARMED:
        raise Late()


def alarm(seconds):
    """Arm (seconds > 0) or disarm the FAST_BUDGET alarm (one-shot)."""
    if not hasattr(signal, 'SIGALRM'):
        return
    if seconds > 0:
        ARMED[:] = [True]
        signal.signal(signal.SIGALRM, _late)
        signal.setitimer(signal.ITIMER_REAL, seconds)
    else:
        del ARMED[:]
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)


def read_stdin(chunks, deadline):
    """Read stdin to its end into `chunks` (a list: what was read stays there when Late ends the read), by the
    time.monotonic() `deadline`. It waits with select() and reads only a stdin that is ready, so os.read never
    blocks and no alarm is armed: Late comes only while nothing is read. (An alarm that fires just after os.read
    returns, before its bytes are in `chunks`, loses them, and the hook would read the event without them; #1143.)
    Where select() cannot wait on fd 0 (no such fd kind for it) nothing more is read here: Late, so the hook reads
    the rest itself on its own clock. A plain read under the alarm there would bring the same race back."""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise Late()
        try:
            ready = select.select([0], [], [], left)[0]
        except (OSError, ValueError):   # select() cannot wait on this fd 0: the hook reads it (no fast pass)
            raise Late() from None
        if not ready:
            raise Late()
        b = os.read(0, 1 << 16)
        if not b:
            return b''.join(chunks)
        chunks.append(b)


class _Stdin(io.RawIOBase):
    """The hook's stdin: the bytes the fast path read, then whatever is still to come on fd 0 (nothing, unless
    FAST_BUDGET cut the read: the hook then reads the rest itself, under its own alarm)."""

    def __init__(self, head):
        super().__init__()
        self.head = head

    def readable(self):
        return True

    def readinto(self, b):
        if not self.head:
            data = os.read(0, len(b))
        else:
            data, self.head = self.head[:len(b)], self.head[len(b):]
        b[:len(data)] = data
        return len(data)


def passes(hook, data, env):
    """True only when the fast check of this hook is sure the hook would pass without a word."""
    check = FAST.get(os.path.basename(hook))
    if check is None:
        return False
    try:
        return check(data, env) is True
    except Exception:   # noqa: BLE001 - the hook decides
        return False


def hook_code(hook):
    """The hook's code object. From bytecode only when the .pyc beside the file the hook really is (the link
    /usr/local/bin/<hook> resolved: versions/<sha>/bin/__pycache__/, where the installer wrote it, in the manifest)
    is a checked-hash .pyc (PEP 552 flags 0b11) of exactly this source, made by this Python, owned by the source's
    owner and writable by nobody else. Python itself would also take an unchecked-hash .pyc, or a timestamp one whose
    mtime and size match, without looking at the source, and it looks next to the link: neither is used here.
    Anything else (no .pyc, another Python's cache tag, a changed source, an odd file) compiles the source as
    `python3 -IB <hook>` does, so the answer is the same, only slower. Either way the code (and every function in
    it, so a traceback) is named after `hook`, the path given."""
    real = os.path.realpath(hook)
    with open(real, 'rb') as f:
        source, src = f.read(), os.fstat(f.fileno())
    try:
        import _imp, marshal
        bx = sys.modules['_frozen_importlib_external']   # importlib's own file functions, already loaded
        key = getattr(_imp, 'pyc_magic_number_token', None)   # 3.14: the key of source_hash; before: the magic
        with open(bx.cache_from_source(real), 'rb') as f:
            st, head = os.fstat(f.fileno()), f.read(16)
            if (head[:4] == bx.MAGIC_NUMBER and head[4:8] == b'\x03\x00\x00\x00'
                    and head[8:] == _imp.source_hash(bx._RAW_MAGIC_NUMBER if key is None else key, source)
                    and st.st_uid == src.st_uid and not st.st_mode & 0o022):
                code = marshal.loads(f.read())
                if isinstance(code, type(hook_code.__code__)):
                    # named after the path the hook was given, as the source compiled below is (and as importlib
                    # names a module's cached code after its file): the .pyc holds the name of the file it was
                    # compiled from, the installer's temporary folder, gone by now (#1143)
                    _imp._fix_co_filename(code, hook)
                    return code
    except Exception:   # noqa: BLE001 - no usable bytecode: the source
        pass
    return compile(source, hook, 'exec', dont_inherit=True)


def run_hook(hook, data, args=()):
    """Run the hook file as __main__ with `data` (then the rest of fd 0) on its stdin and `args` as its arguments,
    as `python3 -IB <hook>` would (its sys.exit ends the process here; __file__ is the path it was given)."""
    stdin = sys.stdin
    code = hook_code(hook)
    sys.stdin = io.TextIOWrapper(io.BufferedReader(_Stdin(data)), encoding=stdin.encoding, errors=stdin.errors,
                                 newline='\n')
    mod = type(sys)('__main__')
    mod.__file__, mod.__loader__, mod.__spec__ = hook, None, None
    sys.modules['__main__'] = mod
    sys.argv = [hook, *args]
    exec(code, mod.__dict__)
    return 0


def main(argv):
    """argv: the hook file, then its own arguments (none from a settings entry: with any, the hook answers)."""
    if not argv:
        sys.stderr.write('usage: agent-guards-fast HOOK_FILE (hook event JSON on stdin; the settings entry: '
                         '`agent-guards hooks`)\n')
        return 1
    hook, args, chunks = argv[0], argv[1:], []
    deadline = time.monotonic() + FAST_BUDGET   # a read or a check that hangs goes to the hook, never to a pass
    try:
        data = read_stdin(chunks, deadline)
        left = deadline - time.monotonic()
        if left <= 0:
            raise Late()
        alarm(left)   # the check's time: the whole event is in `chunks` by now, an alarm here loses nothing
        ok = not args and passes(hook, data, os.environ)
        alarm(0)
    except Late:   # also one that fires while the alarm is turned off: the timer is one-shot, so this is the last
        alarm(0)
        data, ok = b''.join(chunks), False
    return 0 if ok else run_hook(hook, data, args)
