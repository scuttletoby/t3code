"""What the cleaner reads about the machine: the process list, systemd units, git, GitHub and Docker.

One rule for every reader here: no answer means keep. A reader that cannot give a full answer raises Unreadable,
and whoever asked keeps the thing it asked about. Nothing in this file changes anything, except remove_worktree,
remove_branch and remove_volume, which the engine calls after every check has passed again.
"""
import calendar, errno, fnmatch, ipaddress, json, os, pwd, re, signal, socket, stat, subprocess, time

import git_objects

UNIT_DIRS = ('/etc/systemd/system', '/run/systemd/system', '/run/systemd/transient', '/etc/systemd/user',
             '~/.config/systemd/user', '/run/user/{uid}/systemd/user', '/run/user/{uid}/systemd/transient')
GIT, GH, DOCKER = 'git', 'gh', 'docker'    # tests put stubs here
SYSTEMCTL = 'systemctl'
PR_LIMIT = 1000
PROCESS_SECONDS = 2      # the process list is read again when it is older than this
HIDDEN_PAUSE = 0.5       # seconds before the second look at the user's hidden processes (read_processes)
# Where root installs system services (_system_services): a transient unit (systemd-run) is not one of them.
SYSTEM_UNIT_DIRS = ('/etc/systemd/system', '/usr/local/lib/systemd/system', '/usr/lib/systemd/system', '/lib/systemd/system')
# The programs a system service with User= may run as its main process and hide (_system_services): an `ssh` tunnel.
# Any other hidden process of the user in a system service (cron, atd, an FTP or file server's session, an agent
# runner) is judged as before: such services start what the user asks, an agent among it.
SERVICE_TUNNELS = ('ssh',)
COMMAND_SECONDS = 120
DELETED = ' (deleted)'
PATH_IN_TEXT = re.compile(r'''/[^\s"';,=|&<>()]*''')
OID = re.compile(r'^[0-9a-f]{40}([0-9a-f]{24})?$')
LOCK_INODE = re.compile(r'^[0-9a-f]+:[0-9a-f]+:(\d+)$')
GITHUB_URL = re.compile(r'^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$', re.ASCII)
GIT_ENV_KEPT = ('GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'GIT_EXEC_PATH')


class Unreadable(Exception):
    """A fact could not be read in full. The message names what; whoever asked keeps what it asked about."""


# --- processes ---------------------------------------------------------------------------------------------------
# A word of a command line or an environment: what a session id is made of. A path splits into its parts.
WORD = re.compile(r'[A-Za-z0-9_.-]+')
# Before and after a path named inside longer text: what may stand next to a whole path, not inside a longer name.
EDGE = r'\s"\'=:;,&|()<>`'


class Proc:
    """One process of the cleaner's own user. `paths`: what it works in or has open (its working folder, its root,
    every open descriptor). `words`: the words of its command line and its environment. `argv`: a hidden process's
    arguments with boundaries intact, empty when unavailable or incomplete. `start`: when it started
    (seconds since the epoch; None when not known). `hidden`: a part of it could not be read although it is the
    user's own (a process that is not dumpable, such as gpg-agent: its open files and environment are root's to
    read). `name`: its short name (/proc/<pid>/comm). `parent`: the pid of its parent (from /proc/<pid>/stat, which
    a hidden process shows too); None when not known. `forked_by_root`: a hidden process whose ids are all this
    user's, with no capability, under a root process of the same name that started before it: code that root
    daemon chose, handed to this user (the session process of sshd; see _forked_by_root). `cgroup`: its cgroup
    (None when not known). `system_service`: the system service whose main process this hidden process is, when
    it is a known tunnel program run for this user (see _system_services); None otherwise."""

    def __init__(self, pid, name='', paths=(), words=(), start=None, hidden=False, parent=None, forked_by_root=False,
                 cgroup=None, system_service=None):
        self.pid, self.name, self.paths, self.words = pid, name, set(paths), set(words)
        self.argv = ()
        self.start, self.hidden, self.parent, self.forked_by_root = start, hidden, parent, forked_by_root
        self.cgroup, self.system_service = cgroup, system_service


class Processes:
    """`busy`: every path a process uses, and every folder above each. `locks`: the inodes with a held file lock.
    `texts`: the command lines as text, so a path with a space in it (`sh -c 'cd "/tmp/my dir"'`) is seen too.
    `words`: every word of every command line and of the environment of each process the user may read (a session
    id: `--session-id=<id>`, `CLAUDE_CODE_SESSION_ID=<id>`, or a path with it). `own`: the user's own processes,
    one Proc each (the agent-scratch rule asks which session folder each one works in). `again`: the second look
    read_processes can take (look_again); None when there is none (a list made by hand, or taken already)."""

    def __init__(self, busy=(), locks=(), texts=(), words=(), own=(), again=None):
        self.again = again
        self._take(busy, locks, texts, words, own)

    def _take(self, busy, locks, texts, words, own):
        self.busy, self.locks, self.texts = set(busy), set(locks), list(texts)
        self.plain = [text.replace('\\ ', ' ') for text in self.texts]     # a quoted space as a space, once
        self.words = set(words)
        for text in self.texts:
            self.words.update(WORD.findall(text))
        self.own = list(own)
        for one in self.own:
            self.words.update(one.words)

    def look_again(self):
        """Takes the second look at the user's hidden processes once (read_processes): True when this list changed
        to what it saw, False when there is no second look (taken already, none, or the list could not be read
        again: then the first answer stays, and a hidden process stays hidden)."""
        again, self.again = self.again, None
        if again is None:
            return False
        try:
            fresh = again()
        except Unreadable:
            return False
        self._take(fresh.busy, fresh.locks, fresh.texts, fresh.words, fresh.own)
        return True

    def names(self, word):
        """True when a process names `word` (a session id) as a whole word on its command line or in its
        environment."""
        return word in self.words

    def uses(self, path):
        """True when a process uses `path` or something in it, or a command line names it."""
        if path in self.busy:
            return True
        named = re.compile(f'(?:^|(?<=[{EDGE}]))' + re.escape(path) + f'(?=$|[/{EDGE}])')
        # The search needs the path itself in the text, and most texts do not hold it: the plain test first keeps a
        # plan of many thousand temp entries from running every expression over every command line.
        return any(path in text and named.search(text) for text in self.plain)


def ancestors(path):
    """The path and every folder above it."""
    out = []
    while True:
        out.append(path)
        parent = os.path.dirname(path)
        if parent == path:
            return out
        path = parent


def _command_paths(args, cwd):
    """Every path a command line may name: whole arguments, the value after `=`, and paths inside longer text
    (`sh -c "cd /x; ./run"`). A relative argument is read from the working folder. Too many is fine: a path named
    here is only ever kept."""
    out = []
    for arg in args:
        values = [arg] + ([arg.split('=', 1)[1]] if '=' in arg else [])
        for value in values:
            if value.startswith('/'):
                out.append(value)
            elif cwd and value and not value.startswith('-') and '\n' not in value:
                out.append(os.path.join(cwd, value))
        for text in (arg, arg.replace(':', ' ')):
            out.extend(PATH_IN_TEXT.findall(text))
    return out


def _boot_time(proc):
    try:
        with open(os.path.join(proc, 'stat')) as f:
            for line in f:
                if line.startswith('btime '):
                    return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _stat(base, boot):
    """(start, parent) of a process from /proc/<pid>/stat: when it started (seconds since the epoch, field 22) and
    its parent's pid (field 4); each None when not known."""
    try:
        with open(os.path.join(base, 'stat'), 'rb') as f:
            fields = f.read().rsplit(b')', 1)[1].split()
    except (OSError, IndexError):
        return None, None
    try:
        parent = int(fields[1])
    except (ValueError, IndexError):
        parent = None
    try:
        start = None if boot is None else boot + int(fields[19]) / os.sysconf('SC_CLK_TCK')
    except (ValueError, IndexError):
        start = None
    return start, parent


def _owner(base):
    """The effective user id of a process: the second field of `Uid:` in /proc/<pid>/status (the kernel shows it
    to every user), else the owner of /proc/<pid> (the same id on a real /proc: the kernel gives the pid folder the
    effective id; the fallback is mostly for a fake /proc without a status file). Raises OSError when the process
    has ended."""
    try:
        with open(os.path.join(base, 'status'), errors='replace') as f:
            for line in f:
                if line.startswith('Uid:'):
                    return int(line.split()[2])
    except (OSError, ValueError, IndexError):
        pass
    return os.lstat(base).st_uid


def _status(base):
    """The lines of /proc/<pid>/status as {name: [words]} (`Uid:` gives its four user ids: real, effective, saved,
    file system); {} when it cannot be read."""
    try:
        with open(os.path.join(base, 'status'), errors='replace') as f:
            return {name: rest.split() for name, _, rest in (line.partition(':') for line in f)}
    except OSError:
        return {}


def _no_caps(status):
    """True when a process holds no permitted capability (`CapPrm:` is all zero)."""
    caps = status.get('CapPrm', [])
    return len(caps) == 1 and caps[0].strip('0') == ''


def _forked_by_root(proc, one, boot):
    """True when the hidden process `one` is a root daemon's helper handed to this user in full: every user id and
    every group id of it is this user's and it holds no capability, and its parent runs as root in full (every user
    id 0), has the same short name and started no later than it (so the parent's pid was not reused since). With
    its ids and capabilities the user's, the only thing that hides it is that it is not dumpable, which a process
    that drops from root keeps until it runs a program. The short name is kept across a fork and set anew on each
    program run. So `one` is a fork of the root daemon that has run no program since, or one with the same short
    name: code the root daemon chose (sshd's session process, `sshd: <user>`, under `sshd: <user> [priv]`), not a
    program the user or an agent picked. Which daemons are trusted that far is rules.ROOT_HELPERS. False when
    anything is not known."""
    if not one.hidden or not one.name or one.parent is None or one.parent <= 1 or one.start is None:
        return False
    mine = _status(os.path.join(proc, str(one.pid)))
    if (mine.get('Uid') != [str(os.getuid())] * 4 or mine.get('Gid') != [str(os.getgid())] * 4
            or not _no_caps(mine)):
        return False
    base = os.path.join(proc, str(one.parent))
    try:
        with open(os.path.join(base, 'comm'), errors='replace') as f:
            name = f.read().strip()
    except OSError:
        return False
    started, _ = _stat(base, boot)
    return (name == one.name and started is not None and started <= one.start
            and _status(base).get('Uid') == ['0'] * 4)


def _listing(proc):
    """(pids, lock lines, socket lines) of /proc now. Raises Unreadable when one of them cannot be read."""
    try:
        pids = [name for name in os.listdir(proc) if name.isdigit()]
        with open(os.path.join(proc, 'locks')) as f:
            lock_lines = f.read().splitlines()
        with open(os.path.join(proc, 'net', 'unix')) as f:
            socket_lines = f.read().splitlines()[1:]
    except OSError as ex:
        raise Unreadable(f'{ex.filename or proc}: {ex.strerror}') from None
    return pids, lock_lines, socket_lines


def _cgroup(base):
    """The process's cgroup (the `0::` line of /proc/<pid>/cgroup, which every user may read, a process that is not
    dumpable too); None when not known (it ended, or a host without the unified hierarchy)."""
    try:
        with open(os.path.join(base, 'cgroup'), errors='replace') as f:
            for line in f:
                if line.startswith('0::'):
                    return line[3:].strip() or None
    except OSError:
        pass
    return None


def _system_unit(cgroup):
    """The system service a cgroup is the main cgroup of (`/system.slice/[<x>.slice/]<name>.service`), or None: the
    user's own services (`/user.slice/...`), scopes, and a service's own sub-cgroups (Delegate=) are none."""
    parts = (cgroup or '').split('/')
    if len(parts) < 3 or parts[0] or parts[1] != 'system.slice' or not parts[-1].endswith('.service'):
        return None
    if any(not part.endswith('.slice') for part in parts[2:-1]):
        return None
    return parts[-1]


def _installed_unit(name):
    """True when the system service `name` (or its template, `<x>@.service`) is a unit file in one of
    SYSTEM_UNIT_DIRS: written by root (only root writes there), not a transient unit someone started by hand
    (systemd-run keeps those under /run)."""
    names = [name] + ([name.split('@', 1)[0] + '@.service'] if '@' in name else [])
    return any(os.path.isfile(os.path.join(folder, one)) for folder in SYSTEM_UNIT_DIRS for one in names)


def _user_names():
    """The names a unit's User= gives this user by: its id, and its name when the user database has it."""
    names = {str(os.getuid())}
    try:
        names.add(pwd.getpwuid(os.getuid()).pw_name)
    except KeyError:
        pass
    return names


def service_main(unit):
    """(main pid, User=) of the system service `unit`, from the system manager (every user may ask it). Raises
    Unreadable when it cannot tell."""
    done = _run([SYSTEMCTL, '--system', '--no-pager', 'show', '--property=MainPID', '--property=User', '--', unit],
                'systemctl')
    if done.returncode != 0:
        raise Unreadable(f'systemctl show {unit}: {_first_line(done.stderr)}')
    values = dict(line.split('=', 1) for line in done.stdout.splitlines() if '=' in line)
    try:
        return int(values['MainPID']), values.get('User', '')
    except (KeyError, ValueError):
        raise Unreadable(f'systemctl show {unit} names no main pid') from None


def _system_services(own, show):
    """Sets `system_service` on each hidden process that is a system service's own tunnel, not an agent's: it is
    named in SERVICE_TUNNELS (`ssh`), its cgroup is the main cgroup of a system service installed by root, the
    system manager (`show`: service_main) names it that service's main process and the service's User= is this
    user. Never for any other process or service. None for every process when a readable process of the user has
    no known cgroup (it may sit in any service), and for a service that also runs a readable process of the user
    (an agent runner set up as a system service with User=: an agent's tool in it may hide). A service the system
    manager cannot tell of gives none."""
    readable = {p.cgroup for p in own if not p.hidden}
    for one in own:
        one.system_service = None
    if None in readable:
        return
    me = _user_names()
    for one in own:
        unit = _system_unit(one.cgroup) if one.hidden and one.name in SERVICE_TUNNELS else None
        if unit is None or one.cgroup in readable or not _installed_unit(unit):
            continue
        try:
            main, user = show(unit)
        except Unreadable:
            continue
        if main == one.pid and user in me:
            one.system_service = unit


class _Reading:
    """What read_processes has read so far: `paths` (every path a process uses or names), `texts`, `words`,
    `own` (the user's own processes, one Proc each) and `seen` (the pids whose working folder it could read)."""

    def __init__(self, proc):
        self.proc, self.uid, self.boot = proc, os.getuid(), _boot_time(proc)
        self.paths, self.seen, self.texts, self.words, self.own = set(), set(), [], set(), []

    def read(self, pid):
        """Reads the process `pid` (a name in /proc). Nothing when it ended."""
        base = os.path.join(self.proc, pid)
        try:
            mine = _owner(base) == self.uid
        except OSError:
            return                      # it ended
        one = Proc(int(pid))
        cwd = None
        paths = self.paths
        for name in ('cwd', 'root', 'exe'):
            try:
                target = os.readlink(os.path.join(base, name))
            except OSError as ex:
                one.hidden = one.hidden or (mine and name != 'exe' and ex.errno in (errno.EACCES, errno.EPERM))
                continue
            paths.add(target)           # its folder, root or program
            if name != 'exe':
                one.paths.add(target)
            if name == 'cwd':
                cwd = target
                self.seen.add(int(pid))
        try:
            fds = os.listdir(os.path.join(base, 'fd'))
        except OSError as ex:
            fds = []
            one.hidden = one.hidden or (mine and ex.errno in (errno.EACCES, errno.EPERM))
        for name in fds:
            try:
                target = os.readlink(os.path.join(base, 'fd', name))
            except OSError:
                continue
            paths.add(target)           # an open file
            one.paths.add(target)
        argv = ()
        try:
            with open(os.path.join(base, 'cmdline'), 'rb') as f:
                argv = f.read().decode('utf-8', 'surrogateescape').split('\0')
            args = [a for a in argv if a]
            paths.update(_command_paths(args, cwd))
            self.texts.append(' '.join(args))
            one.words.update(WORD.findall(' '.join(args)))
        except OSError:
            pass
        try:
            # Only the user's own processes show it: what an agent's tools inherit (its session id) is here.
            with open(os.path.join(base, 'environ'), 'rb') as f:
                found = WORD.findall(f.read().decode('utf-8', 'surrogateescape'))
            self.words.update(found)
            one.words.update(found)
        except OSError as ex:
            one.hidden = one.hidden or (mine and ex.errno in (errno.EACCES, errno.EPERM))
        if mine:
            if one.hidden and argv and argv[-1] == '':  # /proc terminates each argument with a NUL
                one.argv = tuple(argv[:-1])
            try:
                with open(os.path.join(base, 'comm'), errors='replace') as f:
                    one.name = f.read().strip()
            except OSError:
                pass
            one.start, one.parent = _stat(base, self.boot)
            one.cgroup = _cgroup(base)
            self.own.append(one)
        try:
            with open(os.path.join(base, 'maps'), errors='surrogateescape') as f:
                for line in f:
                    fields = line.split(None, 5)
                    if len(fields) == 6:
                        paths.add(fields[5].rstrip('\n'))
        except OSError:
            pass

    def judge(self, show):
        """What a hidden process is, from the facts around it: a root daemon's helper, a system service's tunnel."""
        for one in self.own:
            one.forked_by_root = _forked_by_root(self.proc, one, self.boot)
        _system_services(self.own, show)

    def processes(self, lock_lines, socket_lines, again=None):
        paths = set(self.paths)
        for line in socket_lines:
            fields = line.split(None, 7)
            if len(fields) == 8:
                paths.add(fields[7])
        busy = set()
        for path in paths:
            if not path.startswith('/'):
                continue
            if path.endswith(DELETED):
                path = path[:-len(DELETED)]
            path = os.path.normpath(path)
            while path not in busy:
                busy.add(path)
                path = os.path.dirname(path)
        locks = set()
        for line in lock_lines:
            for field in line.split():
                found = LOCK_INODE.match(field)
                if found:
                    locks.add(int(found.group(1)))
        return Processes(busy, locks, self.texts, self.words, self.own, again)


def read_processes(proc='/proc', me=None, sleep=time.sleep, show=None):
    """Processes for everything now running. The cleaner sees its own user's processes in full and of other users
    what the kernel shows it (usually the command line). Raises Unreadable when the list, the lock list or the
    socket list cannot be read, or the list does not even hold the cleaner itself. `show`: asks the system manager
    about a service (service_main when not given).

    The list can take a second look (Processes.look_again, #1784): a process that is starting or ending may refuse
    the read for a moment. Not every one is done by the second look: the system's crash handler (apport) hides for
    about a second, and longer while it writes a report (#3330); then the path waits for a later run (rules.HIDDEN). After
    one pause (HIDDEN_PAUSE, `sleep`) it reads every process again, the lock list and the socket list too, and
    merges the two looks: what the first look saw (paths, open files, command lines, environments, locks, sockets)
    still counts, and what changed in the pause counts too (a process that went to work in a folder, one that
    started). A hidden process that ended blocks nothing; one that can be read now is judged by what it shows (and
    what it showed before); one still hidden stays hidden. A readable process that ended stays in the list as the
    first look saw it. A pid whose start time changed is another process: it is judged by its own read, as any
    new one (a new one that hides gets no second pause and stays hidden); what the old one showed still counts as
    a path in use. So the second look only ever adds what keeps, except a hidden process that is gone."""
    me = os.getpid() if me is None else me
    show = service_main if show is None else show
    pids, lock_lines, socket_lines = _listing(proc)
    reading = _Reading(proc)
    for pid in pids:
        reading.read(pid)
    if me not in reading.seen:
        raise Unreadable(f'{proc} does not show this process ({me})')
    reading.judge(show)

    def again():
        first = {one.pid: one for one in reading.own}
        sleep(HIDDEN_PAUSE)
        now, locks_now, sockets_now = _listing(proc)
        if str(me) not in now:
            raise Unreadable(f'{proc} does not show this process ({me}) on the second look')
        reading.own = []
        for pid in now:
            reading.read(pid)
        merged = []
        for one in reading.own:
            before = first.pop(one.pid, None)
            if before is not None and before.start == one.start:     # the same process: both looks count
                one.paths |= before.paths
                one.words |= before.words
            merged.append(one)
        # Ended in the pause: a hidden one blocks nothing; a readable one stays as it was seen.
        merged += [one for one in first.values() if not one.hidden]
        reading.own = merged
        reading.judge(show)
        return reading.processes(lock_lines + locks_now, socket_lines + sockets_now)
    return reading.processes(lock_lines, socket_lines, again)


# --- mounts -------------------------------------------------------------------------------------------------------
def _unescape(field):
    """A mountinfo path: space, tab, newline and backslash are written as \\040, \\011, \\012 and \\134."""
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), field)


class Mounts:
    """`points`: every mount point of the cleaner's own mount namespace. `lines`: (mount point, device, root) of each
    of them, where root is the folder of its filesystem it shows. `sources`: (device, root) of every mount, in any
    mount namespace the cleaner may read, that shows one folder of a filesystem rather than all of it: the source of
    a bind mount (a container volume, a sandbox). `options`: {mount point: its per-mount options} (`noatime`,
    `relatime`, ...). `fstab`: the mount points /etc/fstab names, mounted now or not; None when it cannot be read.
    `whole`: (device, root) of each mount of the cleaner's own namespace that shows a whole btrfs subvolume (its
    root is its `subvol=`). A device is "major:minor" as mountinfo writes it. `ids`: (mount id, parent mount id) of
    each line of `lines`, in the same order, as mountinfo gives them; None when not known (then of several mounts on
    one point the one listed last counts as on top). `types`: the filesystem type of each line (`ext4`, `btrfs`,
    `overlay`, `fuse.bindfs`), in the same order; None when not known. `own`: the lines are this process's own
    mount namespace as the kernel gave them (read_mounts of /proc/self/mountinfo), so a folder can be checked
    against them: the mount the kernel finds it on now must be the one the list names (guard.above_refusal)."""

    def __init__(self, points=('/',), lines=(), sources=(), options=None, fstab=(), whole=(), ids=None, types=None,
                 own=False):
        self.points, self.lines, self.sources = set(points), list(lines), set(sources)
        self.whole = set(whole)
        self.ids = None if ids is None else list(ids)
        if self.ids is not None and len(self.ids) != len(self.lines):
            raise ValueError('a mount id for each mount line')
        self.types = None if types is None else list(types)
        if self.types is not None and len(self.types) != len(self.lines):
            raise ValueError('a filesystem type for each mount line')
        self.own = own
        self.fstab = None if fstab is None else {os.path.normpath(p) for p in fstab}
        self.options = {point: frozenset(opts) for point, opts in (options or {}).items()}

    def options_of(self, path):
        """The per-mount options of the deepest mount point that holds `path` (a real path, no links in it), or
        None when no known mount point holds it."""
        best = None
        for point in self.options:
            if point == '/' or path == point or path.startswith(point + '/'):
                if best is None or len(point) > len(best):
                    best = point
        return None if best is None else self.options[best]

    def holding(self, path):
        """The mount line (mount point, device, root) that `path` (a real path, no links in it) is on, or None when
        no line holds it. With mount ids, the way the kernel finds it: from the mount on `/`, into the mount that
        sits on the first mount point on the way to `path` (a mount on the same point sits on the one it hides),
        and on from there. So a mount placed beneath another or moved onto a point is read where it really is, and
        a mount on a point that a later mount above it hides is not used. When the ids do not give one answer (two
        mounts on one point on the same mount, or none on `/`), None: not knowing is not knowing. Without ids, the
        deepest mount point that is `path` or holds it, and of several on one point the last listed."""
        index = self.held(path)
        return None if index is None else self.lines[index]

    def held(self, path):
        """The index in `lines` of the line `holding` gives, or None."""
        if self.ids is not None:
            return self._holding_by_ids(path)
        best = None
        for i, line in enumerate(self.lines):
            point = line[0]
            if point == '/' or path == point or path.startswith(point + '/'):
                if best is None or len(point) >= len(self.lines[best][0]):
                    best = i
        return best

    def type_of(self, index):
        """The filesystem type of the line at `index`; None when not known."""
        return None if self.types is None else self.types[index]

    def id_of(self, index):
        """The mount id of the line at `index`; None when not known."""
        return None if self.ids is None else self.ids[index][0]

    def _holding_by_ids(self, path):
        def holds(point):
            return point == '/' or path == point or path.startswith(point + '/')
        top, under, reached = self._tree()
        # A line on the way to `path` that is not reached from the mount on `/` (its parent is not in the list, a
        # loop of parent ids, one id twice): the list does not say where it sits, so what holds `path` is not known.
        if top is None or any(holds(line[0]) and i not in reached for i, line in enumerate(self.lines)):
            return None
        current, passed = top, {top}
        while True:
            on = [i for i in under.get(self.ids[current][0], ()) if i not in passed and holds(self.lines[i][0])]
            if not on:
                return current
            nearest = min(len(self.lines[i][0]) for i in on)
            on = [i for i in on if len(self.lines[i][0]) == nearest]
            if len(on) != 1:
                return None                     # two mounts on one point sit on the same mount
            current = on[0]
            passed.add(current)

    def _tree(self):
        """(index of the mount on `/`, {parent id: indexes of the mounts on it}, indexes reached from the mount on
        `/`); the first is None when there is not exactly one, or an id is listed twice. The mount on `/` is the
        line on `/` whose parent is not in the list (or is itself)."""
        if getattr(self, '_tree_cache', None) is None:
            index = {mid: i for i, (mid, _) in enumerate(self.ids)}
            under = {}
            for i, (_, parent) in enumerate(self.ids):
                under.setdefault(parent, []).append(i)
            tops = [i for i, line in enumerate(self.lines)
                    if line[0] == '/' and (self.ids[i][1] not in index or self.ids[i][1] == self.ids[i][0])]
            top = tops[0] if len(tops) == 1 and len(index) == len(self.ids) else None
            reached, stack = set(), [] if top is None else [top]
            while stack:
                i = stack.pop()
                if i not in reached:
                    reached.add(i)
                    stack.extend(under.get(self.ids[i][0], ()))
            self._tree_cache = (top, under, reached)
        return self._tree_cache

    def shown_at(self, device, folder):
        """Every place in this mount namespace that shows the folder `folder` of the filesystem `device`: through a
        mount of that filesystem whose root is that folder or holds it, and only where no other mount hides it."""
        places = set()
        for line in self.lines:
            point, dev, root = line
            if dev != device or not root.startswith('/'):
                continue
            if root == '/' or folder == root or folder.startswith(root + '/'):
                place = os.path.normpath(os.path.join(point, os.path.relpath(folder, root)))
                if self.holding(place) == line:
                    places.add(place)
        return sorted(places)

    def on_filesystem(self, path, dev):
        """Where `path` is on its own filesystem (the root of the deepest mount holding it, plus the rest), or None
        when no mount line of that device holds it (btrfs and overlay give other device numbers than mountinfo)."""
        best = None
        for point, device, root in self.lines:
            if device == dev and (point == '/' or path == point or path.startswith(point + '/')):
                if best is None or len(point) > len(best[0]):
                    best = (point, root)
        if best is None:
            return None
        rest = os.path.relpath(path, best[0])
        return os.path.normpath(os.path.join(best[1], rest)) if rest != '.' else best[1]

    def bound(self, path, st_dev):
        """The first bind mount source that is `path` or inside it: it is shown somewhere else too, maybe in a
        container. None when there is none, or when where `path` lives on its filesystem is not known."""
        dev = f'{os.major(st_dev)}:{os.minor(st_dev)}'
        where = self.on_filesystem(path, dev)
        if where is None:
            return None
        inside = sorted(root for device, root in self.sources
                        if device == dev and (root == where or root.startswith(where.rstrip('/') + '/')))
        return inside[0] if inside else None


def _mount_lines(path, options=None, whole=None, ids=None, types=None):
    """[(mount point, device, root)] of one mountinfo file; `options`, a dict, gets {mount point: its per-mount
    options}; `whole`, a set, gets (device, root) of each mount that shows a whole btrfs subvolume; `ids`, a list,
    gets (mount id, parent mount id) of each line; `types`, a list, the filesystem type of each line. Raises
    Unreadable when it cannot be read or a line is strange."""
    try:
        with open(path, errors='surrogateescape') as f:
            lines = f.read().splitlines()
    except OSError as ex:
        raise Unreadable(f'{ex.filename or path}: {ex.strerror}') from None
    out = []
    for line in lines:
        fields = line.split(' ')
        if len(fields) < 10 or '-' not in fields[6:] or not re.match(r'^\d+:\d+$', fields[2]):
            raise Unreadable(f'{path}: a line it cannot use: {line[:80]!r}')
        if not (fields[0].isdigit() and fields[1].isdigit()):
            raise Unreadable(f'{path}: a line without its mount ids: {line[:80]!r}')
        point, root = os.path.normpath(_unescape(fields[4])), os.path.normpath(_unescape(fields[3]))
        out.append((point, fields[2], root))
        if ids is not None:
            ids.append((int(fields[0]), int(fields[1])))
        if options is not None:
            options[point] = fields[5].split(',')      # a later mount on the same point hides the earlier one
        rest = fields[fields.index('-', 6) + 1:]
        if types is not None:
            if not rest or not rest[0]:
                raise Unreadable(f'{path}: a line without its filesystem type: {line[:80]!r}')
            types.append(_unescape(rest[0]))
        if whole is not None and rest[:1] == ['btrfs'] and len(rest) >= 3:
            # The super options are split before they are unescaped: a comma in a name is written as \054.
            subvol = [os.path.normpath(_unescape(o[len('subvol='):])) for o in rest[2].split(',') if o.startswith('subvol=')]
            if subvol == [root]:
                whole.add((fields[2], root))
    return out


def read_fstab(path='/etc/fstab'):
    """The mount points /etc/fstab names (swap and `none` left out); none when there is no such file, None when it
    cannot be read."""
    try:
        with open(path, errors='surrogateescape') as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return set()
    except OSError:
        return None
    points = set()
    for line in lines:
        fields = line.split()
        if len(fields) >= 2 and not fields[0].startswith('#') and fields[1].startswith('/'):
            points.add(os.path.normpath(_unescape(fields[1])))
    return points


OWN_MOUNTINFO = '/proc/self/mountinfo'


def read_mounts(path=OWN_MOUNTINFO, proc='/proc', fstab='/etc/fstab'):
    """Every mount point, bind mounts too: a bind mount of a folder on the same filesystem has the same device
    number, so only this list shows it. Also the bind mount sources of every other mount namespace the cleaner can
    read (its own user's processes): a folder a container or a sandbox shows. Raises Unreadable when its own list
    cannot be read or does not even hold /; another process's list that cannot be read is not seen."""
    options, whole, ids, types = {}, set(), [], []
    lines = _mount_lines(path, options, whole, ids, types)
    points = {point for point, _, _ in lines}
    if '/' not in points:
        raise Unreadable(f'{path} does not name /')
    sources = {(device, root) for _, device, root in lines if root != '/'}
    seen = set()
    try:
        pids = sorted((name for name in os.listdir(proc) if name.isdigit()), key=int) if proc else []  # the same answer on any file system
    except OSError:
        pids = []
    for pid in pids:
        try:
            space = os.readlink(os.path.join(proc, pid, 'ns', 'mnt'))
        except OSError:
            continue                    # another user's process, or gone: its mounts are not seen
        if space in seen:
            continue
        seen.add(space)
        try:
            other = _mount_lines(os.path.join(proc, pid, 'mountinfo'))
        except Unreadable:
            continue
        sources.update((device, root) for _, device, root in other if root != '/')
    return Mounts(points, lines, sources, options, read_fstab(fstab), whole, ids, types, own=path == OWN_MOUNTINFO)


def own_mounts(path=OWN_MOUNTINFO):
    """This process's own mount list, read now: its lines, mount ids and types only (no other namespace, no
    fstab), for guard.above_refusal to see that the lines it used are still the kernel's. Raises Unreadable."""
    ids, types = [], []
    lines = _mount_lines(path, ids=ids, types=types)
    return Mounts({point for point, _, _ in lines}, lines, ids=ids, types=types, own=True)


def mount_id_of(fd, proc='/proc'):
    """The mount id of the open file `fd` (`mnt_id` in /proc/self/fdinfo/<fd>: the id mountinfo gives each line).
    Raises Unreadable when it cannot be read."""
    where = os.path.join(proc, 'self', 'fdinfo', str(fd))
    try:
        with open(where) as f:
            text = f.read()
    except OSError as ex:
        raise Unreadable(f'{where}: {ex.strerror}') from None
    found = re.search(r'^mnt_id:\s*(\d+)\s*$', text, re.M)
    if found is None:
        raise Unreadable(f'{where} names no mount id')
    return int(found.group(1))


# --- systemd units ------------------------------------------------------------------------------------------------
def read_units(dirs=None, home=None):
    """Every path a systemd unit file names, and every folder above each. A folder that is not there is fine; a
    unit file that cannot be read raises Unreadable."""
    if dirs is None:
        home = home or os.path.expanduser('~')
        dirs = [d.replace('~', home, 1).format(uid=os.getuid()) for d in UNIT_DIRS]
    named = set()
    for top in dirs:
        stack = [top]
        while stack:
            folder = stack.pop()
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as ex:
                raise Unreadable(f'{folder}: {ex.strerror}') from None
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    if not entry.is_file():          # a link to a unit elsewhere is read; a masked or dead one is not
                        continue
                    with open(entry.path, errors='surrogateescape') as f:
                        text = f.read(1 << 20)
                except FileNotFoundError:
                    continue
                except OSError as ex:
                    raise Unreadable(f'{entry.path}: {ex.strerror}') from None
                for path in PATH_IN_TEXT.findall(text.replace(':', ' ')):
                    path = os.path.normpath(path)
                    while path not in named:
                        named.add(path)
                        path = os.path.dirname(path)
    return named


# --- commands -----------------------------------------------------------------------------------------------------
def stop_group(proc):
    """Stop the private process group, including helpers still holding our pipes open."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_command(argv, *, timeout, capture_output, input=None, **options):
    """Like subprocess.run for captured commands. A timeout must also stop their children."""
    if capture_output:
        options.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if input is not None:
        options['stdin'] = subprocess.PIPE
    with subprocess.Popen(argv, start_new_session=True, **options) as proc:
        try:
            stdout, stderr = proc.communicate(input, timeout=timeout)
        except BaseException:
            stop_group(proc)
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def _run(argv, what, cwd=None, env=None, stdin=None):
    try:
        # Text mode would translate CR and CRLF even in Git's NUL-delimited paths.
        data = os.fsencode(stdin) if stdin is not None else None
        done = run_command(
            argv,
            cwd=cwd,
            env=env,
            input=data,
            capture_output=True,
            timeout=COMMAND_SECONDS,
            stdin=subprocess.DEVNULL if stdin is None else None,
        )
        return subprocess.CompletedProcess(done.args, done.returncode, os.fsdecode(done.stdout), os.fsdecode(done.stderr))
    except FileNotFoundError:
        raise Unreadable(f'{what} is not installed or its folder is gone') from None
    except subprocess.TimeoutExpired:
        raise Unreadable(f'{what} gave no answer in {COMMAND_SECONDS} s') from None
    except OSError as ex:
        raise Unreadable(f'{what}: {ex.strerror}') from None


def _first_line(text):
    return (text.strip().splitlines() or ['no message'])[0][:200]


# --- git ----------------------------------------------------------------------------------------------------------
def _git(cwd, args, bare, stdin):
    """Git never looks for a repository above `cwd`, takes no optional lock (so reading changes nothing), runs no
    file-system monitor and asks nothing. Only `ls-remote` may reach another machine: every other command runs with
    every transport off, so a partial clone never fetches a missing object (git 2.44 and later also read
    GIT_NO_LAZY_FETCH); a missing object stays missing, and whoever asked keeps. `bare`: `cwd` is the git directory
    itself; naming a work tree too keeps git from changing to a core.worktree that may be gone."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') or k in GIT_ENV_KEPT}
    env.update(GIT_CEILING_DIRECTORIES=os.path.dirname(cwd), GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0', LC_ALL='C')
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    offline = args[0] != 'ls-remote'
    if offline:
        env['GIT_NO_LAZY_FETCH'] = '1'
    argv = [GIT, '--no-optional-locks', '--no-pager', '-c', 'core.fsmonitor=false',
            *(['-c', 'protocol.allow=never'] if offline else []), *(['--git-dir=.', '--work-tree=.'] if bare else []), *args]
    return _run(argv, 'git', cwd, env, stdin)


def git(cwd, *args, bare=False, stdin=None):
    """The output of a git command that must succeed; Unreadable when it does not."""
    done = _git(cwd, args, bare, stdin)
    if done.returncode != 0:
        raise Unreadable(f'{args[0]}: exit {done.returncode}: {_first_line(done.stderr)}')
    return done.stdout


def git_code(cwd, *args, bare=False):
    """The exit code of a git command that answers yes (0) or no (1); Unreadable for anything else."""
    done = _git(cwd, args, bare, None)
    if done.returncode not in (0, 1):
        raise Unreadable(f'{args[0]}: exit {done.returncode}: {_first_line(done.stderr)}')
    return done.returncode


def worktree_list(cwd, bare=False):
    """`git worktree list --porcelain -z` as a list of dicts; the first is the main worktree. A flag without a value
    (bare, detached, locked) holds ''. NUL-delimited, since a path may hold any line break. Git before 2.36 has no
    `-z` there and fails: Unreadable, which keeps."""
    entries = []
    for block in git(cwd, 'worktree', 'list', '--porcelain', '-z', bare=bare).split('\0\0'):
        entry = {}
        for line in block.split('\0'):
            key, _, value = line.partition(' ')
            entry[key] = value
        if 'worktree' in entry:
            entries.append(entry)
    if not entries:
        raise Unreadable('worktree list: no worktree named')
    return entries


def _gitdir_line(folder):
    """What the `gitdir: ` line of a worktree's `.git` file names, as written (maybe a relative path); None when there
    is no such file, it cannot be read, or it is not one `gitdir: ` line."""
    dot = os.path.join(folder, '.git')
    try:
        fd = os.open(dot, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        text = os.read(fd, 4096).decode('utf-8', 'surrogateescape')
    except OSError:
        return None
    finally:
        os.close(fd)
    lines = text.splitlines()
    if len(lines) != 1 or not lines[0].startswith('gitdir: ') or not lines[0][len('gitdir: '):].strip():
        return None
    return lines[0][len('gitdir: '):].strip()


def orphaned_worktree(folder):
    """The git folder a worktree's `.git` file names, when no folder is found there: its main repository was
    removed, moved or renamed, or is on a drive that is not mounted now (orphan_doubt tells these apart). None for
    anything else: no `.git` file, one that cannot be read (that stays "could not read"), or a git folder that is
    there."""
    named = _gitdir_line(folder)
    if named is None:
        return None
    gitdir = os.path.normpath(os.path.join(folder, named))
    try:
        os.lstat(gitdir)
    except (FileNotFoundError, NotADirectoryError):
        return gitdir
    except OSError:
        return None             # cannot tell: no answer means keep, as "could not read"
    return None


# Where drives that come and go are mounted: WSL's /mnt/c, udisks' /media/<user>/<label> and /run/media/<user>/<label>.
REMOVABLE = ('/mnt', '/media', '/run/media')


def _shut(folder):
    """True when `folder` (followed, if a link) is root's and this user may not enter it (no search permission), as
    `/tmp/snap-private-tmp` or `/tmp/systemd-private-*` (#1724). Nothing in it can be reached by this user: no git
    this user runs can use a repository there, and this user cannot have moved one into it (a move needs to enter
    it) nor open it up again. False for any other user's folder, even one shut to this user: a user who shares a
    repository with this one may have renamed it and shut it, and a group this user joined since this process
    started may let this user's other logins in (#1736 review). False when the runner is root."""
    if os.geteuid() == 0:
        return False
    try:
        st = os.stat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not os.access(folder, os.X_OK, effective_ids=True)


def _read_place(place):
    """({the normalized path each worktree admin entry's `gitdir` file names: that entry}, whether a worktree list
    was there or the place is shut) of a folder that may be a clone or a bare repository. Raises Unreadable when
    something there cannot be read, except a place shut to this user (_shut), which holds nothing."""
    if _shut(place):
        return {}, True
    found, listed = {}, False
    for git_dir in (os.path.join(place, '.git'), place):
        admin = os.path.join(git_dir, 'worktrees')
        try:
            names = sorted(os.listdir(admin))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as ex:
            raise Unreadable(f'{ex.filename or admin}: {ex.strerror}') from None
        listed = True
        for name in names:
            try:
                with open(os.path.join(admin, name, 'gitdir'), errors='surrogateescape', newline='') as f:
                    named = f.read().strip()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as ex:
                raise Unreadable(f'{ex.filename}: {ex.strerror}') from None
            found.setdefault(os.path.normpath(os.path.join(admin, name, named)), os.path.join(admin, name))
    return found, listed


_UNSURE = object()


def _place_stamp(place):
    """What a move into `place` changes (#1736 round 2): (dev, inode, mtime, ctime) of `place` and of `place/.git`,
    each None when it is not there, by lstat; for one that is a symbolic link, also of what it points to (round 3: a
    `worktrees` folder moved into the target of a linked bare repository). _UNSURE when one cannot be read (it never
    matches)."""
    parts = []
    for path in (place, os.path.join(place, '.git')):
        for look in (os.lstat, os.stat):
            try:
                st = look(path)
            except (FileNotFoundError, NotADirectoryError):
                parts.append(None)
                break
            except OSError:
                return _UNSURE
            parts.append((st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns))
            if not stat.S_ISLNK(st.st_mode):
                break
    return tuple(parts)


# A folder whose mtime or ctime is this close to when it was listed may hide a change made just after. This host's
# clock is compared with the file times, which on a network filesystem come from the server's clock: one more than
# 2 s behind with times in whole seconds may let a change in the same second pass. A local /tmp has no such gap.
SETTLED_NS = 2 * 10**9


class AdminIndex:
    """The worktree admin entries of the repositories right in some folders, read once per run and kept across
    `Facts.forget` (#1736 review: with ~60k entries in /tmp, reading them all again for each of hundreds of orphaned
    worktrees, and again before each delete, took minutes). Every answer first checks what it read against what is
    there now and reads again what changed: a listed folder whose inode, mtime or ctime changed (or one of them was
    too recent to trust) is listed again, and each new or replaced entry in it is read; every place that has a
    worktree list, is shut (_shut) or could not be read is read again, and, the first time an answer looks at it after
    each `forget` (the engine forgets right before each delete's last check), every other place whose inode, mtime or
    ctime changed, or those of its `.git` (lstat, and the target of a link), is read again: a `.git`
    folder or a `worktrees` folder moved into a place that was already listed after it was read is seen before the
    delete (#1736 rounds 2 and 3). A stamp taken too soon after a change of mtime or ctime (SETTLED_NS) is never
    trusted, so that place is read again each time until it settles."""

    def __init__(self):
        self._lists = {}        # folder -> ((dev, ino, mtime_ns, ctime_ns), listed at ns, {name: inode})
        self._places = {}       # place -> {gitdir path: admin entry} or the Unreadable it raised
        self._live = set()      # places read again for every answer
        self._stamps = {}       # place -> (_place_stamp before the read, read at ns)
        self._swept = set()     # places whose stamps were checked since the last `stale` (#1736 round 3: per place, so
                                # every answer of one check checks its own folders, not only the first answer's)

    def stale(self):
        """Each place's stamp is checked again the next time an answer looks at it (Facts.forget: the last check
        before a delete), whichever answer of that check it is (#1736 round 3). About 0.6 s for 61k entries in /tmp
        (#1736 round 2), so once per place per check, not once per answer."""
        self._swept = set()

    def _read(self, place):
        stamp, at = _place_stamp(place), time.time_ns()
        try:
            found, live = _read_place(place)
        except Unreadable as ex:
            found, live = ex, True
        self._places[place] = found
        self._stamps[place] = (stamp, at)
        (self._live.add if live else self._live.discard)(place)

    def _settled(self, place):
        """True when `place` and its `.git` are as they were when it was last read, and were already then."""
        old = self._stamps.get(place)
        if old is None or old[0] is _UNSURE or old[0] != _place_stamp(place):
            return False
        return all(old[1] - max(part[2], part[3]) > SETTLED_NS for part in old[0] if part is not None)

    def _refresh(self, folder, fresh):
        """Reads `folder`'s list again when it may have changed, and the places in it that are new or replaced
        (into `fresh`). Raises Unreadable when it cannot be listed."""
        old = self._lists.get(folder)
        try:
            st = os.stat(folder)
            stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)    # ctime: an mtime set back (cp -a)
            if old is not None and old[0] == stamp and old[1] - max(st.st_mtime_ns, st.st_ctime_ns) > SETTLED_NS:
                return
            at = time.time_ns()
            with os.scandir(folder) as it:
                now = {entry.name: entry.inode() for entry in it}
        except (FileNotFoundError, NotADirectoryError):
            stamp, at, now = None, 0, {}
        except OSError as ex:
            raise Unreadable(f'{ex.filename or folder}: {ex.strerror}') from None
        before = old[2] if old is not None else {}
        for name in before.keys() - now.keys():
            self._places.pop(os.path.join(folder, name), None)
            self._live.discard(os.path.join(folder, name))
        for name, inode in now.items():
            if before.get(name) != inode or os.path.join(folder, name) not in self._places:
                self._read(os.path.join(folder, name))
                fresh.add(os.path.join(folder, name))
        self._lists[folder] = (stamp, at, now)

    def entry(self, there, folders, target):
        """The first admin entry, in `there` itself (read now) or in the places right in `folders` (in order, each
        sorted by name), whose `gitdir` names `target`. None when there is none. Raises Unreadable when a folder
        or place that is there cannot be read, before an entry is found."""
        wanted = {os.path.normpath(target), os.path.realpath(target)}
        fresh = set()
        for folder in folders:
            self._refresh(folder, fresh)
        for folder in folders:
            for name in sorted(self._lists[folder][2]):
                place = os.path.join(folder, name)
                if place not in fresh and (place in self._live or not (place in self._swept or self._settled(place))):
                    self._read(place)
                self._swept.add(place)
        found, _ = _read_place(there)
        for path in sorted(wanted & found.keys()):
            return found[path]
        for folder in folders:
            for name in sorted(self._lists[folder][2]):
                found = self._places[os.path.join(folder, name)]
                if isinstance(found, Unreadable):
                    raise found
                for path in sorted(wanted & found.keys()):
                    return found[path]
        return None


def orphan_doubt(folder, gone, mounts, roots=(), index=None):
    """Why the worktree `folder`, whose git folder `gone` is not there (orphaned_worktree), may still have one
    somewhere: its HEAD, index and reflog, maybe a commit only that folder names. None only when it is provably
    orphaned (#519):
    - its `.git` file names the git folder by a full path (a relative one breaks when the worktree is moved);
    - the deepest part of that path that is there is a real folder (no link, broken or not, on the way), on the
      worktree's own filesystem, and is no mount point, so the path is not on a drive that is not mounted now (one
      /etc/fstab names, or one under REMOVABLE with nothing mounted there);
    - no repository in that folder, in the folders right in it or right in `roots` (the configured repository
      folders) has a worktree entry that names this worktree: the repository was not renamed or moved there
      (`index`, the run's AdminIndex, reads those folders once per run).
    Raises Unreadable when something it must read cannot be read."""
    named = _gitdir_line(folder)
    if named is None:
        return 'its .git file cannot be read again'
    if not os.path.isabs(named):
        return f'its .git file names its git folder by a relative path ({named}): the worktree may have been moved'
    there = gone
    while True:
        there = os.path.dirname(there)
        try:
            st = os.lstat(there)
            break
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as ex:
            raise Unreadable(f'{ex.filename or there}: {ex.strerror}') from None
    if stat.S_ISLNK(st.st_mode):
        return f'{there} is a symbolic link to what is not there now (a broken link)'
    if not stat.S_ISDIR(st.st_mode):
        return f'{there} is not a folder'
    if os.path.realpath(there) != there:
        return f'{there} is reached through a link'
    try:
        own = os.lstat(folder)
    except OSError as ex:
        raise Unreadable(f'{ex.filename or folder}: {ex.strerror}') from None
    if st.st_dev != own.st_dev:
        return f'{there} is on another filesystem than the worktree'
    if there in mounts.points:
        return f'{there} is a mount point: what is mounted there may not be what was'
    if mounts.fstab is None:
        return 'could not read /etc/fstab: a drive it names may not be mounted now'
    inside = lambda path, top: path == top or path.startswith(top.rstrip('/') + '/')
    for point in sorted(mounts.fstab):
        if point not in mounts.points and inside(gone, point):
            return f'{point} is in /etc/fstab and is not mounted now'
    holder = max((p for p in mounts.points if inside(there, p)), key=len, default='/')
    for top in REMOVABLE:
        if inside(gone, top) and not (holder != top and inside(holder, top)):
            return f'{gone} is under {top}, where drives are mounted, and no drive is mounted there now'
    folders = [there, *sorted(set(roots) - {there})]
    entry = (index or AdminIndex()).entry(there, folders, os.path.join(folder, '.git'))
    if entry is not None:
        return f'{entry} still names it: the repository was moved or renamed (git worktree repair there)'
    return None


def origin_url(cwd):
    """remote.origin.url as the repository's own config has it (no insteadOf rewrite); '' when it has none."""
    url = ''
    for entry in git(cwd, 'config', '--local', '--null', '--list').split('\0'):
        key, _, value = entry.partition('\n')
        if key == 'remote.origin.url':
            url = value
    return url


def reflog(cwd, *what):
    """Every commit a reflog names: of HEAD (this worktree's own), or of e.g. --branches."""
    return sorted({line for line in git(cwd, 'log', '-g', '--format=%H', *what).split() if OID.match(line)})


def remote_refs(cwd, remote, *only, bare=False):
    """{ref: oid} of what `remote` has right now (`git ls-remote`, `only` e.g. --heads --tags): a live answer, not
    the clone's remote-tracking refs, which go stale. A peeled tag is its own entry (refs/tags/v1^{})."""
    refs = {}
    for line in git(cwd, 'ls-remote', *only, remote, bare=bare).splitlines():
        oid, tab, ref = line.partition('\t')
        if not OID.match(oid) or not tab or not ref:
            raise Unreadable(f'ls-remote: a line it cannot use: {line[:80]!r}')
        refs[ref] = oid
    if not refs:
        raise Unreadable('ls-remote: no refs')
    return refs


def default_branch(cwd, remote='origin'):
    """The branch `remote`'s HEAD names right now (`git ls-remote --symref`): on GitHub, the default branch."""
    for line in git(cwd, 'ls-remote', '--symref', remote, 'HEAD').splitlines():
        if line.startswith('ref: refs/heads/') and line.endswith('\tHEAD'):
            return line[len('ref: refs/heads/'):-len('\tHEAD')]
    raise Unreadable(f'ls-remote: {remote} named no default branch')


def local_tags(cwd, bare=False):
    """{refs/tags/name: oid} of this repository's own tags (an annotated tag: the tag object)."""
    tags = {}
    for line in git(cwd, 'for-each-ref', '--format=%(objectname) %(refname)', 'refs/tags', bare=bare).splitlines():
        oid, _, ref = line.partition(' ')
        if not OID.match(oid) or not ref.startswith('refs/tags/'):
            raise Unreadable(f'for-each-ref: a line it cannot use: {line[:80]!r}')
        tags[ref] = oid
    return tags


def local_branches(cwd):
    """{name: oid} of the repository's own branches (refs/heads). A branch that is a symbolic ref is left out: it
    names another branch and is no branch of its own."""
    branches = {}
    for line in git(cwd, 'for-each-ref', '--format=%(objectname)%09%(symref)%09%(refname)', 'refs/heads').splitlines():
        oid, symref, ref = (line.split('\t') + ['', ''])[:3]
        if not OID.match(oid) or not ref.startswith('refs/heads/'):
            raise Unreadable(f'for-each-ref: a line it cannot use: {line[:80]!r}')
        if not symref:
            branches[ref[len('refs/heads/'):]] = oid
    return branches


def remotes(cwd, bare=False):
    """The names of the remotes in the repository's own config that have a URL."""
    out = set()
    for entry in git(cwd, 'config', '--local', '--null', '--list', bare=bare).split('\0'):
        key, _, value = entry.partition('\n')
        if key.startswith('remote.') and key.endswith('.url'):
            out.add(key[len('remote.'):-len('.url')])
    return sorted(out)


def remote_urls(cwd, remote, bare=False):
    """Every URL of `remote` as git uses it: each url and pushurl after the user's url.<x>.insteadOf and
    pushInsteadOf rules (`git remote get-url`). `ls-remote` asks the first; a push may go to any."""
    urls = []
    for push in ([], ['--push']):
        urls += [u for u in git(cwd, 'remote', 'get-url', *push, '--all', remote, bare=bare).splitlines() if u]
    if not urls:
        raise Unreadable(f'remote get-url: {remote} has no URL')
    return urls


# Names and addresses that are this machine. A remote there may be what is being deleted, or next to go.
LOCAL_HOSTS = ('localhost', 'localhost.localdomain', 'ip6-localhost', 'ip6-loopback')
SCHEME = re.compile(r'^([A-Za-z][A-Za-z0-9+.-]*)://(?:[^@/?#]*@)?(\[[^\]/]*\]|[^:/?#]*)')
SCP = re.compile(r'^(?:[^@/:]*@)?(\[[^\]/]*\]|[^:/\[]+):')


def this_machine(host):
    host = host.strip('[]').lower().rstrip('.')
    if not host or host in LOCAL_HOSTS or host.endswith('.localhost'):
        return True
    try:
        address = ipaddress.ip_address(host.split('%')[0])
        return address.is_loopback or address.is_unspecified
    except ValueError:
        pass
    name = socket.gethostname().lower()
    return host in (name, name.split('.')[0])


def elsewhere(url):
    """True for a remote on another machine (https://, ssh://, git@host:path). A folder on this machine, a file://
    URL, a remote helper (transport::address) or a host that is this machine (localhost, 127.0.0.1, ::1, its own
    name) may be what is being deleted, so what it has does not count as pushed."""
    if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*::', url):
        return False
    found = SCHEME.match(url)
    if found:
        return found.group(1).lower() != 'file' and not this_machine(found.group(2))
    found = SCP.match(url)
    return bool(found) and not this_machine(found.group(1))


def lonely(cwd, positive, negative, bare=False):
    """The first commit reachable from `positive` (revisions or options) and from nothing in `negative`; '' when
    there is none. Everything goes through standard input, so the lists may be long."""
    lines = [*positive, '--not', *negative]
    return git(cwd, 'rev-list', '--max-count=1', '--stdin', stdin='\n'.join(lines) + '\n', bare=bare).strip()


def github_commit(repo, oid):
    """A pull request may have moved or fallen off the list. Ask for the exact object, even after branch deletion."""
    if not OID.fullmatch(oid) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise Unreadable('GitHub: invalid repository or commit')
    done = _run([GH, 'api', '--hostname', 'github.com', f'repos/{repo}/git/commits/{oid}'], 'GitHub (gh)')
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        raise Unreadable(f'GitHub: no commit answer for {oid[:10]}') from None
    if isinstance(answer, dict):
        if done.returncode and answer.get('status') in ('404', '422'):
            return False
        if not done.returncode and answer.get('sha') == oid:
            return True
    raise Unreadable(f'GitHub: could not confirm {oid[:10]}')


def unconfirmed(cwd, has, github, bare=False):
    """Exclude each confirmed tip and its ancestors, then check for independent local work in any ref or log."""
    while True:
        alone = lonely(cwd, ['--all', '--reflog'], has, bare)
        if not alone or not github or not github_commit(github, alone):
            return alone
        if alone in has:
            raise Unreadable('rev-list: returned an excluded commit')
        has.append(alone)


class Untouched(Unreadable):
    """A delete that was refused before anything was removed."""


def remove_worktree(common_dir, path):
    """`git worktree remove`, never with --force: git itself refuses a worktree with changed or untracked files,
    and then removes nothing (Untouched)."""
    done = _git(common_dir, ('worktree', 'remove', path), True, None)
    if done.returncode != 0:
        # git checks everything before it removes a file and stops with exit 128 (fatal) when a check fails; a
        # failure while removing says "failed to delete", and a killed git has no exit code of its own.
        refused = done.returncode == 128 and 'failed to delete' not in done.stderr
        raise (Untouched if refused else Unreadable)(f'worktree: exit {done.returncode}: {_first_line(done.stderr)}')


def symbolic_refs(cwd):
    """{ref: the ref it points at} of every symbolic ref of the repository (`git symbolic-ref`), such as a branch
    that is only another name of a branch."""
    out = {}
    for line in git(cwd, 'for-each-ref', '--format=%(refname)%09%(symref)').splitlines():
        ref, _, target = line.partition('\t')
        if not ref:
            raise Unreadable(f'for-each-ref: a line it cannot use: {line[:80]!r}')
        if target:
            out[ref] = target
    return out


def branch_config(cwd, branch):
    """[(key, value)] of the repository's own config section of the branch, `branch.<name>.*` (its upstream)."""
    head = 'branch.' + branch + '.'
    out = []
    for entry in git(cwd, 'config', '--local', '--null', '--list').split('\0'):
        key, _, value = entry.partition('\n')
        if key.startswith(head) and '.' not in key[len(head):]:
            out.append((key, value))
    return out


def remove_branch(cwd, branch, oid):
    """Deletes the local branch (and its reflog) with `git update-ref -d` only while it still points at `oid`, the
    commit the last check judged: a branch that moved since is left as it is (Untouched, exit 1). Then its config
    section (`branch.<name>.*`, its upstream), as `git branch -d` does, but only while it is the section of the
    branch just deleted: when a branch of that name is there again, or the section changed after it was read before
    the delete, the section is the new branch's and stays."""
    try:
        before = branch_config(cwd, branch)
    except Unreadable as ex:
        raise Untouched(f'its config section: {ex}: nothing removed') from None
    done = _git(cwd, ('update-ref', '--no-deref', '-d', 'refs/heads/' + branch, oid), False, None)
    if done.returncode != 0:
        refused = done.returncode == 1  # expected oid
        raise (Untouched if refused else Unreadable)(f'update-ref: exit {done.returncode}: {_first_line(done.stderr)}'
                                                     + (': nothing removed' if refused else ''))
    try:
        again = git_code(cwd, 'show-ref', '--verify', '--quiet', 'refs/heads/' + branch) == 0
        if not before or again or branch_config(cwd, branch) != before:   # none, or a new branch's
            return
    except Unreadable as ex:
        raise Unreadable(f'the branch is deleted; its config section branch.{branch} stays: {ex}') from None
    done = _git(cwd, ('config', '--local', '--remove-section', 'branch.' + branch), False, None)
    if done.returncode != 0 and 'no such section' not in done.stderr:
        raise Unreadable(f'the branch is deleted; its config section branch.{branch} stays: config: exit '
                         f'{done.returncode}: {_first_line(done.stderr)}')


# --- GitHub -------------------------------------------------------------------------------------------------------
PR_FIELDS = 'number,headRefName,headRefOid,mergedAt,baseRefName,isCrossRepository,state,closedAt'
# What `gh pr list --state <list>` may print in each row's state: `closed` lists the merged ones and the ones closed
# without a merge (#982), `open` the open ones.
PR_STATES = {'closed': ('MERGED', 'CLOSED'), 'open': ('OPEN',)}


def valid_pr(row, state):
    """state: the row's own (MERGED, CLOSED or OPEN). A merged row needs its merge time, a closed one its close time."""
    return (isinstance(row, dict) and type(row.get('number')) is int and isinstance(row.get('headRefName'), str)
            and bool(row['headRefName']) and isinstance(row.get('headRefOid'), str) and bool(OID.match(row['headRefOid']))
            and isinstance(row.get('baseRefName'), str) and type(row.get('isCrossRepository')) is bool
            and row.get('state') == state
            and (state != 'MERGED' or isinstance(row.get('mergedAt'), str))
            and (state != 'CLOSED' or isinstance(row.get('closedAt'), str)))


def github_prs(repo):
    """{'merged': rows, 'closed': rows, 'open': rows} for one GitHub repository, each row with the PR_FIELDS
    (isCrossRepository: the head branch is in a fork, not in this repository; closed: closed without a merge). Two
    lists, as before #982: `--state closed` gives the merged and the closed ones. Raises Unreadable when gh fails,
    prints something else, or a list may be cut off: a missing open pull request would look like "no open pull
    request"."""
    out = {'merged': [], 'closed': []}
    for state in ('closed', 'open'):
        done = _run([GH, 'pr', 'list', '-R', repo, '--state', state, '--limit', str(PR_LIMIT),
                     '--json', PR_FIELDS], 'GitHub (gh)')
        if done.returncode != 0:  # gh
            raise Unreadable(f'GitHub (gh pr list: {_first_line(done.stderr)})')
        try:
            rows = json.loads(done.stdout)
        except ValueError:
            raise Unreadable('GitHub (gh pr list did not print JSON)') from None
        if not isinstance(rows, list):
            raise Unreadable('GitHub (gh pr list did not print a list)')
        for row in rows:
            if not (isinstance(row, dict) and row.get('state') in PR_STATES[state] and valid_pr(row, row['state'])):
                raise Unreadable(f'GitHub (gh pr list printed a row it cannot use: {str(row)[:120]})')
        # A cut-off closed list only hides old merged or closed pull requests, and "no merged PR" keeps.
        if state == 'open' and len(rows) >= PR_LIMIT:
            raise Unreadable(f'GitHub ({repo} has {PR_LIMIT} or more open pull requests: the list may be cut off)')
        if state == 'open':
            out['open'] = rows
        else:
            out['merged'] = [row for row in rows if row['state'] == 'MERGED']
            out['closed'] = [row for row in rows if row['state'] == 'CLOSED']
    return out


def merged_seconds(row, key='mergedAt'):
    """When a pull request merged (or, key closedAt, closed), in seconds since 1970; None when the row does not say."""
    try:
        return calendar.timegm(time.strptime(row[key], '%Y-%m-%dT%H:%M:%SZ'))
    except (KeyError, TypeError, ValueError):
        return None  # no merge time


# --- Docker -------------------------------------------------------------------------------------------------------
class Volume:
    def __init__(self, name, created, mountpoint):
        self.name, self.created, self.mountpoint = name, created, mountpoint


def _docker(*args):
    done = _run([DOCKER, *args], 'Docker')
    if done.returncode != 0:  # docker
        raise Unreadable(f'Docker (docker {" ".join(args[:2])}: {_first_line(done.stderr)})')
    return done.stdout


def _docker_time(text):
    """Seconds since 1970 for Docker's CreatedAt (2026-01-02T03:04:05Z or with +01:00)."""
    found = re.match(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$', text)
    if not found:
        raise Unreadable(f'Docker (a volume has a creation time it cannot read: {text[:40]!r})')
    seconds = calendar.timegm(time.strptime(found.group(1), '%Y-%m-%dT%H:%M:%S'))
    zone = found.group(2)
    if zone != 'Z':
        offset = int(zone[1:3]) * 3600 + int(zone[4:6]) * 60
        seconds -= offset if zone[0] == '+' else -offset
    return seconds


def docker_dangling():
    """The volumes no container uses, running or stopped (Docker's own "dangling" list), as Volume objects."""
    names = _docker('volume', 'ls', '-q', '--filter', 'dangling=true').split()
    if not names:
        return []
    volumes = []
    for line in _docker('volume', 'inspect', '-f', '{{.Name}}\t{{.CreatedAt}}\t{{.Mountpoint}}', *names).splitlines():
        fields = line.split('\t')
        if len(fields) != 3 or fields[0] not in names:
            raise Unreadable(f'Docker (docker volume inspect printed a line it cannot use: {line[:80]!r})')
        volumes.append(Volume(fields[0], _docker_time(fields[1]), os.path.normpath(fields[2]) if fields[2].startswith('/') else None))
    if len(volumes) != len(names):
        raise Unreadable('Docker (docker volume inspect did not answer for every volume)')
    return volumes


def remove_volume(name):
    """`docker volume rm`, never with --force: Docker itself refuses a volume a container uses."""
    _docker('volume', 'rm', name)


# Docker's sizes are decimal (units.HumanSize): 1 kB is 1000 bytes.
DOCKER_SIZE = re.compile(r'^(\d+(?:\.\d+)?)(B|kB|KB|MB|GB|TB|PB)$')
DOCKER_UNITS = {'B': 1, 'kB': 1000, 'KB': 1000, 'MB': 1000 ** 2, 'GB': 1000 ** 3, 'TB': 1000 ** 4, 'PB': 1000 ** 5}


def docker_volume_sizes():
    """(sizes, folder): {name: bytes} of every volume, named ones too, as Docker itself measures them (`docker
    system df -v`: its folders are root's, so the user cannot walk them), and Docker's own folder, where they are.
    Raises Unreadable when Docker gives no full answer, a size it could not measure included."""
    sizes = {}
    for line in _docker('system', 'df', '-v', '--format', '{{range .Volumes}}{{.Name}}\t{{.Size}}\n{{end}}').splitlines():
        if not line:
            continue
        fields = line.split('\t')
        found = DOCKER_SIZE.match(fields[1]) if len(fields) == 2 else None
        if not found:
            raise Unreadable(f'Docker (docker system df printed a volume size it cannot use: {line[:80]!r})')
        sizes[fields[0]] = int(float(found.group(1)) * DOCKER_UNITS[found.group(2)])
    folder = _docker('info', '--format', '{{.DockerRootDir}}').strip()
    return sizes, folder


# --- agent transcripts -------------------------------------------------------------------------------------------
# Where agent tools keep a session's transcript, named after its id: `<id>.jsonl`, and a folder `<id>` of its
# sub-agents. The folders are the machine file's (agentScratch.transcripts). Only their times are read (never their
# content), and nothing here changes them: they are must-keep.
def transcript_folders(globs):
    """The real paths of the folders the patterns match (a link on the way, such as a config folder that is a link,
    is followed). Raises Unreadable when a folder on the way cannot be read, or a pattern matches no folder at all
    (a transcript folder that is not there could be one that moved: no answer is no "no transcript")."""
    out = []
    for pattern in globs:
        found = ['/']
        for part in pattern.strip('/').split('/'):
            nxt = []
            for base in found:
                if not any(c in part for c in '*?['):
                    path = os.path.join(base, part)
                    if os.path.isdir(path):
                        nxt.append(path)
                    continue
                try:
                    names = sorted(os.listdir(base))
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except OSError as ex:
                    raise Unreadable(f'{base}: {ex.strerror}') from None
                for name in names:
                    path = os.path.join(base, name)
                    if fnmatch.fnmatchcase(name, part) and os.path.isdir(path):
                        nxt.append(path)
            found = nxt
        if not found:
            raise Unreadable(f'no folder matches {pattern}')
        for folder in found:
            real = os.path.realpath(folder)
            if real not in out:
                out.append(real)
    return out


def read_transcripts(globs):
    """{session id: the newest change of its transcript files}. Raises Unreadable when a folder cannot be read or a
    pattern matches no folder (transcript_folders)."""
    out = {}
    for folder in transcript_folders(globs):
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    sid = entry.name[:-len('.jsonl')] if entry.name.endswith('.jsonl') else entry.name
                    st = entry.stat(follow_symlinks=False)
                    out[sid] = max(out.get(sid, 0.0), st.st_mtime, st.st_ctime)
        except FileNotFoundError:
            continue
        except OSError as ex:
            raise Unreadable(f'{ex.filename or folder}: {ex.strerror}') from None
    return out


# The folders T3 runs agents in, by table and column; a row deleted or archived (columns of those names) is not one.
WORKSPACE_COLUMNS = (('projection_threads', 'worktree_path'), ('projection_projects', 'workspace_root'),
                     ('orchestration_v2_thread_launch_workflows', 'worktree_path'))
# The same kept as a key of a JSON column: the current T3 keeps a thread's folder as worktreePath in
# orchestration_v2_projection_threads.payload_json (projection_threads above is the table an older T3 wrote).
WORKSPACE_PAYLOADS = (('orchestration_v2_projection_threads', 'payload_json', 'worktreePath'),)
# The tables (with the column named above) that hold a thread's folder. A database with none of them (an empty file,
# a layout this code does not know) cannot say which folder a live thread works in: it counts as unreadable.
THREAD_TABLES = ('projection_threads', 'orchestration_v2_projection_threads')


def _workspace_rows(db):
    """(table, folder) of each live row of the tables above."""
    found = set()
    for table, column, key in (*((t, c, None) for t, c in WORKSPACE_COLUMNS), *WORKSPACE_PAYLOADS):
        columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
        if column not in columns:
            continue
        found.add(table)
        live = ' AND '.join(f'{c} IS NULL' for c in ('deleted_at', 'archived_at') if c in columns)
        query = f'SELECT {column} FROM {table} WHERE {column} IS NOT NULL' + (f' AND {live}' if live else '')
        for (value,) in db.execute(query):
            if key is not None:
                try:
                    value = json.loads(value)
                except (TypeError, ValueError):
                    raise Unreadable(f'{table}.{column}: a row is no JSON') from None
                value = value.get(key) if isinstance(value, dict) else None
            if isinstance(value, str) and value.startswith('/'):
                yield value
    if not found.intersection(THREAD_TABLES):
        raise Unreadable(f'none of the thread tables T3 keeps ({", ".join(THREAD_TABLES)})')


def read_workspaces(globs):
    """The folders T3's databases name as a thread's, a project's or a thread launch's workspace, read only (sqlite
    mode=ro), normalised. Raises Unreadable when a database a pattern matches
    cannot be read or holds no thread table: a clone some agent may work in is then kept. A pattern that matches
    nothing is no T3 on this machine: nothing to read."""
    import glob, sqlite3
    out = set()
    for pattern in globs:
        for path in sorted(glob.glob(pattern)):
            try:
                db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=30)
                try:
                    for space in _workspace_rows(db):
                        out.add(os.path.normpath(space))
                finally:
                    db.close()
            except sqlite3.Error as ex:
                raise Unreadable(f'{path}: {ex}') from None
            except Unreadable as ex:
                raise Unreadable(f'{path}: {ex}') from None
    return out


# --- one view of it all -------------------------------------------------------------------------------------------
class Facts:
    """What one run knows. While planning, the process list and the mounts are read again when they are older than
    PROCESS_SECONDS, and units and pull request lists are read once. `forget` drops the mutable answers: the engine calls
    it before the last check of each delete, so that check reads the process list, the mounts, the units, the pull
    request lists and Docker's list anew. A reader that failed keeps failing until then. The local object list
    lasts the whole run, including failures."""

    def __init__(self, cfg, processes=None, units=None, prs=None, dangling=None, now=None, mounts=None, transcripts=None,
                 workspaces=None, checkpoints=None):
        self.cfg = cfg
        self.now = time.time() if now is None else now
        self._read_processes = processes or read_processes
        self._read_mounts = mounts or read_mounts
        self._read_units = units or (lambda: read_units(home=cfg.home))
        self._read_transcripts = transcripts or (lambda: read_transcripts(cfg.transcript_globs))
        self._read_prs = prs or github_prs
        self._read_workspaces = workspaces or (lambda: read_workspaces(cfg.clone_workspaces))
        self._read_checkpoints = checkpoints
        self.dangling = dangling or docker_dangling
        self.local = git_objects.Local(git, Unreadable)
        self.admins = AdminIndex()      # checks itself before each answer, so `forget` keeps it
        self.forget()

    def forget(self):
        self._processes = self._mounts = self._units = self._transcripts = self._workspaces = self._checkpoints = None
        self._prs = {}
        self.admins.stale()

    @staticmethod
    def _answer(read):
        try:
            return read()
        except Unreadable as ex:
            return ex

    @staticmethod
    def _give(answer):
        if isinstance(answer, Unreadable):
            raise answer
        return answer

    def processes(self):
        if self._processes is None or time.monotonic() - self._processes[0] >= PROCESS_SECONDS:
            self._processes = (time.monotonic(), self._answer(self._read_processes))
        return self._give(self._processes[1])

    def mounts(self):
        if self._mounts is None or time.monotonic() - self._mounts[0] >= PROCESS_SECONDS:
            self._mounts = (time.monotonic(), self._answer(self._read_mounts))
        return self._give(self._mounts[1])

    def transcripts(self):
        if self._transcripts is None:
            self._transcripts = (self._answer(self._read_transcripts),)
        return self._give(self._transcripts[0])

    def units(self):
        if self._units is None:
            self._units = (self._answer(self._read_units),)
        return self._give(self._units[0])

    def workspaces(self):
        if self._workspaces is None:
            self._workspaces = (self._answer(self._read_workspaces),)
        return self._give(self._workspaces[0])

    def checkpoints(self):
        if self._checkpoints is None:
            reader = self._read_checkpoints
            if reader is None:
                from . import checkpoints as _checkpoints
                reader = lambda: _checkpoints.read_checkpoint_state(self.cfg.checkpoint_workspaces)
            self._checkpoints = (self._answer(reader),)
        return self._give(self._checkpoints[0])

    def present(self, cwd, oids, bare=False, *, required=()):
        """Only these local commits and tags can prove work is pushed. A local tip (`required`) newer than the
        inventory is looked up; one that is still missing means keep, even if a PR names that exact commit."""
        if not oids and not required:
            return set()
        local = self.local.with_tips(cwd, required, bare=bare)
        if any(oid not in local for oid in required):
            raise Unreadable('git cat-file: local tip missing from the object list')
        return local.intersection(oids)

    def prs(self, repo):
        if repo not in self._prs:
            self._prs[repo] = self._answer(lambda: self._read_prs(repo))
        return self._give(self._prs[repo])
