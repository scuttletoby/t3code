"""Is a shared PC free for work, or do its people use it? The one rule for everything that asks (fork-kit/pc-in-use).

A reporter sends an optional fixed rule (why) with {"v": 1, "state": "free" | "in use" | "unknown", "up": <ms>}.
`receive` turns the lines of one connection into a record file; `read` says what a record means now. Both run on the
machine that holds the file, so the PC's own clock decides nothing.

`unknown` counts as in use. It is the answer for: no record, one that cannot be read, one older than `stale` seconds,
one from before this machine's last boot, a wall clock that jumped since the record, a line that came late (it says
how the PC was, not how it is), a line that is not one, a connection that ended. `free` is said only after `settle`
seconds of `free` without a gap, so a game that restarts does not flip the PC back and forth.
"""
import contextlib, fcntl, json, os, re, tempfile, time

FREE, IN_USE, UNKNOWN = 'free', 'in use', 'unknown'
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
    since = rec.get('freeSince')
    if not number(since) or since > rec['boot']:
        return UNKNOWN, 'the report is not one'
    if boot - since < rec['settle']:
        return IN_USE, f'free for {boot - since:.0f} s, not yet for {rec["settle"]:.0f} s'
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


class Receiver:
    """One connection's lines -> the record file. The newest connection owns the file: an older one that still hangs
    (a half-open link) can neither write over it nor mark it ended."""
    def __init__(self, path, settle=SETTLE_S, stale=STALE_S, wall=time.time, boot=boot_clock, this_boot=boot_id):
        self.path, self.settle, self.stale = path, settle, stale
        self.wall, self.boot, self.boot_id = wall, boot, this_boot()
        self.me = f'{os.getpid()}-{os.urandom(6).hex()}'
        self.started = False
        self.free_since = None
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
        now, why = self.boot(), None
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
            if self.late(got['up'], now):
                state, why = UNKNOWN, 'the report came late'
        # A gap longer than `stale` was `unknown` to every reader: what came before it does not count as free time.
        if self.started and now - self.wrote > self.stale:
            self.free_since = None
        self.free_since = None if state != FREE else now if self.free_since is None else self.free_since
        return self.write(state, now, why)

    def end(self):
        """The connection is over."""
        if self.started:
            self.free_since = None
            self.write(UNKNOWN, self.boot(), 'the PC stopped reporting')

    def write(self, state, now, why):
        with self.locked():
            if self.started and self.owner() != self.me:
                return False
            rec = {'v': 1, 'state': state, 'why': why, 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.wall())),
                   'wall': self.wall(), 'boot': now, 'bootId': self.boot_id, 'freeSince': self.free_since,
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
        self.started, self.wrote = True, now
        return True

    def owner(self):
        try:
            with open(self.path, encoding='utf-8') as f:
                rec = json.load(f)
            return rec.get('connection') if isinstance(rec, dict) else None
        except (OSError, ValueError):
            return self.me      # deleted or broken by hand: the connection that still reports writes it again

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
