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
- Watch: from just before a switch's stop until its verify (and its way back) ends, a stray that comes up is
  stopped (SIGTERM, SIGKILL after TERM_WAIT) through a pidfd, so a pid reused in between is never signalled; the
  switch journals each one at its next step. One that keeps coming back (COMEBACK_LIMIT stops) ends the switch the
  normal way back.

Names only: pids, users and commands; never an address.
"""
import datetime, os, pwd, select, signal, threading, time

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
        base = _environ(pid, 'T3CODE_HOME')
    if base is None and os.path.basename(argv[0]) == 't3' and at == 1:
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
    return {'pid': pid, 'ppid': _ppid(pid), 'what': ' '.join(argv)[:200]}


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


def _signal(fd, pid, sig):
    try:
        if fd is not None:
            signal.pidfd_send_signal(fd, sig)
        else:
            os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False


def _exited(fd, pid, seconds):
    """True once the process has exited (a zombie included) within `seconds`."""
    if fd is not None:
        p = select.poll()
        p.register(fd, select.POLLIN)
        return bool(p.poll(int(seconds * 1000)))
    end = time.monotonic() + seconds
    while True:
        try:
            with open(os.path.join(PROC, str(pid), 'stat'), encoding='utf-8', errors='replace') as f:
                stat = f.read()
            if stat[stat.rindex(')') + 2:].split()[0] == 'Z':
                return True
        except (OSError, ValueError, IndexError):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)


def stop(pid, home, own_unit=None):
    """Stop the stray `pid`: 'TERM' or 'KILL' (the signal it exited on), 'gone' (no such stray any more: nothing
    was sent) or 'alive' (it outlived SIGKILL's wait). The process is pinned first (a pidfd) and checked to be a
    stray after that, so a pid reused since find() is never signalled."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return 'gone'
    except (OSError, AttributeError):  # no pidfd here: the check right before the signal is the guard
        fd = None
    try:
        if _is_stray(pid, home, own_unit) is None:
            return 'gone'
        for sig, wait in ((signal.SIGTERM, TERM_WAIT), (signal.SIGKILL, KILL_WAIT)):
            if not _signal(fd, pid, sig):
                return 'gone'
            if _exited(fd, pid, wait):
                return sig.name[3:]
        return 'alive'
    finally:
        if fd is not None:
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
    sessions, owned, by_ssh = [], set(), 0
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
                if inode in inodes and inode not in owned:
                    owned.add(inode)
                    by_ssh += ssh
    count = by_ssh + (len(inodes - owned) if sessions else 0)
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


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Watch:
    """A thread that stops every stray on `home` while T3 is stopped (module doc). take() hands the stops since the
    last take to the run (the journal is written from the run's own thread only); too_many is set once
    `limit` strays were stopped. close() ends the thread."""

    def __init__(self, home, own_unit=None, limit=COMEBACK_LIMIT, poll=None):
        self.home, self.own_unit, self.limit, self.poll = home, own_unit, limit, POLL if poll is None else poll
        self.stopped, self._taken, self._lock, self._end = [], 0, threading.Lock(), threading.Event()
        self._thread = threading.Thread(target=self._loop, name='t3-golive-strays', daemon=True)
        self._thread.start()

    def _loop(self):
        while True:
            try:
                self.sweep()
            except Exception:  # noqa: BLE001  (a look that failed is tried again at the next one)
                pass
            if self._end.wait(self.poll):
                return

    def sweep(self):
        for s in find(self.home, self.own_unit):
            how = stop(s['pid'], self.home, self.own_unit)
            if how != 'gone':
                with self._lock:
                    self.stopped.append({**s, 'signal': how, 'at': _now()})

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
