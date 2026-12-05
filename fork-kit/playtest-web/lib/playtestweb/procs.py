"""The dev server's processes, found by a mark only they carry, and its port.

Every process a claim starts (the supervisor, the dev server and whatever the dev server starts) has
PLAYTEST_WEB_CLAIM=<a random mark of that start> in its environment. Stopping and "is it running?" look for that mark
in /proc/<pid>/environ of this user's processes: never a name, a path or a pid alone, so another project's server
on the same machine is never touched, and a child that left the process group is still found. A signal goes through
a handle on the process (a pidfd), taken before the mark is read again: a pid that names another process by then
(the one found ended, and its number was given out again) gets no signal.
"""
import errno, ipaddress, os, select, signal, socket, time

MARK = 'PLAYTEST_WEB_CLAIM'
PROC = '/proc'                 # tests only


def _environ_has(pid, needle):
    try:
        with open(os.path.join(PROC, str(pid), 'environ'), 'rb') as f:
            return needle in f.read().split(b'\0')
    except OSError:              # gone, or not ours
        return False


def _needle(mark):
    return f'{MARK}={mark}'.encode()


def marked(mark, skip=()):
    """The pids (ints) of this user's processes that carry `mark`."""
    if not mark:
        return []
    needle, uid, found = _needle(mark), os.geteuid(), []
    for name in os.listdir(PROC):
        if not name.isdigit() or int(name) in skip:
            continue
        try:
            if os.stat(os.path.join(PROC, name)).st_uid != uid:
                continue
        except OSError:
            continue
        if _environ_has(name, needle):
            found.append(int(name))
    return found


def is_alive(pid, mark):
    """`pid` runs and carries `mark` (so it is the process recorded, not one that got its number later)."""
    return bool(pid) and bool(mark) and _environ_has(pid, _needle(mark)) and not _zombie(pid)


def _zombie(pid):
    try:
        with open(os.path.join(PROC, str(pid), 'stat'), 'rb') as f:
            return f.read().rsplit(b')', 1)[1].split()[0] == b'Z'
    except (OSError, IndexError):
        return True


def _handle(pid):
    """A pidfd of `pid`; None where the system has none (the pid is used); False when there is no such process."""
    if not hasattr(os, 'pidfd_open') or not hasattr(signal, 'pidfd_send_signal'):
        return None
    try:
        return os.pidfd_open(pid)
    except OSError as e:
        return None if e.errno in (errno.ENOSYS, errno.EPERM) else False


def _signal(pid, mark, sig):
    """Signal `pid` if it is a live process carrying `mark`. The handle (or None, or False) of what was signalled.

    The handle is taken first, then the mark is read again: if the pid names the marked process, the handle is
    that process; if the process ended meanwhile, the handle names a process that is gone, and the signal goes
    nowhere. A pid given to a process no claim started fails the mark check and gets nothing."""
    fd = _handle(pid)
    if fd is False:
        return False
    if not _environ_has(pid, _needle(mark)) or _zombie(pid):
        if fd is not None:
            os.close(fd)
        return False
    try:
        if fd is None:
            os.kill(pid, sig)
        else:
            signal.pidfd_send_signal(fd, sig)
    except OSError:
        pass
    return fd


def _gone(pid, fd):
    """The process signalled has ended (a zombie counts: its sockets are closed). Through its handle, so a pid given
    out again meanwhile is never mistaken for it."""
    if fd is None:
        return _zombie(pid)
    p = select.poll()
    p.register(fd, select.POLLIN)
    return bool(p.poll(0))


def _lineage():
    """This process and those it descends from. A process the kit did not start carries a mark only when it descends
    from one the kit started: a T3 (or a shell) started from inside a dev server's tree inherits that claim's mark,
    and the release it runs must stop the claim's processes, never itself or T3."""
    out, pid = set(), os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        try:
            with open(os.path.join(PROC, str(pid), 'stat'), 'rb') as f:
                pid = int(f.read().rsplit(b')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return out


def stop(mark, grace=10.0, skip=()):
    """TERM every process with `mark`, KILL what is left after `grace` seconds. True when none is left. Never this
    process or one it descends from (_lineage)."""
    skip, watched = set(skip) | _lineage(), []

    def done():
        # An exiting process loses its environment before it closes its sockets: each process signalled must be
        # gone (or a zombie), and no live process may carry the mark (a child forked meanwhile carries it too).
        return all(_gone(pid, fd) for pid, fd in watched) and not marked(mark, skip)
    try:
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
            sent, end = set(), time.monotonic() + wait
            while True:
                for pid in marked(mark, skip):
                    if pid not in sent:
                        fd = _signal(pid, mark, sig)
                        if fd is not False:
                            sent.add(pid)
                            watched.append((pid, fd))
                if done():
                    return True
                if time.monotonic() >= end:
                    break
                time.sleep(0.1)
        return done()
    finally:
        for _, fd in watched:
            if fd is not None:
                os.close(fd)


def port_free(port):
    """Nothing listens on `port` (on any address, IPv4 or IPv6): a bind to it works. SO_REUSEADDR, as dev servers
    set it: a closed connection's TIME_WAIT does not hold the port, a listener does. IPv6 on its own (V6ONLY): a
    program on [::1] only (Node binds "localhost" there) holds the port as much as one on 127.0.0.1."""
    for family, address in ((socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::')):
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
        except OSError:          # no IPv6 on this host: nothing can listen there
            continue
        with s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                s.bind((address, port))
            except OSError as e:
                if family == socket.AF_INET6 and e.errno == errno.EADDRNOTAVAIL:
                    continue
                return False
    return True


def answers(port):
    """Something accepts a connection on localhost:`port` (127.0.0.1 or [::1])."""
    for address in ('127.0.0.1', '::1'):
        try:
            with socket.create_connection((address, port), timeout=1):
                return True
        except OSError:
            pass
    return False


def _address(hexed):
    """An address of /proc/net/tcp{,6}: 32-bit words in the host's order (little-endian on every Linux this runs)."""
    raw = bytes.fromhex(hexed)
    return ipaddress.ip_address(b''.join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4)))


def _listening(port):
    """(socket inode, address) of each TCP socket that listens on `port`, from this network namespace's tables."""
    found = []
    for table in ('tcp', 'tcp6'):
        try:
            with open(os.path.join(PROC, 'net', table)) as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) < 10 or f[3] != '0A':          # 0A: LISTEN
                continue
            address, _, at = f[1].partition(':')
            if int(at, 16) == port:
                found.append((int(f[9]), _address(address)))
    return found


def _sockets(pid):
    out = set()
    fds = os.path.join(PROC, str(pid), 'fd')
    try:
        names = os.listdir(fds)
    except OSError:
        return out
    for name in names:
        try:
            link = os.readlink(os.path.join(fds, name))
        except OSError:
            continue
        if link.startswith('socket:['):
            out.add(int(link[8:-1]))
    return out


def listeners(port, mark):
    """(addresses the claim's processes listen on at `port`, addresses anything else listens on there)."""
    found = _listening(port)
    if not found:
        return [], []
    ours = set()
    for pid in marked(mark):
        ours |= _sockets(pid)
    return [a for i, a in found if i in ours], [a for i, a in found if i not in ours]


def loopback(address):
    mapped = getattr(address, 'ipv4_mapped', None)
    return address.is_loopback or bool(mapped and mapped.is_loopback)
