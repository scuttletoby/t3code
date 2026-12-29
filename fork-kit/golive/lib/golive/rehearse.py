"""`t3-golive rehearse`: the target build tried on a CLONE of a finished copy, in its own T3 home and port
(R0-R5, README.md). It never stops, starts or writes the live T3 home. R2 migrates with `auth session list`: a
read-only command whose database layer (layerCliConfig) migrates under the ownership lock (there is no
`t3 project list`). A run is a scratch run (journal.run(scratch=True)): it changes only <backupDir>/t3-rehearsal/,
which the next run throws away and redoes, so a stop needs no settling. The old folder is removed only under
_guard_old (in R0 and again right before the removal), its mark last, so a run killed half-way leaves a folder the
next run still knows as its own.
"""
import contextlib, ctypes, errno, json, os, random, re, shutil, signal, socket, stat, subprocess, sys, tempfile, time
import urllib.parse

from golive import coldcopy, journal, live, osadapter, space

REHEARSAL, MARK = 't3-rehearsal', '.golive-rehearsal'
# Left out of the clone, on top of what a copy never holds (coldcopy.SKIP): secrets, and the live machine's process
# records (device hub/daemon and relay clients), which a rehearsal server could act on (a daemon stop, a reap), and
# T3's list of git worktree metadata still to remove (storageCleanup.ts): its server retries those removals at start,
# in the real repositories, where a newer worktree may have the name by now. T3 reads a missing list as empty.
NOT_CLONED = frozenset({'secrets', 'device', 'relay-clients', 'storage-cleanup-leftovers.json'})
# The value that switches each fork feature off, as settings.json holds it, for the server and for a project override
# alike: every feature the report can list (contract.test.py holds it to forkReport.ts). Written out, never left
# away: a key that is not there reads as its default, which is on for some. A feature not in here is left as it is,
# so the report after the write still says it is on and the rehearsal stops. The rule per feature is
# forkFeaturesWhere in packages/contracts/src/forkFeatures.ts; forkReport.test.ts reads these values as a T3 load
# does.
FEATURE_OFF = {
    'agentSlots': {'enabled': False},
    'waitFor': {'enabled': False},
    'usagePacingGate': 'off',
    'accountOrder': [],
    'automaticUpdates': False,
    'reviewRules': {'preset': 'off'},
    # No `threads`: every thread's entry goes. `roles` too: without it the assistant's thread still hands off.
    'handoff': {'mode': 'off', 'roles': 'off'},
    'playtest': {'enabled': False},
    'modelPolicy': {'mode': 'off'},
    'activityProbe': False,
    'stopFinishedChildren': {'enabled': False},
    'childPullRequestWatch': False,
    'armedSweep': {'mode': 'off'},
    'limitReportOnce': False,
}
# Written into every clone's settings.json, whatever the report says: what `serve --hold-work` does not hold and the
# report does not count. The clone's database holds the live worktree paths, so the rest of this acts on real work.
# The server's value, and a project override's where it has the key (_always_off). forkReport.test.ts reads these
# values with the server's own rules.
WORKTREE_RULES = ('worktreeAfterDays', 'worktreeSettledAfterDays', 'worktreeOnMerge', 'worktreeOnDelete',
                  'worktreeUnchanged')
ALWAYS_OFF = {
    # The keeper makes the assistant's project and thread in the clone (on by default): R4 and R5 would refuse.
    'assistant': {'enabled': False},
    # The report counts `mode` and `threads`, not `roles`: a role thread's `command` source runs in the project folder.
    'handoff': FEATURE_OFF['handoff'],
    # No project has a script, so none runs on settle: queued at the last stop, idle, merged, or a delegated child,
    # which settles whatever the two settings below say. Folded: a project's scripts in the database do not count.
    'defaultProjectScripts': [],
    'projectSettingsFolded': True,
    'sidebarAutoSettleAfterDays': None,
    'sidebarAutoSettleOnMerge': False,
    # The sweep at start removes worktrees, live ones too when the home has its own `worktreesDirectory`.
    'worktreeCleanup': {'mode': 'off'},
    'storageCleanup': {'worktreeAfterDays': None, 'worktreeSettledAfterDays': None, 'worktreeOnMerge': False,
                       'worktreeOnDelete': False, 'worktreeUnchanged': False, 'browserArtifactsAfterDays': None,
                       'logsAfterDays': None},
}
# The administrator's policy (managedPolicyPath in packages/shared/src/managedPolicyFile.ts): a value it locks wins
# over settings.json, in every project too.
POLICY_FILE = '/etc/t3code/policy.json'
# Where the R3 server finds every absolute path of its settings.json (_move_paths), in the rehearsal folder: /a/b is
# <folder>/outside/a/b. Never the clone or the server's HOME: an account folder moved there could meet a sign-in.
OUTSIDE = 'outside'
# Where an absolute path starts in a setting's text (a match ends right before its `/`): at the start, after a space,
# quote, `=`, `:` (a PATH list), ..., after `file://` and the like without a host, or glued to a one-letter option
# (`-C/x`). Not a relative path's `/` (a/b, ./a, ~/a: the server's HOME and working folder are empty temporary ones),
# not after a variable, not in a URL with a host (matched first, as `url`, and kept).
_SCHEME = r'(?<![\w/.+-])[a-z][a-z0-9+.-]+://'
PATH_START = re.compile(rf'(?P<url>(?!file:){_SCHEME}[^/\s"\'`]+)|{_SCHEME}(?=/)|file://localhost(?=/)'
                        r'|(?<![^\s"\'`=])-[a-z](?=/)|(?<![\w/.~%+\-)\]}$])(?=/)', re.I)
UP = re.compile(r'\.\.(?=/)|(?<=/)\.\.|(?<![\w.])\.\.(?![\w.])')  # a path's `..`
PATH_REST = r'[^\s"\'`=:,;()\[\]{}<>|]*'  # what of a moved path follows its new folder, up to the next delimiter
NEVER_IN_CLONE = ('server-runtime.json', coldcopy.OWNER_LOCK, *sorted(NOT_CLONED))  # R0 checks
LIVE_DEFAULT_PORT = 3773
# A port the rehearsal picks itself lies just outside the kernel's ephemeral range (the ports it picks on its own),
# so between its release and the server's bind no other socket gets it by chance (fork #555).
PORT_RANGE, EPHEMERAL_FALLBACK = '/proc/sys/net/ipv4/ip_local_port_range', (32768, 60999)  # Linux's default
PORT_MIN, PORT_SPAN, PICK_TRIES = 1024, 8192, 64
POLL, READY_WAIT, STOP_WAIT, T3_TIMEOUT, MIGRATE_TIMEOUT, MB = 0.5, 300, 60, 120, 3600, 1024 * 1024
MIGRATE = ('auth', 'session', 'list', '--json')  # R2: read-only, offline, migrates (tests/contract.test.py)
# A link out of the copy is left out of the clone (coldcopy.links_out); these are refused instead: the rehearsal checks
# them, and the copy holds only the link (upstream allows a linked settings.json and database). The database's WAL and
# journal too: one left out would quietly rehearse an older database.
READ_BY_REHEARSAL = (*coldcopy._family(live.DATABASE), 'settings.json')
MIN_PYTHON = (3, 11)  # _remove's shutil.rmtree(dir_fd=); older: a TypeError half-way through every removal


def _env(empty):
    return {'HOME': empty, 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}  # nothing else from this environment


class Failed(Exception):
    """The rehearsal ran and found a problem, or could not finish. Only the clone changed: nothing to settle."""


def _die_with_parent():
    """In the child: SIGKILL when the kit dies (Linux PR_SET_PDEATHSIG), so a killed run leaves no server behind."""
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)


def _t3(argv, timeout=T3_TIMEOUT, run=subprocess.run):
    """Run a t3 build with an empty HOME and a bare PATH, nothing else from this environment. run: or Watch.run."""
    with tempfile.TemporaryDirectory(prefix='golive-rehearse-') as empty:
        try:
            return run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                       cwd=empty, env=_env(empty), preexec_fn=_die_with_parent)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Failed(f'{" ".join(argv[:3])} failed: {e}') from None


def _preflight(binary, home, protocol, version):
    """The status ('ready' or 'blocked') the build's __service-preflight gives for the clone's database."""
    p = _t3([binary, '__service-preflight', '--database-path', os.path.join(home, 'userdata', live.DATABASE),
             '--launcher-protocol', str(protocol)])
    try:
        got = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        got = None
    if not (isinstance(got, dict) and got.get('status') in ('ready', 'blocked') and got.get('version') == version):
        raise Failed(f'the preflight of t3 {version} gave no answer of that build (exit {p.returncode}): '
                     f'{(p.stdout + p.stderr).strip()[-300:]}')
    return got['status'], got.get('reason')


def _ids(path):
    """(st_dev, st_ino) of path and of each folder above it: the same folder under any name, a bind path too."""
    out, path = set(), os.path.abspath(path)
    while True:
        try:
            st = os.stat(path)
            out.add((st.st_dev, st.st_ino))
        except OSError:
            pass
        if os.path.dirname(path) == path:
            return out
        path = os.path.dirname(path)


def _overlap(path, other):
    """True unless `path` and `other` (which exists) are apart: neither inside the other, by real path and file id."""
    real, other_real = os.path.realpath(path), os.path.realpath(other)
    st = os.stat(other)
    try:
        mine = os.stat(path)
    except FileNotFoundError:
        mine = None
    return (os.path.commonpath([real, other_real]) in (real, other_real) or (st.st_dev, st.st_ino) in _ids(path)
            or (mine is not None and (mine.st_dev, mine.st_ino) in _ids(other)))


GONE = (errno.ENOENT, errno.ENOTDIR)  # a live path T3 removed, or replaced with a file, while it was looked at


def _live_links(home, done='nothing was changed'):
    """[(link, where it leads: its real path)] of every link in the live userdata, at any depth, also in the folders
    the copy skips (links are not followed into). The live T3 reads and writes where they lead, so that is live data
    too. Links inside a folder a link leads to are not walked (the copy does not follow them either).

    The live T3 runs meanwhile and makes and removes folders and links all the time (its atomic write's t3-write-*
    temp folders, provider temp and usage homes, agents' scratch with node_modules links), so each walk is a snapshot,
    as the copy's live walk is: a folder that is gone, or a file now, when the walk comes to list it is left out (its
    links went with it), and so is a link gone or no longer a link when it is resolved. A folder that became a link
    (after its parent's listing) is taken as that link and not walked into. A folder moved during the walk to a part
    already walked is missed whether or not the walk sees it go (moved before its parent is listed, nothing fails),
    so refusing on a gone folder caught it only by timing, never as a guarantee, and it refused every rehearsal of a
    busy home (a server, 12-19); a link made after a walk is not seen either. userdata itself gone or replaced
    (another file id after the walk) refuses: "run again"; any other error refuses, naming the path."""
    userdata = os.path.normpath(os.path.join(home, 'userdata'))
    if not os.path.isdir(userdata):
        return []
    found = []

    def resolve(path):
        """Appends (path, real path) for a link; leaves out one T3 removed or made a non-link meanwhile."""
        for _ in range(2):  # once more if still a link: the change was further along its chain
            try:
                found.append((path, os.path.realpath(path)))
                return
            except OSError as e:
                if e.errno not in GONE + (errno.EINVAL,):
                    raise
                if not os.path.islink(path):
                    return
        raise journal.Refused(f'the live link {path} changed twice while the kit resolved it: run again, as the kit '
                              f'cannot tell where it leads; {done}')

    def onerror(error):
        path = os.path.normpath(error.filename or userdata)
        if error.errno not in GONE or path == userdata:
            raise error
        if os.path.islink(path):  # a folder replaced with a link after its parent's listing: still a live link
            resolve(path)
        # else removed, or made a file, by the live T3 between its parent's listing and its own: left out
    try:
        before = os.stat(userdata)
        for d, dirs, names in os.walk(userdata, onerror=onerror):
            if os.path.normpath(d) != userdata and os.path.islink(d):  # a folder replaced with a link after its
                resolve(d)  # parent's listing: walk lists through it by path; it is that link, not walked into
                dirs.clear()
                continue
            for n in sorted(dirs + names):
                if os.path.islink(os.path.join(d, n)):
                    resolve(os.path.join(d, n))
        after = os.stat(userdata)
    except (FileNotFoundError, NotADirectoryError) as e:
        if os.path.normpath(e.filename or userdata) != userdata:
            raise journal.Refused(f'the kit cannot look at the live path {e.filename} ({e.strerror}): it cannot tell '
                                  f'where the links of the live userdata {userdata} lead; {done}') from None
        after = None
    except OSError as e:
        raise journal.Refused(f'the live userdata {userdata} cannot be read ({e}): the kit cannot tell where its links '
                              f'lead; {done}') from None
    if after is None or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        raise journal.Refused(f'the live userdata {userdata} was removed or replaced during the walk: run again, as '
                              f'the kit cannot tell where its links lead; {done}')
    return found


def _not_live(path, home, done='nothing was changed'):
    """Refused unless `path` and the live data are apart: neither inside the other, by real path, by the file id of
    the home, of its userdata (a bind of either keeps its id) and of where each link in it leads (_live_links: a
    dangling one by its path), and by the mount list (_not_bound_live). `done` ends each message: what the caller has
    changed so far."""
    userdata = os.path.join(home, 'userdata')
    if _overlap(path, home) or (os.path.isdir(userdata) and _overlap(path, userdata)):
        raise journal.Refused(f'{path} is the live T3 home {home}, or inside it or around it; a rehearsal runs only '
                              f'on a clone apart from it; {done}')
    links, real = _live_links(home, done), os.path.realpath(path)
    for link, target in links:
        try:
            near = _overlap(path, target)
        except FileNotFoundError:  # dangling: the live T3 may make it, so its path counts
            near = os.path.commonpath([real, target]) in (real, target)
        except OSError as e:  # a loop, a link through a file, into a folder the kit may not read
            raise journal.Refused(f'the kit cannot tell where the live link {link} leads ({e.strerror}: {target}), so '
                                  f'not whether {path} is apart from it; fix or remove that link; {done}') from None
        if near:
            raise journal.Refused(f'{path} is where the live link {link} leads ({target}), or inside it or around it: '
                                  f'the live T3 reads and writes there; a rehearsal runs only on a clone apart from '
                                  f'it; {done}')
    _not_bound_live(path, home, done, [target for _, target in links])


def _apart(a, b):
    """Two folders of one filesystem (mountinfo field 4 joined with a path) are apart: neither inside the other. A
    pseudo filesystem's root ('net:[...]') is never taken as apart."""
    return (a.startswith('/') and b.startswith('/')
            and os.path.commonpath([a, b]) not in (os.path.normpath(a), os.path.normpath(b)))


def _no_list(e, what, done):
    """The refusal when the mount list cannot be read: a system without one, or a read that failed now (named)."""
    why = 'run again' if isinstance(e, osadapter.Unreadable) else 'rehearse cannot run on this system'
    return journal.Refused(f'{e}: {why}, as the kit cannot tell whether {what}; {done}')


def _not_bound_live(path, home, done, targets=()):
    """Refused when the mount list shows `path` as a folder of a filesystem that is, holds or is inside a folder of
    the live T3 data: the home, where its userdata really is (a link elsewhere, or its own partition), where each
    link in it leads (`targets`), and each mount at or under any of these. A bind of any folder of these (at the
    backups folder, say) gives no file id the kit compares, but its mount names the folder it came from (field 4) on
    its device. Refused too when the list cannot
    tell: rehearse then cannot run on this system at all (or, after a passing read error, until it reads); refused
    too when the mount tree cannot tell which mount is on top (osadapter.source). The kit tells filesystems apart only by that device: the
    same files through a second mount of their own (NFS twice, FUSE/bindfs, a Windows drive twice on WSL) pass."""
    try:
        entries = osadapter.mounts()
    except osadapter.Unsupported as e:
        raise _no_list(e, f'{path} is a bind mount of a folder of the live T3 home', done) from None
    tops = (os.path.realpath(home), os.path.realpath(os.path.join(home, 'userdata')), *targets)
    try:
        mine = osadapter.source(os.path.realpath(path), entries)
        live_ones = [(top, osadapter.source(top, entries)) for top in tops]
    except osadapter.Unsupported as e:
        raise journal.Refused(f'{e}; so the kit cannot tell whether {path} is a bind mount of a folder of the live T3 '
                              f'home; {done}') from None
    if mine is None or any(one is None for _, one in live_ones):
        raise journal.Refused(f'the mount list {osadapter.MOUNTINFO} holds no mount of {path} or of {home}: the kit '
                              f'cannot tell whether one is a bind mount of the other; {done}')
    live_ones += [(m.point, (m.dev, m.root)) for m in entries
                  if any(os.path.commonpath([os.path.normpath(m.point), top]) == top for top in tops)]
    for where, (dev, folder) in live_ones:
        if dev == mine[0] and not _apart(mine[1], folder):
            raise journal.Refused(f'{path} is, by a bind mount, {mine[1]} of device {mine[0]}: the live T3 data at '
                                  f'{where} ({folder}), or inside it or around it; a rehearsal runs only on a clone '
                                  f'apart from it; {done}')


def _hold(port):
    """A socket bound to 127.0.0.1:port, or None when the port is in use. Held from R0 until the moment before the
    server starts (_serve), so no other socket gets the port in between: neither another program's bind nor the
    kernel's pick of a free port (bind to port 0, or the local port of an outgoing connection), which skips a port
    that a socket is bound to."""
    s = socket.socket()
    try:
        s.bind(('127.0.0.1', port))
    except OSError:
        s.close()
        return None
    return s


def _ephemeral():
    """The kernel's range for ports it picks itself, (low, high)."""
    try:
        with open(PORT_RANGE, encoding='ascii') as f:
            lo, hi = map(int, f.read().split())
    except (OSError, ValueError):
        return EPHEMERAL_FALLBACK
    return lo, hi


def _pick(taken):
    """A held free port that the kernel never hands out on its own (outside its ephemeral range): released for the
    server's start, it can then be taken only by a program that binds that very port. Within the range only when
    no port outside it is free. Above the range first: no service is assigned there (the ports just below it hold
    common service defaults, such as 25565, 27017 or 30000-32767, whose service could be restarting), below only when
    no port above is free."""
    lo, hi = _ephemeral()
    above = [n for n in range(hi + 1, min(65536, hi + 1 + PORT_SPAN)) if n not in taken]
    below = [n for n in range(max(PORT_MIN, lo - PORT_SPAN), lo) if n not in taken]
    for pool in (above, below):
        for n in random.sample(pool, min(len(pool), PICK_TRIES)):
            held = _hold(n)
            if held:
                return held
    while True:
        try:
            held = socket.socket()
            held.bind(('127.0.0.1', 0))
        except OSError as e:
            held.close()
            raise journal.Refused(f'no free port on 127.0.0.1 ({e.strerror}); nothing was changed') from None
        if held.getsockname()[1] not in taken:
            return held
        held.close()


def _choose_port(cfg, port):
    """The rehearsal's port as a held socket (see _hold); the caller closes it."""
    taken = {LIVE_DEFAULT_PORT}
    try:
        with open(os.path.join(cfg.home, 'userdata', 'server-runtime.json'), encoding='utf-8') as f:
            taken.add(json.load(f).get('port'))
    except (OSError, ValueError, AttributeError):
        pass
    if port is None:
        return _pick(taken)
    if port in taken:
        raise journal.Refused(f'port {port} is the live port (or T3\'s default); nothing was changed')
    held = _hold(port)
    if held is None:
        raise journal.Refused(f'port {port} is in use on 127.0.0.1; nothing was changed')
    return held


def _newest_copy(cfg):
    names = sorted(n for n in os.listdir(cfg.backup_dir) if n.startswith('t3-copy-')) if os.path.isdir(
        cfg.backup_dir) else []
    if not names:
        raise journal.Refused(f'no copy in {cfg.backup_dir}: run `t3-golive copy` first; nothing was changed')
    return os.path.join(cfg.backup_dir, names[-1])


def clone_sizes(manifest):
    """Rollback files only, from the verified manifest (old copies can contain much more)."""
    rollback_lower = frozenset(k.casefold() for k in coldcopy.ROLLBACK_FILES)
    files = [
        e
        for e in manifest['files']
        if isinstance(e, dict)
        and e.get('kind') == 'file'
        and isinstance(e.get('path'), str)
        and e.get('path').casefold() in rollback_lower
        and str(e.get('path')).split('/')[0] not in (coldcopy.SKIP | NOT_CLONED)
    ]
    clone_bytes = sum(e.get('bytes', 0) for e in files)
    db_bytes = sum(e.get('bytes', 0) for e in files if e.get('path') in coldcopy._family(live.DATABASE))
    return clone_bytes, db_bytes


def settings_sizes(cfg, source, binary, features=None):
    """Old and rewritten settings lengths. A reused copy can have entirely different features from live.
    Ask the target about a private settings-only clone, never point it at the backup or a live database."""
    path = os.path.join(source, 'userdata', 'settings.json')
    try:
        settings, old = _read_settings(path)
        if features is None:
            with tempfile.TemporaryDirectory(prefix='golive-settings-') as probe:
                data = os.path.join(probe, 'userdata')
                os.mkdir(data, 0o700)
                # With saved work the target reads a missing settings file as an empty object.
                raw = json.dumps(settings, separators=(',', ':')).encode()
                floor = coldcopy.floor_bytes(cfg, data)[0]
                with open(os.path.join(data, 'settings.json'), 'xb') as f:
                    _write_bytes(f, f.name, raw, floor + len(raw))
                fork = live.fork_report(binary, probe).get('fork')
                if live.features_list(fork) is None:
                    raise journal.Refused('cannot plan rehearsal settings: no fork.featuresOn list')
        else:
            fork = {'featuresOn': features.get('on', []), 'featuresWhere': features.get('where', {})}
        root = os.path.join(cfg.backup_dir, REHEARSAL)
        payload, _ = _settings_bytes(cfg, root, settings, fork)
        return old, len(payload)
    except Failed:
        # Invalid settings or paths fail in R3 before a rewrite. Preserve its diagnostic and step ordering.
        return 0, 0
    except (OSError, live.NotLive, space.Low) as e:
        raise journal.Refused(f'cannot plan rehearsal settings: {e}') from None


def _after_clone(put, kept, reflink, old, new, writes):
    # The temporary file coexists with the original. Only a plain clone releases the old data on rename.
    restore = coldcopy.restore_cost(put, kept - old + new, reflink)
    released = 0 if reflink else old
    return max(new, new - released + restore + writes), restore


def estimate(clone_bytes, db_bytes, reflink, settings):
    """Scratch peak, description, reserve after cloning, watch margin and initial migration allowance."""
    clone = coldcopy.copy_cost(clone_bytes, reflink)
    writes, margin = 0, None
    if reflink:
        writes, reason, watch = space.start(db_bytes)
        if watch:
            margin = writes // 2
    old, new = settings
    reserve, restore = _after_clone(clone_bytes, clone_bytes, reflink, old, new, writes)
    why = f'clone {clone // MB} MB, settings {old} -> {new} bytes, restore {restore // MB} MB'
    if reflink:
        why += f' + {reason}'
    return clone + reserve, why, reserve, margin, writes


def _kept_bytes(p):
    # Growth and newly created companions are already charged to free space. R5 also keeps them.
    data = os.path.join(p['home'], 'userdata')
    kept = 0
    for name in coldcopy._replaced(data, coldcopy.DEFAULT_RESTORE):
        try:
            kept += os.lstat(os.path.join(data, name)).st_size
        except FileNotFoundError:  # SQLite removed a companion between looks
            pass
    return kept


def _restore_reserve(p):
    return p['floor'] + coldcopy.restore_cost(p['cloneBytes'], _kept_bytes(p), p['reflink'])


def _prechecks(cfg, copy_dir, port, held):
    """R0 before any step (journal.Refused, nothing changed): the copy, the builds, the rehearsal home, the port. The
    port's held socket goes into `held` (an ExitStack), which closes it at the end of the run at the latest."""
    if sys.version_info < MIN_PYTHON:
        need, have = '.'.join(map(str, MIN_PYTHON)), '.'.join(map(str, sys.version_info[:3]))
        raise journal.Refused(f'rehearse needs Python {need} or newer (its removal of the old rehearsal folder uses '
                              f'shutil.rmtree with dir_fd); this is Python {have}; nothing was changed')
    copy_dir, root = os.path.normpath(copy_dir or _newest_copy(cfg)), os.path.join(cfg.backup_dir, REHEARSAL)
    try:
        m = coldcopy.verify_copy(copy_dir, cfg.home)
    except (coldcopy.Incomplete, coldcopy.WrongCopy) as e:
        raise journal.Refused(f'{e}; pass --copy <a finished copy> or run `t3-golive copy`; nothing was '
                              'changed') from None
    try:
        out = dict(coldcopy.links_out(coldcopy.plan(os.path.join(copy_dir, 'userdata'), NOT_CLONED)[0]))
    except OSError as e:
        raise journal.Refused(f'{copy_dir} cannot be read ({e}); nothing was changed') from None
    read = {n.casefold() for n in READ_BY_REHEARSAL}  # a copy folder that ignores case reads STATEV2.SQLITE-WAL too
    for name in sorted(out):
        if name.casefold() in read:
            raise journal.Refused(f'{name} in the copy {copy_dir} is a link out of it ({out[name]}): the clone would '
                                  'read and write what it leads to, and the copy does not hold it; make it a file in '
                                  'the live home and take a new copy; nothing was changed')
    old_version = m.get('liveVersion')
    try:
        active, _ = live.service_state(cfg.home)
        with open(os.path.join(cfg.home, 'runtime', 'service-state.json'), encoding='utf-8') as f:
            protocol = json.load(f)['protocol']
    except (live.NotLive, OSError, ValueError, KeyError) as e:
        raise journal.Refused(f'the live service state cannot be read: {e}; nothing was changed') from None
    if active != old_version:
        raise journal.Refused(f'{copy_dir} was taken under t3 {old_version}, but the live home now runs t3 {active}: '
                              'take a new copy; nothing was changed')
    if live.compare_versions(cfg.target_version, old_version) <= 0:
        raise journal.Refused(f'the target {cfg.target_version} is not newer than the copy\'s t3 {old_version}'
                              + (f': {why}' if (why := cfg.names_no_move(old_version)) else ''))
    old = os.path.join(cfg.home, 'runtime', 'versions', old_version, 't3')
    if not (os.path.isfile(old) and os.access(old, os.X_OK)):
        raise journal.Refused(f'{old} (the old build) is missing; nothing was changed')
    try:
        fork, target_sha = live.staged_build(cfg.stage_dir, cfg.target_version)
    except live.NotLive as e:
        raise journal.Refused(f'{e}; nothing was changed') from None
    helped = _t3([fork, 'serve', '--help'])
    if '--hold-work' not in helped.stdout + helped.stderr:
        raise journal.Refused(f'{fork} has no `serve --hold-work`: R3 would start work on the clone; nothing was '
                              'changed')
    _guard_old(cfg, root)
    if _overlap(root, copy_dir):  # the clone step would remove the copy (or write into it)
        raise journal.Refused(f'the copy {copy_dir} is inside the rehearsal folder {root} (or around it, or a link '
                              'into it): the clone step would remove it; move the copy out; nothing was changed')
    clone_bytes, db_bytes = clone_sizes(m)
    backup_parent = coldcopy._existing(cfg.backup_dir)
    floor, floor_why = coldcopy.floor_bytes(cfg, backup_parent)
    reflink = coldcopy.supports_reflink(os.path.join(copy_dir, 'userdata'), backup_parent)
    settings = settings_sizes(cfg, copy_dir, fork)
    need, why, reserve, margin, writes = estimate(clone_bytes, db_bytes, reflink, settings)
    need += floor
    why_need = f'{why} + {floor_why}'
    have = coldcopy._free_bytes(backup_parent)
    if have < need:
        raise journal.Refused(f'{cfg.backup_dir}: {have // MB} MB free, needs {need // MB} MB for the rehearsal '
                              f'({why_need}); nothing was changed')
    hold = held.enter_context(_choose_port(cfg, port))
    return {
        'copy': copy_dir,
        'manifest': m,
        'from': old_version,
        'protocol': protocol,
        'old': old,
        'fork': fork,
        'targetSha256': target_sha,
        'root': root,
        'home': os.path.join(root, 'home'),
        'port': hold.getsockname()[1],
        'hold': hold,
        'floor': floor,
        'reserve': floor + reserve,
        'cloneBytes': clone_bytes,
        'reflink': reflink,
        'margin': margin,
        'writes': writes,
        'keepWhy': f'{floor_why}, restore and margin',
    }


def _guard_old(cfg, root):
    """Refused unless the rehearsal folder is apart from the live home and an old one may be removed: a real folder
    (no link) that bears the kit's mark (or is empty: a removal killed after the mark), with no folder in it that is
    the live home or on another device, no mount point at or under it in the system's mount list (a bind mount of
    the same filesystem keeps st_dev; rmtree would go into it), no link to another home's lock, and no server on it.
    Where the mount list cannot be read (another OS, no /proc, empty) rehearse cannot run at all (_not_live). The
    folder's identity is taken first and the checks go by path: a swap that is still there at the end is refused (a
    swap away and back during the checks is not caught; it needs a same-user process racing the kit). Returns the
    old folder's (st_dev, st_ino) as checked, for _remove; None when there is none."""
    _not_live(root, cfg.home)
    try:
        here = os.lstat(root)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(here.st_mode):
        raise journal.Refused(f'{root} is a link or not a folder: move it away; nothing was changed')
    try:
        marked = stat.S_ISREG(os.lstat(os.path.join(root, MARK)).st_mode)
    except FileNotFoundError:
        marked = False
    if not marked and os.listdir(root):
        raise journal.Refused(f'{root} was not made by a rehearsal (no {MARK} in it): move it away; nothing was '
                              'changed')
    live_ids = {(st.st_dev, st.st_ino) for st in (os.stat(cfg.home), os.stat(os.path.join(cfg.home, 'userdata')))}
    for d, _, _ in os.walk(root):
        st = os.lstat(d)
        if (st.st_dev, st.st_ino) in live_ids or st.st_dev != here.st_dev:
            raise journal.Refused(f'{d} in the old rehearsal folder is the live T3 home or a mount point: unmount '
                                  'it; nothing was changed')
    try:
        points = osadapter.mount_points()
    except osadapter.Unsupported as e:
        raise _no_list(e, f'a mount is in the old rehearsal folder {root}', 'nothing was changed') from None
    real = os.path.realpath(root)
    inside = [m for m in points if os.path.commonpath([real, os.path.normpath(m)]) == real]
    if inside:
        raise journal.Refused(f'{", ".join(inside)} in the old rehearsal folder is a mount point: unmount it; '
                              'nothing was changed')
    old_userdata = os.path.join(root, 'home', 'userdata')
    if os.path.isdir(old_userdata):
        if os.path.realpath(os.path.join(old_userdata, coldcopy.OWNER_LOCK)) != os.path.join(
                real, 'home', 'userdata', coldcopy.OWNER_LOCK):
            raise journal.Refused(f'{old_userdata} or its {coldcopy.OWNER_LOCK} is a link (it would lead to another '
                                  'home\'s lock): move the old rehearsal folder away; nothing was changed')
        try:
            coldcopy.hold_owner_lock(old_userdata, 0).close()
        except TimeoutError:
            raise journal.Refused(f'a T3 server still holds the old rehearsal home {old_userdata} (see its '
                                  'server-runtime.json): stop it; nothing was changed') from None
    try:
        now = os.lstat(root)
    except OSError:
        now = None
    if now is None or (now.st_dev, now.st_ino) != (here.st_dev, here.st_ino):
        raise journal.Refused(f'{root} changed during the check (moved, or another folder or a link now): nothing '
                              'was changed; run again')
    return here.st_dev, here.st_ino


def _remove(root, checked):
    """Remove the old rehearsal folder that _guard_old checked (`checked`: its (st_dev, st_ino)), its mark last: a
    run killed half-way leaves a folder that still bears the mark (or an empty one), which the next run removes under
    the same guard. The folder is opened without following a link, must be the one checked, and is emptied through
    that handle (rmtree's own walk never follows a link either): a swap of the path after the check, to a link or to
    another folder, removes nothing of what is there now."""
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise Failed(f'{root} changed after the check (a link now, or not a folder: {e.strerror}): nothing was '
                     'removed') from None
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != checked:
            raise Failed(f'{root} changed after the check (another folder now): nothing was removed')
        for name in os.listdir(fd):
            if name != MARK:
                if stat.S_ISDIR(os.lstat(name, dir_fd=fd).st_mode):
                    shutil.rmtree(name, dir_fd=fd)
                else:
                    os.unlink(name, dir_fd=fd)
        try:
            os.unlink(MARK, dir_fd=fd)
        except FileNotFoundError:
            pass
    finally:
        os.close(fd)
    try:
        os.rmdir(root)  # only ever an empty folder
    except OSError as e:
        raise Failed(f'{root} changed during the removal ({e.strerror}): the old folder was emptied through its '
                     'own handle and what is at that path now was left as it is; move it away') from None


def _clone(run, cfg, p):
    """The clone step: the old rehearsal folder (it bears MARK) goes, a new one is made; read back vs the manifest.
    The guard runs again right before the removal: a mount or a swap since R0 is caught. A link out of the copied
    tree is left out of the clone (the copy itself decides, on its own plan); returns what was left out, named."""
    try:
        checked = _guard_old(cfg, p['root'])
    except journal.Refused as e:
        raise Failed(f'the clone step: {e}') from None
    if checked is not None:
        _remove(p['root'], checked)
    os.makedirs(p['root'], mode=0o700)
    with open(os.path.join(p['root'], MARK), 'w', encoding='utf-8') as f:
        json.dump({'run': run.id, 'copy': p['copy']}, f)
    try:
        entries, _, left_out = coldcopy.copy_userdata(run, p['copy'], p['home'], None, NOT_CLONED, inside=True,
                                                       reserve=p['reserve'])
    except coldcopy._ReflinkRequired as e:
        raise space.Low(str(e)) from None
    left = coldcopy.SKIP | NOT_CLONED
    rollback_lower = frozenset(k.casefold() for k in coldcopy.ROLLBACK_FILES)
    want = {e['path']: e.get('sha256') for e in p['manifest']['files']
            if isinstance(e, dict) and e.get('kind') == 'file'
            and isinstance(e.get('path'), str) and e.get('path').casefold() in rollback_lower
            and str(e.get('path')).split('/')[0] not in left}
    if {e['path']: e['sha256'] for e in entries if e['kind'] == 'file'} != want:
        raise Failed(f'the clone in {p["home"]} does not read back as the copy\'s manifest')
    return left_out


def _r0_clone(cfg, p):
    """R0 on the clone itself, apart from how it was made: nothing in it may lead to the live T3. The clone exists
    by now, so a refusal here is a failure of the run (only the rehearsal folder was redone)."""
    try:
        _not_live(p['home'], cfg.home, done='only the rehearsal folder was redone (any previous rehearsal folder was '
                                            'removed, the clone made); nothing ran on it')
    except journal.Refused as e:
        raise Failed(f'R0 on the clone: {e}') from None
    found = [n for n in NEVER_IN_CLONE if os.path.lexists(os.path.join(p['home'], 'userdata', n))]
    if found:
        raise Failed(f'the clone holds {", ".join(found)}: it could reach the live T3; nothing ran on it')
    try:
        out = _links_out_of(os.path.join(p['home'], 'userdata'))
    except OSError as e:
        raise Failed(f'R0 on the clone: its links cannot be read ({e}); nothing ran on it') from None
    if out:
        live_home = os.path.realpath(cfg.home)
        said = [f'{rel} -> {target} leads out of the clone ({why})' + (
            f', into the live T3 home {cfg.home}' if os.path.commonpath([real, live_home]) == live_home else '')
            for rel, target, why, real in out]
        raise Failed(f'R0 on the clone: it holds links out of it: {"; ".join(said)}; nothing ran on it')


def _links_out_of(userdata):
    """[(path, target, why, real path)] of each link in a clone's userdata, at any depth, that leads out of it
    (coldcopy.link_leaves, read from the disk)."""
    def look(rel):
        full = os.path.join(userdata, rel)
        return os.readlink(full) if os.path.islink(full) else None
    out = []
    for d, dirs, names in os.walk(userdata, onerror=coldcopy._raise):
        for n in sorted(dirs + names):
            rel = os.path.relpath(os.path.join(d, n), userdata)
            if os.path.islink(os.path.join(d, n)):
                why = coldcopy.link_leaves(rel, look)
                if why is not None:
                    out.append((rel, look(rel), why, os.path.realpath(os.path.join(d, n))))
    return out


def _report(p, run=subprocess.run):
    try:
        return live.fork_report(p['fork'], p['home'], run)
    except live.NotLive as e:
        raise Failed(str(e)) from None


def _db(report):
    return report.get('database') if isinstance(report.get('database'), dict) else {}


def _applied(database):
    return [m.get('id') for m in database.get('appliedMigrations') or [] if isinstance(m, dict)]


def _instances(report):
    s = report.get('settings') if isinstance(report.get('settings'), dict) else {}
    return sorted(str(i.get('id')) for i in s.get('providerInstances') or [] if isinstance(i, dict))


def _r4(cfg, before, after):
    """Every R4 problem, report against report (fork #181), [] when all hold."""
    said = []
    if after.get('version') != cfg.target_version:
        said.append(f'version: the server reports {after.get("version")}, not {cfg.target_version}')
    applied, now = _applied(_db(before)), _applied(_db(after))
    expected = applied + list(_db(before).get('pendingMigrations') or [])
    if now != expected or _db(after).get('pendingMigrations') or _db(after).get('unknownMigrations'):
        said.append(f'migrations: applied {now[len(applied):]}, expected {expected[len(applied):]}, still pending '
                    f'{_db(after).get("pendingMigrations")}, unknown {_db(after).get("unknownMigrations")}')
    said += [f'counts: {d}' for d in live.compare_counts(before, after)]
    fork = after.get('fork') if isinstance(after.get('fork'), dict) else {}
    if fork.get('featuresOn') != []:
        said.append(f'fork features on: {fork.get("featuresOn")}')
    settings = after.get('settings') if isinstance(after.get('settings'), dict) else {}
    if settings.get('parseWarning') is not None:
        said.append(f'settings parse warning: {settings.get("parseWarning")}')
    if not _instances(before) or _instances(after) != _instances(before):
        said.append(f'provider instances: {_instances(after)} after, {_instances(before)} in the copy')
    return said


def _off_in(settings, fork):
    """Writes the off value (FEATURE_OFF) into the settings file's object `settings` at every place the report `fork`
    says a feature is on: the server's value (a `thread:<id>` entry is in it) or a project override's, replaced
    whole, or added when the file has none (on by default). A place the machine's policy locks (`policy`), one this
    kit does not know and a feature without an off value are left. Returns what is off now, as `key` or
    `project:<id>/key`."""
    where = fork.get('featuresWhere') if isinstance(fork.get('featuresWhere'), dict) else {}
    off = []
    for name in live.features_list(fork) or []:
        if name not in FEATURE_OFF:
            continue
        for place in where.get(name) if isinstance(where.get(name), list) else []:
            place = str(place)
            if place == 'server' or place.startswith('thread:'):
                holder, said = settings, name
            elif place.startswith('project:'):
                project = place[len('project:'):].split('/thread:')[0]
                overrides = settings.setdefault('projectSettingsOverrides', {})
                holder = overrides.setdefault(project, {}) if isinstance(overrides, dict) else None
                said = f'project:{project}/{name}'
            else:
                continue
            if isinstance(holder, dict) and said not in off:
                holder[name] = FEATURE_OFF[name]
                off.append(said)
    return off


def _always_off(settings):
    """Writes ALWAYS_OFF into the settings file's object `settings`: the server's values, and each one a project
    override has (it would win). A key is never added to an override: T3 drops what it does not expect in a deleted
    project's, and that save would change settings.json (R5). Returns what it changed, as `key` or
    `project:<id>/key`."""
    overrides = settings.get('projectSettingsOverrides')
    places = [('', settings, ALWAYS_OFF)] + [
        (f'project:{project}/', own, [name for name in ALWAYS_OFF if name in own])
        for project, own in (overrides.items() if isinstance(overrides, dict) else ()) if isinstance(own, dict)]
    off = []
    for said, holder, names in places:
        for name in names:
            if name not in holder or holder[name] != ALWAYS_OFF[name]:
                off.append(said + name)
            holder[name] = ALWAYS_OFF[name]
    return off


def _policy_acts(path, value):
    """Whether a value the policy locks at `path` lets the server act outside the clone (ALWAYS_OFF cannot win)."""
    key, _, field = path.partition('.')
    if key == 'defaultProjectScripts':
        return not isinstance(value, list) or any(
            not isinstance(one, dict) or one.get('runOnSettle', False) is not False for one in value)
    if key == 'handoff':  # on by `mode` or a thread: the report says so
        return isinstance(value, dict) and value.get('source') == 'command' and value.get('roles') != 'off'
    if key == 'projectSettingsFolded':  # not folded: the settle scripts in the database count again
        return value is not True
    if key == 'worktreeCleanup':  # null: storageCleanup's rules
        return value not in (None, {'mode': 'off'})
    if key == 'storageCleanup':
        rules = {field: value} if field else value
        return not isinstance(rules, dict) or any(rules.get(rule) is not None and rules.get(rule) is not False
                                                  for rule in WORKTREE_RULES)  # 0 days is on
    return False


def _no_policy_acts():
    """Failed when this machine's policy locks on what the kit must switch off in the clone, names a path outside the
    rehearsal (_move_paths changes settings.json only, and a value that is not locked fills an empty one), or cannot
    be read."""
    try:
        with open(POLICY_FILE, encoding='utf-8') as f:
            policy = json.load(f)
        locked = {path: entry['value'] for path, entry in policy.get('settings', {}).items() if entry['locked']}
        given = {'settings': {path: entry['value'] for path, entry in policy.get('settings', {}).items()},
                 'limits': {'providers': policy.get('limits', {}).get('providers')}}
    except FileNotFoundError:
        return
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
        raise Failed(f'R3: the policy {POLICY_FILE} cannot be read ({e!r}): the kit cannot tell whether it locks on '
                     'something the rehearsal server would do in the real worktrees; nothing ran on the '
                     'clone') from None
    acts = [path for path, value in locked.items() if _policy_acts(path, value)]
    if acts:
        raise Failed(f'R3: the policy {POLICY_FILE} locks {", ".join(acts)}, which the kit cannot switch off in the '
                     'clone: the rehearsal server would run a project\'s settle script or handoff command, or remove '
                     'worktrees, in the real project folders the clone names. Have the administrator lift that lock '
                     'for the rehearsal; nothing ran on the clone')
    paths = [at for at, text in _strings(given) if _moved(text, '/' + OUTSIDE) != text]
    if paths:
        raise Failed(f'R3: the policy {POLICY_FILE} names a path outside the rehearsal ({", ".join(paths)}), which the '
                     'kit cannot move in the clone: the rehearsal server could write there. Have the administrator '
                     'take it out for the rehearsal; nothing ran on the clone')


def _settings_read(p, report):
    """Failed when the target cannot read the clone's settings.json: its server would use the defaults instead, with
    features and scripts on again; and a value the kit writes over the bad one would hide it from R4."""
    settings = report.get('settings') if isinstance(report.get('settings'), dict) else {}
    if settings.get('parseWarning') is not None:
        raise Failed(f'R3: the target cannot read the settings.json of the clone and would use its defaults '
                     f'({settings["parseWarning"]}): correct it in the live home and take a new copy; nothing ran on '
                     f'{p["home"]}')


def _strings(value, at=''):
    """[(place, text)] of every text in a JSON value, the keys of its objects too; a place is `key.key.0`."""
    if isinstance(value, str):
        return [(at, value)]
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    keys = [(at or 'a key', key) for key, _ in items] if isinstance(value, dict) else []
    return keys + [one for key, inner in items for one in _strings(inner, f'{at}.{key}' if at else str(key))]


def _moved(text, to):
    """`text` with every absolute path in it under the folder `to`, and no `..` that could lead back out of it."""
    return PATH_START.sub(lambda m: m[0] if m['url'] else m[0] + to, UP.sub('_up_', text))


def _move_paths(settings, to, homes):
    """`settings` (the clone's) with every absolute path under the folder `to` in the rehearsal folder, wherever it
    stands: the server makes, links and signs in to a provider's home at its start, also of a provider that is off,
    and its HOME is not the live one. With the live path left in, it linked a live Codex shadow home to its own
    temporary HOME (12-26). By the shape of the text, not by a list of names, so a setting of a later build is moved
    too; programs as well (a wrapper script can name the live home itself). Failed when a path cannot be moved
    safely: `to` would not stay one word in a command line or a PATH list, or one of the live folders `homes` is
    still named (glued to other text, or percent-encoded). Returns (the settings, the places moved)."""
    places = [at for at, text in _strings(settings) if _moved(text, to) != text]
    if places and not re.fullmatch(r'[\w./@+-]+', to):
        raise Failed(f'R3: the settings.json of the clone names paths outside the rehearsal ({", ".join(places)}), and '
                     f'the kit cannot move them to {to}: a space or another special character in that path would split '
                     'it in a command line; use another backupDir; nothing ran on the clone')
    left = []
    for at, text in _strings(settings):
        rest = re.sub(re.escape(to) + PATH_REST, ' ', _moved(text, to))
        if any(home in urllib.parse.unquote(rest) for home in homes):
            left.append(at)
    if left:
        raise Failed(f'R3: {", ".join(left)} in the settings.json of the clone names the live home in a way the kit '
                     'cannot move into the rehearsal folder: the rehearsal server could write there. Write it as a '
                     'plain absolute path in the live home and take a new copy; nothing ran on the clone')

    def walk(value):
        if isinstance(value, str):
            return _moved(value, to)
        if isinstance(value, dict):
            return {_moved(key, to): walk(inner) for key, inner in value.items()}
        return [walk(inner) for inner in value] if isinstance(value, list) else value
    return walk(settings), places


def _live_homes(cfg):
    """The live T3 home and the home folder of the user, as named and as they really are."""
    named = (cfg.home, os.path.expanduser('~'))
    return {path for one in named for path in (os.path.normpath(one), os.path.realpath(one)) if path != '/'}


def _read_settings(path, where=''):
    if os.path.islink(path):
        raise Failed(
            f'R3: {path} is a link: the kit writes no settings through a link, so it cannot switch off what '
            'the rehearsal server would do; nothing ran on it'
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError('not a regular file')
            raw = f.read(st.st_size + 1)
            if len(raw) != st.st_size:
                raise OSError('settings changed size while being read')
        settings = json.loads(raw.decode('utf-8'))
        if not isinstance(settings, dict):
            raise ValueError('not an object')
    except FileNotFoundError:
        return {}, 0  # the defaults: the file is made
    except ValueError as e:
        raise Failed(
            f'R3: the settings.json of the clone does not read as plain JSON ({e}), so the kit cannot switch '
            'off what the rehearsal server would do'
            + (f' (fork features on: {where})' if where else '')
            + '; make it plain JSON in the live home (no comments, not empty) and take a new copy; nothing '
            'ran on it'
        ) from None
    return settings, len(raw)


def _settings_bytes(cfg, root, settings, fork):
    facts = {'featuresOn': live.features_list(fork), 'where': live.features_on(fork)}
    facts['switchedOff'] = _off_in(settings, fork)
    facts['alwaysOff'] = _always_off(settings)
    settings, facts['movedPaths'] = _move_paths(settings, os.path.join(root, OUTSIDE), _live_homes(cfg))
    return (json.dumps(settings, indent=2) + '\n').encode(), facts


def _write_bytes(f, path, payload, need):
    try:
        for i in range(0, len(payload), coldcopy.CHUNK):
            coldcopy._write_chunk(f.fileno(), path, payload[i : i + coldcopy.CHUNK], need - i)
    except coldcopy._ReflinkRequired as e:
        raise space.Low(f'{os.path.dirname(path)} needs {need} bytes free for rehearsal settings and reserve') from e


def _write_settings(path, payload, need):
    """Replaces the clone's settings.json. The temporary file is a new one under a name of its own (mkstemp: O_EXCL,
    O_NOFOLLOW), so a link is never written through and one a killed run left never blocks; the next run's clone is
    without it."""
    fd, tmp = tempfile.mkstemp(prefix='settings.json.golive-', dir=os.path.dirname(path))
    with open(fd, 'wb') as f:
        _write_bytes(f, path, payload, need)
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _features_off(cfg, p, before):
    """R3 runs a server on the clone: with a fork feature on (waitFor, handoff, ...) it could act, deliver waits or
    send messages, and some of what it starts is not held at all (ALWAYS_OFF). So every feature on in the clone and
    all of ALWAYS_OFF are switched off in the clone's settings.json (never the home's; the restore puts the copy's
    back), every path in it is moved into the rehearsal folder (_move_paths), and a report must then read the file and
    every feature off. Returns (facts, the report)."""
    fork = before.get('fork') if isinstance(before.get('fork'), dict) else {}
    on = live.features_list(fork)
    if on is None:
        raise Failed('R3: the report on the clone has no fork.featuresOn list: the rehearsal cannot tell whether '
                     'its server would act; nothing ran on it')
    _settings_read(p, before)
    _no_policy_acts()
    path = os.path.join(p['home'], 'userdata', 'settings.json')
    try:
        settings, old = _read_settings(path, live.features_on(fork))
    except OSError as e:
        raise Failed(f'R3: cannot read the clone settings: {e}') from None
    payload, facts = _settings_bytes(cfg, p['root'], settings, fork)
    # Check the real clone and report again, including growth since planning.
    need, _ = _after_clone(p['cloneBytes'], _kept_bytes(p), p['reflink'], old, len(payload), p['writes'])
    _write_settings(path, payload, p['floor'] + need)
    after = _report(p)
    _settings_read(p, after)
    still = live.features_list(after.get('fork') if isinstance(after.get('fork'), dict) else {})
    if still != []:
        unknown = [name for name in still or [] if name not in FEATURE_OFF]
        raise Failed(f'R3: fork features stay on in the clone after the kit switched off '
                     f'{facts["switchedOff"] or "nothing"} in its settings.json '
                     f'({live.features_on(after.get("fork") or {}) or still}): '
                     + (f'this kit has no off value for {", ".join(unknown)} (a newer kit may); ' if unknown else '')
                     + 'a policy or a value the kit cannot change switches them on, and the rehearsal server could '
                     'act on them; nothing ran on it')
    return facts, after


def _serve(p, empty):
    log = open(os.path.join(p['root'], 'server.log'), 'wb')
    try:
        p['hold'].close()  # the port, held since R0, is let go only now, for the server to bind
        return subprocess.Popen([p['fork'], 'serve', '--hold-work', '--host', '127.0.0.1', '--port', str(p['port']),
                                 '--no-browser', '--base-dir', p['home']], stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, cwd=empty, preexec_fn=_die_with_parent, env=_env(empty))
    finally:
        log.close()


def _wait_ready(p, server, watch):
    """The server wrote its runtime record in the clone: its own pid, the port asked for, work held."""
    end, path = time.monotonic() + READY_WAIT, os.path.join(p['home'], 'userdata', 'server-runtime.json')
    while time.monotonic() < end:
        watch.look()
        if server.poll() is not None:
            raise Failed(f'the rehearsal server exited before it was ready (exit {server.returncode}; its port taken '
                         f'right before the start?): see {os.path.join(p["root"], "server.log")}')
        try:
            with open(path, encoding='utf-8') as f:
                rt = json.load(f)
        except (OSError, ValueError):
            rt = {}
        if isinstance(rt, dict) and rt.get('pid') == server.pid:
            if rt.get('port') != p['port'] or rt.get('workHeld') is not True:
                raise Failed(f'the rehearsal server runs on port {rt.get("port")} with workHeld '
                             f'{rt.get("workHeld")}, not port {p["port"]} with work held')
            return
        time.sleep(POLL)
    raise Failed(f'the rehearsal server was not ready within {READY_WAIT} s')


def _stop(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(STOP_WAIT)
        except subprocess.TimeoutExpired:
            server.kill()
    return server.wait()


def _drop_low(cfg, error):
    """A rehearsal the space watch stopped gives its space back at once: its folder is no use to anyone."""
    if not isinstance(error, space.Low):
        return
    root = os.path.join(cfg.backup_dir, REHEARSAL)
    try:
        _remove(root, _guard_old(cfg, root))
        error.add_note(f'its folder {root} was removed; T3 was not touched')
    except (journal.Refused, Failed, OSError) as e:
        error.add_note(f'its folder {root} still holds that space: {e}')


def run_rehearse(cfg, copy_dir=None, port=None, say=print):
    """The rehearsal, in this process. Returns the result (also the journal's "result" step); raises
    journal.Refused (nothing changed), journal.Busy / Unfinished, or Failed (only the clone changed)."""
    began = time.monotonic()
    with journal.run(cfg.state_dir, 'rehearse', scratch=True) as run, contextlib.ExitStack() as held:
        p = _prechecks(cfg, copy_dir, port, held)
        held.push(lambda _type, error, _trace: _drop_low(cfg, error))
        result = {'copy': p['copy'], 'copySha256': coldcopy._hash(os.path.join(p['copy'], coldcopy.MANIFEST)),
                  'fromVersion': p['from'], 'targetVersion': cfg.target_version, 'targetSha256': p['targetSha256'],
                  'port': p['port']}
        with run.step('clone', copy=p['copy'], home=p['home'], targetVersion=cfg.target_version,
                      targetSha256=p['targetSha256']) as facts:  # a failed run names the build too
            result['leftOut'] = facts['leftOut'] = _clone(run, cfg, p)
        for line in result['leftOut']:
            say(f'left out of the clone: {line}')
        _r0_clone(cfg, p)
        with run.step('preflight') as facts:
            for name, binary, version in (('old', p['old'], p['from']), ('fork', p['fork'], cfg.target_version)):
                facts[name], why = _preflight(binary, p['home'], p['protocol'], version)
                if facts[name] != 'ready':
                    raise Failed(f'R1: the preflight of t3 {version} on the clone says {facts[name]}: {why}')
            before = _report(p)
        with run.step('features-off') as facts:  # the clone's own settings only; the restore puts the copy's back
            off, before = _features_off(cfg, p, before)
            facts.update(off)
        result['featuresOff'] = off
        if off['featuresOn']:
            say(f'R3: the fork features on in the copy ({off["where"]}) are switched off in the clone only')
        if off['movedPaths']:
            say(f'R3: {len(off["movedPaths"])} settings that name a path are moved into '
                f'{os.path.join(p["root"], OUTSIDE)} in the clone only')
        settings = coldcopy._file_sum(os.path.join(p['home'], 'userdata', 'settings.json'))
        result['migrations'] = list(_db(before).get('pendingMigrations') or [])
        watch = space.Watch(cfg.backup_dir, p['margin'], p['keepWhy'], lambda: _restore_reserve(p))
        watch.look()  # settings and companions may already have grown since the clone
        with run.step('migrate') as facts:
            size, t0 = live.database_bytes(p['home']), time.monotonic()
            done = _t3([p['fork'], *MIGRATE, '--base-dir', p['home']], MIGRATE_TIMEOUT, watch.run)
            result['migrateSeconds'] = round(time.monotonic() - t0, 3)
            result['bytesGrown'] = live.database_bytes(p['home']) - size
            facts.update(seconds=result['migrateSeconds'], bytesGrown=result['bytesGrown'], exit=done.returncode)
            if done.returncode != 0:
                raise Failed(f'R2: {" ".join(MIGRATE)} exited {done.returncode}: {done.stderr.strip()[-300:]}')
            migrated = _db(_report(p, watch.run))  # R2 must have migrated: R3's server would else migrate unmeasured
            facts['pendingAfter'] = migrated.get('pendingMigrations')
            if (_applied(migrated) != _applied(_db(before)) + result['migrations']
                    or migrated.get('pendingMigrations') != [] or migrated.get('unknownMigrations')):
                raise Failed(f'R2: {" ".join(MIGRATE)} left the clone with applied {_applied(migrated)[-5:]} (last '
                             f'5), pending {migrated.get("pendingMigrations")}, unknown '
                             f'{migrated.get("unknownMigrations")}; expected {result["migrations"]} applied: the '
                             'server would migrate unmeasured')
        say(f'R2: migrated {result["migrations"]} in {result["migrateSeconds"]} s' if result['migrations'] else
            'R2: no migrations were pending')
        server, problems = None, []
        with tempfile.TemporaryDirectory(prefix='golive-rehearse-home-') as empty:
            try:
                with run.step('serve', port=p['port']) as facts:
                    t0, server = time.monotonic(), _serve(p, empty)
                    facts['pid'] = server.pid
                    watch.children.append(server)
                    _wait_ready(p, server, watch)
                    result['readySeconds'] = facts['seconds'] = round(time.monotonic() - t0, 3)
                with run.step('checks') as facts:
                    problems = _r4(cfg, before, _report(p, watch.run))
                    if server.poll() is not None:
                        problems.append(f'the rehearsal server died during the checks (exit {server.returncode})')
                    facts['problems'] = problems
            finally:
                if server is not None:
                    with run.step('stop-server') as facts:
                        facts['exit'] = _stop(server)
        wrote = watch.total()  # the switch reserves by these two (space.measured); growth: a disk that counts no writes
        result['bytesWritten'] = None if wrote is None else max(wrote, result['bytesGrown'])
        result['databaseBytes'] = size
        if problems:
            raise Failed('R4: ' + '; '.join(problems))
        with run.step('old-build-blocked') as facts:
            if coldcopy._file_sum(os.path.join(p['home'], 'userdata', 'settings.json')) != settings:
                raise Failed('R5: settings.json changed during the rehearsal')
            facts['old'], facts['reason'] = _preflight(p['old'], p['home'], p['protocol'], p['from'])
            want = 'blocked' if result['migrations'] else 'ready'
            if facts['old'] != want:
                raise Failed(f'R5: the old build\'s preflight on the migrated clone says {facts["old"]}; it should be '
                             f'{want}{"" if result["migrations"] else " (no migrations)"} (reason: {facts["reason"]})')
            result['oldBuildOnMigrated'] = facts['old']
        with run.step('restore') as facts:
            facts.update(coldcopy.restore(run, p['copy'], p['home'], from_home=cfg.home, version=p['from'],
                                          floor_bytes=p['floor']))
            facts['old'], why = _preflight(p['old'], p['home'], p['protocol'], p['from'])
            if facts['old'] != 'ready':
                raise Failed(f'R5: the old build\'s preflight on the restored clone says {facts["old"]}: {why}')
        try:  # the switch installs the archive this sum names: it must be the one that ran here, start to end
            again = live.staged_build(cfg.stage_dir, cfg.target_version)[1]
        except live.NotLive as e:
            raise Failed(f'the staged target cannot be read again after the rehearsal: {e}') from None
        if again != p['targetSha256']:
            raise Failed(f'the staged target changed during the rehearsal (archive sha256 {p["targetSha256"]} -> '
                         f'{again}): rehearse again')
        result['totalSeconds'] = round(time.monotonic() - began, 3)
        with run.step('result') as facts:
            facts.update(result)
        return result


def main(cfg, copy_dir, port, as_json, out, err):
    try:
        say = lambda line: print(line, file=err if as_json else out, flush=True)  # noqa: E731
        result = run_rehearse(cfg, copy_dir, port, say=say)
    except journal.Refused as e:
        print(f'Refused: {e}', file=err)
        return 1
    except (journal.Busy, journal.Unfinished, journal.Damaged, Failed, space.Low) as e:
        print(f't3-golive: rehearse: {e}' + ''.join(f'; {n}' for n in getattr(e, '__notes__', ())), file=err)
        return 1
    print(json.dumps(result, indent=2) if as_json else
          f'rehearsal passed: t3 {result["fromVersion"]} -> {result["targetVersion"]} on a clone of {result["copy"]}; '
          f'migrations {result["migrations"]} in {result["migrateSeconds"]} s, server ready in '
          f'{result["readySeconds"]} s', file=out)
    return 0
