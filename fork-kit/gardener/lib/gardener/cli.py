"""gardener: run each project's checks once a day and keep one rolled-up report issue per project
(fork-kit/gardener/README.md).

  gardener run [--project NAME] [--dry-run] [--force] [--timer]
      run the checks of every project (or one) and write its report issue.
      A project that already ran today (its done marker) is skipped unless --force.
      --dry-run: print the report instead; nothing is written (no issue, no done marker, no state), and checks set to
                 fix are run with fix off.
      --timer:   what the timer passes: a project runs only once its "schedule" time has passed today and, when it
                 has "quietHours", only inside them (its day then starts when they start).
  gardener repair ask --project NAME --pr N --head SHA [--follower CHECK]... [--thread ID]
      may another try on this red pull request start? One JSON line; exit 0 go, 3 held (another pull request fixes the
      same failure on the same base). Anything unclear is go. --follower: a check that only repeats the others' result.
      --thread: the T3 thread to wake when the hold ends.
  gardener repair list --project NAME [--all]
  gardener repair set --project NAME KEY [--owner WHO] [--issue N]
  gardener repair fixed --project NAME KEY --pr N       that merged pull request fixed the test: ends its holds
  gardener repair release --project NAME KEY            the hold is wrong: ends it, every pull request may try again,
                                                        and nobody is held for that test on that base any more
  gardener brief --project NAME
      what a new session has to know now, at most 15 KB: holds, what comes next, what is open, where the rest is.
      Reads the state folder only. For T3's handoff `command`; private, never post it.
  gardener check
      read the config and print each project and its checks; no check runs, no network.

The config is the machine file's "gardener" section. Exit codes: 0 fine, 1 a project's run failed (it runs again on
the next tick) or its report issue could not be written (the next ticks try the issue alone, MAX_REPORT_TRIES a
day), 2 the config is refused, 3 (repair ask) held.
"""
import datetime, errno, fcntl, json, os, re, subprocess, sys, time

from gardener import brief, config, judge, repairs, report, runner

import t3_api  # noqa: E402 - from common/, which config put on the path

STATE_VERSION = 1
MAX_REPORT_TRIES = 3         # writes of one day's report issue: the run's own and two on later ticks
PULL_TIMEOUT = 300           # seconds per git command ("pull": true)
NOT_PULLED = 'gardener.root-not-pulled'
WAKE_SECONDS = 60            # all wakes of one look; what is left is sent at the next
ASK_SECONDS = 20             # wakes of a `repair ask` end this long after it began: the slot filler stops it at 60


def now():
    """The current time, aware; GARDENER_TEST_NOW (ISO, with offset) sets it, for tests."""
    fixed = os.environ.get('GARDENER_TEST_NOW')
    if fixed:
        return datetime.datetime.fromisoformat(fixed)
    return datetime.datetime.now(datetime.timezone.utc)


def local(project, t):
    if project['timeZone']:
        import zoneinfo
        return t.astimezone(zoneinfo.ZoneInfo(project['timeZone']))
    return t.astimezone()


def _minutes(hhmm):
    h, m = hhmm.split(':')
    return int(h) * 60 + int(m)


def day_and_window(project, t):
    """(the project's day at t, 'YYYY-MM-DD'; None when the timer may run it now, else why not).

    Without quietHours the day is the local date and the timer runs the project once the schedule time (if any) has
    passed. With quietHours the day starts when they start (22:00-06:00: 01:00 on the 24th is still the 23rd's
    window, so a window that wraps past midnight is one run, not two; a tick missed at 23:00 runs at 01:00), the
    timer runs only inside them, and a schedule time inside them holds it until then (one outside them is not
    used)."""
    lt = local(project, t)
    m = lt.hour * 60 + lt.minute
    s = _minutes(project['schedule']) if project['schedule'] else None
    hold = f'not yet: it runs after {project["schedule"]}'
    if not project['quietHours']:
        return lt.date().isoformat(), (hold if s is not None and m < s else None)
    a, b = (_minutes(x) for x in project['quietHours'].split('-'))
    length, pos = (b - a) % 1440, (m - a) % 1440
    day = (lt - datetime.timedelta(minutes=pos)).date().isoformat()
    if pos >= length:
        return day, f'outside its quiet hours {project["quietHours"]}'
    if s is not None and (s - a) % 1440 < length and pos < (s - a) % 1440:
        return day, hold
    return day, None


class State:
    """<stateDir>/<project>/state.json: {"version": 1, "doneDay": "YYYY-MM-DD", "issue": N, "lastRun": ISO,
    "findings": N, "reportPending": bool, "reportTries": N, "reportListed": {record key: why} of the saved part,
    "reportRepo": "OWNER/REPO"}. A reportRepo other
    than the config's (changed by hand) is not done today: the day runs again for the new repository, so a part
    rendered for one repository never goes to another. Missing, broken or of an older version: read as empty,
    with a note in the report. Of a NEWER version (a downgraded kit): `newer` is set and a run refuses, so the newer
    state is never overwritten."""

    def __init__(self, folder):
        self.folder = folder
        self.path = os.path.join(folder, 'state.json')
        self.note = None
        self.newer = None
        self.data = {}
        try:
            with open(self.path, encoding='utf-8') as f:
                data = json.load(f)
            v = data.get('version') if isinstance(data, dict) else None
            if isinstance(v, int) and not isinstance(v, bool) and v > STATE_VERSION:
                self.newer = v
                self.note = f'the state file is of a newer gardener (version {v}): a run refuses until it is upgraded'
                return
            if v != STATE_VERSION:
                raise ValueError(f'not version {STATE_VERSION}')
            self.data = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            self.note = f'the state file could not be read ({type(e).__name__}): started from empty state'

    def done_day(self):
        d = self.data.get('doneDay')
        return d if isinstance(d, str) else None

    def count(self, key):
        n = self.data.get(key)
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0

    def issue(self):
        n = self.data.get('issue')
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None

    def save(self, **changes):
        self.data.update(changes, version=STATE_VERSION)
        write_atomic(self.path, json.dumps(self.data, indent=1, sort_keys=True))


def write_atomic(path, text):
    """path holds the old text or the new, never half; a failed write leaves no temporary file."""
    tmp = f'{path}.tmp-{os.getpid()}'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def lock(folder):
    """An open lock file held by this process, or None when another run holds it."""
    fd = os.open(os.path.join(folder, 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            return None
        raise
    return fd


def say(msg):
    print(f'gardener: {msg}', flush=True)


def run_project(cfg, project, args, t, gh_factory):
    """0 done or skipped, 1 failed."""
    name = project['name']
    today, why_not = day_and_window(project, t)
    folder = os.path.join(config.expand(cfg['stateDir']), name)
    if not args.dry_run:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        held = lock(folder)
        if held is None:
            say(f'{name}: another run is going; skipped')
            return 0
    else:
        held = None
    try:
        state = State(folder)
        if state.newer and not args.dry_run:
            say(f'{name}: the state file is of a newer gardener (version {state.newer}); refused, nothing changed: '
                'upgrade the gardener kit')
            return 1
        store = repairs.Store(folder)
        try:
            store.read()
        except repairs.Refused as e:
            if not args.dry_run:
                say(f'{name}: {e}; refused, nothing changed')
                return 1
            store = repairs.Empty(f'{e}; this dry run reads it as empty')
        if not args.dry_run:
            tend(cfg, project, store, gh_factory, t)
        moved = (state.data.get('reportRepo') or '') != project['reportRepo']
        if moved and state.done_day() == today and not args.dry_run:
            say(f'{name}: the report repository changed today; it runs again for the new one')
        if moved:
            state.data.pop('issue', None)      # that number is of the old report repository
        if not args.dry_run and not args.force and state.done_day() == today and not moved:
            if state.data.get('reportPending') is True and project['reportRepo']:
                return send_report(cfg, project, state, folder, gh_factory, store)
            say(f'{name}: ran today already ({today}); nothing to do (--force runs it again)')
            return 0
        if args.timer and not args.force and why_not:
            say(f'{name}: {why_not}; skipped')
            return 0
        notes = [state.note] if state.note else []
        findings, complete = [], {'gardener'}
        if project['checksFile']:
            got, unread = project_checks(cfg, project, gh_factory)
            project = dict(project, checks=got)
            if unread:
                findings.append(unread)
                say(f'{name}: {unread["text"]} ({unread["detail"]})')
        if project['pull'] and args.dry_run:
            say(f'{name}: dry run: the root is not pulled; the checks read it as it is')
        elif project['pull']:
            stale = pull(project)
            if stale:
                findings.append(stale)
                say(f'{name}: the root could not be pulled: {stale["detail"]}')
        for check in project['checks']:
            c = dict(check, fix=check['fix'] and not args.dry_run)
            try:
                got, ok = runner.run(project, c, today, cfg['gh'], os.path.join(folder, 'cache', check['id']),
                                     args.dry_run)
            except Exception as e:             # a MemoryError too: one check never stops the run
                got, ok = [runner.failed(check, 'the gardener could not run it', type(e).__name__)], False
            findings += got
            if ok and not any(f['id'].endswith('.partial') or f['id'] == 'gardener.more-findings' for f in got):
                complete.add(check['id'])
            say(f'{name}: check {check["id"]}: ' + (f'{len(got)} finding(s)' if ok else f'failed: {got[0]["text"]}'
                                                    + (f' ({got[0]["detail"]})' if got[0].get('detail') else '')))
        if any(f['id'] == NOT_PULLED for f in findings):
            complete = {'gardener'}            # the checks read an old tree: a finding that is gone there proves nothing
        checks = {c['id'] for c in project['checks']} | {'gardener', 'repairs'}
        findings = compare(project, store, findings, today, checks, complete, args.dry_run)
        if store.note:
            notes.append(store.note)
        root = config.expand(project['root']) if project['root'] else ''
        home = report.home_dir()
        text_checks = {c['id'] for c in project['checks'] if c['name'] or c['publicText']} | {'repairs'}
        counts = counts_only(cfg, project, gh_factory)
        public = report.public_findings(report.news(findings), root, home, project['reportRepo'], text_checks, counts,
                                        project['repo'])
        answer, note = judge.judge(project['model'], public, root)
        if note:
            notes.append(note)
        part = report.render_issue(name, today, findings, notes, answer, root, home, project['reportRepo'],
                                   text_checks, counts, project['repo'])
        full = report.render_local(name, today, findings, notes, answer)
        if args.dry_run:
            say(f'{name}: dry run: the report issue would get:')
            print(part, end='')
            say(f'{name}: dry run: the local report.md would get:')
            print(full, end='')
            say(f'{name}: dry run: {len(findings)} finding(s); nothing written')
            return 0
        report_path = os.path.join(folder, 'report.md')
        write_atomic(report_path, full)
        if project['reportRepo']:
            write_atomic(os.path.join(folder, 'issue.md'), part)
        # The done marker before the issue write: a stop or a GitHub error from here on never runs the checks (and
        # their fixes) again today; the next ticks send the saved issue part alone (send_report).
        state.save(doneDay=today, lastRun=t.isoformat(timespec='seconds'), findings=len(findings),
                   reportPending=bool(project['reportRepo']), reportListed=repairs.listed(findings),
                   reportTries=0, reportRepo=project['reportRepo'])
        if not project['reportRepo']:
            told(store, state)
            say(f'{name}: {len(findings)} finding(s); report {report_path}')
            return 0
        return send_report(cfg, project, state, folder, gh_factory, store)
    finally:
        if held is not None:
            os.close(held)


CHECKS_FILE_UNREAD = 'gardener.checks-file-unreadable'


def project_checks(cfg, project, gh_factory):
    """(checks, None) from the project's checksFile, read from GitHub at its repository's default branch each run (what
    the project merged, never a copy here), or (what the machine adds alone, the finding why) when it cannot be read
    or is refused: then the project's own checks do not run, and no stale list runs in their place."""
    extra = project['checks']               # only what parse() added (the units backstop): "checks" is not allowed
    try:
        text = gh_factory(cfg['gh']).file(project['repo'], project['checksFile'])
        return config.file_checks(project, text, extra), None
    except (report.GitHubError, config.MachineFileError) as e:
        return extra, {'id': CHECKS_FILE_UNREAD, 'severity': 'error', 'where': project['checksFile'], 'own': True,
                       'text': 'the checks file could not be read or is refused: its checks did not run',
                       'detail': str(e)[-300:], 'check': 'gardener',
                       'fix': 'fix the file on the default branch, or "checksFile" in the machine file'}


def compare(project, store, findings, today, checks, complete, dry_run):
    """The findings with what the repair record knows: why each is news (None: it is not), since when, its owner and
    its issue. A dry run compares and writes nothing."""
    days = [c['options'].get('days', 2) for c in project['checks'] if c['name'] == 'flakes']
    window = max([d + 1 for d in days if type(d) is int] + [repairs.WINDOW_DAYS])
    def merged(records):
        everything = findings + repairs.hold_findings(records, {repairs.key_of(f) for f in findings})
        out = []
        for f, why in repairs.merge(records, everything, today, checks, complete, project['repair']['overdueDays'],
                                         window):
            r = records[repairs.key_of(f)]
            out.append(dict(f, why=why, since=r.get('reopened') or r['firstSeen'], owner=r.get('owner') or '',
                            issue=r.get('issue')))
        return out
    if dry_run:
        return merged(store.read())
    with store.change() as records:
        return merged(records)


def told(store, state):
    """The saved part is out: mark what it listed."""
    part = state.data.get('reportListed')
    with store.change() as records:
        repairs.mark_reported(records, state.done_day(), part if isinstance(part, dict) else {})


def tend(cfg, project, store, gh_factory, t):
    """End the holds that are over and send the wakes that are due; never an error."""
    try:
        if project['repo']:
            repairs.refresh(store, gh_factory(cfg['gh']), project['repo'], t, report.GitHubError)
        for problem in wake(cfg, store, t):
            say(f'{project["name"]}: {problem}')
    except Exception as e:  # noqa: BLE001 - the daily report does not depend on it; the next tick looks again
        say(f'{project["name"]}: the holds could not be looked at: {type(e).__name__}: {e}')


def wake(cfg, store, t, seconds=WAKE_SECONDS):
    """Deliver the due wakes through T3 (none without "t3" in the config: the brief lists them), for at most about
    this many seconds."""
    if not cfg['t3']:
        return []
    client = t3_api.Client(cfg['t3']['serverUrl'], config.expand(cfg['t3']['tokenFile'][len('file:'):]), 30)
    end = time.monotonic() + seconds

    def notify(thread, request_id, text):
        client.timeout = max(1.0, min(30.0, end - time.monotonic()))
        try:
            got = client.notify(thread, request_id, text)
        except t3_api.ApiError as e:
            if e.code == 'parent_missing':
                return 'gone'
            raise
        if not isinstance(got, dict) or got.get('state') != 'sent':
            raise RuntimeError('refused')
        return 'sent'
    return repairs.deliver(store, notify, t, lambda: end - time.monotonic() >= 1)


def repair(cfg, project, args, t, gh_factory):
    store = repairs.Store(os.path.join(config.expand(cfg['stateDir']), project['name']))
    if args.what == 'ask':
        return repair_ask(cfg, project, store, args, t, gh_factory)
    try:
        if args.what == 'list':
            records = store.read()
            for key, r in sorted(records.items()):
                if r['state'] == 'open' or args.all:
                    print(json.dumps({'key': key, **{k: r.get(k) for k in (
                        'state', 'severity', 'title', 'where', 'firstSeen', 'lastSeen', 'owner', 'issue', 'detail',
                        'fixed')}, 'holds': repairs.active(r)}, ensure_ascii=False))
            if store.note:
                print(f'gardener: {store.note}', file=sys.stderr)
            return 0
        sha = ''
        if args.what == 'fixed':
            how, sha = repairs.pull_state(gh_factory(cfg['gh']), project['repo'], args.pr)
            if how != 'merged':
                print(f'gardener: #{args.pr} is {how}, not merged: it fixed nothing yet', file=sys.stderr)
                return 1
        with store.change() as records:
            r = records.get(args.key)
            if r is None:
                print(f'gardener: no record {args.key!r} (gardener repair list --all)', file=sys.stderr)
                return 1
            if args.what == 'set':
                if args.owner is not None:
                    r['owner'] = ' '.join(args.owner.split())[:100]
                if args.issue is not None:
                    r['issue'] = args.issue or None
            else:
                for h in repairs.active(r):
                    repairs.release(r, h, 'fixed' if args.what == 'fixed' else 'released', t)
                    h['owner'] = args.pr if args.what == 'fixed' else h['owner']
                if args.what == 'fixed':
                    repairs.close(r, t.date().isoformat(), args.pr, sha)
    except (repairs.Refused, repairs.Unclear, report.GitHubError, OSError) as e:
        print(f'gardener: {e}', file=sys.stderr)
        return 1
    for problem in wake(cfg, store, t):
        print(f'gardener: {problem}', file=sys.stderr)
    return 0


def repair_ask(cfg, project, store, args, t, gh_factory):
    """One JSON line. Whatever goes wrong is "go": a hold never comes from not knowing. The wakes come after the answer
    and cannot change it."""
    began = time.monotonic()
    try:
        if not project['repo']:
            raise repairs.Unclear('the project has no "repo"')
        got = repairs.ask(store, gh_factory(cfg['gh']), project['repo'], args.pr, args.head, t,
                          project['repair']['holdHours'], args.follower or (), args.thread or '', report.GitHubError)
    except Exception as e:  # noqa: BLE001
        got = {'verdict': 'go', 'why': f'not certain, so nothing is held: {type(e).__name__}: {str(e)[:200]}',
               'advice': [], 'holds': []}
    print(json.dumps(got, ensure_ascii=False), flush=True)
    try:
        for problem in wake(cfg, store, t, ASK_SECONDS - (time.monotonic() - began)):
            print(f'gardener: {problem}', file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - still due: the next look sends them
        print(f'gardener: the wakes could not be sent: {type(e).__name__}: {e}', file=sys.stderr)
    return 3 if got['verdict'] == 'held' else 0


def _remote_refs(root, remote):
    """The live default branch and tips that can prove the old HEAD is safe, including peeled annotated tags."""
    refs = _git(root, 'ls-remote', 'ls-remote', '--symref', '--', remote, 'HEAD', 'refs/heads/*',
                'refs/tags/fork-follow/pre-*')
    default, advertised = b'', {}
    for line in refs.splitlines():
        value, _, name = line.partition(b'\t')
        if name == b'HEAD' and value.startswith(b'ref: '):
            default = value[5:]
        elif name.startswith((b'refs/heads/', b'refs/tags/fork-follow/pre-')):
            advertised[name] = value
    return default, advertised


def _follow(root):
    """Fetch first, then use the remote's current default and advertised refs. Local tags and stale tracking
    branches cannot vouch for a commit: the remote may have deleted its last copy since our previous run."""
    branch = _git(root, 'pull', 'symbolic-ref', 'HEAD').strip()
    tracking = _git(root, 'for-each-ref', 'for-each-ref', '--format=%(upstream:remotename)%00%(upstream:remoteref)',
                    branch).strip()
    remote, _, upstream = tracking.partition(b'\0')
    if not remote or remote == b'.' or not upstream:
        raise GitFailed('the root has no commit or no remote upstream')
    old = _git(root, 'rev-parse', 'rev-parse', '--verify', 'HEAD').strip()
    _git(root, 'fetch', 'fetch', '--atomic', '--quiet', '--', remote)
    default, advertised = _remote_refs(root, remote)
    if branch != default or upstream != default:
        raise GitFailed('the root must be on and track the remote default branch')
    target = _git(root, 'rev-parse', 'rev-parse', '--verify', '@{upstream}').strip()
    if advertised.get(default) != target:
        raise GitFailed('the fetched upstream differs from the remote default branch')
    if old == target:
        return
    rewrite = _git(root, 'rev-list', 'rev-list', '-1', old, '--not', target)
    if rewrite:
        # A pre-rewrite tag can point past our old HEAD, outside the histories fetched by a normal fetch.
        tags = [ref for ref in advertised if ref.startswith(b'refs/tags/') and not ref.endswith(b'^{}')]
        if tags:
            _git(root, 'fetch', 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head', '--', remote, *tags)
        tips = set(advertised.values())
        if _git(root, 'rev-list', 'rev-list', '-1', old, '--not', *tips):
            raise GitFailed('the root has commits not saved on the remote')
    # Git can write the new tree before discovering a leftover branch lock. Leave the checkout retryable.
    locks = _git(root, 'rev-parse', 'rev-parse', '--path-format=absolute', '--git-path', 'HEAD.lock',
                 '--git-path', branch + b'.lock')
    for lock_path in locks.splitlines():
        if os.path.lexists(lock_path):
            raise GitFailed(f'git lock file exists: {os.fsdecode(lock_path)}')
    if (_git(root, 'symbolic-ref', 'symbolic-ref', 'HEAD').strip() != branch
            or _git(root, 'rev-parse', 'rev-parse', 'HEAD').strip() != old or _dirty(root)):
        raise GitFailed('the root changed during fetch')
    if rewrite:
        _git(root, 'reset', 'reset', '--keep', target)
    else:
        _git(root, 'merge', 'merge', '--ff-only', '--no-autostash', '--quiet', target)


def pull(project):
    """Bring a dedicated clone up to date before its checks. On failure report once and check it as it is."""
    root = config.expand(project['root'])
    if not os.path.isdir(root):
        return _not_pulled(f'the root {root} is not a folder')
    try:
        dirty = _dirty(root)
        if dirty:
            return _not_pulled(dirty)
        _follow(root)
    except GitFailed as e:
        return _not_pulled(str(e))
    return None


class GitFailed(Exception):
    """A git command in the root that did not work; its words are what git said (local report only)."""


def _git(root, what, *args):
    """stdout of `git ARGS` in root (WHAT: its name in the finding), without a prompt, in its own process group and
    within PULL_TIMEOUT (stopped with its children past it); GitFailed when it does not start, runs too long or exits
    non-zero."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', LC_ALL='C')
    try:
        proc = subprocess.Popen(['git', *args], cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, start_new_session=True, close_fds=True)
    except OSError as e:
        raise GitFailed(f'git could not start ({type(e).__name__})')
    try:
        out, err = proc.communicate(timeout=PULL_TIMEOUT)
    except subprocess.TimeoutExpired:
        runner._kill(proc)
        proc.communicate()
        raise GitFailed(f'git {what} ran past {PULL_TIMEOUT} s and was stopped')
    if proc.returncode != 0:
        raise GitFailed(_git_said(err) or f'git {what} exited with {proc.returncode}')
    return out


def _git_said(err, names=5):
    """Why git refused, from its stderr: the first `error:`/`fatal:` line with the file names git lists under it
    (at most NAMES, then how many more), on one line; else its last line. Not git's closing `Aborting`, which says
    nothing of the cause (an untracked file in the way, a left-over index.lock, a skip-worktree edit)."""
    lines = bytes(err).decode('utf-8', 'replace').splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith(('error:', 'fatal:')):
            listed = []
            for nxt in lines[i + 1:]:
                if not nxt.startswith('\t'):
                    break
                listed.append(nxt.strip())
            more = f' and {len(listed) - names} more' if len(listed) > names else ''
            said = ln.strip() + (' ' + ', '.join(listed[:names]) + more if listed else '')
            return said[:300]
    return runner._last_line(err)


def _dirty(root):
    """Why the root may not be pulled as it is (uncommitted changes to tracked files), else ''."""
    out = _git(root, 'status', 'status', '--porcelain', '--untracked-files=no')
    n = len([ln for ln in out.splitlines() if ln.strip()])
    return f'the root has uncommitted changes ({n} file{"" if n == 1 else "s"})' if n else ''


def _not_pulled(detail):
    """The finding of a root that could not be pulled. text and fix: fixed words (they go to the issue); detail: what
    git said (local report and log only)."""
    return {'id': NOT_PULLED, 'severity': 'warn', 'where': '', 'own': True, 'check': 'gardener', 'detail': detail,
            'text': 'the project root could not be pulled: the checks read it as it was',
            'fix': 'check the local report, preserve any local work and make sure the clean root tracks the remote '
                   'default branch'}


def counts_only(cfg, project, gh_factory):
    """True when the issue may show counts only: the report repository is public and the project's repository is
    private, not set, or of a visibility GitHub does not tell (fail closed). Two reads at most; none when the report
    goes to the project's own repository or to none."""
    rr, pr = project['reportRepo'], project['repo']
    if not rr or (pr and pr.lower() == rr.lower()):
        return False
    try:
        gh = gh_factory(cfg['gh'])
        if gh.private(rr) is True:
            return False
        return not pr or gh.private(pr) is not False
    except report.GitHubError:
        return True


def send_report(cfg, project, state, folder, gh_factory, store):
    """Write the day's saved issue part (issue.md) to the report issue. 0 written (or no tries left today), 1 not."""
    name = project['name']
    tries = state.count('reportTries')
    if tries >= MAX_REPORT_TRIES:
        say(f'{name}: the report issue could not be written ({tries} tries today); the next day\'s run tries again. '
            f'The report is in {os.path.join(folder, "report.md")}')
        return 0
    try:
        with open(os.path.join(folder, 'issue.md'), encoding='utf-8') as f:
            part = f.read()
    except OSError as e:
        state.save(reportPending=False)
        say(f'{name}: the saved report part is gone ({type(e).__name__}); the next day\'s run writes the issue')
        return 1
    try:
        number, how = report.publish(gh_factory(cfg['gh']), project['reportRepo'], name, part, state.issue(),
                                     project['reportLabels'])
    except report.GitHubError as e:
        tries += 1
        state.save(reportTries=tries, reportPending=tries < MAX_REPORT_TRIES)
        say(f'{name}: the report issue could not be written: {e}; ' +
            (f'the next tick tries the issue again ({MAX_REPORT_TRIES - tries} more today)' if tries < MAX_REPORT_TRIES
             else 'no more tries today'))
        return 1
    told(store, state)                         # before the marker: a stop between them sends the same report again
    state.save(issue=number, reportPending=False, reportTries=0)
    say(f'{name}: {state.count("findings")} finding(s); report {project["reportRepo"]}#{number} ({how})')
    return 0


def _number(text):
    n = int(text)
    if n <= 0:
        raise ValueError('not a number above 0')
    return n


def _sha(text):
    if not re.fullmatch('[0-9a-f]{40}', text):
        raise ValueError('not a full commit id')
    return text


def main(argv, gh_factory=report.GitHub):
    import argparse
    parser = argparse.ArgumentParser(prog='gardener', description=__doc__.split('\n\n')[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--project')
    r.add_argument('--dry-run', action='store_true')
    r.add_argument('--force', action='store_true')
    r.add_argument('--timer', action='store_true')
    sub.add_parser('check')
    b = sub.add_parser('brief')
    b.add_argument('--project', required=True)
    lg = sub.add_parser('ledger').add_subparsers(dest='action', required=True)
    imp = lg.add_parser('import-rescued')
    imp.add_argument('--dir', required=True, help='folder containing the rescued measured files')
    imp.add_argument('--host', default='rescued', help='host label for imported rows')
    imp.add_argument('--ledger', default='~/.local/state/measurement-history', help='target ledger directory')
    imp.add_argument('--apply', action='store_true', help='write into --ledger (default is dry-run in memory)')
    imp.add_argument('--json', action='store_true')
    st = lg.add_parser('status')
    st.add_argument('--ledger', default='~/.local/state/measurement-history')
    st.add_argument('--json', action='store_true')
    acts = sub.add_parser('repair').add_subparsers(dest='what', required=True)
    for what in ('ask', 'list', 'set', 'fixed', 'release'):
        a = acts.add_parser(what)
        a.add_argument('--project', required=True)
        if what in ('set', 'fixed', 'release'):
            a.add_argument('key')
        if what in ('ask', 'fixed'):
            a.add_argument('--pr', type=_number, required=True)
        if what == 'ask':
            a.add_argument('--head', type=_sha, required=True)
            a.add_argument('--follower', action='append')
            a.add_argument('--thread')
        elif what == 'list':
            a.add_argument('--all', action='store_true')
        elif what == 'set':
            a.add_argument('--owner')
            a.add_argument('--issue', type=int)
    args = parser.parse_args(argv)
    if args.cmd == 'ledger':
        from gardener import ledger, ledger_collect
        if args.action == 'import-rescued':
            try:
                res = ledger_collect.import_rescued_measured(
                    args.dir, host=args.host, ledger_dir=args.ledger, dry_run=not args.apply,
                )
            except (FileNotFoundError, ValueError, OSError) as e:
                print(f'gardener ledger: {e}', file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(res, indent=2, sort_keys=True))
            else:
                mode = 'dry-run' if res['dryRun'] else 'imported'
                say(f'{mode}: {res["rowsAdded"]} rows from {len(res["files"])} files '
                    f'({res["duplicateLinesPreserved"]} duplicate lines preserved, {res["invalidRows"]} invalid, '
                    f'{res["summary"]["hours"]} hour buckets, ~{res["estimatedDbBytes"]} B, {res["cpuSeconds"]:.3f}s CPU)')
            return 0
        try:
            db = ledger.database(os.path.expanduser(args.ledger), read_only=True)
            try:
                res = ledger.summarize(db)
            finally:
                db.close()
        except (FileNotFoundError, ValueError, OSError) as e:
            print(f'gardener ledger: {e}', file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2, sort_keys=True))
        else:
            say(f'ledger: {res["expected"]} expected sources, {res["hours"]} hours, {res["rows"]} rows, '
                f'{res["jobs"]["total"]} jobs, {res["agents"]["total"]} agents, {res["gaps"]} gaps')
        return 0
    try:
        cfg = config.load()
    except config.MachineFileError as e:
        print(f'gardener: config refused: {e}', file=sys.stderr)
        return 2
    projects = cfg['projects']
    if args.cmd == 'check':
        for p in projects:
            say(f'{p["name"]}: report to {p["reportRepo"] or "(the state folder only)"}, '
                + (f'after {p["schedule"]}' if p['schedule'] else 'any time of day')
                + (f' in {p["quietHours"]}' if p['quietHours'] else '')
                + (f', model {p["model"]["model"]}' if p['model'] else '')
                + (', pulls its root first' if p['pull'] else ''))
            if p['checksFile']:
                say(f'  checks: {p["repo"]}:{p["checksFile"]}, read from its default branch on each run')
            for c in p['checks']:
                say(f'  {c["id"]}: {c["name"] or c["path"]}' + (' (fix)' if c['fix'] else '')
                    + (f', timeout {c["timeoutSeconds"]} s' if c['timeoutSeconds'] else ''))
        return 0
    if args.project is not None:
        projects = [p for p in projects if p['name'] == args.project]
        if not projects:
            print(f'gardener: no project {args.project!r} in the config', file=sys.stderr)
            return 2
    t = now()
    if args.cmd == 'repair':
        return repair(cfg, projects[0], args, t, gh_factory)
    if args.cmd == 'brief':
        p = projects[0]
        folder = os.path.join(config.expand(cfg['stateDir']), p['name'])
        print(brief.render(p, State(folder), repairs.Store(folder), t, folder, p['brief']['rules'],
                           p['brief']['files']), end='')
        return 0
    code = 0
    for p in projects:
        try:
            code |= run_project(cfg, p, args, t, gh_factory)
        except Exception as e:               # anything (a broken state folder, MemoryError) never stops the others
            say(f'{p["name"]}: failed: {type(e).__name__}: {e}')
            code = 1
    return code
