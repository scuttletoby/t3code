"""heavy sweep: find what a command left behind when nothing else cleans it up, stop the test-shaped part, report
the rest (fork-kit/heavy/README.md, "Leftover sweep").

  heavy sweep               one sweep: stop or report, write the log and the short report
  heavy sweep --dry-run     the same, but stop nothing (also the default until heavy.sweep.stop is true)
  heavy sweep --json        look only (no stop, no log, no lock): {"v": 1, "leftovers": [...], ...} on stdout
  heavy leftovers [--older-than AGE] [--json]
                            look only: what is left behind (processes, heavy scopes, containers) older than AGE
                            (seconds, or 30m, 2h, 1d; default heavy.sweep.minAgeSeconds), each with its owner and
                            age; stops nothing, writes nothing, and works without the heavy.sweep settings
  heavy docker-label        print the owner label for a container a test starts: fork-kit.heavy.owner=<owner>
  heavy docker-label --value [--owner-pid PID]   only the value; --owner-pid names the owner process

It finds, for the user it runs as:
  (a) processes whose owner is gone: reparented to the user manager (or pid 1), not a unit's own main or control
      process, not in a unit of heavy.sweep.knownUnits, not in a live heavy scope, older than minAgeSeconds, and
      busy (busyCpuPercent over a one-second sample) or long-lived (longLivedSeconds). A test-shaped one (its own
      command, the program and its script, matches heavy.sweep.testPatterns) is stopped with what it started in
      its own unit; the others are reported. Session leaders and terminal multiplexers (tmux, screen, sshd, a
      login or interactive shell) are never stopped, and what runs inside them is never stopped with anything.
      A heavy that runs a live scope is never stopped, whatever its age.
      A heavy scope whose heavy is gone (heavy killed with kill -9) is stopped as a whole, as heavy would have
      done; one kept on purpose (HEAVY_KEEP=1) is only reported.
  (b) Docker containers with the label fork-kit.heavy.owner of this user whose owner (a heavy scope, or a pid
      with its start time) is gone: removed (by full id) with their anonymous volumes. One whose owner is a kept
      scope (HEAVY_KEEP=1) is only reported. Running containers without the label are reported, never touched.
  (c) heavy scopes with no process left in them (a heavy killed while it started): stopped. One that holds only
      another user's processes is reported.
  (d) a pnpm store of this user at the root of a tmpfs (/dev/shm/.pnpm-store, left by an install in a worktree
      there): removed when none of the user's processes has a file in it or runs pnpm on that tmpfs; else reported.
      One at the root of a local disk filesystem with at least heavy.sweep.storePruneMiB that no checkout links is
      pruned (`pnpm store prune`) under the same rule.

Settings: the "heavy" section of the machine file (fork-kit/common/README.md), key "sweep". No file, no
section, an unknown key or a newer version: nothing is checked or stopped, the reason is printed, exit 1.
`heavy leftovers` uses the defaults when the file or the section is not there (it only looks), and refuses a
broken one like the sweep.
"""
import contextlib, datetime, fcntl, fnmatch, json, os, re, shlex, signal, stat
import pwd, shutil, subprocess, sys, tempfile, time

KIT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
LABEL = 'fork-kit.heavy.owner'
GUARD_PREFIX = 'scope-guard-'      # bin/heavy runs a job's guard in its own unit scope-guard-<the job's scope>
KEEP_PREFIX = 'heavy-keep-'        # heavy names a scope kept with HEAVY_KEEP=1 heavy-keep-*.scope: never stopped
DEFAULT_REPORT = '~/.local/state/heavy-sweep'
LOG_MAX = 1 << 20
STORE_NAME = '.pnpm-store'      # pnpm's store at the root of the filesystem of a project not on its usual store's
DISK_FS = frozenset({'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs', 'bcachefs'})   # local: lstat never hangs
PRUNE_TIMEOUT = 300
MAX_TEXT = 160
# Session leaders and terminal multiplexers: their command line can name a program they only started (`tmux new
# python3 a.test.py`), and they host other sessions. Never test-shaped, never stopped, never entered by a stop.
SESSION_PROGRAMS = frozenset({'tmux', 'screen', 'SCREEN', 'sshd', 'systemd', 'login', 'su', 'sudo', 'dtach',
                              'abduco', 'zellij', 'mosh-server', 'byobu'})
SHELLS = frozenset({'sh', 'bash', 'dash', 'zsh', 'ksh', 'mksh', 'ash', 'fish', 'tcsh', 'csh'})
# Programs whose script (the first argument that is not an option) is what they run; options that take a value
OPTION_VALUES = {
    'python': {'-W', '-X', '-Q', '--check-hash-based-pycs'},
    'node': {'-r', '--require', '--import', '--loader', '--experimental-loader', '--input-type', '-C', '--conditions',
             '--env-file', '--env-file-if-exists', '--title', '--inspect-port', '--debug-port', '--redirect-warnings',
             '--watch-path', '--disable-warning', '--unhandled-rejections', '--test-name-pattern',
             '--test-skip-pattern', '--test-reporter', '--test-reporter-destination', '--test-concurrency',
             '--test-shard', '--test-timeout', '--report-dir', '--report-filename', '--diagnostic-dir',
             '--localstorage-file', '--openssl-config', '--stack-trace-limit'},
    'java': {'-cp', '-classpath', '--class-path', '-p', '--module-path', '--add-modules', '--add-opens',
             '--add-exports', '--add-reads', '--patch-module', '--limit-modules', '--upgrade-module-path'},
    'shell': {'-o', '+o', '-O', '+O'},
    'other': {'-I', '-x'},
}
# One program's own: fish's -C/--init-command run code before the script or the prompt (in bash and zsh, -C is a
# plain flag); php's -d (an ini setting), -c (php.ini) and -z (an extension) take a word (perl's -d and ruby's do not)
NAMED_VALUES = {'fish': {'-C', '--init-command'}, 'php': {'-d', '-c', '-z'}}
# options whose next word is the program itself (inline code, a module, a jar); --command is fish's -c
INLINE = {'python': {'-c', '-m'}, 'node': {'-e', '-p', '--eval', '--print'}, 'java': {'-jar', '-m', '--module'},
          'shell': {'-c', '--command'}, 'other': {'-e', '-E', '-r', '-B', '-R'}}
# of those, the ones whose next word is code text, which can hold a short password (`sh -c 'mysql -phunter2'`)
CODE = {'python': {'-c'}, 'node': {'-e', '-p', '--eval', '--print'}, 'shell': {'-c', '--command'},
        'other': {'-e', '-E', '-r', '-B', '-R'}}   # php -B/-R: code run before and for each input line
# Short options bundled in one word (`bash -lc`, `bash -euo pipefail`, `python3 -uc`, `node -pe`, `perl -lne`). For a
# shell, c anywhere in it is -c, and each o/O in it takes a word first. For the others, the last letter acts as if it
# stood alone. A letter whose value is attached ends the word: the rest is its value (`-Wignore`, `-Mre`, `-rjson`,
# `perl -lFx`). perl's and ruby's -0 and -l take only digits (`-0777ne`, `-l0ne`).
BUNDLED = {'shell': '', 'python': 'WXQ', 'node': '', 'other': 'MmIixdDrFC'}
INTERPRETERS = {'node': 'node', 'nodejs': 'node', 'bun': 'node', 'deno': 'node', 'java': 'java', 'ruby': 'other',
                'perl': 'other', 'php': 'other', 'Rscript': 'other', 'lua': 'other', 'tclsh': 'other'}
# Wrappers that run one command for as long as they live: their own command is the wrapper plus that command's.
# env, nice, nohup, setsid and stdbuf exec that command, so a live process has their argv only behind one that stays
# (timeout, time, xvfb-run); env -S STRING (--split-string) splits STRING into the command (a `#!/usr/bin/env -S` line)
WRAPPERS = {'timeout': ({'-s', '--signal', '-k', '--kill-after'}, 1), 'env': ({'-u', '--unset', '-C', '--chdir'}, 0),
            'nice': ({'-n', '--adjustment'}, 0), 'nohup': (set(), 0), 'setsid': (set(), 0), 'stdbuf': (set(), 0),
            'time': ({'-f', '--format', '-o', '--output'}, 0),
            'xvfb-run': ({'-s', '--server-args', '-n', '--server-num', '-e', '--error-file', '-f', '--auth-file',
                          '-p', '--xauth-protocol', '-w', '--wait'}, 0)}
# Wrappers and env -S strings nested deeper than this are not read (a crafted `env -S-S-S...` word): that process is
# only reported
MAX_NESTING = 8
# Left alone and not reported (whole command line). The code never stops a session leader or multiplexer anyway.
DEFAULT_IGNORE = ('^(tmux|screen|SCREEN)( |:|$)', '^-')
SECRET_WORD = re.compile(r'(token|secret|passw|pwd|apikey|api[_-]key|auth|credential|cookie|bearer|private[_-]?key)',
                         re.I)
TOKEN_SHAPE = re.compile(r'(gh[pousr]_|github_pat_|glpat-|xox[abposr]-|sk-|AKIA|eyJ)[^\s\'"]*|'
                         r'[A-Za-z0-9+/_=.-]{32,}')


_LIB = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [_LIB] + [p for p in sys.path if p != _LIB]
if os.path.dirname(getattr(sys.modules.get('kit_load'), '__file__', None) or '') != _LIB:
    sys.modules.pop('kit_load', None)   # another kit copy's (a test's copy, in one process): this kit's own
import kit_load  # noqa: E402  (the kit's one loader, #800 item 5)

# fork-kit/common/machine_file.py: in the version folder once installed, next to the kit in the repository
machine_file = kit_load.load('fork_kit_machine_file', 'common/machine_file.py', __file__)
# its report folder, 0700 with the folders above it (lib/heavy_folders.py, #2189)
private_folders = kit_load.load('heavy_folders', 'lib/heavy_folders.py', __file__).private_folders
MachineFileError = machine_file.MachineFileError


def _regexes(value):
    if not all(isinstance(v, str) and v for v in value):
        return 'must be a list of non-empty strings'
    for v in value:
        try:
            re.compile(v)
        except re.error as e:
            return f'{v!r} is not a regular expression ({e})'
    return None


def _globs(value):
    return None if all(isinstance(v, str) and v for v in value) else 'must be a list of non-empty strings'


def _report_dir(value):
    path = os.path.expanduser(value)
    return None if os.path.isabs(path) else 'must be an absolute folder (or start with ~/)'


SPEC = {
    'minAgeSeconds': ((int, float), 600, lambda v: None if v >= 60 else 'must be at least 60'),
    'longLivedSeconds': ((int, float), 7200, lambda v: None if v >= 60 else 'must be at least 60'),
    'busyCpuPercent': ((int, float), 20, lambda v: None if 0 < v <= 10000 else 'must be more than 0'),
    'stop': (bool, False, None),
    'report': (str, DEFAULT_REPORT, _report_dir),
    'knownUnits': (list, [], _globs),
    'knownContainers': (list, [], _globs),
    'testPatterns': (list, [], _regexes),
    'ignorePatterns': (list, list(DEFAULT_IGNORE), _regexes),
    'storePruneMiB': ((int, float), 1024, lambda v: None if v >= 0 else 'must be 0 or more'),
}
SECTION_SPEC = {'sweep': (dict, machine_file.REQUIRED, None), 'queue': (dict, None, None),  # heavy_queue.py
                'capacity': (dict, None, None),                                               # heavy_facts.py
                'disk': (dict, None, None)}                                     # t3-capacity (heavy_facts.disk_check)
LOOK_SPEC = dict(SECTION_SPEC, sweep=(dict, None, None))       # heavy leftovers: no sweep settings is the defaults


class Refused(Exception):
    pass


class Proc:
    __slots__ = ('pid', 'ppid', 'uid', 'state', 'comm', 'argv', 'cmdline', 'cgroup', 'unit', 'start', 'ticks', 'age',
                 'cpu')

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def text(self):
        """For the log, the report and the journal: the program and its script only (never the other arguments),
        with anything that looks like a secret masked."""
        argv = self.argv or []
        try:
            own = own_command(argv, shown=True) if not is_session(self) else argv[:1]
        except Unreadable:
            own = argv[:1]
        cmd = redact(' '.join(own)) if own else f'[{self.comm}]'
        if len(argv) > len(own):
            cmd += f' (+{len(argv) - len(own)} args)'
        cmd = cmd if len(cmd) <= MAX_TEXT else cmd[:MAX_TEXT - 3] + '...'
        return (f'pid {self.pid} {self.comm} ({duration(self.age)} old, cpu {self.cpu:.0f}%, '
                f'unit {self.unit or "?"}): {cmd}')


def program(arg0):
    return os.path.basename(arg0 or '')


def is_session(p):
    """A session leader or terminal multiplexer (tmux, screen, sshd, systemd, a login shell `-bash`, an interactive
    shell with no script): it hosts other sessions, and its command line can name a program it only started."""
    argv = p.argv or []
    first = argv[0] if argv else ''
    if first.startswith('-'):
        return True
    if program(first) in SESSION_PROGRAMS or (p.comm or '').split(':')[0].strip() in SESSION_PROGRAMS:
        return True
    if program(first) in SHELLS:
        return own_command(argv) == argv[:1]
    return False


def interpreter_kind(name):
    if re.fullmatch(r'python[0-9.]*|pypy[0-9.]*', name):
        return 'python'
    if name in SHELLS:
        return 'shell'
    return INTERPRETERS.get(name)


class Unreadable(ValueError):
    pass


def own_command(argv, shown=False, depth=0):
    """The part of a command line that is the process's own program: the executable and, for an interpreter (python,
    node, java, a shell, ...), its script, module, jar or -c text; for a wrapper that runs one command for as long
    as it lives (timeout, env, nohup, xvfb-run, ...), the wrapper plus that command's own part. Other arguments
    (which can name anything: a prompt, a file to edit, a program to start in a session) are left out.
    shown=True is the form for the log, the report and the journal: code text is cut by code_text(). Unreadable
    when wrappers or env -S strings nest more than MAX_NESTING deep."""
    if not argv:
        return []
    name = program(argv[0])
    if name in WRAPPERS:
        if depth >= MAX_NESTING:
            raise Unreadable(f'wrappers or env -S nested more than {MAX_NESTING} deep')
        takes, positional = WRAPPERS[name]
        i = 1
        while i < len(argv):
            a = argv[i]
            if a == '--':
                i += 1
                break
            split = env_split(argv, i) if name == 'env' else None
            if split is not None:                   # env reads the string itself: its NAME=value, -i, -u X, --
                return own_command(argv[:1] + split, shown, depth + 1)
            if a in takes:
                i += 2
            elif a.startswith('-') or (name == 'env' and '=' in a):
                i += 1
            elif positional:
                positional -= 1
                i += 1
            else:
                break
        while name == 'env' and i < len(argv) and '=' in argv[i]:
            i += 1              # env -- NAME=value cmd: still env's assignment (GNU env; =value too, an empty name)
        rest = own_command(argv[i:], shown, depth + 1)
        return argv[:1] + rest
    kind = interpreter_kind(name)
    if kind is None:
        return argv[:1]
    takes = OPTION_VALUES.get(kind, set()) | NAMED_VALUES.get(name, set())
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == '--':
            return argv[:1] + argv[i + 1:i + 2]
        if a in INLINE.get(kind, ()):
            i += 1 + (kind == 'shell' and argv[i + 1:i + 2] == ['--'])     # sh -c -- CODE
            if shown and a in CODE.get(kind, ()) and i < len(argv):
                return argv[:1] + [a, code_text(argv[i], kind)]
            return argv[:1] + [a] + argv[i:i + 1]
        bundled = bundled_option(kind, a)
        if bundled:
            opt, values = bundled
            j = i + 1
            for _ in range(values):        # an option's value never starts with '-' (zsh -oerrexit -c: -c is next)
                j += j < len(argv) and not argv[j].startswith('-')
            j += opt is not None and kind == 'shell' and argv[j:j + 1] == ['--']      # sh -ec -- CODE
            # perl -pie CODE, -Fxe CODE: an attached value ends in e, and perl reads CODE as a script (and stops at
            # once); shown, a script word there is cut like code
            if opt is None and shown and '-' + a[-1] in CODE[kind] and j < len(argv) and not argv[j].startswith('-'):
                opt = '-' + a[-1]
            if opt is None:
                i = j
                continue
            if shown and opt in CODE[kind] and j < len(argv):
                return argv[:1] + [a, code_text(argv[j], kind)]
            return argv[:1] + [a] + argv[j:j + 1]
        if a in takes:
            i += 2
        elif a.startswith(('-', '@')) or (kind == 'shell' and a.startswith('+')):
            i += 1
        else:
            return argv[:1] + [a]
    return argv[:1]


def bundled_option(kind, a):
    """For a word of bundled short options (see BUNDLED): (the inline option it acts as, or None; how many of the
    words after it are option values). None when the word is not bundled short options."""
    if kind == 'other':
        a = re.sub(r'(?<=[0l])[0-7]+', '', a)          # perl/ruby -0777, -l0: the digits are -0's or -l's value
    if kind not in BUNDLED or not re.fullmatch(r'-[A-Za-z0]{2,}' if kind == 'other' else r'-[A-Za-z]{2,}', a):
        return None
    if kind == 'shell':
        return ('-c' if 'c' in a else None), a.count('o') + a.count('O')
    attached = next((k for k in range(1, len(a)) if a[k] in BUNDLED[kind]), None)
    if attached is not None and attached < len(a) - 1:
        return None, 0
    last = '-' + a[-1]
    if last in INLINE[kind]:
        return last, 0
    return None, (1 if last in OPTION_VALUES.get(kind, ()) else 0)


def code_text(code, kind):
    """Inline code as shown: its length, and for a shell also its first word when that looks like a program name and
    is not the whole code; never the rest, where a password can be too short or too plain for redact() to see
    (-phunter2, -u admin:hunter2, PASS=x). In python, node, perl, ruby or php, the first word is code too."""
    words = code.split()
    if kind != 'shell' or len(words) < 2 or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./+-]*', words[0]):
        return f'[{len(code)} chars]'
    return f'[{words[0]} ... {len(code)} chars]'


# a word of an env -S string, read left to right: an unquoted # after a space (one that starts a word) is a comment
ENV_SPLIT_PART = re.compile(r'''(?P<comment>\s#)|'[^']*'?|"(?:\\[\s\S]|[^"\\])*"?|\\[\s\S]?''')


def env_split(argv, i):
    """For env at argv[i]: the command `-S STRING`, `-SSTRING` (also after env's flags: `-iS`) or
    `--split-string=STRING` names, with the words after it, or None for another word. STRING is split like a shell
    would (quotes; an unclosed quote splits at spaces). As in GNU env, an unquoted # that starts a word starts a
    comment to the end of STRING (past a newline too); a # inside a word (ab#cd) is part of it."""
    a = argv[i]
    short = re.match(r'-[i0v]*S', a)
    if a == '--split-string' or (short and short.end() == len(a)):
        text, rest = (argv[i + 1] if i + 1 < len(argv) else ''), argv[i + 2:]
    elif a.startswith('--split-string='):
        text, rest = a.split('=', 1)[1], argv[i + 1:]
    elif short:
        text, rest = a[short.end():], argv[i + 1:]
    else:
        return None
    comment = next((m for m in ENV_SPLIT_PART.finditer(' ' + text) if m.group('comment')), None)
    if comment:
        text = text[:comment.start()]
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
    return words + rest


def redact(text):
    """Mask what looks like a secret: the value after a secret-looking name (--token=X, --token X, PASSWORD=X,
    Authorization: Bearer X), a password in a URL, and token-shaped words (ghp_..., long random strings)."""
    out, hide = [], False
    for word in text.split(' '):
        if hide and word and not word.startswith('-'):
            out.append('***')
            hide = SECRET_WORD.search(word) is not None
            continue
        m = re.match(r'^([^=:]*[=:])(.+)$', word)
        if m and SECRET_WORD.search(m.group(1)):
            word = m.group(1) + '***'
            hide = False
        else:
            hide = SECRET_WORD.search(word) is not None
        word = re.sub(r'(://[^/@:\s]*:)[^/@\s]+@', r'\1***@', word)
        out.append(TOKEN_SHAPE.sub('***', word))
    return ' '.join(out)


def clip(text, n=60):
    text = redact(str(text))
    return text if len(text) <= n else text[:n - 3] + '...'


def duration(seconds):
    s = int(max(0, seconds or 0))
    if s >= 86400:
        return f'{s // 86400}d{s % 86400 // 3600}h'
    if s >= 3600:
        return f'{s // 3600}h{s % 3600 // 60}m'
    if s >= 60:
        return f'{s // 60}m'
    return f'{s}s'


def unit_of(cgroup):
    """The innermost unit (.service or .scope) of a cgroup path, or ''."""
    for part in reversed((cgroup or '').split('/')):
        if part.endswith(('.service', '.scope')):
            return part
    return ''


def is_heavy_scope(unit):
    return unit.startswith('heavy-') and unit.endswith('.scope')


def is_kept_scope(unit):
    return unit.startswith(KEEP_PREFIX) and unit.endswith('.scope')


def parse_owner(value):
    """{'uid': int, 'scope': str} or {'uid': int, 'pid': int, 'start': int}, or None for a bad label."""
    try:
        parts = dict(p.split('=', 1) for p in value.split(','))
        uid = int(parts['uid'])
        if set(parts) == {'uid', 'scope'} and is_heavy_scope(parts['scope']):
            return {'uid': uid, 'scope': parts['scope']}
        if set(parts) == {'uid', 'pid', 'start'}:
            return {'uid': uid, 'pid': int(parts['pid']), 'start': int(parts['start'])}
    except (ValueError, KeyError, AttributeError):
        pass
    return None


def parse_created(text):
    """Docker's Created ('2026-11-12T10:00:00.123456789Z' or with an offset) as epoch seconds, or None."""
    m = re.match(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$', text or '')
    if not m:
        return None
    tz = '+00:00' if m.group(2) == 'Z' else m.group(2)
    return datetime.datetime.fromisoformat(m.group(1) + tz).timestamp()


class Sweep:
    # Fixed places; tests point them at fakes.
    proc = '/proc'
    service = None              # a delegated service: only jobs in its slice are ours
    systemctl = None            # found in /usr/bin or /bin
    docker = None               # found in /usr/bin, /bin, /usr/local/bin; '' = not installed
    machine_path = None         # machine_file.default_path()
    owner_uid = 0               # who must own the machine file
    sample_seconds = 1.0
    stop_grace = 5.0
    note_dirs = None            # the folders of docker-label's notes; None = the user's own (note_bases)
    mountinfo = '/proc/self/mountinfo'     # where the mounts are (stray pnpm stores)
    pnpm = None                 # found as the user's shell would (pnpm_path); '' = none

    def __init__(self):
        self.uid = os.getuid()
        self.pid = os.getpid()
        self.clk = os.sysconf('SC_CLK_TCK')
        self._now = time.time
        self._sleep = time.sleep
        self._pidfd_open = getattr(os, 'pidfd_open', None)
        self._pidfd_send = getattr(signal, 'pidfd_send_signal', None)
        self._close = os.close
        self.notes, self.items, self.log_file = [], [], None
        self.foreign_units = set()      # units that hold a process of another user

    # ---------- settings ----------

    def settings(self, optional=False):
        """heavy.sweep with its defaults. optional (heavy leftovers): no file, no heavy section or no sweep key in
        it is the defaults (cfg['defaults'] is True); a broken file is still refused."""
        section = machine_file.read_section('heavy', self.machine_path, self.owner_uid, optional=optional)
        path = self.machine_path or machine_file.default_path()
        section = machine_file.fields({} if section is None else section, LOOK_SPEC if optional else SECTION_SPEC,
                                      f'{path}: heavy')
        cfg = machine_file.fields(section['sweep'] or {}, SPEC, f'{path}: heavy.sweep')
        cfg['report'] = os.path.expanduser(cfg['report'])
        cfg['path'] = path
        cfg['defaults'] = section['sweep'] is None
        return cfg

    # ---------- processes ----------

    def boot_time(self):
        with open(f'{self.proc}/stat', encoding='ascii') as f:
            for line in f:
                if line.startswith('btime '):
                    return int(line.split()[1])
        raise Refused(f'{self.proc}/stat has no btime')

    def read_proc(self, pid):
        base = f'{self.proc}/{pid}'
        try:
            with open(f'{base}/stat', encoding='utf-8', errors='replace') as f:
                stat = f.read()
            with open(f'{base}/status', encoding='utf-8', errors='replace') as f:
                status = f.read()
            with open(f'{base}/cmdline', 'rb') as f:
                cmdline = f.read()
            with open(f'{base}/cgroup', encoding='utf-8', errors='replace') as f:
                cgroup = ''.join(line[3:].strip() for line in f if line.startswith('0::'))
        except OSError:
            return None
        try:
            left, right = stat.find('('), stat.rfind(')')
            rest = stat[right + 2:].split()
            uid = next(int(line.split()[1]) for line in status.splitlines() if line.startswith('Uid:'))
            argv = [a.decode('utf-8', 'replace') for a in cmdline.split(b'\0') if a]
            return Proc(pid=int(pid), comm=stat[left + 1:right], state=rest[0], ppid=int(rest[1]),
                        ticks=int(rest[11]) + int(rest[12]), start=int(rest[19]), uid=uid, argv=argv,
                        cmdline=' '.join(argv), cgroup=cgroup, unit=unit_of(cgroup), cpu=0.0)
        except (ValueError, IndexError, StopIteration):
            return None

    def scan(self):
        out = {}
        try:
            names = os.listdir(self.proc)
        except OSError as e:
            raise Refused(f'cannot list {self.proc}: {e.strerror}')
        for name in names:
            if name.isdigit():
                p = self.read_proc(name)
                if p is not None and p.uid == self.uid and p.state != 'Z':
                    out[p.pid] = p
                elif p is not None and p.uid != self.uid:
                    self.foreign_units.add(p.unit)
        return out

    def sample(self):
        """Two scans a moment apart: the second, with each process's age and its CPU use in between."""
        first, t0 = self.scan(), time.monotonic()
        self._sleep(self.sample_seconds)
        procs, dt = self.scan(), max(time.monotonic() - t0, self.sample_seconds, 0.001)
        btime, now = self.boot_time(), self._now()
        for p in procs.values():
            p.age = now - (btime + p.start / self.clk)
            before = first.get(p.pid)
            if before is not None and before.start == p.start:
                p.cpu = max(0.0, (p.ticks - before.ticks) / self.clk / dt * 100)
        return procs

    def alive(self, p):
        cur = self.read_proc(p.pid)
        return cur is not None and cur.start == p.start and cur.uid == p.uid and cur.state != 'Z'

    def signal(self, p, sig):
        """Send sig to exactly this process: 'sent', 'gone', or 'reused' (the pid is another process now). The
        pidfd pins the process before its start time is compared, so a pid reused in between is never signalled."""
        if self._pidfd_open is None or self._pidfd_send is None:
            if not self.alive(p):
                return 'gone' if self.read_proc(p.pid) is None else 'reused'
            try:
                os.kill(p.pid, sig)
            except ProcessLookupError:
                return 'gone'
            return 'sent'
        try:
            fd = self._pidfd_open(p.pid)
        except ProcessLookupError:
            return 'gone'
        try:
            cur = self.read_proc(p.pid)
            if cur is None or cur.state == 'Z':
                return 'gone'
            if cur.start != p.start or cur.uid != p.uid:
                return 'reused'
            self._pidfd_send(fd, sig)
            return 'sent'
        except ProcessLookupError:
            return 'gone'
        finally:
            self._close(fd)

    def stop_procs(self, procs):
        """TERM, then KILL after the grace time. Returns (stopped, reused, still running) lists of Proc."""
        reused, sent = [], []
        for p in procs:
            r = self.signal(p, signal.SIGTERM)
            (reused if r == 'reused' else sent).append(p)
        end = time.monotonic() + self.stop_grace
        left = [p for p in sent if self.alive(p)]
        while left and time.monotonic() < end:
            self._sleep(0.1)
            left = [p for p in left if self.alive(p)]
        for p in left:
            if self.signal(p, signal.SIGKILL) == 'reused':
                reused.append(p)
        end = time.monotonic() + 5
        left = [p for p in left if p not in reused and self.alive(p)]
        while left and time.monotonic() < end:
            self._sleep(0.1)
            left = [p for p in left if self.alive(p)]
        stopped = [p for p in sent if p not in left and p not in reused]
        return stopped, reused, left

    # ---------- systemd ----------

    def run_tool(self, argv, timeout=60):
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)

    def systemctl_path(self):
        if self.systemctl:
            return self.systemctl
        for folder in ('/usr/bin', '/bin'):
            path = os.path.join(folder, 'systemctl')
            if os.access(path, os.X_OK):
                return path
        raise Refused('systemctl not found in /usr/bin or /bin (the sweep needs systemd)')

    def units(self, names):
        """{unit: {MainPID, ControlPID, Description, ActiveState}} from the user manager."""
        if self.service:
            return {}
        names = sorted({n for n in names if n})
        if not names:
            return {}
        try:
            r = self.run_tool([self.systemctl_path(), '--user', 'show', '-p',
                               'Id,MainPID,ControlPID,Description,ActiveState', '--', *names])
        except (OSError, subprocess.SubprocessError) as e:
            raise Refused(f'cannot reach the systemd user manager ({e})')
        if r.returncode != 0:
            err = (r.stderr.strip() or f'exit {r.returncode}').splitlines()[-1]
            raise Refused(f'cannot reach the systemd user manager ({err})')
        out = {}
        for block in r.stdout.split('\n\n'):
            props = dict(line.partition('=')[::2] for line in block.splitlines() if '=' in line)
            if props.get('Id'):
                out[props['Id']] = props
        return out

    def heavy_scope_units(self):
        if self.service:
            try:
                return [n for n in os.listdir(self.service.folder) if is_heavy_scope(n)]
            except FileNotFoundError:
                return []
            except OSError as e:
                raise Refused(f'cannot list delegated jobs: {e}')
        try:
            r = self.run_tool([self.systemctl_path(), '--user', 'list-units', '--all', '--plain', '--no-legend',
                               '--full', 'heavy-*.scope'])
        except (OSError, subprocess.SubprocessError) as e:
            raise Refused(f'cannot reach the systemd user manager ({e})')
        if r.returncode != 0:
            err = (r.stderr.strip() or f'exit {r.returncode}').splitlines()[-1]
            raise Refused(f'cannot reach the systemd user manager ({err})')
        return [line.split()[0] for line in r.stdout.splitlines() if line.split() and is_heavy_scope(line.split()[0])]

    def stop_unit(self, unit):
        try:
            r = self.run_tool([self.systemctl_path(), '--user', 'stop', '--', unit], timeout=self.stop_grace * 2 + 30)
            self.run_tool([self.systemctl_path(), '--user', 'reset-failed', '--', unit])
            return r.returncode == 0, (r.stderr.strip().splitlines() or [''])[-1]
        except (OSError, subprocess.SubprocessError) as e:
            return False, str(e)

    # ---------- docker ----------

    def docker_path(self):
        if self.docker is None and os.environ.get('HEAVY_DOCKER'):     # tests: a fake docker (also bin/heavy's)
            # only an absolute path, as bin/heavy: a relative one left in a shell would run ./<it> from any folder
            path = os.environ['HEAVY_DOCKER']
            self.docker = path if os.path.isabs(path) else ''
        if self.docker is not None:
            return self.docker if self.docker and os.access(self.docker, os.X_OK) else ''
        for folder in ('/usr/bin', '/bin', '/usr/local/bin'):
            path = os.path.join(folder, 'docker')
            if os.access(path, os.X_OK):
                return path
        return ''

    # ---------- stray pnpm stores ----------

    def top_mounts(self):
        """{mount point: type of its top (visible) filesystem}, or None when the mount list cannot be read. Stacked
        mounts resolve the same way as bin/heavy's fs_type(): the last mount at a mount point wins."""
        try:
            with open(self.mountinfo, encoding='utf-8', errors='surrogateescape') as f:
                lines = f.read().splitlines()
        except OSError as e:
            self.note(f'cannot read {self.mountinfo} ({e.strerror}): stray pnpm stores not looked for')
            return None
        top = {}
        for line in lines:
            left, sep, right = line.partition(' - ')
            parts, rest = left.split(), right.split()
            if sep and len(parts) >= 5 and rest:
                point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), parts[4])
                top[point] = rest[0]
        return top

    def memory_mounts(self):
        """The mount points whose top filesystem is tmpfs or ramfs, or None when the mount list cannot be read."""
        top = self.top_mounts()
        return None if top is None else sorted(p for p, kind in top.items() if kind in ('tmpfs', 'ramfs'))

    def unused_bytes(self, store):
        """Bytes on disk of the store's files that no checkout links (link count 1): what `pnpm store prune` frees."""
        try:
            versions = list(os.scandir(store))
        except OSError:
            return 0
        total = 0
        for version in versions:
            if not (version.name.startswith('v') and version.is_dir(follow_symlinks=False)):
                continue
            with contextlib.suppress(OSError):
                for bucket in os.scandir(os.path.join(version.path, 'files')):
                    with contextlib.suppress(OSError):
                        for f in os.scandir(bucket.path):
                            st = f.stat(follow_symlinks=False)
                            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                                total += st.st_blocks * 512
        return total

    def pnpm_path(self):
        """pnpm as the user's own shell finds it; a timer's PATH lacks the user's folders."""
        if self.pnpm:
            return self.pnpm if os.access(self.pnpm, os.X_OK) else ''
        home = os.path.expanduser('~')
        folders = [os.environ.get('PNPM_HOME', ''), os.path.join(home, '.local', 'bin'),
                   os.path.join(home, '.local', 'share', 'pnpm'), os.environ.get('PATH', '')]
        return shutil.which('pnpm', path=os.pathsep.join(f for f in folders if f)) or ''

    def _non_dumpable(self, entry):
        """True when Linux made a same-UID process's /proc/<pid> entry root-owned because the process is non-dumpable
        (PR_SET_DUMPABLE=0, e.g. ssh-agent, gpg-agent, sshd, (sd-pam)), False otherwise, or None if the path vanished."""
        try:
            st = os.lstat(entry)
        except FileNotFoundError:
            return None
        except OSError:
            return False
        return self.uid != 0 and st.st_uid == 0

    def uses(self, pid, folder):
        """Whether process pid has its folder, its root, an open file or a mapped file in `folder`: True, False,
        'non_dumpable' (same-UID non-dumpable process whose /proc entries are root-owned), or None when it cannot be
        read (then it counts as using it). A process that is gone uses nothing."""
        base = f'{self.proc}/{pid}'

        def inside(path):
            path = path[:-len(' (deleted)')] if path.endswith(' (deleted)') else path
            return path == folder or path.startswith(folder + '/')
        try:
            links = ['cwd', 'root'] + [f'fd/{n}' for n in os.listdir(f'{base}/fd')]
        except FileNotFoundError:
            links = ['cwd', 'root']
        except PermissionError:
            nd = self._non_dumpable(f'{base}/fd')
            if nd is None:
                links = ['cwd', 'root']
            else:
                return 'non_dumpable' if nd else None
        except OSError:
            return None
        for link in links:
            try:
                if inside(os.readlink(f'{base}/{link}')):
                    return True
            except FileNotFoundError:
                continue
            except PermissionError:
                nd = self._non_dumpable(f'{base}/{link}')
                if nd is None:
                    continue
                return 'non_dumpable' if nd else None
            except OSError:
                return None
        try:
            with open(f'{base}/maps', encoding='utf-8', errors='surrogateescape') as f:
                if any(inside(line.split(None, 5)[5].rstrip('\n')) for line in f if len(line.split(None, 5)) == 6):
                    return True
        except FileNotFoundError:
            pass
        except PermissionError:
            nd = self._non_dumpable(f'{base}/maps')
            if nd is not None:
                return 'non_dumpable' if nd else None
        except OSError:
            return None
        return False

    def store_users(self, procs, store, mount):
        """Why the store at `store` (on the memory filesystem at `mount`) is in use, or '' when nothing uses it: one
        of this user's processes has a file or folder in it (as lsof would show), or runs pnpm in a folder on that
        filesystem or names it on its command line (pnpm opens its store files one at a time, so between two it
        holds none). Another user cannot write in this user's store, so only this user's processes count."""
        prefix = mount.rstrip('/') + '/'

        def on_mount(value):
            return value == mount or value.startswith(prefix)

        def arg_on_mount(a):
            if on_mount(a):
                return True
            if '=' in a and on_mount(a.partition('=')[2]):
                return True
            return a.startswith('-C') and on_mount(a[2:])

        for p in procs.values():
            # The user's own systemd manager can hold a capability the sweep lacks (CAP_WAKE_ALARM), so its /proc
            # entries cannot be read; it never runs pnpm or opens a store file.
            if p.comm == 'systemd' and p.cgroup.endswith(f'/user@{self.uid}.service/init.scope'):
                continue
            pnpm = p.comm in ('pnpm', 'vp') or any(program(a).startswith('pnpm') for a in p.argv or [])
            used = self.uses(p.pid, store)
            if used is True:
                return f'pid {p.pid} {p.comm} has a file in it'
            if used is None or (used == 'non_dumpable' and pnpm):
                return f'pid {p.pid} {p.comm} could not be read'
            if used == 'non_dumpable' or not pnpm:
                continue
            try:
                cwd = os.readlink(f'{self.proc}/{p.pid}/cwd')
            except FileNotFoundError:
                cwd = ''
            except OSError:
                return f'pid {p.pid} {p.comm} runs pnpm in a folder that could not be read'
            if on_mount(cwd) or any(arg_on_mount(a) for a in p.argv or []):
                return f'pid {p.pid} {p.comm} runs pnpm on {mount}'
        return ''

    def stray_stores(self, procs, cfg):
        """Plan items for pnpm stores at the root of a filesystem. In memory (/dev/shm/.pnpm-store: an install in a
        worktree there, which removing the worktree leaves behind; bin/heavy points pnpm elsewhere): removed. On a
        local disk, with at least storePruneMiB no checkout links: pruned. Either only when nothing uses it, else
        reported; another user's, or a link, is left alone."""
        items = []
        for mount in self.memory_mounts() or []:
            store = os.path.join(mount, STORE_NAME)
            try:
                st = os.lstat(store)
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != self.uid:
                continue
            busy = self.store_users(procs, store, mount)
            items.append({'kind': 'store', 'action': 'report' if busy else 'remove', 'procs': [], 'path': store,
                          'age': max(0.0, self._now() - st.st_mtime), 'dev': st.st_dev, 'ino': st.st_ino,
                          'why': f'pnpm store in memory; in use: {busy}' if busy else
                          'pnpm store in memory that no process uses'})
        # On disk the store is what makes checkouts there cheap, so it is pruned (files no checkout links), never
        # removed. Each mount point is its own: pnpm cannot hard-link across two mounts of one filesystem.
        seen, floor = set(), cfg['storePruneMiB'] * (1 << 20)
        for mount, kind in sorted((self.top_mounts() or {}).items()):
            store = os.path.join(mount, STORE_NAME)
            try:
                st = os.lstat(store) if kind in DISK_FS else None
            except OSError:
                continue
            if (not st or not stat.S_ISDIR(st.st_mode) or st.st_uid != self.uid
                    or (st.st_dev, st.st_ino) in seen):
                continue
            seen.add((st.st_dev, st.st_ino))
            unused = self.unused_bytes(store)
            if unused < max(floor, 1):
                continue
            busy = self.store_users(self.scan(), store, mount)
            what = f'pnpm store with {unused / (1 << 20):.0f} MiB that no checkout links'
            items.append({'kind': 'store', 'action': 'report' if busy else 'prune', 'procs': [], 'path': store,
                          'mount': mount, 'unused': unused, 'age': max(0.0, self._now() - st.st_mtime),
                          'dev': st.st_dev, 'ino': st.st_ino,
                          'why': f'{what}; in use: {busy}' if busy else f'{what}; no process uses it'})
        return items

    def prune_store(self, item):
        """'pruned, N MiB freed', 'in use now: ...' or 'not pruned: ...'. Looks again first, as remove_store does;
        an install that starts during the prune may miss a file it was about to link, and its rerun fetches it."""
        path = item['path']
        try:
            now = os.lstat(path)
        except OSError as e:
            return f'not pruned: {e.strerror}'
        if ((now.st_dev, now.st_ino) != (item['dev'], item['ino']) or not stat.S_ISDIR(now.st_mode)
                or now.st_uid != self.uid):
            return 'not pruned: it changed since the plan'
        busy = self.store_users(self.scan(), path, item['mount'])
        if busy:
            return f'in use now: {busy}'
        pnpm = self.pnpm_path()
        if not pnpm:
            return 'not pruned: no pnpm found (PNPM_HOME, ~/.local/bin, ~/.local/share/pnpm, PATH)'
        env = dict(os.environ, COREPACK_ENABLE_DOWNLOAD_PROMPT='0')
        try:
            # pnpm prunes only the store version it uses (<store>/v11); an older one in the same folder stays.
            where = subprocess.run([pnpm, 'store', 'path', '--store-dir', path], cwd='/', env=env, timeout=60,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True)
            version = where.stdout.strip().splitlines()[-1] if where.returncode == 0 and where.stdout.strip() else ''
            if os.path.dirname(version) != path or not os.path.isdir(version):
                return f'not pruned: pnpm uses {version or "no store"} there ({clip(where.stderr.strip())})'
            before = os.statvfs(path)
            done = subprocess.run([pnpm, 'store', 'prune', '--store-dir', path], cwd='/', env=env,
                                  timeout=PRUNE_TIMEOUT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f'not pruned: {clip(str(e))}'
        if done.returncode != 0:
            return f'not pruned: pnpm store prune exit {done.returncode} ({clip(done.stderr.strip())})'
        try:
            after = os.statvfs(path)
        except OSError:
            return 'pruned'
        freed = max(0, after.f_bavail - before.f_bavail) * after.f_frsize
        return f'pruned, {freed / (1 << 20):.0f} MiB freed'

    def remove_store(self, item):
        """'removed', 'already gone', 'in use now: ...' or 'not removed: ...'. Looks again first: the same folder,
        still this user's, and still nothing using it (a pnpm may have started since the plan)."""
        path = item['path']
        try:
            now = os.lstat(path)
        except FileNotFoundError:
            return 'already gone'
        except OSError as e:
            return f'not removed: {e.strerror}'
        if ((now.st_dev, now.st_ino) != (item['dev'], item['ino']) or not stat.S_ISDIR(now.st_mode)
                or now.st_uid != self.uid):
            return 'not removed: it changed since the plan'
        busy = self.store_users(self.scan(), path, os.path.dirname(path))
        if busy:
            return f'in use now: {busy}'
        errors = []

        def failed(_f, p, e):
            errors.append(f'{p}: {e if isinstance(e, BaseException) else e[1]}')
        shutil.rmtree(path, **({'onexc': failed} if sys.version_info >= (3, 12) else {'onerror': failed}))
        if errors and os.path.lexists(path):
            return f'not removed: {errors[0]}'
        return 'removed'

    def containers(self):
        """Inspected containers: labelled ones (any state) and running ones. None (with a note) when Docker is not
        there or does not answer."""
        docker = self.docker_path()
        if not docker:
            self.note('docker: not installed; containers not checked')
            return None
        try:
            labelled = self.run_tool([docker, 'ps', '-a', '-q', '--no-trunc', '--filter', f'label={LABEL}'])
            running = self.run_tool([docker, 'ps', '-q', '--no-trunc'])
        except (OSError, subprocess.SubprocessError) as e:
            self.note(f'docker: {e}; containers not checked')
            return None
        for r in (labelled, running):
            if r.returncode != 0:
                err = (r.stderr.strip() or f'exit {r.returncode}').splitlines()[-1]
                self.note(f'docker: {err}; containers not checked')
                return None
        ids = sorted(set(labelled.stdout.split()) | set(running.stdout.split()))
        if not ids:
            return []
        try:
            r = self.run_tool([docker, 'inspect', '--type', 'container', *ids])
            data = json.loads(r.stdout or '[]')   # a container gone since `ps` is left out (exit 1, the rest printed)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            self.note(f'docker inspect: {e}; containers not checked')
            return None
        return data if isinstance(data, list) else []

    def remove_container(self, cid):
        try:
            r = self.run_tool([self.docker_path(), 'rm', '-f', '-v', '--', cid], timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            return f'not removed ({e})'
        if r.returncode == 0:
            return 'removed'
        err = (r.stderr.strip() or f'exit {r.returncode}').splitlines()[-1]
        return 'already gone' if 'No such container' in err else f'not removed ({err})'

    # ---------- report ----------

    def note(self, text):
        self.notes.append(text)

    def log(self, text):
        if self.log_file is None:
            return
        stamp = datetime.datetime.fromtimestamp(self._now(), datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        with contextlib.suppress(OSError):
            self.log_file.write(f'{stamp} {text}\n')
            self.log_file.flush()

    # ---------- the sweep ----------

    def find(self, cfg):
        """Everything the sweep would act on: (procs, plan). plan is a list of dicts with 'kind' (process, scope,
        empty-scope, store, container), 'action' (stop, report, remove) and the reason."""
        listed_at = self._now()
        listed = self.heavy_scope_units()
        procs = self.sample()
        if self.service:
            # T3, its agents and the guards share a subgroup. None is a job or a stray process to stop.
            procs = {pid: p for pid, p in procs.items()
                     if is_heavy_scope(p.unit) and p.cgroup == self.service.group + '/' + p.unit}
        manager = next((p.pid for p in procs.values() if p.comm == 'systemd'
                        and p.cgroup.endswith(f'/user@{self.uid}.service/init.scope')), None)
        orphan_parents = {1} | ({manager} if manager else set())

        mine = set()                        # this sweep and the processes that started it
        pid = self.pid
        while pid in procs and pid not in mine:
            mine.add(pid)
            pid = procs[pid].ppid
        mine.add(self.pid)

        members = {}
        for p in procs.values():
            if is_heavy_scope(p.unit):
                members.setdefault(p.unit, []).append(p)
        self.known_scopes = (listed_at, set(listed) | set(members))     # for prune_notes
        info = self.units({p.unit for p in procs.values() if p.ppid in orphan_parents and not is_heavy_scope(p.unit)})

        children = {}
        for p in procs.values():
            children.setdefault(p.ppid, []).append(p)

        def tree(p):
            """p and what it started in its own unit. A process in another unit, a session leader or multiplexer, a
            heavy of a live scope, the sweep and what started it are left alone, with everything below them."""
            out, left, todo = [], [], [p]
            while todo:
                q = todo.pop()
                if q.pid in mine or q in out or q in left:
                    continue
                if q is not p and (q.unit != p.unit or is_session(q) or q.pid in heavies):
                    left.append(q)
                    continue
                out.append(q)
                todo += children.get(q.pid, [])
            return out, left

        plan, live_scopes, kept_scopes = [], set(), set()
        for unit, ps in sorted(members.items()):
            pids = {p.pid for p in ps}
            if any(p.ppid not in orphan_parents and p.ppid not in pids for p in ps) or pids & mine:
                live_scopes.add(unit)
            elif is_kept_scope(unit):
                kept_scopes.add(unit)
            elif any(is_session(p) for p in ps):
                plan.append({'kind': 'scope', 'action': 'report', 'unit': unit, 'procs': ps,
                             'why': 'its heavy is gone, but it holds a session or multiplexer'})
            elif max(p.age for p in ps) >= cfg['minAgeSeconds']:
                plan.append({'kind': 'scope', 'action': 'stop', 'unit': unit, 'procs': ps,
                             'why': 'its heavy is gone'})
            else:
                live_scopes.add(unit)       # young: its heavy may be stopping it right now; next sweep
        # a heavy whose command runs in a live scope (heavy itself detached with nohup or setsid included)
        heavies = set()
        for unit in live_scopes:
            pids = {q.pid for q in members[unit]}
            heavies |= {q.ppid for q in members[unit] if q.ppid not in pids and q.ppid not in orphan_parents}
        for unit in listed:
            if unit in members or is_kept_scope(unit):
                continue
            if unit in self.foreign_units:
                plan.append({'kind': 'empty-scope', 'action': 'report', 'unit': unit, 'procs': [],
                             'why': "holds only another user's processes"})
            else:
                plan.append({'kind': 'empty-scope', 'action': 'stop', 'unit': unit, 'procs': [],
                             'why': 'no process left in it'})

        for p in sorted(procs.values(), key=lambda q: q.pid):
            if p.pid in mine or p.pid in (1, manager) or p.ppid not in orphan_parents:
                continue
            if is_session(p) or p.pid in heavies:
                continue                     # a session leader or multiplexer, or the heavy of a live scope
            if p.unit in live_scopes or (is_heavy_scope(p.unit) and p.unit not in kept_scopes):
                continue                     # a live heavy scope, or a dead one stopped as a whole above
            if p.unit.startswith(GUARD_PREFIX) and p.unit.endswith('.scope'):
                continue                     # a heavy's guard (#2624): it ends with its heavy, after its clean-up
            if any(fnmatch.fnmatchcase(p.unit, g) for g in cfg['knownUnits']):
                continue
            u = info.get(p.unit, {})
            if str(p.pid) in (u.get('MainPID'), u.get('ControlPID')):
                continue                     # the unit's own process (a service's daemon)
            if p.age < cfg['minAgeSeconds'] or any(re.search(r, p.cmdline) for r in cfg['ignorePatterns']):
                continue
            busy, long_lived = p.cpu >= cfg['busyCpuPercent'], p.age >= cfg['longLivedSeconds']
            if not (busy or long_lived):
                continue
            why = ' and '.join(w for w, on in (('busy', busy), ('long-lived', long_lived)) if on)
            try:
                own = ' '.join(own_command(p.argv or []))
                test = next((r for r in cfg['testPatterns'] if re.search(r, own)), None)
            except Unreadable as e:
                test, why = None, f'{why}; not read: {e}'
            ps, left = tree(p)
            if left:
                why += f'; {len(left)} it started left alone (another unit, a session or a live heavy)'
            if p.unit in kept_scopes:
                plan.append({'kind': 'process', 'action': 'report', 'procs': ps,
                             'why': f'{why}; kept on purpose (HEAVY_KEEP=1 in {p.unit})'})
            elif test:
                plan.append({'kind': 'process', 'action': 'stop', 'procs': ps,
                             'why': f'{why}; test-shaped ({test!r})'})
            else:
                plan.append({'kind': 'process', 'action': 'report', 'procs': ps,
                             'why': f'{why}; not test-shaped'})

        plan += self.stray_stores(procs, cfg)
        stopping = {item['unit'] for item in plan if item['kind'] == 'scope' and item['action'] == 'stop'}
        for c in self.containers() or []:
            item = self.judge_container(c, cfg, procs, members, stopping)
            if item:
                plan.append(item)
        return procs, plan

    def judge_container(self, c, cfg, procs, members, stopping):
        try:
            full = c['Id']
            if not re.fullmatch(r'[0-9a-f]{64}', full):
                return None
            cid = full[:12]
            name = (c.get('Name') or '').lstrip('/')
            labels = (c.get('Config') or {}).get('Labels') or {}
            image = (c.get('Config') or {}).get('Image') or '?'
            running = bool((c.get('State') or {}).get('Running'))
        except (KeyError, TypeError, AttributeError):
            return None
        if any(fnmatch.fnmatchcase(name, g) for g in cfg['knownContainers']):
            return None
        created = parse_created(c.get('Created'))
        age = self._now() - created if created is not None else 0
        base = {'kind': 'container', 'id': cid, 'full_id': full, 'name': clip(name), 'image': clip(image), 'age': age,
                'running': running, 'procs': [], 'owner': clip(labels[LABEL]) if LABEL in labels else 'no label'}
        if LABEL not in labels:
            if running and age >= cfg['minAgeSeconds']:
                return dict(base, action='report', why='no owner label')
            return None
        owner = parse_owner(labels[LABEL])
        if owner is None:
            return dict(base, action='report', why=f'bad owner label {clip(labels[LABEL])!r}') if running else None
        if owner['uid'] != self.uid:
            return None                      # another user's: their sweep decides
        if 'scope' in owner:
            gone = owner['scope'] not in members or owner['scope'] in stopping
            what = f'owner {owner["scope"]}'
            if gone and is_kept_scope(owner['scope']):
                # HEAVY_KEEP=1 heavy ./db-up.sh: the script labels its container and exits, systemd drops the scope
                if age < cfg['minAgeSeconds']:
                    return None
                return dict(base, action='report', why=f'{what} was kept on purpose (HEAVY_KEEP=1); '
                                                       f'remove it by hand when done')
        else:
            p = procs.get(owner['pid'])
            gone = p is None or p.start != owner['start']
            what = f'owner pid {owner["pid"]}'
        if not gone or age < cfg['minAgeSeconds']:
            return None
        return dict(base, action='remove', why=f'{what} is gone')

    def run(self, cfg, act):
        procs, plan = self.find(cfg)
        counts = {'stopped': 0, 'reported': 0, 'removed': 0, 'stores': 0, 'pruned': 0, 'problems': 0}
        lines = []
        for item in plan:
            ps = item['procs']
            if item['kind'] in ('scope', 'empty-scope'):
                head = (f'{item["unit"]}' + (f' ({duration(max(p.age for p in ps))} old)' if ps else '')
                        + f': {item["why"]}' + (f'; {len(ps)} processes' if ps else ''))
                if item['action'] == 'report':
                    counts['reported'] += 1
                    lines.append(f'report only: {head}')
                    self.log(f'report-only {head}')
                    continue
                if not act:
                    lines.append(f'would stop {head}')
                    self.log(f'would-stop {head}')
                    continue
                self.log(f'stopping {head}')
                for p in ps:
                    self.log(f'  in it: {p.text()}')
                # In a delegated unit the pidfd stop below is the primary stop. Never signal a newly occupied
                # group the scan found empty: rmdir alone is safe even if a command has just joined it.
                err = '' if self.service else self.stop_unit(item['unit'])[1]
                left = [p for p in ps if self.alive(p)]
                if left:
                    _, _, left = self.stop_procs(left)
                if self.service:
                    self.service.remove(item['unit'])
                if left:
                    counts['problems'] += 1
                    lines.append(f'NOT stopped {head}: {len(left)} still running ({err})')
                else:
                    counts['stopped'] += len(ps) if ps else 0
                    lines.append(f'stopped {head}')
                self.log(f'result {item["unit"]}: ' + (f'{len(left)} still running' if left else 'stopped'))
            elif item['kind'] == 'process':
                top = ps[0]
                more = f' (+{len(ps) - 1} it started)' if len(ps) > 1 else ''
                head = f'{top.text()}{more}; {item["why"]}'
                if item['action'] == 'report' or not act:
                    verb = 'would stop' if item['action'] == 'stop' else 'report only'
                    counts['reported'] += item['action'] == 'report'
                    lines.append(f'{verb}: {head}')
                    self.log(f'{verb.replace(" ", "-")} {head}')
                    continue
                self.log(f'stopping {head}')
                stopped, reused, left = self.stop_procs(ps)
                counts['stopped'] += len(stopped)
                text = f'stopped: {head}'
                if reused:
                    text += f'; {len(reused)} pids now belong to another process, left alone'
                if left:
                    counts['problems'] += 1
                    text += f'; {len(left)} still running: {", ".join(str(p.pid) for p in left)}'
                lines.append(text)
                self.log(f'result pid {top.pid}: {len(stopped)} stopped, {len(reused)} reused, {len(left)} left')
            elif item['kind'] == 'store':
                head = f'{item["path"]} ({duration(item["age"])} since it last changed); {item["why"]}'
                if item['action'] == 'report' or not act:
                    verb = f'would {item["action"]}' if item['action'] != 'report' else 'report only'
                    counts['reported'] += item['action'] == 'report'
                    lines.append(f'{verb}: {head}')
                    self.log(f'{verb.replace(" ", "-")} {head}')
                    continue
                self.log(f'{"pruning" if item["action"] == "prune" else "removing"} {head}')
                result = self.prune_store(item) if item['action'] == 'prune' else self.remove_store(item)
                counts['stores'] += result == 'removed'
                counts['pruned'] += result.startswith('pruned')
                counts['problems'] += result.startswith(('not removed', 'not pruned'))
                lines.append(f'{result}: {head}')
                self.log(f'result store {item["path"]}: {result}')
            else:
                head = (f'container {item["id"]} {item["name"]} ({item["image"]}, {duration(item["age"])} old, '
                        f'{"running" if item["running"] else "not running"}); {item["why"]}')
                if item['action'] == 'report' or not act:
                    verb = 'would remove' if item['action'] == 'remove' else 'report only'
                    counts['reported'] += item['action'] == 'report'
                    lines.append(f'{verb}: {head}')
                    self.log(f'{verb.replace(" ", "-")} {head}')
                    continue
                self.log(f'removing {head}')
                result = self.remove_container(item['full_id'])
                if result in ('removed', 'already gone'):
                    counts['removed'] += result == 'removed'
                else:
                    counts['problems'] += 1
                lines.append(f'{result}: {head}')
                self.log(f'result container {item["id"]}: {result}')
        if act:
            pruned = self.prune_notes(cfg)
            if pruned:
                self.log(f'removed {pruned} old notes of docker-label for scopes that are gone')
        return plan, counts, lines

    def note_folders(self):
        if self.note_dirs is not None:
            return self.note_dirs
        return tuple(os.path.join(b, 'heavy', 'labelled') for b in note_bases() if b)

    def prune_notes(self, cfg):
        """Remove the notes `heavy docker-label` left for scopes that are gone: heavy and its guard both killed with
        -9, or a kept scope that ended. In /run/user they go at logout; in ~/.local/state they would stay for good.
        Only an empty file named like a heavy scope that systemd did not list (and that held no process) when this
        sweep began, and that was already minAgeSeconds old then: a live run's scope is listed, and a scope
        started since is newer than its note could be old. A note heavy has not read yet (its scope ended a moment
        before this sweep began) costs at most a container that this sweep or the next removes instead of heavy.
        Only in a folder heavy would use (bin/heavy own_folder): labelled/, heavy/ and the base each a real folder
        (no symlink) of this user's that no one else can write, and for the second (state) folder the base's parent
        too (parent_ok). Returns how many were removed."""
        listed_at, known = getattr(self, 'known_scopes', (None, None))
        if known is None:
            return 0
        before = listed_at - cfg['minAgeSeconds']
        removed = 0
        for i, folder in enumerate(self.note_folders()):
            if i == 1 and not parent_ok(os.path.dirname(os.path.dirname(folder))):
                if os.path.lexists(folder):         # #945: said, never dropped silently (a ~/.local of mode 775)
                    parent = os.path.dirname(os.path.dirname(os.path.dirname(folder)))
                    try:
                        st = os.lstat(parent)
                        fix = ('chmod go-w' if st.st_uid == self.uid else 'sudo chown "$USER:"') \
                            if stat.S_ISDIR(st.st_mode) else 'replace with a real folder:'
                    except OSError:
                        fix = 'make the folder'
                    self.note(f'old docker-label notes in {folder} are left: {parent} must be a real folder of this '
                              f'user\'s that no one else can write (`{fix} {parent}`)')
                continue
            try:
                # the folder, heavy/ and the base: each a real folder of this user's only it can write (own_folder)
                if any(not stat.S_ISDIR(st.st_mode) or st.st_uid != self.uid or st.st_mode & 0o022
                       for st in map(os.lstat, (folder, os.path.dirname(folder),
                                                os.path.dirname(os.path.dirname(folder))))):
                    continue
                names = os.listdir(folder)
            except OSError:
                continue
            for filename in names:
                name = filename[:-4] if filename.endswith('.pid') else filename
                if not is_heavy_scope(name) or name in known:
                    continue
                path = os.path.join(folder, filename)
                with contextlib.suppress(OSError):
                    st = os.lstat(path)
                    if stat.S_ISREG(st.st_mode) and st.st_size == 0 and st.st_mtime < before:
                        os.unlink(path)
                        removed += 1
        return removed


def leftovers_json(plan):
    """Section 3 of the free/v1 contract: [{"comm", "count", "cpuPercent"}], busiest first."""
    groups = {}
    for item in plan:
        if item['kind'] not in ('process', 'scope'):
            continue
        for p in item['procs']:
            g = groups.setdefault(p.comm, {'comm': p.comm, 'count': 0, 'cpuPercent': 0.0})
            g['count'] += 1
            g['cpuPercent'] += p.cpu
    out = sorted(groups.values(), key=lambda g: (-g['cpuPercent'], -g['count'], g['comm']))
    for g in out:
        g['cpuPercent'] = round(g['cpuPercent'])
    return out


def write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def sweep_main(argv, sweep=None, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    if argv[:1] in (['-h'], ['--help']):
        print(__doc__.split('\n\n')[1], file=out)
        return 0
    if any(a not in ('--dry-run', '--json') for a in argv):
        print('usage: heavy sweep [--dry-run] [--json]', file=err)
        return 2
    as_json, dry = '--json' in argv, '--dry-run' in argv
    s = sweep or Sweep()
    try:
        cfg = s.settings()
    except MachineFileError as e:
        return refuse(f'{e}; nothing checked or stopped', as_json, out, err)
    stamp = datetime.datetime.fromtimestamp(s._now(), datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    if as_json:
        try:
            _, plan = s.find(cfg)
        except Refused as e:
            return refuse(f'{e}; nothing checked', True, out, err)
        print(json.dumps({'v': 1, 'at': stamp, 'leftovers': leftovers_json(plan),
                          'stop': [item_json(i) for i in plan if i['action'] in ('stop', 'remove', 'prune')],
                          'report': [item_json(i) for i in plan if i['action'] == 'report'],
                          'notes': s.notes}, sort_keys=True), file=out)
        return 0

    act = cfg['stop'] and not dry
    folder = cfg['report']
    try:
        private_folders(folder)
        problem = folder_problem(folder, s.uid)
        if problem:
            return refuse(f'the report folder {folder} {problem}; nothing checked or stopped', False, out, err)
        lock = open(os.path.join(folder, 'sweep.lock'), 'a+', encoding='utf-8')
    except OSError as e:
        return refuse(f'cannot use the report folder {folder} ({e.strerror}); nothing checked or stopped',
                      False, out, err)
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('heavy sweep: another sweep is running; this one did nothing', file=out)
            return 0
        log_path = os.path.join(folder, 'sweep.log')
        with contextlib.suppress(OSError):
            if os.path.getsize(log_path) > LOG_MAX:
                os.replace(log_path, log_path + '.1')
        try:
            s.log_file = open(log_path, 'a', encoding='utf-8')
        except OSError as e:
            return refuse(f'cannot write {log_path} ({e.strerror}); nothing checked or stopped', False, out, err)
        with s.log_file:
            mode = 'stop' if act else ('dry run (--dry-run)' if dry else f'dry run (heavy.sweep.stop is off in '
                                                                         f'{cfg["path"]})')
            s.log(f'sweep start: {mode}')
            try:
                plan, counts, lines = s.run(cfg, act)
            except Refused as e:
                s.log(f'refused: {e}')
                return refuse(f'{e}; nothing stopped', False, out, err)
            would = sum(1 for i in plan if i['action'] in ('stop', 'remove', 'prune')) if not act else 0
            summary = (f'heavy sweep {stamp}, {mode}: '
                       + (f'{would} to stop or remove, ' if not act else
                          f'{counts["stopped"]} processes stopped, {counts["removed"]} containers removed, '
                          + (f'{counts["stores"]} pnpm stores removed, ' if counts['stores'] else '')
                          + (f'{counts["pruned"]} pnpm stores pruned, ' if counts['pruned'] else ''))
                       + f'{counts["reported"]} reported' + (f', {counts["problems"]} problems'
                                                              if counts['problems'] else ''))
            report = '\n'.join([summary] + [f'  {line}' for line in lines] + [f'  note: {n}' for n in s.notes]) + '\n'
            s.log(f'sweep end: {summary}')
        with contextlib.suppress(OSError):
            write_atomic(os.path.join(folder, 'last-report.txt'), report)
        out.write(report)
        return 1 if counts['problems'] else 0


def folder_problem(folder, uid):
    """Why the report folder must not be used (it holds the log, the report and the lock), or None."""
    st = os.lstat(folder)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return 'is not a folder (a link or a file)'
    if st.st_uid != uid:
        return f'is owned by uid {st.st_uid}, not {uid}'
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return f'is writable by group or others (mode {stat.S_IMODE(st.st_mode):o})'
    return None


def item_owner(item):
    """Who left it: the unit a process runs in, the heavy scope itself, or a container's owner label."""
    if item['kind'] in ('scope', 'empty-scope'):
        return item['unit']
    if item['kind'] == 'container':
        return item.get('owner') or 'no label'
    if item['kind'] == 'store':
        return 'pnpm'
    return item['procs'][0].unit or '?'


def item_age(item):
    """Seconds: the oldest process in it, or the container's age; None for an empty scope (nothing to date it by)."""
    if item['kind'] in ('container', 'store'):
        return item['age']
    return max(p.age for p in item['procs']) if item['procs'] else None


def item_json(item):
    out = {'kind': item['kind'], 'action': item['action'], 'why': item['why'], 'owner': item_owner(item)}
    age = item_age(item)
    out['ageSeconds'] = None if age is None else round(age)
    if item['kind'] in ('scope', 'empty-scope'):
        out['unit'] = item['unit']
    if item['kind'] == 'container':
        out.update(id=item['id'], name=item['name'])
    if item['kind'] == 'store':
        out['path'] = item['path']
        if 'unused' in item:
            out['unusedBytes'] = item['unused']
    if item['procs']:
        out['pids'] = [p.pid for p in item['procs']]
        out['comm'] = item['procs'][0].comm
    return out


def refuse(text, as_json, out, err, verb='sweep'):
    if as_json:
        print(json.dumps({'v': 1, 'error': text}), file=out)
    print(f'heavy {verb}: {text}', file=err)
    return 1


def parse_age(text):
    """Seconds from 90, 90s, 30m, 2h or 1d; None when it is not one of those."""
    m = re.fullmatch(r'(\d{1,9})([smhd]?)', text or '')
    return None if not m else int(m.group(1)) * {'': 1, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[m.group(2)]


def leftovers_main(argv, sweep=None, out=None, err=None):
    """heavy leftovers: name what is left behind, older than a limit, with its owner and age. Stops nothing, writes
    nothing (no log, no report, no lock), so a capacity check or a person can run it any time, as often as wanted."""
    out, err = out or sys.stdout, err or sys.stderr
    usage = 'usage: heavy leftovers [--older-than AGE] [--json]   (AGE: seconds, or 30m, 2h, 1d)'
    as_json, limit, args = False, None, list(argv)
    while args:
        a = args.pop(0)
        if a in ('-h', '--help'):
            print(usage, file=out)
            return 0
        if a == '--json':
            as_json = True
        elif a == '--older-than' and args and parse_age(args[0]) is not None:
            limit = parse_age(args.pop(0))
        elif a.startswith('--older-than=') and parse_age(a.partition('=')[2]) is not None:
            limit = parse_age(a.partition('=')[2])
        else:
            print(usage, file=err)
            return 2
    s = sweep or Sweep()
    try:
        cfg = s.settings(optional=True)
    except MachineFileError as e:
        return refuse(f'{e}; nothing checked', as_json, out, err, 'leftovers')
    limit = cfg['minAgeSeconds'] if limit is None else limit
    # one limit for everything: a leftover older than it is named whether it is busy or idle
    cfg = dict(cfg, minAgeSeconds=limit, longLivedSeconds=limit)
    stamp = datetime.datetime.fromtimestamp(s._now(), datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    s.log_file = None
    try:
        plan, _counts, lines = s.run(cfg, act=False)
    except Refused as e:
        return refuse(f'{e}; nothing checked', as_json, out, err, 'leftovers')
    where = 'default rules (no heavy.sweep settings)' if cfg['defaults'] else f'rules from {cfg["path"]}'
    if as_json:
        print(json.dumps({'v': 1, 'at': stamp, 'olderThanSeconds': limit, 'defaults': cfg['defaults'],
                          'items': [item_json(i) for i in plan], 'notes': s.notes}, sort_keys=True), file=out)
        return 0
    head = (f'heavy leftovers {stamp}: ' + (f'{len(plan)} older than {duration(limit)}' if plan
                                              else f'none older than {duration(limit)}')
            + f', look only, {where}')
    out.write('\n'.join([head] + [f'  {line}' for line in lines] + [f'  note: {n}' for n in s.notes]) + '\n')
    return 0


SHORT_LIVED = SHELLS | {'make', 'gmake', 'env', 'xargs', 'timeout', 'nohup', 'nice', 'setsid', 'stdbuf', 'time',
                        'sudo', 'su', 'npm', 'npx', 'yarn', 'pnpm'}


class LabelRefused(Exception):
    pass


def read_owner(pid, proc='/proc'):
    """(uid, start time, comm) of a process, from /proc."""
    with open(f'{proc}/{pid}/stat', encoding='utf-8', errors='replace') as f:
        stat_text = f.read()
    with open(f'{proc}/{pid}/status', encoding='utf-8', errors='replace') as f:
        uid = next(int(line.split()[1]) for line in f if line.startswith('Uid:'))
    comm = stat_text[stat_text.find('(') + 1:stat_text.rfind(')')]
    return uid, int(stat_text[stat_text.rfind(')') + 2:].split()[19]), comm


def owner_value(pid=None, proc='/proc'):
    """The fork-kit.heavy.owner label value for a container: the heavy scope this runs in (its own cgroup; HEAVY_SCOPE,
    which heavy gives its command, only when the cgroup cannot be read), or a process with its start time, so a
    reused pid never counts as the owner. A process that left heavy's scope (systemd-run --scope from inside the
    command) keeps HEAVY_SCOPE but is not in the scope: it gets the process owner, since heavy would otherwise
    remove its container when the scope ends, while the process goes on. The process is `pid` (--owner-pid), which
    must be the caller's own user's; without it, the caller's parent, refused when that is a shell or a script
    runner (make, env, npm, ...): those usually exit while the container is still in use (`docker run --label
    "$(heavy docker-label)"` in a setup script), and the sweep would then remove the container under the running
    test."""
    uid = os.getuid()
    if pid is None:
        try:
            with open(f'{proc}/self/cgroup', encoding='utf-8') as f:
                leaf = unit_of(''.join(line[3:].strip() for line in f if line.startswith('0::')))
        except OSError:
            leaf = ''
        if is_heavy_scope(leaf):
            return f'uid={uid},scope={leaf}'
        scope = os.environ.get('HEAVY_SCOPE', '')
        if not leaf and is_heavy_scope(scope) and re.fullmatch(r'[A-Za-z0-9_.:-]+', scope):
            return f'uid={uid},scope={scope}'
        pid = os.getppid()
        owner_uid, start, comm = read_owner(pid, proc)
        if comm in SHORT_LIVED:
            # nothing on stdout: `--label "$(heavy docker-label)"` is then an empty label, which docker run refuses,
            # so no container starts that nobody owns
            fix = 'run the test under heavy, or pass --owner-pid PID of the long-lived test process'
            if is_heavy_scope(scope):
                fix = (f'this process left heavy\'s scope {scope} (it runs in {leaf or "an unknown cgroup"}), so '
                       f'heavy would remove the container under it: pass --owner-pid PID of the long-lived process '
                       f'that uses the container')
            raise LabelRefused(f'the caller (pid {pid}, {comm}) is a shell or a script runner, which usually exits '
                               f'before the container is done, and the sweep would then remove it; {fix}')
    else:
        owner_uid, start, comm = read_owner(pid, proc)
    if owner_uid != uid:
        raise LabelRefused(f'pid {pid} belongs to uid {owner_uid}, not {uid}: the sweep sees only its own '
                           f"user's processes and would remove the container")
    return f'uid={uid},pid={pid},start={start}'


RUNTIME_ROOT = '/run/user'
STATE_ROOT = ''         # '' = ~/.local/state (bin/heavy STATE_ROOT)


def others_can_swap(path):
    """True when a folder above `path` (links resolved) is not root's or this user's, or a group or others can write it
    and it is not sticky: someone else could swap a part of the path after it was checked (#951; bin/heavy
    others_can_swap and lib/heavy_facts.py swappable, the same rule: tests/facts.test.py OneRule checks they agree)."""
    uid, at = os.geteuid(), path
    while at != '/':
        at = os.path.dirname(at)
        try:
            st = os.lstat(at)
        except OSError:
            return True
        if st.st_uid not in (0, uid) or (st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX):
            return True
    return False


def state_base():
    """<home>/.local/state for the second notes folder (bin/heavy state_base, the same rule), or '' for none: $HOME,
    else the password database's home; only an absolute folder this user owns, that no group or other user can write,
    not /, and in no folder someone else could swap it in (others_can_swap, #951)."""
    if STATE_ROOT:
        return STATE_ROOT
    homes = [os.environ.get('HOME') or '']
    with contextlib.suppress(KeyError):
        homes.append(pwd.getpwuid(os.getuid()).pw_dir)
    for home in homes:
        if not home or not os.path.isabs(home):
            continue
        home = os.path.realpath(home)   # resolved once: a HOME link swapped after this check changes nothing (#771)
        try:
            st = os.lstat(home)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022 and home != '/' \
                and not others_can_swap(home):
            return os.path.join(home, '.local', 'state')
    return ''


def note_bases():
    """The bases of the notes folders, as heavy reads them: <RUNTIME_ROOT>/<uid>, then state_base() ('' for none)."""
    return os.path.join(RUNTIME_ROOT, str(os.getuid())), state_base()


def parent_ok(base):
    """bin/heavy own_folder's rule for the state base's parent (~/.local): a real folder (no symlink) this user owns
    that no one else can write (#771). Not for the /run/user base, whose parent is root's."""
    try:
        st = os.lstat(os.path.dirname(base))
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022


def note_in(base, scope, state=False):
    """Note the scope in <base>/heavy/labelled (bin/heavy own_folder, the same rule): (folder, '') or ('', why not).
    heavy/ and heavy/labelled are made if missing (heavy has made its own already: one made here is never heavy's),
    but never base itself: unlike heavy, docker-label never makes ~/.local/state. state: base is the state base, so
    its parent must pass parent_ok too."""
    if not base:
        return '', 'no home folder this user owns'
    if state and not parent_ok(base):
        return '', f'{os.path.dirname(base)} is not a folder only this user can write'
    uid = os.getuid()
    folder = os.path.join(base, 'heavy', 'labelled')
    try:
        for d in (base, os.path.dirname(folder), folder):
            if d != base:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(d, 0o700)
            st = os.lstat(d)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or st.st_mode & 0o022:
                return '', f'{d} is not a folder only this user can write'
        os.close(os.open(os.path.join(folder, scope), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
    except OSError as e:
        return '', str(e)
    return folder, ''


def note_label(value, marks=None, pid_scope=None):
    """For a scope owner: note the scope where heavy reads it (bin/heavy marks_dirs), so heavy asks Docker for the
    scope's containers when it ends; a run that labelled none never asks. First <RUNTIME_ROOT>/<uid>/heavy/labelled;
    when that note cannot reach heavy (not written: /run/user full or not allowed; or written into another folder
    than heavy's, a sandbox's own /run/user, told by HEAVY_MARKS, device:inode of the folders heavy reads), then
    ~/.local/state/heavy/labelled. '' or why it could not (heavy then leaves the container to the leftover sweep).
    Without HEAVY_MARKS only the /run/user note is tried: a heavy with neither folder asks Docker after every run
    anyway, and an older heavy (before HEAVY_MARKS) reads only that folder, so it asks Docker only when that note was
    written; when it was not, the container is left to the leftover sweep."""
    scope = value.partition(',scope=')[2]
    if not scope:
        # A PID label wakes only the sampler. Never create the scope note that triggers removal.
        if not pid_scope or not re.fullmatch(r'heavy-[A-Za-z0-9_.-]+[.]scope', pid_scope):
            return ''
        scope = pid_scope + '.pid'
    marks = os.environ.get('HEAVY_MARKS') if marks is None else marks
    reads = set(filter(None, (marks or '').split(',')))
    whys = []
    for i, base in enumerate(note_bases()):
        folder, why = note_in(base, scope, state=i == 1)
        if folder and marks:
            try:
                st = os.stat(folder)
                if f'{st.st_dev}:{st.st_ino}' not in reads:
                    why = f'{folder} is not the folder heavy reads (another mount namespace?)'
            except OSError as e:
                why = str(e)
            if why:     # a note heavy never reads: none at all
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(folder, scope))
        if not why:
            return ''
        whys.append(why)
        if not marks:   # heavy asks Docker anyway: no second folder needed
            break
    return '; '.join(whys)


def label_main(argv, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    value_only, pid, args = False, None, list(argv)
    while args:
        a = args.pop(0)
        if a == '--value':
            value_only = True
        elif a in ('--owner-pid', '--pid') and args and args[0].isdigit():
            pid = int(args.pop(0))
        else:
            print('usage: heavy docker-label [--value] [--owner-pid PID]', file=err)
            return 2
    try:
        value = owner_value(pid)
    except LabelRefused as e:
        print(f'heavy docker-label: {e}', file=err)
        return 1
    except (OSError, ValueError, IndexError, StopIteration) as e:
        print(f'heavy docker-label: cannot read the owner process ({e})', file=err)
        return 1
    problem = note_label(value, pid_scope=os.environ.get('HEAVY_SCOPE') if pid is not None else None)
    if problem:
        print(f'heavy docker-label: cannot note the scope for heavy ({problem}); the leftover sweep removes the '
              f'container later', file=err)
    print(value if value_only else f'{LABEL}={value}', file=out)
    return 0


if __name__ == '__main__':
    # the timer runs this file from the installed version folder (systemd/heavy-sweep.service)
    verb, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ('', [])
    if verb == 'sweep':
        sys.exit(sweep_main(rest))
    if verb == 'leftovers':
        sys.exit(leftovers_main(rest))
    if verb == 'docker-label':
        sys.exit(label_main(rest))
    print('usage: heavy_sweep.py sweep [--dry-run|--json] | leftovers [--older-than AGE] [--json] | '
          'docker-label [--value] [--owner-pid PID]',
          file=sys.stderr)
    sys.exit(2)
