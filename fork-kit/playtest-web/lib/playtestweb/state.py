"""The claims of one project on this machine: <state>/<project>/claims/<session>.json, one per session, and one lock.

<state> is $XDG_STATE_HOME/playtest-web, else ~/.local/state/playtest-web, of the user T3 runs as. Every step and
the supervisor change a claim only while they hold the project's lock, so two steps at once (a T3 that crashed while
a step ran, then a release) never both act. Records are written to a temporary file and renamed into place: a stop
half-way leaves the old record or the new one, never a torn one.
"""
import contextlib, fcntl, json, math, os, re, time

SESSION = re.compile(r'^pt_[a-z2-7]{10}$')
MARK = re.compile(r'^[0-9a-f]{32}$')     # secrets.token_hex(16), as start() makes it
LOCK_SECONDS = 30.0


class Busy(Exception):
    pass


def root(env):
    base = env.get('XDG_STATE_HOME') or os.path.join(env.get('HOME') or os.path.expanduser('~'), '.local', 'state')
    if not os.path.isabs(base):
        raise ValueError(f'the state folder {base!r} is not a full path')
    return os.path.join(base, 'playtest-web')


@contextlib.contextmanager
def _flock(path, seconds, what):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        end = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Busy(f'{what} held its lock for {seconds:.0f}s')
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _clean(rec, session):
    """The record with every field of the kind the steps use, or None when it is not this session's record.

    A field of the wrong kind (a hand edit, a damaged file) is put to its "nothing" value, never trusted: the expiry to
    0 (expired, so its end runs: the supervisor's and the next claim's), the port to None (it holds none), the pid to
    None. A mark not of the kit's form names no process (a mark only the kit makes can be one its processes carry; the
    supervisor of a claim whose mark changed stops its own server)."""
    if not isinstance(rec, dict) or rec.get('session') != session:
        return None

    def number(v):
        return v if type(v) in (int, float) and math.isfinite(v) else None

    def whole(v, low, high):
        return v if type(v) is int and low <= v <= high else None
    out = dict(rec)
    mark, worktree, target = rec.get('mark'), rec.get('worktree'), rec.get('target')
    out.update(mark=mark if isinstance(mark, str) and MARK.match(mark) else None,
               worktree=worktree if isinstance(worktree, str) and os.path.isabs(worktree) else None,
               target=target if isinstance(target, str) else '',
               port=whole(rec.get('port'), 1, 65535), pid=whole(rec.get('pid'), 1, 1 << 31),
               exited=whole(rec.get('exited'), -(1 << 31), 1 << 31),
               expires=number(rec.get('expires')) or 0.0, since=number(rec.get('since')))
    return out


def ports_in_use(env, project, session):
    """The ports of every claim of this user's projects on this machine, but `session`'s own of `project`: two projects
    with ranges that meet never pick the same port, even before the first server listens."""
    base, used = root(env), set()
    try:
        names = os.listdir(base)
    except FileNotFoundError:
        return used
    for name in names:
        if os.path.isdir(os.path.join(base, name, 'claims')):
            used |= {r['port'] for r in Store(env, name).all()
                     if r['port'] is not None and (name, r['session']) != (project, session)}
    return used


@contextlib.contextmanager
def ports_lock(env, seconds=LOCK_SECONDS):
    """Held (inside a project's lock, never the other way round) from a port's pick to the record that names it."""
    os.makedirs(root(env), mode=0o700, exist_ok=True)
    with _flock(os.path.join(root(env), 'ports.lock'), seconds, 'another playtest-web claim picking a port'):
        yield


class Store:
    def __init__(self, env, project):
        self.dir = os.path.join(root(env), project)
        self.claims = os.path.join(self.dir, 'claims')
        self.logs = os.path.join(self.dir, 'logs')

    def ensure(self):
        for d in (self.dir, self.claims, self.logs):
            os.makedirs(d, mode=0o700, exist_ok=True)

    @contextlib.contextmanager
    def lock(self, seconds=LOCK_SECONDS):
        self.ensure()
        with _flock(os.path.join(self.dir, 'lock'), seconds, 'another playtest-web step of this project'):
            yield

    def path(self, session):
        return os.path.join(self.claims, f'{session}.json')

    def log(self, session):
        return os.path.join(self.logs, f'{session}.log')

    def read(self, session):
        """The session's record, or None (none, or one that does not read: a hand edit; treated as no claim). Its
        fields are checked (_clean): a damaged one never reaches a step."""
        try:
            with open(self.path(session), encoding='utf-8') as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return None
        return _clean(rec, session)

    def all(self):
        try:
            names = sorted(os.listdir(self.claims))
        except FileNotFoundError:
            return []
        out = []
        for name in names:
            if name.endswith('.json') and SESSION.match(name[:-5]):
                rec = self.read(name[:-5])
                if rec is not None:
                    out.append(rec)
        return out

    def write(self, rec):
        self.ensure()
        tmp = self.path(rec['session']) + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(rec, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path(rec['session']))

    def remove(self, session):
        for p in (self.path(session), self.path(session) + '.tmp'):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(p)
