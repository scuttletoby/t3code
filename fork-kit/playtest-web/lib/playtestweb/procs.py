"""The dev server's processes, found by a mark only they carry, and its port.

Every process a claim starts (the supervisor, the dev server and whatever the dev server starts) has
PLAYTEST_WEB_CLAIM=<a random mark of that start> in its environment. Stopping and "is it running?" look for that mark
in /proc/<pid>/environ of this user's processes: never a name, a path or a pid alone, so a reused pid or another
project's server on the same machine is never touched, and a child that left the process group is still found.
"""
import os, signal, socket, time

MARK = 'PLAYTEST_WEB_CLAIM'
PROC = '/proc'                 # tests only


def _environ_has(pid, needle):
    try:
        with open(os.path.join(PROC, pid, 'environ'), 'rb') as f:
            return needle in f.read().split(b'\0')
    except OSError:              # gone, or not ours
        return False


def marked(mark, skip=()):
    """The pids (ints) of this user's processes that carry `mark`."""
    if not mark:
        return []
    needle, uid, found = f'{MARK}={mark}'.encode(), os.geteuid(), []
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
    return bool(pid) and bool(mark) and _environ_has(str(pid), f'{MARK}={mark}'.encode()) and not _zombie(pid)


def _zombie(pid):
    try:
        with open(os.path.join(PROC, str(pid), 'stat'), 'rb') as f:
            return f.read().rsplit(b')', 1)[1].split()[0] == b'Z'
    except (OSError, IndexError):
        return True


def stop(mark, grace=10.0, skip=()):
    """TERM every process with `mark`, KILL what is left after `grace` seconds. True when none is left."""
    skip = set(skip) | {os.getpid()}
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        pids = [p for p in marked(mark, skip) if not _zombie(p)]
        if not pids:
            return True
        for pid in pids:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if not [p for p in marked(mark, skip) if not _zombie(p)]:
                return True
            time.sleep(0.1)
    return not [p for p in marked(mark, skip) if not _zombie(p)]


def port_free(port):
    """Nothing listens on `port` (on any address): a bind to it works. SO_REUSEADDR, as dev servers set it: a closed
    connection's TIME_WAIT does not hold the port, a listener does."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(('0.0.0.0', port))
        except OSError:
            return False
    return True


def answers(port):
    """Something accepts a connection on 127.0.0.1:`port`."""
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=1):
            return True
    except OSError:
        return False
