"""The claims of one project on this machine: <state>/<project>/claims/<session>.json, one per session, and one lock.

<state> is $XDG_STATE_HOME/playtest-web, else ~/.local/state/playtest-web, of the user T3 runs as. Every step and
the supervisor change a claim only while they hold the project's lock, so two steps at once (a T3 that crashed while
a step ran, then a release) never both act. Records are written to a temporary file and renamed into place: a stop
half-way leaves the old record or the new one, never a torn one.
"""
import contextlib, fcntl, json, os, re, time

SESSION = re.compile(r'^pt_[a-z2-7]{10}$')
LOCK_SECONDS = 30.0


class Busy(Exception):
    pass


def root(env):
    base = env.get('XDG_STATE_HOME') or os.path.join(env.get('HOME') or os.path.expanduser('~'), '.local', 'state')
    if not os.path.isabs(base):
        raise ValueError(f'the state folder {base!r} is not a full path')
    return os.path.join(base, 'playtest-web')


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
        fd = os.open(os.path.join(self.dir, 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            end = time.monotonic() + seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise Busy(f'another playtest-web step of this project held its lock for {seconds:.0f}s')
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def path(self, session):
        return os.path.join(self.claims, f'{session}.json')

    def log(self, session):
        return os.path.join(self.logs, f'{session}.log')

    def read(self, session):
        """The session's record, or None (none, or one that does not read: a hand edit; treated as no claim)."""
        try:
            with open(self.path(session), encoding='utf-8') as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return None
        return rec if isinstance(rec, dict) and rec.get('session') == session else None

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
