"""Strays: a `t3 serve` on this home that the boot service did not start, and the SSH clients that start them.

A T3 desktop app connected over SSH (upstream's remote launch, packages/ssh/src/tunnel.ts) tunnels to the T3 port
on this machine. When that port goes down it runs, on this machine, `run-t3.sh serve --host 127.0.0.1 --port <p>
--base-dir <home>` (the runner execs the app's own `t3`, or `node <script>`), detached with nohup. Clients from t3
0.1.10 on wait while upstream's update marker is valid or the home is owned (handoff.py); an older client does
not, and starts a server of its own, of the app's build, within seconds of a stop. Such a server (a stray) can take
the home's lock and port while a switch has T3 stopped, so the switch's verify fails, and it stays after the
switch: the home is then served by a build nobody chose.

So:
- find(): a process of this user whose command is a `serve` (argv[1] or argv[2]: the runner script, the t3 binary,
  or node with its script) for this home (`--base-dir`, else its T3CODE_HOME, else ~/.t3 for a binary named t3),
  and whose cgroup is not the boot service's unit (nor the kit's own unit). Found by cgroup and home, never by
  build or name alone: the boot service's own `t3 serve` is in t3code.service and is never one.
- check refuses while one runs (it names pid and command, and the fix), and while SSH sessions of this user hold
  connections to the T3 port (they may launch one), unless the owner passes --ssh-clients-ok.
- Watch: from just before a switch's (or copy's) stop until its verify or restart (and its way back) ends, a
  stray that comes up is stopped (SIGTERM, SIGKILL after TERM_WAIT) through a pidfd, so a pid reused in between is
  never signalled; the run journals each one at its next step. One that keeps coming back (COMEBACK_LIMIT stops)
  ends the run the normal way back. Where there is no pidfd (Linux before 5.3) a stray is never signalled: it is
  recorded as 'unpinned' and the verify's foreign-server backstop fails the switch.
- A process in another mount namespace (a container) sees other paths: its home is compared by the path it names,
  so one there is only found when that path is this home on this machine too.

Names only: pids, users and commands; never an address.
"""
import contextlib, datetime, os, pwd, select, signal, sys, threading, time

from golive import handoff, osadapter

NET_TCP = ('/proc/net/tcp', '/proc/net/tcp6')  # tests only change these
PROC = '/proc'                                 # tests only change it
TERM_WAIT = 5.0       # seconds a stray has to exit after SIGTERM before SIGKILL (well inside FOREIGN_GRACE)
KILL_WAIT = 3.0       # seconds after SIGKILL before it counts as not stopped
POLL = 0.5            # seconds between two looks for a stray while T3 is stopped
COMEBACK_LIMIT = 3    # strays stopped in one switch before it goes back instead
SSH_COMMS = ('sshd', 'sshd-session')
_ESTABLISHED = '01'
# loopback addresses as /proc/net/tcp{,6} print them (host byte order, little-endian here)
_LOOPBACK = ('0100007F', '00000000000000000000000001000000', '0000000000000000FFFF00000100007F')


def _argv(pid):
    try:
        with open(os.path.join(PROC, str(pid), 'cmdline'), 'rb') as f:
            return [os.fsdecode(a) for a in f.read().split(b'\0')[:-1]]
    except OSError:
        return []


def _environ(pid, key):
    try:
        with open(os.path.join(PROC, str(pid), 'environ'), 'rb') as f:
            for item in f.read().split(b'\0'):
                k, _, v = item.partition(b'=')
                if k == key.encode():
                    return os.fsdecode(v)
    except OSError:
        pass
    return None


def _cwd(pid):
    try:
        return os.readlink(os.path.join(PROC, str(pid), 'cwd'))
    except OSError:
        return None


def _uid(pid):
    try:
        return os.stat(os.path.join(PROC, str(pid))).st_uid
    except OSError:
        return None


def _comm(pid):
    try:
        with open(os.path.join(PROC, str(pid), 'comm'), encoding='utf-8', errors='replace') as f:
            return f.read().strip()
    except OSError:
        return ''


def _ppid(pid):
    try:
        with open(os.path.join(PROC, str(pid), 'stat'), encoding='utf-8', errors='replace') as f:
            stat = f.read()
        return int(stat[stat.rindex(')') + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def _pids():
    try:
        return [int(n) for n in os.listdir(PROC) if n.isdigit()]
    except OSError:
        return []


def _serves_home(pid, argv, home):
    """True when argv is a `serve` for `home`: by --base-dir (relative to the process's folder), else its
    T3CODE_HOME, else ~/.t3 when the program is named t3 (upstream's default home)."""
    if 'serve' not in argv[1:3]:
        return False
    at = 1 if argv[1] == 'serve' else 2
    base = None
    for i, a in enumerate(argv[at + 1:], at + 1):
        if a == '--base-dir' and i + 1 < len(argv):
            base = argv[i + 1]
        elif a.startswith('--base-dir='):
            base = a.split('=', 1)[1]
    if base is None:
        # no --base-dir: only a program named t3 itself (upstream's launch always passes --base-dir), so another
        # tool's `serve` that inherited T3CODE_HOME (npm, mkdocs, ...) is never taken for one
        if os.path.basename(argv[0]) != 't3' or at != 1:
            return False
        base = _environ(pid, 'T3CODE_HOME')
        if base is None:
            user_home = _environ(pid, 'HOME')
            base = os.path.join(user_home, '.t3') if user_home else None
    if not base:
        return False
    if not os.path.isabs(base):
        cwd = _cwd(pid)
        if cwd is None:
            return False
        base = os.path.join(cwd, base)
    try:
        return os.path.samefile(base, home)
    except OSError:
        return False


def _outside(pid, own_unit):
    """True when the process's cgroup names neither the boot service's unit nor own_unit; False when it does or
    cannot be read (then it is not called a stray: the kit never signals what it cannot place)."""
    try:
        with open(handoff.CGROUP_OF.replace('{pid}', str(pid)), encoding='utf-8', errors='replace') as f:
            lines = f.read().splitlines()
    except OSError:
        return False
    units = {osadapter.UNIT} | ({own_unit} if own_unit else set())
    return not any(units & set(line.split(':', 2)[-1].split('/')) for line in lines)


def _is_stray(pid, home, own_unit):
    if pid == os.getpid() or _uid(pid) != os.getuid():
        return None
    argv = _argv(pid)
    if len(argv) < 2 or not _serves_home(pid, argv, home) or not _outside(pid, own_unit):
        return None
    return {'pid': pid, 'ppid': _ppid(pid), 'what': _what(argv)}


def _what(argv):
    """The command without its values (they may hold a path or an address): the program words' basenames, then
    `serve` and its flag names; only --port keeps its value."""
    at = argv.index('serve', 1)
    words = [a.partition('=')[0] if a.startswith('-') else os.path.basename(a) for a in argv[:at]] + ['serve']
    rest = iter(argv[at + 1:])
    for a in rest:
        if not a.startswith('-'):
            continue
        name, eq, value = a.partition('=')
        if name == '--port':
            value = value if eq else next(rest, '')
            words.append(f'--port {value}' if value.isdigit() else name)
        else:
            words.append(name)
    return ' '.join(words)[:200]


def find(home, own_unit=None):
    """[{'pid', 'ppid', 'what'}] of the strays on `home` now (module doc)."""
    return [s for s in (_is_stray(pid, home, own_unit) for pid in sorted(_pids())) if s is not None]


def described(found):
    return '; '.join(f'pid {s["pid"]} (parent {s["ppid"]}): {s["what"]}' for s in found)


def problem(found):
    """check's refusal for strays found now."""
    pids = ' '.join(str(s['pid']) for s in found)
    return (f'a T3 server outside {osadapter.UNIT} serves this home: {described(found)}; most likely a T3 desktop '
            f'app connected over SSH started it (its remote launch, when the T3 port was down), or it was started '
            f'by hand. Quit or disconnect that desktop app (or update it to 0.1.10 or later), then `kill {pids}`, '
            f'then {handoff.RESTART} and check again')


def _signal(fd, sig):
    """True when sent, 'gone' when the process had already exited, 'denied' when not allowed."""
    try:
        signal.pidfd_send_signal(fd, sig)
        return True
    except ProcessLookupError:
        return 'gone'
    except PermissionError:
        return 'denied'


def _wait(fds, deadline):
    """The pids of `fds` ({pid: fd}) that exited (a zombie included) by `deadline` (time.monotonic())."""
    left, done = dict(fds), set()
    while left:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            break
        p = select.poll()
        for fd in left.values():
            p.register(fd, select.POLLIN)
        ready = {fd for fd, _ in p.poll(int(timeout * 1000) + 1)}
        for pid, fd in list(left.items()):
            if fd in ready:
                done.add(pid)
                del left[pid]
    return done


def stop_all(found, home, own_unit=None):
    """Stop the strays `found` (find()) together: {pid: how}. how is 'TERM' or 'KILL' (the signal it exited on),
    'gone' (no such stray any more: nothing was sent), 'alive' (it outlived SIGKILL's wait), 'denied' (not
    allowed to signal it) or 'unpinned' (no pidfd here: it is never signalled, check names it). Each process is
    pinned first (a pidfd) and checked to be a stray after that, so a pid reused since find() is never
    signalled; all get SIGTERM at once and the ones left SIGKILL after TERM_WAIT, so a sweep of several never
    takes longer than TERM_WAIT + KILL_WAIT."""
    how, fds = {}, {}
    try:
        for s in found:
            pid = s['pid']
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                how[pid] = 'gone'
                continue
            except (OSError, AttributeError):
                how[pid] = 'unpinned'
                continue
            fds[pid] = fd
            if _is_stray(pid, home, own_unit) is None:
                how[pid] = 'gone'
        for sig, wait in ((signal.SIGTERM, TERM_WAIT), (signal.SIGKILL, KILL_WAIT)):
            sent = {}
            for pid, fd in fds.items():
                if pid in how:
                    continue
                r = _signal(fd, sig)
                if r is True:
                    sent[pid] = fd
                else:  # gone after TERM was sent: it exited on TERM
                    how[pid] = 'TERM' if r == 'gone' and sig == signal.SIGKILL else r
            for pid in _wait(sent, time.monotonic() + wait):
                how[pid] = sig.name[3:]
        for pid in fds:
            how.setdefault(pid, 'alive')
        return how
    finally:
        for fd in fds.values():
            os.close(fd)


def _hexport(field):
    addr, _, port = field.partition(':')
    try:
        return addr.upper(), int(port, 16)
    except ValueError:
        return addr, None


def _client_sockets(port, uid):
    """Inodes of established sockets of `uid` from a loopback address to the loopback T3 `port` (the client
    side: a tunnel's or a local client's)."""
    found = set()
    for path in NET_TCP:
        try:
            with open(path, encoding='ascii', errors='replace') as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[3] != _ESTABLISHED:
                continue
            local, remote = _hexport(parts[1]), _hexport(parts[2])
            if remote[1] != port or remote[0] not in _LOOPBACK or local[0] not in _LOOPBACK:
                continue
            try:
                if int(parts[7]) == uid:
                    found.add(int(parts[9]))
            except ValueError:
                continue
    return found


def ssh_clients(port):
    """SSH sessions of this user that hold connections to the T3 port (a desktop app's tunnel), or None:
    {'connections', 'sessions': [pid, ...], 'user'}. An sshd session process is not readable by its own user
    (not dumpable), so its sockets are the ones no readable process of this user owns; they count only while
    such a session runs. A readable sshd process that owns one counts too."""
    if port is None:
        return None
    uid = os.getuid()
    inodes = _client_sockets(int(port), uid)
    if not inodes:
        return None
    sessions, owned, by_ssh = [], set(), set()
    for pid in _pids():
        if _uid(pid) != uid:
            continue
        ssh = _comm(pid) in SSH_COMMS
        if ssh:
            sessions.append(pid)
        try:
            fds = os.listdir(os.path.join(PROC, str(pid), 'fd'))
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(PROC, str(pid), 'fd', fd))
            except OSError:
                continue
            if link.startswith('socket:['):
                inode = int(link[8:-1]) if link[8:-1].isdigit() else None
                if inode in inodes:
                    owned.add(inode)
                    if ssh:
                        by_ssh.add(inode)
    # read again: a connection that closed during the scan (a local client's short request, whose process was
    # gone before the scan reached it) counts no more
    still = _client_sockets(int(port), uid)
    count = len(by_ssh & still) + (len((inodes & still) - owned) if sessions else 0)
    if not count:
        return None
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = str(uid)
    return {'connections': count, 'sessions': sorted(sessions), 'user': user}


def ssh_problem(found, port):
    return (f'{found["connections"]} connection(s) to the T3 port {port} come through SSH sessions of user '
            f'{found["user"]} (sshd pids {", ".join(map(str, found["sessions"])) or "unknown"}): most likely a T3 '
            f'desktop app connected over SSH, which may start a server of its own on this home while T3 is '
            f'stopped (strays are stopped during a switch, but each one costs the run time). Quit or disconnect it, '
            f'or close those SSH sessions, and check again; or pass --ssh-clients-ok to go on with them open')


def _log(line):
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Watch:
    """A thread that stops every stray on `home` while T3 is stopped (module doc). take() hands the stops since the
    last take to the run (the journal is written from the run's own thread only); too_many is set once
    `limit` strays were stopped. close() ends the thread."""

    def __init__(self, home, own_unit=None, limit=COMEBACK_LIMIT, poll=None):
        self.home, self.own_unit, self.limit, self.poll = home, own_unit, limit, POLL if poll is None else poll
        self.stopped, self._taken, self._lock, self._end = [], 0, threading.Lock(), threading.Event()
        self._left = set()  # pids recorded as not stopped: recorded once, not at every look
        self._sweeping = threading.Lock()  # held from a look until what it stopped is recorded
        self._thread = threading.Thread(target=self._loop, name='t3-golive-strays', daemon=True)
        self._thread.start()

    def _loop(self):
        while True:
            try:
                self.sweep()
            except Exception as e:  # noqa: BLE001  (a look that failed is tried again at the next one)
                _log(f't3-golive: a look for stray servers failed: {type(e).__name__}: {e}')
            if self._end.wait(self.poll):
                return

    def sweep(self):
        with self._sweeping:
            found = find(self.home, self.own_unit)
            if not found:
                return
            how = {}
            try:
                how = stop_all(found, self.home, self.own_unit)
            finally:  # what was found is recorded even when stopping failed half-way
                for s in found:
                    if s['pid'] in self._left:
                        continue
                    # gone before a signal: it ran on the home all the same ('exited')
                    signal_ = {'gone': 'exited'}.get(how.get(s['pid'], 'gone'), how.get(s['pid'], 'gone'))
                    if signal_ not in RAN:
                        self._left.add(s['pid'])
                    record = {**s, 'signal': signal_, 'at': _now()}
                    with self._lock:
                        self.stopped.append(record)
                    # the unit log keeps it even if the run is killed before the journal does
                    _log(f't3-golive: stray pid {s["pid"]} (parent {s["ppid"]}, {s["what"]}): {signal_}')

    def settled(self):
        """Wait until a look under way has recorded what it stopped."""
        with self._sweeping:
            pass

    @property
    def too_many(self):
        with self._lock:
            return len(self.stopped) >= self.limit

    def take(self):
        with self._lock:
            new, self._taken = self.stopped[self._taken:], len(self.stopped)
        return new

    def all(self):
        with self._lock:
            return list(self.stopped)

    def why(self):
        return (f'a T3 server outside {osadapter.UNIT} came up on this home {len(self.all())} times while T3 was '
                f'stopped, and was stopped each time (most likely a T3 desktop app connected over SSH, older than '
                f'0.1.10, that starts its own server whenever the port is down): quit or disconnect it before the '
                f'next switch')

    def close(self):
        self._end.set()
        self._thread.join(TERM_WAIT + KILL_WAIT + 5)


STOPPED = ('TERM', 'KILL')
RAN = STOPPED + ('exited',)  # ran on the home and is gone now


def stopped_facts(watch):
    """The strays the watch stopped since the last take, as step facts ({} when none or no watch)."""
    new = watch.take() if watch is not None else []
    return {'straysStopped': new} if new else {}


def journal_stops(run, watch, say):
    """Journal (as a step of its own, between two steps) the strays the watch met since the last take; return
    them ([] when none)."""
    facts = stopped_facts(watch)
    if not facts:
        return []
    for s in facts['straysStopped']:
        did = (f'stopped (SIG{s["signal"]})' if s['signal'] in STOPPED else
               'gone by itself' if s['signal'] == 'exited' else f'NOT stopped ({s["signal"]})')
        say(f'a T3 server outside {osadapter.UNIT} on this home, {did}: pid {s["pid"]} (parent {s["ppid"]}): '
            f'{s["what"]}')
    with run.step('stray-stopped') as f:
        f.update(facts)
    return facts['straysStopped']


def checkpoint(run, watch, say, copied=False):
    """Between two steps of a run with T3 stopped: journal what the watch met, then raise when the run must go
    back: a stray it could not stop (it still holds the home), one that kept coming back, or (copied: the copy has
    begun and the home is not yet the target's) one that ran on the home after the copy began, whose writes the
    copy does not hold."""
    if watch is not None:
        watch.settled()
    met = journal_stops(run, watch, say)
    left = [s for s in met if s['signal'] not in RAN]
    if left:
        raise RuntimeError(f'a T3 server outside {osadapter.UNIT} on this home could not be stopped ('
                           f'{described(left)}: {", ".join(s["signal"] for s in left)}); stop it by hand: '
                           f'{problem(left)}')
    if watch is not None and watch.too_many:
        raise RuntimeError(watch.why())
    if copied and met:
        raise RuntimeError(f'a T3 server outside {osadapter.UNIT} ran on this home after the copy began '
                           f'({described(met)}), so the copy may not hold what it wrote; it was stopped. Quit or '
                           f'disconnect the T3 desktop app connected over SSH and run again')


@contextlib.contextmanager
def watching(home, own_unit=None):
    """A Watch for a guard's way back (the killed run's watch died with it); closed on the way out."""
    watch = Watch(home, own_unit)
    try:
        yield watch
    finally:
        watch.close()
