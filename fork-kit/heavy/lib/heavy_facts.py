"""heavy facts: may this machine take one more piece of work? The capacity rule's answer as a free/v1 object.

  heavy facts [--kind KIND [--pending KIND=N,...]] [--mb MB] [--fresh]

Prints one free/v1 object (fork-kit/common/FREE.md) and exits 0 free, 75 busy, 1 when it cannot answer. --kind asks
for one piece of KIND: a kind of capacity-rule.json, a heavy job kind the rule knows as job-KIND (build: job-build),
or a dotted sub-kind A.B whose base prefix the rule knows as a job kind (test.unit: job-test, with its own peak
history in peaks.json), else a heavy job of a kind the rule does not know (the rule's unknownKinds.job: never cheap).
--mb alone asks for
one job that costs exactly MB, without the rule's job floor; with --kind it is the piece's declared MB and must fit too. Neither: the rule's
unknownKinds.job. "fits" says for every kind how many more pieces of it the rule admits now, one after another
(capacityFill up to the group's ceiling). --pending (with --kind; #2523): starts the caller has allowed that run
nowhere yet (T3's slot gate: starts that show no run, held slots, the rest of a batch), N of each KIND: the ask also
costs each of them at its own kind's price, the cost one ask of that kind alone is charged (pending_pieces), so three
pending writers cost three writers, never one. Every answer says "accepts": ["pending"], so a caller knows it may
pass them; an older kit refuses the option (exit 2), and its callers pass their sum as --mb instead.

The ledger comes from the kernel only, so the answer stands with T3 down or not installed. Memory, swap, PSI, cores
and container limits come from lib/capacity_readings.py (the shared reader's port: the same answers as
capacityReadings.ts). Pieces: heavy's admitted jobs (its live queue tickets; every ticket is a job, of the rule's
kind for its name or else unknownKinds.job; demand from the job's scope) and T3's agent scopes (any scope right below
an `app-t3code*` slice, a `t3code-*.scope` elsewhere with a note; a scope has no kind label, so it counts as
unknownKinds.other: a writer), plus the
other users' heavy jobs and agent scopes read from their user managers' cgroups (unknownKinds.job and writers).
Full tier: cgroup v2 and a user manager or delegated service. Machine tier: cgroup v2 and user.slice, but no user
manager of this user's (a CI runner's user: no lingering, no login session): it has no agent or heavy job scopes of
its own, every user's are counted as above, and so are every person's reservations (other_reserve_dirs: their
~/.config/t3-capacity/reserve.d; one that cannot be read, or not within HOME_SECONDS, #998, makes it basic), so it
gets the same answer as a caller with a user manager (a note and the reason say "machine-wide numbers"). Basic tier
(no cgroup v2, or neither a user manager nor user.slice): agents and other users' work cannot be counted, so the
answer is never free (a note says why). A signal that is
there but unreadable is "elevated": then only the rule's floors admit, never the budget; facts that cannot be read
admit nothing.

Reservations: lines `<MB or kind> <folder> [until=YYYY-MM-DD or ISO UTC time] [ttl=DUR] [idle=DUR]` (#861:
reservation_files, line_end, release_idle) in *.conf files of $T3_CAPACITY_RESERVE_DIR, else
~/.config/t3-capacity/reserve.d. A folder matches itself and what is below it, never a sibling that shares its
first letters (`/x/app` is not `/x/app-x`); its real path (links resolved) matches too. Each holds MB less what
its user's processes working in the folder use (RssAnon + RssShmem + VmSwap), and less what the agents and heavy
jobs with a process working in it still owe the rule (only what this decision charges: that room is held as debt
already, so it is counted once, #923). A process counts toward one reservation only (the deepest folder holding it,
then the first by name), and a piece's debt is split over its processes by their use, so no debt is taken off two
reservations (#945). It does not hold back a caller whose working folder is in it. Every line ends: at its until=
or ttl=, else RESERVE_DEFAULT_DAYS (7) after its file was last written; past its end, or broken, it holds nothing (a
note says so; t3-capacity prints the "expired" ones on a line of their own). Every person's readable reservations count in the full tier too (#800).
The machine file's heavy.capacity.reserveDirs (#844) names a folder others can read for a person whose home they
cannot: it is read for that person in place of their home's, and by that person as their own. Its holds
(held_cgroups) are cgroups outside the user managers, or a slice in a user's own manager (#949).

Readings are kept 5 seconds in /run/user/<uid>/heavy-facts-v<version>-<hash of the settings>.json, one file per
version and settings, so callers of one user with other settings (slice, queue, reservations folder) or another
kit version never read each other's file and each one's hold-down steps down on its own (#945) ($HEAVY_FACTS_CACHE
names one file instead; --fresh reads again; a user without /run/user/<uid>, as one with no user manager, uses
$TMPDIR or /tmp /heavy-facts-<uid>/, a folder only it can use; when that name is taken (someone else made it first)
or there is no temporary folder it can write, ~/.cache/heavy-facts-<host>-<machine id>/ in a home only it can change
and that no one else could swap (no machine id: -boot-<boot id>, removed a day after its last write, #998); none of
these is no cache, #951). The folder is opened once
(O_DIRECTORY|O_NOFOLLOW) and every file is reached through that handle, so a folder swapped for a link after its
check is never followed (#951). The
file is written whole through a rename; a cache that is old, from the future, broken, of another version, of other
settings or not this user's own is read again. The pressure level (and the swap free its trend needs; a state
without it waits one more read before it can step down) carries from one reading to the next (the rule's
hysteresis) while the last one is at most 5 minutes old; without a cache folder, with a cache file that is there but
cannot be used, or with no file of its own yet but another caller's written in the last 5 minutes beside it (another
version after an update, other settings), nothing can carry, so the level starts "elevated" (it never drops straight
to ok). Cache files of other settings or versions older than 5 minutes are removed. Learned
job costs: heavy's peaks (lib/heavy_queue.py reservation(); missing or broken: start). A job owes its kind's cost, or
heavy's own reservation for it when that is more (its ticket's mb is the piece's declared size, a floor of its cost
in the rule, #800). Learned agent costs: every reading of this user's own machine keeps, in agent-runs-v4.json beside
heavy's peaks, the highest demand (anon + shmem + swap) of each live agent scope whose unit names its kind (agent-units.json:
the units the server's slot gate learns from; a terminal, the preview browser or a shared scope never is); a scope
that is surely gone becomes one finished run of its kind, and each agent kind then costs what the server's agent
learning gives for its own runs (capacity_rule.learned_agent_mb, the same cases as agent-learning.json): the p95 of the
runs that ended in the last 24 hours, so an old spike stops pricing agents after a day; the start cost until 10 runs in
that window (none: the start cost, never an old highest), never above 4x it; a run read over less than 30 s never
lowers it. Per project (#882): each run keeps its agent's project (agent_project, an opaque key), and a project
with 10 runs in the window costs what its own runs give; every other agent, and a new one outside an agent scope,
costs the machine-wide value (per_project). A live agent scope owes its
unit's kind (none named: a writer). An untagged agent's own scope (an agent name, no kind: an orchestrator, the
assistant, a thread a person started; #1816) keeps its runs in agent-runs-untagged.json, never with the tagged
ones; once its project has 10 such runs in the window, an untagged agent there costs what they give, else its
project's writer cost as before. Other users' agents cost the start cost, never a learned one. A missing, broken,
older or newer file is no runs (the start cost; a v2 file's runs have no time, so they count as old, while its live
scopes are kept); a busy file lock skips learning once.
"""
import bisect, collections, datetime, errno, fcntl, fnmatch, hashlib, json, math, os, pwd, re, select, signal, stat, subprocess
import sys, time

CACHE_SECONDS, CARRY_SECONDS, ANSWER_SECONDS, STALE_TMP_SECONDS = 5, 300, 5, 60
EXIT_FREE, EXIT_BUSY, EXIT_ERROR = 0, 75, 1
CACHE_VERSION = 13                               # 3: reservations owedMb (#923); 4: full-tier pieceCaps (#951); 5: cpu (#1047)
#                                                 6: reservations until/ends; 7: dotted sub-kind resolution and learned costs
#                                                 8: a running job's owesMb; 9: job slice pressure attribution (#2850)
#                                                 10: verified empty job slice and idle recovery timer (#2850)
#                                                 11: agents marked `starting` (#2523)
#                                                 12: macOS CPU load and core count (#2661); 13: folder shares per piece
AGENT_SETTLE_SECONDS = 600                      # #2523: how long a new agent counts as `starting` (README.md there, as
#                                                 `AGENT_SETTLE_MS` in slotObserve.ts): the time the shared amount covers
AGENT_SCOPE_RE = re.compile(r'^t3code-[A-Za-z0-9_.:\\-]+\.scope\Z')
SCOPE_RE = re.compile(r'^[A-Za-z0-9_.:@-]{1,200}\.scope\Z')
TICKET_RE = re.compile(r'^t-[0-9]{1,15}-[0-9]{1,10}\.json\Z')
KIND_RE = re.compile(r'^(?=.{1,60}\Z)[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*\Z')
LEGACY_KIND_RE = re.compile(r'^[a-z0-9][a-z0-9_.-]{0,59}\Z')
USER_RE = re.compile(r'^user-([0-9]{1,10})\.slice\Z')
HOLD_LABEL_RE = re.compile(r'^[a-z0-9][a-z0-9_.-]{0,39}\Z')
CG_PART_RE = re.compile(r'^[A-Za-z0-9_.:@-]{1,200}\Z')
CACHE_FILE_RE = re.compile(r'^heavy-facts(-v[0-9]{1,4}-[0-9a-f]{16})?\.json\Z')   # an older kit's: heavy-facts.json
CACHE_KEYS = {'v', 'key', 'atMs', 'tier', 'facts', 'boxPsi', 'jobCapAtMs', 'idleJobBox', 'reservations', 'learned', 'carry', 'notes', 'load1',
              'cpu', 'queue', 'pressure'}
USERS = '/sys/fs/cgroup/user.slice'
MOUNTS_LIMIT = 1 << 22                          # the mount table read for automounts (#996: longer is a note)
RUN_USER = '/run/user'                          # the cache's folder: /run/user/<uid>
TMP_ROOT = None                                 # without it: <TMP_ROOT>/heavy-facts-<uid> (None: temp_root())
TMP_DIRS = ('/tmp',)                            # temp_root() after $TMPDIR


def test_env(name):
    """A test-only setting (#800): read only while HEAVY_TESTING=1 is set too, so one that leaks into an agent's or a
    service's environment (HEAVY_FACTS_ROOT, AGENT_SLOTS_ALIVE, T3_CAPACITY_HEAVY, AGENT_SLOTS_HEAVY) changes
    nothing a real caller sees."""
    return os.environ.get(name) if os.environ.get('HEAVY_TESTING') == '1' else None


MIB = 1024 * 1024
ROOT = test_env('HEAVY_FACTS_ROOT') or ''       # tests: /proc and /sys are read under this folder
BASIC_WHY = 'basic tier: no cgroup v2, or neither a systemd user manager for this user nor user.slice, so agents and ' \
            'other users\' work cannot be counted: never free here'
MACHINE_WHY = 'machine tier: no systemd user manager for this user, so it has no agents or heavy jobs of its own; ' \
              'judged on the machine-wide numbers (memory, swap, pressure, holds, every person\'s reservations, every ' \
              'user\'s heavy jobs and agents)'
MACOS_WHY = 'macos tier: no cgroups, so this user\'s T3 agents are counted from `ps -E` (one per ' \
            'T3CODE_THREAD_ID, using what its processes hold, RSS), and other users\' work and reservations cannot ' \
            'be seen; judged on vm_stat\'s available memory and the OS memory pressure level (no PSI, no swap counted)'


def _read(path, limit=1 << 16):
    with open(ROOT + path, 'rb') as f:
        return f.read(limit).decode('ascii', 'replace')


def _read_names(path, limit):
    """A file of path names (the mount table, /etc/passwd) as text, each byte kept as the file system names it
    (os.fsdecode: a non-ASCII name matches the same name from anywhere else), and whether it is longer than limit
    (#996 item 4)."""
    with open(ROOT + path, 'rb') as f:
        raw = f.read(limit + 1)
    return os.fsdecode(raw[:limit]), len(raw) > limit


def _valid_load(value):
    return float(value) if cr.is_num(value) and value >= 0 else None


def load1(host=None):
    """The 1-minute load average, or None when it cannot be read (never 0). Reads /proc/loadavg on Linux; on macOS
    or where /proc/loadavg does not exist, asks the host (os.getloadavg()). An unreadable or broken /proc/loadavg
    never falls back."""
    host = host or rd.RealHost(ROOT)
    if host.platform == 'darwin':
        read = {'error': 'missing'}
    else:
        read = rd._read_text(host, '/proc/loadavg')
        if 'text' in read:
            try:
                return _valid_load(float(read['text'].split()[0]))
            except (ValueError, IndexError):
                return None
    if read['error'] != 'missing':
        return None
    try:
        avg = host.load_avg() if hasattr(host, 'load_avg') else None
        return _valid_load(avg[0]) if isinstance(avg, (tuple, list)) and avg else None
    except (OSError, TypeError, ValueError, IndexError):
        return None


def cpu_reading(host):
    """The CPU readings of the brake (#1047): {'pressureSome10': the "some avg10" CPU pressure in percent (the share
    of time some runnable task waited for a CPU) or None, 'pressureSome60': "some avg60" or None, 'hostCores': the
    CPUs the machine has online (what load1 is a load of; /sys/devices/system/cpu/online on Linux, host.cpu_count()
    where that file does not exist) or None}. In a Linux container with a CPU limit (the cgroup root's cpu.max), its
    own cpu.pressure, not the host's /proc/pressure/cpu: the host can be busy while the container's share is free.
    Only the some line: a kernel before 5.13 writes no full line for the CPU. None: missing, turned off or unreadable."""
    if host.platform == 'darwin':
        return {'pressureSome10': None, 'pressureSome60': None, 'hostCores': rd._node_number(host.cpu_count)}
    capped = cr.is_num(rd._container_cpus(host, 'v2'))
    read = rd._read_text(host, rd.CGROUP + '/cpu.pressure' if capped else '/proc/pressure/cpu')
    some = rd._psi_line('some', read['text']) if 'text' in read else None
    m = re.search(r'^some avg10=[0-9]+\.[0-9]+ avg60=([0-9]+\.[0-9]+) ', read['text'], re.M | re.A) \
        if some is not None else None
    online = rd._read_text(host, '/sys/devices/system/cpu/online')
    cores = None
    if 'text' in online:
        cores = 0
        for part in online['text'].strip().split(','):
            lo, _, hi = part.partition('-')
            if not (lo.isdigit() and (hi or lo).isdigit()) or int(hi or lo) < int(lo):
                cores = None
                break
            cores += int(hi or lo) - int(lo) + 1
    elif online['error'] == 'missing':
        cores = rd._node_number(host.cpu_count)
    return {'pressureSome10': float(some) if some is not None and float(some) <= 100 else None,
            'pressureSome60': float(m.group(1)) if m and float(m.group(1)) <= 100 else None,
            'hostCores': cores or None}


def cpu_busy(rule, cpu, load):
    """Why the CPU is too busy for one more start of any kind (the rule's optional `cpu`, #1047; agents too since #882
    S7: an agent's tool children compete for the same cores), or None. Memory alone missed a machine whose CPU was
    taken by work outside heavy (containers its user started). CPU pressure decides where it is read (at or above
    pressureSomeAvg10Pct, or while the slower avg60 is still at or above pressureSomeAvg60Pct: the hysteresis, held by
    the kernel's own average, so no state is kept and a restart loses none); the 1-minute load only where it is not (at or above
    loadPerCorePercent of the host's online CPUs: the load is the host's, and it counts tasks waiting for I/O too, so
    it never overrides a pressure reading). A missing reading brakes nothing: the memory rule still decides."""
    c, cpu = rule.get('cpu'), cpu or {}
    if not c:
        return None
    psi, cores = cpu.get('pressureSome10'), cpu.get('hostCores')
    if psi is not None:
        if psi >= c['pressureSomeAvg10Pct']:
            return f'cpu pressure {psi:g}% (some avg10; the brake is {c["pressureSomeAvg10Pct"]:g}%)'
        slow, held = cpu.get('pressureSome60'), c.get('pressureSomeAvg60Pct')
        if cr.is_num(slow) and cr.is_num(held) and slow >= held:
            return f'cpu pressure {slow:g}% (some avg60; the brake holds until it is under {held:g}%)'
        return None
    if cr.is_num(load) and cr.is_num(cores) and cores > 0 and load * 100 >= cores * c['loadPerCorePercent']:
        return f'cpu load {load:g} on {cores:g} cores (no CPU pressure reading; the brake is ' \
            f'{c["loadPerCorePercent"]}% of the cores)'
    return None


CAP_WALK_DEPTH = 8        # cap_psi: cgroup levels below the root it looks at
CAP_WALK_DIRS = 4000      # ... and at most this many cgroups (one read pass stays in milliseconds)
CAP_AT_LIMIT_PERCENT = 90  # a cgroup "sits at its own limit" when its memory.current is at least this share of it


def _at_limit(host, rel):
    """True at the tighter memory limit, False with room, None if we cannot establish either."""
    folder = rd.CGROUP + rel + '/'
    limits = []
    for name in ('memory.high', 'memory.max'):
        text = (rd._text_of(host, folder + name) or '').strip()
        if text != 'max':
            if not re.fullmatch(r'[0-9]{1,19}', text, re.ASCII):
                return None
            limits.append(int(text))
    if not limits:
        return False
    current = rd._one_number(rd._text_of(host, folder + 'memory.current'))
    return None if current is None else current * 100 >= min(limits) * CAP_AT_LIMIT_PERCENT


def cap_psi(host, m, job_box):
    """#2188: the most stalled capped cgroup and whether it is below a job slice with room.
    Never attribute a sibling's stall or the slice's own reclaim to a job. Keep no paths between reads."""
    if m.get('cgroup') != 'v2':
        return None, False
    best, source, seen, todo = None, None, 0, [('', 0)]
    while todo and seen < CAP_WALK_DIRS:
        rel, depth = todo.pop()
        seen += 1
        if rel and _at_limit(host, rel):
            psi = rd._psi_of(rd._read_text(host, rd.CGROUP + rel + '/memory.pressure'))
            if isinstance(psi, dict) and (best is None or psi['someAvg10Pct'] > best['someAvg10Pct']):
                best, source = psi, rel
        if depth >= CAP_WALK_DEPTH:
            continue
        try:
            with os.scandir(host.root + rd.CGROUP + rel) as it:
                todo.extend((rel + '/' + e.name, depth + 1) for e in it if e.is_dir(follow_symlinks=False))
        except OSError:
            continue
    if not source or not _at_limit(host, source):   # gone or no longer capped by the end of the walk
        return None, False
    return best, source.startswith(job_box + '/') and _at_limit(host, job_box) is False


def cg(path):
    """A /sys/fs/cgroup/... folder as the shared reader names it (below the cgroup root)."""
    return path[len(rd.CGROUP):]


def manager_path(uid):
    service = delegation.current(ROOT)
    return rd.CGROUP + service if service else f'{USERS}/user-{uid}.slice/user@{uid}.service'


def agent_scopes(manager, errors=None):
    """(T3's agent scope folders, the outermost app-t3code slice folder or None, notes) under the user manager's
    cgroup. Every scope right below an `app-t3code*` slice is an agent, whatever its name (an escaped label, `\x2d`,
    too); a `t3code-*.scope` anywhere else below the manager (T3 run under a slice of another name) counts as one too,
    with a note, so a scope outside the usual place is never left out (#800). errors (a list): every folder it
    cannot list is added to it (os.walk skips one without a word)."""
    scopes, box, notes = [], None, []
    for dirpath, dirs, _files in os.walk(ROOT + manager, onerror=None if errors is None else errors.append):
        rel = dirpath[len(ROOT):]
        name = os.path.basename(rel)
        parent = os.path.basename(os.path.dirname(rel))
        if name.startswith('app-t3code') and name.endswith('.slice') and (box is None or len(rel) < len(box)):
            box = rel
        if name.endswith('.scope') and rel != manager and (
                parent.startswith('app-t3code') and parent.endswith('.slice') or AGENT_SCOPE_RE.match(name)):
            scopes.append(rel)
            if not (parent.startswith('app-t3code') and parent.endswith('.slice')):
                notes.append(f'agent scope {name[:80]} is not below an app-t3code slice: counted as an agent')
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if d.endswith(('.slice', '.scope', '.service'))]
    return sorted(scopes), box, notes


def waiter_notes(t, installed):
    """#2886: notes on waiting ticket t: its heavy runs another kit than the one installed now (a ticket of a kit
    before #2886 names none), or its capacity check gives an error instead of an answer."""
    what = f'waiting job {str(t.get("kind"))[:40]} (pid {t.get("pid")})'
    kit = t.get('kit')
    out = []
    if kit != installed:
        name = os.path.basename(kit)[:64] if isinstance(kit, str) else None
        out.append(f'{what} runs {f"kit {name}" if name else "an older kit"}, not the one installed now')
    if isinstance(t.get('checkError'), str) and t['checkError']:
        out.append(f'{what}: its capacity check gives an error, not an answer: {t["checkError"][:300]}')
    return out


def tickets(queue_dir):
    """heavy's live tickets, read only: a ticket no heavy holds is skipped (heavy itself removes it), a live one
    that cannot be read is an admitted job of an unknown kind."""
    out = []
    try:
        names = sorted(n for n in os.listdir(queue_dir) if TICKET_RE.match(n))
    except OSError:
        return out
    for name in names:
        try:
            fd = os.open(os.path.join(queue_dir, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                continue                            # nobody holds it: that heavy is gone
            except OSError as e:
                if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    continue
            try:
                data = json.loads(os.read(fd, 65536).decode('utf-8'))
                if not (isinstance(data, dict) and isinstance(data.get('kind'), str)
                        and data.get('state') in ('waiting', 'admitted')):
                    raise ValueError
            except ValueError:
                # #981: it names no scope, so read_machine counts its job's scope again as a plain job (no ticket
                # names it): counted twice, the safe side; it cannot be told which scope is its own
                data = {'kind': '', 'state': 'admitted'}
            out.append(data)
        finally:
            os.close(fd)
    return out


def starting(queue_dir):
    """#3367: the scopes of this user's admitted jobs without --kind that systemd is still making (heavy_queue.Starting),
    read only. A note no heavy holds is skipped: that heavy is gone."""
    out = []
    try:
        names = sorted(n for n in os.listdir(queue_dir) if n.startswith('s-') and SCOPE_RE.match(n[2:]))
    except OSError:
        return out
    for name in names:
        try:
            fd = os.open(os.path.join(queue_dir, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                out.append(name[2:])
        finally:
            os.close(fd)
    return out


def _dotted_job_kind(rule, kind):
    """The rule's job kind for a valid kind name: exact match (NAME or job-NAME), then longest matching dotted prefix
    (A.B.C -> A.B -> A, each as NAME or job-NAME), else None. Malformed names (leading/trailing dots, empty segments)
    fail closed to None."""
    if not isinstance(kind, str) or not KIND_RE.match(kind):
        return None
    parts = kind.split('.')
    for i in range(len(parts), 0, -1):
        prefix = '.'.join(parts[:i])
        for k in (prefix, 'job-' + prefix):
            if k in rule['kinds'] and rule['kinds'][k]['group'] == 'job':
                return k
    return None


def ask_kind(rule, kind):
    """The rule's kind for an asked name: itself (any group), else a job kind for NAME or a dotted prefix of it
    (test.unit -> job-test, test.unit.fast -> job-test), else a heavy job of a kind the rule does not know
    (unknownKinds.job): `heavy facts` is heavy's verb, so an unknown or malformed name is a job, never a writer."""
    if isinstance(kind, str) and kind in rule['kinds']:
        return kind
    found = _dotted_job_kind(rule, kind)
    return found if found is not None else rule['unknownKinds']['job']


def ticket_kind(rule, kind):
    """A heavy ticket is always a job: the rule's job kind for its name or a dotted prefix of it (NAME or job-NAME;
    test.unit -> job-test), else unknownKinds.job."""
    found = _dotted_job_kind(rule, kind)
    if found is not None:
        return found
    return rule['unknownKinds']['job']


def folder_prefixes(folder):
    """A reservation's folder as prefixes that end in exactly one '/': as written and with its links resolved."""
    out = []
    for f in (folder, os.path.realpath(folder)):
        p = f.rstrip('/') + '/'
        if p not in out:
            out.append(p)
    return out


def under(cwd, prefixes):
    """Is the working folder cwd the reservation's folder or below it (never a sibling sharing its first letters)?"""
    c = cwd.rstrip('/') + '/'
    return any(c.startswith(p) for p in prefixes)


def job_start_mb(kind, default_mb, rule=None):
    """(MB, how) a heavy job of `kind` starts from without --mb: its rule job kind's startMb (test.unit -> job-test
    768; an unknown kind -> unknownKinds.job's), else default_mb: a kind whose cost adds a declared size (its ticket's
    mb is that size), or a rule that cannot be read."""
    try:
        rule = rule or cr.shipped_rule()
        rk = ticket_kind(rule, kind)
        spec = rule['kinds'][rk]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return default_mb, f'default (the capacity rule cannot be read: {e})'
    if spec.get('plusDeclared') or not (cr.is_num(spec.get('startMb')) and 64 <= spec['startMb'] <= 1 << 20):
        return default_mb, f'default ({rk} has no start cost of its own)'
    return int(math.ceil(spec['startMb'])), f'{rk} start cost'


def mb_floor_note(kind, mb, rule=None):
    """The line heavy says when a queued job's --mb is below what `heavy facts` and t3-capacity count it at anyway: its
    capacity-rule kind's start cost is a floor no --mb lowers (--mb only raises a cost), and a kind the rule does not
    know (nor a dotted name of one) counts as unknownKinds.job, whose floor is the largest (unknown kinds fail closed,
    kind_learned). None when --mb counts, or the rule cannot be read."""
    try:
        rule = rule or cr.shipped_rule()
        if mb is None:
            return None
        known = _dotted_job_kind(rule, kind)
        rk = known if known is not None else rule['unknownKinds']['job']
        floor = cr.cost_of(rule, rk, None, None)['mb']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if rule['kinds'][rk].get('plusDeclared') or mb >= floor:
        return None
    if known is not None:
        return f'--kind {kind}: counted as {rk}, whose cost is at least {floor} MB: --mb {mb} does not lower it'
    names = ', '.join(sorted(k[len('job-'):] for k, v in rule['kinds'].items()
                             if v.get('group') == 'job' and k.startswith('job-') and k != rk))
    return (f'--kind {kind}: the capacity rule does not know this kind, so it counts the job as {rk} (at least '
            f'{floor} MB) and --mb {mb} does not lower that; to have --mb count, name the kind after one it knows '
            f'({names}) as <known>.{kind}')


DURATION_RE = re.compile(r'^([0-9]{1,6})([smhd])\Z')


def duration(text):
    """Seconds of `30m`, `2h`, `1d`, `90s`; ValueError for anything else."""
    m = DURATION_RE.match(text)
    if not m:
        raise ValueError(f'{text!r} is not a duration like 30m, 2h, 1d')
    return int(m.group(1)) * {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}[m.group(2)]


RESERVE_DEFAULT_DAYS = 7                        # a line without until= ends this long after its file was written
LAST_END_S = datetime.datetime(9000, 1, 1, tzinfo=datetime.timezone.utc).timestamp()   # every later end is this
FUTURE_SLACK_SECONDS = 300                      # a file time this far ahead of the clock is "in the future"
EXPIRED_RE = re.compile(r'^reservation \S+ expired\b')    # the notes t3-capacity prints on their own line


def end_text(end_s, date_only):
    """An end as the reservation line writes it: the date for until=YYYY-MM-DD (it holds through that UTC day), else
    the UTC minute it ends at."""
    t = datetime.datetime.fromtimestamp(end_s, datetime.timezone.utc)
    if date_only:
        return (t - datetime.timedelta(days=1)).date().isoformat()
    return t.strftime('%Y-%m-%dT%H:%MZ')


def until_end(value):
    """(end in seconds since the epoch, whether it was a date) of an until= value, ValueError when it is neither
    YYYY-MM-DD (it holds through that UTC day) nor an ISO time (Z, an offset, or none: UTC)."""
    if re.match(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z', value):
        d = datetime.date.fromisoformat(value)
        return datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp() + 86400, True
    if not re.match(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(Z|[+-][0-9]{2}:?[0-9]{2})?\Z', value):
        raise ValueError(f'{value!r} is not a date (YYYY-MM-DD) or an ISO UTC time (YYYY-MM-DDTHH:MMZ)')
    t = datetime.datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    t = t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)
    return t.timestamp(), False


def line_end(words, mtime, now_s):
    """When one reservation line ends: (end in seconds, how: 'until', 'ttl' or 'default', its text, notes). Every
    line has an end (owner 2026-11-28: a temporary reservation stayed for 13 days and nobody was told): the earliest
    of its until= and ttl= (from its file's time), else RESERVE_DEFAULT_DAYS after its file was last written. A bad
    until= or ttl= is a note and the line ends as without it (never sooner than it would, never never)."""
    ends, notes = [], []
    for w in words[2:]:
        key, _eq, value = w.partition('=')
        try:
            if key == 'until':
                end, date_only = until_end(value)
                ends.append((end, 'until', date_only))
            elif key == 'ttl':
                ends.append((mtime + duration(value), 'ttl', False))
        except (ValueError, OverflowError) as e:
            notes.append(f'{key}= not read ({e}): it ends as without it')
    if not ends:
        ends.append((mtime + RESERVE_DEFAULT_DAYS * 86400, 'default', False))
    end, how, date_only = min(ends)
    if end > LAST_END_S:                        # past what a date can show (until=9999-12-31, a ttl in days past year 9000)
        end, date_only = LAST_END_S, False
    return end, how, end_text(end, date_only), notes


def expired_note(name, how, text):
    """The note of a line past its end: what t3-capacity prints on a line of its own (EXPIRED_RE)."""
    why = {'until': f'its until={text} is over',
           'ttl': f'its ttl= since its file was last written ended {text} (touch the file to renew it)',
           'default': f'it has no until=, so it ended {text}, {RESERVE_DEFAULT_DAYS} days after its file was last '
                      f'written'}[how]
    return f'reservation {name} expired: {why}; it holds nothing: delete the line (or give it a new until=)'


def reservation_files(cfg_dir, now, owner=None, size=None, listing=None):
    """The reservations in one reserve.d: ([{name, prefixes, mb, useMb, owedMb, uid, idleAt, procs, until, ends}],
    notes, blind). owner: None for the caller's own folder (missing or unreadable files hold nothing, as before);
    (name, uid) for another user's (the machine tier): a folder or file that is there but cannot be read is 'blind'
    (never free), and only plain files are read (no FIFO can stop the reading). A line is `<MB or kind> <folder>
    [until=DATE or ISO time] [ttl=DUR] [idle=DUR]` (#861): a kind is sized by size(kind), the rule's cost for it
    (learned from heavy's peaks); ttl ends it DUR after its file was last written (touch it to renew); idle (see
    release_idle) lets it hold nothing once nobody works in its folder and its file was not written for DUR. Every
    line ends (line_end): one without until= or ttl= RESERVE_DEFAULT_DAYS after its file was last written. An
    unknown word is ignored with a note, never read as a smaller size. listing: a list that gets one entry per line
    and per file that cannot be read (`t3-capacity --reservations`, the gardener's reminder), the same reading."""
    now_s = now.timestamp()
    out, notes, blind = [], [], []
    tag = f'{owner[0]}:' if owner else ''
    listed, listing = listing is not None, [] if listing is None else listing
    try:
        files = sorted(f for f in os.listdir(cfg_dir) if f.endswith('.conf'))
    except (FileNotFoundError, NotADirectoryError):
        return out, notes, blind
    except OSError as e:
        if owner:
            blind.append(f'reservations of user {owner[0]} cannot be read ({e.strerror or e}): never free here')
        else:
            notes.append(f'the reservations folder cannot be read ({e.strerror or e}): its reservations hold nothing')
        listing.append({'file': None, 'line': None, 'state': 'unreadable', 'note': f'{e.strerror or e}'})
        return out, notes, blind
    for f in files:
        try:
            fd = os.open(os.path.join(cfg_dir, f), os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK |
                         (os.O_NOFOLLOW if owner else 0))
            try:
                st = os.fstat(fd)
                if owner and not stat.S_ISREG(st.st_mode):
                    raise OSError(errno.EINVAL, 'not a plain file')
                data = os.read(fd, 1 << 16)
                if len(data) == 1 << 16:            # longer than that: its whole lines only
                    data = data[:data.rfind(b'\n') + 1]
                lines = data.decode('utf-8').splitlines()
            finally:
                os.close(fd)
        except (OSError, UnicodeDecodeError) as e:
            if owner:
                blind.append(f'reservation {tag}{f} cannot be read ({e.__class__.__name__}): never free here')
            else:
                notes.append(f'reservation {f} cannot be read ({e.__class__.__name__}): holds nothing')
            listing.append({'file': f, 'line': None, 'state': 'unreadable', 'note': e.__class__.__name__})
            continue
        future = st.st_mtime > now_s + FUTURE_SLACK_SECONDS
        for n, line in enumerate(lines, 1):
            words = line.split()
            if not words or words[0].startswith('#'):
                continue
            entry = {'file': f, 'line': n, 'state': 'ignored', 'note': None}
            listing.append(entry)
            try:
                if not (len(words) >= 2 and words[1].startswith('/')
                        and (words[0].isdigit() or size is not None and LEGACY_KIND_RE.match(words[0]))):
                    raise ValueError('not "<MB or kind> <absolute folder>"')
                end, how, text, more = line_end(words, st.st_mtime, now_s)
                mb = int(words[0]) if words[0].isdigit() else size(words[0])
            except (ValueError, OverflowError) as e:
                notes.append(f'reservation {tag}{f}:{n} ignored ({e})')
                entry['note'] = str(e)
                continue
            notes += [f'reservation {tag}{f}:{n}: {m}' for m in more]
            entry.update(mb=mb, kind=None if words[0].isdigit() else words[0], folder=words[1], until=text,
                         endsAt=datetime.datetime.fromtimestamp(end, datetime.timezone.utc).isoformat(
                             timespec='seconds'), endsFrom=how, fileTimeFuture=future and how != 'until',
                         folderMissing=listed and not os.path.isdir(words[1]), note='; '.join(more) or None)
            if end <= now_s:
                entry['state'] = 'expired'
                notes.append(expired_note(f'{tag}{f}:{n}', how, text))
                continue
            entry['state'] = 'active'
            # idle= only ever lets a line hold less once it is read whole: a bad one is a note and the line holds
            # as if it were not there (never less than before #861)
            idle_at = None
            for w in words[2:]:
                key, _eq, value = w.partition('=')
                if key == 'idle':
                    try:
                        idle_at = st.st_mtime + duration(value)
                    except ValueError as e:
                        notes.append(f'reservation {tag}{f}:{n}: {key}= not read ({e}): it holds as without it')
            out.append({'name': tag + f[:-5], 'prefixes': folder_prefixes(words[1]), 'mb': mb,
                        'useMb': 0, 'owedMb': 0, 'uid': owner[1] if owner else os.getuid(), 'idleAt': idle_at,
                        'procs': 0, 'until': text, 'ends': end})
    return out, notes, blind


def login_range():
    """The user ids of people (UID_MIN..UID_MAX of /etc/login.defs; 1000..60000 when not set there)."""
    lo, hi = 1000, 60000
    try:
        for line in _read('/etc/login.defs').splitlines():
            words = line.split()
            if len(words) >= 2 and words[0] in ('UID_MIN', 'UID_MAX') and words[1].isdigit():
                lo, hi = (int(words[1]), hi) if words[0] == 'UID_MIN' else (lo, int(words[1]))
    except OSError:
        pass
    return lo, hi


def autofs_points():
    """(the mount points and their fstype from this machine's mount table, for on_autofs(); a note or None). [] when
    it cannot be read or is longer than MOUNTS_LIMIT (#996 item 4: a home whose mount line was cut off read as not
    mounted; the note names it): then every home is read, as before #951. A point's octal escapes (\\040 for a space,
    \\303\\274 for ü) are undone byte by byte and the bytes decoded as the file system names them, as the homes
    from /etc/passwd are, so a non-ASCII home matches its own mount."""
    try:
        with open(ROOT + '/proc/self/mountinfo', 'rb') as f:
            raw = f.read(MOUNTS_LIMIT + 1)
    except OSError:
        return [], None
    if len(raw) > MOUNTS_LIMIT:
        return [], f'the mount table is longer than {MOUNTS_LIMIT >> 20} MiB: every home is read (autofs ones too)'
    out = []
    for line in raw.splitlines():
        left, sep, right = line.partition(b' - ')
        f = left.split()
        if sep and len(f) >= 5:
            point = os.fsdecode(re.sub(rb'\\([0-7]{3})', lambda m: bytes([int(m.group(1), 8) & 0xff]), f[4]))
            out.append((point, os.fsdecode(right.split()[0]) if right.split() else ''))
    return out, None


def on_autofs(home, mounts):
    """True when the deepest mount covering `home` is an automount trigger: reading it would mount it (#951, an autofs
    home that is mounted already is its own deeper mount and is read)."""
    deepest = None
    for point, fstype in mounts:
        if home == point or home.startswith(point.rstrip('/') + '/'):
            if deepest is None or len(point) >= len(deepest[0]):
                deepest = (point, fstype)
    return deepest is not None and deepest[1] == 'autofs'


def other_reserve_dirs(uid, listed=None):
    """For the machine tier (#844): every other person's reserve.d, ([(user name, uid, folder)], blind, notes).
    listed: {user name: folder} of the machine file's heavy.capacity.reserveDirs (#844): that folder is read for that
    person in place of their home's (a home closed to others then needs no opening), also for a person without a
    home or session here (uid -1 when the name is not known). The
    people are the /etc/passwd entries in login_range() and every user.slice user in it; a user with a session but no
    home that can be found is 'blind'. Root and system users are not read (their homes are closed to others). A
    person without a session whose home is behind an automount trigger is not read (#951: each read would mount
    every home); one with a session is, so a reservation counts again from their next login, as with NSS users."""
    lo, hi = login_range()
    homes, blind = {}, []
    try:
        for line in _read_names('/etc/passwd', 1 << 22)[0].splitlines():
            f = line.split(':')
            if len(f) >= 7 and f[2].isdigit() and lo <= int(f[2]) <= hi and int(f[2]) != uid:
                homes.setdefault(int(f[2]), (f[0], f[5]))
    except OSError:
        pass
    notes = []
    try:
        names = os.listdir(ROOT + USERS)
    except OSError as e:
        # #996 item 6: sessions that cannot be known are not "no session": every home is read, as before #951
        names, sessions = [], None
        notes.append(f'{USERS} cannot be listed ({e.strerror or e}): sessions cannot be known, every home is read '
                     f'(autofs ones too)')
    else:
        sessions = {int(m.group(1)) for m in map(USER_RE.match, names) if m}
    for name in sorted(names):
        m = USER_RE.match(name)
        u = int(m.group(1)) if m else None
        if u is None or u == uid or not lo <= u <= hi or u in homes:
            continue
        try:
            pw = pwd.getpwuid(u)
            homes[u] = (pw.pw_name, pw.pw_dir)
        except KeyError:
            blind.append(f'user {u} has a session but no home that can be found: its reservations cannot be read')
    listed = dict(listed or {})
    mounts, note = autofs_points() if sessions is not None else ([], None)
    notes += [note] if note else []
    out, skipped = [], []
    for u, (n, h) in sorted(homes.items()):
        if n in listed:
            out.append((n, u, ROOT + listed.pop(n)))
            continue
        if not os.path.isabs(h) or h == '/':
            continue
        if mounts and u not in sessions and on_autofs(os.path.normpath(h), mounts):
            skipped.append(n)
            continue
        out.append((n, u, os.path.join(ROOT + h, '.config', 't3-capacity', 'reserve.d')))
    if skipped:
        notes.append(f'reservations not read for {len(skipped)} people without a session whose home is not mounted '
                     f'(autofs): {", ".join(skipped[:5])}{" ..." if len(skipped) > 5 else ""}')
    for n, folder in sorted(listed.items()):        # named in the machine file, not a person read above
        try:
            u = pwd.getpwnam(n).pw_uid
        except KeyError:
            u = -1
            notes.append(f'reserveDirs: user {n} is not known here: its reservations hold for everyone')
        if u != uid:
            out.append((n, u, ROOT + folder))
    return out, blind, notes


HOME_SECONDS = 1                                # #998 item 4: one home's reserve.d (a hung network home gives up)
HOMES_SECONDS = 2.5                             # all of them, well inside ANSWER_SECONDS


def read_homes(dirs, now, size):
    """#998 item 4: reservation_files() of every (name, uid, folder) in dirs, in order, each within HOME_SECONDS and
    all within HOMES_SECONDS, so one hung network or autofs home never stalls `heavy facts`. They are read in a child
    process (a read stuck in the kernel cannot be stopped in this one) that holds none of this process's files (its
    output pipes, any lock), so a child that never ends keeps nothing open; one that does not answer in time is
    killed and a new one reads the homes after its home. A home not read in time is 'blind', as one that cannot be
    read is. Without a child (fork refused): read here, as before #998, with a note."""
    out, i, deadline = [], 0, time.monotonic() + HOMES_SECONDS
    while i < len(dirs):
        r = w = None
        try:
            r, w = os.pipe()
            pid = os.fork()
        except OSError as e:
            for fd in (r, w):
                if fd is not None:
                    os.close(fd)
            rest = [reservation_files(folder, now, (name, u), size) for name, u, folder in dirs[i:]]
            rest[0][1].insert(0, f'homes read without a time limit (no child process: {e.strerror or e})')
            return out + rest
        if pid == 0:                                # the child: never returns
            try:
                os.close(r)
                null = os.open(os.devnull, os.O_RDWR)
                for fd in (0, 1, 2):
                    os.dup2(null, fd)
                os.closerange(3, w)
                os.closerange(w + 1, 1 << 16)
                for name, u, folder in dirs[i:]:
                    line = json.dumps(reservation_files(folder, now, (name, u), size)).encode() + b'\n'
                    while line:
                        line = line[os.write(w, line):]
            finally:
                os._exit(0)
        os.close(w)
        buf, got, gone = b'', [], False
        poll = select.poll()
        poll.register(r, select.POLLIN)
        try:
            while i + len(got) < len(dirs) and not gone:
                wait = min(HOME_SECONDS, deadline - time.monotonic())
                if wait <= 0 or not poll.poll(wait * 1000):
                    break                           # this home hung: the child is given up
                chunk = os.read(r, 1 << 16)
                gone = not chunk
                buf += chunk
                *lines, buf = buf.split(b'\n')
                got += [json.loads(line) for line in lines]
        finally:
            os.close(r)
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            for _ in range(20):                     # reaped when it ends soon; one stuck in the kernel is left
                try:
                    if os.waitpid(pid, os.WNOHANG)[0]:
                        break
                except ChildProcessError:
                    break
                time.sleep(0.01)
        out += [tuple(x) for x in got]
        i += len(got)
        if i < len(dirs):                           # the home it was reading did not answer (in time)
            name = dirs[i][0]
            late = not gone and time.monotonic() >= deadline
            why = ('its reader stopped' if gone else
                   f'not read within {HOMES_SECONDS if late else HOME_SECONDS:g} s: a hung network home?')
            out.append(([], [], [f'reservations of user {name} cannot be read ({why}): never free here']))
            i += 1
            if late:                                # no time left: the rest are not read either
                out += [([], [], [f'reservations of user {n} cannot be read (not read within {HOMES_SECONDS:g} s): '
                                  f'never free here']) for n, _, _ in dirs[i:]]
                break
    return out


def best(res, uid, cwd):
    """The one reservation a process of `uid` working in `cwd` counts toward: the deepest folder of that user's that
    holds cwd, the first by name when two hold it as deep (#945: never two, so nothing is taken off twice)."""
    found, depth = None, -1
    for r in res:
        if r['uid'] != uid:
            continue
        d = max((len(p) for p in r['prefixes'] if under(cwd, [p])), default=-1)
        if d > depth:
            found, depth = r, d
    return found


def process_memory(pid):
    status = dict(line.split(':', 1) for line in _read(f'/proc/{pid}/status').splitlines() if ':' in line)
    kb = sum(int(status.get(k, '0 kB').split()[0]) for k in ('RssAnon', 'RssShmem', 'VmSwap'))
    return status, kb


def count_in_reservations(res, owners, pieces):
    """Each reservation's useMb (what its user's processes working in it use: RssAnon + RssShmem + VmSwap) and
    each piece's shares for computing owedMb after caller and mode selection. Every process counts toward one
    reservation only (best()), and a piece's debt is split over its processes by their use (equally when they use
    nothing), each share going to that process's reservation, so a piece's debt is taken off once at most (#945).
    owners: {pid: piece index}. A process whose working folder cannot be read (another
    user's, for a caller that is not root) counts toward none: its reservation keeps holding that room."""
    if not res:
        return
    uids = {r['uid'] for r in res}
    procs = {}                                      # pid: (uid, cwd or None, kB)
    for pid in os.listdir(ROOT + '/proc'):
        try:
            if not pid.isdigit():
                continue
            uid = os.stat(f'{ROOT}/proc/{pid}').st_uid
            if uid not in uids and pid not in owners:
                continue
            _, kb = process_memory(pid)
        except (OSError, ValueError, IndexError):
            continue                                # gone meanwhile, or not readable
        try:
            cwd = os.readlink(f'{ROOT}/proc/{pid}/cwd')
        except OSError:
            cwd = None
        procs[pid] = (uid, cwd, kb)
    indices = {id(r): str(i) for i, r in enumerate(res)}  # JSON keys stay the same on a cache hit
    matches = {}
    for pid, (uid, cwd, kb) in procs.items():
        r = best(res, uid, cwd) if cwd else None
        if r:
            r['useMb'] += kb / 1024
            matches[pid] = indices[id(r)]
        for o in res if cwd else ():                # works in every folder of that user's that holds cwd: an outer
            if o['uid'] == uid and under(cwd, o['prefixes']):   # one with idle= is not idle (its use goes to one)
                o['procs'] = o.get('procs', 0) + 1
    members = {}
    for pid, i in owners.items():
        if pid in procs:
            members.setdefault(i, []).append(pid)
    for i, pids in members.items():
        total = sum(procs[p][2] for p in pids)
        for p in pids:
            if p in matches:
                key, kb = matches[p], procs[p][2]
                shares = pieces[i].setdefault('folderShares', {})
                shares[key] = shares.get(key, 0) + (kb / total if total else 1 / len(pids))


def release_idle(res, now_s):
    """#861: a reservation with idle=DUR holds nothing once no process of its user works in its folder and its file
    was not written for DUR (the room is kept for work that comes back soon, not for good). Only where the processes
    can be seen: its user's own, or any for root; another user's processes in it cannot be seen by a caller that is
    not root, so their idle= is not applied there (it holds, stricter). Returns notes."""
    notes = []
    for r in res:
        if r.get('idleAt') is None or r['procs'] or now_s < r['idleAt']:
            continue
        if r['uid'] != os.getuid() and os.geteuid() != 0:
            continue
        notes.append(f'reservation {r["name"]} is idle (nobody works in its folder, its file not written since '
                     f'{int(now_s - r["idleAt"])} s past its idle=): holds nothing')
        r['mb'] = 0
    return notes


def _hold_cgroup(value):
    parts = value.split('/')
    if len(parts) > 16 or any(p in ('.', '..') or not CG_PART_RE.match(p) for p in parts):
        return 'must be a folder below the cgroup root, like "ci.slice/ci-runners.slice"'
    if parts[0] == 'user.slice' and not user_manager_slice(value):
        return 'is below user.slice, whose heavy jobs and agents are counted already (it would count them twice); ' \
            'only a slice of a user manager, like "user.slice/user-1000.slice/user@1000.service/ci-light.slice"'
    return None


def user_manager_slice(cgroup):
    """#949: (uid, the manager's folder below the cgroup root) when cgroup is a slice in a user's systemd manager,
    user.slice/user-<uid>.slice/user@<uid>.service/<name>.slice (its nested slices too), else None."""
    parts = cgroup.split('/')
    m = USER_RE.match(parts[1]) if len(parts) >= 4 and parts[0] == 'user.slice' else None
    if not m or parts[2] != f'user@{m.group(1)}.service' or not all(p.endswith('.slice') for p in parts[3:]):
        return None
    return int(m.group(1)), '/'.join(parts[:3])


def _users(value):
    ok = len(value) <= 32 and all(isinstance(g, str) and 0 < len(g) <= 64 for g in value)
    return None if ok else 'must be a list of at most 32 user name patterns (like "ci-*")'


def _label(value):
    return None if HOLD_LABEL_RE.match(value) else 'lower-case letters, digits, _ . -; at most 40'


def hold_spec(required):
    """One hold of heavy.capacity.holds (machine_file.fields spec; required: machine_file.REQUIRED)."""
    return {'label': (str, required, _label), 'cgroup': (str, required, _hold_cgroup),
            'inUseFromMb': (int, 1024, lambda v: None if 0 <= v <= 1 << 24 else 'must be 0 to 16777216'),
            'budgetMb': (int, 6144, lambda v: None if 1 <= v <= 1 << 24 else 'must be 1 to 16777216'),
            'users': (list, [], _users)}


MAX_HOLDS = 8
MAX_RESERVE_DIRS = 8
USER_NAME_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}\Z')


def _reserve_dir(value):
    parts = value.split('/')
    ok = (value.startswith('/') and value != '/' and len(value) <= 512 and not value.endswith('/')
          and all(p not in ('.', '..') for p in parts[1:]) and '' not in parts[1:])
    return None if ok else 'must be an absolute folder, like "/var/lib/t3-capacity/owner/reserve.d"'


def reserve_dir_spec(required):
    """One entry of heavy.capacity.reserveDirs (#844): the folder that holds one person's reservations."""
    return {'user': (str, required, lambda v: None if USER_NAME_RE.match(v) else 'must be a user name'),
            'dir': (str, required, _reserve_dir)}


def capacity_settings(mf, section_spec, path=None, owner_uid=0):
    """heavy.capacity of the machine file (mf: fork-kit/common/machine_file.py): {'holds': [...], 'reserveDirs': [...],
    'ceilings': {group: n}, 'growthBlocks': bool, 'zeroAgentGrowth': bool, 'mode': one of MODES,
    'booking': heavy.queue.booking ('recent' or 'highest')}. Trials require literal true. An unknown mode means "reserve" (#2850: a typo cannot keep the new rule on). A broken safety
    setting raises mf.MachineFileError naming the key. `ceilings` ({"agent": n, "job": n}, either may be left out) is this
    machine's safety stop for a broken reading (#882 S7), in place of the rule's; memory and pressure still decide."""
    where = path or mf.default_path()
    section = mf.read_section('heavy', path, owner_uid, optional=True)
    if section is None:
        return {'holds': [], 'reserveDirs': [], 'ceilings': {}, 'growthBlocks': False,
                'zeroAgentGrowth': False, 'mode': 'reserve', 'booking': 'recent'}
    section = mf.fields(section, section_spec, f'{where}: heavy')
    # A bad opt-in value cannot turn the trial on. Keep strict validation of every other setting.
    raw = dict(section.get('capacity') or {})
    blocks = raw.pop('growthBlocks', False) is True
    zero = raw.pop('zeroAgentGrowth', False) is True
    mode = raw.pop('mode', 'reserve')
    mode = mode if isinstance(mode, str) and mode in MODES else 'reserve'
    # heavy.queue.booking (heavy_queue.booked_peak): the queue checks it; here only its one other value counts
    queue = section.get('queue')
    booking = 'highest' if isinstance(queue, dict) and queue.get('booking') == 'highest' else 'recent'
    cap = mf.fields(raw, {'holds': (list, [], None), 'reserveDirs': (list, [], None),
                          'ceilings': (dict, {}, None)},
                    f'{where}: heavy.capacity')
    ceilings = {}
    for group, n in cap['ceilings'].items():
        if group not in ('agent', 'job') or type(n) is not int or not 1 <= n <= MAX_CEILING:
            raise mf.MachineFileError(f'{where}: heavy.capacity.ceilings.{group}: a whole number from 1 to '
                                      f'{MAX_CEILING} for "agent" or "job"')
        ceilings[group] = n
    if len(cap['holds']) > MAX_HOLDS:
        raise mf.MachineFileError(f'{where}: heavy.capacity.holds: at most {MAX_HOLDS}')
    spec = hold_spec(mf.REQUIRED)
    holds = []
    for i, h in enumerate(cap['holds']):
        h = mf.fields(h, spec, f'{where}: heavy.capacity.holds[{i}]')
        if any(h['label'] == o['label'] for o in holds):
            raise mf.MachineFileError(f'{where}: heavy.capacity.holds[{i}]: label {h["label"]!r} is there twice')
        for o in holds:                             # one in the other: the same room would be held twice
            a, b = sorted((h['cgroup'], o['cgroup']), key=len)
            if (b + '/').startswith(a + '/'):
                raise mf.MachineFileError(f'{where}: heavy.capacity.holds[{i}]: cgroup {h["cgroup"]!r} is in or the '
                                          f'same as {o["cgroup"]!r} of hold {o["label"]!r} (held twice)')
        holds.append(h)
    if len(cap['reserveDirs']) > MAX_RESERVE_DIRS:
        raise mf.MachineFileError(f'{where}: heavy.capacity.reserveDirs: at most {MAX_RESERVE_DIRS}')
    dirs, spec = [], reserve_dir_spec(mf.REQUIRED)
    for i, d in enumerate(cap['reserveDirs']):
        d = mf.fields(d, spec, f'{where}: heavy.capacity.reserveDirs[{i}]')
        if any(d['user'] == o['user'] for o in dirs):
            raise mf.MachineFileError(f'{where}: heavy.capacity.reserveDirs[{i}]: user {d["user"]!r} is there twice')
        dirs.append(d)
    return {'holds': holds, 'reserveDirs': dirs, 'ceilings': ceilings, 'growthBlocks': blocks,
            'zeroAgentGrowth': zero, 'mode': mode, 'booking': booking}


MODES = ('reserve', 'shadow', 'real')   # heavy.capacity.mode (#2850): agents hold room one by one; the same, with both
#                                         answers logged; one measured amount for all agents
MAX_CEILING = 256       # a machine's own safety stop (heavy.capacity.ceilings) is at most this many pieces of a group


DISK_FLOOR_GB = 25     # #982: below this much free disk on the work filesystem t3-capacity says NOT OK


def _disk_path(value):
    return None if value == '~' or value.startswith(('/', '~/')) else 'must be an absolute folder (or ~, ~/...)'


DISK_SPEC = {'floorGb': (int, DISK_FLOOR_GB, lambda v: None if 0 <= v <= 1 << 20 else 'must be 0 (off) to 1048576'),
             'path': (str, '~', _disk_path)}


def disk_settings(mf, section_spec, path=None, owner_uid=0):
    """heavy.disk of the machine file: {'floorGb', 'path'}, the defaults when the file, section or key is missing.
    Anything broken raises mf.MachineFileError naming the key."""
    where = path or mf.default_path()
    section = mf.read_section('heavy', path, owner_uid, optional=True)
    section = mf.fields(section or {}, section_spec, f'{where}: heavy')
    return mf.fields(section.get('disk') or {}, DISK_SPEC, f'{where}: heavy.disk')


def gate_disk_settings(hq):
    """heavy.disk exactly as t3-capacity reads it (hq: heavy_queue, whose SECTION is the gate's rule for the whole
    heavy section): the gardener's disk check calls this too, so the two never read the file differently."""
    mf = hq.machine_file
    return disk_settings(mf, hq.SECTION, ROOT + mf.default_path() if ROOT else None, os.getuid() if ROOT else 0)


def disk_free_mb(folder):
    """MB this user may still write on the filesystem of folder (statvfs f_bavail: root's reserve left out). Tests
    set HEAVY_FACTS_DISK_FREE_MB (with HEAVY_TESTING=1). Raises OSError when it cannot be read."""
    fake = test_env('HEAVY_FACTS_DISK_FREE_MB')
    if fake:
        return int(fake)
    vfs = os.statvfs(folder)
    return vfs.f_bavail * vfs.f_frsize // MIB


def disk_check(hq):
    """t3-capacity's disk floor (#982): (the token for its first line, why it is NOT OK or None). Free disk below
    heavy.disk.floorGb on the filesystem of heavy.disk.path is NOT OK; so is a disk or a setting it cannot read.
    A floor of 0 is off: the disk is not read at all (`disk=off`)."""
    try:
        s = gate_disk_settings(hq)
    except Exception as e:
        return 'disk=?', f'{e.__class__.__name__}: {e}'
    if s['floorGb'] == 0:
        return 'disk=off', None
    folder = os.path.expanduser(s['path'])
    try:
        free = disk_free_mb(folder)
    except OSError as e:
        return 'disk=?', f'cannot read the free space of {folder} ({e.strerror or e})'
    gb, floor = free // 1024, s['floorGb']
    if free < floor * 1024:
        return f'disk={gb}GB<{floor}GB', f'{gb} GB free on {folder}, under the floor of {floor} GB (heavy.disk.floorGb)'
    return f'disk={gb}GB', None


def user_name():
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return str(os.getuid())


def counted_already(cgroup, heavy_rel):
    """#949: (why a user manager's slice is a piece of the ledger already (heavy's slice of that user, or T3's
    agents' slices and scopes: in it, around it or it), else None; the OSError of a folder in it that cannot be
    listed, else None). Such a hold is not held (it would count twice); one that cannot be listed whole is held
    (fails closed: what is in the part it cannot see is not known)."""
    _uid, manager = user_manager_slice(cgroup)
    folder, box = f'{rd.CGROUP}/{cgroup}', f'{rd.CGROUP}/{manager}{heavy_rel}'
    if heavy_rel and ((folder + '/').startswith(box + '/') or (box + '/').startswith(folder + '/')):
        return 'it is, holds or is in heavy\'s slice, whose jobs are counted already: not held', None
    errors = []
    scopes, agent_box, _notes = agent_scopes(folder, errors)
    if errors:
        return None, errors[0]
    if scopes or agent_box or any(p.startswith('app-t3code') for p in cgroup.split('/')):
        return 'it is, holds or is in T3\'s agent slices, whose agents are counted already: not held', None
    return None, None


def cgroup_there(folder):
    """#949: a cgroup folder (below ROOT) is True (there), False (not there: ENOENT or ENOTDIR, or not a folder) or
    the OSError of looking at it (EACCES, say: a folder above it closed by its user). os.path.isdir is False on every
    error, so a closed folder would read as not there (fails open)."""
    try:
        st = os.stat(ROOT + folder)
    except OSError as e:
        return False if e.errno in (errno.ENOENT, errno.ENOTDIR) else e
    return stat.S_ISDIR(st.st_mode)


def whole_budget(h, why):
    """A hold that is there but cannot be read: its whole budgetMb, and the note that says why (fails closed)."""
    return ({'name': h['label'], 'prefixes': [], 'mb': h['budgetMb'], 'useMb': 0, 'owedMb': 0},
            f'hold {h["label"]}: {why}: holds its whole budget {h["budgetMb"]} MB')


def held_cgroups(host, holds, user, heavy_rel=None):
    """The machine file's holds: a cgroup outside the user managers (a CI runners' slice, say) or a slice of a user
    manager (#949: a "CI light" slice) that is in use keeps its budget less what it uses, as a reservation, for every
    user but its own (`users`). One that is not there holds nothing; one that is there but cannot be read holds its
    whole budget, with a note (fails closed, a user manager's slice too). Only ENOENT and ENOTDIR are "not there"
    (cgroup_there): a folder that cannot be looked at (EACCES on a folder above it, say) is there but unreadable.
    A user manager's slice that heavy or T3 counts already (counted_already; heavy_rel: heavy's slice below each
    manager) holds nothing, with a note; one with a folder in it that cannot be listed holds its whole budget.
    ([reservation], notes)"""
    out, notes = [], []

    def hold_whole(h, why):
        r, note = whole_budget(h, why)
        out.append(r)
        notes.append(note)
    for h in holds:
        if any(fnmatch.fnmatchcase(user, g) for g in h['users']):
            continue                                # the caller's own budget is not held back from it
        folder = f'{rd.CGROUP}/{h["cgroup"]}'
        there = cgroup_there(folder)
        if there is False:
            continue                                # not there: nothing runs in it
        if there is not True:
            hold_whole(h, f'its folder cannot be read ({there.strerror or there})')
            continue
        if user_manager_slice(h['cgroup']) is not None:
            why, err = counted_already(h['cgroup'], heavy_rel)
            if why:
                notes.append(f'hold {h["label"]}: {why}')
                continue
            if err:
                hold_whole(h, f'a folder in it cannot be listed ({err.strerror or err})')
                continue
            try:
                use = rd.read_piece_demand(host, 'v2', cg(folder))
            except OSError as e:
                hold_whole(h, f'it cannot be read ({e.strerror or e})')
                continue
        else:
            use = rd.read_piece_demand(host, 'v2', cg(folder))
        if use.get('gone'):
            there = cgroup_there(folder)
            if there is False:
                continue                            # ended between the two looks: nothing runs in it
            if there is not True:
                hold_whole(h, f'its folder cannot be read ({there.strerror or there})')
                continue
            # There, but no memory.stat: the memory controller is off for it (its parent's cgroup.subtree_control),
            # so its use and limit cannot be known: it holds its whole budgetMb.
            hold_whole(h, 'no memory controller (no memory.stat)')
            continue
        if use['demandMb'] is None:
            notes.append(f'hold {h["label"]}: its memory.stat cannot be read: holds its whole budget')
        elif use['demandMb'] <= h['inUseFromMb']:
            continue                                # not in use
        try:
            raw = _read(folder + '/memory.max').strip()
            mb = h['budgetMb'] if raw == 'max' else int(raw) // (1 << 20)
        except (OSError, ValueError):
            mb = h['budgetMb']
            notes.append(f'hold {h["label"]}: its memory.max cannot be read: budget {mb} MB')
        # In use counts its swap (a swapped-out slice has run), but memory.max limits RAM only (swap has its own
        # memory.swap.max): the room it can still take is its budget less the RAM it uses, so its swap is left out
        # here (missing or unreadable swap: 0, as in the shared reader).
        swap = rd._mb_of(rd._one_number(rd._text_of(host, folder + '/memory.swap.current'))) or 0
        ram = None if use['demandMb'] is None else max(0, use['demandMb'] - swap)
        out.append({'name': h['label'], 'prefixes': [], 'mb': mb, 'useMb': ram or 0, 'owedMb': 0})
    return out, notes


def scope_pids(folder):
    """The processes (pids as text) in a cgroup folder and the cgroups below it; none where it cannot be read."""
    pids = set()
    for dirpath, _dirs, _files in os.walk(ROOT + folder):
        try:
            with open(os.path.join(dirpath, 'cgroup.procs'), 'rb') as f:
                pids.update(f.read(1 << 20).decode('ascii', 'replace').split())
        except OSError:
            pass
    return pids


KEEP_PREFIX = 'heavy-keep-'     # bin/heavy names a scope kept with HEAVY_KEEP=1 so: a job however its heavy ended


def _ppid(pid):
    """A process's parent pid from /proc/<pid>/stat, or None when it cannot be read (gone, or garbled)."""
    try:
        text = _read(f'/proc/{pid}/stat', 4096)
        return int(text[text.rindex(')') + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def heavy_gone(folder, manager):
    """True when the heavy that started this scope is gone (killed with kill -9, or with its caller's unit), the
    leftover sweep's own test (lib/heavy_sweep.py find()): the scope has processes, and each one's parent is in the
    scope too, or pid 1, or the user manager (`manager`: its cgroup folder) the orphans go to. A live heavy is the
    parent of its command, outside the scope. Anything that cannot be read is a live heavy (fail closed: the scope
    stays a job), and so is a kept scope (HEAVY_KEEP=1: it outlives its heavy on purpose)."""
    if os.path.basename(folder).startswith(KEEP_PREFIX):
        return False
    pids = scope_pids(folder)
    if not pids:
        return False
    try:
        orphan = {1} | {int(p) for p in _read(manager + '/init.scope/cgroup.procs', 4096).split()}
    except (OSError, ValueError):
        orphan = {1}
    inside = {int(p) for p in pids if p.isdigit()}
    for pid in inside:
        ppid = _ppid(pid)
        if ppid is None or (ppid not in inside and ppid not in orphan):
            return False
    return bool(inside)


def _learned_mb(hq, runs, start_mb, max_percent, booking):
    """Learned MB from one kind's peak runs in peaks.json, matching heavy_queue.reservation() without a slice cap
    (booked_peak, the same rule and the same setting).
    Invalid or out-of-range samples are ignored so a corrupt peaks.json entry never crashes heavy facts."""
    limit = getattr(hq, 'MAX_PEAK_MB', 1 << 30)
    valid = [r for r in (runs or ()) if type(r) is int and 0 < r <= limit]
    if not valid:
        return start_mb
    try:
        mb = hq._learned(hq.booked_peak(valid, booking)[0])
    except (OverflowError, ValueError, TypeError):
        return start_mb
    return start_mb if mb <= start_mb else min(max(start_mb, start_mb * max_percent // 100), mb)


def _max_learned(a, b):
    """Combine two learned-cost dicts ({mb?, centiCores?}), taking the higher positive number for each field."""
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    out = {}
    for field in ('mb', 'centiCores'):
        vals = [v for v in (a.get(field), b.get(field)) if cr.is_num(v) and v > 0]
        if vals:
            out[field] = max(vals)
    return out


def kind_learned(rule, learned, raw_kind, rule_kind):
    """The learned cost map for one piece or ask of `raw_kind` (resolved to `rule_kind`). A dotted sub-kind (test.unit)
    whose prefix resolves to a job kind (and that is not itself configured in `rule['kinds']`) uses only its own peak
    history (never its base kind's); a dotted name with no known job prefix keeps `rule_kind`'s learned cost
    (unknownKinds.job) as a floor, matching flat unknown kinds; a flat kind uses `rule_kind`'s learned cost as before."""
    if not isinstance(learned, dict):
        return {}
    if (isinstance(raw_kind, str) and '.' in raw_kind
            and raw_kind not in rule['kinds'] and 'job-' + raw_kind not in rule['kinds']):
        if _dotted_job_kind(rule, raw_kind) is not None:
            own = learned.get(raw_kind)
            return {rule_kind: own} if isinstance(own, dict) else {}
        own = learned.get(raw_kind) if KIND_RE.match(raw_kind) else None
        merged = _max_learned(learned.get(rule_kind), own)
        return {rule_kind: merged} if merged else {}
    own = learned.get(rule_kind)
    return {rule_kind: own} if isinstance(own, dict) else {}


def step_costs(hq, rule, steps, booking):
    """{raw kind: {step: MB}}: what a job of a step that has learned its peak is charged (#2650), for every such step
    in peaks.json (steps: heavy_queue.read_steps). Whether a step counts is the queue's own rule (heavy_queue.step_runs,
    the one its reservation uses); its MB is its own booked peak x 1.15 the way a kind's is (_learned_mb): the rule
    kind's start value its floor, learnedBounds.maxPercent of it its cap. A step that has not learned, a kind the rule
    charges by its declared size (plusDeclared), a history that cannot be read, or an older queue module without
    step_runs: no entry, so the job is charged its kind's value as before (the safe side)."""
    out = {}
    if not isinstance(steps, dict) or not hasattr(hq, 'step_runs'):
        return out
    top = rule['learnedBounds']['maxPercent']
    for kind, mine in steps.items():
        spec = rule['kinds'][ticket_kind(rule, kind)]
        if spec.get('plusDeclared') or not isinstance(mine, dict):
            continue
        for step in mine:
            runs = hq.step_runs(steps, kind, step)
            if runs:
                which = 'highest' if step.startswith('hold:') else booking     # a hold's, as hold_reservation
                out.setdefault(kind, {})[step] = _learned_mb(hq, runs, spec['startMb'], top, which)
    return out


def step_learned(rule, costs, raw_kind, step):
    """The learned cost map of one job or ask of `raw_kind` whose step has learned its peak ({rule kind: {'mb': its
    step's charge}}, step_costs), used instead of the kind's (kind_learned) so a small step is not charged its kind's
    biggest job (#2650); None without a step or for a step that counts nothing (the kind's value, as before)."""
    mb = ((costs or {}).get(raw_kind) or {}).get(step) if isinstance(step, str) and isinstance(raw_kind, str) else None
    if not (cr.is_num(mb) and mb > 0):
        return None
    return {ticket_kind(rule, raw_kind): {'mb': mb}}


EMPTY_MIN_AGE_SECONDS = 2                       # empty_cgroup: a younger empty scope may be about to get its process


def empty_cgroup(folder):
    """True when the kernel says no process is left in a cgroup folder or below it (cgroup.events: populated 0).
    systemd can keep such a scope active long after its last process ended (systemd 255 does with a tmux pane's
    tmux-spawn-*.scope: hundreds of them below one agent slice once owed a whole agent each, 67 GB, and refused every
    start: the fork-kit heavy empty-scopes fix). A missing, unreadable or garbled file is not empty: the scope is
    still counted (fail closed). systemd makes a scope's folder a moment before it moves the process in, so a folder
    younger than EMPTY_MIN_AGE_SECONDS (or whose age cannot be read) is not empty either: a job or agent that is just
    starting still counts."""
    try:
        text = _read(folder + '/cgroup.events', 4096)
    except OSError:
        return False
    for line in text.splitlines():
        words = line.split()
        if len(words) == 2 and words[0] == 'populated':
            if words[1] != '0':
                return False
            try:
                age = time.time() - os.stat(ROOT + folder).st_mtime
            except OSError:
                return False
            return age >= EMPTY_MIN_AGE_SECONDS
    return False


CLOCK_TICKS = os.sysconf('SC_CLK_TCK')     # /proc/<pid>/stat start times count these since boot


def with_containers(host, where, heavy_box, scope, demand):
    """#2698: a job's demand with what its labelled containers hold (anon + shmem + swap of each cgroup its heavy
    noted, where['containers']: lib/heavy_queue.py container_cgroups), which Docker keeps outside its scope. A demand
    that is not a number (None: owes its whole cost; False: no job) stays as it is; a container that cannot be read
    adds nothing (the safe side)."""
    reader = where.get('containers')
    if reader is None or not cr.is_num(demand):
        return demand
    for path in reader(scope, cg(heavy_box + '/' + scope)):
        mb = rd.read_piece_demand(host, 'v2', path).get('demandMb')
        if cr.is_num(mb) and mb > 0:
            demand += mb
    return demand


def scope_demand(host, folder, empty=None):
    """A live piece's demand in MB (None: owes its whole cost), or False when its cgroup has ended or has no process
    left in it (empty_cgroup; the folder is added to `empty`). For scopes found by listing a folder only: a ticket's
    scope is read in read_machine, and a live ticket owes its cost however its scope reads."""
    d = rd.read_piece_demand(host, 'v2', cg(folder))
    if d['gone']:
        return False
    if empty_cgroup(folder):
        if empty is not None:
            empty.append(folder)
        return False
    return d['demandMb']


def other_users(rule, host, uid, heavy_rel, owners, base, errors, empty=None, orphaned=None):
    """The other users' heavy jobs and T3 agent scopes, from their user managers' cgroups (readable by every user):
    (pieces, jobs, agents by scope, blind, notes). Agent walk failures go to errors as for the caller. owners gets
    {pid: base + the piece's index} for their processes (count_in_reservations); `empty` the scopes with no process
    left (scope_demand); `orphaned` the heavy scopes whose heavy is gone (heavy_gone: their memory only, no job)."""
    pieces, jobs, agents, blind, notes = [], 0, {}, [], []
    orphaned = [] if orphaned is None else orphaned
    try:
        names = sorted(os.listdir(ROOT + USERS))
    except FileNotFoundError:
        return pieces, jobs, agents, blind, notes
    except OSError as e:
        return pieces, jobs, agents, [f'{USERS} cannot be listed ({e.strerror})'], notes
    for name in names:
        m = USER_RE.match(name)
        if not m or int(m.group(1)) == uid:
            continue
        manager = f'{USERS}/{name}/user@{m.group(1)}.service'
        box = manager + heavy_rel
        try:
            scopes = sorted(n for n in os.listdir(ROOT + box) if SCOPE_RE.match(n))
        except FileNotFoundError:
            scopes = []
        except OSError as e:
            blind.append(f'{box} cannot be listed ({e.strerror})')
            continue
        for n in scopes:
            demand = scope_demand(host, f'{box}/{n}', empty)
            if demand is not False and heavy_gone(f'{box}/{n}', manager):
                orphaned.append(n)
            elif demand is not False:
                owners.update(dict.fromkeys(scope_pids(f'{box}/{n}'), base + len(pieces)))
                pieces.append({'kind': rule['unknownKinds']['job'], 'demandMb': demand})
                jobs += 1
        found, agent_box, more = agent_scopes(manager, errors)
        notes += [f'user {m.group(1)}: {n}' for n in more]
        for s in found:
            demand = scope_demand(host, s, empty)
            if demand is not False:
                owners.update(dict.fromkeys(scope_pids(s), base + len(pieces)))
                # #882 D5: this user's runs are no evidence about another's agents: the start cost, never learned
                pieces.append({'kind': rule['unknownKinds']['other'], 'demandMb': demand, 'unlearned': True,
                               'agentScope': s})
                agents[s] = (agent_unit(os.path.basename(s)), demand, agent_box)
    return pieces, jobs, agents, blind, notes


def _small_text(path):
    """(text, None) or (None, 'missing') or (None, why it cannot be read): one small cgroup or /proc file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, 'missing'
    except OSError as e:
        return None, e.strerror or str(e)
    try:
        return os.read(fd, 1 << 16).decode('utf-8', 'replace'), None
    except OSError as e:
        return None, e.strerror or str(e)
    finally:
        os.close(fd)


OUTSIDE_WHY = 'cannot be used (it leaves the cgroup tree: outside this cgroup namespace)'


def own_caps(uid):
    """#951: the memory caps of the cgroups the caller's work starts under, below the cgroup root (the shared
    reader caps the root itself): with this user's manager (the full tier: heavy jobs and agents start below it) the
    manager and the slices above it, else (the machine tier: work runs where the caller runs) the caller's own
    cgroup (/proc/self/cgroup) and every one above it. Only capped ones, in order from the root: {'path', 'limitMb'
    (the smaller of memory.max and memory.high; None: it cannot be read), 'roomMb' (the limit less its use not
    counting clean cache that can go, as the shared reader counts the root; None: its use cannot be read), 'why'}.
    A cgroup without the files (no memory controller there) has no cap."""
    manager = manager_path(uid)
    if os.path.isdir(ROOT + manager):
        own = manager[len(rd.CGROUP):]
    else:
        text, err = _small_text(ROOT + '/proc/self/cgroup')
        if err == 'missing':                        # no /proc (a test machine): nothing below the root to cap it
            return []
        if err:
            return [{'path': '/proc/self/cgroup', 'limitMb': None, 'roomMb': None, 'why': f'cannot be read ({err})'}]
        own = next((line[3:] for line in text.splitlines() if line.startswith('0::')), None)
        if own is None:                             # cgroup v1 alone: the basic tier
            return []
    path = rd.cgroup_path(own)
    if path is None and re.fullmatch(r'/+', own):   # the root (a namespace's): the shared reader's
        return []
    if path is None:                                # #996 item 5: above the namespace's root (/..): unreadable, busy
        return [{'path': own[:200], 'limitMb': None, 'roomMb': None, 'why': OUTSIDE_WHY}]
    parts = path.split('/')[1:]
    return [c for c in (cgroup_cap('/' + '/'.join(parts[:i])) for i in range(1, len(parts) + 1)) if c is not None]


def cgroup_cap(rel, must=False):
    """One cgroup's memory cap as own_caps gives it ({'path', 'limitMb', 'roomMb', 'why'}), or None when it has none
    (no memory.max or memory.high below "max", or no memory controller there). rel: below the cgroup root. must: its
    limit files have to be there (a slice named to be checked, #1711); a missing one is a cap that cannot be read."""
    folder = ROOT + rd.CGROUP + rel
    limit = None
    for name in ('memory.max', 'memory.high'):
        text, err = _small_text(f'{folder}/{name}')
        if err == 'missing' and not must:
            continue
        value = None if err else text.strip()
        if value == 'max':
            continue
        if err or not re.fullmatch(r'[0-9]{1,19}', value or '', re.ASCII):
            return {'path': rel, 'limitMb': None, 'roomMb': None,
                    'why': f'{name} cannot be read ({err or "not a number"})'}
        limit = int(value) if limit is None else min(limit, int(value))
    if limit is None:
        return None
    current, err = _small_text(f'{folder}/memory.current')
    stat, err2 = _small_text(f'{folder}/memory.stat')
    # #2732: what it cannot give back, read as every other cgroup use is (capacity_readings.cgroup_held)
    used = None if err or err2 else rd.cgroup_held(current, stat)
    return {'path': rel, 'limitMb': limit // MIB, 'why': None if used is not None else 'its use cannot be read',
            'roomMb': None if used is None else max(0, limit - used) // MIB}


BOX_ENV = 'T3_CAPACITY_BOX'
BOX_RE = re.compile(r'[A-Za-z0-9:_.\\-]{1,200}\.slice\Z', re.ASCII)


def box_path(name):
    """#1711: (the cgroup of the slice a job runs in and names in $T3_CAPACITY_BOX, below the cgroup root, None) or
    (None, why it cannot be checked). It is the deepest folder of that name (`ci-light.slice`) among the caller's own
    cgroups (/proc/self/cgroup), wherever the slice sits (a user manager's or the machine's)."""
    if not BOX_RE.match(name) or name.startswith('.'):
        return None, 'not a slice name (like "ci-light.slice")'
    text, err = _small_text(ROOT + '/proc/self/cgroup')
    own = None if err else next((line[3:] for line in text.splitlines() if line.startswith('0::')), None)
    path = rd.cgroup_path(own) if own is not None else None
    parts = (path or '').split('/')
    if name not in parts:
        return None, f'this process does not run in it ({f"/proc/self/cgroup {err}" if err else (own or "")[:200]})'
    rel = '/'.join(parts[:len(parts) - parts[::-1].index(name)])
    return (rel, None) if os.path.isdir(ROOT + rd.CGROUP + rel) else (None, f'its cgroup folder {rel} cannot be seen')


def box_check(name):
    """#1711: what the slice in $T3_CAPACITY_BOX leaves its jobs: (the memory caps, as own_caps gives them, of the slice
    and of every slice above it: a limit on `ci.slice` binds `ci-light.slice` too; the highest CPU pressure "some
    avg10" among them in percent or None; notes). What cannot be checked (box_path's why, a memory file missing or
    unreadable, a broken cpu.pressure) is a cap of unknown room: busy for every kind, never the machine's alone. Only
    a kernel without CPU pressure readings leaves the CPU to the machine's, with a note."""
    rel, why = box_path(name)
    if why is not None:
        return [{'path': f'${BOX_ENV} {name[:200]}', 'limitMb': None, 'roomMb': None, 'why': why}], None, []
    caps, psi, off, parts = [], None, [], rel.split('/')[1:]
    for at in ('/' + '/'.join(parts[:i]) for i in range(1, len(parts) + 1)):
        cap = cgroup_cap(at, must=True)
        if cap is not None:
            caps.append(cap)
        pressure, err = _small_text(ROOT + rd.CGROUP + at + '/cpu.pressure')
        if err in ('missing', os.strerror(errno.EOPNOTSUPP)):       # turned off
            off.append(at)
            continue
        some = None if err else rd._psi_line('some', pressure)
        if some is None or float(some) > 100:
            caps.append({'path': at, 'limitMb': None, 'roomMb': None,
                         'why': f'cpu.pressure cannot be read ({err or "no some line"})'})
        else:
            psi = float(some) if psi is None else max(psi, float(some))
    notes = [] if caps else [f'{BOX_ENV} {rel}: no memory limit']
    if psi is not None:
        notes.append(f'{BOX_ENV} {rel}: cpu pressure {psi:g}% (some avg10, the highest from it up)')
    if off:
        notes.append(f'{BOX_ENV} {rel}: no cpu pressure reading of {", ".join(off)}: the machine\'s decides')
    return caps, psi, notes


def apply_box(readings, name):
    """#1711: (the readings as the box has them: its tightest memory room and limit, its CPU pressure as well as the
    machine's, the higher of the two; what a refusal names: why its room is unknown, else the setting). A copy; the
    cached readings are the machine's and stay as they are."""
    caps, psi, notes = box_check(name)
    boxed = dict(readings, facts=dict(readings['facts']), notes=list(readings['notes']))
    notes += apply_caps(boxed['facts'], caps)
    boxed['notes'] += [n for n in notes if n not in boxed['notes']]     # own_caps may have said the same
    if psi is not None:
        cpu = dict(readings.get('cpu') or {})
        cpu['pressureSome10'] = max(psi, cpu.get('pressureSome10') or 0.0)
        boxed['cpu'] = cpu
    return boxed, next((f'{c["path"]}: {c["why"]}' for c in caps if c['why'] is not None), f'${BOX_ENV} {name[:200]}')


def answer_in_box(rule, readings, name, *ask, **more):
    """#1711: answer() for a caller in the slice `name`: free only when the machine alone has room (judged exactly as
    without the slice: its own total, margin, level and CPU brake) and the slice has too. Two whole answers, never one
    from mixed numbers: the machine's margin worked out from a small slice's limit said OK on a full machine. The
    object is the refusing answer's, else the one with less free memory; level is the worse one's, fits the smaller."""
    boxed, why = apply_box(readings, name)
    machine = answer(rule, dict(readings, notes=boxed['notes']), *ask, **more)
    box = answer(rule, boxed, *ask, **more)
    if 'reason' in box[1]:
        box[1]['reason'] += f'; {why[:400]}'
    both = (machine, box)
    code, out = min(both, key=lambda a: (a[1]['free'], a[1]['memory']['freeMb'] or 0))
    levels = ('ok', 'elevated', 'severe')
    out['level'] = max((o['level'] for _, o in both), key=levels.index)
    out['growth']['otherAdmit'] = all(o['growth']['otherAdmit'] for _, o in both)
    if 'realAdmit' in out['agentGrowth']:
        for key in ('reserveAdmit', 'realAdmit'):
            out['agentGrowth'][key] = all(o['agentGrowth'][key] for _, o in both)
    out['fits'] = {k: min(o['fits'][k] for _, o in both) for k in out['fits']}
    return code, out


def apply_caps(m, caps):
    """#951: the machine's total and available memory held to the caps the work starts under (own_caps); notes.
    m['heldBy'] (#2732): the cap with the least room, when that is below the machine's available memory."""
    notes = []
    for c in caps:
        if c['limitMb'] is None:
            m['availableMb'] = None
            notes.append(f'memory cap of {c["path"]}: {c["why"]}: no room known (busy for every kind)')
            continue
        if m['totalMb'] is not None:
            m['totalMb'] = min(m['totalMb'], c['limitMb'])
        if c['roomMb'] is None:
            m['availableMb'] = None
            notes.append(f'memory cap of {c["path"]}: {c["limitMb"]} MB; {c["why"]}: no room known (busy for every '
                         f'kind)')
        else:
            if m['availableMb'] is not None and c['roomMb'] < m['availableMb']:
                m['availableMb'] = c['roomMb']
                # #2732: what holds the room now, for the busy reason (a user slice's cap, not the machine's memory)
                m['heldBy'] = f'the memory cap of {c["path"]} ({c["limitMb"]} MB, {c["roomMb"]} MB of it free)'
            notes.append(f'memory cap of {c["path"]}: {c["limitMb"]} MB, {c["roomMb"]} MB of it free (the work '
                         f'starts under it)')
    return notes


def cgroup_tier(cgroup, uid):
    """The tier the machine's cgroups allow, from their structure alone (one source for read_machine and ready):
    'full' with cgroup v2 and a manager or delegated service; 'machine' with cgroup v2 and user.slice but no
    manager of its own (#844: a CI runner's user: nothing of its own to count, everyone else's as usual); else 'basic'. cgroup is
    capacity_readings' version ('v2', 'v1', 'unreadable' or None)."""
    if cgroup != 'v2':
        return 'basic'
    service = delegation.current(ROOT)
    if service:
        try:
            delegation.ceiling(ROOT + rd.CGROUP + service)
        except OSError:
            return 'basic'
        return 'full'
    if os.path.isdir(ROOT + f'{USERS}/user-{uid}.slice/user@{uid}.service'):
        return 'full'
    return 'machine' if os.path.isdir(ROOT + USERS) else 'basic'


GATE_TIERS = ('full', 'machine', 'macos')       # tiers whose answer can be free (basic never is)
DARWIN_LEVELS = ('ok', 'elevated', 'severe')
PS = '/bin/ps'
PS_ARGS = ('-A', '-E', '-ww', '-o', 'pid=,uid=,rss=,etime=,command=')
# a thread id as T3 makes them (a UUID, mcp:launch:<hex>); a command line that only names the variable (a grep for it)
# is no agent
THREAD_RE = re.compile(r'(?:^|\s)T3CODE_THREAD_ID=([A-Za-z0-9:._-]{1,200})(?=\s|$)')


def machine_tier(host, m, uid):
    """The tier of this machine's readings m (capacity_readings.read_machine): on Linux cgroup_tier; on macOS 'macos'
    when the system's own tools answered (vm_stat's available memory, no "free pages only" stand-in, and
    kern.memorystatus_vm_pressure_level), else 'basic': a reading that failed is never free."""
    if host.platform != 'darwin':
        return cgroup_tier(m['cgroup'], uid)
    whole = m.get('availableMb') is not None and m.get('totalMb') is not None and m.get('cpuCores') is not None \
        and m.get('osLevel') in DARWIN_LEVELS and not any(g.get('reading') == 'available' for g in m.get('gaps') or ())
    return 'macos' if whole else 'basic'


def darwin_agents(host, uid):
    """macOS has no cgroups: this user's T3 agents from `ps -E` ({thread id: (MB, oldest process age)}), or None when ps
    gives no answer. T3 starts every agent with T3CODE_THREAD_ID and all it starts inherit it, so the processes that
    carry one thread's id are one agent (its scope on Linux); their RSS added up is its demand (shared pages count
    in each: a higher demand owes less, the OS pressure level brakes the rest). ps shows the environment a process
    started with: a shell that set the variable itself is not counted, so the demand can read low (owing more,
    the safe side), while the agent's own CLI always carries it. ps shows the environment of this
    user's processes only. A line that is not "pid uid rss etime command" is skipped; an answer with no such line at all is
    no answer."""
    out = host.run(PS, list(PS_ARGS))
    if not isinstance(out, str):
        return None
    agents, lines = {}, 0
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4 or not all(x.isdigit() for x in parts[:3]):
            continue
        lines += 1
        if int(parts[1]) != uid:
            continue
        found = THREAD_RE.search(parts[3])
        if found:
            # BSD ps etime is [[dd-]hh:]mm:ss. Unknown ages stay on the safe side.
            elapsed = re.fullmatch(r'(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)', parts[3].split()[0])
            age = sum(int(n or 0) * scale for n, scale in zip(elapsed.groups(), (86400, 3600, 60, 1))) if elapsed else 0
            mb, oldest = agents.get(found.group(1), (0, 0))
            agents[found.group(1)] = mb + int(parts[2]) // 1024, max(oldest, age)
    return agents if lines else None


AGENT_RUNS_FILE = 'agent-runs-v4.json'          # #882 D5: the peaks of this user's finished agent scopes; its own
#                                                 file since v4 (#2641): no kit before v4 writes it, so none drops
#                                                 its runs' projects while both run (jobs started before an update)
AGENT_RUNS_OTHER_FILE = 'agent-runs-untagged.json'   # #1816: the runs of untagged agent scopes (no kind in the unit:
#                                                 orchestrators, the assistant, threads a person started), the same
#                                                 format; no older kit reads it, so none mixes them into a kind's cost
LEGACY_AGENT_RUNS_FILE = 'agent-runs.json'      # v2/v3, which kits before v4 keep writing: read only to start the v4
#                                                 file, never written
AGENT_RUNS_VERSION = 4                          # v4: v3 in its own file; v3: runs {mb, atMs[, peakS][, project]}; v2:
#                                                 runs bare MB (no time), live by kind (v1: one list, any T3 scope)
RUN_KEYS = ('mb', 'atMs', 'peakS', 'project')                   # what this kit knows of a run
LIVE_KEYS = ('kind', 'mb', 'first', 'last', 'peak', 'project')  # and of a live scope
EXTRA_KEYS_MAX = 8                              # keys a later kit added, kept per entry at most (_extras)
AGENT_LIVE_MAX = 256                            # live scopes kept at most (more: the newest stay, a note)
AGENT_STEP_MB = 32                              # a live peak is kept rounded up to this: fewer writes, never lower
AGENT_LOCK_SECONDS = 0.5                        # another caller writing the same readings: skip, never wait long
AGENT_RUN_SECONDS = 30                          # a run read over less than this only raises a cost (SlotGate.runEnded)
AGENT_GROWTH_FILE = 'agent-growth.jsonl'        # #1816 item 6: how far the live agents are above their usual use at once
AGENT_GROWTH_SECONDS = 15                       # at most one line every 15 s (any reading: an even sample of the time)
AGENT_AMOUNT_FILE = 'agent-growth-amount.json'  # #2850: the amount last worked out from that log, and when
AGENT_AMOUNT_SECONDS = 600                      # agents' growth within this time counts; worked out again as often
AGENT_AMOUNT_DAY_SECONDS = 86400                # below this much time with agents in the log: no amount
AGENT_AMOUNT_LOOKBACK_SECONDS = 7 * 86400       # older lines do not count
AGENT_AMOUNT_GAP_SECONDS = 60                   # lines further apart are not one stretch of time
AGENT_AMOUNT_COUNT_SECONDS = 2 * 3600           # one number of agents counts with this much time read at it
AGENT_AMOUNT_PERCENTILE = 99
SHADOW_FILE = 'capacity-shadow.jsonl'           # #2850: both rules' answers to one job (modes shadow and real)
SHADOW_STARTS_FILE = 'capacity-shadow-starts.json'      # the starts only the new rule would have made (Shadow)
SHADOW_REPEAT_SECONDS = 600                     # a job both rules refuse has a line this often
SHADOW_KEEP_SECONDS = 3600                      # an entry is kept this long after its last line or its run time
SHADOW_MAX_JOBS = 512                           # entries kept; held ones always
USUAL_SECONDS = 3600                            # the run time of a kind nobody has measured (long: the safe side)
OWED_JOBS = 8                                   # the jobs `memory.owedParts` names, the largest charges first
AGENT_GROWTH_TOP = 8                            # the largest growths a line keeps
SCOPE_UNIT_RE = re.compile(r'^t3code-(.+)-[0-9a-f]{8}\.scope\Z')
_AGENT_UNITS = []
PROJECT_RE = re.compile(r'^[0-9a-f]{16}\Z')     # an agent's project: an opaque key, never a path (agent_project)


def _start_tick(pid):
    """When a process started (/proc/<pid>/stat field 22, clock ticks since boot), or None when it cannot be read."""
    text, _why = _small_text(f'{ROOT}/proc/{pid}/stat')
    if not text or ')' not in text:
        return None
    rest = text.rsplit(')', 1)[1].split()       # the name may hold spaces and brackets: the fields after its end
    try:
        return int(rest[19])
    except (IndexError, ValueError):
        return None


def folder_project(folder):
    """The project a working folder belongs to, as an opaque key (PROJECT_RE): the folder itself, or for a git
    worktree (.git is a file) its main checkout, so every worktree of one repository is one project. None when a
    worktree's link cannot be read: never a guess."""
    if not isinstance(folder, str) or not folder.startswith('/'):
        return None
    main = os.path.normpath(folder)
    git = os.path.join(main, '.git')
    if os.path.isfile(git):
        text, _why = _small_text(git)
        line = (text or '').strip()
        if not line.startswith('gitdir:'):
            return None
        gitdir = os.path.normpath(os.path.join(main, line[len('gitdir:'):].strip()))
        common, _why = _small_text(os.path.join(gitdir, 'commondir'))
        if not common or not common.strip():
            return None
        common = os.path.normpath(os.path.join(gitdir, common.strip()))
        main = os.path.dirname(common) if os.path.basename(common) == '.git' else common
    return hashlib.sha256(main.encode('utf-8', 'surrogateescape')).hexdigest()[:16]


def agent_project(folder):
    """The project of the agent in a scope folder (/sys/fs/cgroup/...): the working folder of the scope's first
    process (the agent itself: T3 starts it in its thread's folder; its tools may change theirs), by folder_project.
    None when no process start or working folder can be read."""
    started = [(t, pid) for pid in scope_pids(folder) for t in (_start_tick(pid),) if t is not None]
    if not started:
        return None
    try:
        cwd = os.readlink(f'{ROOT}/proc/{min(started)[1]}/cwd')
    except OSError:
        return None
    return folder_project(cwd)


def own_agent_project(uid=None):
    """The project of the T3 agent scope the caller runs in (its cgroup is that scope: AGENT_SCOPE_RE), else None.
    From /proc/self/cgroup, as own_job."""
    uid = os.getuid() if uid is None else uid
    text, _err = _small_text(ROOT + '/proc/self/cgroup')
    line = next((x[3:].strip() for x in (text or '').splitlines() if x.startswith('0::')), None)
    if line is None or rd.cgroup_path(line) != line or not AGENT_SCOPE_RE.match(os.path.basename(line)):
        return None
    if not line.startswith(cg(manager_path(uid)) + '/'):
        return None
    return agent_project(rd.CGROUP + line)


def agent_units():
    """capacity/agent-units.json (the server's slotObserve.ts reads the same file): which units are agents' own.
    Missing or broken: no agent names (nothing is learned, every agent costs its start value) and `problem` says why
    (read_machine notes it once per reading)."""
    if not _AGENT_UNITS:
        try:
            units = cr.load('agent-units.json')
            if not (isinstance(units.get('agents'), list) and isinstance(units.get('kinds'), dict)):
                raise ValueError('another shape')
        except (OSError, ValueError, AttributeError) as e:
            units = {'agents': [], 'kinds': {}, 'problem': str(e) or e.__class__.__name__}
        _AGENT_UNITS.append(units)
    return _AGENT_UNITS[0]


def agent_unit(unit, units=None):
    """slotObserve.ts readAgentUnit: (name, kind) of a T3 scope unit, kind the capacity kind of a tagged agent unit
    (`t3code-claude-writer-<8 hex>.scope`), else None (a terminal, the preview browser, a shared or untagged agent:
    never a learned run). Not a T3 scope unit: None."""
    m = SCOPE_UNIT_RE.match(unit)
    if not m:
        return None
    units = units or agent_units()
    for agent in units['agents']:
        for tag, kind in units['kinds'].items():
            if m.group(1) == f'{agent}-{tag}':
                return agent, kind
    return m.group(1), None


def _agent_kinds(rule):
    return [k for k, spec in rule['kinds'].items() if not k.startswith('//') and spec.get('group') == 'agent']


def _scope_gone(rel):
    """True only when the scope's cgroup folder is surely not there (a read error is never "gone")."""
    try:
        os.stat(ROOT + rel)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def read_agent_runs(rule, path, notes):
    """(runs {kind: [{mb, atMs[, peakS]}]}, live {scope: {kind, mb, first, last, peak}}, writable) from the agent runs
    file (first, last, peak: the epoch seconds of the scope's first and last reading and of the one its kept peak last
    rose at; None when the entry has none; peakS: a finished run's peak - first, #1816 item 6; a file without them,
    from a kit before them, reads as before). Missing, broken,
    another shape or a version before 2: no runs (the start cost; the next write starts it again). Version 2: its runs
    are bare MB with no time, so they count as old (no runs, the start cost), its live scopes are kept. A newer kit's:
    no runs and never written (as the server's agent-peaks.json). Bad entries are dropped: a run goes through
    record_agent_peak again (a run with no time is none), a kind must be one of the rule's agent kinds. Keys a later
    kit added to a run or a live scope are kept as they are (_extras). No file yet (the first reading after an update
    to v4): the runs and live scopes of the v3 file beside it (LEGACY_AGENT_RUNS_FILE), read and never changed, so
    the learned costs carry over; the next write starts the v4 file with them."""
    try:
        with open(path, encoding='utf-8') as f:
            data = cr.loads(f.read(1 << 20))
    except FileNotFoundError:
        legacy = os.path.join(os.path.dirname(path), LEGACY_AGENT_RUNS_FILE)
        if os.path.basename(path) != AGENT_RUNS_FILE:
            return {}, {}, True
        runs, live, _ = read_agent_runs(rule, legacy, [])      # its notes are not this file's
        return runs, live, True
    except (OSError, ValueError) as e:
        notes.append(f'{path} cannot be read ({e.__class__.__name__}): agents cost their start value; it is '
                     'started again')
        return {}, {}, True
    v = data.get('v') if isinstance(data, dict) else None
    if type(v) is int and v > AGENT_RUNS_VERSION:
        notes.append(f'{path} was written by a newer kit (v{v}): agents cost their start value; not changed')
        return {}, {}, False
    if type(v) is not int or v < 2 or not isinstance(data.get('runs'), dict) or not isinstance(data.get('live'), dict):
        return {}, {}, True
    kinds = _agent_kinds(rule)
    runs = {}
    for kind, peaks in data['runs'].items():
        if kind in kinds and isinstance(peaks, list):
            for peak in peaks:
                peak = peak if isinstance(peak, dict) else {'mb': peak}        # v2's bare MB: no time, no run
                runs[kind] = record_run(runs.get(kind, []), peak.get('mb'), peak.get('atMs'), peak.get('peakS'),
                                        peak.get('project'), _extras(peak, RUN_KEYS))
    live = {}
    for scope, rec in data['live'].items():
        rec = rec if isinstance(rec, dict) else {}
        mb = rec.get('mb')
        if (isinstance(scope, str) and scope.startswith('/') and rec.get('kind') in kinds and cr.is_num(mb)
                and 0 < mb <= MAX_LIVE_MB):
            first, last, peak = (rec.get(k) if cr.is_num(rec.get(k)) and rec[k] > 0 else None
                                 for k in ('first', 'last', 'peak'))
            live[scope] = dict(_extras(rec, LIVE_KEYS), kind=rec['kind'], mb=math.ceil(mb), first=first, last=last,
                               peak=peak)
            if _is_project(rec.get('project')):
                live[scope]['project'] = rec['project']
    return {k: r for k, r in runs.items() if r}, live, True


MAX_LIVE_MB = 1 << 20


def _is_project(value):
    return isinstance(value, str) and PROJECT_RE.match(value) is not None


def _extras(rec, known):
    """The keys of a run or live scope (rec) that this kit does not know (`known`): a later kit's additions, kept as
    they are so a kit never drops what it does not know (#2641: kits before projects wrote every run back without
    its project). Only a short name with a plain value (a string of at most 64 characters, a number, true, false or
    null), at most EXTRA_KEYS_MAX of them: a broken or hostile file cannot grow the file through them."""
    out = {}
    for key, value in rec.items():
        if len(out) >= EXTRA_KEYS_MAX:
            break
        if key in known or not isinstance(key, str) or not 0 < len(key) <= 32:
            continue
        if value is None or isinstance(value, (bool, int)) or (isinstance(value, float) and math.isfinite(value)) \
                or (isinstance(value, str) and len(value) <= 64):
            out[key] = value
    return out


def record_run(runs, mb, at_ms, peak_s=None, project=None, extra=None):
    """cr.record_agent_peak with the kit's own additions: the run keeps its agent's project (agent_project) where
    that is known, and `extra`, the keys a later kit added (_extras; never in place of a known one)."""
    out = cr.record_agent_peak(runs, mb, at_ms, peak_s)
    if out and (not runs or out[-1] is not runs[-1]):
        if _is_project(project):
            out[-1] = dict(out[-1], project=project)
        if extra:
            out[-1] = dict(extra, **out[-1])
    return out


def project_costs(rule, runs, now_ms):
    """{kind: {project: learned MB}}: each project's own learned cost (cr.learned_agent_mb over its own runs), only
    for a project with at least AGENT_RUNS_TO_LOWER runs in the window. Any other project, one not known and a run of
    a kit before projects use the machine-wide cost: never one learned from fewer runs."""
    out = {}
    for kind, kind_runs in runs.items():
        mine = {}
        for run in kind_runs:
            if _is_project(run.get('project')):
                mine.setdefault(run['project'], []).append(run)
        costs = {p: cr.learned_agent_mb(rule, r, kind, now_ms) for p, r in mine.items()
                 if len(cr.recent_peaks(r, now_ms)) >= cr.AGENT_RUNS_TO_LOWER}
        if costs:
            out[kind] = costs
    return out


def _write_agent_runs(path, runs, live):
    _write_state(path, {'v': AGENT_RUNS_VERSION, 'runs': runs, 'live': live})


def _write_state(path, data):
    """One private JSON file, whole or not at all."""
    folder, base = os.path.dirname(path), os.path.basename(path)
    hfold.private_folders(folder)
    for name in os.listdir(folder):               # a writer stopped half-way: its temporary file, once a minute old
        if name.startswith(base + '.') and name.endswith('.tmp'):
            try:
                if time.time() - os.lstat(os.path.join(folder, name)).st_mtime > STALE_TMP_SECONDS:
                    os.unlink(os.path.join(folder, name))
            except OSError:
                pass
    tmp = f'{path}.{os.getpid()}.{os.urandom(4).hex()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, json.dumps(data, sort_keys=True).encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


def writable_state_home():
    """State follows HOME. A safe fallback home for the cache cannot authorize writes to an unsafe HOME."""
    fd, home = open_home()
    if fd is None:
        return False
    os.close(fd)
    return home == os.path.realpath(os.path.expanduser('~'))


def learn_agents(rule, path, seen, notes, now_s=None, *, write=True):
    """#882 D5, the kit's half: this user's agents cost what agents here really use, learned as the server's slot
    gate learns them (cr.learned_agent_mb), each kind from its own runs. `seen`: {scope folder: {kind, mb}} of this
    read, only scopes whose unit names their kind (agent_unit: the units the gate learns from), mb the scope's
    demand (anon + shmem + swap from memory.stat; never memory.peak, which counts page cache). Each live scope's
    highest is kept (rounded up to AGENT_STEP_MB); once its cgroup is surely gone that is one finished run of its
    kind, ended at now_s (a cost counts the runs of the last 24 hours only). As the server's gate
    (SlotGate.runEnded): a run whose readings span less than AGENT_RUN_SECONDS (read once, a failed start) only
    counts when it used more than its kind's cost. now_s: this reading's epoch seconds. Returns the
    learned costs by kind ({} while there are no runs: the start cost). Never blocks the answer: a busy lock or a
    file that cannot be written learns nothing this time."""
    runs, live, writable = read_agent_runs(rule, path, notes)
    now_s = math.floor(time.time() if now_s is None else now_s)
    if write and writable and (seen or live):
        try:
            hfold.private_folders(os.path.dirname(path))
            lock = os.open(path + '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as e:
            lock = None
            notes.append(f'{path}: cannot be locked ({e.strerror or e}): agent costs not learned this time')
        if lock is not None:
            try:
                end = time.monotonic() + AGENT_LOCK_SECONDS
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= end:
                            raise
                        time.sleep(0.02)
                runs, live, writable = read_agent_runs(rule, path, [])     # again, under the lock
                before = (json.dumps(runs, sort_keys=True), json.dumps(live, sort_keys=True))
                kinds = _agent_kinds(rule)
                for scope, rec in seen.items():
                    if rec.get('kind') not in kinds or not (cr.is_num(rec.get('mb')) and rec['mb'] > 0):
                        continue
                    # Read before the lock: another caller may have ended it since and recorded its run. A scope
                    # not followed any more is followed again only while it is still there, so it is one run.
                    if scope not in live and _scope_gone(scope):
                        continue
                    step = math.ceil(rec['mb'] / AGENT_STEP_MB) * AGENT_STEP_MB
                    old = live.get(scope, {})
                    first, last = min(old.get('first') or now_s, now_s), old.get('last')
                    if last is None or last - first < AGENT_RUN_SECONDS:     # once it lasted: no write per reading
                        last = max(last or now_s, now_s)
                    # peak: when the kept peak last rose (#1816 item 6: how long agents take to reach their peak).
                    # It moves only with mb, so it costs no write of its own. An entry from a kit before it has none
                    # until its peak rises again; if it never does, its run keeps no peakS (unknown, never a guess).
                    peak = now_s if step > old.get('mb', 0) else old.get('peak')
                    live[scope] = dict(_extras(old, LIVE_KEYS), kind=rec['kind'], mb=max(old.get('mb', 0), step),
                                       first=first, last=last, peak=peak)
                    project = old.get('project') if _is_project(old.get('project')) else rec.get('project')
                    if _is_project(project):            # the first project read is kept: one run, one project
                        live[scope]['project'] = project
                for scope in sorted(s for s in live if s not in seen and _scope_gone(s)):
                    rec = live.pop(scope)
                    kind, before = rec['kind'], runs.get(rec['kind'], [])
                    lasted = rec['first'] is not None and rec['last'] is not None and \
                        rec['last'] - rec['first'] >= AGENT_RUN_SECONDS
                    if lasted or cr.short_run_counts(rule, before, kind, rec['mb'], now_s * 1000):
                        peak_s = rec['peak'] - rec['first'] if rec.get('peak') is not None and \
                            rec['first'] is not None and rec['peak'] >= rec['first'] else None
                        # ranS: how long it ran, to the reading that found it gone (#2850: usual_seconds)
                        ran = None if rec['first'] is None else {'ranS': max(0, now_s - rec['first'])}
                        runs[kind] = record_run(before, rec['mb'], now_s * 1000, peak_s, rec.get('project'), ran)
                if len(live) > AGENT_LIVE_MAX:          # only scopes still there can be this many: keep this read's
                    keep = sorted(live, key=lambda s: (s not in seen, s))[:AGENT_LIVE_MAX]
                    notes.append(f'{len(live)} live agent scopes: only {AGENT_LIVE_MAX} are followed')
                    live = {s: live[s] for s in keep}
                if writable and (json.dumps(runs, sort_keys=True), json.dumps(live, sort_keys=True)) != before:
                    _write_agent_runs(path, runs, live)
            except BlockingIOError:
                pass                                    # another caller is writing the same readings
            except OSError as e:
                notes.append(f'{path}: not written ({e.strerror or e}): agent costs not learned this time')
            finally:
                os.close(lock)
    costs = {}
    for kind, r in runs.items():
        if not r:
            continue
        mb = cr.learned_agent_mb(rule, r, kind, now_s * 1000)
        recent = cr.recent_peaks(r, now_s * 1000)
        costs[kind] = {
            'mb': mb,
            'learned': len(recent) >= cr.AGENT_RUNS_TO_LOWER or mb > rule['kinds'][kind]['startMb'],
        }
    for kind, own in project_costs(rule, runs, now_s * 1000).items():
        if kind in costs:
            costs[kind]['projects'] = own
    return costs


def record_sample(path, record, now_s=None, *, make_state=False):
    """One row in a growth log, kept by age (heavy_history). Time-limit the periodic samples only, never a queue
    decision."""
    try:
        try:
            st = os.stat(path, follow_symlinks=False)
            if now_s is not None and now_s - st.st_mtime < AGENT_GROWTH_SECONDS:
                return
        except FileNotFoundError:
            # Only a job check can initialize state. A periodic facts sample may use an existing folder.
            if make_state:
                hfold.private_folders(os.path.dirname(path))
        # Defer the growth sample's process reads until the sample is due.
        hist.append(path, record() if callable(record) else record)
    except (OSError, ValueError):
        pass


measurement_call = None  # logging only, never part of the rule, hold or shadow identity


def measurement_fields():
    value = os.environ.get('HEAVY_MEASUREMENT_CALL', '')
    if re.fullmatch(r'[0-9a-f]{16}:[0-9]{1,9}', value):
        call, attempt = value.split(':')
        return {'callId': call, 'attempt': int(attempt)}
    return {}


def record_decision(state_dir, kind, d):
    """Record both capacity answers before the caller's hold and external hook."""
    if not isinstance(d, dict) or not isinstance(d.get('growth'), dict) or not isinstance(d.get('memory'), dict):
        return None
    growth = d['growth']
    if writable_state_home():
        record_sample(
            os.path.join(state_dir, 'growth-decisions.jsonl'),
            dict(
                growth,
                atS=int(time.time()),
                kind=kind,
                level=d.get('level'),
                costMb=d['memory'].get('costMb'),
                admit=d.get('free'),
                owedMb=d['memory'].get('owedMb'),
                **(measurement_fields() or ({'callId': measurement_call[0], 'attempt': measurement_call[1]}
                                            if measurement_call and measurement_call[0] else {})),
            ),
            make_state=True,
        )
    return growth.get('on') is True and growth.get('otherAdmit') is False


def top_processes(scope):
    """#2840: distinguish the provider from its tools without recording arguments, paths or scope names."""
    pids = scope_pids(scope)
    largest = []
    for pid in pids:
        try:
            if not pid.isdigit() or os.stat(f'{ROOT}/proc/{pid}').st_uid != os.getuid():
                continue
            status, kb = process_memory(pid)
            name = status['Name'].strip()
            if kb > 0:
                largest.append((kb, name if re.fullmatch(r'[\w.+-]{1,32}', name) else '?',
                                status['PPid'].strip() in pids))
        except (OSError, KeyError, ValueError, IndexError):
            continue  # exited or unreadable between the cgroup and process reads
    return [{'name': name, 'mb': (kb + 1023) // 1024, 'child': child}
            for kb, name, child in sorted(largest, reverse=True)[:3]]


def agent_usage(rule, facts, learned, own_scopes):
    """#2850: the MB all agents of the reading use, each counted up to what it is charged: how far this rises is what
    the rule's one amount for all agents has to cover. Past its charge an agent was never held room."""
    facts, agent_costs, _on = per_project(rule, facts, learned)
    used = 0
    over = []
    for i, p in enumerate(facts['pieces']):
        kind = cr.capacity_kind(rule, p['kind'])
        if rule['kinds'][kind]['group'] == 'agent' and cr.is_num(p.get('demandMb')):
            learned_cost = None if p.get('unlearned') is True else agent_costs
            charge = cr.cost_of(rule, kind, learned_cost, p.get('declaredMb'))['mb']
            used += min(p['demandMb'], charge)
            if p['demandMb'] > charge and i in own_scopes:
                over.append((p['demandMb'] - charge, i, charge))
    details = []
    for excess, i, charge in sorted(over, reverse=True)[:AGENT_GROWTH_TOP]:
        scope, tagged = own_scopes[i]
        details.append({'tagged': tagged, 'demandMb': math.ceil(excess + charge), 'chargeMb': charge,
                        'top': top_processes(scope)})
    return math.ceil(used), details


def _point(points, agents, mb):
    """Add one measured count to the rising points: never less than for fewer agents, the same amount one point."""
    mb = max(mb, points[-1]['mb'] if points else 0)
    if points and points[-1]['mb'] == mb:
        points[-1]['agents'] = agents           # the same amount up to this count
    elif mb > 0:                                # agents that never grew: a broken reading, not calm ones
        points.append({'agents': agents, 'mb': mb})


def _p99(growth):
    return math.ceil(sorted(growth)[min(len(growth) - 1, len(growth) * AGENT_AMOUNT_PERCENTILE // 100)])


def growth_amounts(rule, rows, now_s, runs=()):
    """#2850: ([{agents, mb}] or None, the same by starting agents or None, seconds seen) from the recorder's lines,
    oldest first: for each number of agents
    with AGENT_AMOUNT_COUNT_SECONDS of readings the p99 of how much all agents together grew within
    AGENT_AMOUNT_SECONDS from there, each counted up to its charge (`usedMb`), never less than for fewer agents
    (cr.agent_growth_mb reads it). None, so today's rule, below a day of time with agents in it. A line with no
    measured agent (including older logs blind to agents of other users, #2841) is no evidence and
    ends the stretch, as a gap or a clock that went back does. A line of a kit before `usedMb` counts the agents'
    whole use less what each of its growths has above the largest charge the rule allows, so an update does not start
    the day again.

    By starting agents: the p99 of the same growth over the readings with at least that many agents `starting`, once
    there are AGENT_AMOUNT_COUNT_SECONDS of them. A line of a kit before `starting` counts the agents of `runs`
    ([(first, last reading)] of the runs still known) that were new then. A run no longer known makes that count too
    low, so its growth only raises the amount of fewer."""
    born = sorted(first for first, _ in runs)
    grown_up = sorted(min(last, first + AGENT_SETTLE_SECONDS) for first, last in runs)

    def starting_of(row):
        if 'starting' in row:
            return row['starting'] if type(row['starting']) is int else 0
        return bisect.bisect_right(born, row['atS']) - bisect.bisect_right(grown_up, row['atS'])
    rest = max(math.floor(k['startMb'] * rule['learnedBounds']['maxPercent'] / 100) - cr.usual_mb(rule, name)
               for name, k in rule['kinds'].items() if k['group'] == 'agent')

    def used_of(row):
        if not any(type(row.get(k)) is int and row[k] > 0 for k in ('tagged', 'untagged')) or \
                type(row.get('agents')) is not int or row['agents'] < 1:
            return None
        if 'usedMb' in row:
            return ('usedMb', row['usedMb']) if cr.is_num(row['usedMb']) and row['usedMb'] >= 0 else None
        grown = [row.get('growMb'), row.get('otherGrowMb', [])]
        if not cr.is_num(row.get('agentsMb')) or not all(isinstance(g, list) and all(map(cr.is_num, g)) for g in grown):
            return None
        return 'agentsMb', max(0, row['agentsMb'] - sum(max(0, x - rest) for g in grown for x in g))

    stretches, last = [], None
    for row in rows:
        at, used = row.get('atS'), used_of(row)
        if type(at) is not int or not now_s - AGENT_AMOUNT_LOOKBACK_SECONDS <= at <= now_s or used is None:
            last = None
            continue
        if last is None or last[1] != used[0] or not 0 <= at - last[0] <= AGENT_AMOUNT_GAP_SECONDS:
            stretches.append([])
        stretches[-1].append((at, used[1], row['agents'], starting_of(row)))
        last = at, used[0]
    seen_s = sum(s[-1][0] - s[0][0] for s in stretches)
    if seen_s < AGENT_AMOUNT_DAY_SECONDS:
        return None, None, seen_s
    grew = {}                                   # agents: [seconds read, growth from each reading]
    began = []                                  # the readings with starting agents: (how many, seconds, growth)
    for s in stretches:
        end, tops = 0, collections.deque()      # tops: the window's readings, each higher than those after it
        for i, (at, used, agents, starting) in enumerate(s):
            if s[-1][0] < at + AGENT_AMOUNT_SECONDS:
                break                           # not seen to its end
            while end < len(s) and s[end][0] <= at + AGENT_AMOUNT_SECONDS:
                while tops and s[tops[-1]][1] <= s[end][1]:
                    tops.pop()
                tops.append(end)
                end += 1
            while tops[0] < i:
                tops.popleft()
            of = grew.setdefault(agents, [0, []])
            of[0] += s[i + 1][0] - at
            of[1].append(s[tops[0]][1] - used)
            if starting > 0:
                began.append((starting, s[i + 1][0] - at, of[1][-1]))
    points, starts = [], []
    for agents, (read_s, growth) in sorted(grew.items()):
        if read_s >= AGENT_AMOUNT_COUNT_SECONDS:
            _point(points, agents, _p99(growth))
    for starting in range(1, max((n for n, _, _ in began), default=0) + 1):
        began = [reading for reading in began if reading[0] >= starting]
        if sum(read_s for _, read_s, _ in began) < AGENT_AMOUNT_COUNT_SECONDS:
            break
        _point(starts, starting, _p99([growth for _, _, growth in began]))
    return points or None, points and starts or None, seen_s


def known_runs(rule, state_dir):
    """[(first, last reading)] in epoch seconds of this user's agent runs still on file; one that runs has no end."""
    out = []
    for name in (AGENT_RUNS_FILE, AGENT_RUNS_OTHER_FILE):
        runs, live, _ok = read_agent_runs(rule, os.path.join(state_dir, name), [])
        out += [(r['atMs'] / 1000 - r['ranS'], r['atMs'] / 1000) for of in runs.values() for r in of
                if cr.is_num(r.get('ranS')) and r['ranS'] >= 0]
        out += [(rec['first'], math.inf) for rec in live.values() if rec['first'] is not None]
    return out


def _growth_points(value):
    """`value` when it is what growth_amounts gives (or None), else ValueError."""
    if value is not None:
        pairs = [(p['agents'], p['mb']) for p in value]
        if not pairs or any(type(n) is not int or n < 1 for p in pairs for n in p) or any(
                a[0] >= b[0] or a[1] >= b[1] for a, b in zip(pairs, pairs[1:])):
            raise ValueError('not measured amounts')
    return value


def agent_growth(hq, rule, state_dir, now_s):
    """growth_amounts from this user's log, worked out at most every AGENT_AMOUNT_SECONDS: (points or None, points by
    starting agents or None, seconds seen). The kept answer is only a shortcut: missing, broken, older, from the future
    or of a kit before `byStarting`, it is worked out again."""
    path, now_s = os.path.join(state_dir, AGENT_AMOUNT_FILE), math.floor(now_s)
    try:
        with open(path, encoding='utf-8') as f:
            kept = cr.loads(f.read(1 << 14))
        if (kept['v'] == 1 and type(kept['atS']) is int and 0 <= now_s - kept['atS'] < AGENT_AMOUNT_SECONDS
                and type(kept['seenS']) is int):
            return _growth_points(kept['byAgents']), _growth_points(kept['byStarting']), kept['seenS']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        rows = hq._history(state_dir, AGENT_GROWTH_FILE, now_s - AGENT_AMOUNT_LOOKBACK_SECONDS)
        points, starts, seen_s = growth_amounts(rule, rows, now_s, known_runs(rule, state_dir))
    except OSError:
        return None, None, 0
    try:
        if writable_state_home():
            _write_state(path, {'v': 1, 'atS': now_s, 'byAgents': points, 'byStarting': starts, 'seenS': seen_s})
    except OSError:
        pass
    return points, starts, seen_s


def usual_seconds(hq, rule, state_dir, kind, rule_kind):
    """The usual (median) run time of a kind: a job's from measured.jsonl (its own runs, else its parent kind's, else
    every job's), an agent's from its finished runs; without any, USUAL_SECONDS."""
    if rule['kinds'][rule_kind]['group'] == 'agent':
        runs, _live, _ok = read_agent_runs(rule, os.path.join(state_dir, AGENT_RUNS_FILE), [])
        times = [[r['ranS'] for r in runs.get(rule_kind, ()) if cr.is_num(r.get('ranS'))]]
    else:
        ran = [(r.get('kind'), r['seconds']) for suffix in ('.1', '') for r in hq._records(
            state_dir, 'measured.jsonl' + suffix) if cr.is_num(r.get('seconds')) and r['seconds'] >= 0]
        times = [[s for k, s in ran if k == kind], [s for k, s in ran if k == (kind or '').split('.')[0]],
                 [s for _, s in ran]]
    known = next((sorted(t) for t in times if t), None)
    return USUAL_SECONDS if known is None else math.ceil(known[len(known) // 2])


class Shadow:
    """#2850: the starts mode shadow would have made and today's rule did not (SHADOW_STARTS_FILE, under its lock),
    so that it never says yes to every waiting job against the same free memory. Each asker (`who`: a heavy job, or
    for an agent its caller, kind and size, as an agent start has no name of its own) has one entry: started once,
    held with its charge for its kind's usual run time, or until today's rule lets it in too and it runs for real.
    After that it is done and never starts again; an agent asker's entry goes, as its next ask is another start.

    Runs again: an asker with an entry changes nothing. Stops half-way: the lock goes with its process, the file is
    whole or as before, and it is written before the log line (a start missing in the log, never one held by nobody).
    Missing or broken file: no starts held. A clock that went back: an entry from the future goes. In mode real
    nothing is held (the jobs run), the entries only keep each start to one line."""

    def __init__(self, state_dir, who, now_s):
        self.dir, self.who, self.now, self.lock = state_dir, who, math.floor(now_s), None
        self.path, self.jobs = os.path.join(state_dir, SHADOW_STARTS_FILE), {}

    def __enter__(self):
        """Self, or None when the list cannot be read and written now: no shadow answer this time."""
        try:
            if not writable_state_home():
                return None
            hfold.private_folders(self.dir)
            self.lock = os.open(self.path + '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            end = time.monotonic() + AGENT_LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        return None
                    time.sleep(0.02)
        except OSError:
            return None
        try:
            with open(self.path, encoding='utf-8') as f:
                kept = cr.loads(f.read(1 << 20))
            for who, e in kept['jobs'].items() if kept['v'] == 1 else ():
                if (type(e['atS']) is int and type(e['untilS']) is int and type(e['mb']) is int and e['mb'] >= 0
                        and isinstance(e['kind'], str) and e['state'] in ('refused', 'held', 'done')
                        and e['atS'] <= self.now and (
                            self.now < max(e['atS'], e['untilS']) + SHADOW_KEEP_SECONDS or self.waits(who))):
                    self.jobs[who] = e
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return self

    def __exit__(self, *_exc):
        if self.lock is not None:
            os.close(self.lock)

    @staticmethod
    def waits(who):
        """Whether that job's heavy still runs: its entry stays, or a long wait would start it a second time."""
        pid, _, tick = who[4:].partition('-')
        return bool(JOB_ID_RE.match(who)) and str(_start_tick(pid)) == tick

    def held(self):
        """The other askers' starts held now, as pieces of the rule: not there yet, so each owes its whole charge."""
        return [{'kind': e['kind'], 'mb': e['mb']} for who, e in self.jobs.items()
                if who != self.who and e['state'] == 'held' and self.now < e['untilS']]

    def keep(self, out, name, kind, charge_mb, severe_percent, usual):
        """Take this ask's two answers into the list, and into the log when they say something new. name: the kind as
        asked, kind: the rule's; usual: a function, read only for a start."""
        growth, memory = out['agentGrowth'], out['memory']
        if 'realAdmit' not in growth or memory['marginMb'] is None:
            return
        reserve, real, mode = growth['reserveAdmit'], growth['realAdmit'], growth['mode']
        e, event = self.jobs.get(self.who), None
        job = self.who.startswith('job:')
        if e is not None and not job and e['state'] == 'held' and self.now >= e['untilS']:
            e = None                                    # its time is over: this is another start
        state = e['state'] if e else None
        if reserve:
            if state == 'held':
                event, state = 'started', 'done'
            elif state == 'refused':
                state = 'done'
        elif state in (None, 'refused'):
            event, state = ('start', 'held') if real else (None, 'refused')
        until = self.now if event is None or event == 'started' else self.now + (usual() if mode == 'shadow' else 0)
        new = e is None or e['state'] != state
        if not new and (state != 'refused' or self.now - e['atS'] < SHADOW_REPEAT_SECONDS):
            return
        if state is None and real:
            return                                      # both let it in and it was never refused: nothing to compare
        if state is not None and (job or state != 'done'):
            self.jobs[self.who] = {'kind': kind, 'mb': charge_mb, 'atS': self.now, 'untilS': until, 'state': state}
        else:
            self.jobs.pop(self.who, None)
        for old in sorted((w for w, x in self.jobs.items() if x['state'] != 'held'),
                          key=lambda w: self.jobs[w]['atS'])[:max(0, len(self.jobs) - SHADOW_MAX_JOBS)]:
            del self.jobs[old]
        try:
            _write_state(self.path, {'v': 1, 'jobs': self.jobs})
        except OSError:
            return
        line = {k: growth[k] for k in ('mode', 'mb', 'reserveAdmit', 'realAdmit', 'reserveOwedMb', 'realOwedMb')}
        record_sample(os.path.join(self.dir, SHADOW_FILE), dict(
            line, **measurement_fields(), atS=self.now, id=self.who, event=event, kind=name or MB_KIND, level=out['level'],
            chargeMb=charge_mb, untilS=until, heldMb=growth['heldMb'], agents=out['queue']['agents'],
            availableMb=memory['availableMb'], marginMb=memory['marginMb'],
            severeMb=memory['marginMb'] * severe_percent // 100), make_state=True)


FOR_ENV = 'HEAVY_FACTS_FOR'      # which job asks (heavy's own check): one shadow start per job (Shadow)
JOB_ID_RE = re.compile(r'^job:[0-9]{1,10}-[0-9]{1,20}\Z')


def asker(kind, mb):
    """Who asks, for Shadow: the job heavy names in FOR_ENV, else the caller (caller_id) with what it asks for."""
    named = os.environ.get(FOR_ENV) or ''
    return named if JOB_ID_RE.match(named) else f'ask:{caller_id()}:{kind or ""}:{mb}'


def growth_sample(rule, host, scopes, complete, now_s, readings, own_scopes):
    """#1816, #2841: record the growth of every user's live scopes counted by capacity. Only this user's
    agents enter learn_agents. Never store another user's scope name or project in the log."""
    available_mb = readings['facts'].get('availableMb')
    row = {'atS': math.floor(now_s), 'availableMb': math.floor(available_mb) if cr.is_num(available_mb) else None,
           'level': readings['pressure']['job']['level'], 'waiting': readings['queue']['waiting']}
    units = agent_units()
    if not complete or units.get('problem') or any(mb is None for _, mb, _ in scopes.values()):
        row.update(agents=len(scopes) if complete else None, tagged=None, untagged=None, growMb=None,
                   otherGrowMb=None, agentsMb=None, usedMb=None, agentError='cannot read all agent scopes or tags')
    else:
        tagged, untagged, boxes = [], [], collections.Counter()
        for scope, (unit, mb, box) in scopes.items():
            boxes[box if box and scope.startswith(box + '/') else None] += mb
            if unit and unit[0] in units['agents']:
                kind = unit[1] if unit[1] in rule['kinds'] else rule['unknownKinds']['other']
                (tagged if unit[1] else untagged).append(math.ceil(mb - cr.usual_mb(rule, kind)))

        # Include each outer slice once, falling back to its scopes if it disappeared between reads.
        total = 0
        for box, mb in boxes.items():
            demand = scope_demand(host, box) if box else None
            total += demand if cr.is_num(demand) else mb

        def largest(values):
            return sorted((v for v in values if v > 0), reverse=True)[:AGENT_GROWTH_TOP]

        used_mb, over = agent_usage(rule, readings['facts'], readings['learned'], own_scopes)
        if over:
            row['overshoots'] = over
        row.update(agents=len(scopes), starting=sum(p.get('starting') is True for p in readings['facts']['pieces']),
                   tagged=len(tagged), untagged=len(untagged), growMb=largest(tagged),
                   otherGrowMb=largest(untagged), agentsMb=math.ceil(total), usedMb=used_mb)
    return row


def owes_of(where, ticket, demand, now, heavy_box, scope):
    """#2850: heavy_queue.job_owes (where['jobOwes']) for one admitted ticket's job read now (demand: its use,
    containers included), or None: its whole debt. Its memory is all in its scope (plain) only when it labelled no
    containers."""
    state_dir = where.get('stateDir')
    if not state_dir:
        return None
    plain = not (where.get('containers') and isinstance(scope, str) and SCOPE_RE.match(scope)
                 and where['containers'](scope, cg(heavy_box + '/' + scope)))
    try:
        owes = where['jobOwes'](state_dir, ticket, demand, now.timestamp(), plain)
    except Exception:           # never a traceback in the capacity check: the whole debt, as before
        return None
    return owes if cr.is_num(owes) and owes >= 0 else None


def mark_agent_starts(pieces, now_s):
    """#2523: an agent younger than AGENT_SETTLE_SECONDS is `starting`: it owes its cost less its use, outside the
    amount all agents share. Its age is its scope folder's (a folder made inside only makes it younger), so it is right
    on the first reading after a restart of T3 or of the kit; an age that cannot be read is young. The scope's path
    never goes into the facts cache."""
    for piece in pieces:
        scope, age = piece.pop('agentScope', None), piece.pop('agentAge', None)
        if scope is not None:
            try:
                age = now_s - os.stat(ROOT + scope).st_mtime
            except OSError:
                age = 0
        if age is not None and age < AGENT_SETTLE_SECONDS:
            piece['starting'] = True


def read_machine(rule, where, carry, now):
    """This machine's readings now: what the cache keeps (the same for every caller with these settings)."""
    notes = []
    uid = os.getuid()
    host = rd.RealHost(ROOT)
    m = rd.read_machine(host)
    manager = manager_path(uid)
    tier = machine_tier(host, m, uid)
    mine = tier == 'full'                           # this user's own agents and heavy jobs can be read
    full = tier in ('full', 'machine')              # cgroups: every user's pieces can be read
    heavy_rel = '/' + slice_path(where['slice'])
    heavy_box = manager + heavy_rel
    learned_notes = []
    learned = where['learned'](learned_notes)
    # a running job whose step has learned is charged that step's peak, the way its own ask was (#2650)
    by_step = where['stepCosts'](learned_notes) if where.get('stepCosts') else {}
    unknown_job = rule['unknownKinds']['job']
    unknown_job_mb = None if rule['kinds'][unknown_job].get('plusDeclared') else \
        cr.cost_of(rule, unknown_job, kind_learned(rule, learned, unknown_job, unknown_job), None)['mb']
    pieces, running, waiting, owners, ticketed, empty, orphaned = [], 0, 0, {}, set(), [], []
    installed = kit_load.installed_kit(__file__)
    for t in tickets(where['queueDir']):
        if isinstance(t.get('scope'), str):
            ticketed.add(t['scope'])
        if t['state'] == 'waiting':
            waiting += 1
            notes += waiter_notes(t, installed)
            continue
        running += 1
        if where.get('holdNote') and where['holdNote'](t):      # #2467: its work is counted twice
            notes.append(where['holdNote'](t))
        scope = t.get('scope')
        demand = None
        if mine and isinstance(scope, str) and SCOPE_RE.match(scope):
            # an admitted job whose scope is not there (yet) owes its whole cost: it is never dropped
            demand = rd.read_piece_demand(host, 'v2', cg(heavy_box + '/' + scope)).get('demandMb')
            demand = with_containers(host, where, heavy_box, scope, demand)
            owners.update(dict.fromkeys(scope_pids(heavy_box + '/' + scope), len(pieces)))
        rk = ticket_kind(rule, t['kind'])
        decl = t.get('mb')
        if not rule['kinds'][rk].get('plusDeclared'):
            fl = step_learned(rule, by_step, t['kind'], t.get('step')) or kind_learned(rule, learned, t['kind'], rk)
            decl = cr.cost_of(rule, rk, fl, decl)['mb']
        piece = {'kind': rk, 'demandMb': demand, 'declaredMb': decl}
        if cr.is_num(demand) and where.get('jobOwes'):
            # #2850: what it can still grow at its age by its measured runs (answer() uses it in mode real only);
            # not read yet, or a queue module without it: its whole debt
            owes = owes_of(where, t, demand, now, heavy_box, scope)
            if owes is not None:
                piece['owesMb'] = owes
        if mine and isinstance(scope, str) and SCOPE_RE.match(scope):
            piece['scope'] = scope              # its caller's own job when it asks from inside it (own_job)
        pieces.append(piece)
    if mine:
        # a plain heavy (no --kind: no ticket) and a kept scope are jobs too: every scope in this user's heavy slice
        # that no live ticket names is one of the rule's unknownKinds.job, as another user's are (other_users), while
        # its heavy runs. One whose heavy is gone (#2624: a cancelled CI job's) is no job: counted as a running job
        # owing its whole cost it took the slice's first-job floor and about 3 GB for a day; its memory is in the
        # machine's reading, and the sweep stops it
        coming = starting(where['queueDir'])    # before the list: a scope made in between is in the list
        try:
            plain = sorted(n for n in os.listdir(ROOT + heavy_box) if SCOPE_RE.match(n) and n not in ticketed)
        except FileNotFoundError:
            plain = []
        except OSError as e:
            plain = []
            notes.append(f'{heavy_box} cannot be listed ({e.strerror}): plain heavy jobs not counted')
            full, tier = False, 'basic'
        counted = set()
        for n in plain:
            demand = with_containers(host, where, heavy_box, n, scope_demand(host, f'{heavy_box}/{n}', empty))
            if demand is not False and heavy_gone(f'{heavy_box}/{n}', manager):
                orphaned.append(n)      # #2624: its memory is in the machine's reading already; it owes nothing more
            elif demand is not False:
                owners.update(dict.fromkeys(scope_pids(f'{heavy_box}/{n}'), len(pieces)))
                pieces.append({'kind': unknown_job, 'demandMb': demand, 'declaredMb': unknown_job_mb, 'scope': n})
                running += 1
                counted.add(n)
        for n in coming:
            if n not in counted:    # #3367: admitted, its scope not there yet, or made but not ready to be read (no
                # memory.stat, no process): it owes its whole cost, as a ticket's job does then
                pieces.append({'kind': unknown_job, 'demandMb': None, 'declaredMb': unknown_job_mb, 'scope': n})
                running += 1
    own_jobs = running
    agent_box, seen, seen_other, untagged = None, {}, {}, []
    growth, own_scopes, errors = {}, {}, []
    if mine:
        scopes, agent_box, more = agent_scopes(manager, errors)
        notes += more
        if agent_units().get('problem'):
            notes.append(f"agent-units.json cannot be read ({agent_units()['problem']}): agent costs are not learned "
                         '(each agent kind costs its start value)')
        for s in scopes:
            demand = scope_demand(host, s, empty)
            if demand is not False:
                owners.update(dict.fromkeys(scope_pids(s), len(pieces)))
                # #882 D5: a unit that names its kind costs that kind's cost (a light agent its learned light cost);
                # any other agent scope (untagged, shared, a terminal) a writer, the safe side
                unit = agent_unit(os.path.basename(s))
                growth[s] = (unit, demand, agent_box)
                if unit and unit[0] in agent_units()['agents']:
                    own_scopes[len(pieces)] = (s, bool(unit[1]))
                kind = unit[1] if unit and unit[1] in rule['kinds'] else rule['unknownKinds']['other']
                project = agent_project(s)
                pieces.append(dict({'kind': kind, 'demandMb': demand, 'agentScope': s},
                                   **({'project': project} if project else {})))
                # Learned only from units that name their kind (the gate's runs), from their real use (anon + shmem
                # + swap, memory.stat). Never memory.peak: it counts page cache, so one agent that read files learns
                # a writer near the cap. No or an unreadable memory.stat: nothing learned (the cost stays).
                if unit and unit[1] and cr.is_num(demand) and demand > 0:
                    seen[s] = dict({'kind': unit[1], 'mb': demand}, **({'project': project} if project else {}))
                elif unit and unit[0] in agent_units()['agents'] and cr.is_num(demand) and demand > 0:
                    # #1816: an untagged agent (an orchestrator, the assistant, a thread a person started) learns
                    # its own runs, in a file of its own (AGENT_RUNS_OTHER_FILE): never the tagged writers' cost
                    seen_other[s] = dict({'kind': kind, 'mb': demand}, **({'project': project} if project else {}))
                    untagged.append(pieces[-1])
    agents = len(growth)
    if tier == 'macos':
        found = darwin_agents(host, uid)
        if found is None:
            tier = 'basic'
            notes.append(f'{PS} {" ".join(PS_ARGS)} gave no answer: T3 agents cannot be counted, never free')
        for thread in sorted(found or ()):
            mb, age = found[thread]
            pieces.append({'kind': rule['unknownKinds']['other'], 'demandMb': mb, 'agentAge': age})
            agents += 1
    if full:
        more, jobs, other_agents, blind, more_notes = other_users(
            rule, host, uid, heavy_rel, owners, len(pieces), errors, empty, orphaned)
        growth.update(other_agents)
        notes += more_notes
        for p in more:
            if p['kind'] == unknown_job and unknown_job_mb is not None:
                p['declaredMb'] = unknown_job_mb
        pieces += more
        running, agents = running + jobs, agents + len(other_agents)
        if jobs or other_agents:
            notes.append(f'other users: {jobs} heavy job(s), {len(other_agents)} agent(s) (counted)')
        if blind:
            full, tier = False, 'basic'
            notes += blind
    mark_agent_starts(pieces, now.timestamp())
    # Missing managers and scopes that ended during the walk are normal. A closed subtree can hide agents.
    unreadable = next((e for e in errors if e.errno != errno.ENOENT), None)
    if unreadable:
        full, tier = False, 'basic'
        notes.append(f'cannot list all agent scopes ({unreadable.strerror}): agent count may be incomplete')
    if orphaned:
        notes.append(f'{len(orphaned)} heavy scope(s) whose heavy is gone counted by the memory they use only (no job, '
                     f'no debt; heavy sweep stops them), e.g. {orphaned[0][:80]}')
    if empty:
        notes.append(f'{len(empty)} empty scope(s) not counted (no process left: cgroup.events populated 0; '
                     f"their owner's systemctl --user stop ends them), e.g. {os.path.basename(empty[0])[:80]}")
    write_history = False
    if mine and where.get('agentRuns'):  # #882 D5: what this user's agents really use (their own scopes)
        write_history = writable_state_home()
        learned = dict(
            learned, **learn_agents(rule, where['agentRuns'], seen, learned_notes, now.timestamp(), write=write_history)
        )
        other = learn_agents(
            rule,
            os.path.join(os.path.dirname(where['agentRuns']), AGENT_RUNS_OTHER_FILE),
            seen_other,
            learned_notes,
            now.timestamp(),
            write=write_history,
        )
        for piece in untagged:
            own = ((other.get(piece['kind']) or {}).get('projects') or {}).get(piece.get('project'))
            if cr.is_num(own):          # only a project with AGENT_RUNS_TO_LOWER runs of its untagged agents
                piece['untaggedMb'] = own
    def size(kind):        # a reservation by kind (#861): the rule's cost of one piece of it, learned from peaks
        rk = ask_kind(rule, kind)
        return cr.cost_of(rule, rk, kind_learned(rule, learned, kind, rk), None)['mb']
    res, more, _ = reservation_files(where['reserveDir'], now, size=size)
    notes += more
    listed = {d['user']: d['dir'] for d in where.get('reserveDirs', ())}
    if where['user'] in listed:
        # #844: the caller's own folder in the machine file is its too (unless it is the one just read)
        try:
            again = os.path.samefile(ROOT + listed[where['user']], where['reserveDir'])
        except OSError:
            again = False
        if not again:
            more_res, more, _ = reservation_files(ROOT + listed[where['user']], now, size=size)
            res += more_res
            notes += more
    if tier in ('full', 'machine'):
        # #945: a caller with no user manager is often another user (a CI runner, root), whose own reserve.d is not
        # the owner's: read every person's, so it never takes the room they keep. One it cannot read: never free.
        # #800: the full tier reads them too, so one person's reservation holds against every other person's work;
        # there one it cannot read (a home closed to others, as most are by default) is a note, as before #800 it
        # was not read at all: a person who wants it seen makes ~/.config/t3-capacity/reserve.d readable to others.
        dirs, blind, more = other_reserve_dirs(uid, listed)
        notes += more
        for more_res, more, cannot in read_homes(dirs, now, size):
            res += more_res
            notes += more
            blind += cannot
        if blind and tier == 'machine':
            full, tier = False, 'basic'
            notes += blind
        elif blind:
            notes += [b.replace(': never free here', '') + ': not counted' for b in blind[:8]]
    # #923, #945: a piece working in a reservation's folder owes its debt once, not there too, and never in two
    count_in_reservations(res, owners, pieces)
    notes += release_idle(res, now.timestamp())
    held, more = held_cgroups(host, where['holds'], where['user'], heavy_rel)
    notes += [f'reservation {n}.conf has the name of a machine-file hold: both hold; rename the file'
              for n in sorted({r['name'] for r in res} & {h['label'] for h in where['holds']})]
    res += held
    notes += more
    notes += [f'{g["reading"]}: {g["instead"]}' for g in m['gaps']]
    load = load1(host)
    cpu = cpu_reading(host)
    if tier == 'macos' and (load is None or cpu.get('hostCores') is None):
        tier = 'basic'
        notes.append('CPU load or core count gave no answer: CPU brake cannot be checked, never free')
    if tier == 'basic':
        notes.append(BASIC_WHY)
    elif tier == 'machine':
        notes.append(MACHINE_WHY)
    elif tier == 'macos':
        notes.append(MACOS_WHY)
    notes += learned_notes
    # A box with no live piece of its own passes no box pressure (as the server's observer); one that has some is
    # read by the shared reader: missing or broken is "unreadable".
    box_psi = {'job': rd.read_box_psi(host, m, cg(heavy_box)) if full and mine and own_jobs else None,
               'agent': rd.read_box_psi(host, m, cg(agent_box)) if full and agent_box and agents else None}
    cap, in_job = cap_psi(host, m, cg(heavy_box)) if full else (None, False)
    at_ms = int(now.timestamp() * 1000)
    readings = {'v': CACHE_VERSION, 'key': where['key'], 'atMs': at_ms, 'jobCapAtMs': at_ms if in_job else None,
                'idleJobBox': full and mine and not running and empty_cgroup(heavy_box),
                'tier': tier,
                'facts': {'totalMb': m['totalMb'], 'availableMb': m['availableMb'], 'cpuCores': m['cpuCores'],
                          'pieceCaps': tier == 'full', 'swap': m['swap'], 'psi': m['psi'], 'osLevel': m['osLevel'],
                          'capPsi': cap, 'pieces': pieces},
                'boxPsi': box_psi, 'reservations': res, 'learned': learned, 'carry': carry,
                'notes': notes, 'load1': load, 'cpu': cpu,
                'queue': {'running': running, 'waiting': waiting, 'agents': agents}}
    readings['pressure'] = {}
    for group in ('agent', 'job'):
        previous = (carry or {}).get(group)
        level, state, _, signal = cr.level_with_signal(rule, group_facts(readings, group), previous, at_ms)
        readings['pressure'][group] = state
        old = previous and previous.get('level')
        if old in ('ok', 'elevated', 'severe') and old != level and where.get('stateDir') and writable_state_home():
            record_sample(os.path.join(where['stateDir'], 'pressure.jsonl'),
                          {'atMs': at_ms, 'group': group, 'from': old, 'to': level, 'signal': signal}, make_state=True)
    if write_history:
        record_sample(os.path.join(os.path.dirname(where['agentRuns']), AGENT_GROWTH_FILE),
                      lambda: growth_sample(rule, host, growth, full, now.timestamp(), readings,
                                            own_scopes), now.timestamp())
    return readings


def no_carry():
    """The pressure state when none can be carried on safely: "elevated" (the rule's floors only), so the level
    never drops straight to ok past the hold-down."""
    return {g: {'level': 'elevated', 'calmSinceMs': None} for g in ('agent', 'job')}


def read_cache(folder, name, now_ms, key):
    """(readings while fresh, else None; the pressure state to carry on, else None) from the file `name` in the open
    `folder` (a Folder: never its path again, #951). Anything odd is not trusted. No
    file, or one older than CARRY_SECONDS: nothing to carry (None). A file that is there but cannot be used (another
    version, as once after an update or while an old heavy writes it too; other settings, broken, from the future,
    not this user's own): no_carry(), so the hold-down is never skipped (#945). No file of its own yet, but another
    cache file of this user's beside it written in the last CARRY_SECONDS (another version just after an update, or
    other settings): no_carry() too; from its own file on, it steps down by its own hold-down."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=folder.fd)
    except FileNotFoundError:
        return None, (no_carry() if other_caches(folder, name, recent=True) else None)
    except OSError:
        return None, no_carry()
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o077 or not stat.S_ISREG(st.st_mode):
            return None, no_carry()
        data = cr.loads(os.read(fd, 1 << 20).decode('utf-8'))
    except (OSError, ValueError):
        return None, no_carry()
    finally:
        os.close(fd)
    if not (isinstance(data, dict) and data.get('v') == CACHE_VERSION and set(data) == CACHE_KEYS
            and data['key'] == key and type(data['atMs']) is int and isinstance(data['pressure'], dict)
            and isinstance(data['facts'], dict)):
        return None, no_carry()
    age = now_ms - data['atMs']
    if age < 0:
        return None, no_carry()
    carry = data['pressure'] if age <= CARRY_SECONDS * 1000 else None
    return (data if age < CACHE_SECONDS * 1000 and carry is not None else None), carry


def other_caches(folder, own_name, recent):
    """The names of the other cache files of this user's (any version or settings, an older kit's heavy-facts.json
    too) beside `own_name` in the open `folder`, written in the last CARRY_SECONDS (recent) or before (not recent). A
    file from the future is recent."""
    try:
        names = os.listdir(folder.fd)
    except OSError:
        return []
    out = []
    for name in names:
        if name == own_name or not CACHE_FILE_RE.match(name):
            continue
        try:
            st = os.lstat(name, dir_fd=folder.fd)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and \
                (time.time() - st.st_mtime <= CARRY_SECONDS) == recent:
            out.append(name)
    return out


def write_cache(folder, base, data):
    """Whole or not at all: a unique temporary file renamed over the file `base` in the open `folder` (every step
    through its handle, #951). A temporary file left by a writer that stopped half-way is removed once it is a minute
    old, and this user's cache files of other settings or versions once they are past the carry window (they can
    carry nothing then), so they do not pile up."""
    fd_dir = folder.fd
    for name in os.listdir(fd_dir):
        if name.startswith(base + '.') and name.endswith('.tmp'):
            try:
                if time.time() - os.lstat(name, dir_fd=fd_dir).st_mtime > STALE_TMP_SECONDS:
                    os.unlink(name, dir_fd=fd_dir)
            except OSError:
                pass
    for old in other_caches(folder, base, recent=False):    # other settings or versions, past the carry window
        try:
            os.unlink(old, dir_fd=fd_dir)
        except OSError:
            pass
    tmp = f'{base}.{os.getpid()}.{os.urandom(4).hex()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd_dir)
    try:
        os.write(fd, json.dumps(data, separators=(',', ':')).encode())
    finally:
        os.close(fd)
    os.replace(tmp, base, src_dir_fd=fd_dir, dst_dir_fd=fd_dir)


def own(r, cwds):
    return any(under(c, r['prefixes']) for c in cwds if c)


def heavy_scope_of(cgroup, slice_cg):
    """The scope heavy made that `cgroup` is (a heavy-*.scope right below the slice's cgroup `slice_cg`), else None.
    One rule with bin/heavy heavy_scope_of (in_heavy_scope: a nested run), so the caller heavy facts credits with its
    own job is exactly a caller heavy runs nested, whose start check never runs (tests/facts.test.py OneScopeRule
    checks the two copies agree: the same body, and the same answers; plain heavy loads only the small
    lib/heavy_signals.py, not this module, so that copy stays). Only the scope itself: a cgroup below it is
    not nested for heavy, so a heavy started there runs its own start check, which must never get the job's room."""
    if not cgroup or not slice_cg:
        return None
    parent, _, leaf = cgroup.rpartition('/')
    return leaf if parent == slice_cg and leaf.startswith('heavy-') and leaf.endswith('.scope') else None


def own_job(slice_name, uid=None):
    """The scope of this user's heavy job the caller runs in (its cgroup is that scope itself: heavy_scope_of), else
    None. slice_name: heavy's slice.
    From /proc/self/cgroup only, as heavy tells a nested run (in_heavy_scope): $HEAVY_SCOPE is not trusted, since a
    process that left the scope (`systemd-run --scope`) still has it. Unreadable, cgroup v1, a path that is not in
    plain form, a cgroup below the scope or anywhere else: None."""
    uid = os.getuid() if uid is None else uid
    text, _err = _small_text(ROOT + '/proc/self/cgroup')
    line = next((x[3:].strip() for x in (text or '').splitlines() if x.startswith('0::')), None)    # as heavy's
    if line is None or rd.cgroup_path(line) != line:
        return None
    box = f'{manager_path(uid)}/{slice_path(slice_name)}'[len(rd.CGROUP):]
    scope = heavy_scope_of(line, box)
    return scope if scope is not None and SCOPE_RE.match(scope) else None


def own_piece(readings, group, job):
    """The caller's own heavy job among the readings' pieces, for an ask of the job group (work it starts from
    inside its scope is part of that job; a new agent never is), else None. Readings without scopes (an older kit's
    cache) have none."""
    if job is None or group != 'job' or not isinstance(readings['facts'].get('pieces'), list):
        return None
    return next((p for p in readings['facts']['pieces'] if isinstance(p, dict) and p.get('scope') == job), None)


def group_facts(readings, group):
    """The pressure state and each admission must see the same slice and attribution."""
    return dict(readings['facts'], boxPsi=readings['boxPsi'][group],
                idleJobBox=group == 'job' and readings.get('idleJobBox') is True,
                boxCapAtMs=readings.get('jobCapAtMs') if group == 'job' else None)


def facts_for(readings, group, job=None):
    """Leave out the caller's own job before pricing the pieces and their folder shares."""
    facts = group_facts(readings, group)
    if own_piece(readings, group, job) is not None:
        facts['pieces'] = [p for p in facts['pieces'] if not (isinstance(p, dict) and p.get('scope') == job)]
    return facts


MB_KIND = 'MB alone'            # no ticket or scope can have this kind (KIND_RE): only the ask itself


def _mb_rule(rule, need_mb, cpu_cores):
    """A view of `rule` for an ask of MB alone: a job that costs exactly need_mb, with the cores of a job of unknown
    kind. A kind of its own, so no live piece's cost changes and no start cost raises a small ask. Without the job
    floor: that lets ONE job past the elevated level, the margin, the reservations and the agents' usual use because
    it then counts as the running job, and what asks with MB alone (an agent start, a plain command) never counts as
    one, so every asker would get it. The cores are at most the machine's job share, so few cores alone never refuse it."""
    cores = rule['kinds'][rule['unknownKinds']['job']]['startCentiCores']
    if cr.is_num(cpu_cores):
        cores = min(cores, math.floor(math.floor(cpu_cores * 100) * rule['jobCoresPercent'] / 100))
    spec = {'group': 'job', 'startMb': need_mb, 'startCentiCores': cores}
    return dict(rule, kinds=dict(rule['kinds'], **{MB_KIND: spec}), floors=dict(rule['floors'], job=0))


def agent_learned(rule, learned):
    """The learned costs of the agent kinds (#882 D5): every live agent piece owes its own kind's learned cost, whatever
    is asked (kind_learned narrows `learned` to the ask's kind, which would cost a live light agent a writer's start
    cost when a writer is asked, and the reverse)."""
    if not isinstance(learned, dict):
        return {}
    return {k: v for k, v in learned.items()
            if isinstance(v, dict) and rule['kinds'].get(k, {}).get('group') == 'agent'}


def own_agent_cost(rule, learned, kind, project):
    """What one agent of `kind` in `project` costs: its project's own learned cost (project_costs), else the
    machine-wide learned one; None when the kind has no learned cost."""
    own = learned.get(kind) if isinstance(learned, dict) else None
    if not isinstance(own, dict):
        return None
    projects = own.get('projects')
    mb = projects.get(project) if isinstance(projects, dict) and _is_project(project) else None
    return cr.cost_of(rule, kind, {kind: {'mb': mb} if cr.is_num(mb) else own}, None)['mb']


def per_project(rule, facts, learned):
    """(facts, agent learned costs, on) for the rule (#882). on: some project has a learned cost of its own; then
    every live agent piece of a learned kind declares what it costs (own_agent_cost: its project's, else the
    machine-wide one) and the agent kinds' learned costs are their lowest, so that declared cost stands (a declared
    size is a floor of the cost): each agent owes, and its growth share is, what agents of its own project grow to.
    Off: the facts and agent_learned as they are."""
    agent = agent_learned(rule, learned)
    listed = isinstance(facts.get('pieces'), list)
    untagged = listed and any(isinstance(p, dict) and cr.is_num(p.get('untaggedMb')) for p in facts['pieces'])
    if not ((any(isinstance(v, dict) and v.get('projects') for v in agent.values()) or untagged) and listed):
        return facts, agent, False
    pieces = []
    for p in facts['pieces']:
        if isinstance(p, dict) and isinstance(p.get('kind'), str) and p.get('unlearned') is not True:
            k = cr.capacity_kind(rule, p['kind'])
            if k in agent:
                # #1816: an untagged agent whose project's untagged agents have learned costs what they use
                own = p['untaggedMb'] if cr.is_num(p.get('untaggedMb')) else None
                p = dict(p, declaredMb=own if own is not None else own_agent_cost(rule, learned, k, p.get('project')))
        pieces.append(p)
    return dict(facts, pieces=pieces), {k: {'mb': 1} for k in agent}, True


# the rule's reasons an ask inside its own job's held room may pass: memory alone, never a count or the cores (#1694)
OWN_ROOM_REASONS = ('fits', 'floor', 'budget')


def own_job_room(facts, d, held_mb):
    """#1683: the room a caller's own heavy job still holds that is its own whatever the other pieces owe (held_mb:
    its cost less its use), as far as the machine really has it above the margin and the reservations' holds; None
    when either is not known. heavy admitted the job with that room and its command could use it without asking, so
    the others' debts overdrawing the free budget (agents a floor let in, say) never take it from an ask made inside
    the job: refused, the job would wait for its own room while its unused debt refuses everyone else."""
    if held_mb is None or d['marginMb'] is None or d['reservedMb'] is None or facts.get('availableMb') is None:
        return None
    return max(0, min(held_mb, math.floor(facts['availableMb']) - d['marginMb'] - d['reservedMb']))


READ_ONLY_FLOOR_MB = 1024
LIGHT_KIND = 'agent-light'


def read_only_gate(facts, d):
    """#2523: the same read-only gate as T3's slotObserve.ts readOnlyGate: an agent-light ask refused
    only for level elevated starts while available memory and free swap are both at READ_ONLY_FLOOR_MB
    and its cost fits the rule's budget (freeMb). Writers, unknown kinds, severe, unreadable readings,
    a ceiling and no swap keep the rule's answer."""
    if d['admit'] or d['kind'] != LIGHT_KIND or d['reason'] != 'elevated':
        return d
    free_mb, margin_mb, owed_mb, reserved_mb = d['freeMb'], d['marginMb'], d['owedMb'], d['reservedMb']
    if any(v is None for v in (free_mb, margin_mb, owed_mb, reserved_mb)):
        return d
    swap = facts.get('swap')
    swap_free_mb = (
        math.floor(swap['freeMb'])
        if isinstance(swap, dict)
        and cr.is_num(swap.get('freeMb'))
        and cr.is_num(swap.get('totalMb'))
        and swap['freeMb'] <= swap['totalMb']
        else 0
    )
    available_mb = free_mb + margin_mb + owed_mb + reserved_mb
    if swap_free_mb < READ_ONLY_FLOOR_MB or available_mb < READ_ONLY_FLOOR_MB:
        return d
    return dict(d, admit=True, reason='read-only') if d['costMb'] <= free_mb else dict(d, reason='budget')


def pending_pieces(rule, learned, pending, project):
    """#2523: a caller's pending starts ((raw kind, count) pairs) as unmeasured pieces of the rule
    (demandMb None) so group_live, ceilings, floors, job cores and agentGrowth see them, each priced at
    its own kind's price (an agent's: its project's learned cost, else the machine-wide one, else its
    start cost; any other kind's: its learned peak, else its start cost). Returns (pieces, total_mb)."""
    pieces, total = [], 0
    for raw, count in pending:
        rk = ask_kind(rule, raw)
        spec = rule['kinds'][rk]
        mb = own_agent_cost(rule, learned, rk, project) if spec['group'] == 'agent' else None
        if mb is None:
            mb = cr.cost_of(rule, rk, kind_learned(rule, learned, raw, rk), None)['mb']
        total += count * mb
        piece = {'kind': rk, 'demandMb': None, 'starting': True}
        piece['declaredMb'] = max(0, mb - spec['startMb']) if spec.get('plusDeclared') else mb
        pieces.extend([piece] * count)
    return pieces, total


def _is_cost_learned(rule, learned, kind, raw_kind, ask_rk, group, step_cost, project=None):
    """#2523: whether this ask's kind price was learned from enough finished runs (not a cold start)."""
    if not kind:
        return False
    if group == 'agent':
        own = learned.get(ask_rk) if isinstance(learned, dict) else None
        if not isinstance(own, dict):
            return False
        projects = own.get('projects')
        if isinstance(projects, dict) and _is_project(project) and cr.is_num(projects.get(project)):
            return True
        if isinstance(own.get('learned'), bool):
            return own['learned']
        # Cache from an older kit without 'learned': learned only if it moved off startMb.
        return cr.is_num(own.get('mb')) and own['mb'] != rule['kinds'][ask_rk]['startMb']
    if raw_kind and isinstance(step_cost, dict) and set(step_cost) == {ask_rk} == {ticket_kind(rule, raw_kind)}:
        return True
    if rule['kinds'][ask_rk].get('plusDeclared'):
        return False
    own = (learned.get(raw_kind) or learned.get(ask_rk)) if isinstance(learned, dict) else None
    if not isinstance(own, dict):
        return False
    if isinstance(own.get('learned'), bool):
        return own['learned']
    return cr.is_num(own.get('mb')) and own['mb'] != rule['kinds'][ask_rk]['startMb']


def without_owes(readings):
    """The readings with no running job's owesMb (#2850): every job owes its whole debt, as before mode real."""
    pieces = readings['facts'].get('pieces')
    if not isinstance(pieces, list) or not any(isinstance(p, dict) and 'owesMb' in p for p in pieces):
        return readings
    pieces = [{k: v for k, v in p.items() if k != 'owesMb'} if isinstance(p, dict) else p for p in pieces]
    return dict(readings, facts=dict(readings['facts'], pieces=pieces))


def owed_parts(rule, pieces, charges):
    """#3427: what `owedMb` is made of, from the charges the decision used: the agents' (with how many are new, and how
    much those not read yet hold) and each job's, the largest first."""
    agents, new, unread, jobs = 0, 0, 0, []
    for p, mb in zip(pieces, charges):
        kind = cr.capacity_kind(rule, p.get('kind'))
        read = cr.is_num(p.get('demandMb'))
        if rule['kinds'][kind]['group'] == 'agent':
            agents += mb
            new += p.get('starting') is True
            unread += 0 if read else mb
        else:
            jobs.append({'kind': kind, 'mb': mb, 'useMb': math.floor(p['demandMb']) if read else None})
    return {'agentsMb': agents, 'newAgents': new, 'unreadAgentsMb': unread, 'jobsMb': sum(j['mb'] for j in jobs),
            'jobs': sorted(jobs, key=lambda j: -j['mb'])[:OWED_JOBS]}


def answer(rule, readings, kind=None, need_mb=None, cwds=(), job=None, project=None, step_cost=None, pending=(),
           mode='reserve', points=None, starts=None, shadow=None):
    """(exit code, the free/v1 object) for one caller. job: the scope of the caller's own heavy job (own_job);
    project: the project of the agent the caller runs in (own_agent_project), whose cost a new agent is charged.
    step_cost: the learned cost map of the asked job's step (step_learned, `--step`), which replaces its kind's.
    pending: (raw kind, count) of the caller's starts that run nowhere yet (`--pending`): added to the ask's cost.
    mode: heavy.capacity.mode; points: the measured growth of all agents together (agent_growth), None without any:
    then every mode answers as "reserve" (#2850); starts: the same by how many of them started. shadow: the starts it holds ([{kind, mb}], Shadow.held), None:
    no start's ask, so only one answer."""
    if mode == 'real' and points:
        rule = dict(rule, agentGrowth=points, startGrowth=starts)
    given = readings                # #2850: with each running job's owesMb, which only mode real decides by
    if mode != 'real':
        readings = without_owes(readings)
    now_ms, learned, carry = readings['atMs'], readings['learned'], readings['carry'] or {}
    raw_kind = kind
    kind = ask_kind(rule, raw_kind) if raw_kind else (rule['unknownKinds']['job'] if need_mb is None else None)
    group = rule['kinds'][kind]['group'] if kind else 'job'
    ask_rk = kind or rule['unknownKinds']['job']
    ask = {'kind': ask_rk}
    if need_mb is not None:
        ask['declaredMb'] = need_mb
    facts_group, agent_costs, by_project = per_project(rule, facts_for(readings, group, job), learned)
    ask_learned = kind_learned(rule, learned, raw_kind or ask_rk, ask_rk)
    if raw_kind and isinstance(step_cost, dict) and set(step_cost) == {ask_rk} == {ticket_kind(rule, raw_kind)}:
        ask_learned = step_cost             # a job kind's step that has learned: its own peak, not the kind's (#2650)
    eval_rule = rule
    if (ask_rk in ask_learned and not rule['kinds'][ask_rk].get('plusDeclared')
            and any(cr.capacity_kind(rule, p['kind']) == ask_rk for p in facts_group['pieces'])):
        ask['declaredMb'] = cr.cost_of(rule, ask_rk, ask_learned, need_mb)['mb']
        ask_learned = {k: v for k, v in ask_learned.items() if k != ask_rk}
    # Agent kinds are added back even where the branch above cleared the asked kind: that branch keeps a job kind's
    # learned peak off its live pieces, but a live agent owes its kind's learned cost (as in T3's gate), and an agent
    # ask then costs exactly what it costs with no live piece of its kind (its learned cost, below the start cost too)
    if by_project and ask_rk in agent_costs:     # a new agent: its caller's project's cost, else the machine-wide one
        ask['declaredMb'] = cr.cost_of(rule, ask_rk, {ask_rk: {'mb': own_agent_cost(rule, learned, ask_rk, project)}},
                                       need_mb)['mb']
    if not kind:
        eval_rule, ask, ask_learned = _mb_rule(rule, need_mb, facts_group.get('cpuCores')), {'kind': MB_KIND}, {}
    extra_pieces, extra_mb = pending_pieces(rule, learned, pending, project) if kind and pending else ([], 0)
    facts_eval = dict(facts_group, pieces=facts_group['pieces'] + extra_pieces) if extra_pieces else facts_group
    costs = dict(ask_learned, **agent_costs)
    mine = own_piece(readings, group, job)
    folders = readings['reservations']
    report = [dict(r, owedMb=0) for r in folders]

    def reservations_for(pieces, charges, show=False):
        # The same cached processes can owe different amounts for each projection. Credit only the
        # pieces still present, after project prices, pending starts and any pool or cap have applied.
        res = report if show else [dict(r, owedMb=0) for r in folders]
        for piece, charge in zip(pieces, charges):
            for index, share in piece.get('folderShares', {}).items():
                res[int(index)]['owedMb'] += charge * share
        return [r for r in res if not own(r, cwds)]

    parts = {}

    def evaluate(by_rule, facts, source, show=False):
        def holds(pieces, charges):
            if show:
                parts.update(owed_parts(rule, pieces, charges))
            return reservations_for(pieces, charges, show) if folders else facts.get('reservations') or []
        result = read_only_gate(facts, cr.decision(by_rule, facts, ask, costs, carry.get(group), now_ms,
                                                  reservations_for=holds if folders or show else None))
        held = room = None
        if mine is not None:
            # Include just this job again, under the same projection, to find what it still holds.
            pieces = facts['pieces'] + [own_piece(source, group, job)]
            with_it = cr.decision(by_rule, dict(facts, pieces=pieces), ask, agent_costs, carry.get(group), now_ms)
            if with_it['owedMb'] is not None and result['owedMb'] is not None:
                held = with_it['owedMb'] - result['owedMb']
            room = own_job_room(source['facts'], result, held)
        # #1683, #1694: own room can overcome the budget only, never the ceiling or cores.
        within = (room is not None and result['level'] == 'ok' and result['reason'] in OWN_ROOM_REASONS
                  and result['costMb'] <= room)
        return result, held, room, within

    d, held_mb, own_room, within = evaluate(eval_rule, facts_eval, readings, show=True)
    free_mb = d['freeMb']
    if own_room is not None and free_mb is not None:
        free_mb = max(free_mb, own_room)
    basic = readings['tier'] not in GATE_TIERS
    # the rule alone decides: for a kind with its floor (a declared size is already a floor of the cost), for MB alone
    # as for a job of that size without it (_mb_rule)
    roomy = not basic and (within or d['admit'])
    # the CPU brake (#1047; every kind since #882 S7), never past what memory refused
    busy_cpu = cpu_busy(rule, readings.get('cpu'), readings['load1'])
    free = roomy and not busy_cpu
    # Compare one ask on the same facts. The unrelated fill projections, probes and hold run only once.
    blocks = eval_rule.get('growthBlocks') is True
    other, _, _, other_within = evaluate(dict(eval_rule, growthBlocks=not blocks), facts_eval, readings)
    other_free = not basic and not busy_cpu and (other_within or other['admit'])
    points, starts = (None, None) if mode == 'reserve' else (points, starts)
    growth = {'mode': mode, 'mb': points and cr.agent_growth_mb(points, readings['queue']['agents']),
              'byAgents': points, 'byStarting': starts}
    if points and shadow is not None:           # #2850: both rules on this one reading
        # The starts held are not there yet: each owes just its charge, and counts as one more of its group.
        kinds = {f'held-{i}': {k: v for k, v in dict(rule['kinds'][cr.capacity_kind(rule, h['kind'])], startMb=max(
            1, h['mb'])).items() if k != 'plusDeclared'} for i, h in enumerate(shadow)}
        for name, by_rule, source, held in (
                ('reserve', dict(eval_rule, agentGrowth=None), without_owes(given), []),
                ('real', dict(eval_rule, agentGrowth=points, startGrowth=starts,
                              kinds=dict(eval_rule['kinds'], **kinds)),
                 given, [{'kind': k, 'demandMb': None} for k in kinds])):
            facts_by = facts_group if source is readings else per_project(
                rule, facts_for(source, group, job), learned)[0]
            if extra_pieces or held:
                facts_by = dict(facts_by, pieces=facts_by['pieces'] + extra_pieces + held)
            by, _, _, by_within = evaluate(by_rule, facts_by, source)
            growth[name + 'Admit'] = not basic and not busy_cpu and (by_within or by['admit'])
            growth[name + 'OwedMb'] = by['owedMb']
        growth['heldMb'] = sum(h['mb'] for h in shadow)
    fits = {}
    for k, spec in rule['kinds'].items():
        g = spec['group']
        if basic or busy_cpu:
            fits[k] = 0
            continue
        fg, fg_agents, _on = per_project(rule, facts_for(readings, g, job), learned)
        fl = kind_learned(rule, learned, k, k)
        step = {'kind': k, 'count': rule['ceilings'][g]}
        step_rule = rule
        if (k in fl and not spec.get('plusDeclared')
                and any(cr.capacity_kind(rule, p['kind']) == k for p in fg['pieces'])):
            step['declaredMb'] = cr.cost_of(rule, k, fl, None)['mb']
            fl = {}
        if _on and k in fg_agents:
            step['declaredMb'] = own_agent_cost(rule, learned, k, project)
        fits[k] = cr.fill(step_rule, fg, [step], dict(fl, **fg_agents), carry.get(g), now_ms,
                          reservations_for=reservations_for if folders else None)['admitted'][0]
    facts, swap = readings['facts'], readings['facts']['swap']
    swap = swap if isinstance(swap, dict) and swap['totalMb'] > 0 else None
    avail = None if facts['availableMb'] is None else math.floor(facts['availableMb'])
    cost_learned = _is_cost_learned(rule, learned, kind, raw_kind, ask_rk, group, step_cost, project)
    out = {'v': 1, 'free': free, 'at': datetime.datetime.fromtimestamp(now_ms / 1000, datetime.timezone.utc)
           .isoformat(timespec='seconds'), 'kind': kind, 'level': d['level'], 'tier': readings['tier'], 'fits': fits,
           'growth': {'on': blocks, 'otherAdmit': other_free, 'otherOwedMb': other['owedMb']}, 'agentGrowth': growth,
           'memory': {'availableMb': avail,
                      'budgetMb': None if d['marginMb'] is None or avail is None else avail - d['marginMb'],
                      'reservedMb': None if d['owedMb'] is None else d['owedMb'] + d['reservedMb'],
                      'freeMb': free_mb, 'marginMb': d['marginMb'], 'owedMb': d['owedMb'],
                      'owedParts': parts or None,
                      'holdMb': d['reservedMb'], 'costMb': d['costMb'], 'costLearned': cost_learned,
                      'swapFreeMb': math.floor(swap['freeMb']) if swap else 0,
                      'swapUsedPercent': round(100 - 100 * swap['freeMb'] / swap['totalMb'], 1) if swap else None,
                      'pressureFull10': facts['psi']['fullAvg10Pct'] if isinstance(facts['psi'], dict) else None,
                      **({'pendingMb': extra_mb} if pending else {})},
           'queue': readings['queue'], 'cpu': {'cores': facts['cpuCores'], 'load1': readings['load1'],
                                               'pressureSome10': (readings.get('cpu') or {}).get('pressureSome10')},
           'reservations': [{'name': r['name'], 'mb': r['mb'], 'useMb': math.floor(r['useMb']),
                             'owedMb': math.floor(r['owedMb']), 'own': own(r, cwds), 'until': r.get('until')}
                            for r in report],
           'notes': list(readings['notes']), 'accepts': list(ACCEPTS)}
    if mine is not None:
        # always said when the piece was left out, so the object says why it reads more free memory (heldMb None: the
        # rule could not read the machine, so nothing was counted toward the ask either)
        out['ownJob'] = {'scope': job, 'heldMb': held_mb}
        held = 'what it still holds is not known' if held_mb is None else \
            f'it still holds {held_mb} MB, counted toward it'
        out['notes'].insert(0, f'own heavy job {job}: not counted against this ask ({held})')
    if not free and roomy:
        out['reason'] = f'{kind}: {busy_cpu}' if kind else busy_cpu
    elif not free:
        why = 'basic tier' if basic and d['admit'] else d['reason']
        free_text = f'{free_mb} MB free'
        if own_room is not None:                     # inside its own heavy job: the room that job still holds
            free_text += f'; own job holds {own_room} MB'
        held_by = ''
        if d['reason'] == 'budget':                 # #2732: which memory holds it, a cap's or the machine's
            held_by = '; held by ' + (facts.get('heldBy') or "the machine's available memory")
        out['reason'] = f'{kind or f"{need_mb} MB"}: {why}' + \
            f' ({free_text}, {d["costMb"]} MB needed, level ' \
            f'{d["level"]}{", machine-wide numbers: no user manager" if readings["tier"] == "machine" else ""}' \
            f'{held_by})'
    while len(json.dumps(out)) > 4000 and (out['notes'] or out['reservations']):
        (out['notes'] or out['reservations']).pop()
    return (EXIT_FREE if free else EXIT_BUSY), out


ACCEPTS = ('pending',)           # what a caller may pass that an older kit refuses (#2523: --pending)
PENDING_KINDS, PENDING_MAX = 16, 999


def pending_of(text):
    """--pending's `KIND=N,...` as ((kind, N), ...), each kind once, N from 1 to PENDING_MAX; None when malformed."""
    out = []
    for part in text.split(','):
        kind, eq, count = part.partition('=')
        if not (eq and KIND_RE.match(kind) and re.match(r'^[1-9][0-9]{0,2}\Z', count)) or kind in dict(out):
            return None
        out.append((kind, int(count)))
    return tuple(out) if len(out) <= PENDING_KINDS else None


def options(argv):
    opts, rest = {}, list(argv)
    while rest:
        key, eq, value = rest.pop(0).partition('=')
        if key == '--fresh' and not eq and key not in opts:
            opts[key] = True
        elif key in ('--kind', '--mb', '--step', '--pending') and key not in opts and (eq or rest):
            opts[key] = value if eq else rest.pop(0)
        else:
            return None
    if not KIND_RE.match(opts.get('--kind', 'x')) or not re.match(r'^[0-9]{1,7}\Z', opts.get('--mb', '0')):
        return None
    if ('--step' in opts or '--pending' in opts) and '--kind' not in opts:
        return None                         # a step is one of a kind's (its name: heavy_queue.STEP_RE, facts_main)
    if '--pending' in opts:                 # pending starts are added to a kind's ask, never to MB alone
        opts['--pending'] = pending_of(opts['--pending'])
        if opts['--pending'] is None:
            return None
    return opts


def temp_root():
    """$TMPDIR, else /tmp (TMP_DIRS): the first absolute folder this user can write, else None. Never the working
    folder, where tempfile.gettempdir() ends up when none can be written (#945)."""
    for d in (os.environ.get('TMPDIR'),) + TMP_DIRS:
        if d and os.path.isabs(d) and os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK):
            return d
    return None


def cache_name(key):
    """One cache file per version and settings (#945): two callers of one user with other settings, or an old and a
    new kit, that took turns on one file read each other's as unusable and kept each other "elevated" for good."""
    return f'heavy-facts-v{CACHE_VERSION}-{hashlib.sha256(key.encode()).hexdigest()[:16]}.json'


O_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class Folder:
    """A folder held open (#951): every later step in it goes through its handle (dir_fd), never its path again, so
    a folder swapped for another (or for a link) after its check is never followed. path: for notes only."""

    def __init__(self, fd, path):
        self.fd, self.path = fd, path

    def at(self, name):
        return os.path.join(self.path, name)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def open_folder(name, shown, parent=None, make=False, private=True):
    """(Folder, None) or (None, why): the folder `name` (in the open folder fd `parent`, else a path), opened once
    with O_DIRECTORY | O_NOFOLLOW (a link or a file is refused), made with mode 700 when missing (make); private: it
    must be this user's and closed to everyone else (one planted first by another user is refused)."""
    fd = None
    try:
        if make:
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        fd = os.open(name, O_FOLDER, dir_fd=parent)
        st = os.fstat(fd)
    except OSError as e:
        if fd is not None:
            os.close(fd)
        return None, f'{shown} cannot be made or opened as a folder ({e.strerror or e})'
    if private and (st.st_uid != os.getuid() or st.st_mode & 0o077):
        os.close(fd)
        return None, f'{shown} is not a folder only this user can use'
    return Folder(fd, shown), None


def swappable(st, uid):
    """True when someone else could swap what is in a folder with this stat: not root's or this user's, or a group or
    others can write it and it is not sticky (in a sticky one only an entry's owner can rename or remove it)."""
    # bin/heavy and lib/heavy_sweep.py others_can_swap hold the same rule: tests/facts.test.py OneRule checks they agree
    return st.st_uid not in (0, uid) or bool(st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX)


def open_home():
    """(fd of this user's home, its path) or (None, why) (#951 points 2 and 4): $HOME, else the password database's
    home, links resolved once, then opened one part at a time from / with O_NOFOLLOW (a part swapped for a link
    after that is refused). Every folder above it must be root's or this user's and, when others can write it,
    sticky: no one else can swap a part. The home itself must be this user's, closed to writes by others, not /."""
    uid = os.getuid()
    homes = [os.environ.get('HOME') or '']
    try:
        homes.append(pwd.getpwuid(uid).pw_dir)
    except KeyError:
        pass
    whys = []
    for home in dict.fromkeys(h for h in homes if h and os.path.isabs(h)):
        home = os.path.realpath(home)
        parts = [p for p in home.split('/') if p]
        if not parts:
            whys.append('the home is /')
            continue
        fd, at = None, '/'
        try:
            fd = os.open('/', O_FOLDER)
            for part in parts:
                if swappable(os.fstat(fd), uid):
                    raise PermissionError(f'{at} can be changed by others (not sticky)')
                nxt = os.open(part, O_FOLDER, dir_fd=fd)
                os.close(fd)
                fd, at = nxt, os.path.join(at, part)
            st = os.fstat(fd)
            if st.st_uid != uid or st.st_mode & 0o022:
                raise PermissionError(f'{home} is not this user\'s, or others can write it')
            fd, out = None, fd
            return out, home
        except OSError as e:
            whys.append(e.args[0] if isinstance(e.args[0], str) else f'{at}: {e.strerror or e}')
        finally:
            if fd is not None:
                os.close(fd)
    return None, '; '.join(whys) or 'no home folder'


def host_name():
    """This machine's host name, made safe for a folder name."""
    return re.sub(r'[^A-Za-z0-9_.-]', '_', os.uname().nodename)[:64] or 'host'


MACHINE_IDS = (('/etc/machine-id', ''), ('/var/lib/dbus/machine-id', ''), ('/proc/sys/kernel/random/boot_id', 'boot-'))
STALE_BOOT_SECONDS = 86400                      # #998 item 3: a boot folder not written for this long is removed


def machine_tag():
    """This machine for a cache folder in the home, which other machines may share (one cache per machine): the host
    name and (#996 item 3: clones and cloud images keep one host name) the machine id (systemd's, else D-Bus's),
    else `boot-` and the boot id (a new one each boot: drop_stale_boot_folders removes the old ones, #998 item 3);
    none (no machine id, or "uninitialized" on a first boot, and no /proc): the host name alone."""
    for path, mark in MACHINE_IDS:
        try:
            ident = _read(path, 128).strip().lower().replace('-', '')
        except OSError:
            continue
        if re.fullmatch(r'[0-9a-f]{32}', ident):
            return f'{host_name()}-{mark}{ident[:16]}'
    return host_name()


def drop_stale_boot_folders(cache, keep):
    """#998 item 3: remove this kit's boot-id folders of this host name in the open ~/.cache (cache) other than
    `keep` whose files were not written for STALE_BOOT_SECONDS (the newest file's time; an empty folder's own time):
    each boot without a machine id made one, and nothing read them again. Only a folder of plain files is removed;
    anything else (the previous kit's host-only folder, a machine-id folder, another host name's, a link, a folder
    with a folder in it, one that cannot be read) is left as it is. Best effort, never an error: a later call
    finishes what one stopped half-way (the files left keep their old times)."""
    prefix = f'heavy-facts-{host_name()}-boot-'
    try:
        names = [n for n in os.listdir(cache.fd)
                 if n.startswith(prefix) and n != keep and re.fullmatch(r'[0-9a-f]{16}', n[len(prefix):])]
    except OSError:
        return
    limit = time.time() - STALE_BOOT_SECONDS
    for name in names:
        try:
            fd = os.open(name, O_FOLDER, dir_fd=cache.fd)
        except OSError:
            continue                                # a link, a file, gone, closed: not touched
        try:
            st = os.fstat(fd)
            if st.st_uid != os.getuid():
                continue
            files = [(n, os.stat(n, dir_fd=fd, follow_symlinks=False)) for n in os.listdir(fd)]
            if any(not stat.S_ISREG(f.st_mode) for _, f in files):
                continue
            if max([f.st_mtime for _, f in files] or [st.st_mtime]) >= limit:
                continue                            # written lately: a machine with this host name may use it
            for n, _ in files:
                os.unlink(n, dir_fd=fd)
            os.rmdir(name, dir_fd=cache.fd)
        except OSError:
            continue
        finally:
            os.close(fd)


def home_cache():
    """(Folder, None) or (None, why): ~/.cache/heavy-facts-<machine_tag()>, a folder only this user can use in its
    home (open_home), each folder made when missing. ~/.cache must be this user's and closed to writes by others. The
    previous kit's ~/.cache/heavy-facts-<host> is never read (another machine of this home may still run that kit,
    so it is not removed either); this kit's stale boot-id folders are (drop_stale_boot_folders)."""
    home, where = open_home()
    if home is None:
        return None, f'no home for it ({where})'
    try:
        cache, why = open_folder('.cache', os.path.join(where, '.cache'), parent=home, make=True, private=False)
    finally:
        os.close(home)
    if cache is None:
        return None, why
    try:
        st = os.fstat(cache.fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o022:
            return None, f'{cache.path} is not this user\'s, or others can write it'
        name = f'heavy-facts-{machine_tag()}'
        drop_stale_boot_folders(cache, name)
        return open_folder(name, cache.at(name), parent=cache.fd, make=True)
    finally:
        cache.close()


def cache_folder(run):
    """(Folder, a note or None) or (None, why there is none), held open (#951). /run/user/<uid> when it is there;
    else (#844: a user with no user manager and no login session has none) a folder only this user can use in the
    temporary folder, made if missing; one that is a link, another user's or open to others (planted first) or no
    temporary folder at all: a folder only this user can use in its home (home_cache, #951: a name taken by another
    user no longer denies the cache), with a note; neither: no cache, and so no carry."""
    if os.path.isdir(run):
        folder, why = open_folder(run, run)
        if folder:
            return folder, None
        whys = [why]
    else:
        whys = []
    root = TMP_ROOT or temp_root()
    if not root:
        whys.append('no temporary folder this user can write ($TMPDIR, /tmp)')
    else:
        name = f'heavy-facts-{os.getuid()}'
        try:
            parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError as e:
            whys.append(f'{root} cannot be opened ({e.strerror or e})')
        else:
            try:
                folder, why = open_folder(name, os.path.join(root, name), parent=parent, make=True)
            finally:
                os.close(parent)
            if folder:
                return folder, None
            whys.append(why)
    folder, why = home_cache()
    if folder:
        return folder, f'{"; ".join(whys)}: the cache is in {folder.path}'
    return None, f'no cache: {"; ".join(whys + [why])}: every call starts "elevated"'


HOLD_SECONDS = 20                               # #861: a NOT OK holds this long for the same question
HOLD_FILE = 't3-capacity-hold.json'
HOLD_LOCK = 't3-capacity-hold.lock'           # one hold at a time (its read, then its write)
HOLD_LOCK_SECONDS = 2
HOLD_READ_LIMIT = 1 << 18                       # the file with its line of waiters (MAX_WAITING places at most)
# The line of waiters (#861's queue): a hold re-armed by every asker's NOT OK let nobody in while the free memory
# hovered at the need, as many askers read every dip (the workspace host 11-28: 10-20+ min NOT OK with ~7 GB available).
TURN_SECONDS = HOLD_SECONDS                     # a held question lets one waiter in at most this often
TURN_QUIET_SECONDS = CACHE_SECONDS              # and never on the reading of a NOT OK or the one next to it
PLACE_SECONDS = 90                              # a waiter that asked this recently is there for its turn
KEEP_SECONDS = 1800                             # a waiter keeps its place this long after its last ask
MAX_WAITING = 64                                # places in all; one more asker waits as before, without a place
BOOT_ID = '/proc/sys/kernel/random/boot_id'     # with CLOCK_BOOTTIME: the hold's clock that never steps (lens 1301)
STEP_MS = 1000                                  # the wall clock stepped (since the hold file was written) by this much
CALLER_RE = re.compile(r'^[\x21-\x7e]{1,200}\Z')


def given_folder(path):
    """(Folder, None) or (None, why): a folder named by the caller ($HEAVY_FACTS_CACHE's, a test's), opened once."""
    try:
        return Folder(os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC), path), None
    except OSError as e:
        return None, f'{path} cannot be opened ({e.strerror or e})'


def state_folder():
    """(the open folder of heavy facts' cache, None) or (None, why there is none): $HEAVY_FACTS_CACHE's folder, else
    cache_folder()'s."""
    if os.environ.get('HEAVY_FACTS_CACHE'):
        return given_folder(os.path.dirname(os.path.abspath(os.environ['HEAVY_FACTS_CACHE'])))
    folder, why = cache_folder(f'{RUN_USER}/{os.getuid()}')
    return (folder, None) if folder else (None, why)


def is_default_folder(folder):
    """Whether an open folder is the one state_folder() uses without $HEAVY_FACTS_CACHE (the live hold file's), by its
    device and inode, so another path to it (a link, $HEAVY_FACTS_CACHE in it) is the same folder."""
    default, _ = cache_folder(f'{RUN_USER}/{os.getuid()}')
    if default is None:
        return False
    try:
        a, b = os.fstat(folder.fd), os.fstat(default.fd)
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    finally:
        default.close()


def boot_clock():
    """(this boot's id, ms on CLOCK_BOOTTIME) or None when either cannot be read. CLOCK_BOOTTIME is one clock for
    every process of the machine; it never steps (nor stops while the machine sleeps) and starts again at each boot,
    which the id tells."""
    try:
        ms = int(time.clock_gettime(time.CLOCK_BOOTTIME) * 1000)
        with open(BOOT_ID, 'rb') as f:
            boot = f.read(64).decode('ascii').strip()
    except (AttributeError, OSError, ValueError):
        return None
    return (boot, ms) if CALLER_RE.match(boot) else None


def _hold_lock(folder):
    """The hold's own lock (#861 round 1: two callers' read-modify-write of the hold file must not lose a NOT OK):
    (fd or None, a note or None). Waits HOLD_LOCK_SECONDS at most, never blocking in flock; without it the hold goes
    on unlocked, with a note (a hold is never a reason not to answer), but gives no turn."""
    path = folder.at(HOLD_LOCK)
    try:
        fd = os.open(HOLD_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder.fd)
    except OSError as e:
        return None, f'the hold lock {path} cannot be opened ({e.strerror}): held without it'
    deadline = time.monotonic() + HOLD_LOCK_SECONDS
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd, None
        except OSError as e:
            if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN) or time.monotonic() >= deadline:
                os.close(fd)
                return None, f'the hold lock {path} stayed taken {HOLD_LOCK_SECONDS:g} s: held without it'
        time.sleep(0.01)


def caller_id():
    """Who asks, for the hold's line of waiters: this process's cgroup, one name for every ask of one agent (its
    t3code-*.scope holds each command it runs) or one service (its unit), so each has one place in the line however
    often it asks. A name longer than CALLER_RE allows is named by its hash. None when it cannot be read: that caller
    has no place in the line and is held as before it."""
    who = test_env('HEAVY_HOLD_CALLER')
    if who is None:
        try:
            text = _read('/proc/self/cgroup', 1 << 12)
        except OSError:
            return None
        who = next((line[3:].strip() for line in text.splitlines() if line.startswith('0::')), None)
    if not who:
        return None
    return who if CALLER_RE.match(who) else 'h:' + hashlib.sha256(who.encode('utf-8', 'replace')).hexdigest()[:32]


def hold(question, verdict, now_ms=None, folder=None, who=None, read_ms=None, boot=None):
    """#861: hysteresis for a capacity check that flips between OK and NOT OK within seconds, so a "check, then
    start" never starts work just before the answer turns NOT OK again. A NOT OK for a question (kind and MB) holds
    HOLD_SECONDS: within that time the same question answers NOT OK, however the machine reads. The time starts at
    each NOT OK read from the machine (a held one does not extend it; read_ms: when the machine was read, so callers
    that read one cached NOT OK start it once, not each from its own now).

    The line of waiters (#861's queue): with many callers asking, one of them read nearly every dip, so a question
    whose free memory hovered at its need stayed held for good (the workspace host 11-28) and the first to ask after a 20 s
    without one won, not the one waiting longest. So each caller that is held or told NOT OK keeps a place in the
    question's line (who: caller_id(); kept KEEP_SECONDS after its last ask, so one that asks every few minutes
    keeps it). A held question still lets one waiter in, at most once per TURN_SECONDS: the first in line of those
    that asked in the last PLACE_SECONDS (an absent one blocks nobody), once it has waited HOLD_SECONDS itself, on a
    reading that is free now and at least TURN_QUIET_SECONDS after the last NOT OK (never the dip's own reading or
    the one beside it: both the ask and, when read_ms is known, the reading come that long after it, as a cached
    reading can be older than the ask). The turn is written before it is given: one that cannot be written is not
    given, and none is given without the hold lock (two callers could both take one). A caller
    without a place (who None, or a line full at MAX_WAITING) is held as before. A question not held is OK for
    everyone, as before.

    (verdict, why it was held or None, a note or None). One caller at a time (the hold lock), so two NOT OKs at once
    are both kept. A hold file that cannot be read (broken, an older format, another owner's, a link, open to
    others) holds the question asked HOLD_SECONDS from when that file last changed (its ctime, which no caller can
    set), gives no turn, and is written again; so a broken file in a folder that cannot be written holds for
    HOLD_SECONDS, never for good. One that cannot even be looked at is ignored, with a note. A time in the future (a
    clock that went back) holds and starts again (a place's times and a turn's start again too); one that cannot
    start again (its folder cannot be written) does not hold, with a note, so no hold lasts past HOLD_SECONDS
    (#981); another question's future time starts again now too (lens 1301: it was dropped). No folder to keep it
    in: no hold, with a note (as before #861).

    The clock: the wall clock (now_ms), and the boot clock beside it (boot: boot_clock()), kept in the file with the
    wall time of its write. A wall clock that stepped since then (seen: 7.5 s back under load) moves every time in
    the file by that step, so each keeps its real age: a step back no longer restarts a hold, a step forward no
    longer ends one early. A file without it (an older kit's, a test's), of another boot or with no boot clock here:
    the wall clock alone, as before. Given now_ms and no boot: that clock alone (tests)."""
    folder, why = state_folder() if folder is None else given_folder(folder)
    if folder is None:
        return verdict, None, f'no hold of a NOT OK ({why})'
    clock_note = None
    try:                                        # the folder is opened once: the lock and the file are in the same one
        if now_ms is None:                      # tests: HEAVY_HOLD_NOW_MS fixes the hold's clock (#848: a slow CLI
            fixed = test_env('HEAVY_HOLD_NOW_MS')   # call on a busy machine let a real-clock hold run out by itself)
            if fixed and fixed.isdecimal() and is_default_folder(folder):
                # lens 1301: never in the live hold file, where a far clock skipped its own hold and dropped every
                # other caller's NOT OK, place in line and turn; a test's own folder only
                clock_note = 'HEAVY_HOLD_NOW_MS is ignored for the live hold file: the real clock'
            elif fixed and fixed.isdecimal():
                now_ms = int(fixed)
        if now_ms is None:
            boot = boot_clock()
            now_ms = int(time.time() * 1000)
        lock, lock_note = _hold_lock(folder)
        try:
            verdict, why, note = _hold(question, verdict, now_ms, folder, who, read_ms, lock is not None, boot)
        finally:
            if lock is not None:
                os.close(lock)
    finally:
        folder.close()
    return verdict, why, '; '.join(n for n in (clock_note, lock_note, note) if n) or None


def _ints(d):
    return isinstance(d, dict) and all(type(v) is int for v in d.values())


def _hold_state(data):
    """The hold file's state (busy, turns, waiting), or ValueError. turns and waiting are new (an older kit's file
    has neither, and an older kit reads this one's busy and leaves the rest: its line starts again)."""
    if not (isinstance(data, dict) and data.get('v') == 1 and _ints(data.get('busy'))
            and _ints(data.get('turns', {})) and isinstance(data.get('waiting', {}), dict)):
        raise ValueError('not a hold file of this version')
    waiting = data.get('waiting', {})
    for places in waiting.values():
        if not (isinstance(places, dict) and all(
                isinstance(w, str) and CALLER_RE.match(w) and isinstance(p, list) and len(p) == 2
                and all(type(t) is int for t in p) for w, p in places.items())):
            raise ValueError('not a hold file of this version')
    if sum(map(len, waiting.values())) > MAX_WAITING:
        raise ValueError('more places than a line has')
    return data['busy'], data.get('turns', {}), waiting


def _clock(data):
    """The hold file's boot clock ({boot, wallMs, bootMs}), or None (none, or not one: the wall clock alone)."""
    c = data.get('clock')
    ok = isinstance(c, dict) and set(c) == {'boot', 'wallMs', 'bootMs'} and isinstance(c['boot'], str) \
        and CALLER_RE.match(c['boot']) and type(c['wallMs']) is int and type(c['bootMs']) is int
    return c if ok else None


def _hold(question, verdict, now_ms, folder, who=None, read_ms=None, locked=True, boot=None):
    busy, turns, waiting, broken, notes, path = {}, {}, {}, None, [], folder.at(HOLD_FILE)
    clock = None
    try:
        fd = os.open(HOLD_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=folder.fd)
        try:
            st = os.fstat(fd)
            if st.st_uid != os.getuid() or st.st_mode & 0o077 or not stat.S_ISREG(st.st_mode):
                raise ValueError('not a private file of this user')
            data = cr.loads(os.read(fd, HOLD_READ_LIMIT).decode('utf-8'))
        finally:
            os.close(fd)
        busy, turns, waiting = _hold_state(data)
        clock = _clock(data)
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        try:
            # when it last changed: what it may still hold from
            broken = int(os.lstat(HOLD_FILE, dir_fd=folder.fd).st_ctime * 1000)
        except OSError as e:
            notes.append(f'the hold file {path} cannot be read or looked at ({e.strerror}): ignored')
        else:
            busy = {question: broken}
    before = {'busy': dict(busy), 'turns': dict(turns), 'waiting': {q: dict(p) for q, p in waiting.items()}}
    # the wall clock's step since the file was written (on this boot): every time in it moves by the same step
    step = (now_ms - clock['wallMs']) - (boot[1] - clock['bootMs']) if boot and clock and clock['boot'] == boot[0] \
        else 0
    if abs(step) >= STEP_MS:
        busy = {q: v + step for q, v in busy.items()}
        turns = {q: v + step for q, v in turns.items()}
        waiting = {q: {w: [s + step, t + step] for w, (s, t) in p.items()} for q, p in waiting.items()}
    at = busy.get(question)
    future = at is not None and at > now_ms
    held = verdict == 'free' and at is not None and (future or now_ms - at < HOLD_SECONDS * 1000)
    # the line: a time in the future (the clock went back) starts again now; a place not asked for in KEEP_SECONDS goes
    line = {q: {w: [min(s, now_ms), min(t, now_ms)] for w, (s, t) in p.items() if now_ms - t < KEEP_SECONDS * 1000}
            for q, p in waiting.items()}
    line = {q: p for q, p in line.items() if p}
    turns = {q: min(t, now_ms) for q, t in turns.items() if now_ms - t < TURN_SECONDS * 1000}
    mine = line.setdefault(question, {})
    if who is not None and (verdict != 'free' or held):     # waiting: keep (or take) a place
        if who in mine or sum(map(len, line.values())) < MAX_WAITING:
            mine[who] = [mine[who][0] if who in mine else now_ms, now_ms]
        else:
            notes.append(f'the line of waiters is full ({MAX_WAITING}): this caller waits without a place')
    elif who is not None and verdict == 'free':
        mine.pop(who, None)                     # told OK: its wait is over (a next one starts at the back)
    why = turn = None
    if held and broken is not None:
        why = f'held: the hold file {path} cannot be read, so a NOT OK of the last {HOLD_SECONDS} s may be in it'
    elif held:
        there = sorted((p[0], w) for w, p in mine.items() if now_ms - p[1] < PLACE_SECONDS * 1000)
        place = next((i for i, (_, w) in enumerate(there, 1) if w == who), None)
        last = turns.get(question)
        # quiet: the free reading itself, not only the ask, comes TURN_QUIET_SECONDS after the last NOT OK (a cached
        # reading can be up to CACHE_SECONDS older than the ask, so one made right beside the dip gives no turn)
        quiet = now_ms - at >= TURN_QUIET_SECONDS * 1000 and (
            read_ms is None or min(read_ms, now_ms) - at >= TURN_QUIET_SECONDS * 1000)
        due = (place == 1 and now_ms - mine[who][0] >= HOLD_SECONDS * 1000 and not future and quiet
               and (last is None or now_ms - last >= TURN_SECONDS * 1000))
        if due and not locked:
            # without the lock another caller may read the same turns and take a turn too: none now (it asks again)
            why = (f'held: NOT OK {max(0, now_ms - at) // 1000} s ago for this question, and this caller\'s turn '
                   'needs the hold lock, which it did not get (ask again)')
        elif due:
            turn = (now_ms - mine.pop(who)[0], len(there))
            turns[question] = now_ms
        else:
            why = (f'held: NOT OK {max(0, now_ms - at) // 1000} s ago for this question; OK needs {HOLD_SECONDS} s '
                   f'without one, or this caller\'s turn ('
                   + (f'place {place} of {len(there)} in line, waited {(now_ms - mine[who][0]) // 1000} s; one turn '
                      f'per {TURN_SECONDS} s' if place else 'no place in line')
                   + ') (a check that flips must not let work start just before it turns NOT OK)')
    if verdict != 'free' or future:             # a NOT OK read (or a future state): start again
        stamp = now_ms if read_ms is None or future else max(min(read_ms, now_ms), now_ms - CACHE_SECONDS * 1000)
        busy[question] = stamp if at is None or future else max(at, stamp)
    # another question's time in the future (a step back with no boot clock to go by) starts again now, like the
    # asked one's: dropped, it let that question in at once (lens 1301)
    keep = {k: min(v, now_ms) for k, v in busy.items() if now_ms - v < HOLD_SECONDS * 1000}
    line = {q: p for q, p in line.items() if p}
    after = {'busy': keep, 'turns': turns, 'waiting': line}
    if after != before or broken is not None or future:     # a future one starts again on disk
        state = {'v': 1, 'busy': keep}
        state.update({k: after[k] for k in ('turns', 'waiting') if after[k]})
        if boot:
            state['clock'] = {'boot': boot[0], 'wallMs': now_ms, 'bootMs': boot[1]}
        try:
            write_cache(folder, HOLD_FILE, state)   # whole or not at all; old temporary files go too
        except OSError as e:
            notes.append(f'the hold of a NOT OK was not written ({e.strerror or e})')
            if future and verdict == 'free':
                # #981: a future time that cannot start again would hold until the clock comes back (an hour back:
                # an hour held); with nothing written it cannot be bounded to HOLD_SECONDS, so it does not hold
                why = None
                notes.append('a NOT OK in the future (the clock went back) cannot start again here: not held')
            if turn:
                # a turn not written would let the next one in at once: not given
                why, turn = f'held: NOT OK {max(0, now_ms - at) // 1000} s ago for this question, and this ' \
                    'caller\'s turn could not be written', None
    if turn:
        notes.append(f'held, but this caller\'s turn: it waited {turn[0] // 1000} s, first of {turn[1]} in line '
                     f'(the next turn for this question in {TURN_SECONDS} s at the earliest)')
    return ('busy' if why else verdict), why, '; '.join(notes) or None


def reserve_dir():
    """This user's reservations folder: $T3_CAPACITY_RESERVE_DIR, else ~/.config/t3-capacity/reserve.d."""
    return os.environ.get('T3_CAPACITY_RESERVE_DIR') or os.path.join(os.path.expanduser('~'), '.config', 't3-capacity',
                                                                     'reserve.d')


def reservation_listing(now=None):
    """`t3-capacity --reservations`: every line of this user's reserve.d as reservation_files reads it, one entry
    each (state active, expired, ignored or unreadable; MB or kind, folder, until (its end as written), endsFrom
    (until, ttl or default), folderMissing, fileTimeFuture). Reads only; for the gardener's daily reminder."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    folder, listing = reserve_dir(), []
    _res, notes, _blind = reservation_files(folder, now, size=lambda kind: None, listing=listing)
    return {'v': 1, 'dir': folder, 'at': now.isoformat(timespec='seconds'), 'defaultDays': RESERVE_DEFAULT_DAYS,
            'entries': listing, 'notes': notes}


def facts_main(argv, slice_name, queue_root, hq, now=None):
    """The `heavy facts` verb. slice_name, queue_root: heavy's settings; hq: lib/heavy_queue.py (learned costs)."""
    if argv in (['--help'], ['-h']):            # also the installer's self-test: the rule must load from this copy
        try:
            cr.shipped_rule()
        except (OSError, ValueError) as e:
            print(f'heavy facts: the capacity rule cannot be read: {e}', file=sys.stderr)
            return 1
        print('usage: heavy facts [--kind KIND [--step KEY] [--pending KIND=N,...]] [--mb MB] [--fresh]\n  one free/v1 '
              'object: may one more piece of work start? exit 0 free, 75 busy, other not available')
        return 0
    opts = options(argv)
    if opts is not None and '--step' in opts and not hq.STEP_RE.match(opts['--step']):
        opts = None
    if opts is None:
        print('usage: heavy facts [--kind KIND [--step KEY] [--pending KIND=N,...]] [--mb MB] [--fresh]',
              file=sys.stderr)
        return 2
    try:
        rule = cr.shipped_rule()
        run = f'{RUN_USER}/{os.getuid()}'
        state_dir = hq.Box(slice_name, '', None).state_dir

        def learned(notes):
            kinds, _steps, _ = hq.load_peaks(state_dir, out=notes.append)
            out, top = {}, rule['learnedBounds']['maxPercent']
            limit = getattr(hq, 'MAX_PEAK_MB', 1 << 30)
            has_runs = lambda runs: any(type(r) is int and 0 < r <= limit for r in (runs or ()))
            for k, spec in rule['kinds'].items():
                if spec['group'] == 'job' and not spec.get('plusDeclared'):
                    q = k[4:] if k.startswith('job-') else k
                    runs = kinds.get(q, [])
                    out[k] = {'mb': _learned_mb(hq, runs, spec['startMb'], top, booking), 'learned': has_runs(runs)}
            for q, runs in kinds.items():
                if '.' not in q or not runs or q in out:
                    continue
                rk = ticket_kind(rule, q)
                spec = rule['kinds'][rk]
                if not spec.get('plusDeclared'):
                    out[q] = {'mb': _learned_mb(hq, runs, spec['startMb'], top, booking), 'learned': has_runs(runs)}
            return out
        def step_cost_map(notes):
            return step_costs(hq, rule, hq.read_steps(state_dir, out=notes.append), booking)
        where = {'slice': slice_name, 'learned': learned, 'stepCosts': step_cost_map,
                 'agentRuns': os.path.join(state_dir, AGENT_RUNS_FILE), 'stateDir': state_dir,
                 'jobOwes': getattr(hq, 'job_owes', None),
                 'queueDir': os.path.join(queue_root or run + '/heavy-queue', slice_name),
                 'reserveDir': reserve_dir()}
        if hasattr(hq, 'container_cgroups'):    # #2698: what each job's labelled containers hold counts as its use
            where['containers'] = lambda scope, own: hq.container_cgroups(where['queueDir'], scope, own)
        if hasattr(hq, 'hold_note'):
            where['holdNote'] = hq.hold_note
        # the machine file: under HEAVY_FACTS_ROOT too (tests: a fake machine, which also fakes all of /proc and /sys)
        mf = hq.machine_file
        settings = capacity_settings(mf, hq.SECTION, ROOT + mf.default_path() if ROOT else None,
                                     os.getuid() if ROOT else 0)
        where['holds'], where['reserveDirs'] = settings['holds'], settings['reserveDirs']
        booking = settings['booking']       # learned() and step_cost_map() run later, in read_machine
        rule = dict(rule, ceilings=dict(rule['ceilings'], **settings['ceilings']),
                    growthBlocks=settings['growthBlocks'])
        where['user'] = user_name()
        where['key'] = '\n'.join((slice_name, where['queueDir'], where['reserveDir'], where['user'],
                                  json.dumps(where['holds'], sort_keys=True),
                                  json.dumps(where['reserveDirs'], sort_keys=True)))
        given = os.environ.get('HEAVY_FACTS_CACHE')
        if given:
            name = os.path.basename(given)
            folder, why = given_folder(os.path.dirname(os.path.abspath(given)))
        else:
            name = cache_name(where['key'])
            folder, why = cache_folder(run)
        try:
            now = now or datetime.datetime.now(datetime.timezone.utc)
            now_ms = int(now.timestamp() * 1000)
            # Without a cache folder nothing carries the pressure level from one call to the next: start every call
            # "elevated" (the rule's floors only) so the level never drops straight to ok past the hold-down.
            readings, carry = read_cache(folder, name, now_ms, where['key']) if folder else (None, no_carry())
            # a reading from before the caller's own job was admitted counts that job nowhere: read again
            job = own_job(slice_name)
            before_job = readings is not None and job is not None and own_piece(readings, 'job', job) is None
            if readings is None or before_job or opts.get('--fresh'):
                readings = read_machine(rule, where, carry, now)
                if why:
                    readings['notes'].append(why)
                if folder:
                    try:
                        write_cache(folder, name, readings)
                    except OSError as e:
                        readings['notes'].append(f'cache not written ({e.strerror or e})')
        finally:
            if folder:
                folder.close()
        # #951: the caps the caller's work starts under, per call (callers in other cgroups share the cache, which
        # keeps the machine's readings and pressure carry: a key per cap would start each new one "elevated")
        caps = own_caps(os.getuid())
        if caps:
            readings = dict(readings, facts=dict(readings['facts']), notes=list(readings['notes']))
            readings['notes'] += apply_caps(readings['facts'], caps)
        points = starts = None
        if settings['mode'] != 'reserve':       # #2850: per call, so the setting counts at once, both ways
            # A nonempty curve keeps the shared rule even with no history. Only already measured
            # agents owe zero. Unread starts, job debts, the margin and pressure checks still count.
            if settings['zeroAgentGrowth']:
                points = [{'agents': 1, 'mb': 0}]
            else:
                points, starts, seen_s = agent_growth(hq, rule, state_dir, now.timestamp())
                if points is None:
                    readings = dict(readings, notes=list(readings['notes']) + [
                        f'capacity mode {settings["mode"]}: {seen_s // 3600} h of agent growth seen, less than a day (or '
                        'none that grew): agents hold room one by one, as in mode reserve'])
        step_cost = None
        if '--step' in opts:        # #2650: the asked job's step, read now (its own charge is never a cached one)
            step_notes = []
            step_cost = step_learned(rule, step_cost_map(step_notes), opts['--kind'], opts['--step'])
            if step_notes:
                readings = dict(readings, notes=list(readings['notes']) + step_notes)
        asked = (opts.get('--kind'), int(opts['--mb']) if '--mb' in opts else None, (os.getcwd(),), job,
                 own_agent_project(), step_cost, opts.get('--pending', ()), settings['mode'], points, starts)
        box = os.environ.get(BOX_ENV)           # #1711: per call too, like the caps (the cache is the machine's); set

        def answered(shadow=None):
            return answer(rule, readings, *asked, shadow=shadow) if box is None else \
                answer_in_box(rule, readings, box, *asked, shadow=shadow)       # but empty is no slice's name: busy
        if points and '--mb' in opts:           # a start's ask: without a size T3 only reads what a kind costs
            kind = opts.get('--kind')
            rule_kind = ask_kind(rule, kind) if kind else rule['unknownKinds']['job']
            with Shadow(state_dir, asker(kind, opts['--mb']), now.timestamp()) as shadow:
                code, out = answered(shadow and (shadow.held() if settings['mode'] == 'shadow' else []))
                if shadow:
                    shadow.keep(out, kind, rule_kind, out['memory']['costMb'],
                                rule['pressure']['severe']['availableBelowMarginPercent'],
                                lambda: usual_seconds(hq, rule, state_dir, kind, rule_kind))
        else:
            code, out = answered()
    except Exception as e:      # a reading this code did not expect: no answer, never "free"
        print(f'heavy: facts: {e.__class__.__name__}: {e}', file=sys.stderr)
        return EXIT_ERROR
    print(json.dumps(out, separators=(',', ':')))
    return code


def ask(heavy, kind=None, mb=None, timeout=ANSWER_SECONDS, fresh=False, step=None, job=None):
    """For the callers (t3-capacity, agent-slots, heavy's own start, #866): run `heavy facts`, at most `timeout`
    seconds, and judge the answer with free/v1's one reader. (verdict 'free', 'busy' or 'unavailable', reason, the
    object or None). fresh: read the machine now, not the 5 s cache (heavy's start: a job admitted a second ago must
    count). step: the asked job's step (#2650; with kind only): one that has learned is charged its own peak. job:
    the asking heavy's job_id() (#2850)."""
    fc = load('free_contract', 'common/free_contract.py')
    argv = [heavy, 'facts'] + (['--kind', kind] if kind else []) + (['--step', step] if kind and step else []) + \
        (['--mb', str(mb)] if mb is not None else []) + (['--fresh'] if fresh else [])
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True, env=dict(os.environ, **{FOR_ENV: job},
                                 HEAVY_MEASUREMENT_CALL='%s:%d' % measurement_call
                                 if measurement_call and measurement_call[0] else '')
                             if job else None)
    except OSError as e:
        return 'unavailable', f'heavy facts cannot run ({e.strerror})', None
    try:
        out, err = p.communicate(timeout=timeout)
        code = p.returncode
    except subprocess.TimeoutExpired:
        out, err, code = b'', b'', None
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)        # nothing it started outlives the answer
        except OSError:
            pass
    if code is None:
        p.communicate()
        return 'unavailable', f'heavy facts gave no answer within {timeout:g} s', None
    verdict, why, obj = fc.judge(code, out, datetime.datetime.now(datetime.timezone.utc))
    if verdict == 'unavailable':
        last = err.decode('utf-8', 'replace').strip().splitlines()[-1:]
        why = f'heavy facts: {why}' + (f' ({last[0][:200]})' if last else '')
    return verdict, why, obj


def question(kind, mb, own=(), own_job=None, box=None):
    """The hold's key for one question: the same kind and MB is the same question for every caller that reads the
    same numbers. own: the reservations the caller works in (they do not hold it back, so it reads more free memory
    than a caller outside them): a NOT OK read outside them does not hold it. own_job: the scope of the heavy job
    it asks from inside (the answer's ownJob), for the same reason. box: the slice it names in $T3_CAPACITY_BOX
    (#1711: a full slice holds its own callers only)."""
    own = sorted({o for o in own if isinstance(o, str)})
    return f'{kind or ""}:{"" if mb is None else mb}' + (f':own={",".join(own)}' if own else '') + \
        (f':job={own_job}' if isinstance(own_job, str) and own_job else '') + ('' if box is None else f':box={box[:200]}')


def read_at(d):
    """When the answer's machine reading was made (its "at", whole seconds), in ms, or None."""
    try:
        return int(datetime.datetime.fromisoformat(d['at']).timestamp() * 1000)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def job_id():
    """This heavy's name for FOR_ENV: one process, one job."""
    return f'job:{os.getpid()}-{_start_tick(os.getpid()) or 0}'


def checked(heavy, kind=None, mb=None, fresh=False, timeout=ANSWER_SECONDS, step=None, job=None):
    """The one capacity check of t3-capacity and of heavy's own start (#866): ask(), then hold() for the same
    question, so a NOT OK holds HOLD_SECONDS for each of them alike (#861), and each waits in the same line for its
    turn (this process's caller_id()). (verdict, why, the object or None); a note of the hold goes into the object's
    notes."""
    verdict, why, d = ask(heavy, kind, mb, timeout, fresh, step, job)
    d_ok = isinstance(d, dict)
    own = [r.get('name') for r in (d.get('reservations') if d_ok and isinstance(d.get('reservations'), list) else ())
           if isinstance(r, dict) and r.get('own') is True]
    job = d.get('ownJob') if d_ok else None
    job = job.get('scope') if isinstance(job, dict) else None
    verdict, held, note = hold(question(kind, mb, own, job, os.environ.get(BOX_ENV)), verdict, who=caller_id(),
                               read_ms=read_at(d) if d_ok else None)
    if note and d is not None and isinstance(d.get('notes'), list):     # another script's object may have none
        d['notes'].append(note)
    return verdict, held or why, d


def installed_heavy():
    """bin/heavy of the kit installed now (kit_load.installed_kit), read again at each call (#2886): heavy's capacity
    check asks it, so a job that waits while a newer kit is installed asks the kit in use, which knows every key of
    the machine file, keeping its own ticket and place."""
    return os.path.join(kit_load.installed_kit(__file__), 'bin', 'heavy')


def ready(hq, slice_name=None):
    """None when this kit's `heavy facts` can answer at all, else why not: what no wait would fix (the capacity rule
    not shipped with the kit, a machine file whose heavy section is broken, a basic tier machine: #981). heavy asks
    this before it waits for capacity, so a kit or machine that can never answer free refuses at once instead of
    waiting for nothing, without an end. slice_name: heavy's slice, whose folder in this user's manager must be
    listable when it is there (read_machine's other structural cause of the basic tier). A caller outside its cgroup
    namespace (own_caps: OUTSIDE_WHY, #998 item 2) is refused too: its own caps can never be read. The basic tier from
    reservations or sessions that cannot be read is not refused here: a person can fix those while a job waits. A
    $T3_CAPACITY_BOX that names no slice this caller runs in (#1711) is refused: no wait changes it."""
    try:
        cr.shipped_rule()
        mf = hq.machine_file
        capacity_settings(mf, hq.SECTION, ROOT + mf.default_path() if ROOT else None, os.getuid() if ROOT else 0)
    except Exception as e:
        return f'{e.__class__.__name__}: {e}'
    uid = os.getuid()
    host = rd.RealHost(ROOT)
    m = rd.read_machine(host)
    cgroup = m['cgroup']
    tier = machine_tier(host, m, uid)
    if tier == 'basic':
        what = 'vm_stat, the memory pressure level or CPU cores cannot be read' if host.platform == 'darwin' else \
            'no cgroup v2' if cgroup != 'v2' else 'neither a systemd user manager for this user nor user.slice'
        return f'basic tier ({what}): heavy facts is never free on this machine'
    # #998 item 2: a caller outside its cgroup namespace (`0::/..`, the machine tier) is busy for every kind, and
    # no wait changes where it runs
    outside = [c['path'] for c in own_caps(uid) if c['why'] == OUTSIDE_WHY]
    if outside:
        return f'this cgroup ({outside[0]}) {OUTSIDE_WHY}: heavy facts is never free here'
    named = os.environ.get(BOX_ENV)
    why = None if named is None else box_path(named)[1]
    if why:
        return f'${BOX_ENV} {named[:200]}: {why}: heavy facts is never free here'
    if tier == 'full' and slice_name:
        box = f'{manager_path(uid)}/{slice_path(slice_name)}'
        try:
            os.listdir(ROOT + box)
        except FileNotFoundError:
            pass                                    # no heavy job ran yet: its first scope makes it
        except OSError as e:
            return f'basic tier ({box} cannot be listed: {e.strerror}): heavy facts is never free on this machine'
    return None


_LIB = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [_LIB] + [p for p in sys.path if p != _LIB]
if os.path.dirname(getattr(sys.modules.get('kit_load'), '__file__', None) or '') != _LIB:
    sys.modules.pop('kit_load', None)   # another kit copy's (a test's copy, in one process): this kit's own
import kit_load  # noqa: E402  (the kit's one loader, #800 item 5)


def load(name, rel):
    """A kit file of this kit (kit_load.load: the installed version folder, or next to the kit in the repository)."""
    return kit_load.load(name, rel, __file__)


delegation = load('heavy_delegation', 'lib/heavy_delegation.py')
slice_path = delegation.slice_path
cr = load('capacity_rule', 'lib/capacity_rule.py')
rd = load('capacity_readings', 'lib/capacity_readings.py')
hist = load('heavy_history', 'lib/heavy_history.py')     # the growth logs' pieces, kept by age (#2850)
hfold = load('heavy_folders', 'lib/heavy_folders.py')     # its state folders: 0700, parents too (#2189)
