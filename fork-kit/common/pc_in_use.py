"""Is a shared PC free for work, or do its people use it? The one rule for everything that asks (fork-kit/pc-in-use).

A reporter sends an optional fixed rule (why) with {"v": 1, "state": "free" | "in use" | "unknown", "up": <ms>}.
`receive` turns the lines of one connection into a record file; `read` says what a record means now. Both run on the
machine that holds the file, so the PC's own clock decides nothing.

`unknown` is the answer for: no record, one that cannot be read, one older than `stale` seconds, one from before this
machine's last boot, a wall clock that jumped since the record, a line that came late (it says how the PC was, not how
it is), a line that is not one, a connection that ended. `settling` is `free` less than `settle` seconds after a real
`in use`, so a game that restarts does not flip the PC back and forth. Only a real `in use` starts that wait, and
neither a new connection nor `unknown` ends it: each record carries the last `in use` on (usedAt).
Only `in use` may stop work that runs; README.md has the table of what each state allows.
"""
import contextlib, fcntl, json, os, re, tempfile, time

FREE, IN_USE, SETTLING, UNKNOWN = 'free', 'in use', 'settling', 'unknown'
RULES = ('Clear', 'GameProcess', 'GameWindow', 'FullScreen', 'Busy', 'Direct3D', 'Presentation', 'NotPresent',
         'Locked', 'ScreenSaver', 'OtherUser', 'Unreadable')
SETTLE_S, STALE_S = 120, 60
JUMP_S = 5             # the wall clock moved this much against the time since boot: a clock jump
LATE_S = 10            # a line this much later than the quickest ones of its connection says nothing about now
DRIFT = 0.001          # two machines' clocks drift apart; far less than this
LINE_MAX = 200
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')


def boot_clock():
    """Seconds since this machine's boot, its sleep included (no wall clock change moves it)."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def boot_id():
    with open('/proc/sys/kernel/random/boot_id', encoding='ascii') as f:
        return f.read().strip()


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float('inf')


def meaning(rec, wall, boot, this_boot):
    """(state, why) of a record now. why is one short sentence for a log; it never names a program."""
    if not isinstance(rec, dict) or rec.get('v') != 1 or rec.get('state') not in (FREE, IN_USE, UNKNOWN) or \
            not all(number(rec.get(k)) for k in ('wall', 'boot', 'settle', 'stale')):
        return UNKNOWN, 'the report is not one'
    if rec.get('bootId') != this_boot:
        return UNKNOWN, 'no report since this machine started'
    age = boot - rec['boot']
    if age < 0 or age > rec['stale']:
        return UNKNOWN, f'the last report is {age:.0f} s old'
    if abs((wall - rec['wall']) - age) > JUMP_S:
        return UNKNOWN, 'the clock jumped since the last report'
    if rec['state'] != FREE:
        why = rec.get('why')
        if rec['state'] == IN_USE:
            return IN_USE, why if why in RULES else 'a game or a full-screen program is open'
        return UNKNOWN, str(why or 'the PC cannot tell')[:120]
    # A record of before usedAt has only the time its free reports began, after a game or not: nobody can tell.
    old = 'usedAt' not in rec
    used = rec.get('freeSince' if old else 'usedAt')
    if (old or used is not None) and (not number(used) or used > rec['boot']):
        return UNKNOWN, 'the report is not one'
    if used is not None and boot - used < rec['settle']:
        return SETTLING, f'closed {boot - used:.0f} s ago, free after {rec["settle"]:.0f} s'
    return FREE, rec['why'] if rec.get('why') in ('Locked', 'ScreenSaver') else 'free'


def read(path, wall=time.time, boot=boot_clock, this_boot=boot_id):
    """(state, why) now, of the record file at path. Never raises for a missing or broken file."""
    try:
        with open(path, encoding='utf-8') as f:
            rec = json.load(f)
        return meaning(rec, wall(), boot(), this_boot())
    except FileNotFoundError:
        return UNKNOWN, 'no report yet'
    except (OSError, ValueError, RecursionError) as e:
        return UNKNOWN, f'the report cannot be read ({e.__class__.__name__})'


def last_use(prev, now, wall, this_boot, stale):
    """When the PC was last really in use, on this boot's clock, by the record before this one, or None."""
    if not isinstance(prev, dict) or prev.get('v') != 1 or not all(number(prev.get(k)) for k in ('wall', 'boot')):
        return None
    # The clock of an earlier boot says nothing now: its moments are carried over by the wall clock.
    shift = 0 if prev.get('bootId') == this_boot else (now - wall) - (prev['boot'] - prev['wall'])
    wrote = prev['boot'] + shift
    if prev.get('state') == IN_USE:
        return now if now - wrote <= stale else wrote       # in use to every reader until now, or until its last line
    used = prev['usedAt'] if 'usedAt' in prev else prev.get('freeSince')
    return min(used + shift, now) if number(used) else None


class Receiver:
    """One connection's lines -> the record file. The newest connection owns the file: an older one that still hangs
    (a half-open link) can neither write over it nor mark it ended."""
    def __init__(self, path, settle=SETTLE_S, stale=STALE_S, wall=time.time, boot=boot_clock, this_boot=boot_id):
        self.path, self.settle, self.stale = path, settle, stale
        self.wall, self.boot, self.boot_id = wall, boot, this_boot()
        self.me = f'{os.getpid()}-{os.urandom(6).hex()}'
        self.rec = None         # what this connection wrote last
        self.base = self.last_boot = self.last_up = None
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)

    def late(self, up, now):
        """Whether this line took long to come: against the quickest delay of the connection, which may creep up with
        the clocks' drift. A PC clock that went back is late too."""
        delay = now - up / 1000
        back = self.last_up is not None and up < self.last_up
        if self.base is None or back:
            self.base = delay
        else:
            self.base = min(self.base + DRIFT * max(0, now - self.last_boot), delay)
        self.last_up, self.last_boot = up, now
        return back or delay - self.base > LATE_S

    def line(self, text):
        """Takes one line. False: a newer connection owns the file, so this one must end."""
        now, why, used = self.boot(), None, False
        try:
            got = json.loads(text) if len(text) <= LINE_MAX else None
        except (ValueError, RecursionError):
            got = None
        if not (isinstance(got, dict) and got.get('v') == 1 and got.get('state') in (FREE, IN_USE, UNKNOWN)
                and number(got.get('up')) and got['up'] >= 0):
            state, why = UNKNOWN, 'the PC sent a line that is not a report'
        else:
            state = got['state']
            if got.get('why') in RULES:
                why = got['why']
            used = state == IN_USE      # a late one too: it was in use a moment ago
            if self.late(got['up'], now):
                state, why = UNKNOWN, 'the report came late'
        return self.write(state, now, why, used)

    def end(self):
        """The connection is over."""
        if self.rec:
            self.write(UNKNOWN, self.boot(), 'the PC stopped reporting')

    def write(self, state, now, why, used=False):
        with self.locked():
            prev = self.before()
            if self.rec and prev.get('connection') != self.me:
                return False
            wall = self.wall()
            used_at = now if used else last_use(prev, now, wall, self.boot_id, self.stale)
            # freeSince is for the readers of before usedAt: they say free `settle` seconds after it.
            free_since = None if state != FREE else now - self.settle if used_at is None else used_at
            rec = {'v': 1, 'state': state, 'why': why, 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(wall)),
                   'wall': wall, 'boot': now, 'bootId': self.boot_id, 'usedAt': used_at, 'freeSince': free_since,
                   'settle': self.settle, 'stale': self.stale, 'connection': self.me}
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path), prefix='.' + os.path.basename(self.path))
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(rec, f)
                os.replace(tmp, self.path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        self.rec = rec
        return True

    def before(self):
        """The record in the file. Deleted or broken by hand: this connection's own last one, which it writes again."""
        try:
            with open(self.path, encoding='utf-8') as f:
                rec = json.load(f)
        except (OSError, ValueError, RecursionError):
            rec = None
        return rec if isinstance(rec, dict) else self.rec

    @contextlib.contextmanager
    def locked(self):
        fd = os.open(self.path + '.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def receive(stream, receiver, each=lambda: None):
    """Reads the reporter's lines (a binary stream) to their end. each() runs after every record written."""
    try:
        while raw := stream.readline(LINE_MAX + 2):
            text = raw.decode('utf-8', 'replace').strip()
            if not text:
                continue
            if not receiver.line(text):
                return
            each()
    finally:
        receiver.end()
        each()
