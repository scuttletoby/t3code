"""agent_guards.fast: the fast path of the hooks that run on every Bash call (bin/agent-guards-fast).

Each Bash call runs actions-disable-guard, capacity-pipe-guard, leak-guard, memory-index-guard and rule-guard. Started as a
script, Python compiles a hook's whole file on every call (a script's bytecode is never cached), and
actions-disable-guard is 5,000 lines: ~30 ms of compiling and ~10 ms of regular expressions before it reads the command, on an idle machine,
and many times that under memory pressure, up to the hook's timeout, which refuses the call.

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
5 s budget; a fast check never refuses).
The hook decides everything the fast check does not; its answer is the answer. Anything unexpected in the fast
check (a broken event, a machine file problem to report, a missing lib part) goes to the hook, never to a pass.
tests/fast.test.py runs every case of the hooks' tests both ways and expects the same answer.
"""
import io, json, os, re, select, signal, sys, time

TEXT_TOOLS = ('Bash', 'Monitor')   # the tools whose tool_input.command is shell text
# Seconds for reading stdin and the fast check (ms when all is well). Past it the hook decides on its own clock: the
# guard counts its 5 s budget from the process start (/proc), so it still answers within it, as without this file.
FAST_BUDGET = 3.0


def _text(data):
    """The event as the hook reads it from its stdin: decoded the same way."""
    return data.decode(sys.stdin.encoding or 'utf-8', sys.stdin.errors or 'strict')


def actions_disable(data, env):
    """The guard's own fast exit (agent_guards.quick, a checked copy of the guard's), and nothing else: a tool
    that runs no shell text, or a command of plain words quick_pass() takes and no file on PATH shadows."""
    if env.get('ACTIONS_DISABLE_GUARD_TEST_CRASH'):
        return False
    from agent_guards import quick
    if quick.SETTINGS_PROBLEM:   # the guard says so in its answer
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    if ev.get('tool_name') not in TEXT_TOOLS:
        return True
    cmd = (ev.get('tool_input') or {}).get('command') or ''
    cwd = ev.get('cwd') or os.getcwd()
    return quick.quick_pass(cmd) is True and not quick.quick_shadowed(cmd, cwd, env)


def capacity_pipe(data, env):
    """The guard's own first step: a command that does not hold a capacity check's name anywhere in its text."""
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
    return not isinstance(cmd, str) or not any(c in cmd for c in checks)


def memory_index(data, env):
    """PreToolUse: no Write/Edit/MultiEdit of a file named MEMORY.md. PostToolUse: the session's index is not there,
    or it is unchanged since the state file of this session (the guard's own first look, without writing)."""
    from agent_guards import config
    settings, problem = config.load('memoryIndex')
    if problem:
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    name = ev.get('hook_event_name')
    if name == 'PreToolUse':
        path = (ev.get('tool_input') or {}).get('file_path') or ''
        return ev.get('tool_name') not in ('Write', 'Edit', 'MultiEdit') or os.path.basename(path) != 'MEMORY.md'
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


# the programs leak-guard reads as a post or a push: a command without one of these names anywhere in its text (quotes
# and backslashes taken out first, so that g''h and g\\h count) holds no post
LEAK_NAMES = re.compile(r'(?<![A-Za-z0-9_])(gh|git|curl|wget|https?|xhs?)(?![A-Za-z0-9_])')


def leak(data, env):
    """leak-guard's own first step: a Bash or Monitor command that names no posting program, or another tool than
    the fork's GitHub post tools."""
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
    plain = cmd.replace('\\\n', '').replace('\\', '').replace("'", '').replace('"', '')
    return not LEAK_NAMES.search(plain)


# rule-guard's words: a command with none of them anywhere in its text (quotes and backslashes taken out, as for
# leak-guard) and no `<<` (a heredoc) breaks none of its rules. The T3 names and the heavy commands' first words come
# from the machine file; the package runners can start either. rm: rmVar (#870)
RULE_WORDS = ('git', 'gh', 'curl', 'wget', 'npx', 'bunx', 'pnpm', 'npm', 'bun', 'yarn', 'vp', 'rm')
# secretRead (#870): a command or a Read/Grep path with none of these in it (any case) names no secrets or key file
# by its name; a glob or a brace (`.e*`, `{.env,x}`) may name one, in a path or with a program that reads files
SECRET_HINT = re.compile(r'\.env|\.ssh|id_|\.pem|\.key|\.p12|\.pfx|\.ppk|\.jks|keystore|netrc|credentials|pgpass|'
                         r'hosts\.yml|auth\.json', re.I)
GLOB = re.compile(r'[*?\[{]')
# rule-guard's READERS, STDIN_READERS, cp and dd (fast.test.py checks this holds them), and `<`
READ_WORDS = re.compile(r'(?<![A-Za-z0-9_.-])(?:' + '|'.join('''cat tac head tail less more most bat batcat nl od xxd
    hexdump strings base64 base32 grep egrep fgrep zgrep rg ag ack sed awk gawk mawk cut sort uniq jq yq diff column
    fold fmt paste view vim vi nvim nano emacs rev pr expand unexpand iconv look zcat bzcat xzcat zstdcat zless zmore
    tee tr cp dd comm join sdiff xargs'''.split()) + r')(?![A-Za-z0-9_-])|<')
# rule-guard's (fast.test.py checks they are the same): the secret names as globs, how a glob is matched against them,
# and a backup's ending
SECRET_IN = {('.aws', 'credentials'), ('gh', 'hosts.yml'), ('.claude', '.credentials.json'),
             ('.codex', 'auth.json')}   # (folder, name)
# secretRead: every name a secrets or key file can have, as globs (lower case; secret_file's rules: env files, key
# stores, ssh keys, credentials files), each also with a backup's ending (BACKUP: `.env~`, `x.key.bak`). A glob word is
# judged by whether one name can match both it and one of these (globs_meet), not by trying sample names.
SECRET_GLOBS = tuple(g + end for g in (
    '.env', '.env.*', '.env-*', '.env_*', '*.env', '*.pem', '*.key', '*.p12', '*.pfx', '*.ppk', '*.jks', '*.keystore',
    '.netrc', '_netrc', '.git-credentials', '.pgpass', *(f'id_{k}{sk}' for k in ('rsa', 'dsa', 'ecdsa', 'ed25519')
                                                          for sk in ('', '_sk')))
    for end in ('', '~', '.[0-9]', '.[0-9][0-9]',
                *(f'.{b}' for b in ('bak', 'backup', 'orig', 'old', 'save', 'sav', 'swp', 'copy'))))
SSH_PUBLIC = re.compile(r'.*\.pub|known_hosts.*|authorized_keys.*')   # a glob in `.ssh` that names no key
# the usual env files by name: a tool's glob with a leading `*` is judged against these, not `.env.*` (secret_glob)
ENV_NAMES = tuple(f'.env{sep}{n}' for sep in '.-_' for n in (
    'local', 'dev', 'development', 'prod', 'production', 'stage', 'staging', 'test', 'ci'))
ANY = (True, frozenset())   # a glob position: (whether it is any character but `chars`, chars); ANY is `?`
PATTERN_TOKENS = {}   # globs_meet's patterns, read once


def glob_tokens(text):
    """The glob `text` as a list of positions: '*', or (negated, characters) for `?`, `[a-z]`, `[!x]`, `[^x]` and a
    plain or `\\`-escaped character. A `[` with no `]` is a plain `[`; a list with a POSIX class (`[[:alpha:]]`) is
    any character."""
    out, i = [], 0
    while i < len(text):
        ch, i = text[i], i + 1
        if ch == '*':
            if not out or out[-1] != '*':
                out.append('*')
        elif ch == '?':
            out.append(ANY)
        elif ch == '\\' and i < len(text):
            out.append((False, frozenset(text[i])))
            i += 1
        elif ch == '[' and text.find(']', i + 1 + (text[i:i + 1] in ('!', '^'))) > 0:
            neg = text[i] in ('!', '^')
            first = i + neg
            end = first + (text[first:first + 1] == ']')   # (a `]` first is a plain `]`; a class's `:]` ends no list)
            while end < len(text) and text[end] != ']':
                end = text.find(':]', end) + 2 if text.startswith('[:', end) and ':]' in text[end:] else end + 1
            body, i = text[first:end], end + 1
            if '[:' in body:
                out.append(ANY)
                continue
            chars, k = set(), 0
            while k < len(body):
                if k + 2 < len(body) and body[k + 1] == '-':
                    chars.update(map(chr, range(ord(body[k]), min(ord(body[k + 2]), ord(body[k]) + 256) + 1)))
                    k += 3
                else:
                    chars.add(body[k])
                    k += 1
            out.append((neg, frozenset(chars)))
        else:
            out.append((False, frozenset(ch)))
    return out


def _meet(x, y):
    """The characters both glob positions take (as a position)."""
    (nx, cx), (ny, cy) = x, y
    if nx and ny:
        return True, cx | cy
    if nx or ny:
        return False, (cy - cx) if nx else (cx - cy)
    return False, cx & cy


def globs_meet(glob, pattern, dot_ok=True):
    """Whether one file name matches both the shell glob `glob` and the glob `pattern`. Without dot_ok a name that
    starts with `.` must have the `.` written in `glob` (bash's `*` and `?` never match it, unless dotglob is on)."""
    a = glob if isinstance(glob, list) else glob_tokens(glob)   # (secret_glob reads its glob once)
    b = PATTERN_TOKENS.get(pattern) or PATTERN_TOKENS.setdefault(pattern, glob_tokens(pattern))
    k = 1   # quick no: the fixed ends (`*.md`, `*.pem`) cannot meet
    while k <= min(len(a), len(b)) and a[-k] != '*' != b[-k]:
        if _meet(a[-k], b[-k]) == (False, frozenset()):
            return False
        k += 1
    todo, seen = [(0, 0, False)], set()
    while todo:
        state = todo.pop()
        if state in seen:
            continue
        seen.add(state)
        i, j, started = state
        if i == len(a) and j == len(b):
            return True
        if i < len(a) and a[i] == '*':
            todo.append((i + 1, j, started))
        if j < len(b) and b[j] == '*':
            todo.append((i, j + 1, started))
        if i == len(a) or j == len(b) or a[i] == b[j] == '*':
            continue
        both = _meet(ANY if a[i] == '*' else a[i], ANY if b[j] == '*' else b[j])
        if not started and not dot_ok and (a[i] == '*' or a[i] == ANY):
            both = _meet(both, (True, frozenset('.')))
        if both[0] or both[1]:
            todo.append((i + (a[i] != '*'), j + (b[j] != '*'), True))
    return False


def secret_glob(name, folder, dot_ok=True):
    """Whether the glob `name` (lower case, a backup's ending taken off) in `folder` (a name, a glob or '') can match
    a secrets or key file: one of SECRET_GLOBS, one of SECRET_IN's names in its folder, or, in a folder that can be
    `.ssh`, any name but a public key's, known_hosts and authorized_keys. dot_ok None (a tool's glob): a leading
    `*`/`?` may match a dot for a fixed name (`*env` can be `.env`) but not for a name pattern (`*.ts` is not
    taken as `.env.ts`, but as one of ENV_NAMES: `*.local`)."""
    glob = glob_tokens(name)
    if any(globs_meet(glob, g, ('*' not in g) if dot_ok is None else dot_ok) for g in SECRET_GLOBS):
        return True
    if dot_ok is None and any(globs_meet(glob, g) for g in ENV_NAMES):
        return True
    dot_ok = dot_ok is not False
    if any(globs_meet(folder, f, dot_ok) and globs_meet(glob, n, dot_ok) for f, n in sorted(SECRET_IN)):
        return True
    return globs_meet(folder, '.ssh', dot_ok) and not SSH_PUBLIC.fullmatch(name)


def secret_folder(folder, dot_ok=True):
    """Whether the folder name `folder` (a name, a glob or '') can be one that holds secrets by name: `.ssh`, or one of
    SECRET_IN's folders (`.aws`, `gh`)."""
    return any(globs_meet(folder, f, dot_ok is not False) for f in sorted({'.ssh'} | {f for f, _ in SECRET_IN}))


BACKUP = re.compile(r'(?:~|\.(?:bak|backup|orig|old|save|sav|swp|copy|\d+))+$')


def glob_hint(text, dots=None):
    """Whether a word of `text` with a glob or a brace may match a secrets or key file, as rule-guard's secret_file
    judges it: a brace list or range and a variable go to it; a glob when one name can match both it and a secret's
    name (secret_glob: `.e*`, `id_*`, `~/.s*/x`, not `*.md`), unless the name is nearly all glob and its folder cannot
    be `.ssh`. `dots` is rule-guard's GLOB_DOTS: None for a tool's path, else whether dotglob is on."""
    for word in re.split(r'[\s;&|()<>`]+', text.lower()):
        if not GLOB.search(word):
            continue
        if '$' in word or ('{' in word and (',' in word or '..' in word)):
            return True
        parts = [p for p in word.split('/') if p not in ('', '.')]
        name = BACKUP.sub('', parts[-1].rpartition('=')[2]) if parts else ''
        folder = parts[-2] if len(parts) > 1 else ''
        if not name or not any(c in name + folder for c in '*?['):
            continue
        if len(re.sub(r'[*?]|\[[^]]*\]', '', name)) < 2 and not name.startswith('.') and dots is not True and (
                not secret_folder(folder, dots is not False)):
            continue
        if secret_glob(name, folder, dots):
            return True
    return False


def rule(data, env):
    """rule-guard's own first step, as a word search: a Bash or Monitor command that names none of the programs its
    rules read (git, gh, curl, wget, rm, a T3 name, a heavy command, a package runner; with testJobs on, a test
    command), holds no heredoc, no hint of a secrets or key file and no glob or brace with a program that reads files;
    a Read or Grep whose path and glob hold no such hint and no glob or brace."""
    from agent_guards import config
    settings, problem = config.load('ruleGuard')
    if problem:   # the guard says so in its answer
        return False
    ev = json.loads(_text(data))
    if not isinstance(ev, dict):
        return False
    tool, tool_input = ev.get('tool_name'), ev.get('tool_input') or {}
    if tool in ('Read', 'Grep'):   # a Grep prints lines only with output_mode content
        return not (isinstance(tool_input, dict) and (tool == 'Read' or tool_input.get('output_mode') == 'content')
                    and any(isinstance(tool_input.get(k), str) and (
                        SECRET_HINT.search(tool_input[k]) or glob_hint(tool_input[k]))
                        for k in ('file_path', 'path', 'glob')))
    if tool not in {'Bash', 'Monitor'}:
        return True
    cmd = tool_input.get('command') if isinstance(tool_input, dict) else None
    if not isinstance(cmd, str):
        return True
    words = set(RULE_WORDS) | set(settings['t3Names']) | {r['words'][0] for r in settings['heavyCommands']}
    if settings['testJobs']:   # #1538: test runs are read only where they must run as heavy jobs
        words |= {r['words'][0] for r in settings['testCommands']}
    plain = cmd.replace('\\\n', '').replace('\\', '').replace("'", '').replace('"', '')
    found = re.compile(r'(?<![A-Za-z0-9_.-])(' + '|'.join(re.escape(w) for w in sorted(words)) + r')(?![A-Za-z0-9_-])')
    return ('<<' not in plain and not found.search(plain) and not SECRET_HINT.search(plain)
            and not (GLOB.search(plain) and READ_WORDS.search(plain)
                     and glob_hint(plain, bool(re.search(r'dotglob|globignore', plain, re.I)))))


FAST = {'actions-disable-guard': actions_disable, 'capacity-pipe-guard': capacity_pipe,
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
