"""heavy's memory queue: a job of a known kind starts only when its memory fits; the others wait in order.

  heavy [--first | --next | --restartable] --kind <name> [--mb N] [--wait S] [--stall S] [--] <command> [args...]
  heavy queue [--json]            what is admitted and what waits, and the memory figures behind it
  heavy waits [--days N] [--json] [--growth | --tiny | --shadow] daily waits or trial report

A job with --kind reserves memory before its scope starts: --mb (the project's start value; without it the kind's
start cost in the capacity rule, test.unit: job-test's, else 3072 MB), or more once a run of the kind was seen to
need more (never less). It is admitted when

  reservation <= budget - used - owed     and     reservation <= MemAvailable - vmReserveMb - owed

budget   the slice's memory.high (else memory.max, else machine-file budgetMb) minus headroomMb
used     the slice's memory that cannot simply be given back, plus its swap: memory.current less its clean
         file cache and its reclaimable slab, as the kernel's MemAvailable counts them (#2732, #2773: the one
         reading of every reader, capacity_readings.cgroup_held)
owed     for every admitted job: the part of its reservation it has not used yet (its scope's own `used`, plus
         the `used` of the containers it labelled, below), so a job that has not grown yet still holds its room,
         and a job that has grown is counted once

and the slice is not under memory pressure (full avg10 > pressureFull10 or some avg60 > pressureSome60), and the
machine has swapFreeMinMb of swap free or, short of that, the capacity rule's memory pressure level of the machine
is ok (the level t3-capacity reports, from `heavy facts`: low swap alone is cold pages, it counts only with memory
pressure; low swap with that level unknown, or with no SwapFree or MemAvailable figure, waits; not checked on a
machine without swap), and then the optional admitCommand
(the machine's own check, argv with {mb} filled in, run under the queue lock with a time limit) exits 0; any other
exit, or no answer in admitTimeoutSeconds, means not now and the job keeps its place (but no room is kept for it by
the jobs behind it until it is admitted; the pass limit still holds for it). A job that does not fit lets later
jobs that fit now pass. Once it is reserved (--first, --next, or it has waited passLimitSeconds, or
passLimitJobs later jobs passed it: #2742), by default nothing passes it while a queued job runs whose end
would make room for it, by the queue's figures and by the MB the capacity rule found short for it (capShortMb:
memory outside the queue, such as agents', is not given back by holding the queue). With tinyPass on, one job of
at most 256 MB can pass if the reservation still fits beside its full allowance. Jobs marked --first go first
(origin 'first', only for firstKinds), then --next (#3132: origin 'next', only for nextKinds: a deploy's jobs), then CI
(#2673: origin 'ci') and jobs that waited ciFirstSeconds, then the rest,
each group by arrival. Every slice's jobs share the machine's memory: a job the capacity rule (or the admit command)
refused that is reserved is not passed by a job of another slice, nor by a job without --kind, while a queued job
runs in any slice (#2624). A job that cannot fit even with every queued job ended (memory outside the queue is
short) does not hold the others. A job larger than the whole budget runs alone: when it is first, nothing else is
admitted, the slice is near empty (used <= headroomMb) and the machine has the whole budget free.

State: one folder per user and slice in /run/user/<uid>/heavy-queue/ (tmpfs: empty after a reboot). Each job holds
an exclusive flock on its own ticket file for its whole life (the command inherits it, so a heavy killed with -9
keeps its reservation until the processes it started are gone); the kernel drops it when the last holder ends in
any way, and whoever takes the queue lock next deletes tickets nobody holds. So a waiter that dies or a job that
crashes frees its place, and nothing in the folder can keep the queue stuck. A live ticket that cannot be read
(garbled, or written by another version) counts as admitted at 3072 MB, with a note. A waiting job's age, its pass
count and the MB the capacity rule found short for it (#2742) are in its own ticket, written only by its own heavy
under the queue lock: a heavy that restarts is a new arrival at the end of the queue, both at 0 (its place goes with
its ticket); a ticket of an older kit has neither figure (0 passes, and the queue's own figures alone decide whether
holding helps). #2886: each look asks the capacity check of the kit installed at that moment (bin/heavy), so a waiter
keeps its ticket and place while the kit is replaced; a check that gives an error instead of an answer is never a
yes, and its job holds nobody (aged: no pass limit) while it does. The ticket keeps that error (checkError) and the
kit that wrote it (kit) for `heavy queue`, `heavy facts` and the self-check.

Waiting polls the real figures every pollSeconds (default 2) and prints the reason and the position when they
change and once a minute. With --wait, heavy gives up after that many seconds with exit 76; without it, it waits, and a wait
that has not fitted after STUCK_ALERT (2 h) is sent once to the machine's alert channel (#1892). The queue lock is never
waited for blocking: a waiter gives up on it with the rest of --wait (at least 5 s), the verbs and peaks after 30 s
(+ admitTimeoutSeconds with an admit command), after a stop signal after 2 s; a finished job needs no lock. INT,
TERM and HUP are blocked while waiting and taken with sigtimedwait, so a stop never cuts a lock take in half.

Wait log: every admission, give-up and stop is one JSON line in ~/.local/state/heavy/waits.log, with the call's id
(the same as in measured.jsonl) and what refused it for how long, kept 60 days (lib/heavy_history.py); `heavy waits`
sums it per day. Peaks: while an admitted job runs, its scope's `used` is
sampled every few seconds and once more when it ends; the highest sample of every run (failed and killed runs too)
goes into ~/.local/state/heavy/peaks.json (the last 20 per kind). The reservation is their booked_peak() x 1.15,
rounded up to 128 MB, never below the start value, at most the capacity rule's learnedBounds.maxPercent of it
(400: 4x), and a learned value at most the budget minus vmReserveMb (one leaky run must not learn a value that is
never admitted while other jobs use the slice). Each
job's step (--step, else the script it runs) has its own last 20 runs too (the Measurer's memory.peak-based need):
once one of them exited 0 with that figure, that step reserves its own booked_peak() x 1.15, below the start value too; a
new step gets the kind's value. Sampling can miss a spike shorter than the
interval, so a kind with short spikes should get a start value above its spikes.

A job's containers (#2698): Docker starts a container in a cgroup of its own, outside the job's scope, so its
memory is gone from MemAvailable while the job's reservation would still count as not used: counted twice, and
jobs waited for room that was there. A container the command labelled with `heavy docker-label` is the job's: its
heavy looks up the cgroups of those that run (bin/heavy ContainerWatch, only once the scope is noted as labelled)
and notes them in this folder (c-<scope>.json, written whole by rename). Their `used` counts as the job's use here,
in the capacity rule (lib/heavy_facts.py) and in the job's peak; a run with containers never lowers its step (a
spike between two looks is not seen). Only a cgroup that names the container's id counts (a reused pid gives
none), never the scope itself, a part of it or a folder above it. No note, one that cannot be read, a container
without the label, a job that ended (its container is then outside every job, in MemAvailable only) or Docker
missing or down: nothing is credited, the safe side (memory is never counted as free when it is not).
A `--hold` job's containers outlive it (servers it starts and leaves running), so they must not carry that label:
heavy would remove them. `--hold --containers LABEL=VALUE` names them instead: counted, never removed (#2467).

Settings: the optional "queue" object in the machine file's "heavy" section (fork-kit/common/README.md); without
the file or the key, the defaults below hold. Standard library only.
"""
import datetime, errno, fcntl, hashlib, itertools, json, math, os, pwd, re, signal, stat, subprocess, sys, time

KIT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
VERSION = 1
MB = 1 << 20
LOCK_RETRY = 0.05           # seconds between two tries of the queue lock
LOCK_TIMEOUT = 30           # the verbs, logging and peaks wait this long for the queue lock (+ admitTimeoutSeconds)
STOP_LOCK_WAIT = 2          # after a stop signal: a short try for the lock (the log line, the peak), never 30 s
HOOK_OUTPUT_GRACE = 1       # seconds an admit command's output may stay open after it exited
LOCK_STUCK = 7200           # a queue lock nobody lets go of this long is stuck: the wait ends and names it (held for
                            # seconds in normal use), also where the wait for memory or capacity has no end
STUCK_ALERT = 7200          # a wait with no end (no --wait) that has not fitted this long goes to the machine's alert
                            # channel once and keeps waiting: a busy machine is no reason to refuse a job, but one
                            # that can never fit (or a check that never answers) must not wait unseen (#1892)
LOCK_MIN = 5                # a waiter waits at least this long for the lock, even with --wait 0
STOP_SIGS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
DEFAULT_MB = 3072
KIND_RE = re.compile(r'^(?=.{1,40}\Z)[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*\Z')
STEP_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}\Z')
TICKET_RE = re.compile(r'^t-([0-9]{1,15})-([0-9]{1,10})\.json\Z')
NOTE_RE = re.compile(r'^c-([A-Za-z0-9_.:@-]{1,200}\.scope)\.json\Z')     # #2698: a job's container cgroups
SCOPE_NAME_RE = re.compile(r'^[A-Za-z0-9_.:@-]{1,200}\.scope\Z')
CGROUP_PATH_RE = re.compile(r'^(?:/[A-Za-z0-9_.:@\\-]{1,255}){1,32}\Z')
MAX_CONTAINERS = 64         # cgroups one note may name (more are not counted: the safe side)
EXIT_GAVE_UP = 76
STALL_ROOM_MB = 64          # roomMb must grow by at least this over the best seen to count as progress for --stall
PRINT_EVERY = 60
YIELD_SECONDS = 30          # longer than heavy_facts.HOLD_SECONDS: a held job that fits is let in within that
HELD = 'the capacity check says not now (held: '    # ask_capacity's words for heavy_facts.hold()'s answer
CHECK_ERROR_MAX = 300       # the error of a waiter's capacity check kept in its ticket (#2886)
LEARN_KEEP = 20
LEARN_MARGIN = 1.15
LEARN_ROUND_MB = 128
BOOK_RECENT = 5             # booked_peak: the last runs whose highest always counts...
BOOK_PERCENT = 90           # ...and the percentile of all kept runs (LEARN_KEEP) that counts when it is more
LEARN_MAX_PERCENT = 400     # learnedBounds.maxPercent when the capacity rule cannot be read (its shipped value)
MAX_PEAK_MB = 1 << 30       # discard impossible/corrupt peak samples in peaks.json before float conversion
STEPS_KEEP = 200            # steps kept per kind in peaks.json (the least recently run go first)
SCRIPT_RUNS = 4             # a step heavy named after its script counts from this many runs on: other arguments may
                            # need more memory, so one small run must not set the size of the next one
MAX_RESTARTS = 2
RESERVED = ('first', 'next')  # origins reserved from their first look
TINY_MB = 256
TINY_CHARGE_MB = 1024       # includes the capacity rule's minimum and any learned price
SAMPLE_SECONDS = 3
CAPACITY_SECONDS = 7        # one `heavy facts` answer (heavy_facts.ANSWER_SECONDS, 5) and its hold (HOLD_LOCK_SECONDS,
                            # 2) under the queue lock
LEVEL_SECONDS = 5           # one `heavy facts` answer for the machine's pressure level (low swap and no capacity
                            # check only: with one, its own answer carries the level)
LEVELS = ('ok', 'elevated', 'severe')   # the capacity rule's pressure levels (lib/capacity_rule.py)


_LIB = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [_LIB] + [p for p in sys.path if p != _LIB]
if os.path.dirname(getattr(sys.modules.get('kit_load'), '__file__', None) or '') != _LIB:
    sys.modules.pop('kit_load', None)   # another kit copy's (a test's copy, in one process): this kit's own
import kit_load  # noqa: E402  (the kit's one loader, #800 item 5)

# fork-kit/common/machine_file.py: in the version folder once installed, next to the kit in the repository
machine_file = kit_load.load('fork_kit_machine_file', 'common/machine_file.py', __file__)
# heavy's one wait for blocked signals (lib/heavy_signals.py: CPython 3.12 sigtimedwait can return garbage)
wait_signal = kit_load.load('heavy_signals', 'lib/heavy_signals.py', __file__).wait_signal
# its state folders, 0700 with the folders above them (lib/heavy_folders.py, #2189)
private_folders = kit_load.load('heavy_folders', 'lib/heavy_folders.py', __file__).private_folders
hist = kit_load.load('heavy_history', 'lib/heavy_history.py', __file__)     # the log files, kept by age (#2850)
# #2732: a cgroup's use read the one way every reader reads it (capacity_readings.cgroup_held)
cgroup_held = kit_load.load('capacity_readings', 'lib/capacity_readings.py', __file__).cgroup_held
slice_path = kit_load.load('heavy_delegation', 'lib/heavy_delegation.py', __file__).slice_path


def _at_least(low, high=None):
    return lambda v: None if v >= low and (high is None or v <= high) else (
        f'must be at least {low}' + (f' and at most {high}' if high is not None else ''))


def _argv(value):
    if not value:
        return None                 # [] = no admit command
    if not all(isinstance(w, str) and w and '\0' not in w for w in value):
        return 'must be a list of non-empty strings'
    if not os.path.isabs(value[0]):
        return 'the first word must be an absolute path'
    return None                     # that it can be run is checked per job (ask_hook): a missing one stops that job


def _exact_kinds(value):
    for kind in value:
        if not isinstance(kind, str) or not KIND_RE.match(kind):
            return f'bad kind {kind!r}, expected an exact --kind name'
    return None


CLASS_KEYS = ('kinds', 'maxJobs', 'mb')


def _classes(value):
    """heavy.queue.classes: {"<class>": {"kinds": [<kind>, ...], "maxJobs": N, "mb": MB}}. Each kind is in one class
    at most; maxJobs 0 (the default) is no count cap; mb 0 (the default) keeps the job's own --mb."""
    seen = {}
    for name, c in value.items():
        if not KIND_RE.match(name):
            return f'bad class name {name!r} (lower-case letters, digits, _ . -; at most 40)'
        if not isinstance(c, dict):
            return f'{name}: must be a JSON object'
        unknown = sorted(set(c) - set(CLASS_KEYS))
        if unknown:
            return f'{name}: unknown key {unknown[0]!r} (known: {", ".join(CLASS_KEYS)})'
        kinds = c.get('kinds')
        if not isinstance(kinds, list) or not kinds:
            return f'{name}.kinds: must be a list of one or more kind names (it is {kinds!r})'
        for kind in kinds:
            if not isinstance(kind, str) or not KIND_RE.match(kind):
                return f'{name}.kinds: bad kind {kind!r} (lower-case letters, digits, _ . -; at most 40)'
            if kind in seen:
                return f'{name}.kinds: {kind!r} is already in class {seen[kind]!r} (a kind is in one class at most)'
            seen[kind] = name
        for key, low, high in (('maxJobs', 1, 1000), ('mb', 64, 1 << 20)):
            v = c.get(key, 0)
            if type(v) is not int or (v != 0 and not low <= v <= high):
                return f'{name}.{key}: must be 0 (none) or a whole number from {low} to {high} (it is {v!r})'
    return None


def class_of(cfg, kind):
    """(name, class) of heavy.queue.classes that holds `kind`, or else its longest dotted prefix (a class that lists
    test also holds test.unit, unless test.unit is listed itself), or (None, None)."""
    classes = cfg.get('classes') or {}
    parts = kind.split('.')
    for i in range(len(parts), 0, -1):
        name = '.'.join(parts[:i])
        for cname, c in classes.items():
            if name in c['kinds']:
                return cname, c
    return None, None


def restartable(cfg, kind, cmd=''):
    """Both the command and the waiter check the machine policy, including the class of a dotted sub-kind."""
    if kind not in cfg.get('restartableKinds', ()):
        return False
    protected = {'ci', 'build', 'builds', 'gradle', 'gradlew', 'deploy', 'deploys', 'deployment', 'release'}
    labels = [kind, class_of(cfg, kind)[0] or '', os.path.basename(cmd).lower()]
    return not protected.intersection(re.split(r'[._-]', '.'.join(labels)))


def runnable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


BOOKINGS = ('recent', 'highest')        # booked_peak's rules; the first is the default


SETTINGS = {
    'budgetMb': (int, 0, _at_least(0)),                    # 0: from the slice's memory.high / memory.max
    'headroomMb': (int, 512, _at_least(0)),
    'vmReserveMb': (int, 1024, _at_least(0)),
    'swapFreeMinMb': (int, 1024, _at_least(0)),             # 0: no swap check; skipped on a machine without swap
    'pressureFull10': ((int, float), 5, _at_least(0, 100)),
    'pressureSome60': ((int, float), 10, _at_least(0, 100)),
    'softLimit': (str, 'shadow', lambda v: None if v in ('shadow', 'real') else 'expected shadow or real'),
    'tinyPass': (str, 'off', lambda v: None if v in ('off', 'log', 'on') else 'expected off, log or on'),
    'passLimitSeconds': ((int, float), 600, _at_least(0)),
    'passLimitJobs': (int, 10, _at_least(0)),               # #2742: or once this many later jobs passed it
    'firstKinds': (list, [], _exact_kinds),                # exact kinds allowed to request --first
    'nextKinds': (list, [], _exact_kinds),                 # #3132: exact kinds whose --next counts
    'restartableKinds': (list, [], _exact_kinds),          # also needs --restartable on the command
    'ciFirstSeconds': ((int, float), 1800, _at_least(0)),   # 0: arrival order after --first and --next
    'pollSeconds': ((int, float), 2, _at_least(0.2, 30)),
    'admitCommand': (list, [], _argv),                      # the machine's own check: exit 0 = admit now
    'admitTimeoutSeconds': ((int, float), 20, _at_least(1, 300)),
    'capacityCheck': (bool, True, None),                    # heavy facts must say free too (#866); false: off
    'booking': (str, BOOKINGS[0], lambda v: None if v in BOOKINGS else 'expected recent or highest'),   # booked_peak
    'classes': (dict, {}, _classes),                        # at most maxJobs jobs of a class at once; {}: no cap
}
SECTION = {'sweep': (dict, None, None), 'queue': (dict, None, None), 'capacity': (dict, None, None),  # heavy_facts.py
           'disk': (dict, None, None)}                                     # t3-capacity (heavy_facts.disk_check)


class Refused(Exception):
    pass


class GaveUp(Exception):
    pass


class LockBusy(TimeoutError):
    """The queue lock was not free in time (an OSError: every caller already handles those)."""


class Stopped(Exception):
    def __init__(self, sig):
        super().__init__(sig)
        self.sig = sig


def say(msg):
    try:
        sys.stderr.write(f'heavy: {msg}\n')
        sys.stderr.flush()
    except OSError:
        pass


def settings(machine_path=None, owner_uid=0):
    """The queue settings with defaults filled in; a missing machine file, section or key means the defaults."""
    path = machine_path or machine_file.default_path()
    try:
        section = machine_file.read_section('heavy', machine_path, owner_uid, optional=True)
        if section is None:
            return machine_file.fields({}, SETTINGS, f'{path}: heavy.queue')
        section = machine_file.fields(section, SECTION, f'{path}: heavy')
        cfg = machine_file.fields(section['queue'] or {}, SETTINGS, f'{path}: heavy.queue')
    except machine_file.MachineFileError as e:
        raise Refused(str(e))
    # #2850: heavy.capacity.mode "real" (checked by heavy_facts.capacity_settings, which every capacity check reads)
    # also gives back what running jobs no longer grow, here as in the capacity rule; any other mode: as before
    if isinstance(section['capacity'], dict) and section['capacity'].get('mode') == 'real':
        cfg['modeReal'] = True
    return cfg


def default_settings():
    """The settings with nothing set: what a run without --kind uses when the machine file's queue section is
    broken (it warns; a queued job is refused instead, since its admission depends on them)."""
    return machine_file.fields({}, SETTINGS, 'heavy.queue defaults')


def check_kind(kind):
    if not isinstance(kind, str) or not KIND_RE.match(kind):
        raise Refused(f'bad --kind {kind!r} (lower-case letters, digits, _ - and dotted segments like test.unit; '
                      f'at most 40)')
    return kind


# ---------- the real figures ----------

def check_step(step):
    if not isinstance(step, str) or not STEP_RE.match(step):
        raise Refused(f'--step {step!r}: use letters, digits and _ . : - (at most 80, first a letter or digit)')
    return step


def old_step_key(argv):
    """The key of kits before #2850 for a job without --step: a hash of its whole command line, so nearly every run was
    a step of its own. Only read now: _record_peak moves such a history to the job's step."""
    name = re.sub(r'[^A-Za-z0-9_.-]', '_', os.path.basename(argv[0]))[:40].lstrip('._-') or 'cmd'
    return f'{name}-{hashlib.sha256(json.dumps(list(argv)).encode()).hexdigest()[:12]}'


def _read(path):
    with open(path, encoding='ascii') as f:
        return f.read()


def cgroup_used(folder):
    """Bytes the cgroup holds that cannot simply be given back (capacity_readings.cgroup_held, #2732) plus its swap,
    or None when it is not there. A memory.stat that cannot be read or lacks its inactive_file line: all of
    memory.current is held (never room that is not known)."""
    try:
        current = _read(os.path.join(folder, 'memory.current'))
        total = int(current)
    except (OSError, ValueError):
        return None
    try:
        stat = _read(os.path.join(folder, 'memory.stat'))
    except (OSError, ValueError):
        stat = None
    try:
        swap = int(_read(os.path.join(folder, 'memory.swap.current')))
    except (OSError, ValueError):
        swap = 0
    held = cgroup_held(current, stat)
    return (total if held is None else held) + swap


def cgroup_need(folder):
    """cgroup_used plus how far the cgroup's memory.peak was above its memory.current: the most it can have needed.
    A kernel without memory.peak (before 5.19), or a file that cannot be read: what it uses now."""
    used = cgroup_used(folder)
    if used is None:
        return None
    try:
        return used + max(0, int(_read(os.path.join(folder, 'memory.peak')))
                          - int(_read(os.path.join(folder, 'memory.current'))))
    except (OSError, ValueError):
        return used


def pressure(folder):
    """(full avg10, some avg60) of the cgroup's memory.pressure; (0, 0) when it cannot be read."""
    full10 = some60 = 0.0
    try:
        for line in _read(os.path.join(folder, 'memory.pressure')).splitlines():
            words = dict(w.split('=', 1) for w in line.split()[1:] if '=' in w)
            if line.startswith('full '):
                full10 = float(words.get('avg10', 0))
            elif line.startswith('some '):
                some60 = float(words.get('avg60', 0))
    except (OSError, ValueError):
        pass
    return full10, some60


def meminfo_figures(meminfo):
    """{'MemAvailable', 'SwapTotal', 'SwapFree', 'MemTotal'} in bytes; a figure that cannot be read is missing."""
    out = {}
    try:
        for line in _read(meminfo).splitlines():
            key, _, rest = line.partition(':')
            if key in ('MemAvailable', 'SwapTotal', 'SwapFree', 'MemTotal'):
                try:
                    out[key] = int(rest.split()[0]) * 1024
                except (ValueError, IndexError):
                    pass
    except OSError:
        pass
    return out


def mem_available(meminfo):
    return meminfo_figures(meminfo).get('MemAvailable')


class Box:
    """Where the figures come from. heavy builds one from the slice; the tests build one on a fake cgroup tree."""

    def __init__(self, slice_name, slice_cg, limit_bytes, cg_root='/sys/fs/cgroup', meminfo='/proc/meminfo',
                 queue_root=None, state_dir=None, resolve=None, level=None, board=None):
        self.slice_name = slice_name
        self.slice_cg = slice_cg            # '' while the slice is not active; resolve() asks again
        self.limit_bytes = limit_bytes      # memory.high, else memory.max, of the slice (None: neither)
        self.cg_root = cg_root
        self.meminfo = meminfo
        # () -> (level or None, why): the capacity rule's memory pressure level of the whole machine, as t3-capacity
        # reports it (bin/heavy: `heavy facts`, whose cache carries the rule's hold-down); None: no reader, unknown
        self.level = level
        self.queue_dir = os.path.join(queue_root or f'/run/user/{os.getuid()}/heavy-queue', slice_name)
        self.state_dir = state_dir or os.path.join(os.path.expanduser('~'), '.local', 'state', 'heavy')
        self.resolve = resolve
        # #2732: every user's waiting jobs (board_put, board_read); a private queue (tests) has a private one
        self.board = board or (os.path.join(queue_root, 'heavy-waiting') if queue_root else BOARD)

    def refresh(self):
        """Ask again for the slice's cgroup while it is not active. It may ask systemd, so never under the lock."""
        if not self.slice_cg and self.resolve is not None:
            self.slice_cg = self.resolve() or ''

    def folder(self, scope=None):
        if not self.slice_cg:
            return None
        return self.cg_root + self.slice_cg + ('/' + scope if scope else '')

    def for_slice(self, name):
        """Read a sibling queue's scopes and container notes only under the same known manager."""
        if name == self.slice_name:
            return self
        suffix = '/' + slice_path(self.slice_name)
        if not self.slice_cg.endswith(suffix) or not name.endswith('.slice'):
            return None
        group = self.slice_cg[:-len(suffix)] + '/' + slice_path(name)
        return Box(name, group, None, cg_root=self.cg_root, queue_root=os.path.dirname(self.queue_dir),
                   state_dir=self.state_dir)

    def facts(self, cfg):
        top = self.folder()
        used = cgroup_used(top) if top else 0
        full10, some60 = pressure(top) if top else (0.0, 0.0)
        budget = cfg['budgetMb'] * MB if cfg['budgetMb'] else self.limit_bytes
        if budget is None:
            raise Refused(f'{self.slice_name} has no memory.high or memory.max and the machine file sets no '
                          f'heavy.queue.budgetMb')
        mem = meminfo_figures(self.meminfo)
        return {'budget': budget - cfg['headroomMb'] * MB, 'used': used or 0, 'full10': full10, 'some60': some60,
                'avail': mem.get('MemAvailable'), 'swapTotal': mem.get('SwapTotal'), 'swapFree': mem.get('SwapFree')}

    def machine_level(self):
        """(level, why): the machine's level by the capacity rule, or (None, why it is unknown). Asked only when swap
        is low, so a calm machine with swap to spare runs no `heavy facts` for it."""
        if self.level is None:
            return None, 'no capacity rule reader'
        try:
            level, why = self.level()
        except Exception as e:          # the reader itself failed: unknown, never ok
            return None, f'{e.__class__.__name__}: {e}'
        return self.known_level(level, why)

    @staticmethod
    def known_level(level, why):
        """(level, why) for one of LEVELS, else (None, why that names the missing level): a busy answer without
        one says its busy reason, which alone would read as the level's."""
        if level in LEVELS:
            return level, why
        return None, 'no level' + ('' if level is None else f' ({level!r})') + (f': {why}' if why else '')

    def scope_used(self, scope):
        folder = self.folder(scope) if scope else None
        return cgroup_used(folder) if folder else None

    def containers_used(self, scope, high=False):
        """#2698: what the running containers the job in `scope` labelled hold now (cgroup_used of each noted
        cgroup), 0 without any or while the slice is not active (nothing to compare the cgroups with). high: the most
        each held since it started (cgroup_need)."""
        if not scope or not self.slice_cg:
            return 0
        own, read = self.slice_cg + '/' + scope, cgroup_need if high else cgroup_used
        return sum(read(self.cg_root + path) or 0 for path in container_cgroups(self.queue_dir, scope, own))


# ---------- every user's waiting jobs (#2732) ----------
# Each user's queue folder is its own (closed to others), so one user's `heavy queue` saw "no queued jobs" while
# another's jobs had waited half an hour. A waiting heavy puts one small entry here too (kind, MB, since, the reason
# it waits: never its command line); heavy-install makes the folder (root's, sticky: only an entry's owner can
# change or remove it; systemd-tmpfiles makes it again at each boot). No folder (an older install): nothing is put,
# and `heavy queue` says other users' waiting jobs cannot be seen.
BOARD = '/run/heavy-waiting'
BOARD_NAME_RE = re.compile(r'^([0-9]{1,10})-([0-9]{1,10})\.json\Z', re.ASCII)
BOARD_MAX = 4096                    # bytes of one entry
BOARD_ENTRIES = 256                 # entries read at most
BOARD_WHY = 300                     # characters of the reason kept
BOARD_OWNER = 0                     # tests only: the board folder's owner (root)


def board_ok(folder):
    """Whether the board folder is the one heavy-install makes: a folder (not a link), root's, sticky."""
    try:
        st = os.lstat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == BOARD_OWNER and bool(st.st_mode & stat.S_ISVTX)


def _printable(text, limit):
    return ''.join(c if c.isprintable() else ' ' for c in str(text))[:limit]


def passes_text(passed, reserved):
    """#2742: how often a waiting job was passed, and whether it is reserved now (Queue.aged), for its lines."""
    text = f'; passed by {passed} later job{"s" if passed != 1 else ""}' if passed else ''
    if reserved:
        text += f'; reserved ({reserved}): nothing passes it while a running queued job\'s end would make room for it'
    return text


def board_put(folder, t, why, passed=0, reserved=None):
    """Put (or renew) waiting ticket t's entry, with the reason it waits, how often later jobs passed it and why it is
    reserved (#2742; None: not). Never fails the job: visibility only."""
    if not board_ok(folder):
        return
    board_sweep(folder)
    uid, pid = os.getuid(), os.getpid()
    name = f'{uid}-{pid}.json'
    tmp = os.path.join(folder, f'.{name}.tmp')
    data = json.dumps({'v': VERSION, 'kind': t.kind, 'mb': t.mb, 'since': t.since, 'origin': t.data.get('origin'),
                       'why': _printable(why, BOARD_WHY), 'passed': passed,
                       'reserved': None if reserved is None else _printable(reserved, BOARD_WHY)},
                      sort_keys=True).encode()
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp, os.path.join(folder, name))
    except OSError:
        _quiet_unlink(tmp)


def board_drop(folder):
    """Take this process's entry off the board (admitted, gave up, stopped)."""
    _quiet_unlink(os.path.join(folder, f'{os.getuid()}-{os.getpid()}.json'))


def _quiet_unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


START_SLACK = 2                     # seconds: /proc/stat's btime is whole seconds


def _started(pid):
    """When process pid started (epoch seconds), or None when /proc cannot tell."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            ticks = int(f.read().rsplit(')', 1)[1].split()[19])
        with open('/proc/stat', encoding='ascii') as f:
            btime = next(int(line.split()[1]) for line in f if line.startswith('btime '))
        return btime + ticks / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _alive(pid, uid, written=None):
    """Whether process pid runs and is user uid's (a pid used again by another user's process is not it) and, given
    when its entry was last written, started before then (a pid the same user's later process got again is not it;
    a start /proc cannot tell counts as alive)."""
    try:
        if os.stat(f'/proc/{pid}').st_uid != uid:
            return False
    except OSError:
        return False
    started = None if written is None else _started(pid)
    return started is None or started <= written + START_SLACK


def board_sweep(folder):
    """Remove this user's entries of processes that are gone. A waiter killed with -9 (or by the OOM killer) never
    takes its own entry off, and only its user may remove it (sticky folder): every waiting heavy and every
    `heavy queue` of that user does it here, so a dead entry never stays until the next boot."""
    uid, me = os.getuid(), os.getpid()
    try:
        names = os.listdir(folder)[:BOARD_ENTRIES * 4]
    except OSError:
        return
    for name in names:
        m = BOARD_NAME_RE.match(name)
        if not m or int(m.group(1)) != uid or int(m.group(2)) == me:
            continue
        path = os.path.join(folder, name)
        try:
            written = os.lstat(path).st_mtime
        except OSError:
            continue
        if not _alive(int(m.group(2)), uid, written):
            _quiet_unlink(path)


def board_read(folder, now, skip_uid=None):
    """Every live entry on the board but skip_uid's, oldest first: [{'user', 'kind', 'mb', 'waitedS', 'origin', 'why',
    'passed', 'reserved'}] (#2742; an entry of an older kit has neither: 0 and None); None
    when the board is not there (or not the installer's). An entry counts only when its file is a plain file of the
    user its name says and that user's process of its pid still runs and started before the entry was last written;
    one of a process that is gone is the caller's own to remove (board_sweep), else skipped (the folder is emptied at
    each boot)."""
    if not board_ok(folder):
        return None
    board_sweep(folder)
    try:
        names = sorted(os.listdir(folder))[:BOARD_ENTRIES * 4]
    except OSError:
        return None
    out = []
    for name in names:
        m = BOARD_NAME_RE.match(name)
        if not m or len(out) >= BOARD_ENTRIES:
            continue
        uid, pid = int(m.group(1)), int(m.group(2))
        if uid == skip_uid:
            continue
        path = os.path.join(folder, name)
        try:
            written = os.lstat(path).st_mtime
        except OSError:
            continue
        if not _alive(pid, uid, written):
            continue
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != uid:
                continue
            e = json.loads(os.read(fd, BOARD_MAX).decode('utf-8'))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        finally:
            os.close(fd)
        if not (isinstance(e, dict) and e.get('v') == VERSION and isinstance(e.get('kind'), str)
                and KIND_RE.match(e['kind']) and type(e.get('mb')) is int and 0 <= e['mb'] <= 1 << 24
                and type(e.get('since')) in (int, float)):
            continue
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        out.append({'user': _printable(user, 32), 'kind': e['kind'], 'mb': e['mb'],
                    'waitedS': max(0, int(now - e['since'])),
                    'origin': e.get('origin') if e.get('origin') in ('first', 'ci') else None,
                    'why': _printable(e.get('why') or '', BOARD_WHY),
                    'passed': e['passed'] if type(e.get('passed')) is int and e['passed'] >= 0 else 0,
                    'reserved': _printable(e['reserved'], BOARD_WHY) if isinstance(e.get('reserved'), str) else None})
    return sorted(out, key=lambda r: -r['waitedS'])


def own_folder(path):
    """Whether path is a folder of this user that only it can change."""
    st = os.lstat(path)
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022


def queue_folder(d):
    """The queue folder d (and the one above it), made if missing; refused unless both are this user's own."""
    parent = os.path.dirname(d)
    base = os.path.dirname(parent)
    if not os.path.isdir(base):
        raise Refused(f'{base} is not there (heavy needs the systemd user manager, which makes it)')
    for folder in (parent, d):
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
        if not own_folder(folder):
            raise Refused(f'{folder}: not a folder of this user that only it can change; not using it')
    return d


# ---------- a job's containers (#2698) ----------

def note_path(queue_dir, scope):
    return os.path.join(queue_dir, f'c-{scope}.json')


def queue_note(path):
    """An atomic JSON note in the queue. A broken note, link or pipe cannot block a reader."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return {}
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            data = json.loads(os.read(fd, 65536).decode('utf-8'))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    finally:
        os.close(fd)
    return {}


def container_cgroups(queue_dir, scope, own=None):
    """The cgroups (below the cgroup root) of the containers the job in `scope` labelled, as its heavy noted them
    (note_containers); [] without a note or with one that cannot be read. own: the scope's own cgroup; a noted
    cgroup that is it, a part of it or a folder above it is left out (counted already, or more than the job), and
    so is one inside another noted cgroup (counted with that one). A hold's named containers (#2467) another job's
    note has too are left out of this one's: each container counts for one job, whoever reads."""
    if not (isinstance(scope, str) and SCOPE_NAME_RE.match(scope)):
        return []
    data = queue_note(note_path(queue_dir, scope))
    paths = data.get('cgroups') if data.get('v') == VERSION and data.get('scope') == scope else None
    if not isinstance(paths, list) or len(paths) > MAX_CONTAINERS:
        return []
    paths = {p for p in paths if isinstance(p, str) and CGROUP_PATH_RE.match(p)
             and not {'.', '..'} & set(p.split('/'))}
    if own is not None:
        paths = {p for p in paths if not (p == own or p.startswith(own + '/') or own.startswith(p + '/'))}
    if paths and data.get('hold') is True:
        paths -= _noted_before(queue_dir, scope)
    return sorted(p for p in paths if not any(p.startswith(q + '/') for q in paths))


def _noted_before(queue_dir, scope):
    """The cgroups in the notes that go before the hold's in `scope`: every labelled job's (its peak needs them), and
    those of the holds whose scope name sorts first (two holds can name the same label)."""
    out = set()
    try:
        names = os.listdir(queue_dir)
    except OSError:
        return out
    for name in names:
        m = NOTE_RE.match(name)
        if not m or m.group(1) == scope:
            continue
        data = queue_note(os.path.join(queue_dir, name))
        if (data.get('hold') is not True or m.group(1) < scope) and isinstance(data.get('cgroups'), list):
            out.update(p for p in data['cgroups'] if isinstance(p, str))
    return out


def hold_note(ticket):
    """#2467: what is wrong with an admitted --hold ticket (its data) that names no containers, or None."""
    if ticket.get('hold') is not True or ticket.get('containers'):
        return None
    return (f'{_printable(ticket.get("kind"), 40)} holds {ticket.get("mb")} MB for work outside its job and names no '
            'containers: what that work uses is counted a second time. If it runs in containers, start it with '
            'heavy --hold --containers LABEL=VALUE (Compose: com.docker.compose.project=NAME)')


def note_containers(box, scope, cgroups, hold=False):
    """Note the cgroups of the running containers the job in `scope` labelled, or (hold) named with --containers
    (bin/heavy ContainerWatch), whole by rename, so a reader never sees half a note; none: the note goes. Notes of
    heavies that are gone go too."""
    if not cgroups:
        forget_containers(box, scope)
        return
    d = queue_folder(box.queue_dir)
    _drop_stale_notes(d)
    _replace(note_path(d, scope), json.dumps({'v': VERSION, 'scope': scope, 'pid': os.getpid(),
                                               'cgroups': sorted(cgroups), **({'hold': True} if hold else {})},
                                              sort_keys=True))


def forget_containers(box, scope):
    """The job ended: its note goes (one left by a heavy killed with -9 goes with the next note written)."""
    _unlink(note_path(box.queue_dir, scope))


def _drop_stale_notes(folder):
    """Container notes whose heavy is gone (killed with -9: its scope ended since, or ends with its guard)."""
    for name in os.listdir(folder):
        if not NOTE_RE.match(name):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, 'rb') as f:
                pid = json.loads(f.read(65536).decode('utf-8')).get('pid')
            if type(pid) is not int or pid <= 0:
                raise ValueError
            os.kill(pid, 0)
            continue                    # its heavy still runs
        except ProcessLookupError:
            pass
        except (OSError, ValueError, UnicodeDecodeError, AttributeError):
            continue                    # not ours to judge (unreadable, another user's pid): left alone
        _unlink(path)


# ---------- tickets ----------

class Ticket:
    def __init__(self, name, data, fd=None, note=None):
        self.name, self.data, self.fd, self.note = name, data, fd, note
        m = TICKET_RE.match(name)
        self.seq = int(m.group(1))

    def before(self, other):
        """Only one queue's sequence numbers share a counter. Across queues require a strict arrival order."""
        if self.slice_name == other.slice_name:
            return self.seq < other.seq
        a, b = self.data.get('sinceMono'), other.data.get('sinceMono')
        return type(a) in (int, float) and type(b) in (int, float) and 0 <= a < b < math.inf

    @property
    def origin(self):
        origin = self.data.get('origin')
        if origin != 'first' and self.data.get('next') is True:
            return 'next'
        return origin if origin in ('first', 'ci') else 'other'

    def __getattr__(self, key):
        try:
            return self.__dict__['data'][key]
        except KeyError:
            raise AttributeError(key) from None


def stop_key(t):
    # A pid and even a ticket name can come back after the queue empties.
    return [t.data.get('scope'), t.data.get('sinceMono')]


def stop_requests(folder):
    """One atomic plan per slice. A writer killed before the rename stops nobody, after it all owners see it."""
    return queue_note(os.path.join(folder, 'stops.json'))


def fewest(candidates, slice_short, machine_short):
    """Only scopes free slice memory. Both scopes and outside containers free machine memory."""
    if max(slice_short, machine_short) <= 0:
        return []
    by_scope = sorted(candidates, key=lambda x: -x[1])
    by_total = sorted(candidates, key=lambda x: -x[2])
    scope = total = 0
    for count, (a, b) in enumerate(zip(by_scope, by_total), 1):
        scope += a[1]
        total += b[2]
        if scope < slice_short or total < machine_short:
            continue
        # The largest on either axis usually suffice. Only mixed container loads need a subset search.
        if sum(x[1] for x in by_total[:count]) >= slice_short:
            return [x[0] for x in by_total[:count]]
        if sum(x[2] for x in by_scope[:count]) >= machine_short:
            return [x[0] for x in by_scope[:count]]
        # Never tie up the admission lock on an exponential search or guess at a larger set.
        if math.comb(len(candidates), count) > 10000:
            return []
        for group in itertools.combinations(by_total, count):
            if sum(x[1] for x in group) >= slice_short and sum(x[2] for x in group) >= machine_short:
                return [x[0] for x in group]
    return []


def _mb(value):
    return int(math.ceil(value / MB))


class Queue:
    def __init__(self, box, cfg, now=time.time, sleep=None, monotonic=time.monotonic, out=say, hook=None,
                 capacity=None):
        self.box, self.cfg = box, cfg
        self.now, self.sleep, self.monotonic, self.out = now, sleep, monotonic, out
        self.hook = hook or run_hook
        # (kind, mb) -> (free?, why): the machine's capacity rule (`heavy facts`, read fresh); None: not asked
        self.capacity = capacity if cfg.get('capacityCheck', True) else None
        self.yielding = {}          # (my ticket, one ahead of it): since when mine lets it go first (yields)
        self.passers = {}           # #2742: my waiting ticket -> the names of the later jobs admitted while it waited
        self.tiny = cfg.get('tinyPass', 'off')
        self.memory = {}
        self.record_sample = None
        self.last_block = None
        self.short = None           # #2742: the MB the capacity check found short on its last answer (ask_capacity)
        self.row = {}               # what each waits.log row of this call carries too (its id: bin/heavy)
        self.refusals = None        # enter(): what refused the job so far (Refusals)
        self.because = None         # look(): the word for its refusal
        self.check_error = None     # #2886: ask_capacity's error instead of an answer
        self.lock_fd = None
        self.sigs = None            # the stop signals, while enter() keeps them blocked
        self.tight_since = None     # #2850: since when (monotonic) the machine's memory is below its margin (gives_way)

    # ----- the folder and its lock -----

    def _folder(self):
        return queue_folder(self.box.queue_dir)

    def pause(self, seconds):
        """Wait. While enter() holds the stop signals blocked, one that comes ends the wait with Stopped, raised
        here and nowhere else (never from a signal handler, so a lock take or release is never cut in half)."""
        seconds = max(0.0, seconds)
        if not self.sigs:
            (self.sleep or time.sleep)(seconds)
            return
        if self.sleep is None:
            info = wait_signal(self.sigs, seconds)
        else:                       # tests: a fake clock, then a look at what is pending
            self.sleep(seconds)
            info = wait_signal(self.sigs, 0)
        if info is not None:
            raise Stopped(info.si_signo)

    def stop_pending(self):
        if self.sigs:
            info = wait_signal(self.sigs, 0)
            if info is not None:
                raise Stopped(info.si_signo)

    def take(self, deadline):
        """Take the queue lock, trying until `deadline` (monotonic); LockBusy after that. Never blocks in flock."""
        self.lock_fd = self.flock(os.path.join(self._folder(), 'lock'), deadline, 'the queue lock')

    def flock(self, path, deadline, what):
        """An fd holding an exclusive flock on `path`, tried until `deadline` (monotonic); LockBusy (naming it
        `what`) after that."""
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                        raise
                if self.monotonic() >= deadline:
                    raise LockBusy(f'{what} ({path}) stayed taken')
                self.pause(LOCK_RETRY)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def drop(self):
        fd, self.lock_fd = self.lock_fd, None
        if fd is not None:
            os.close(fd)

    def lock_wait(self):
        """How long the verbs and the peaks wait for the queue lock: longer than one admit command can hold it."""
        return LOCK_TIMEOUT + (self.cfg['admitTimeoutSeconds'] if self.cfg.get('admitCommand') else 0) + \
            (CAPACITY_SECONDS if self.capacity else LEVEL_SECONDS if self.box.level is not None else 0)

    def __enter__(self):
        self.take(self.monotonic() + self.lock_wait())
        return self

    def __exit__(self, *exc):
        self.drop()

    # ----- tickets (only under the lock) -----

    def tickets(self):
        """Live tickets in order; tickets nobody holds any more are deleted on the way."""
        return live_tickets(self.box.queue_dir, prune=True)

    def other_slices(self, own=False):
        """#2624: [(slice, ticket)] of the live tickets in this user's other slices' queues (own: this one's too),
        read only, without their locks: a ticket read half-written is not counted. Every slice's jobs share the
        machine's memory (the capacity rule's one budget), so a pass limit kept per slice let jobs of one slice pass
        a job that waited for that memory in another one for ever."""
        d = self.box.queue_dir
        parent, mine = os.path.dirname(d), os.path.basename(d)
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            return []
        out = []
        for name in names:
            if name == mine and not own:
                continue
            path = os.path.join(parent, name)
            try:
                st = os.lstat(path)
                if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                    continue
                found = live_tickets(path, prune=False)
            except OSError:
                continue
            out += [(name, t) for t in found if t.note is None]
        return out

    def held_across(self, my_wait, admitted=(), own=False, me=None):
        """#2624: why a job that has waited my_wait seconds must not start, or None: a job in another slice (own: in
        any slice) waited longer than it and past passLimitSeconds, and the machine's capacity rule or admit command
        refused it on its last look (hookNo; one its own slice's room holds is not held by others' jobs). As in the
        slice (decide: holding_helps), only while that helps it: while a queued job runs in some slice (admitted,
        and those of the other slices), whose end makes room. With none running the capacity rule's floor admits
        it (the first job always starts), so the hold never outlasts the jobs that run. A --first or --next
        reservation also holds older ordinary and CI callers. Slice-local sequence numbers cannot order two slices."""
        found = self.other_slices(own)
        if not (any(True for _ in admitted) or any(t.state != 'waiting' for _, t in found)):
            return None
        back = None
        for name, t in found:
            if t.state != 'waiting' or t.data.get('hookNo') is not True:
                continue
            if me and self.priority(t) > self.priority(me):
                continue
            if t.origin not in RESERVED and self.waited(t) <= my_wait:
                continue
            if me and me.origin == t.origin and t.origin in RESERVED:     # fixed times, with the slice breaking ties
                since = t.data.get('sinceMono')
                if not isinstance(since, (int, float)) or (since, name) >= (me.sinceMono, self.box.slice_name):
                    continue
            aged = self.aged(t)
            if aged:
                if back is None:        # #2742: what every running queued job of this user gives back
                    back = self.given_back(admitted) + sum(t.mb * MB for _, t in found if t.state != 'waiting')
                if me is not None and self.passes(t, list(admitted) + [o for _, o in found if o.state != 'waiting'],
                                                  me.mb * MB):
                    continue            # #2850: as in the slice (decide), me takes none of t's room
                if self.short_covered(t, back):
                    return f'{t.kind} ({t.mb} MB) in {name} {aged} for the machine\'s memory; nothing passes it'
        return None

    def aged(self, t):
        """#2742: why waiting ticket t is reserved, or None. Reserved: nothing passes it any more while that helps it
        (decide: holding_helps). It has waited passLimitSeconds, or passLimitJobs later jobs have passed it (its own
        count, 'passed' in its ticket: look()). #2886: never while its capacity check gives an error instead of an
        answer (checkError in its ticket): nobody knows what it waits for, and its own kit may be the cause."""
        if t.data.get('checkError'):
            return None
        if t.origin == 'first':
            return 'is reserved by --first'
        if t.origin == 'next':
            return 'is reserved by --next'
        if self.waited(t) >= self.cfg['passLimitSeconds']:
            return 'has waited past the pass limit'
        n = t.data.get('passed')
        if type(n) is int and n >= self.cfg['passLimitJobs']:
            return f'was passed {n} time{"s" if n != 1 else ""} (passLimitJobs {self.cfg["passLimitJobs"]})'
        return None

    def given_back(self, admitted):
        """#2742: at most what the end of the admitted jobs gives back to the machine: each its reservation, or its use
        (with its containers) when that is more. A hold's containers run on after it (#2467): only the rest."""
        back = 0
        for t in admitted:
            scope = t.data.get('scope')
            used, outside = self.box.scope_used(scope) or 0, self.box.containers_used(scope)
            back += max(t.mb * MB - outside, used) if t.data.get('hold') is True else max(t.mb * MB, used + outside)
        return back

    def passes(self, t, admitted, mine, spare=None):
        """#2850, mode real: whether a later job that takes `mine` bytes may start past reserved ticket t without
        delaying it. A job that queued before t is a predecessor even if it started while t waited.
        Later arrivals can never join the set of predecessors.
        The bound: t still fits once every other admitted job has ended, with its
        passers and me still running: by the queue's figures (spare: the room t leaves once every admitted job has
        ended; None: not known, so not checked) and by the capacity rule's (what t was found short of, capShortMb, and
        the charge of each passer admitted after that figure, must come back from the others alone). So passers only ever take room t could not use before those jobs end, and t
        starts no later than they end: they are a fixed set, and every later job is a passer. Never past a --first
        or --next job, past one refused with no figure (the admit command), or in another mode."""
        if not self.cfg.get('modeReal') or t.origin in RESERVED:
            return False
        since = t.data.get('since')
        if type(since) not in (int, float):
            return False
        short = t.data.get('capShortMb')
        at = t.data.get('shortAt')
        # A predecessor starting after a capacity quote did not contribute to its shortfall. Never count
        # its exit against that quote. Older tickets without a quote time keep the arrival cutoff.
        cutoff = (at if type(at) in (int, float) else since) if type(short) is int and short > 0 else None
        before = [o for o in admitted if o.note is None and o.before(t)
                  and type(o.data.get('admittedAt')) in (int, float)
                  and (cutoff is None or o.data['admittedAt'] < cutoff)]
        passers = [o for o in admitted if o not in before]
        if spare is not None and self.given_back(passers) + mine > spare:
            return False
        if type(short) is int and short > 0:
            # passers admitted after t's last figure (or with no time to tell) are not in it yet: their charge too
            late = sum(o.mb * MB for o in passers if not (type(at) in (int, float) and type(
                o.data.get('admittedAt')) in (int, float) and o.data['admittedAt'] < at))
            return self.release_of(before, t.slice_name) >= short * MB + late + mine
        return t.data.get('hookNo') is not True and spare is not None

    def short_covered(self, t, back):
        """#2742: can `back` bytes (what running queued jobs give back when they end) make the room the capacity rule
        found short for t on its last look (capShortMb in its ticket)? A big job waited on the machine's memory, which
        agents outside the queue held: holding the queue for it helped nobody, and seven smaller jobs that fitted waited
        half an hour behind it. No figure (the admit command refused it, a ticket of an older kit, no capacity check):
        True, the queue's own figures decide alone."""
        short = t.data.get('capShortMb')
        return type(short) is not int or short <= 0 or back >= short * MB

    def create(self, kind, mb, scope, cmd, step=None, origin=None):
        live = self.tickets()
        seq = max([t.seq for t in live], default=0) + 1
        name = f't-{seq}-{os.getpid()}.json'
        path = os.path.join(self.box.queue_dir, name)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = {'v': VERSION, 'kind': kind, 'mb': mb, 'pid': os.getpid(), 'seq': seq, 'since': self.now(),
                'sinceMono': self.monotonic(), 'state': 'waiting', 'admittedAt': None, 'scope': scope, 'cmd': cmd,
                'kit': KIT}             # #2886: heavy queue, heavy facts and the self-check name an older kit's
        if step is not None:
            data['step'] = step
        if origin in ('first', 'ci'):      # v1 readers ignore an origin they don't know
            data['origin'] = origin
        elif origin == 'next':      # #3132: an older heavy knows no `next` and ranks the job with CI, by arrival
            data.update(origin='ci', next=True)
        if self.tiny != 'off':
            data.update(ticketId=os.urandom(16).hex(), tinyMode=self.tiny)
            # Issue one credit only at creation. Never recreate it on a missing or damaged file.
            try:
                _replace(self.credit(name), json.dumps({'id': data['ticketId']}))
            except OSError:
                pass
        t = Ticket(name, data, fd)
        t.slice_name = self.box.slice_name
        self.write(t)
        return t

    def write(self, t):
        raw = json.dumps(t.data, sort_keys=True).encode()
        os.ftruncate(t.fd, 0)
        os.pwrite(t.fd, raw, 0)

    def credit(self, name):
        return os.path.join(self.box.queue_dir, 'tiny-' + name)

    def trace(self, t, event, **fields):
        if self.tiny == 'off' or not t.data.get('ticketId'):
            return
        try:
            if self.record_sample is None:
                self.record_sample = kit_load.load('heavy_facts', 'lib/heavy_facts.py', __file__).record_sample
            self.record_sample(os.path.join(self.box.state_dir, 'tiny-passes.jsonl'),
                               dict(event=event, mode=self.tiny, at=self.now(), mono=self.monotonic(),
                                    id=t.ticketId, **fields), make_state=True)
        except (OSError, ImportError, ValueError):
            pass                        # a broken recorder never changes the ordinary decision

    # ----- the decision -----

    def ending(self, t):
        """The owner alone writes its ticket. Append the field in one write without a lock wait or truncation
        during signal handling. From here on a mark cannot start or shorten cleanup."""
        if t.data.get('ending'):
            return
        t.data['ending'] = True
        try:
            os.pwrite(t.fd, json.dumps(t.data, sort_keys=True).encode(), 0)
        except OSError as e:
            self.out(f'cannot note the end of {t.kind}: {e}')

    def requested(self, t):
        return stop_requests(self.box.queue_dir).get(t.name) == stop_key(t)

    def request_stops(self, me, readings, shortages, capacity_short):
        """Under the queue lock, at the head only. Never count an unused promise as memory freed."""
        slice_short, machine_short, alone = shortages
        capacity_short *= MB
        marks = stop_requests(self.box.queue_dir)
        pending, candidates = {}, []
        for t, scope, total in readings:
            if t.data.get('ending') is True or marks.get(t.name) == stop_key(t):
                # Once marked, the ticket will also release its unused debt. As its scope shrinks, the
                # corresponding rise in owed must not trigger another stop while cleanup finishes.
                debt = max(0, t.mb * MB - total)
                slice_short -= scope + (0 if alone else debt)
                machine_short -= total + debt
                capacity_short -= total
                if not t.data.get('ending'):
                    pending[t.name] = stop_key(t)
            elif (t.data.get('restartable') is True and t.origin == 'other'
                  and isinstance(t.data.get('scope'), str) and SCOPE_NAME_RE.match(t.scope)
                  and isinstance(t.data.get('cmd'), str) and restartable(self.cfg, t.kind, t.cmd)
                  and type(t.data.get('sinceMono')) in (int, float) and total > 0):
                candidates.append((t, scope, total))
            elif alone:
                return
        machine_short = max(machine_short, capacity_short)
        if alone:
            if sum(x[1] for x in candidates) < slice_short or sum(x[2] for x in candidates) < machine_short:
                return
            chosen = [x[0] for x in candidates]
        else:
            chosen = fewest(candidates, slice_short, machine_short)
        if chosen:
            pending.update((t.name, stop_key(t)) for t in chosen)
            raw = json.dumps(pending)
            if len(raw) > 65536:        # queue_note's read limit
                return
            _replace(os.path.join(self.box.queue_dir, 'stops.json'), raw)
            self.out(f'{me.kind} requests a restart of ' + ', '.join(t.kind for t in chosen))

    def release_of(self, admitted, waiter_slice=None):
        """Credit only measured use and debt still charged. A passer still costs its full reservation."""
        if not self.cfg.get('modeReal'):
            return self.given_back(admitted)
        return sum(self.use_of(admitted, verified=True, waiter_slice=waiter_slice))

    def use_of(self, admitted, readings=None, verified=False, waiter_slice=None):
        """(owed, used, outside): for the admitted jobs, the part of their reservations not used yet, what their
        scopes use now, and what their labelled containers use now (outside the slice: #2698), which comes back when
        they end: not a hold's, which run on (#2467)."""
        owed = used_now = outside_now = 0
        for t in admitted:
            scope = t.data.get('scope')
            box = self.box.for_slice(t.slice_name) if verified else self.box
            if verified and (box is None or not isinstance(scope, str) or not SCOPE_NAME_RE.match(scope)):
                continue
            measured = box.scope_used(scope)
            if verified and measured is None:
                continue
            used = measured or 0
            outside = box.containers_used(scope)
            if readings is not None:
                readings.append((t, used, used + outside))
            # Facts charges this user's unused bookings only in the asking slice. Across slices
            # the measured bytes still come back, but the waiter never paid the debt.
            if not verified or t.slice_name == (waiter_slice or self.box.slice_name):
                owed += self.still_owed(t, measured, outside)
            used_now += used
            outside_now += 0 if t.data.get('hold') is True else outside
        return owed, used_now, outside_now

    def owed(self, admitted):
        return self.use_of(admitted)[0]

    def gives_way(self, t):
        """#2850, mode real (modeReal): whether admitted job t, marked --restartable for a kind in restartableKinds,
        gives way now because the machine's memory is tight: MemAvailable below the capacity rule's margin (tight_mb)
        for TIGHT_SECONDS without a break, and t the newest admitted restartable job of this user's queues (every
        slice; one already ending still counts, so the next one waits for the room that one frees). It then restarts as
        for --first: requeued, and admitted again once there is room. A job that is not restartable is never stopped
        here; the margin, the pressure level and earlyoom stay as they are."""
        if not self.cfg.get('modeReal') or t.data.get('restartable') is not True \
                or not restartable(self.cfg, t.kind, t.data.get('cmd') or ''):
            return False
        mem = meminfo_figures(self.box.meminfo)
        avail, margin = mem.get('MemAvailable'), tight_mb(mem)
        if avail is None or margin is None or avail >= margin * MB:
            self.tight_since = None
            return False
        now = self.monotonic()
        if self.tight_since is None:
            self.tight_since = now
        if now - self.tight_since < TIGHT_SECONDS:
            return False
        mine = (t.data.get('admittedAt'), os.path.basename(self.box.queue_dir), t.name)
        rival = [(o.data.get('admittedAt'), name, o.name) for name, o in self.other_slices(own=True)
                 if o.state == 'admitted' and o.data.get('restartable') is True
                 and type(o.data.get('admittedAt')) in (int, float)]
        return type(mine[0]) in (int, float) and all(r <= mine for r in rival)

    def still_owed(self, t, used, outside):
        """The bytes admitted job t still holds of its reservation: what it has not used yet; in mode real (modeReal,
        #2850) at most what it can still grow by its measured history (job_owes), as in the capacity rule."""
        if used is None:       # admitted before scope creation: no basis for a growth prediction
            return max(0, t.mb * MB - outside)
        debt = max(0, t.mb * MB - used - outside)
        if not debt or not self.cfg.get('modeReal'):
            return debt
        try:
            owes = job_owes(self.box.state_dir, t.data, (used + outside) / MB, self.now(), outside == 0)
        except Exception:       # never a traceback in the queue's own check: the whole debt, as before
            return debt
        return debt if owes is None else min(debt, owes * MB)

    def priority(self, t):
        """--first, --next (#3132), then CI and jobs old enough to compete with it (#2673), then ordinary arrivals.
        With ciFirstSeconds 0 the last two groups are one. Pre-origin tickets are ordinary arrivals."""
        if t.origin == 'first':
            return 0
        if t.origin == 'next':
            return 1
        limit = self.cfg['ciFirstSeconds']
        if not limit or t.origin == 'ci' or self.waited(t) >= limit:
            return 2
        return 3

    def rank(self, t):
        return self.priority(t), t.seq

    def waited(self, t):
        """How long ticket t has waited, on the monotonic clock (a wall clock step does not move the pass limit)."""
        mono = t.data.get('sinceMono')
        if isinstance(mono, (int, float)) and not isinstance(mono, bool):
            return self.monotonic() - mono
        return self.now() - t.since

    def decide(self, me, live, facts, readings=None, trial=None):
        """(admit?, reason, figures) for ticket `me` among the live tickets, by the queue's own rule (the admit
        command, when there is one, is asked after this)."""
        cfg = self.cfg
        admitted = [t for t in live if t.state != 'waiting']
        waiting = [t for t in live if t.state == 'waiting']
        owed, admitted_used, admitted_outside = self.use_of(admitted, readings)
        budget, used, avail = facts['budget'], facts['used'], facts['avail']
        headroom, reserve = cfg['headroomMb'] * MB, cfg['vmReserveMb'] * MB
        slice_room = budget - used - owed
        box_room = None if avail is None else avail - reserve - owed
        room = slice_room if box_room is None else min(slice_room, box_room)
        # the room once every admitted queued job has ended (their use and what they still owe come back; heavy
        # removes their labelled containers then, whose memory is outside the slice)
        room_after = budget - max(0, used - admitted_used)
        if avail is not None:
            room_after = min(room_after, avail + admitted_used + admitted_outside - reserve)
        used_after = max(0, used - admitted_used)
        fig = {'budgetMb': _mb(budget), 'usedMb': _mb(used), 'owedMb': _mb(owed), 'roomMb': int(room // MB),
               'availMb': None if avail is None else _mb(avail),
               'because': 'queue'}      # why not, in one word for the wait log: its place, unless said below
        ahead = [t for t in waiting if self.rank(t) < self.rank(me)]
        ahead.sort(key=self.rank)      # assign shares and class places in the same order as admission
        fig['position'], fig['waiting'] = len(ahead) + 1, len(waiting)
        if facts['full10'] > cfg['pressureFull10'] or facts['some60'] > cfg['pressureSome60']:
            fig['because'] = 'pressure'
            return False, (f'the slice is under memory pressure (full avg10 {facts["full10"]:.1f}%, '
                           f'some avg60 {facts["some60"]:.1f}%)'), fig
        # Low swap alone is cold pages of idle processes (swapped out once, never touched again): it holds jobs
        # only while the whole machine waits for memory (12-13: 214 MB of swap free beside 22 GB available held CI
        # an hour; 12-18: full swap held every job for 1 GB of available memory beside 12 GB available and ~1 %
        # pressure). The job's own room in MemAvailable is the box check above, with no swap extra on top.
        # Swap is a machine-wide state: the slice's own pressure (the brake above) says nothing about other slices
        # swapping hard, so the machine's level counts here: the capacity rule's, the one t3-capacity reports (one
        # rule: never limits of heavy's own), so it holds with capacityCheck false too. A level that cannot be read
        # waits (a wrong admit is the worst outcome). A figure missing from meminfo is never a silent pass.
        swap_total, swap_free = facts.get('swapTotal'), facts.get('swapFree')
        floor = cfg['swapFreeMinMb'] * MB
        low = None
        if floor and swap_total != 0:       # SwapTotal 0: a machine without swap; missing: unknown, so checked
            if swap_free is None:
                fig['because'] = 'unknown'
                return False, 'swap free unknown (no SwapFree figure in meminfo): cannot tell free swap', fig
            if swap_free < floor:
                low = f'swap free {_mb(swap_free)} MB is under swapFreeMinMb {cfg["swapFreeMinMb"]} MB'
                if box_room is None:
                    fig['because'] = 'unknown'
                    return False, f'{low} and available memory is unknown (no MemAvailable figure in meminfo)', fig

        def admit(reason):
            """An admit by the queue's own rule. With low swap it names it (fig 'swapLow'): look() then asks the level,
            so only a job that would start asks it, never each waiter on each look while swap stays low for hours."""
            if low is not None:
                fig['swapLow'] = low
            return True, reason, fig

        def need(t):
            return min(t.mb * MB, budget)

        taken = {}                  # class -> its jobs that run, then also the ones ahead that take a place
        for t in admitted:
            c = class_of(cfg, t.kind)[0]
            if c:
                taken[c] = taken.get(c, 0) + 1

        def class_full(t):
            c, spec = class_of(cfg, t.kind)
            return bool(c and spec.get('maxJobs', 0) and taken.get(c, 0) >= spec['maxJobs'])

        def shares_capped_class(t):
            c, spec = class_of(cfg, t.kind)
            return c and spec.get('maxJobs') and c == class_of(cfg, me.kind)[0]

        def alone_fits(t, shares):
            """A job larger than the budget: nothing else admitted or ahead of it, the slice near empty, and the
            machine has the whole budget free."""
            return (not admitted and not shares and used <= headroom
                    and (box_room is None or need(t) <= box_room))

        def holding_helps(t, shares):
            """Nothing passes t only while that helps it: queued jobs run, or are about to (the ones ahead of it that
            fit), and t fits once they have all ended, by the queue's figures and (#2742) by the capacity rule's that
            refused it. A job that cannot fit even then does not hold the queue."""
            if not admitted and not shares:
                return False
            if t.data.get('hookNo') is True and not self.short_covered(t, self.given_back(admitted) + shares + sum(
                    o.mb * MB for _, o in self.other_slices() if o.state != 'waiting')):
                return False
            if t.mb * MB > budget:
                return used_after <= headroom and (avail is None or need(t) <= avail + admitted_used - reserve)
            return need(t) <= room_after

        shares = 0
        for t in ahead:
            if class_full(t):
                continue            # it waits for a job of its class to end: it keeps no room and holds nobody
            # a waiter the admit command refused on its last look does not take its room on its next one either:
            # it gets no share and holds the queue only by the pass limit, as any waiter that does not fit
            refused = t.data.get('hookNo') is True
            fits = alone_fits(t, shares) if t.mb * MB > budget else need(t) <= room - shares
            if refused and not admitted and fits and self.yields(me, t):
                return False, f'{t.kind} ({t.mb} MB) goes first: no job runs', fig
            if t.mb * MB > budget:
                if not refused and alone_fits(t, shares):
                    return False, f'{t.kind} ({t.mb} MB, larger than the budget) is first and runs alone', fig
            elif not refused and need(t) <= room - shares:
                shares += need(t)       # its share: it takes it on its own next look
                c = class_of(cfg, t.kind)[0]
                if c:
                    taken[c] = taken.get(c, 0) + 1  # ahead: it takes a place of its class
                continue
            aged = self.aged(t)
            if (aged and trial is None and t.mb * MB <= budget and not shares_capped_class(t)
                    and holding_helps(t, shares) and self.passes(t, admitted, need(me) + shares, room_after - need(t))):
                continue            # #2850: me fits now and takes no room t gets once the jobs before it end
            if aged and holding_helps(t, shares):
                if trial is None:
                    if self.tiny != 'off' and me.mb <= TINY_MB:
                        fig['blockedBy'] = t.data.get('ticketId')
                        fig['sharesMb'] = _mb(shares)
                    return False, f'{t.kind} ({t.mb} MB) {aged}; nothing passes it', fig
                # A second walk for tiny jobs only. Keep assigning all earlier shares and class places.
                # No credit for those shares, other slices, or a previous pass when proving room.
                if (t.origin in RESERVED or need(t) + TINY_CHARGE_MB * MB > room_after
                        or shares_capped_class(t)):
                    return False, 'reservation needs its room or class', fig
                if refused:
                    short = t.data.get('capShortMb')
                    if (type(short) is not int or short <= 0 or t.data.get('tinyBudget') is not True
                            or (short + TINY_CHARGE_MB) * MB > self.release_of(admitted)):
                        return False, 'reservation needs its capacity', fig
                trial.append(t)
        if trial is not None:
            fig['sharesMb'] = _mb(shares)
        fig['roomMb'] = int((room - shares) // MB)
        across = self.held_across(self.waited(me), admitted, me=me)
        if across:
            return False, across, fig
        if class_full(me):
            c, spec = class_of(cfg, me.kind)
            fig['because'] = 'class'
            return False, (f'class {c}: {taken[c]} of maxJobs {spec["maxJobs"]} jobs run or go first; it waits for '
                           f'one to end'), fig
        if readings and not ahead and box_room is not None:
            alone = me.mb * MB > budget
            fig['shortages'] = (used - headroom if alone else need(me) - slice_room, need(me) - box_room, alone)
            if low is not None:
                fig['swapLow'] = low
        if me.mb * MB > budget:
            if alone_fits(me, shares):
                return admit('larger than the budget: runs alone')
            fig['because'] = 'memory'
            return False, (f'{me.mb} MB is larger than the budget ({fig["budgetMb"]} MB): it runs alone once it is '
                           f'first, nothing else runs, the slice is near empty and the machine has the budget free'), fig
        if need(me) <= room - shares:
            return admit('fits')
        fig['because'] = 'memory' if need(me) > room else 'queue'   # room that jobs ahead take: its place
        # #2732: which limit holds it, the slice's own budget or the memory the whole machine has left
        held = f'{self.box.slice_name} budget' if box_room is None or slice_room <= box_room else \
            "the machine's available memory"
        why = f'needs {me.mb} MB, room {max(0, fig["roomMb"])} MB (held by {held})'
        return False, why, fig

    def yields(self, me, t):
        """No job runs and t, ahead of me, was refused: does me let it go first? t was refused beside a job that has
        ended, or is only held after that (heavy_facts.hold), while me may not have been asked at all and would pass
        it each time. Not once t was refused with no job running (idleNo: it does not fit now), and at most
        YIELD_SECONDS (its process may be stopped)."""
        if t.data.get('idleNo') is True:
            return False
        now = self.monotonic()
        return now - self.yielding.setdefault((me.name, t.name), now) < YIELD_SECONDS

    def ask_hook(self, mb):
        """(admit?, reason) from the machine's admit command; no command means yes."""
        argv = self.cfg.get('admitCommand') or []
        if not argv:
            return True, 'fits'
        if not runnable(argv[0]):
            raise Refused(f'heavy.queue.admitCommand: {argv[0]} is not a program this user can run, so this job '
                          f'cannot be checked; not running it (fix the program or remove the setting)')
        code, line = self.hook([w.replace('{mb}', str(mb)) for w in argv], self.cfg['admitTimeoutSeconds'])
        if code == 0:
            return True, 'fits, and the admit command says yes'
        what = f'exit {code}' if code is not None else line
        detail = f': {line}' if code is not None and line else ''
        return False, f'the admit command says not now ({what}{detail})'

    def ask_capacity(self, kind, mb, step=None):
        """(admit?, reason, (level, why)) from the machine's capacity rule (#866: heavy checks it itself, so a job
        started right after a NOT OK still waits), for a job of this kind, reservation and step (#2650: a step that has
        learned is charged its own peak there, as here). Anything but a clear "free" is not now: busy, no answer, a
        broken answer. The level is the one in that same answer (None: unknown); no capacity check: None, nothing asked.
        #2742: a check may answer a 4th item, the MB it found short (its cost less its free memory; None: not known):
        kept as self.short for look(). A sixth item identifies a budget refusal for restart planning, an eighth is the
        refusal in one word (self.because, for the wait log). #2886: a check that gave an error instead of an answer
        (the word 'error', or the check raised) is kept as self.check_error."""
        self.memory, self.because, self.check_error = {}, None, None
        self.short = self.trial_only = None
        self.capacity_memory = False
        if self.capacity is None:
            return True, 'fits', None
        try:
            answer = self.capacity(kind, mb, step)
            ok, why, level = answer[:3]
            short = answer[3] if len(answer) > 3 else None
            if len(answer) > 4 and type(answer[4]) is bool:
                self.trial_only = answer[4]
            if len(answer) > 6 and isinstance(answer[6], dict):
                self.memory = answer[6]
            self.because = answer[7] if len(answer) > 7 else None
            self.short = short if type(short) is int and short > 0 else None
            self.capacity_memory = level == 'ok' and (len(answer) < 6 or answer[5] is True)
        except Exception as e:          # the check itself failed: never a yes
            ok, why, level, self.because = False, f'{e.__class__.__name__}: {e}', None, 'error'
        if ok is not True and self.because == 'error':
            self.check_error = _printable(why, CHECK_ERROR_MAX)
        if ok is not True:
            return False, f'the capacity check says not now ({why})', None
        return True, 'fits', (level, why)

    def swap_level(self, low, answer):
        """(admit?, reason) of a job the queue admits while swap is low (decide: fig 'swapLow'): only at the capacity
        rule's level ok. answer: (level, why) from the capacity check's own answer, so a start runs one `heavy facts`
        under the lock, not two; None (capacityCheck off): the box's reader. Unknown waits: never ok."""
        level, why = self.box.machine_level() if answer is None else self.box.known_level(*answer)
        if level is None:
            return False, (f'{low} and the machine memory pressure is unknown ({why}): cannot tell cold pages from '
                           f'swapping')
        if level != 'ok':
            return False, f'{low} and the machine memory pressure is {level} (the capacity rule)'
        return True, 'fits'

    def tiny_pass(self, me, live, facts, blocked):
        # Never probe a custom command. A run-alone job, --first, unknown state or a pass still
        # outstanding anywhere in this slice closes the exception.
        if (self.cfg.get('admitCommand') or not any(t.state != 'waiting' for t in live)
                or any(t.origin == 'first' or t.data.get('tinyMode') != self.tiny or not t.data.get('ticketId')
                       or t.data.get('tinyClaim') or t.mb * MB > facts['budget'] for t in live)):
            return False
        held = []
        fits, _, fig = self.decide(me, live, facts, trial=held)
        if not fits or not held or held[0].ticketId != blocked or fig.get('swapLow'):
            return False
        if any(queue_note(self.credit(t.name)).get('id') != t.ticketId for t in held):
            return False
        if self.cfg.get('capacityCheck', True) and self.capacity is None:
            return False
        if self.capacity is not None:
            # A slice-blocked job may never have asked the capacity rule. Only on mode may
            # fetch its price. A log proposal needs a real budget quote for every waiter.
            prices, quoted = [], {}
            end = self.monotonic() + LEVEL_SECONDS  # one facts timeout across all speculative prices
            for t in held:
                if t.data.get('hookNo') is True:
                    if t.data.get('tinyRoom') is not True:
                        return False
                    price = t.data.get('tinyCost')
                elif self.tiny == 'on':
                    try:
                        key = (t.kind, t.mb, t.data.get('step'))
                        if key not in quoted:
                            remaining = end - self.monotonic()
                            if remaining <= 0:
                                return False
                            quoted[key] = self.capacity.price(*key, timeout=remaining)
                        price = quoted[key]
                    except (
                        AttributeError,
                        ImportError,
                        KeyError,
                        OSError,
                        TypeError,
                        ValueError,
                        subprocess.SubprocessError,
                    ):  # no read-only price available
                        return False
                else:
                    return False
                if type(price) is not int or price <= 0:
                    return False
                prices.append(max(price, t.mb))
            if self.tiny == 'on':
                ok, _, level = self.ask_capacity(me.kind, me.mb, me.data.get('step'))
                cost, free = self.memory.get('costMb'), self.memory.get('freeMb')
                if (not ok or level[0] != 'ok' or type(cost) is not int or not 0 < cost <= TINY_CHARGE_MB
                        or type(free) is not int or free < TINY_CHARGE_MB):
                    return False
                back = self.release_of([t for t in live if t.state != 'waiting']) // MB
                if max(prices) + TINY_CHARGE_MB > free + back:
                    return False
        # Under the normal queue lock, before admission. A crash or partial write can only lose a pass.
        try:
            for t in held:
                os.unlink(self.credit(t.name))
        except OSError:
            return False
        me.data['tinyClaim'] = True
        self.write(me)
        self.trace(me, 'pass', held=[t.ticketId for t in held], roomMb=fig['roomMb'], blockedBy=blocked,
                   order=[t.ticketId for t in sorted(live, key=self.rank) if t.state == 'waiting'],
                   running=[t.ticketId for t in live if t.state != 'waiting'],
                   sharesMb=fig['sharesMb'], full10=facts['full10'], some60=facts['some60'],
                   classes=self.cfg.get('classes'), capacity=bool(self.capacity),
                   shortMb=[t.data.get('capShortMb') for t in held])
        return self.tiny == 'on'

    def look(self, t, stop_until=None):
        """One look for waiting ticket t (under the lock): the queue's rule, the machine's capacity rule, then the
        admit command. Whether one of the last two refused it goes into its ticket (hookNo), so the jobs behind it do
        not keep its room for it; whether that was with no job running and no mere hold, too (idleNo: yields)."""
        live = self.tickets()
        idle = all(o.state == 'waiting' for o in live)
        if not idle:
            self.yielding.clear()
        # #2742: a later job admitted while t waits has passed it (one CI job that ranks ahead of t has not); counted
        # once each, by t's own heavy (the only writer of its ticket), seen within one poll of its admission
        passers = self.passers.setdefault(t.name, set())
        passers.update(o.name for o in live if o.state != 'waiting' and o.note is None and o.seq > t.seq
                       and self.rank(o) > self.rank(t))
        plan = (stop_until is not None and t.origin == 'first' and self.cfg.get('restartableKinds')
                and any(o.data.get('restartable') is True and o.state == 'admitted' for o in live))
        readings = [] if plan else None
        facts = self.box.facts(self.cfg)
        self.memory = {}
        self.trial_only = None
        ok, why, fig = self.decide(t, live, facts, readings)
        shortages = fig.pop('shortages', None)
        because = fig.pop('because', None)
        refused = False
        short = None
        self.check_error = None
        if ok or (shortages and self.monotonic() < stop_until):
            free, reason, level = self.ask_capacity(t.kind, t.mb, t.data.get('step'))
            if shortages and (not ok or not free) and self.monotonic() < stop_until:
                # A pressure, CPU, hook or unknown refusal cannot be cured by freeing memory.
                memory = self.short if not free and self.capacity_memory and HELD not in reason else None
                if (free or memory) and (not fig.get('swapLow') or self.swap_level(fig['swapLow'], level)[0]):
                    self.stop_pending()
                    self.request_stops(t, readings, shortages, memory or 0)
            if ok:
                ok, why = free, reason
                refused = not ok
                because = self.because or 'unknown'
                short = self.short if refused else None
                if ok and fig.get('swapLow'):   # the queue's own rule, as the room: not a refusal (hookNo)
                    ok, why = self.swap_level(fig['swapLow'], level)
                    because = 'pressure'
                if ok:
                    ok, why = self.ask_hook(t.mb)
                    refused, because = not ok, 'command'
        blocked = fig.pop('blockedBy', None)
        if blocked and blocked != self.last_block:
            self.trace(t, 'blocked', blockedBy=blocked, sharesMb=fig['sharesMb'], full10=facts['full10'],
                       some60=facts['some60'], classes=self.cfg.get('classes'),
                       order=[o.data.get('ticketId') for o in sorted(live, key=self.rank) if o.state == 'waiting'])
        self.last_block = blocked
        if blocked and self.tiny_pass(t, live, facts, blocked):
            ok, why = True, 'fits beside the reservation'
        marks = {'hookNo': refused, 'idleNo': refused and idle and HELD not in why, 'capShortMb': short,
                 'passed': len(passers), 'checkError': self.check_error if refused else None}
        if short != t.data.get('capShortMb'):
            marks['shortAt'] = self.now()       # #2850 (passes): the jobs admitted after this are not in that figure
        if self.tiny != 'off':
            budget = bool(short and self.capacity_memory and HELD not in why)
            free = self.memory.get('freeMb')
            cost = self.memory.get('costMb')
            marks.update(tinyBudget=budget and type(cost) is int and cost > 0,
                         tinyCost=cost if budget and type(cost) is int else 0,
                         tinyRoom=budget and type(free) is int and free >= TINY_CHARGE_MB)
        if any(t.data.get(k, None if k in ('capShortMb', 'checkError') else 0 if k == 'passed' else False) != v
               for k, v in marks.items()):
            t.data.update(marks)
            self.write(t)
        fig['passed'], fig['reserved'] = len(passers), self.aged(t)
        self.because = None if ok else because
        return ok, why, fig

    def reservation(self, kind, start_mb, step=None):
        """reservation() for this queue's slice: a learned value stays at most the budget minus vmReserveMb."""
        cap = self.box.facts(self.cfg)['budget'] // MB - self.cfg['vmReserveMb']
        start_mb = (class_of(self.cfg, kind)[1] or {}).get('mb') or start_mb     # the machine's figure first
        return reservation(kind, start_mb, self.box.state_dir, self.out, cap_mb=cap, step=step,
                           max_percent=learned_max_percent(), booking=self.cfg.get('booking', BOOKINGS[0]))

    def hold_reservation(self, kind, mb, containers):
        """hold_reservation() from this user's peaks.json: (MB, how, the key its start is learned under)."""
        step = hold_step(mb, containers)
        runs = ((read_steps(self.box.state_dir, self.out).get(kind) or {}).get(step) or {}).get('runs', [])
        cap = self.box.facts(self.cfg)['budget'] // MB - self.cfg['vmReserveMb']
        return (*hold_reservation(mb, runs, cap, learned_min_percent(), learned_max_percent()), step)

    # ----- waiting -----

    def enter(self, kind, mb, scope, cmd, wait_s, keep_blocked=False, step=None, stall_s=None, alert=None,
              origin=None, restart=False, hold=False, containers=None):
        """Wait until the job fits; returns its held Ticket. Raises GaveUp after wait_s (or after stall_s without
        improvement in queue position or available room by at least STALL_ROOM_MB), Stopped on INT/TERM/HUP.
        The stop signals stay blocked the whole time and are only taken in pause(), so no signal can land between
        taking a lock and keeping its fd. keep_blocked: once admitted they stay blocked (heavy takes them itself,
        so a Ctrl-C just after the admission is no traceback); every other end restores the mask. alert: as in
        capacity_wait, a wait with no end sends one alert after STUCK_ALERT seconds (outside the lock) and goes on.
        origin: 'first' for --first, 'next' for --next, 'ci' for other CI jobs (bin/heavy ci_origin), else None."""
        sigs = [s for s in STOP_SIGS if signal.getsignal(s) != signal.SIG_IGN]
        old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, sigs)
        self.sigs = sigs
        start = self.monotonic()
        wait_limit = min(wait_s, stall_s) if stall_s is not None else wait_s
        lock_deadline = max(start + min(wait_limit, LOCK_STUCK), start + LOCK_MIN)
        t = why = None
        admitted = False
        self.refusals = Refusals(self.monotonic)
        progress_at = start
        stuck = StuckAlert(wait_s if stall_s is None else min(wait_s, stall_s), self.out, alert)
        try:
            with _Locked(self, lock_deadline):
                t = self.create(kind, mb, scope, cmd, step, origin)
            self.trace(t, 'wait', kind=kind, step=step, mb=mb, origin=t.origin)
            last, last_print = None, None
            best_pos = best_room = None
            while True:
                self.box.refresh()                      # may ask systemd: outside the lock
                until = min(start + wait_s, self.monotonic() + LOCK_STUCK)
                step_deadline = max(until, start + LOCK_MIN)
                if stall_s is not None:
                    step_deadline = max(min(until, progress_at + stall_s), start + LOCK_MIN)
                with _Locked(self, step_deadline):
                    stop_until = start + wait_s
                    if stall_s is not None:
                        stop_until = min(stop_until, progress_at + stall_s)
                    ok, why, fig = self.look(t, stop_until)
                    now = self.monotonic()
                    waited = now - start
                    self.refusals.look(self.because)
                    if ok:
                        self.stop_pending()             # a stop that came while deciding wins over the admission
                        t.data.update(state='admitted', admittedAt=self.now())
                        if hold:
                            t.data['hold'] = True
                            if containers:      # #2467: the label its containers carry (bin/heavy --containers)
                                t.data['containers'] = containers
                        if restart and not origin and restartable(self.cfg, kind, cmd):
                            t.data['restartable'] = True
                        self.write(t)
                        self.trace(t, 'start', spareMb=fig['roomMb'] - mb, costMb=self.memory.get('costMb'),
                                   freeMb=self.memory.get('freeMb'))
                        self.log(kind, mb, waited, 'admitted', origin=origin or 'other',
                                 trial_only=self.trial_only)
                        # said only after a look that said not now (#981): a slow first look is no wait, and a
                        # job that waited for nothing prints nothing of the queue's
                        if waited >= 1 and last is not None:
                            self.out(f'admitted {kind} ({mb} MB) after waiting {_dur(waited)} for memory')
                        admitted = True
                        return t
                    if best_pos is None or fig['position'] < best_pos:
                        best_pos, best_room, progress_at = fig['position'], fig['roomMb'], now
                    elif fig['roomMb'] >= best_room + STALL_ROOM_MB:
                        best_room, progress_at = fig['roomMb'], now
                    stalled = now - progress_at
                    if waited >= wait_s:
                        self.log(kind, mb, waited, 'gave-up', origin=origin or 'other')
                        whole = ''
                        if mb >= fig['budgetMb']:
                            whole = (f' (its reservation {mb} MB is not below the whole budget of {fig["budgetMb"]} '
                                     f'MB: it runs only when the slice is near empty; lower --mb or raise the '
                                     f"slice's memory.high)")
                        raise GaveUp(f'gave up after waiting {_dur(waited)} for memory: {kind} {why}{whole}')
                    if stall_s is not None and stalled >= stall_s:
                        self.log(kind, mb, waited, 'stalled', origin=origin or 'other')
                        whole = ''
                        if mb >= fig['budgetMb']:
                            whole = (f' (its reservation {mb} MB is not below the whole budget of {fig["budgetMb"]} '
                                     f'MB: it runs only when the slice is near empty; lower --mb or raise the '
                                     f"slice's memory.high)")
                        raise GaveUp(f'gave up after waiting {_dur(waited)} (stalled {_dur(stalled)} with no '
                                     f'progress in position or room): {kind} {why}{whole}')
                key = (why.split(',')[0].split('(')[0], fig['position'], fig['passed'], bool(fig['reserved']))
                if key != last or last_print is None or self.monotonic() - last_print >= PRINT_EVERY:
                    self.out(f'waiting for memory: {kind} {why} (budget {fig["budgetMb"]} MB, used '
                             f'{fig["usedMb"]}, reserved not yet used {fig["owedMb"]}, available '
                             f'{fig["availMb"]}); position {fig["position"]} of {fig["waiting"]}, waited '
                             f'{_dur(waited)}{passes_text(fig["passed"], fig["reserved"])}')
                    last, last_print = key, self.monotonic()
                    board_put(self.box.board, t, why, fig['passed'], fig['reserved'])   # #2732, #2742: all users
                stuck.check(waited, f'waiting for memory for {_dur(waited)}, not admitted yet: {kind} {why} '
                                    f'(reservation {mb} MB, budget {fig["budgetMb"]} MB)')
                rem = wait_s - waited
                if stall_s is not None:
                    rem = min(rem, stall_s - stalled)
                self.pause(min(self.cfg['pollSeconds'], max(0.0, rem) + 0.01))
        except Stopped:
            self.sigs = None                            # clean-up below waits without ending on a second signal
            try:
                with _Locked(self, self.monotonic() + STOP_LOCK_WAIT):
                    self.log(kind, mb, self.monotonic() - start, 'stopped', origin=origin or 'other')
            except Exception:
                pass
            release(self, t)
            raise
        except LockBusy as e:
            self.sigs = None
            release(self, t)
            now = self.monotonic()
            waited = now - start
            stalled = now - progress_at
            is_stalled = stall_s is not None and waited < wait_s and stalled >= stall_s
            self.refusals.look('lock')
            self.log(kind, mb, waited, 'stalled' if is_stalled else 'gave-up', origin=origin or 'other')
            how = f' (stalled {_dur(stalled)})' if is_stalled else ''
            text = lock_text(e, why and f'{kind} {why}')
            raise GaveUp(f'gave up after waiting {_dur(waited)}{how}: {text}') from None
        except BaseException:
            self.sigs = None
            release(self, t)
            raise
        finally:
            self.sigs = None
            board_drop(self.box.board)
            if not (admitted and keep_blocked):
                signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)

    # ----- wait log -----

    def log(self, kind, mb, waited, outcome, origin=None, trial_only=None):
        """One line per job in the wait log (heavy_history.append: no lock, no row is ever rewritten). origin: 'first',
        'next', 'ci' or 'other', so waits can be told apart (lines of kits before #2673 have none). Lines of kits
        before #2850 have no id, attempt, refused and lastRefusal."""
        d = self.box.state_dir
        try:
            private_folders(d)
            note = hist.append(os.path.join(d, 'waits.log'), {
                'at': _iso(self.now()), 'kind': kind, 'mb': mb, 'waitedS': round(waited, 1), 'outcome': outcome,
                **self.row, **(self.refusals.row() if self.refusals else {}), **({'origin': origin} if origin else {}),
                **({'trialOnly': trial_only} if trial_only is not None else {})})
            if note:
                self.out(note)
        except (OSError, ValueError) as e:
            self.out(f'could not write the wait log ({e})')


class Refusals:
    """What refused a waiting job, for its wait log row: per word (memory, pressure, cpu, cores, queue, class, count,
    hold, command, lock, error, unknown) the looks that ended with it and the seconds until the next look."""

    def __init__(self, monotonic):
        self.monotonic, self.found, self.last, self.at = monotonic, {}, None, None

    def look(self, word):
        """The answer of a look; None: not refused."""
        now = self.monotonic()
        if self.last is not None:
            self.found[self.last][1] += now - self.at
        if word is not None:
            self.found.setdefault(word, [0, 0.0])[0] += 1
        self.last, self.at = word, now

    def row(self):
        out = {}
        if self.last is not None:
            self.found[self.last][1] += self.monotonic() - self.at
            self.at = self.monotonic()
            out['lastRefusal'] = self.last          # it never got in
        if self.found:
            out['refused'] = {word: {'looks': n, 's': round(s, 1)} for word, (n, s) in self.found.items()}
        return out


class _Locked:
    """The queue lock until a deadline (monotonic)."""

    def __init__(self, queue, deadline):
        self.queue, self.deadline = queue, deadline

    def __enter__(self):
        self.queue.take(self.deadline)
        return self.queue

    def __exit__(self, *exc):
        self.queue.drop()


def lock_text(e, why):
    """#3132: why a wait ended while it tried for the queue lock (LockBusy e): the refusal of its last look, when it had
    one. The lock is held for seconds, so it is seldom what kept the job waiting."""
    return f'{why} (on its last look; since then {e})' if why else str(e)


def run_hook(argv, timeout):
    """(exit code, last output line) of the admit command; (None, why) when it could not run, did not answer in
    time, or exited but left a process that holds its output open (its whole process group is then killed). Its
    output is read with a deadline, never until an EOF that may not come. It gets no stdin and an open signal mask."""
    import select, subprocess
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             close_fds=True, start_new_session=True,
                             preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, []))
    except OSError as e:
        return None, f'cannot be run: {e.strerror or e}'

    def cut(why):
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.wait()
        return None, why

    fd, out = p.stdout.fileno(), b''
    deadline = time.monotonic() + timeout
    exited_at = None
    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                return cut(f'no answer in {timeout:g} s')
            if p.poll() is not None:
                exited_at = exited_at or now
                if now - exited_at >= HOOK_OUTPUT_GRACE:
                    return cut(f'exit {p.returncode}, but a process it started still holds its output open')
            if select.select([fd], [], [], min(0.1, deadline - now))[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                out = (out + chunk)[-65536:]
        try:
            p.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return cut(f'no answer in {timeout:g} s')
    finally:
        p.stdout.close()
    lines = [x.strip() for x in out.decode('utf-8', 'replace').splitlines() if x.strip()]
    return p.returncode, (lines[-1][:200] if lines else '')


class StuckAlert:
    """One alert for a wait with no end that lasts STUCK_ALERT seconds (#1892). A wait with an end (--wait, --stall)
    ends by itself with exit 76 and sends nothing."""

    def __init__(self, limit, out, alert=None):
        self.out, self.alert, self.armed = out, alert, limit == math.inf

    def check(self, waited, text):
        if not self.armed or waited < STUCK_ALERT:
            return
        self.armed = False
        sent, why = (self.alert or channel_alert)(f'heavy on {os.uname().nodename}: {text}; it keeps waiting')
        self.out('sent an alert: this wait has lasted ' + _dur(waited) if sent
                 else f'could not send an alert about this {_dur(waited)} wait ({why})')


def channel_alert(text, event='wait-stuck', run=subprocess.run):
    """Send `text` through the machine file's alert channel (fork-kit/common/alert.py, installed beside the kit):
    (sent, why). Never raises: an alert that cannot be sent is a line on stderr."""
    try:
        saved = sys.modules.get('machine_file')
        sys.modules['machine_file'] = machine_file      # alert.py imports it by that name
        try:
            alert = kit_load.load('fork_kit_alert', 'common/alert.py', __file__)
        finally:
            if saved is None:
                sys.modules.pop('machine_file', None)
            else:
                sys.modules['machine_file'] = saved
        section = alert.from_file(machine_file.read_file(optional=True))
        if section is None:
            return False, 'no alert channel in the machine file'
        done = run(section['command'], input=alert.redact(text), capture_output=True, text=True,
                   env=alert.environment('heavy', event), timeout=section['timeoutSeconds'])
        return (True, '') if done.returncode == 0 else (False, f'the alert command exited {done.returncode}')
    except Exception as e:      # noqa: BLE001 - an alert that cannot be sent never ends the wait
        return False, f'{type(e).__name__}: {e}'


def capacity_wait(check, limit, poll_s, out=say, monotonic=time.monotonic, sleep=None, lock=None, alert=None):
    """#866: a heavy job without --kind waits here until the machine's capacity rule says free (check() ->
    (free?, why); an error or anything but True is not free), asking every poll_s seconds and saying why when that
    changes and once a minute. Raises GaveUp after limit seconds, Stopped on INT/TERM/HUP (blocked meanwhile and taken
    only between asks, as in the queue). Returns the seconds waited.

    lock: the user's Queue: every ask is made under its queue lock, and a "free" returns with the lock still held, so
    two waiters (plain or queued) are admitted one at a time; the caller drops it once its job can be counted (its
    scope is there). The lock is tried until the wait ends (at least LOCK_MIN s), never blocking in flock; a waiter
    that is killed holding it loses it with its fd.

    alert: a wait with no end (limit inf) that has not fitted for STUCK_ALERT seconds is sent there once (alert(text)
    -> (sent, why); default channel_alert), and the wait goes on."""
    sigs = [s for s in STOP_SIGS if signal.getsignal(s) != signal.SIG_IGN]
    before = signal.pthread_sigmask(signal.SIG_BLOCK, sigs)
    start = monotonic()
    last = last_print = why = None
    held = False
    stuck = StuckAlert(limit, out, alert)
    try:
        while True:
            if lock is not None:
                lock.sigs = sigs                # a stop while trying for the lock ends the wait (Stopped)
                try:
                    lock.take(max(min(start + limit, monotonic() + LOCK_STUCK), start + LOCK_MIN))
                except LockBusy as e:
                    raise GaveUp(f'gave up after waiting {_dur(monotonic() - start)} for capacity: '
                                 f'{lock_text(e, why)}') from None
                finally:
                    lock.sigs = None
            across = None
            if lock is not None:        # #2624: nor does a job without --kind pass one that waited past the limit
                try:
                    across = lock.held_across(monotonic() - start, own=True)
                except Exception:
                    across = None
            if across:
                ok, why = False, across
            else:
                try:
                    ok, why = check()
                except Exception as e:
                    ok, why = False, f'{e.__class__.__name__}: {e}'
            waited = monotonic() - start
            if ok is True:
                if waited >= 1 and last is not None:    # only after an answer that was not free (#981): a slow
                    out(f'the capacity check says free after waiting {_dur(waited)}')     # first ask is no wait
                held = True
                return waited
            if lock is not None:
                lock.drop()
            if waited >= limit:
                raise GaveUp(f'gave up after waiting {_dur(waited)} for capacity: {why}')
            if why != last or last_print is None or monotonic() - last_print >= PRINT_EVERY:
                end = f' (of {_dur(limit)}, then exit {EXIT_GAVE_UP})' if limit < math.inf else ''
                out(f'waiting for capacity: {why}; waited {_dur(waited)}{end}')
                last, last_print = why, monotonic()
            stuck.check(waited, f'waiting for capacity for {_dur(waited)}, not free yet: {why}')
            seconds = max(0.0, min(poll_s, limit - waited + 0.01))
            if sleep is None:
                info = wait_signal(sigs, seconds) if sigs else time.sleep(seconds)
            else:                       # tests: a fake clock, then a look at what is pending
                sleep(seconds)
                info = wait_signal(sigs, 0) if sigs else None
            if info is not None:
                raise Stopped(info.si_signo)
    finally:
        if lock is not None and not held:
            lock.drop()
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def stopped_already():
    """Raise Stopped for an INT/TERM/HUP that is pending (blocked, as enter(keep_blocked=True) leaves them)."""
    sigs = [s for s in STOP_SIGS if signal.getsignal(s) != signal.SIG_IGN]
    info = wait_signal(sigs, 0) if sigs else None
    if info is not None:
        raise Stopped(info.si_signo)


def close(t):
    """Drop the ticket's flock (the file stays until the next look deletes it)."""
    if t is not None and t.fd is not None:
        fd, t.fd = t.fd, None
        os.close(fd)


def release(queue, t):
    """The job ended: delete the ticket and drop its flock. The delete needs no queue lock, so a slow admit command
    never delays it and leftovers that inherited the fd (HEAVY_KEEP=1) hold nothing: an unlink is atomic, and a look
    that opened the ticket just before still finds it held (counted once more at most). A crash skips this; the next
    look deletes the ticket instead."""
    if t is None or t.fd is None:
        return
    _unlink(os.path.join(queue.box.queue_dir, t.name))
    close(t)
    if t.data.get('ticketId'):
        queue.trace(t, 'end', ran=t.state == 'admitted')


class Starting:
    """#3367: a job without --kind that was admitted but whose scope is not there yet. It has no ticket, and systemd-run
    takes a moment (seconds on a busy machine) to make the scope, so until then `heavy facts` told every asker outside
    the queue lock (an agent start, t3-capacity) that no job ran. The note's name, s-<scope>, says which scope is
    coming; it is live while this heavy holds its flock (heavy_facts.starting), so one that was killed counts for
    nothing and the next job deletes it. Made only under the queue lock."""

    def __init__(self, queue_dir, scope):
        for name in os.listdir(queue_dir):
            if name.startswith('s-'):
                _drop_dead(os.path.join(queue_dir, name))
        self.path = os.path.join(queue_dir, f's-{scope}')
        new = self.path + '.new'            # a reader sees the note only once it is held
        self.fd = os.open(new, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.rename(new, self.path)
        except BaseException:
            _unlink(new)
            self.end()
            raise

    def end(self):
        """The scope can be counted, or the job has ended. Again: nothing."""
        fd, self.fd = self.fd, None
        if fd is not None:
            _unlink(self.path)
            os.close(fd)


def _drop_dead(path):
    """Delete a Starting note nobody holds any more (only under the queue lock)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        _unlink(path)
    except OSError:
        pass                                # held: that job is still starting
    finally:
        os.close(fd)


def _unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def live_tickets(d, prune):
    """The live tickets in queue folder d, in order. prune: delete the ones nobody holds any more (only under that
    folder's lock); else read only."""
    out = []
    for name in os.listdir(d):
        if prune and name.startswith('tiny-') and TICKET_RE.match(name[5:]):
            if not os.path.exists(os.path.join(d, name[5:])):
                _unlink(os.path.join(d, name))
            continue
        if not TICKET_RE.match(name):
            continue
        path = os.path.join(d, name)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        except OSError:          # a link or worse: not a ticket of ours
            if prune:
                _unlink(path)
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError as e:
                if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    raise
            else:                # nobody holds it: its process is gone
                if prune:
                    _unlink(path)
                continue
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                continue
            raw = os.read(fd, 65536)
        finally:
            os.close(fd)
        ticket = _parse(name, raw)
        ticket.slice_name = os.path.basename(d)    # queue identity comes from the folder, even for old tickets
        out.append(ticket)
    out.sort(key=lambda t: t.seq)
    return out


def held_for(queue_dir, scope):
    """`heavy reservation`: (the live ticket that holds memory for the job in `scope`, or None, and then why). Read only,
    without the lock. Only an admitted ticket a process still holds, of this version, that names the scope, in a
    folder only this user can change: anything else is no reservation, never a guess."""
    try:
        if not (own_folder(os.path.dirname(queue_dir)) and own_folder(queue_dir)):
            return None, 'the queue folder is not one that only this user can change'
        found = live_tickets(queue_dir, prune=False)
    except FileNotFoundError:
        return None, 'no queue folder: no queued job runs'
    except OSError as e:
        return None, f'the queue cannot be read ({e.strerror})'
    for t in found:
        if t.note is None and t.state == 'admitted' and t.data.get('scope') == scope:
            return t, None
    return None, '; '.join(['no live ticket names this scope'] + [t.note for t in found if t.note])


def _parse(name, raw):
    try:
        data = json.loads(raw.decode('utf-8'))
        if not isinstance(data, dict) or data.get('v') != VERSION:
            raise ValueError(f'version {data.get("v") if isinstance(data, dict) else "?"}')
        if not (isinstance(data.get('kind'), str) and type(data.get('mb')) is int and data['mb'] > 0
                and data.get('state') in ('waiting', 'admitted') and isinstance(data.get('since'), (int, float))):
            raise ValueError('fields')
        return Ticket(name, data)
    except (ValueError, UnicodeDecodeError) as e:
        note = f'ticket {name} cannot be read ({e}); counted as admitted at {DEFAULT_MB} MB'
        return Ticket(name, {'v': None, 'kind': '?', 'mb': DEFAULT_MB, 'state': 'admitted', 'since': 0,
                             'scope': None}, note=note)


def _dur(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f'{seconds}s'
    if seconds < 3600:
        return f'{seconds // 60}m{seconds % 60:02d}s'
    return f'{seconds // 3600}h{seconds % 3600 // 60:02d}m'


def _iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


TMP_RE = re.compile(r'^(peaks\.json|waits\.log|c-[A-Za-z0-9_.:@-]{1,200}\.scope\.json)\.([0-9]{1,10})\.tmp\Z')


def _replace(path, text):
    """Write a whole file by renaming a temporary one over it. The temporary file is removed when the write fails;
    one left by a writer that was killed is removed by the next writer (_drop_stale_tmp)."""
    _drop_stale_tmp(os.path.dirname(path))
    tmp = f'{path}.{os.getpid()}.tmp'
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, text.encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise


def _drop_stale_tmp(folder):
    """Temporary files of writers whose process is gone (killed half-way through a write)."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        m = TMP_RE.match(name)
        if not m or int(m.group(2)) == os.getpid():
            continue
        try:
            os.kill(int(m.group(2)), 0)
            continue                    # its writer still runs
        except ProcessLookupError:
            pass
        except OSError:
            continue                    # another user's pid: alive
        _unlink(os.path.join(folder, name))


# ---------- peaks ----------

def load_peaks(state_dir, out=say):
    """({kind: [mb, ...]}, {kind: {step: {'runs': [[mb, ok], ...], 'at': t}}}, whether the file may be written (not
    when a newer version wrote it)). A garbled step or run is left out (that step starts over from its kind's
    value); a file with no steps (an older heavy's) has none."""
    path = os.path.join(state_dir, 'peaks.json')
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}, {}, True
    except (OSError, ValueError) as e:
        out(f'{path} cannot be read ({e}); starting a new peak history')
        return {}, {}, True
    if not isinstance(data, dict) or not isinstance(data.get('kinds'), dict):
        out(f'{path} has an unknown shape; starting a new peak history')
        return {}, {}, True
    if data.get('v') != VERSION:
        if isinstance(data.get('v'), int) and data['v'] > VERSION:
            out(f'{path} was written by a newer heavy (v{data["v"]}); not learning from it or changing it')
            return {}, {}, False
        return {}, {}, True
    kinds = {}
    for k, runs in data['kinds'].items():
        if isinstance(k, str) and KIND_RE.match(k) and isinstance(runs, list):
            kinds[k] = [r for r in runs if type(r) is int and 0 < r <= MAX_PEAK_MB][-LEARN_KEEP:]
    steps = {}
    raw = data.get('steps')
    for k, mine in (raw.items() if isinstance(raw, dict) else ()):
        if not (isinstance(k, str) and KIND_RE.match(k) and isinstance(mine, dict)):
            continue
        for step, s in mine.items():
            if not (isinstance(step, str) and STEP_RE.match(step) and isinstance(s, dict)
                    and isinstance(s.get('runs'), list)):
                continue
            runs = [r for r in s['runs'] if isinstance(r, list) and len(r) == 2 and type(r[0]) is int
                    and 0 < r[0] <= MAX_PEAK_MB and r[1] in (0, 1) and type(r[1]) is int][-LEARN_KEEP:]
            at = s.get('at') if isinstance(s.get('at'), (int, float)) and not isinstance(s.get('at'), bool) else 0
            if runs:
                steps.setdefault(k, {})[step] = {'runs': runs, 'at': at}
    return kinds, steps, True


def read_peaks(state_dir, out=say):
    """{kind: [mb, ...]}, and whether the file may be written (not when a newer version wrote it)."""
    kinds, _steps, writable = load_peaks(state_dir, out)
    return kinds, writable


def read_steps(state_dir, out=say):
    """{kind: {step: {'runs': [[mb, ok], ...], 'at': t}}}: each step's own runs (ok 1: it exited 0 by itself)."""
    return load_peaks(state_dir, out)[1]


def booked_peak(runs, booking=BOOKINGS[0]):
    """(MB, how): the peak a kind or step is booked for, from its kept runs (MB, oldest first, at least one), before the
    margin. The one rule for the queue (reservation) and the capacity check (heavy_facts._learned_mb), so a job is
    never charged by another rule than it reserves.

    recent: the highest of the last BOOK_RECENT runs, or the BOOK_PERCENT nearest-rank percentile of all of them if
    that is more. A need that grows counts from its first run; one outlier is forgotten after BOOK_RECENT more runs
    instead of LEARN_KEEP; a size that at least 3 of 20 runs reach stays booked. With fewer than 10 runs the
    percentile is the highest, so a young history books as before.
    highest: the highest of all of them, the rule before #2850's replay (heavy.queue.booking goes back to it)."""
    high = max(runs)
    if booking != 'highest':
        usual = sorted(runs)[(BOOK_PERCENT * len(runs) + 99) // 100 - 1]
        recent = max(runs[-BOOK_RECENT:])
        if max(usual, recent) < high:
            return ((recent, f'highest of the last {BOOK_RECENT} runs') if recent >= usual else
                    (usual, f'p{BOOK_PERCENT} of the last {len(runs)} runs'))
    return high, f'highest of the last {len(runs)} runs'


def _learned(top):
    return int(math.ceil(top * LEARN_MARGIN / LEARN_ROUND_MB)) * LEARN_ROUND_MB


def learned_min_percent():
    """The capacity rule's learnedBounds.minPercent: the least a learned cost may be of its start value; 100 (nothing
    is learned below it) when the rule cannot be read."""
    try:
        cr = kit_load.load('capacity_rule', 'lib/capacity_rule.py', __file__)
        return cr.shipped_rule()['learnedBounds']['minPercent']
    except Exception:
        return 100


def learned_max_percent():
    """The capacity rule's learnedBounds.maxPercent, the bound heavy facts and t3-capacity put on a learned cost
    (#1816), or LEARN_MAX_PERCENT when this kit's rule cannot be read."""
    try:
        rule = kit_load.load('capacity_rule', 'lib/capacity_rule.py', __file__).shipped_rule()
        return rule['learnedBounds']['maxPercent']
    except Exception:       # a missing, older or broken rule: the shipped bound, never a traceback before the job
        return LEARN_MAX_PERCENT


def step_runs(steps, kind, step):
    """The peaks (MB) a step has learned from, or None while it has learned nothing: one rule for whether a step
    counts, in the queue (reservation) and in the capacity check (heavy_facts: a job's charge, #2650). A step counts
    once one of its last 20 runs exited 0 by itself; a new step, one with only failed or stopped runs (which may have
    ended before their real peak), no step (None) or one in no history (read_steps of an older heavy's file): None.
    A step heavy named after its script (heavy_history.script_step) counts from SCRIPT_RUNS runs on.
    steps: read_steps()."""
    own = ((steps.get(kind) or {}).get(step) or {}).get('runs', []) if step and isinstance(steps, dict) else []
    if own and step.startswith('file:') and len(own) < SCRIPT_RUNS:
        return None
    return [mb for mb, _ok in own] if any(ok for _mb, ok in own) else None


# ---------- giving back (#2850) ----------

GROWTH_MIN_RUNS = 5         # a step or kind needs this many successful runs to predict growth
UNKNOWN_SETTLE_SECONDS = 1200   # with some successful runs but no prediction, hold the charge this long:
                                # 95 % of the measured runs that used 1 GB or more had ended (and so peaked) by then
_growth_cache = {}
_declared_cache = {}
_margin_cache = {}


def growth_runs(state_dir):
    """{kind: [(seconds, MB), ...], (kind, step): [...]}: every run in the measured history (heavy_measure.read_history,
    lib/heavy_measure.py) that exited successfully, with the seconds until its peak (peakAtS
    where the row has it, else the run's whole length: its peak came no later than its end) and the most it needed
    (needMb, else peakMb). A failed or stopped run can end before its peak. A holder for work outside its scope
    deliberately exits nonzero. None when the history cannot be read or is not trusted.
    Kept per process while the files do not change."""
    try:
        hm = kit_load.load('heavy_measure', 'lib/heavy_measure.py', __file__)
        stamp = []
        for name in (hm.HISTORY, hm.HISTORY + '.1'):
            try:
                st = os.stat(os.path.join(state_dir, name))
                stamp.append((st.st_ino, st.st_size, st.st_mtime_ns))
            except FileNotFoundError:
                stamp.append(None)
        key = (state_dir, tuple(stamp))
        if key in _growth_cache:
            return _growth_cache[key]
        records, _note = hm.read_history(state_dir)
    except Exception:           # an older or broken measure module: no history, the safe side
        return None
    if records is None:
        return None
    out = {}
    for r in records:
        if r.get('end') != 'exited' or r.get('code') != 0:
            continue
        mb = r.get('needMb') or r.get('peakMb')
        at = r.get('peakAtS') if type(r.get('peakAtS')) in (int, float) else r.get('seconds')
        if type(mb) is not int or type(at) not in (int, float) or isinstance(at, bool) or not 0 <= at < 1e9:
            continue
        out.setdefault(r['kind'], []).append((at, mb))
        if isinstance(r.get('step'), str):
            out.setdefault((r['kind'], r['step']), []).append((at, mb))
    _growth_cache.clear()
    _growth_cache[key] = out
    return out


def still_owes(runs, age_s, used_mb, plain=True):
    """#2850: the MB a running job can still grow by its measured history (growth_runs: its step's runs when it has
    GROWTH_MIN_RUNS, else its kind's), or None: it owes its whole charge. At age_s seconds after its admission it
    can still reach the highest peak of the runs whose peak came later than that, x 1.15 rounded up to 128 MB (the
    margin of every learned charge), less what it uses now. With no successful runs the job may only hold a place
    for work elsewhere, so keep its charge until it exits. With some successes but too few, or past every peak,
    keep the charge until UNKNOWN_SETTLE_SECONDS, then nothing. The same timeout applies when plain is False
    (a server charged by its declared size or a job with labelled containers) and there are successful runs.
    An unknown or negative age counts as 0. Growth after a job gives memory back shows up in the machine's
    available memory at the next look (see README "Giving back")."""
    if not runs:
        return None
    if type(age_s) not in (int, float) or isinstance(age_s, bool) or not age_s > 0:
        age_s = 0
    later = [mb for at, mb in runs if at > age_s] if plain and len(runs) >= GROWTH_MIN_RUNS else []
    if later:
        return max(0, _learned(max(later)) - max(0, used_mb or 0))
    return 0 if age_s >= UNKNOWN_SETTLE_SECONDS else None


TIGHT_SECONDS = 5           # gives_way: the memory is tight this long without a break (one look is a dip)


def tight_mb(mem):
    """The capacity rule's margin for this machine (meminfo_figures: MemTotal, SwapTotal), the line below which its
    memory is tight (gives_way); None when the rule or the total cannot be read."""
    total = mem.get('MemTotal')
    if not total:
        return None
    key = (total // MB, bool(mem.get('SwapTotal')))
    if key not in _margin_cache:
        try:
            cr = kit_load.load('capacity_rule', 'lib/capacity_rule.py', __file__)
            swap = {'totalMb': mem['SwapTotal'] // MB} if key[1] else None
            _margin_cache[key] = cr._margin(cr.shipped_rule(), {'totalMb': key[0], 'swap': swap}, True)
        except Exception:
            return None
    return _margin_cache[key]


def job_owes(state_dir, ticket, used_mb, now_s, plain=True):
    """still_owes for an admitted ticket's job (its kind, step and admittedAt), or None (its whole charge). plain False:
    its memory is not all in its scope (labelled containers). A server kind charged by its declared size (the rule's
    plusDeclared) is never plain either. A ticket with no admission time (an older kit's) is age 0."""
    if ticket.get('hold') is True:     # the work is outside this scope, even if a past holder exited 0
        return None
    kind, at = ticket.get('kind'), ticket.get('admittedAt')
    if not isinstance(kind, str):
        return None
    age = now_s - at if type(at) in (int, float) else 0
    return still_owes(history_of(growth_runs(state_dir), kind, ticket.get('step')), age, used_mb,
                      plain and not declared_kind(kind))


def declared_kind(kind):
    """Whether the capacity rule charges a job of this kind by its declared size (plusDeclared: a server, whose
    memory is mostly outside its scope); a rule that cannot be read: yes, the safe side."""
    if kind not in _declared_cache:
        try:
            hf = kit_load.load('heavy_facts', 'lib/heavy_facts.py', __file__)
            rule = hf.cr.shipped_rule()
            _declared_cache[kind] = rule['kinds'][hf.ticket_kind(rule, kind)].get('plusDeclared') is True
        except Exception:
            return True
    return _declared_cache[kind]


def history_of(history, kind, step):
    """The runs still_owes judges a job by: its step's when the step has GROWTH_MIN_RUNS of them, else its kind's."""
    if not history:
        return None
    own = history.get((kind, step)) if isinstance(step, str) else None
    return own if own and len(own) >= GROWTH_MIN_RUNS else history.get(kind)


def reservation(kind, start_mb, state_dir, out=say, cap_mb=None, step=None, max_percent=LEARN_MAX_PERCENT,
                booking=BOOKINGS[0]):
    """(MB to reserve, how it was chosen): booked_peak() of the kind's recent runs x 1.15, rounded up to 128 MB;
    never below the start value (learning only ever raises it), at most max_percent of it (the capacity rule's
    learnedBounds.maxPercent: Queue.reservation), and at most cap_mb (Queue.reservation: the budget minus
    vmReserveMb), so one run that leaked cannot learn a value that is never admitted. A clipped value says so in how.

    step: the job's step (one command of a kind that runs many). Once one of the step's last 20 runs exited 0 by
    itself, the step's own booked_peak() x 1.15 decides, below the start value too (a light kind's start value is a
    guess for its largest step); until then (a new step, or only failed and stopped runs, which may have ended
    before their real peak) the kind's value is its first-run default. The same caps hold."""
    kinds, steps, _ = load_peaks(state_dir, out)
    own = step_runs(steps, kind, step)
    if own:
        top, which = booked_peak(own, booking)
        mb = _learned(top)
        how = f'learned for this step ({which}: {top} MB, x {LEARN_MARGIN})'
    else:
        runs = kinds.get(kind, [])
        if not runs:
            return start_mb, 'start value (no measured runs yet)'
        top, which = booked_peak(runs, booking)
        mb = _learned(top)
        if mb <= start_mb:
            return start_mb, f'start value ({which}: {top} MB)'
        how = f'learned ({which}: {top} MB, x {LEARN_MARGIN})'
    top_mb = max(start_mb, start_mb * max_percent // 100)
    if mb > top_mb:
        mb = top_mb
        how += f', capped at {max_percent} % of the start value ({mb} MB; pass --mb if the job needs more)'
    if cap_mb is not None and mb > cap_mb:
        mb = max(min(start_mb, mb), cap_mb // LEARN_ROUND_MB * LEARN_ROUND_MB)
        how += f', capped at the budget minus vmReserveMb ({mb} MB)'
    return mb, how


HOLD_RUNS = GROWTH_MIN_RUNS     # successful starts a hold needs before it books what they used


def hold_step(mb, containers):
    """#3427: the key a hold's starts are learned under: its label and its size, so another network, or the same one
    asked for with other servers, learns anew. A hash: the label is the caller's text, and a key has STEP_RE's form."""
    return f'hold:{mb}:{hashlib.sha256(containers.encode("utf-8", "surrogateescape")).hexdigest()[:16]}'


def hold_reservation(mb, runs, cap_mb=None, min_percent=100, max_percent=LEARN_MAX_PERCENT):
    """#3427: (MB a `--hold --containers` books, how it was chosen). The caller's --mb until HOLD_RUNS of its last starts
    exited 0 (runs: [[MB, 0 or 1], ...]), then the highest of all of them x 1.15, rounded up to 128 MB (not booked_peak).
    A start that stopped half-way used too little and can still exit 0: the highest counts, five are needed, and it
    is never below min_percent of --mb. Raised at most to max_percent of --mb and to cap_mb (reservation())."""
    if sum(ok for _mb, ok in runs) < HOLD_RUNS:
        return mb, 'held'
    top = max(used for used, _ok in runs)
    low, high = -(-mb * min_percent // 100), max(mb, mb * max_percent // 100)
    if cap_mb is not None:
        high = max(mb, min(high, cap_mb // LEARN_ROUND_MB * LEARN_ROUND_MB))
    return (min(high, max(low, _learned(top))),
            f'learned from the containers of its last {len(runs)} starts (most: {top} MB, x {LEARN_MARGIN}; '
            f'asked: {mb} MB)')


def record_peak(queue, kind, peak_mb, wait=None, step=None, ok=False, old_step=None):
    """Add a run's peak to the kind's history, and to its step's when it has one (ok: the command exited 0 by
    itself), under the queue lock and the lock of peaks.json's folder (one file per user, one queue lock per slice):
    two jobs ending together keep both, in one slice or two. wait: how long to try for the locks (default
    Queue.lock_wait(); after a stop signal STOP_LOCK_WAIT). old_step: the step's key in older kits (old_step_key);
    runs found under it become the step's own."""
    d = queue.box.state_dir
    try:
        deadline = queue.monotonic() + (queue.lock_wait() if wait is None else wait)
        with _Locked(queue, deadline):
            private_folders(d)
            fd = queue.flock(os.path.join(d, 'peaks.lock'), deadline, 'the lock of peaks.json')
            try:
                _record_peak(queue, d, kind, peak_mb, step, ok, old_step)
            finally:
                os.close(fd)
    except Exception as e:          # OSError, LockBusy, Refused (heavy's own class)
        queue.out(f'could not record the peak of {kind} ({e})')


def _record_peak(queue, d, kind, peak_mb, step, ok, old_step=None):
    kinds, steps, writable = load_peaks(d, queue.out)
    if not writable:
        return
    if not (step or '').startswith('hold:'):     # a hold's containers are no run of the kind itself (#3427)
        kinds[kind] = (kinds.get(kind, []) + [int(peak_mb)])[-LEARN_KEEP:]
    data = {'v': VERSION, 'kinds': kinds}
    if step:
        mine = steps.setdefault(kind, {})
        runs = (mine.pop(old_step, None) or {}).get('runs', []) + (mine.get(step) or {}).get('runs', [])
        mine[step] = {'runs': (runs + [[int(peak_mb), int(bool(ok))]])[-LEARN_KEEP:], 'at': queue.now()}
        if len(mine) > STEPS_KEEP:
            keep = sorted(mine, key=lambda k: mine[k]['at'], reverse=True)[:STEPS_KEEP]
            steps[kind] = {k: mine[k] for k in keep}
    if steps:
        data['steps'] = steps
    _replace(os.path.join(d, 'peaks.json'), json.dumps(data, sort_keys=True))


class Sampler:
    """The highest `used` of the job's scope while it runs (every SAMPLE_SECONDS and once more when the command
    ends; a spike shorter than that can be missed). heavy's Measurer, which wraps it, raises `peak` to the job's
    need from the kernel's memory.peak and sets `high_water`: only such a run may lower its step."""
    interval = SAMPLE_SECONDS

    def __init__(self, queue, ticket):
        self.queue, self.ticket, self.peak = queue, ticket, 0
        self.status = None              # the command's wait status, which heavy sets before record()
        self.high_water = False         # the measurer saw the kernel's high-water mark
        self.old_step = None            # the step's key in older kits (old_step_key), whose runs move to it
        self.outside = False            # its labelled containers were seen using memory (#2698)

    def sample(self):
        scope = self.ticket.data.get('scope')
        try:
            used = self.queue.box.scope_used(scope) or 0
        except Exception:
            used = 0
        try:
            outside = self.queue.box.containers_used(scope)
        except Exception:
            outside = 0
        self.outside = self.outside or outside > 0
        if used + outside:
            self.peak = max(self.peak, used + outside)

    def record(self, wait=None, stopped=False):
        if self.peak:
            try:
                # a run with containers never lowers its step: no high-water mark covers them
                ok = not stopped and self.high_water and not self.outside and self.status is not None and \
                    os.waitstatus_to_exitcode(self.status) == 0
            except ValueError:
                ok = False
            record_peak(self.queue, self.ticket.kind, _mb(self.peak), wait, step=self.ticket.data.get('step'), ok=ok,
                        old_step=self.old_step)

    def record_soon(self):
        """record() after a stop signal: a short try for the lock, so a "stop now" never waits on the queue. A
        stopped run may have ended before its peak: it never lowers its step."""
        self.record(STOP_LOCK_WAIT, stopped=True)


class HoldSampler(Sampler):
    """#3427: the same for a hold that names its containers: what they needed, never the holder's own few MB. For each
    the kernel's high-water mark counts too (its use now plus how far memory.peak was above memory.current), so a
    spike between two looks is seen. Recorded under hold_step; without a container seen, nothing."""

    def __init__(self, queue, ticket, step):
        super().__init__(queue, ticket)
        self.step = step

    def sample(self):
        try:
            self.peak = max(self.peak, self.queue.box.containers_used(self.ticket.data.get('scope'), high=True))
        except Exception:
            pass

    def record(self, wait=None, stopped=False):
        if self.peak:
            try:
                ok = self.status is not None and not stopped and os.waitstatus_to_exitcode(self.status) == 0
            except ValueError:
                ok = False
            record_peak(self.queue, self.ticket.kind, _mb(self.peak), wait, step=self.step, ok=ok)


# ---------- the verbs ----------

def capacity_answer(queue, rule):
    """#2335: the capacity rule's answer for a new job beside the queue's own room, which is not admission: a job that
    fits the budget still waits for the rule (its job ceiling, the room owed to agents). rule: () -> ask()'s (verdict,
    why, object); asked outside the queue lock, as `heavy facts` reads the queue. Not asked with capacityCheck off."""
    if rule is None or not queue.cfg.get('capacityCheck', True):
        return {'asked': False, 'free': None, 'kind': None, 'freeMb': None,
                'reason': 'heavy.queue.capacityCheck is false' if rule else 'not asked'}
    verdict, why, d = rule()
    d = d if isinstance(d, dict) else {}
    mem = d.get('memory') if isinstance(d.get('memory'), dict) else {}
    return {'asked': True, 'free': {'free': True, 'busy': False}.get(verdict), 'kind': d.get('kind'),
            'reason': why or 'fits', 'freeMb': mem.get('freeMb')}


def status(queue, rule=None):
    queue.box.refresh()
    installed = installed_kit()
    with queue:
        live = queue.tickets()
        facts = queue.box.facts(queue.cfg)
        owed = queue.owed([t for t in live if t.state != 'waiting'])
        rows = []
        for t in sorted(live, key=queue.rank):
            used = outside = None
            if t.state != 'waiting':
                used = queue.box.scope_used(t.data.get('scope'))
                outside = queue.box.containers_used(t.data.get('scope'))
                used = None if used is None and not outside else (used or 0) + outside
            waiting = t.state == 'waiting' and t.note is None
            passed = t.data.get('passed') if waiting and type(t.data.get('passed')) is int else 0
            rows.append({'kind': t.kind, 'step': t.data.get('step'), 'mb': t.mb, 'state': t.state,
                         'origin': t.origin, 'olderKit': other_kit(t, installed) if waiting else None,     # #2886
                         'checkError': t.data.get('checkError') or None if waiting else None,
                         'pid': t.data.get('pid'), 'passed': passed,             # #2742
                         'reserved': queue.aged(t) if waiting else None,
                         'usedMb': None if used is None else _mb(used), 'since': t.data.get('since'),
                         'containersMb': None if outside is None else _mb(outside),
                         'containers': t.data.get('containers'),                 # #2467: a hold's, by label
                         'note': t.note or (hold_note(t.data) if t.state != 'waiting' else None)})
    room = facts['budget'] - facts['used'] - owed
    if facts['avail'] is not None:
        room = min(room, facts['avail'] - queue.cfg['vmReserveMb'] * MB - owed)
    classes = {}
    for name, c in (queue.cfg.get('classes') or {}).items():
        mine = [r for r in rows if r['kind'] in c['kinds']]
        classes[name] = {'kinds': list(c['kinds']), 'maxJobs': c.get('maxJobs', 0), 'mb': c.get('mb', 0),
                         'running': sum(r['state'] != 'waiting' for r in mine),
                         'waiting': sum(r['state'] == 'waiting' for r in mine)}
    return {'v': VERSION, 'at': _iso(queue.now()), 'slice': queue.box.slice_name,
            'memory': {'budgetMb': _mb(facts['budget']), 'usedMb': _mb(facts['used']),
                       'reservedMb': _mb(owed), 'freeMb': int(room // MB),
                       'availableMb': None if facts['avail'] is None else _mb(facts['avail']),
                       'pressureFull10': facts['full10'], 'pressureSome60': facts['some60'],
                       'swapFreeMb': None if facts['swapFree'] is None else _mb(facts['swapFree'])},
            'settings': dict(queue.cfg), 'classes': classes,
            'queue': {'running': sum(r['state'] != 'waiting' for r in rows),
                      'waiting': sum(r['state'] == 'waiting' for r in rows)},
            'capacity': capacity_answer(queue, rule), 'jobs': rows,
            # #2732: other users' waiting jobs (None: they cannot be seen, no board)
            'others': board_read(queue.box.board, queue.now(), skip_uid=os.getuid())}


def installed_kit():
    """The kit installed now (kit_load.installed_kit), read again at each call (#2886)."""
    return kit_load.installed_kit(__file__)


def other_kit(t, installed):
    """#2886: which kit ticket t's heavy runs when it is not the one installed now, else None. A ticket of a kit before
    #2886 names none: an older kit. A ticket that cannot be read is no job of a kit."""
    kit = t.data.get('kit')
    if t.note is not None or kit == installed:
        return None
    return f'kit {_printable(os.path.basename(kit), 64)}' if isinstance(kit, str) else 'an older kit'


def waiter_notes(root=None):
    """#2886, for the self-check: (lines, problems) of this user's waiting jobs in every slice's queue: those whose heavy
    runs another kit than the one installed now, and (problems) those whose capacity check gives an error instead of
    an answer, which never start while it does. Read only, without the queues' locks."""
    root = root or f'/run/user/{os.getuid()}/heavy-queue'
    installed, lines, problems = installed_kit(), [], []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return lines, problems
    for name in names:
        path = os.path.join(root, name)
        try:
            st = os.lstat(path)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                continue
            found = live_tickets(path, prune=False)
        except OSError:
            continue
        for t in found:
            if t.note is not None or t.state != 'waiting':
                continue
            what = f'{name}: waiting {t.kind} ({t.mb} MB, pid {t.data.get("pid")})'
            kit = other_kit(t, installed)
            if kit:
                lines.append(f'{what} runs {kit}, not the one installed now')
            if t.data.get('checkError'):
                problems.append(f'{what}: its capacity check gives an error, not an answer: {t.data["checkError"]}')
    return lines, problems


def queue_main(queue, argv, rule=None):
    if argv not in ([], ['--json']):
        print('usage: heavy queue [--json]', file=sys.stderr)
        return 2
    st = status(queue, rule)
    if argv:
        print(json.dumps(st, sort_keys=True))
        return 0
    m, now = st['memory'], queue.now()
    print(f'{st["slice"]}: budget {m["budgetMb"]} MB, used {m["usedMb"]}, reserved not yet used {m["reservedMb"]}, '
          f'free in its budget {max(0, m["freeMb"])}; available {m["availableMb"]} MB; pressure full10 '
          f'{m["pressureFull10"]:.1f}% some60 {m["pressureSome60"]:.1f}%; swap free {m["swapFreeMb"]} MB')
    c = st['capacity']
    if not c['asked']:
        print(f'  capacity rule: not asked ({c["reason"]})')
    else:
        answer = {True: f'free, {c["freeMb"]} MB', False: f'not now: {c["reason"]}'}.get(c['free'],
                                                                                         f'no answer: {c["reason"]}')
        kind = f' ({c["kind"]})' if c['kind'] else ''
        print(f'  capacity rule for a new job{kind}: {answer}')
    if st['settings']['admitCommand']:
        argv = st['settings']['admitCommand']
        bad = '' if runnable(argv[0]) else '  (NOT a program this user can run: queued jobs that fit stop with exit 1)'
        print(f'  admit command: {" ".join(argv)}{bad}')
    for name, c in st['classes'].items():
        cap = f'{c["running"]} of {c["maxJobs"]} running' if c['maxJobs'] else f'{c["running"]} running (no cap)'
        mb = f', start {c["mb"]} MB' if c['mb'] else ''
        print(f'  class {name}: {cap}, {c["waiting"]} waiting{mb} ({", ".join(c["kinds"])})')
    n = 0
    for r in st['jobs']:
        age = _dur(now - r['since']) if r['since'] else '?'
        origin = '' if r['origin'] == 'other' else f' ({r["origin"]})'
        if r['state'] == 'waiting':
            n += 1
            print(f'  waiting #{n}  {r["kind"]:<16} {r["mb"]:>6} MB  pid {r["pid"]}  for {age}'
                  f'{origin}{passes_text(r["passed"], r["reserved"])}')
            if r['checkError']:
                print(f'    its capacity check gives an error, not an answer: {r["checkError"]}')
        else:
            using = '' if r['usedMb'] is None else f'  using {r["usedMb"]} MB' + \
                (f' ({r["containersMb"]} in its containers)' if r['containersMb'] else
                 f' (no container with {_printable(r["containers"], 200)} started since)' if r['containers'] else '')
            print(f'  running     {r["kind"]:<16} {r["mb"]:>6} MB  pid {r["pid"]}  for {age}{using}{origin}')
        if r['olderKit']:
            print(f'    runs {r["olderKit"]}, not the one installed now')
        if r['note']:
            print(f'    note: {r["note"]}')
    if not st['jobs']:
        print('  no queued jobs of this user')
    others = st['others']
    if others is None:
        print(f"  other users' waiting jobs: cannot be seen ({queue.box.board} is not there: heavy-install makes it)")
    elif others:
        print(f"  other users' waiting jobs: {len(others)}")
        for r in others:
            origin = f' ({r["origin"]})' if r['origin'] else ''
            print(f'    {r["user"]:<12} {r["kind"]:<16} {r["mb"]:>6} MB{origin}  for {_dur(r["waitedS"])}: {r["why"]}'
                  f'{passes_text(r["passed"], r["reserved"])}')
    return 0


def waits(state_dir, days, now):
    """Per UTC day (newest first): jobs, minutes waited, longest wait, gave-ups, minutes per kind."""
    first = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date() - datetime.timedelta(days=days - 1)
    out = {}
    for e in _history(state_dir, 'waits.log', now - (days + 1) * 86400):
        try:
            day = datetime.date.fromisoformat(e['at'][:10])
            kind, waited, outcome = str(e['kind']), float(e['waitedS']), str(e['outcome'])
        except (ValueError, KeyError, TypeError):
            continue                    # a half-written or foreign line
        if day < first:
            continue
        d = out.setdefault(day.isoformat(), {'day': day.isoformat(), 'jobs': 0, 'waitedMinutes': 0.0,
                                             'longestMinutes': 0.0, 'gaveUp': 0, 'kinds': {}})
        d['jobs'] += 1
        d['waitedMinutes'] += waited / 60
        d['longestMinutes'] = max(d['longestMinutes'], waited / 60)
        d['gaveUp'] += outcome in ('gave-up', 'stalled')
        k = d['kinds'].setdefault(kind, {'jobs': 0, 'waitedMinutes': 0.0})
        k['jobs'] += 1
        k['waitedMinutes'] += waited / 60
    rows = sorted(out.values(), key=lambda d: d['day'], reverse=True)
    for d in rows:
        d['waitedMinutes'] = round(d['waitedMinutes'], 1)
        d['longestMinutes'] = round(d['longestMinutes'], 1)
        for k in d['kinds'].values():
            k['waitedMinutes'] = round(k['waitedMinutes'], 1)
    return rows


def _records(state_dir, name):
    try:
        with open(os.path.join(state_dir, name), encoding='utf-8', errors='replace') as f:
            for line in f:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
                except ValueError:
                    continue
    except FileNotFoundError:
        pass


def _history(state_dir, name, since):
    """The rows of a log over all its pieces (heavy_history), without the pieces that end before `since`."""
    return hist.rows(os.path.join(state_dir, name), since)


def _earlyoom(start, end):
    """Count confirmed exits once, including a TERM followed by KILL. No readable journal means unknown."""
    try:
        result = subprocess.run(['journalctl', '--no-pager', '-q', '-u', 'earlyoom.service', '-o', 'cat',
                                 '--since', f'@{start}', '--until', f'@{end}'],
                                capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or not result.stdout.strip():
        return None
    return sum(line.startswith(b'process exited after ') for line in result.stdout.splitlines())


def growth_report(state_dir, days, now):
    """Same UTC days as waits. Count a pressure interval only between nearby, labelled observations."""
    import statistics
    start, end = (int(now) // 86400 - days + 1) * 86400, int(now)
    times, starts, compared, only = [], 0, 0, 0
    for row in _history(state_dir, 'waits.log', start):
        try:
            if not isinstance(row.get('at'), str) or not isinstance(row.get('outcome'), str):
                continue
            at = datetime.datetime.fromisoformat(row['at'].replace('Z', '+00:00'))
            waited = float(row['waitedS'])
            if at.tzinfo is None or not start <= at.timestamp() <= end or not math.isfinite(waited) or waited < 0:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        times.append(waited)
        if row.get('outcome') == 'admitted':
            starts += 1
            if type(row.get('trialOnly')) is bool:
                compared += 1
                only += row['trialOnly']
    times.sort()
    durations = dict.fromkeys(LEVELS, 0)
    previous = peak = latest = None
    for row in _history(state_dir, 'agent-growth.jsonl', start):
        at, level = row.get('atS'), row.get('level')
        if type(at) is not int or not start <= at <= end or level not in LEVELS:
            previous = None
            continue
        if previous and 0 < at - previous[0] <= 30:
            durations[previous[1]] += at - previous[0]
        previous = at, level
        if type(row.get('waiting')) is int:
            latest = row['waiting']
            peak = max(peak or 0, latest)
    covered = sum(durations.values())
    return {'from': _iso(start), 'to': _iso(end), 'jobs': len(times), 'peakWaiting': peak,
            'lastWaiting': latest,
            'waitMedianS': round(statistics.median(times), 2) if times else None,
            'waitP95S': times[math.ceil(.95 * len(times)) - 1] if times else None,
            'waitMaxS': times[-1] if times else None,
            'observedS': covered, 'elevatedS': durations['elevated'] if covered else None,
            'severeS': durations['severe'] if covered else None, 'earlyoomKills': _earlyoom(start, end),
            'starts': starts, 'comparedStarts': compared, 'trialOnlyStarts': only if compared else None}


SHADOW_AFTER_SECONDS = 15 * 60


def shadow_report(state_dir, days, now):
    """#2850: what one amount for all agents (mode real) answers beside today's rule, from capacity-shadow.jsonl. Jobs
    count, not asks: `refused` by today's rule, and how many of them the new one would have started, each beside the
    ones it had started before (heavy_facts.Shadow). `each`: those starts, with the lowest available memory of the 15
    minutes after (agent-growth.jsonl), and that less the charges of all starts then held (nothing in mode real:
    those jobs ran). None: no reading in that time, or it is not over yet."""
    import bisect
    start, end = (int(now) // 86400 - days + 1) * 86400, int(now)
    rows, samples = [], []
    for row in _history(state_dir, 'agent-growth.jsonl', start):
        if type(row.get('atS')) is int and type(row.get('availableMb')) is int:
            samples.append((row['atS'], row['availableMb']))
    for row in _history(state_dir, 'capacity-shadow.jsonl', start - 86400):
        if (all(isinstance(row.get(k), str) for k in ('kind', 'id'))
                and all(type(row.get(k)) is bool for k in ('reserveAdmit', 'realAdmit'))
                and all(type(row.get(k)) is int for k in ('atS', 'untilS', 'chargeMb', 'marginMb', 'severeMb'))
                and row['atS'] <= end):
            rows.append(row)
    samples.sort()
    holds = []                                          # [from, until, MB, id] of each shadow start
    for row in rows:
        if row.get('event') == 'start':
            holds.append([row['atS'], row['untilS'], row['chargeMb'], row['id']])
        elif row.get('event') == 'started':
            for h in holds:
                if h[3] == row['id']:
                    h[1] = min(h[1], row['atS'])
    rows = [row for row in rows if row['atS'] >= start]
    each = []
    for row in rows:
        if row.get('event') != 'start':
            continue
        until = row['atS'] + SHADOW_AFTER_SECONDS
        after = samples[bisect.bisect_left(samples, (row['atS'], -1)):bisect.bisect_left(samples, (until + 1, -1))]
        after = after if until <= end else []
        near = [h for h in holds if h[0] <= until and h[1] > row['atS']]
        left = min((mb - sum(h[2] for h in near if h[0] <= at < h[1]) for at, mb in after), default=None)
        each.append({'at': _iso(row['atS']), 'kind': row['kind'], 'chargeMb': row['chargeMb'],
                     'lowestMb': min((mb for _, mb in after), default=None), 'lessHeldMb': left,
                     'underMargin': None if left is None else left < row['marginMb'],
                     'underSevere': None if left is None else left < row['severeMb']})
    known = [e for e in each if e['lowestMb'] is not None]
    refused = len({row['id'] for row in rows if not row['reserveAdmit']})
    return {'from': _iso(start), 'to': _iso(end), 'amountMb': rows[-1].get('mb') if rows else None, 'refused': refused,
            'wouldStart': len(each), 'wouldStartPercent': round(100 * len(each) / refused, 1) if refused else None,
            'onlyRealRefuses': sum(row['reserveAdmit'] and not row['realAdmit'] for row in rows),
            'reallyStartedLater': sum(row.get('event') == 'started' for row in rows),
            'mostHeldMb': max((sum(h[2] for h in holds if h[0] <= at < h[1]) for at, _, _, _ in holds), default=0),
            'lowestMb': min((e['lowestMb'] for e in known), default=None),
            'lowestLessHeldMb': min((e['lessHeldMb'] for e in known), default=None),
            'underMargin': sum(e['underMargin'] for e in known), 'underSevere': sum(e['underSevere'] for e in known),
            'notKnown': len(each) - len(known), 'each': each}


def tiny_report(state_dir, days, now):
    """Match the actual run to the proposed start. Count each held ticket once. A missing end, a
    dropped event or an unverified price is unknown. An overlap is a possible delay, never proof."""
    events = {}
    for row in _history(state_dir, 'tiny-passes.jsonl', now - days * 86400):
        if (isinstance(row.get('id'), str) and row.get('event') in ('pass', 'start', 'end')
                and type(row.get('mono')) in (int, float) and type(row.get('at')) in (int, float)):
            events.setdefault(row['id'], {})[row['event']] = row
    report = {'proposed': 0, 'passed': 0, 'earlierSeconds': 0, 'unknown': 0, 'possibleDelays': 0, 'clear': 0}
    for job in events.values():
        p = job.get('pass')
        if not p or p['at'] < now - days * 86400 or not isinstance(p.get('held'), list):
            continue
        shadow = p.get('mode') == 'log'
        report['proposed' if shadow else 'passed'] += 1
        start, end = job.get('start'), job.get('end')
        priced = start and (not p.get('capacity') or (type(start.get('costMb')) is int
                                                     and 0 < start['costMb'] <= TINY_CHARGE_MB))
        complete = priced and end and end.get('ran') is True and end['mono'] >= start['mono'] >= p['mono']
        if shadow and complete:
            report['earlierSeconds'] += round(start['mono'] - p['mono'])
        for key in p['held']:
            head = events.get(key, {}).get('start') if isinstance(key, str) else None
            if not complete or not head:
                report['unknown'] += 1
                continue
            if shadow:
                overlap = p['mono'] + end['mono'] - start['mono'] > head['mono']
                room = head.get('spareMb')
                if p.get('capacity'):
                    cost, free = head.get('costMb'), head.get('freeMb')
                    if type(cost) is not int or type(free) is not int or type(room) is not int:
                        report['unknown'] += 1
                        continue
                    room = min(room, free - cost)
                risk = overlap and (type(room) is not int or room < TINY_CHARGE_MB)
            else:
                # The held job might have waited for the passer if it outlived all original blockers.
                running = p.get('running')
                ends = [events.get(k, {}).get('end') for k in (running if isinstance(running, list) else [])
                        if isinstance(k, str)]
                if not ends or not all(ends):
                    report['unknown'] += 1
                    continue
                risk = min(head['mono'], end['mono']) > max(e['mono'] for e in ends)
            report['possibleDelays' if risk else 'clear'] += 1
    return report


def waits_main(state_dir, argv, now=None):
    days, as_json, trial, args = 7, False, None, list(argv)
    trials = {'--growth': growth_report, '--tiny': tiny_report, '--shadow': shadow_report}
    while args:
        a = args.pop(0)
        if a == '--json':
            as_json = True
        elif a in trials and trial in (None, a):
            trial = a
        elif a == '--days' and args and args[0].isdigit() and 1 <= int(args[0]) <= 366:
            days = int(args.pop(0))
        else:
            print('usage: heavy waits [--days N] [--json] [--growth | --tiny | --shadow]', file=sys.stderr)
            return 2
    now = time.time() if now is None else now
    if trial:
        report = trials[trial](state_dir, days, now)
        if as_json:
            print(json.dumps(report))
        else:
            for e in report.pop('each', ()):
                print(e['at'], e['kind'], f'{e["chargeMb"]}MB', 'lowest after', *(
                    ['unknown'] if e['lowestMb'] is None else [f'{e["lowestMb"]}MB', f'less held {e["lessHeldMb"]}MB']))
            for key, value in report.items():
                print(key, value if value is not None else 'unknown')
        return 0
    rows = waits(state_dir, days, now)
    kept = hist.report(state_dir)
    if as_json:
        print(json.dumps({'v': VERSION, 'days': rows, 'history': kept}, sort_keys=True))
        return 0
    print('day (UTC)    jobs  waited-min  longest-min  gave-up  by kind (minutes)')
    for d in rows:
        kinds = ', '.join(f'{k} {v["waitedMinutes"]:g}' for k, v in sorted(d['kinds'].items(),
                                                                          key=lambda kv: -kv[1]['waitedMinutes']))
        print(f'{d["day"]}  {d["jobs"]:>5}  {d["waitedMinutes"]:>10.1f}  {d["longestMinutes"]:>11.1f}  '
              f'{d["gaveUp"]:>7}  {kinds}')
    if not rows:
        print(f'(no queued jobs in the last {days} days)')
    for e in kept['dropped']:
        print(f'WARNING: {e["file"]} (last row {e.get("lastRow")}) went before its {e.get("keepDays")} days: the log '
              f'was over its disk guard of {e.get("limitBytes")} bytes')
    return 0
