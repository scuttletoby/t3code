"""One run at a time (a lock), and a journal that says where a run got to.

The lock is a flock on <stateDir>/lock, so it dies with its holder: no stale lock, no reused pid. A changing run
holds it exclusively and writes who it is into the file; `check` holds it shared, so checks can run together but
never beside a changing run.

The journal is <stateDir>/journal.jsonl, append-only, one JSON object per line, each written and fsynced before
the step it names starts. Each line carries the sha256 of the line before it, so an edited or lost line is found.
A run is: begin, then per step "started" and "done" (with its facts, such as hashes), then end.

A run needs settling when it stopped (killed, or the machine went down) or ended with an error after its first
step started: either can leave a half-applied state. Every later run reports it, and a changing run refuses to
start until the owner puts the home right and runs `t3-golive settle` (settle()). A run that failed or was
killed before its first step changed nothing (every change is made inside a step) and needs no settling; so does
one whose every step was started with throwaway=True: such a step changes only a new folder of the run's own that
nothing uses (a copy's pre-copy, which has no manifest), what the next run does again by itself (a switch's kept old
runtime, its waiting guard, the update barrier the guard lifts), or nothing at all (a switch's verify of a target
that was already live, which only reads and records), never the home.

The rule every changing command keeps (fork #186): every change is made inside `r.step()`, and pre-checks run
before the first step. Kit code that changes something calls `r.require_step()` first, so a change outside a step
is an error instead of a run that later reads as "changed nothing". A command that stops and has undone every step
it started (each one journalled "done") raises Refused: the run ends "refused" and needs no settling.
A torn last line (killed while writing) is reported and ignored. Damage anywhere else refuses until settle moves
the journal aside; a journal written by a newer kit refuses with "update the kit".
"""
import contextlib, datetime, errno, fcntl, hashlib, json, os, pwd

JOURNAL_VERSION = 1
SETTLE_HINT = ('look at the T3 home and put it right, then run `t3-golive settle --reason "<what you did>"`')


class Busy(Exception):
    """Another golive command holds the lock."""


class WrongUser(Busy):
    """Root would make the lock or journal in a state folder that is another user's (fork #1047); a Busy, so every
    command refuses it as it refuses a held lock, and changes nothing."""


class Unfinished(Exception):
    """The last run needs settling; .run holds what the journal says about it."""

    def __init__(self, run):
        self.run = run
        super().__init__(f'{describe(run)}; {SETTLE_HINT}')


class Refused(Exception):
    """A changing run stopped on purpose and undid every step it started; nothing is half-applied."""


class Damaged(Exception):
    """The journal cannot be trusted (a line other than the last is broken, or the hash chain is cut)."""


class Newer(Damaged):
    """A line of the journal was written by a newer kit; this kit must not read or move it."""


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _paths(state_dir):
    return os.path.join(state_dir, 'lock'), os.path.join(state_dir, 'journal.jsonl')


_euid = os.geteuid   # the tests stand in for root through this


def _name(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f'uid {uid}'


def _owner_of(path):
    """The owner of path, or of the nearest folder above it that exists, and that folder."""
    here = os.path.abspath(path)
    while not os.path.lexists(here) and here != os.path.dirname(here):
        here = os.path.dirname(here)
    return os.lstat(here).st_uid, here


def as_root_problem(home, state_dir):
    """As root: why this golive command must not run (fork #1047), or None. golive acts as the T3 user (the owner of
    the T3 home): a run as root would leave its state root's (a lock, journal or guard.log the T3 user can then not
    open), also where stateDir is root's (an earlier root run made it) or is missing under a folder of root's. Only
    a T3 home of root's runs as root; then stateDir must not be another user's either (_not_roots)."""
    if _euid() != 0:
        return None
    owner, here = _owner_of(home)
    if owner == 0:
        return _not_roots(state_dir)
    name = _name(owner)
    return (f'golive runs as the T3 user, not as root: the T3 home {here} is {name}\'s, and what a run as root '
            f'writes in {state_dir} would be root\'s, so {name} could not take the lock again. Run it as {name} '
            f'(for example `sudo -u {name} t3-golive ...`); nothing was changed')


def wrong_owner(state_dir):
    """Why the kit's own files in the state folder (lock, journal, guard log) or the folder itself are not this
    user's, with the command that puts them right, or None (fork #1047: a run as root, before the kit refused it,
    left them root's, and the T3 user could then not open them)."""
    me = _euid()
    bad = []
    for name in ('', 'lock', 'journal.jsonl', 'guard.log'):
        path = os.path.join(state_dir, name) if name else state_dir
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            continue
        if st.st_uid != me:
            bad.append(f'{path} ({_name(st.st_uid)}\'s)')
    if not bad:
        return None
    return (f'not this user\'s ({_name(me)}): {", ".join(bad)}, as a run as another user (root) leaves them; '
            f'as root: `chown -R {_name(me)}: {state_dir}`, then run this again')


def _not_roots(state_dir):
    """As root: why the state folder (or, while it is missing, the nearest folder above it) is another user's, or
    None. golive runs as the T3 user: a lock or journal root made there would be root's, and that user could then
    neither take the lock nor write the journal. Refused rather than made as the folder's owner: every other file a
    run writes (the journal, guard.log, kept runtimes, the home's own files) would still be root's, so a chown of the
    lock alone would only move the failure."""
    if _euid() != 0:
        return None
    owner, here = _owner_of(state_dir)
    if owner == 0:
        return None
    name = _name(owner)
    return (f'golive runs as the T3 user, not as root: {here} is {name}\'s, and a lock or journal root made in '
            f'{state_dir} would be root\'s, so {name} could not take the lock again. Run it as {name} '
            f'(for example `sudo -u {name} t3-golive ...`); nothing was changed')


def _ensure_dir(state_dir):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def lock(state_dir, command, exclusive, wait=False, create=True):
    """Hold the kit's lock for a command; Busy when a changing run (or, for one, any command) holds it.
    wait=True blocks until the lock is free instead (a guard must not lose a recovery to another command).
    create=False (shared only; `status`, which writes nothing): no state folder or lock file is made; with no lock
    file no golive run has ever taken the lock here, so it goes on without one."""
    if exclusive and not create:
        raise ValueError('a changing run makes its lock file')
    path, _ = _paths(state_dir)
    if create:
        if why := _not_roots(state_dir) or wrong_owner(state_dir):
            raise WrongUser(why)
        try:
            _ensure_dir(state_dir)
        except PermissionError as e:   # missing, under a folder this user may not write (one of root's)
            me = _name(_euid())
            raise WrongUser(f'cannot make the state folder {state_dir} ({e.strerror}: {e.filename}); as root: '
                            f'`mkdir -p {state_dir} && chown {me}: {state_dir}`, then run this again') from None
    try:
        fd = os.open(path, (os.O_RDWR | os.O_CREAT if create else os.O_RDONLY) | os.O_CLOEXEC, 0o600)
    except FileNotFoundError:
        if create:
            raise
        fd = None
    if fd is None:
        yield
        return
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if wait else fcntl.LOCK_NB))
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise
            raise Busy(_holder_text(fd, exclusive)) from None
        if exclusive:
            os.ftruncate(fd, 0)
            os.pwrite(fd, json.dumps({'pid': os.getpid(), 'command': command, 'at': _now()}).encode(), 0)
        try:
            yield
        finally:
            if exclusive:
                os.ftruncate(fd, 0)
    finally:
        os.close(fd)  # releases the flock


def _holder_text(fd, wanted_exclusive):
    try:
        holder = json.loads(os.pread(fd, 4096, 0) or b'null')
    except ValueError:
        holder = None
    if isinstance(holder, dict) and {'command', 'pid', 'at'} <= set(holder) and _alive(holder['pid']):
        return f'another golive run is active: {holder["command"]} (pid {holder["pid"]}, since {holder["at"]})'
    # An empty lock file, or the name of a run that was killed (its name stays; the holder now is a check): a shared
    # holder, or a changing run in the instant before it wrote its name.
    if wanted_exclusive:
        return 'a golive check is running (or a run is just starting); try again when it ends'
    return 'a golive run is just starting; try again in a moment'


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, TypeError, OverflowError):
        return True
    return True


def _damaged(path, what):
    return (f'{path} {what}; the journal cannot be trusted. Read it to see where the last run got to, put the T3 '
            'home right, then run `t3-golive settle --reason "<what you did>"`: it moves this journal aside '
            '(journal.jsonl.damaged-<time>) and the next run starts a new one')


def read(state_dir):
    """All runs in the journal, oldest first: [{id, command, pid, began, steps: [...], end, settled}], and a note
    when the last line is torn. Raises Newer (a newer kit wrote it) or Damaged."""
    _, path = _paths(state_dir)
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except FileNotFoundError:
        return [], None
    lines = data.split(b'\n')
    tail = lines.pop()  # b'' when the file ends with a newline
    runs, by_id, prev, note = [], {}, '', None
    for n, raw in enumerate(lines, 1):
        try:
            rec = json.loads(raw)
        except ValueError:
            rec = None
        v = rec.get('v') if isinstance(rec, dict) else None
        if type(v) is int and v > JOURNAL_VERSION:
            raise Newer(f'{path} line {n} was written by a newer go-live kit (journal version {v}, this kit reads '
                        f'{JOURNAL_VERSION}): update the kit')
        if not (isinstance(rec, dict) and rec.get('prev') == prev and v == JOURNAL_VERSION):
            raise Damaged(_damaged(path, f'line {n} is broken or out of order'))
        prev = hashlib.sha256(raw).hexdigest()
        event, rid = rec.get('event'), rec.get('run')
        if event == 'begin':
            run = {'id': rid, 'command': rec.get('command'), 'pid': rec.get('pid'), 'began': rec.get('at'),
                   'steps': [], 'end': None, 'settled': None, 'scratch': rec.get('scratch') is True}
            runs.append(run)
            by_id[rid] = run
        elif rid in by_id:
            run = by_id[rid]
            if event == 'step':
                run['steps'].append({'step': rec.get('step'), 'phase': rec.get('phase'), 'at': rec.get('at'),
                                     'data': rec.get('data')})
            elif event == 'end':
                run['end'] = {'result': rec.get('result'), 'detail': rec.get('detail'), 'at': rec.get('at')}
            elif event == 'settle':  # a later settle line keeps the build an earlier one recorded as verified
                verified = rec.get('verified') if isinstance(rec.get('verified'), str) else None
                run['settled'] = {'detail': rec.get('detail'), 'at': rec.get('at'),
                                  'verified': verified or (run['settled'] or {}).get('verified')}
        else:
            raise Damaged(_damaged(path, f'line {n} names a run that never began'))
    if tail:
        note = f'{path} ends with a torn line (a run was killed while writing); it was ignored'
    return runs, note


def needs_settling(run):
    """True when the run stopped half-way, or ended with an error, after its first step started, and the owner
    has not settled it. Killed before its first step (a copy waiting for a quiet point), it changed nothing."""
    if run['settled'] is not None or not run['steps'] or run.get('scratch') or only_throwaway(run):
        return False  # a scratch run (rehearse) changes only its own clone, which its next run throws away
    return run['end'] is None or run['end']['result'] not in ('ok', 'refused')


def only_throwaway(run):
    """True when the run started steps and every one was started with throwaway=True (see the module text)."""
    started = [s for s in run['steps'] if s['phase'] == 'started']
    return bool(started) and all((s['data'] or {}).get('throwaway') is True for s in started)


def unfinished(state_dir):
    """The last run if it needs settling, else None. Only meaningful while the caller holds the lock."""
    runs, _ = read(state_dir)
    return runs[-1] if runs and needs_settling(runs[-1]) else None


def describe(run):
    last = run['steps'][-1] if run['steps'] else None
    where = f'step "{last["step"]}" {last["phase"]} at {last["at"]}' if last else 'before its first step'
    head = f'the last run ({run["command"]}, pid {run["pid"]}, began {run["began"]})'
    if run['end'] is None:
        return f'{head} stopped half-way: {where}'
    return f'{head} ended {run["end"]["result"]} after {where}: {run["end"]["detail"]}'


class Run:
    """A changing command's run. Use journal.run(); it holds the lock and writes begin and end."""

    def __init__(self, state_dir, command):
        self.state_dir, self.command = state_dir, command
        self.id = f'{_now()}-{os.getpid()}-{os.urandom(4).hex()}'
        self._path = _paths(state_dir)[1]
        self._holds_lock = False
        self.started = {}  # this worker's durable step starts, even if a later journal read fails
        self._step = None
        self._broken = None  # the step an exception left without "done"
        # True: an interrupt or kill that is not an Exception (KeyboardInterrupt, SystemExit) leaves no end line, as a
        # SIGKILL would, so a guard waiting on this run (the switch's) puts things back; see run().
        self.hold_end = False

    @property
    def in_step(self):
        """The name of the step running now, or None."""
        return self._step

    def require_step(self, what):
        """Kit code calls this before any change: a change outside a step is an error (see the module text)."""
        if self._step is None:
            raise RuntimeError(f'{what}: a change outside a journalled step; make it inside r.step()')

    @property
    def holds_lock(self):
        """True only inside journal.run(): this run holds the kit's lock exclusively (see check.run_check)."""
        return self._holds_lock

    def _append(self, event, **fields):
        _, note = read(self.state_dir)  # Damaged stops the run before it writes
        prev = ''
        if os.path.exists(self._path):
            with open(self._path, 'rb') as f:
                body = f.read()
            if note:  # drop the torn tail so the chain goes on from the last whole line
                with open(self._path, 'r+b') as f:
                    f.truncate(body.rfind(b'\n') + 1)
                    body = body[:body.rfind(b'\n') + 1]
            whole = body.rstrip(b'\n').rsplit(b'\n', 1)[-1]
            prev = hashlib.sha256(whole).hexdigest() if whole else ''
        line = json.dumps({'v': JOURNAL_VERSION, 'prev': prev, 'run': self.id, 'at': _now(), 'event': event,
                           **fields}, sort_keys=True).encode() + b'\n'
        new = not os.path.exists(self._path)
        fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            remaining = memoryview(line)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise OSError('journal write made no progress')
                remaining = remaining[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        if new:
            _fsync_dir(self.state_dir)

    @contextlib.contextmanager
    def step(self, name, **facts):
        """Journal "started" before the body and "done" after it; the body may add facts to the dict it gets."""
        if self._step is not None:
            raise RuntimeError(f'step "{name}" inside step "{self._step}": steps do not nest')
        self._append('step', step=name, phase='started', data=facts or None)
        self.started[name] = facts
        self._step, done = name, {}
        try:
            yield done
        except BaseException:
            if not (facts or {}).get('throwaway'):  # a throwaway step changed only the run's own unused folder
                self._broken = name
            raise
        finally:
            self._step = None
        self._append('step', step=name, phase='done', data=done or None)


def _detail(error):
    """An error for the journal, with its notes (a later error while putting things right, for example)."""
    notes = ''.join(f'; {n}' for n in getattr(error, '__notes__', ()))
    return f'{type(error).__name__}: {error}{notes}'[:500]


def ended_run(state_dir, run_id):
    """Wait for a copy or switch without competing with its next command for the kit lock.

    The run holds a separate flock on the journal from before it starts its guard through the end line (or
    death). Drop that flock before doing any work, especially before taking the kit lock. Only a complete end
    line for this exact run is conclusive in an unlocked snapshot of the append-only journal. For recovery,
    including an older writer without this flock, take the kit lock and read again before changing anything.
    """
    if why := _not_roots(state_dir) or wrong_owner(state_dir):
        raise WrongUser(why)
    try:
        with open(_paths(state_dir)[1], 'rb') as f:
            fcntl.flock(f, fcntl.LOCK_SH)
        runs, _ = read(state_dir)
    except (Damaged, OSError):
        return None
    return next((r for r in reversed(runs) if r['id'] == run_id and r['end'] is not None), None)


@contextlib.contextmanager
def run(state_dir, command, may_follow=(), scratch=False):
    """Begin a changing run: take the lock (Busy), refuse a run that needs settling (Unfinished) unless its command
    is in may_follow (`back` finishes a back or switch stopped half-way), journal begin and end. An exception ends
    the run "failed" and goes on (after a started step it then needs settling); Refused after every started step is
    done ends it "refused" (no settling), except in a run that follows one: that one still needs settling until a
    run ends ok. A kill leaves it with no end for the next run to report; so does an interrupt that is not an
    Exception once the run set hold_end (its guard then acts). scratch=True: every step changes only the run's own
    throwaway folder (rehearse's clone), so a stop or an error needs no settling: the next run redoes it from the
    start."""
    with lock(state_dir, command, exclusive=True), contextlib.ExitStack() as held:
        last = unfinished(state_dir)
        if last is not None and last['command'] not in may_follow:
            raise Unfinished(last)
        r = Run(state_dir, command)
        r._append('begin', command=command, pid=os.getpid(), **({'scratch': True} if scratch else {}))
        if command in ('copy', 'switch'):
            # Arm the wait before launching either guard. Its shared lock lasts only until close, never across I/O.
            f = held.enter_context(open(r._path, 'r+b'))
            fcntl.flock(f, fcntl.LOCK_EX)
        r._holds_lock = True
        try:
            try:
                if last is not None:  # until this run ends ok, the home still needs settling (a refusal too)
                    with r.step('follows', run=last['id']):
                        pass
                yield r
            except Refused as e:
                # Refused inside a step, or after a step that never reached "done", is a failure like any other.
                result = 'failed' if r._broken or last is not None else 'refused'
                r._append('end', result=result, detail=_detail(e))
                raise
            except BaseException as e:
                if r.hold_end and not isinstance(e, Exception):
                    raise  # no end line: to the journal this is a kill, and the run's guard acts on it
                r._append('end', result='failed', detail=_detail(e))
                raise
            r._append('end', result='ok', detail=None)
        finally:
            r._holds_lock = False


def settle(state_dir, reason, then=None, forward=None):
    """The owner says the home is right again (`t3-golive settle`). Holds the lock exclusively (Busy).
    Returns ('settled', run) after journalling the reason against the run that needed settling, ('moved', path)
    after moving a damaged journal aside, or (None, None) when nothing needed settling. A journal from a newer
    kit raises Newer and is left alone. Running it again changes nothing. then: called after any of these, still
    under the lock (no run can start in between), e.g. to stop what such a run left holding the home.

    forward(run): the build that run went to if T3 runs it now and it is right (back.went_forward), else None. It
    is asked for the run being settled, and its answer goes on the settle line as `verified` (status then expects
    that build). With nothing to settle, it is asked for the newest run that updated (runs that updated nothing
    in between are passed over) when that run was settled before without a verified build (a journal from a kit
    before this one, settled by hand after the owner took T3 forward): a second settle line records it, and
    ('forward', run) is returned. Older kits read that line as a plain settle (they skip fields they do not
    know)."""
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('settle needs a reason: what was done to put the T3 home right')
    with lock(state_dir, 'settle', exclusive=True):
        got = _settle(state_dir, reason, forward)
        if then is not None:
            then()
        return got


def verified_by(run):
    """The build a run verified: its settle line's, else its last verify step's that ended, else None."""
    settled = (run.get('settled') or {}).get('verified')
    if settled:
        return settled
    done = [s for s in run['steps'] if (s['step'], s['phase']) == ('verify', 'done') and isinstance(s['data'], dict)]
    return next((s['data'].get('version') for s in reversed(done) if s['data'].get('version')), None)


def _settle(state_dir, reason, forward=None):
    _, path = _paths(state_dir)
    try:
        last = unfinished(state_dir)
    except Newer:
        raise
    except Damaged:
        aside = f'{path}.damaged-{datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")}'
        if os.path.lexists(aside):
            aside = f'{aside}-{os.getpid()}'
        os.rename(path, aside)
        _fsync_dir(state_dir)
        return 'moved', aside
    if last is None:
        old = _forward_candidate(read(state_dir)[0]) if forward is not None else None
        if old is None:
            return None, None
        version = forward(old)
        if not version or version == verified_by(old):
            return None, None
        _append_settle(state_dir, old, reason, version)
        return 'forward', old
    _append_settle(state_dir, last, reason, forward(last) if forward is not None else None)
    return 'settled', last


def _forward_candidate(runs):
    """The run settle may record as gone forward: newest first, past the runs that updated nothing (a refused
    check, nothing to do, a copy that verified no build), the first that updated, when it was settled without a
    verified build. None when a newer run verified a build, or the run that updated was not settled that way."""
    for run in reversed([r for r in runs if not r.get('scratch')]):
        if verified_by(run):
            return None
        if any((s['step'], s['phase']) == ('update', 'started') for s in run['steps']):
            return run if run['settled'] is not None and not run['settled'].get('verified') else None
    return None


def _append_settle(state_dir, run, reason, verified):
    r = Run(state_dir, run['command'])
    r.id = run['id']
    r._append('settle', detail=reason[:500], **({'verified': verified} if verified else {}))
    run['settled'] = {'detail': reason[:500], 'at': None,
                      'verified': verified or (run['settled'] or {}).get('verified')}
