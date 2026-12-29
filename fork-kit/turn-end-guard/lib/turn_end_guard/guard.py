"""turn_end_guard.guard: decide whether a registered orchestrator thread may end its turn.

A stop is blocked while something open has no way to wake the thread again: a ledger line with no wake or with a
wake that can no longer fire, an open pull request of the project's author that no live wait, arm process or ledger
line covers, a wait of the thread that ended without sending its message, or work the final reply says is still
owed while nothing at all is live (once per block streak). Everything else stops as usual.

Fails open, loudly: an error of the guard itself, or a source it cannot read (gh, the wait list), allows the stop
and says so in a systemMessage, and a session is never blocked more than STREAK_LIMIT times in a row, so no session
is ever trapped by the guard. Only the thread's own top-level session is judged: a Claude Code session started from
inside it (a `claude -p` in one of its shells) inherits the thread id but is let through untouched.
"""
import datetime, fcntl, hashlib, json, os, pwd, re, subprocess, tempfile, time

from . import archive, owed

NAME = 'turn-end-guard'
CONFIG_VERSION = 1
LIVE_WAIT_STATES = frozenset({'waiting', 'delivering', 'firing'})    # firing: an adapter's delivering
QUIET_WAIT_STATES = frozenset({'delivered', 'cancelled'})   # a message went out, or the thread cancelled it
WAKE_KINDS = ('owner', 'agent', 'wait', 'bg', 'thread', 'watch')
# watch:#<n>: T3 watches that pull request of the project's repo (watch_pull_request), checked against its open list;
# watch:<owner>/<repo>#<n>: one outside that list (another repo or author), taken on trust
WATCH_REF = re.compile(r'^(?:([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100})#|#?)(\d+)$')
LOOP_LIMIT = 3              # blocks in a row for the same open items, then the stop goes through (escalated)
STREAK_LIMIT = 5            # blocks in a row whatever the reason, then the stop goes through (escalated)
LOOP_STALE = 3600           # a block streak older than this starts again at one (a new turn also does)
# An entry of this kit names its timeout, HOOK_SECONDS, in SECONDS_ENV: every check then gets the time a slow machine
# needs (#1891). Without it (a session from before that entry, whose timeout is 5 s) the old limits hold.
SECONDS_ENV, HOOK_SECONDS = 'TURN_END_GUARD_SECONDS', 60
ROOMY = os.environ.get(SECONDS_ENV) == str(HOOK_SECONDS)
HOOK_BUDGET = 50.0 if ROOMY else 4.0    # seconds for every wait of one run together, inside the entry's timeout;
                            # each limit below is also cut to what is left of it, so they never add up past it
GH_TIMEOUT = 15.0 if ROOMY else 1.2
WAIT_LIST_TIMEOUT = 15.0 if ROOMY else 1.0
LOCK_WAIT = 15.0 if ROOMY else 1.3      # longest wait for a state lock; then the stale cache (or no lock) and a warning
PR_CACHE_MIN = 30           # prCacheSeconds floor: one gh call per 30 s at most, whatever the config says
PR_CACHE_FALLBACK = 600     # a held cache lock: an earlier answer older than this is not used (PRs "not checked")
CLOCK_STEP = 5              # a cache answer dated this far in the future is used: the clock stepped back (NTP, a VM)
CONFIG_GONE_WAIT = 0.2      # a config missing for a moment (an editor's save) is read again before it counts as gone
BG_SCAN_BUDGET = 10.0 if ROOMY else 0.8  # longest /proc scan for bg: refs; past it the unchecked refs count as live (warned)
BG_CACHE_SECONDS = 10       # a /proc verdict on a bg: ref is reused this long by the next stops
TRANSCRIPT_BUDGET = 10.0 if ROOMY else 0.8  # longest read of the transcript for end notices; past it a ref not found is unknown
CLIP = 160                  # longest outside text (ledger item, wait spec) quoted in a reason
LEDGER_MAX = 256 << 10
CONFIG_MAX = 1 << 20
PROJECT_KEYS = {'repo', 'author', 'waitListCommand', 'armPattern', 'prCacheSeconds', 'silentEndHours',
                'ownerHeadings'}

OPEN_LINE = re.compile(r'^\s*[-*+]\s+\[ \]\s*(.*)$')
WAKE = re.compile(r'\|\s*wake:\s*([^|\s]*)', re.I)
PR_REF = re.compile(r'#(\d+)(?!\d)')
ISSUE_REF = re.compile(r'\b(?:fixes|part of)\s+#(\d+)(?!\d)', re.I)  # a pull request body's `## Issues` lines
REPO = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$')


class Paths:
    """Where the guard reads and writes; every root comes from the environment so tests need no real home."""

    def __init__(self, environ, proc='/proc'):
        home = environ.get('HOME') or os.path.expanduser('~')
        self.home = home
        config_home = environ.get('XDG_CONFIG_HOME') or os.path.join(home, '.config')
        state_home = environ.get('XDG_STATE_HOME') or os.path.join(home, '.local', 'state')
        self.config = os.path.join(config_home, NAME, 'config.json')
        self.state = os.path.join(state_home, NAME)
        self.proc = proc
        self.user_unit_dir = os.path.join(config_home, 'systemd', 'user')     # where `systemctl --user enable` links
        self.system_unit_dir = '/etc/systemd/user'                             # the installer's units, `--global`
        self.linger_dir = '/var/lib/systemd/linger'

    def ledger(self, thread):
        return os.path.join(self.state, safe(thread) + '.md')

    def loop(self, thread):
        return os.path.join(self.state, safe(thread) + '.loop.json')

    def stop_record(self, thread):
        return os.path.join(self.state, safe(thread) + '.stop.json')

    def watchdog(self):
        return os.path.join(self.state, 'watchdog.json')

    def watchdog_lock(self):
        return os.path.join(self.state, 'watchdog.lock')

    def lock(self):
        return os.path.join(self.state, 'state.lock')

    def registrations(self):
        return os.path.join(self.state, 'registrations.json')

    def bg_cache(self):
        return os.path.join(self.state, 'bg-cache.json')

    def escalations(self):
        return os.path.join(self.state, 'escalations.log')


def safe(thread):
    """The thread id as a file name: letters, digits and . _ - : kept, every other character an underscore."""
    return re.sub(r'[^A-Za-z0-9._:-]', '_', thread)[:200] or '_'


def expand(path, home):
    return home + path[1:] if path == '~' or path.startswith('~/') else path


def clip(text, n=CLIP):
    """Outside text as one short line for a reason: control characters made spaces, at most n characters."""
    text = ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', str(text)).split())
    return text if len(text) <= n else text[:n - 1] + '…'


_deadline = None             # set by decide(): the end of this run's HOOK_BUDGET (time.monotonic())


def budget(limit):
    """A wait of at most `limit` seconds, cut to what is left of the run's HOOK_BUDGET (never below 0)."""
    if _deadline is None:
        return limit
    return max(0.0, min(limit, _deadline - time.monotonic()))


class Locked:
    """flock on a state lock file, waiting at most LOCK_WAIT seconds (and the run's budget); .held says whether it
    was got. A lock is never left behind: flock ends with the process."""

    def __init__(self, path, wait=LOCK_WAIT):
        self.path, self.wait, self.fd, self.held = path, wait, None, False

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + budget(self.wait)
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return self
                time.sleep(0.02)

    def __exit__(self, *exc):
        os.close(self.fd)
        return False


# -- config ----------------------------------------------------------------------------------------------------------

def load_config(paths, thread):
    """(project settings or None, [warnings]). None with no warning: this thread is not registered (or there is no
    config at all), so the guard stays out of the way. A config that cannot be used warns only the threads it names,
    so a broken file never nags every other session of the user."""
    try:
        with open(paths.config, 'rb') as f:
            raw = f.read(CONFIG_MAX + 1)
    except FileNotFoundError:
        return None, []
    except OSError as e:
        return None, [f'cannot read {paths.config} ({e}): whether this thread is registered is unknown']
    named = json.dumps(thread).encode() in raw          # the id as a JSON string, not any substring of the file
    try:
        if len(raw) > CONFIG_MAX:
            raise ValueError('larger than 1 MiB')
        cfg = json.loads(raw.decode('utf-8'))
        if not isinstance(cfg, dict):
            raise ValueError('not a JSON object')
        if cfg.get('version') != CONFIG_VERSION:
            raise ValueError(f'"version" must be {CONFIG_VERSION}')
        threads = cfg.get('threads') or {}
        projects = cfg.get('projects') or {}
        if not isinstance(threads, dict) or not isinstance(projects, dict):
            raise ValueError('"threads" and "projects" must be objects')
    except (ValueError, UnicodeDecodeError) as e:
        return None, ([f'{paths.config} cannot be used ({e}): this thread\'s turn ends are NOT checked'] if named
                      else [])
    name = threads.get(thread)
    if name is None:
        return None, []
    project = projects.get(name) if isinstance(name, str) else None
    if not isinstance(project, dict):
        return None, [f'{paths.config} registers this thread for project {name!r}, which "projects" does not '
                      'define: this thread\'s turn ends are NOT checked']
    return check_project(name, project, paths.home)


def check_project(name, p, home):
    """The project adapter's settings, each bad one turned off with a warning (the rest still guard)."""
    warns, out = [], {'name': name, 'prCacheSeconds': 60, 'silentEndHours': 24}
    unknown = sorted(set(p) - PROJECT_KEYS)
    if unknown:
        warns.append(f'project {name!r}: unknown key(s) {", ".join(unknown)} ignored (a typo?)')
    repo, author = p.get('repo'), p.get('author')
    if repo is not None or author is not None:
        if isinstance(repo, str) and REPO.match(repo) and isinstance(author, str) and author.strip():
            out['repo'], out['author'] = repo, author.strip()
        else:
            warns.append(f'project {name!r}: "repo" (OWNER/NAME) and "author" must both be set: open pull requests '
                         'are NOT checked')
    cmd = p.get('waitListCommand')
    if cmd is not None:
        cmds = [cmd] if isinstance(cmd, list) and cmd and all(isinstance(a, str) for a in cmd) else cmd
        if isinstance(cmds, list) and cmds and all(isinstance(c, list) and c and all(isinstance(a, str) and a
                                                                                   for a in c) for c in cmds):
            out['waitListCommand'] = [[expand(a, home) for a in c] for c in cmds]
        else:
            warns.append(f'project {name!r}: "waitListCommand" must be a list of words, or a list of such '
                         'lists (one per wait source): waits are NOT checked')
    pat = p.get('armPattern')
    if pat is not None:
        try:
            if not isinstance(pat, str) or not pat:
                raise re.error('not a text')
            re.compile(pat.replace('{pr}', '1'))
            out['armPattern'] = pat
        except re.error as e:
            warns.append(f'project {name!r}: "armPattern" is no regular expression ({e}): arm processes are NOT '
                         'counted')
    heads = p.get('ownerHeadings')
    if heads is not None:
        if isinstance(heads, list) and all(isinstance(h, str) and h.strip() and len(h) <= 80 for h in heads):
            out['ownerHeadings'] = heads
        else:
            warns.append(f'project {name!r}: "ownerHeadings" must be a list of short texts: the default '
                         f'({", ".join(owed.OWNER_HEADINGS)}) used')
    for key, lo, hi in (('prCacheSeconds', PR_CACHE_MIN, 3600), ('silentEndHours', 0, 24 * 30)):
        v = p.get(key)
        if v is None:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:
            out[key] = v
        else:
            warns.append(f'project {name!r}: "{key}" must be a number from {lo} to {hi}: {out[key]} used')
    return out, warns


# -- the ledger ------------------------------------------------------------------------------------------------------

def read_ledger(path):
    """(text, [(line number, item, [wake])] of the open lines, too big). No ledger yet is an empty one. Lines that
    are not open checklist items are notes and never block. Only the first LEDGER_MAX bytes are read, up to the last
    whole line, and `too big` says the rest was not checked."""
    try:
        with open(path, 'rb') as f:
            raw = f.read(LEDGER_MAX + 1)
    except FileNotFoundError:
        return '', [], False
    too_big = len(raw) > LEDGER_MAX
    if too_big:
        raw = raw[:raw.rfind(b'\n', 0, LEDGER_MAX) + 1]     # never a line cut in half
    text = raw.decode('utf-8', errors='replace')
    items = []
    for n, line in enumerate(text.splitlines(), 1):
        m = OPEN_LINE.match(line)
        if m:
            body = m.group(1)
            items.append((n, body.split('|', 1)[0].strip() or '(no text)', WAKE.findall(body)))
    return text, items, too_big


# -- outside sources -------------------------------------------------------------------------------------------------

class Slow(str):
    """Why a command gave no answer, when it ran out of time (every other reason is a plain str)."""


def run_json(argv, timeout, *, wait_list=False):
    """(parsed JSON, None) or (None, why not: a Slow when it ran out of time)."""
    timeout = budget(timeout)
    if timeout <= 0:
        return None, f'no time left in the hook\'s {HOOK_BUDGET} s to run {os.path.basename(argv[0])}'
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return None, f'{argv[0]} not found'
    except subprocess.TimeoutExpired:
        return None, Slow(f'{argv[0]} took over {timeout:.1f} s')
    except OSError as e:
        return None, f'{argv[0]}: {e}'
    # A wait adapter can report service health by exit code alongside a complete list.
    if r.returncode == 0 or wait_list:
        try:
            return json.loads(r.stdout.decode('utf-8')), None
        except ValueError as e:
            if r.returncode == 0:
                return None, f'{os.path.basename(argv[0])} printed no JSON ({e})'
    err = r.stderr.decode('utf-8', errors='replace').strip().splitlines()
    return None, f'{os.path.basename(argv[0])} exit {r.returncode}' + (f': {err[-1][:160]}' if err else '')


def missing_store(cmd):
    """The first file the command names (an absolute path) that does not exist, or None: a wait list command that
    fails on a store not made yet (a fresh T3 without waits.json) lists no waits."""
    return next((a for a in cmd[1:] if a.startswith('/') and not os.path.lexists(a)), None)


def wait_records(project, timeout=WAIT_LIST_TIMEOUT, notes=None):
    """([wait record], None) or (None, why the waits are unknown): every wait source of the project merged
    (wait_sources). One source that cannot be read makes the waits unknown (a wait of it would look gone)."""
    if not project.get('waitListCommand'):
        return None, 'no waitListCommand in the project adapter'
    out, errs = wait_sources(project, timeout, notes, first_error=True)
    return (None, errs[0]) if errs else (out, None)


def wait_sources(project, timeout=WAIT_LIST_TIMEOUT, notes=None, first_error=False):
    """([wait record], [why a source could not be read]): the records of every source that answered (each command
    of `waitListCommand`), merged, the first record of an id kept; `first_error`: no source run after a failing one.
    Takes T3's wait store shape ({"waits": [...]}) or a plain list, each record made the guard's shape (normal_wait).
    A command that fails while a file it names does not exist lists no waits (said in `notes`). The reason of a
    command that ran out of time is a Slow."""
    cmds = project.get('waitListCommand') or []
    out, seen, errs = [], set(), []
    for cmd in cmds:
        data, err = run_json(cmd, timeout, wait_list=True)
        which = f'the wait list command {os.path.basename(cmd[0])}' if len(cmds) > 1 else 'the wait list command'
        waits = data.get('waits') if isinstance(data, dict) else data
        if err and missing_store(cmd):
            if notes is not None:
                notes.append(f'no wait store yet ({missing_store(cmd)}): no waits')
        elif err or not isinstance(waits, list):
            kind = Slow if isinstance(err, Slow) else str
            errs.append(kind(f'{which} failed ({err})' if err else f'{which} printed no list of waits'))
            if first_error:
                break
        else:
            for w in waits:
                if isinstance(w, dict) and isinstance(w.get('id'), str) and w['id'] not in seen:
                    seen.add(w['id'])
                    out.append(normal_wait(w))
    return out, errs


def normal_wait(w):
    """The record in the guard's names: `status` is read as `state`, and `thread` as `threadId` (an adapter's own
    wait list, such as `skyrpg wait list --json`), when the record lacks the T3 name."""
    w = dict(w)
    if not isinstance(w.get('state'), str) and isinstance(w.get('status'), str):
        w['state'] = w['status']
    if not isinstance(w.get('threadId'), str) and isinstance(w.get('thread'), str):
        w['threadId'] = w['thread']
    return w


def is_int(n):
    return isinstance(n, int) and not isinstance(n, bool)


def read_pr_cache(cache):
    """(time, {pr number: (issue it names)} or None, error) from the cache file, or None when it is missing or not
    the guard's shape (a hand-edited or foreign file is refetched, never trusted). A cache without `issues` (an
    older guard's) names no issues."""
    try:
        with open(cache, encoding='utf-8') as f:
            c = json.load(f)
        at, prs, err, issues = c['at'], c['prs'], c.get('error'), c.get('issues', {})
    except (OSError, ValueError, KeyError, TypeError):
        return None
    ok_at = isinstance(at, (int, float)) and not isinstance(at, bool)
    ok_prs = prs is None or isinstance(prs, list) and all(is_int(n) for n in prs)
    ok_issues = isinstance(issues, dict) and all(isinstance(v, list) and all(is_int(i) for i in v)
                                                 for v in issues.values())
    if not ok_at or not ok_prs or not ok_issues or (prs is None and not isinstance(err, str)):
        return None
    return float(at), None if prs is None else {n: tuple(issues.get(str(n), ())) for n in prs}, err


def body_issues(body):
    """The issues a pull request body says it fixes or is part of (`Fixes #N`, `Part of #N`), sorted."""
    return tuple(sorted({int(n) for n in ISSUE_REF.findall(body)})) if isinstance(body, str) else ()


def open_prs(project, paths, now, refresh=None):
    """({pr number: (issue its body fixes or is part of)}, None, at) or (None, why unknown, at): `at` the time of
    the answer. One `gh pr list` per repo and author per prCacheSeconds for every thread of the user (a shared API
    budget); a failure is cached as long, so a rate limit is not hammered. The cache lock is waited for at most
    LOCK_WAIT seconds; then the last answer is used with a warning if it is younger than PR_CACHE_FALLBACK, and
    otherwise the pull requests are not checked (a merged PR must not block). `refresh(at, prs)`: True when a cached
    answer is too old for the caller (a `watch:#<n>` written after it and missing from it), so it is fetched again:
    at most once per ledger change."""
    key = hashlib.sha256(f'{project["repo"]}\0{project["author"]}'.encode()).hexdigest()[:16]
    cache = os.path.join(paths.state, f'pr-cache-{key}.json')
    with Locked(cache + '.lock') as lock:
        now = max(now, time.time())     # after the wait: a cache written meanwhile must not look from the future
        c = read_pr_cache(cache)
        if not lock.held:
            if c is None or c[1] is None or not -CLOCK_STEP <= now - c[0] < PR_CACHE_FALLBACK:
                return None, ('another stop holds the pull request cache lock and there is no answer from the last '
                              f'{PR_CACHE_FALLBACK // 60} min'), None
            age = max(0, int(now - c[0]))
            return c[1], f'another stop holds the pull request cache lock: the answer from {age} s ago is used', c[0]
        if c is not None and -CLOCK_STEP <= now - c[0] < project['prCacheSeconds'] and not (
                c[1] is not None and refresh is not None and refresh(c[0], c[1])):
            return (c[1], None, c[0]) if c[1] is not None else (None, f'gh pr list failed ({c[2]}) (cached)', c[0])
        data, err = run_json(['gh', 'pr', 'list', '--repo', project['repo'], '--author', project['author'],
                              '--state', 'open', '--json', 'number,body', '--limit', '200'], GH_TIMEOUT)
        prs = None
        if err is None:
            if isinstance(data, list) and all(isinstance(d, dict) and is_int(d.get('number')) for d in data):
                prs = {d['number']: body_issues(d.get('body')) for d in sorted(data, key=lambda d: d['number'])}
            else:
                err = 'gh printed no list of pull requests'
        write_json(cache, {'at': now, 'prs': None if prs is None else list(prs), 'error': err,
                           'issues': {str(n): list(i) for n, i in (prs or {}).items() if i}})
        return prs, (f'gh pr list failed ({err})' if err else None), now


def proc_pids(paths):
    try:
        return [int(d) for d in os.listdir(paths.proc) if d.isdigit()]
    except OSError:
        return []


def cmdline(paths, pid):
    try:
        with open(f'{paths.proc}/{pid}/cmdline', 'rb') as f:
            return f.read().replace(b'\0', b' ').decode(errors='replace').strip()
    except OSError:
        return ''


def running(paths, pid):
    try:
        with open(f'{paths.proc}/{pid}/stat') as f:
            return f.read().rsplit(')', 1)[1].split()[0] not in ('Z', 'X')
    except (OSError, IndexError):
        return False


class Procs:
    """The other processes (not the hook's own chain), read at most once per run and only as far as needed: command
    lines for `bg:` words and armPattern, open files for `bg:` output files. The scan stops after BG_SCAN_BUDGET
    seconds; `cut` then says it is incomplete."""

    def __init__(self, paths):
        self.paths, self.deadline, self.cut = paths, None, False
        self._pids, self._cmd, self._fds = None, {}, None

    def _late(self):
        if time.monotonic() > self.deadline:
            self.cut = True
        return self.cut

    def pids(self):
        if self._pids is None:
            self.deadline = time.monotonic() + budget(BG_SCAN_BUDGET)
            mine = my_chain(self.paths)
            self._pids = [p for p in proc_pids(self.paths) if p not in mine]
        return self._pids

    def cmdlines(self):
        for pid in self.pids():
            if pid not in self._cmd:
                if self._late():
                    break
                self._cmd[pid] = cmdline(self.paths, pid)
        return [c for c in self._cmd.values() if c]

    def fd_targets(self):
        if self._fds is None:
            self._fds = []
            for pid in self.pids():
                if self._late():
                    break
                try:
                    fds = os.listdir(f'{self.paths.proc}/{pid}/fd')
                except OSError:
                    continue
                for fd in fds:
                    try:
                        self._fds.append(os.readlink(f'{self.paths.proc}/{pid}/fd/{fd}'))
                    except OSError:
                        pass
        return self._fds


def bg_alive(paths, ref, procs):
    """A `bg:` ref still running: a PID, or a background task whose output file (…/<ref>.output) a process holds
    open, or a process whose command line has the ref as a word (a unit or session name). None: the scan ran out of
    time before it found the ref, so it is unknown."""
    if ref.isdigit():
        return running(paths, int(ref))
    word = re.compile(r'(^|[\s/=:])' + re.escape(ref) + r'($|[\s.:])')
    if len(ref) >= 4 and any(word.search(c) for c in procs.cmdlines()):
        return True
    if any(t.endswith(f'/{ref}.output') for t in procs.fd_targets()):
        return True
    return None if procs.cut else False


def read_bg_cache(paths, now):
    try:
        with open(paths.bg_cache(), encoding='utf-8') as f:
            c = json.load(f)
        return {k: v[0] for k, v in c.items() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], bool)
                and isinstance(v[1], (int, float)) and 0 <= now - v[1] < BG_CACHE_SECONDS}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def write_bg_cache(paths, verdicts, now):
    """Merges this run's verdicts into the short cache; a lost write (two stops at once) only costs a rescan."""
    try:
        with open(paths.bg_cache(), encoding='utf-8') as f:
            c = json.load(f)
        c = {k: v for k, v in c.items() if isinstance(v, list) and len(v) == 2 and isinstance(v[1], (int, float))
             and 0 <= now - v[1] < BG_CACHE_SECONDS} if isinstance(c, dict) else {}
    except (OSError, ValueError, TypeError):
        c = {}
    c.update({k: [v, now] for k, v in verdicts.items()})
    write_json(paths.bg_cache(), c)


class Notices:
    """The end notices (`<task-notification>`) of background tasks in the session's transcript, read at most once per
    run and as a whole: a long session's notice can be far back."""

    def __init__(self, transcript):
        self.transcript, self._ids, self._whole = transcript, None, False

    def posted(self, ref):
        """Whether the notice that `ref` ended is there. None: not known (no transcript, one that cannot be read, or
        the read ran out of time before it found the ref)."""
        if self._ids is None:
            self._ids = set()
            if isinstance(self.transcript, str) and self.transcript:
                try:
                    self._read(time.monotonic() + budget(TRANSCRIPT_BUDGET))
                except OSError:
                    pass
        return True if ref.encode() in self._ids else False if self._whole else None

    def _read(self, deadline):
        with open(self.transcript, 'rb') as f:
            for line in f:
                if b'<task-id>' in line:
                    self._ids.update(re.findall(rb'<task-id>([^<]{1,200})</task-id>', line))
                if time.monotonic() > deadline:
                    return
        self._whole = True


AGENT_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
# what Claude Code writes in an agent's meta file when its run ends, the user stops it, or a stop of its parent does
AGENT_ENDED = ('finished', 'stoppedByUser', 'sweptByStop')


def subagent_meta(transcript, ref):
    """The meta file of in-process subagent `ref` of this session (a native `Agent` child: Claude Code keeps
    …/<session>/subagents/agent-<id>.meta.json beside the session's transcript), or None."""
    if not isinstance(transcript, str) or not transcript.endswith('.jsonl') or not AGENT_ID.fullmatch(ref):
        return None
    meta = os.path.join(transcript[:-len('.jsonl')], 'subagents', f'agent-{ref}.meta.json')
    return meta if os.path.isfile(meta) else None


def claude_started(paths):
    """When the nearest Claude Code process above the hook started (seconds since the epoch), or None. Never too early:
    btime is cut to whole seconds, so a second is added."""
    pid, seen = os.getpid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            with open(f'{paths.proc}/{pid}/stat') as f:
                fields = f.read().rsplit(')', 1)[1].split()
            if is_claude(paths, pid):
                with open(f'{paths.proc}/stat') as f:
                    btime = next(int(line.split()[1]) for line in f if line.startswith('btime '))
                return btime + 1 + int(fields[19]) / os.sysconf('SC_CLK_TCK')
            pid = int(fields[1])
        except (OSError, IndexError, ValueError, StopIteration):
            return None
    return None


def subagent_alive(paths, notices, ref):
    """In-process subagent `ref` of this session: False when anything says it ended (its meta file, or the notice in
    the transcript), however lately it wrote. True when nothing does and it wrote after this Claude Code process
    started (an agent of an earlier process, before a restart or reboot, ended with it). None: no such agent, or not
    known (a file or the start time that cannot be read); the caller then judges it as any other `bg:` ref."""
    meta = subagent_meta(notices.transcript, ref)
    if not meta:
        return None
    try:
        with open(meta, encoding='utf-8') as f:
            entries = json.load(f)
        if any(entries.get(k) for k in AGENT_ENDED):
            return False
        written = max(os.stat(p).st_mtime for p in (meta, meta[:-len('.meta.json')] + '.jsonl') if os.path.exists(p))
    except (OSError, ValueError, AttributeError):
        return None
    posted = notices.posted(ref)
    if posted is not False:
        return False if posted else None
    started = claude_started(paths)
    return True if started is not None and written >= started else None


def my_chain(paths):
    out, pid = set(), os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        try:
            with open(f'{paths.proc}/{pid}/stat') as f:
                pid = int(f.read().rsplit(')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return out


def parent(paths, pid):
    try:
        with open(f'{paths.proc}/{pid}/stat') as f:
            return int(f.read().rsplit(')', 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return 0


def environ_of(paths, pid):
    try:
        with open(f'{paths.proc}/{pid}/environ', 'rb') as f:
            return dict(kv.split(b'=', 1) for kv in f.read().split(b'\0') if b'=' in kv)
    except OSError:
        return None


def is_claude(paths, pid):
    """A Claude Code process: it names itself `claude` (the native build's comm, and the npm build's process title)."""
    try:
        with open(f'{paths.proc}/{pid}/comm') as f:
            if f.read().strip() == 'claude':
                return True
    except OSError:
        pass
    return os.path.basename(cmdline(paths, pid).split(' ', 1)[0]) == 'claude'


def nested_session(paths, thread):
    """(nested, note). Nested: this stop belongs to a Claude Code session started inside the thread's own session (a
    script's `claude -p` in one of its shells), not to the thread's top-level session. T3 starts the top-level
    `claude` with T3CODE_THREAD_ID; Claude Code sets CLAUDECODE=1 for everything it starts. Walking up from the hook
    through the processes that carry this thread id:
    - a second `claude` comes up: nested;
    - one `claude` with CLAUDECODE=1: nested (started from a Claude Code shell whose session has gone since), unless
      the process that started it carries no (or another) thread id and has CLAUDECODE=1 itself: the T3 server,
      started from a Claude Code shell, which handed the variable on (T3 builds that clear it do not). That session
      is the top level and is judged, with a note naming the cause;
    - no `claude` found (an unusual launcher): the top level."""
    want, seen, claudes, pid = thread.encode(), set(), [], os.getpid()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        env = environ_of(paths, pid)
        if env is None or env.get(b'T3CODE_THREAD_ID') != want:
            break
        if is_claude(paths, pid):
            claudes.append((pid, env))
        pid = parent(paths, pid)
    if len(claudes) > 1:
        return True, None
    if not claudes or claudes[0][1].get(b'CLAUDECODE') != b'1':
        return False, None
    starter = parent(paths, claudes[0][0])
    env = environ_of(paths, starter) if starter > 1 else None
    if env is not None and env.get(b'T3CODE_THREAD_ID') != want and env.get(b'CLAUDECODE') == b'1':
        return False, (f'this session has CLAUDECODE=1 from the process that started it (pid {starter}, started from '
                       'a Claude Code shell): judged as the thread\'s top-level session; start T3 outside Claude Code')
    return True, None


# -- the decision ----------------------------------------------------------------------------------------------------

def parse_time(text):
    try:
        return datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def silent_end(w):
    """A wait that ended without sending its message: any state but the live and the quiet ones (an adapter's own
    state, such as `stalled`, counts). A `done` record (an adapter's ended wait, its result told elsewhere) counts
    only with an end time: without one it says nothing about a missed wake."""
    state = w.get('state')
    if state == 'done' and w.get('endedAt') is None:
        return False
    return state not in LIVE_WAIT_STATES and state not in QUIET_WAIT_STATES


def ended_at(w):
    """When the wait ended (its endedAt, else its result's time), or None when the record does not say."""
    result = w.get('result') if isinstance(w.get('result'), dict) else {}
    return next((t for t in (parse_time(w.get('endedAt')), parse_time(result.get('at'))) if t is not None), None)


def describe_wait(w):
    spec = w.get('spec') if isinstance(w.get('spec'), dict) else {}
    what = spec.get('number') and f'#{spec["number"]}' or spec.get('path') or spec.get('unit') or spec.get('name')
    event = w.get('event')
    if not w.get('kind') and not what and isinstance(event, list):
        what = ' '.join(str(x) for x in event)          # an adapter's record: its event words
    return clip(' '.join(str(x) for x in (w.get('kind'), what) if x) or 'wait', 80)


def judge(thread, project, paths, event, now, check_owed=True, record=True):
    """(blocking items, warnings). Each item is (key, text): the text one line the agent can act on, the key what
    the item is without line numbers or wording that changes while the agent works on it (the loop guard compares
    the set of keys). `check_owed`: also read the final reply for work still owed (off after it blocked once)."""
    items, warns = [], []
    ledger = paths.ledger(thread)
    problem = archive.compact(ledger) if record else None
    text, lines, too_big = read_ledger(ledger)
    if too_big:
        items.append(('ledger-size', f'{ledger} exceeds {LEDGER_MAX >> 10} KiB, so later lines are unchecked. '
                      'Move notes or completed work out of the ledger.' + (f' {problem}' if problem else '')))
    elif problem:
        warns.append(problem)
    reply = owed.final_reply(event) if check_owed else ''
    owed_line = owed.owed_phrase(reply, project.get('ownerHeadings'))
    waits, wait_err = (None, None)
    need_waits = any(w.lower().startswith('wait:') for _n, _i, ws in lines for w in ws) or 'repo' in project \
        or 'waitListCommand' in project
    if need_waits:
        waits, wait_err = wait_records(project)
        if wait_err:
            warns.append(f'waits not checked: {wait_err}')
    by_id = {w['id']: w for w in waits or []}
    prs, pr_err, prs_at = None, None, None
    if 'repo' in project:
        try:
            ledger_changed = os.stat(ledger).st_mtime
        except OSError:
            ledger_changed = None
        watched = {int(m.group(2)) for _n, _i, ws in lines for w in ws if w.lower().startswith('watch:')
                   for m in [WATCH_REF.match(w.partition(':')[2])] if m and not m.group(1)}
        prs, pr_err, prs_at = open_prs(project, paths, now, refresh=lambda at, known: (
            ledger_changed is not None and at < ledger_changed and not watched <= set(known)))
    procs = Procs(paths)
    bg_cached, bg_new, bg_unknown = read_bg_cache(paths, now), {}, []
    notices, agents = Notices(event.get('transcript_path')), {}

    def bg_verdict(ref):
        if ref.isdigit():
            return running(paths, int(ref))
        if ref not in agents:
            agents[ref] = subagent_alive(paths, notices, ref)
        if agents[ref] is not None:
            return agents[ref]                  # never cached: an agent can be stopped right after this stop
        if ref in bg_cached:
            return bg_cached[ref]
        if ref not in bg_new:
            bg_new[ref] = bg_alive(paths, ref, procs)
        return bg_new[ref]

    covered_by_ledger, child_issues, live_lines = set(), set(), 0
    for n, item, wakes in lines:
        key, shown = 'ledger\0' + item + '\0' + '\0'.join(sorted(w.lower() for w in wakes)), clip(item)
        if not wakes:
            items.append((key, f'ledger line {n} "{shown}": no wake'))
            continue
        dead = []
        for wake in wakes:
            kind, _, ref = wake.partition(':')
            kind = kind.lower()
            watch = WATCH_REF.match(ref) if kind == 'watch' else None
            if kind not in WAKE_KINDS or (kind != 'owner' and not ref) or (kind == 'watch' and not watch):
                dead.append(f'"{clip(wake, 60)}" is no wake (owner, agent:<name>, wait:<id>, bg:<task>, thread:<id>, '
                            'watch:#<pr>)')
            elif watch and not watch.group(1) and prs is not None and int(watch.group(2)) not in prs \
                    and (ledger_changed is None or prs_at >= ledger_changed):
                # the open list was read after the line was written: the pull request was closed or merged since
                n = int(watch.group(2))
                dead.append(f'#{n} is no longer open in {project["repo"]}, so its watch has ended (a pull request of '
                            f'another author: write watch:{project["repo"]}#{n})')
            elif kind == 'wait':
                if waits is None:
                    break                       # unknown: never blocks (warned above)
                w = by_id.get(ref)
                if w is None:
                    dead.append(f'wait {clip(ref, 60)} is not in the wait list')
                elif w.get('state') not in LIVE_WAIT_STATES:
                    outcome = (w.get('result') or {}).get('outcome') if isinstance(w.get('result'), dict) else None
                    dead.append(f'wait {clip(ref, 60)} already ended '
                                f'({clip(w.get("state"), 40)}{": " + clip(outcome, 40) if outcome else ""})')
                else:
                    break
            elif kind == 'bg':
                alive = bg_verdict(ref)
                if alive is None:
                    bg_unknown.append(ref)
                if alive is not False:
                    break                       # running, or not known in time: never blocks (warned below)
                dead.append(f'bg {clip(ref, 60)} has ended and its result is in this conversation' if notices.posted(
                    ref) else f'bg {clip(ref, 60)} is an in-process agent of this session that no longer '
                    'runs (it ended, or this session restarted) and no result reached you' if subagent_meta(
                    notices.transcript, ref) else f'bg {clip(ref, 60)} is gone and no result reached you')
            else:
                break                           # owner, agent:, thread:, an open watch: are taken on trust (README)
        else:
            items.append((key, f'ledger line {n} "{shown}": ' + '; '.join(dead)))
            continue
        live_lines += 1
        covered_by_ledger.update(int(x) for x in PR_REF.findall(item))
        if any(w.lower().startswith('agent:') for w in wakes):
            child_issues.update(int(x) for x in PR_REF.findall(item))
        covered_by_ledger.update(int(x) for w in wakes if not w.lower().startswith('watch:')
                                 for x in PR_REF.findall(w))
        covered_by_ledger.update(int(m.group(2)) for w in wakes if w.lower().startswith('watch:')
                                 for m in [WATCH_REF.match(w.partition(':')[2])] if m and (
                                     not m.group(1) or m.group(1).lower() == project.get('repo', '').lower()))
    if bg_unknown:
        warns.append(f'bg {", ".join(clip(r, 40) for r in bg_unknown[:5])} not checked: the process scan took over '
                     f'{BG_SCAN_BUDGET} s')
    verdicts = {k: v for k, v in bg_new.items() if v is not None}
    if verdicts:
        write_bg_cache(paths, verdicts, now)

    mine_waits = [w for w in waits or [] if w.get('threadId') == thread]
    horizon = now - project['silentEndHours'] * 3600
    for w in sorted(mine_waits, key=lambda w: w['id']):
        state = w.get('state')
        if not silent_end(w) or w['id'] in text:
            continue
        ended = ended_at(w)
        if ended is not None and ended < horizon:
            continue
        if archive.mentions(ledger, w['id']):
            continue
        wid = clip(w['id'], 60)
        items.append(('wait\0' + w['id'], f'wait {wid} ({describe_wait(w)}) ended without waking you '
                      f'({clip(state, 40)}): its condition was never reported; check it, then name {wid} in a closed '
                      'ledger line'))

    if 'repo' in project:
        err = pr_err
        if err:
            warns.append(f'open pull requests: {err}' if prs is not None else f'open pull requests not checked: {err}')
        covered = set(covered_by_ledger)
        for w in mine_waits:
            if w.get('state') in LIVE_WAIT_STATES:
                spec = w.get('spec') if isinstance(w.get('spec'), dict) else {}
                if w.get('kind') == 'pr' and isinstance(spec.get('number'), int):
                    covered.add(spec['number'])
                covered.update(int(x) for x in PR_REF.findall(str(w.get('note') or '')))
        # a child's pull request: it names an issue whose open line waits on that child (agent: is taken on trust)
        left = [n for n in prs or [] if n not in covered and not child_issues.intersection(prs[n])]
        if left and project.get('armPattern'):
            lines_now = procs.cmdlines()
            left = [n for n in left if not any(arm_match(project['armPattern'], n, c) for c in lines_now)]
            if left and procs.cut:
                warns.append(f'open pull request(s) {", ".join(f"#{n}" for n in left)} not checked: the process '
                             f'scan took over {BG_SCAN_BUDGET} s')
                left = []
        if left and waits is None:
            warns.append(f'open pull request(s) {", ".join(f"#{n}" for n in left)} not checked: the waits are '
                         'unknown')
            left = []
        for n in left:
            items.append((f'pr\0{n}', f'open pull request #{n} of {project["author"]} in {project["repo"]}: no live '
                          'wait, arm process or ledger line covers it'))

    if owed_line:
        item = owed_item(project, reply, owed_line, live_lines, mine_waits, waits, wait_err, procs)
        if isinstance(item, str):
            warns.append(item)
        elif item:
            items.append(item)
    return items, warns


def owed_item(project, reply, line, live_lines, mine_waits, waits, wait_err, procs):
    """The block item for work the final reply says is still owed, None when something live could wake the thread
    for it, or a warning when that cannot be known (it never blocks then). Live: an open ledger line with a live
    wake (an `agent:` line for a running child), a live wait of this thread (a watched pull request too), or a
    process matching the project's armPattern."""
    if live_lines:
        return None
    if 'waitListCommand' in project:
        if waits is None:
            return f'the work your reply says is still owed was not checked: {wait_err}'
        if any(w.get('state') in LIVE_WAIT_STATES for w in mine_waits):
            return None
    pat = project.get('armPattern')
    if pat:
        any_pr = re.compile(pat.replace('{pr}', r'\d+') if '{pr}' in pat else pat)
        if any(any_pr.search(c) for c in procs.cmdlines()):
            return None
        if procs.cut:
            return (f'the work your reply says is still owed was not checked: the process scan took over '
                    f'{BG_SCAN_BUDGET} s')
    digest = hashlib.sha256(reply.encode('utf-8', errors='replace')).hexdigest()[:16]
    return ('owed\0' + digest, f'your final reply says work is still owed ("{clip(line, 100)}") and nothing is live '
            'to bring you back for it (no ledger line with a live wake, no live wait, no arm process): do it now, '
            'or arm the wait or add the ledger line that will wake you for it (asked once: the next stop goes '
            'through for this)')


def arm_match(pattern, n, line):
    if '{pr}' in pattern:
        return re.search(pattern.replace('{pr}', str(n)), line) is not None
    return re.search(pattern, line) is not None and re.search(rf'(?<!\d){n}(?!\d)', line) is not None


def reason_text(items, ledger):
    return ('turn-end-guard: you are ending your turn, but nothing will wake you for these:\n'
            + '\n'.join(f'{i}. {t}' for i, t in enumerate(items, 1))
            + f'\nFor each one: do it now, or add the wake that will bring you back, as a line in {ledger}: '
              '`- [ ] <item> | wake: <owner | agent:<name> | wait:<id> | bg:<task> | thread:<id> | watch:#<pr>>` '
              '(a pull request line names it as #<number>; close a done line as `- [x]`). Then stop again.')


# -- state -----------------------------------------------------------------------------------------------------------

def write_json(path, obj):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_loop(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        sessions = data.get('sessions')
        return {k: v for k, v in sessions.items() if isinstance(v, dict)} if isinstance(sessions, dict) else {}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def save_loop(path, sessions, now):
    sessions = {k: v for k, v in sessions.items() if isinstance(v.get('at'), (int, float))
                and 0 <= now - v['at'] < LOOP_STALE}
    if sessions:
        write_json(path, {'sessions': sessions})
    else:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def owed_asked(paths, thread, session, now, new_turn):
    """Whether the work-still-owed item already blocked a stop of this block streak (this session, this turn): it is
    asked once, so a reply that keeps naming owed work never blocks twice in a row for it."""
    if new_turn:
        return False
    prev = read_loop(paths.loop(thread)).get(session) or {}
    try:
        return bool(prev.get('owed')) and 0 <= now - float(prev['at']) < LOOP_STALE
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def loop_step(paths, thread, session, keys, now, new_turn=False):
    """None when this block may go out; else why the stop goes through instead. Every block of the session counts,
    with or without stop_hook_active: the same open items (`keys`, no line numbers) block at most LOOP_LIMIT stops
    in a row, any items at most STREAK_LIMIT. The count starts again after a let-through stop, an hour without a
    block, or a new turn (`new_turn`: the event says stop_hook_active false; Claude Code keeps it true for the rest
    of a turn once a Stop hook blocked, so a turn ended by Esc, a usage limit or an API error does not carry its
    count on). Kept per session in the thread's loop file, under the state lock (without it after LOCK_WAIT: a count
    is never skipped). An entry that cannot be read as numbers is dropped (a fresh count)."""
    path = paths.loop(thread)
    fp = hashlib.sha256('\n'.join(sorted(set(keys))).encode()).hexdigest()
    with Locked(paths.lock()):
        sessions = read_loop(path)
        prev = sessions.get(session) or {}
        try:
            fresh = not new_turn and 0 <= now - float(prev['at']) < LOOP_STALE
            same, streak = int(prev['same']), int(prev['streak'])
        except (KeyError, TypeError, ValueError, OverflowError):
            fresh, same, streak = False, 0, 0
        if not fresh:
            same, streak = 0, 0
        same = same + 1 if fresh and prev.get('fp') == fp else 1
        streak += 1
        if same > LOOP_LIMIT or streak > STREAK_LIMIT:
            sessions.pop(session, None)
            save_loop(path, sessions, now)
            return (f'the same open items blocked this stop {LOOP_LIMIT} times in a row' if same > LOOP_LIMIT else
                    f'{STREAK_LIMIT} stops in a row were blocked')
        asked = any(k.startswith('owed\0') for k in keys) or (fresh and bool(prev.get('owed')))
        sessions[session] = {'fp': fp, 'same': same, 'streak': streak, 'at': now, 'owed': asked}
        save_loop(path, sessions, now)
        return None


def clear_loop(paths, thread, session, now):
    path = paths.loop(thread)
    if not os.path.exists(path):
        return
    with Locked(paths.lock()):
        sessions = read_loop(path)
        sessions.pop(session, None)
        save_loop(path, sessions, now)


def write_stop_record(paths, thread, session, event, now):
    """The time this thread's top-level session last ended a turn, and its transcript: the watchdog reads it to tell
    an idle thread (a transcript not written since) from one in a new turn. Best effort: a failed write only makes
    the watchdog take the thread as idle, and its message then waits behind the run."""
    transcript = event.get('transcript_path')
    try:
        write_json(paths.stop_record(thread), {'at': now, 'session': session,
                                               'transcript': transcript if isinstance(transcript, str) else None})
    except OSError:
        pass


def registered_threads(paths, wait_if_gone=False):
    """The set of thread ids the config registers, or None when it cannot be read (then nothing is compared). With
    `wait_if_gone`, a missing config is looked for again for up to CONFIG_GONE_WAIT seconds first: an editor that
    saves by removing and rewriting the file must not log every thread removed and then added again."""
    deadline = time.monotonic() + (budget(CONFIG_GONE_WAIT) if wait_if_gone else 0)
    while True:
        try:
            with open(paths.config, 'rb') as f:
                cfg = json.loads(f.read(CONFIG_MAX + 1).decode('utf-8'))
            threads = cfg.get('threads') or {}
            return set(threads) if isinstance(threads, dict) else None
        except FileNotFoundError:
            if time.monotonic() >= deadline:
                return set()
            time.sleep(0.02)
        except (OSError, ValueError, UnicodeDecodeError, AttributeError):
            return None


def read_registrations(paths):
    try:
        with open(paths.registrations(), encoding='utf-8') as f:
            data = json.load(f)
        threads, changes = data['threads'], data.get('changes') or []
        if isinstance(threads, list) and all(isinstance(t, str) for t in threads) and isinstance(changes, list):
            return set(threads), changes
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None, []


def track_registrations(paths, thread, now):
    """(message or None, warning or None). Compares the registered threads with the set seen last time; a change (a
    thread removed, so its guard is off) is logged in escalations.log and kept for `status`. A message when this very
    thread was removed. The first run only records the set. Only a thread that is registered, or was at the last
    check, does any of this: every other session (no config, or a thread the config does not name) only reads, and
    never writes. A write that fails is a warning for that registered thread, never an error."""
    seen, _ = read_registrations(paths)
    current = registered_threads(paths, wait_if_gone=seen is not None and thread in seen)
    if current is None or seen == current or (thread not in current and thread not in (seen or ())):
        return None, None
    try:
        with Locked(paths.lock()):
            seen, changes = read_registrations(paths)      # again under the lock: another stop may have logged it
            if seen == current:
                return None, None
            stamp = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            added, removed = sorted(current - (seen or set())), sorted((seen or set()) - current)
            if seen is not None:
                changes = (changes + [{'at': stamp, 'added': added, 'removed': removed}])[-20:]
                escalate(paths, thread, '-', f'registered threads changed: added {added or "none"}, removed '
                                             f'{removed or "none"} (seen by a stop of this thread)')
            write_json(paths.registrations(), {'threads': sorted(current), 'changes': changes})
    except OSError as e:
        return None, f'registration changes not recorded ({e})'
    if seen is not None and thread in removed:
        return (f'this thread was removed from {paths.config} since the last check: its turn ends are no longer '
                f'checked (logged in {paths.escalations()})'), None
    return None, None


def escalate(paths, thread, project, text):
    try:
        os.makedirs(paths.state, mode=0o700, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        with open(paths.escalations(), 'a', encoding='utf-8') as f:
            f.write(f'{stamp}\t{thread}\t{project}\t{" ".join(text.split())[:600]}\n')
    except OSError:
        pass


# -- the hook --------------------------------------------------------------------------------------------------------

def decide(event, environ, paths=None, now=None, record=True):
    """The hook's JSON answer, or None to let the stop through silently. A thread the config does not register (and
    did not at the last check) only reads the config and registrations.json: no write, no message. Every wait of the
    run together stays inside HOOK_BUDGET."""
    global _deadline
    _deadline = time.monotonic() + HOOK_BUDGET
    try:
        return _decide(event, environ, paths, now, record)
    finally:
        _deadline = None


def _decide(event, environ, paths, now, record):
    thread = environ.get('T3CODE_THREAD_ID') or ''
    if not thread:
        return None
    paths = paths or Paths(environ)
    now = time.time() if now is None else now
    removed, track_warn = track_registrations(paths, thread, now)   # first: it waits out a config being saved
    project, warns = load_config(paths, thread)
    warns = [w for w in (removed, track_warn) if w] + warns
    if project is None:
        return {'systemMessage': f'{NAME}: ' + '; '.join(warns)} if warns else None
    nested, nest_note = nested_session(paths, thread)
    if nested:
        return None                             # a session inside the thread's own one: not the orchestrator
    if nest_note:
        warns.append(nest_note)
    session = str(event.get('session_id') or '-')
    new_turn = event.get('stop_hook_active', True) is False     # explicitly false; a missing key keeps counting
    found, more = judge(thread, project, paths, event, now, record=record,
                        check_owed=not (record and owed_asked(paths, thread, session, now, new_turn)))
    warns += more
    note = f'{NAME}: ' + '; '.join(warns) if warns else None
    if not found:
        if record:
            clear_loop(paths, thread, session, now)
            write_stop_record(paths, thread, session, event, now)
        return {'systemMessage': note} if note else None
    items = [text for _key, text in found]
    reason = reason_text(items, paths.ledger(thread))
    why = loop_step(paths, thread, session, [key for key, _text in found], now, new_turn) if record else None
    if why:
        escalate(paths, thread, project['name'], reason)
        write_stop_record(paths, thread, session, event, now)
        return {'systemMessage': f'{NAME}: ESCALATED: {why}, so the stop was let through. Nothing will wake this '
                                 'thread for: ' + '; '.join(items) + f' (logged in {paths.escalations()})'
                                 + (f'. Also: {note}' if note else '')}
    out = {'decision': 'block', 'reason': reason}
    if note:
        out['systemMessage'] = note
    return out


def status(environ, paths=None):
    """What `turn-end-guard status` prints: the verdict a stop would get now (not counted), the registered threads
    with their last changes, and whether the watchdog runs for this user."""
    paths = paths or Paths(environ)
    out = decide({}, environ, paths=paths, record=False) or {'decision': 'allow'}
    threads, changes = read_registrations(paths)
    out['registeredThreads'] = sorted(registered_threads(paths) or [])
    if changes:
        out['registrationChanges'] = changes[-5:]
    out['watchdog'] = watchdog_status(paths, environ, time.time())
    return out


WATCHDOG_TIMER = 'turn-end-guard-watchdog.timer'
WATCHDOG_LATE = 600         # a watchdog run older than this, with the timer enabled, is warned about
SENDING_ALARM = 45 * 60     # a watchdog wake kept as `sending` this long (no slot, a dispatch error, T3 down) alarms


def watchdog_status(paths, environ, now):
    """{"lastRun", "warnings"}: the timer not enabled for this user, lingering off (the user manager, and so the
    timer, stops when the user's last session ends), no run for WATCHDOG_LATE seconds, or a wake not delivered for
    SENDING_ALARM seconds. Read from files only (no user bus needed)."""
    warns = []
    enabled = any(os.path.lexists(os.path.join(d, 'timers.target.wants', WATCHDOG_TIMER))
                  for d in (paths.user_unit_dir, paths.system_unit_dir))
    if not enabled:
        warns.append(f'{WATCHDOG_TIMER} is not enabled: no wait that ends after a turn wakes its thread; run '
                     f'`systemctl --user daemon-reload && systemctl --user enable --now {WATCHDOG_TIMER}`')
    user = environ.get('USER') or environ.get('LOGNAME')
    if not user:
        try:
            user = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            user = None
    if user and os.path.isdir(paths.linger_dir) and not os.path.exists(os.path.join(paths.linger_dir, user)):
        warns.append(f'lingering is off for {user}: the watchdog stops with the last session; run '
                     f'`loginctl enable-linger {user}`')
    try:
        last = os.stat(paths.watchdog_lock()).st_mtime
    except OSError:
        last = None
    if enabled and (last is None or now - last > WATCHDOG_LATE):
        warns.append('the watchdog has not run in the last 10 minutes: see `journalctl --user -t '
                     'turn-end-guard-watchdog`')
    try:
        with open(paths.watchdog(), encoding='utf-8') as f:
            woken = json.load(f).get('woken')
        late = sorted({k.split('\t')[0] for k, v in woken.items() if v.get('result') == 'sending'
                       and now - v['at'] > SENDING_ALARM})
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        late = []                       # no state yet, or one the watchdog itself sets aside
    if late:
        warns.append(f'a watchdog wake for {", ".join(clip(t, 60) for t in late[:3])} has not been delivered for '
                     f'over {SENDING_ALARM // 60} min (no agent slot free, or T3 refuses or is down): see '
                     f'{paths.escalations()} and `journalctl --user -t turn-end-guard-watchdog`')
    return {'lastRun': datetime.datetime.fromtimestamp(last, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            if last is not None else None, 'warnings': warns}


def crashed(error, environ):
    """The answer when the guard itself fails: the stop goes through, and everyone sees why."""
    text = (f'{NAME}: internal error ({type(error).__name__}: {error}): this stop was let through WITHOUT the '
            'check. Tell the owner.')
    try:
        escalate(Paths(environ), environ.get('T3CODE_THREAD_ID') or '-', '-', text)
    except Exception:  # noqa: BLE001 - the answer must still go out
        pass
    return {'systemMessage': text}
