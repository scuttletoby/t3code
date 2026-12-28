"""schedule-kick: start listed GitHub workflows at their cron times by workflow_dispatch, because GitHub starts
`schedule` runs hours late (fork-kit/schedule-kick/README.md). A systemd timer runs `schedule-kick tick` every few
minutes; each tick, for each entry of the config:

1. slot = the entry's last cron slot at or before now minus the grace (graceMinutes, 5 by default: GitHub's own
   run, when it comes on time, is then found and nothing is sent);
2. that slot already handled (the state file says so): nothing, no API call;
3. after an error, wait (5 minutes, doubling, at most an hour) before the next call;
4. one runs-list call: a `schedule` or `workflow_dispatch` run of the workflow on the entry's ref, created at or
   after the slot, means the slot is done (a pull_request or push run, or one on another branch, does not);
   otherwise one workflow_dispatch;
5. record the slot (state file, written whole and renamed into place).

The run list, not the state file, is what stops a second run: a dispatch sent but not recorded (stopped half-way),
a lost or broken state file, or a clock that jumped back all end at step 4, which finds the run. Missed slots
while the host was off end in one run for the latest slot only. A rate limit (or under MIN_REMAINING calls left)
stops the tick and pauses all entries until GitHub's reset (at most an hour). GitHub's rate-limit refusal is that pause,
not an error: every token of one GitHub user shares one budget, and something else can use it up (this kit's own calls
are mostly free 304s), so the entry reports `paused`, keeps no backoff of its own and the tick exits 0; the first
tick after the reset calls again. A pause is never silent: status.json says `ok: false` with `pausedUntil`, and the
owner gets one `api-budget` message through the alert channel, at most one an hour (`budgetTriedAt` in the state
file, saved before the send). GitHub's late `schedule` run for a slot
already started here ends early with `schedule-kick late-check` (late.py) as the workflow's first job.

Two more parts share the config, the GitHub login and the API budget: `heads` (heads.py, in the same tick) sends
one workflow_dispatch for a trusted head that has no run of the workflow, and `keepOn` (keepon.py, `schedule-kick
keep-on`, its own timer) turns the named workflows back on when something switches them off.

The GitHub login is `auth`, or for a repository whose owner `authByOwner` names, that owner's: a fine-grained token
belongs to one owner, so a host that keeps repositories of two owners needs one login per owner (ByOwner below).
"""
import argparse, datetime, fcntl, json, os, pwd, re, stat, sys

from . import cron as cronmod
from . import heads as headsmod
from .github import ApiError, GhAsApi, TokenApi, iso

UTC = datetime.timezone.utc
VERSION = 1
MAX_ENTRIES = 50
MAX_CONFIG_BYTES = 256 * 1024
MAX_INPUTS = 10
BACKOFF = datetime.timedelta(minutes=5)
MAX_WAIT = datetime.timedelta(hours=1)
MIN_REMAINING = 100
PAUSE = datetime.timedelta(minutes=15)      # a limit without a usable reset time
GRACE_MINUTES = 5
TICK_MINUTES = 5                            # the timer's period (systemd/schedule-kick.timer)
MAX_GRACE_MINUTES = 60
COUNTED_EVENTS = ('schedule', 'workflow_dispatch')
REFUSED_EVENT = 'dispatch-refused'
TRUSTED_OWNERS = (0,)                       # who may own gh-as and the folders above it (root)

OWNER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z')
REPO_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}\Z')
WORKFLOW_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.ya?ml\Z')
REF_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z')
HOLD_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z')
INPUT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_-]{0,99}\Z')
ENTRY_KEYS = {'repo', 'workflow', 'cron', 'ref', 'inputs', 'graceMinutes', 'holds'}
HEADS_KEYS = {'repo', 'workflow', 'graceMinutes', 'maxPerPass', 'maxHostedJobsPer10Minutes', 'maxHostedJobsPerHour',
              'hostedJobsPerRun', 'maxHoldMinutes', 'quietMinutes',
              'maxRunsPer10Minutes', 'maxRunsPerHour'}     # the last two: the run counts before #2438, no longer read
KEEP_ON_KEYS = {'repo', 'workflows', 'every', 'off', 'maxPerPass', 'maxBackoffSeconds', 'actionsSwitch'}
MAX_HEADS = 10
MAX_KEEP_ON = 10
MAX_KEEP_ON_WORKFLOWS = 20
MAX_KEEP_ON_OFF = 100                       # an `every` entry's workflows meant to be off
MAX_OFF_REASON = 200
KEEP_ON_PER_PASS = 3                        # an `every` entry turns on at most this many a pass (maxPerPass)
MAX_KEEP_ON_PER_PASS = 20
KEEP_ON_BACKOFF = 60                        # seconds: the longest wait of an unchanged list (maxBackoffSeconds)
MAX_KEEP_ON_BACKOFF = 3600
KEEP_ON_SWITCH_BACKOFF = 15                 # its default with actionsSwitch: every pass (an unchanged answer is free)
MAX_AUTH_BY_OWNER = 20

USAGE = """usage: schedule-kick tick [--config FILE] [--state-dir DIR]
       schedule-kick keep-on [--config FILE] [--state-dir DIR] [--accept OWNER/REPO] [--run-as USER]
       schedule-kick check [--config FILE] [--state-dir DIR] [--run-as USER]
       schedule-kick status [--keep-on] [--state-dir DIR]
       schedule-kick late-check

tick    start each listed workflow whose last cron slot has no run yet (one workflow_dispatch at most per entry),
        then, for each `heads` entry, dispatch the workflow for trusted heads that have no run (at most maxPerPass)
keep-on turn each workflow a `keepOn` entry names (or, with `every`, each one not in its `off` list) back on if it
        was switched off (never switches one off); with `actionsSwitch`, Actions itself too. An `every` entry's
        first pass only reports; --accept OWNER/REPO lets later passes turn on the ones it found off (README, Keep-on)
check   read the config and print each entry's last slot, the last keep-on pass's warnings and whether this user can
        use the alert channel; no network
status  print the last tick's status file (--keep-on: the last keep-on pass's); exit 1 unless it was fine
late-check  in a GitHub Actions job of a listed workflow: skip=true in $GITHUB_OUTPUT when this is the first
        attempt of a `schedule` run of the kicked line ($SCHEDULE_KICK_CRON) and a workflow_dispatch run on its
        branch was created since its slot (README, Late schedule runs)

FILE defaults to $XDG_CONFIG_HOME/schedule-kick/config.json (~/.config/...), DIR to
$XDG_STATE_HOME/schedule-kick (~/.local/state/...). --run-as, started as root: the config and the token files are
root's and read as root, then everything else runs as USER (README, Keep-on as its own user).
See fork-kit/schedule-kick/README.md.
Exit: 0 fine (a rate-limit pause included), 1 an entry failed or the tick broke (the next tick tries again), 2 the
config was refused (nothing sent)."""


class ConfigError(Exception):
    pass


class Entry:
    def __init__(self, repo, workflow, cron, ref, inputs, grace=GRACE_MINUTES, holds=()):
        self.repo, self.workflow, self.cron, self.ref, self.inputs = repo, workflow, cron, ref, inputs
        self.holds = holds
        self.grace = datetime.timedelta(minutes=grace)
        self.key = f'{repo.lower()} {workflow}'

    def slot(self, now):
        """The slot a tick at `now` handles: the last one at least the grace ago."""
        return self.cron.last_slot(now - self.grace)


class HeadsEntry:
    def __init__(self, repo, workflow, grace, per_pass, jobs_per_10=headsmod.JOBS_PER_10_MINUTES,
                 jobs_per_hour=headsmod.JOBS_PER_HOUR, max_hold=headsmod.HOLD_MINUTES, quiet=headsmod.QUIET_MINUTES,
                 jobs_per_run=headsmod.JOBS_PER_RUN):
        self.repo, self.workflow, self.per_pass = repo, workflow, per_pass
        self.jobs_per_10, self.jobs_per_hour, self.jobs_per_run = jobs_per_10, jobs_per_hour, jobs_per_run
        self.grace = datetime.timedelta(minutes=grace)
        self.max_hold = datetime.timedelta(minutes=max_hold)
        self.quiet = datetime.timedelta(minutes=quiet) if quiet else None     # 0: no quiet check
        self.key = f'heads {repo.lower()} {workflow}'


class KeepOnEntry:
    """`workflows`: the named workflows kept on. `every`: every workflow of the repository is kept on except the
    ones `off` names, each with the reason it is meant to be off. `max_backoff`: the longest wait (seconds) between
    two list calls while the list stays unchanged (0: a call every pass). `actions_switch`: Actions itself is kept on
    for the repository too."""

    def __init__(self, repo, workflows, every=False, off=None, per_pass=KEEP_ON_PER_PASS, max_backoff=KEEP_ON_BACKOFF,
                 actions_switch=False):
        self.repo, self.workflows, self.every, self.off = repo, workflows, every, dict(off or {})
        self.per_pass, self.max_backoff, self.actions_switch = per_pass, max_backoff, actions_switch


class Config:
    """`auth` (kind, path) is the default login; `auth_by_owner` {lower-case owner: (owner, kind, path)} the login
    of each owner it names (authByOwner)."""

    def __init__(self, path, auth, entries, heads=(), keep_on=(), auth_by_owner=None):
        self.path, self.auth, self.entries = path, auth, entries
        self.heads, self.keep_on = list(heads), list(keep_on)
        self.auth_by_owner = dict(auth_by_owner or {})

    def auth_for(self, repo):
        """(kind, path, label) of the login used for `repo`. The label names the kind and where it comes from (the
        default `auth` or the owner's authByOwner line), never a token: it goes to the status file and `check`."""
        own = self.auth_by_owner.get(repo.split('/')[0].lower())
        if own is not None:
            owner, kind, path = own
            return kind, path, f'{kind} (authByOwner {owner})'
        kind, path = self.auth
        return kind, path, f'{kind} (auth)'

    def unused_owners(self):
        repos = {r.split('/')[0].lower() for r in [e.repo for e in self.entries] + [h.repo for h in self.heads]
                 + [k.repo for k in self.keep_on]}
        return sorted(owner for key, (owner, _, _) in self.auth_by_owner.items() if key not in repos)


def _now():
    return datetime.datetime.now(UTC)


def parse_time(text):
    """An ISO time GitHub or this tool wrote, as an aware UTC time; None if it is not one."""
    if not isinstance(text, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    return when.astimezone(UTC) if when.tzinfo else None


# -- config ---------------------------------------------------------------------------------------------------------

def read_token(path):
    """The token in `path`: a plain file of this user, readable by nobody else, one word. Refused otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError as e:
        raise ConfigError(f'tokenFile {path}: cannot open it without following a link ({e.strerror})') from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ConfigError(f'tokenFile {path}: not a plain file')
        if st.st_uid != os.getuid():
            raise ConfigError(f'tokenFile {path}: owned by uid {st.st_uid}, not by the user this runs as')
        if st.st_mode & 0o077:
            raise ConfigError(f'tokenFile {path}: group or others can use it (mode {st.st_mode & 0o777:o}); '
                              'chmod 600 it')
        data = os.read(fd, 4097)
    finally:
        os.close(fd)
    try:
        token = data.decode('ascii').strip()
    except UnicodeDecodeError:
        raise ConfigError(f'tokenFile {path}: not one plain token') from None
    if len(data) > 4096 or not token or not re.fullmatch(r'[\x21-\x7e]+', token):
        raise ConfigError(f'tokenFile {path}: not one plain token')
    return token


def plain(text):
    """A string with no control character (C0, DEL, C1, the line and paragraph separators) and no lone surrogate:
    safe in argv, a path or JSON."""
    return isinstance(text, str) and not any(ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f or ord(c) in (0x2028, 0x2029)
                                             or 0xd800 <= ord(c) <= 0xdfff for c in text)


def _safe_folder(st):
    """A folder above gh-as that only a trusted owner can change (root's sticky /tmp is fine)."""
    if st.st_uid not in TRUSTED_OWNERS:
        return False
    return not st.st_mode & 0o022 or (st.st_mode & stat.S_ISVTX and st.st_uid == 0)


def gh_as_path(path, where='auth'):
    """The real path of the gh-apps kit's gh-as: a program owned by root (TRUSTED_OWNERS) that group and others
    cannot change, in folders only root can change. A user's own copy (~/.local/bin/gh-as) is refused: it could be
    anything, a shim with the person's own gh login too."""
    if os.path.basename(path) != 'gh-as':
        raise ConfigError(f'{where}.ghAs {path}: must be the gh-apps kit\'s gh-as, never gh itself')
    real = os.path.realpath(path)
    try:
        st = os.stat(real)
    except OSError:
        raise ConfigError(f'{where}.ghAs {path}: no such program') from None
    if os.path.basename(real) != 'gh-as' or not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        raise ConfigError(f'{where}.ghAs {path}: no such program (it is {real})')
    if st.st_uid not in TRUSTED_OWNERS or st.st_mode & 0o022:
        raise ConfigError(f'{where}.ghAs {path}: {real} must be root-owned and not writable by group or others '
                          '(the gh-apps kit installs it so); a user\'s own copy is never used')
    folder = os.path.dirname(real)
    while True:
        try:
            safe = _safe_folder(os.stat(folder))
        except OSError:
            safe = False
        if not safe:
            raise ConfigError(f'{where}.ghAs {path}: folder {folder} can be changed by someone other than root')
        if folder == os.path.dirname(folder):
            break
        folder = os.path.dirname(folder)
    return real


def _auth(raw, where='auth'):
    if not isinstance(raw, dict) or len(raw) != 1 or set(raw) - {'tokenFile', 'ghAs'}:
        raise ConfigError(f'{where} must be exactly one of {{"tokenFile": "/abs/path"}} or '
                          '{"ghAs": "/abs/path/gh-as"} (a person\'s own gh login is never used)')
    (kind, path), = raw.items()
    if not plain(path) or not os.path.isabs(path):
        raise ConfigError(f'{where}.{kind} must be an absolute path (no control characters)')
    if kind == 'tokenFile':
        read_token(path)                                        # checked now; read again for each tick
        return ('tokenFile', path)
    return ('ghAs', gh_as_path(path, where))


class _Object(dict):
    """A JSON object that keeps its pairs as written: json.loads keeps only the last of a key given twice."""

    def __init__(self, pairs):
        super().__init__(pairs)
        self.pairs = pairs


def _auth_by_owner(raw):
    """authByOwner: {"OWNER": auth} -> {lower-case owner: (OWNER, kind, path)}, each login checked as `auth` is."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_AUTH_BY_OWNER:
        raise ConfigError(f'authByOwner must be an object of at most {MAX_AUTH_BY_OWNER} owners, each '
                          '{"OWNER": {"tokenFile": ...} or {"ghAs": ...}}')
    out = {}
    for owner, auth in getattr(raw, 'pairs', raw.items()):
        if not OWNER_RE.match(owner):
            raise ConfigError(f'authByOwner: {owner!r} is not a GitHub owner name')
        if owner.lower() in out:
            raise ConfigError(f'authByOwner: {owner} is listed twice (owner names do not tell case apart)')
        out[owner.lower()] = (owner, *_auth(auth, f'authByOwner.{owner}'))
    return out


def _entry(raw, n, default_grace=GRACE_MINUTES):
    where = f'entries[{n}]'
    if not isinstance(raw, dict):
        raise ConfigError(f'{where} must be an object')
    unknown = set(raw) - ENTRY_KEYS
    if unknown:
        raise ConfigError(f'{where}: unknown key {sorted(unknown)[0]!r} (keys: {", ".join(sorted(ENTRY_KEYS))})')
    for key in ('repo', 'workflow', 'cron', 'ref'):
        if not isinstance(raw.get(key), str):
            raise ConfigError(f'{where}.{key} is missing or not a string')
    _repo(raw, where)
    if not WORKFLOW_RE.match(raw['workflow']):
        raise ConfigError(f'{where}.workflow {raw["workflow"]!r} is not a workflow file name (name.yml)')
    if not REF_RE.match(raw['ref']) or '..' in raw['ref'] or raw['ref'].endswith('/'):
        raise ConfigError(f'{where}.ref {raw["ref"]!r} is not a branch or tag name')
    try:
        line = cronmod.Cron(raw['cron'])
    except cronmod.CronError as e:
        raise ConfigError(f'{where}.cron: {e}') from None
    if line.last_slot(_now()) is None:
        raise ConfigError(f'{where}.cron {raw["cron"]!r} never comes')
    inputs = raw.get('inputs', {})
    if not isinstance(inputs, dict) or len(inputs) > MAX_INPUTS:
        raise ConfigError(f'{where}.inputs must be an object of at most {MAX_INPUTS} inputs')
    for key, value in inputs.items():
        if not INPUT_RE.match(key) or not isinstance(value, str) or len(value) > 1000 or not plain(value):
            raise ConfigError(f'{where}.inputs.{key}: names are letters, digits, _ and -; values are one-line '
                              'strings without control characters (write true, not a JSON true)')
    wait, gap = grace(raw, where, default_grace), line.min_gap()
    if gap is not None and gap < wait + TICK_MINUTES:
        raise ConfigError(f'{where}.cron {raw["cron"]!r}: slots {gap} minutes apart, less than graceMinutes ({wait}) '
                          f'+ the {TICK_MINUTES}-minute tick: each dispatch would land after the next slot and count '
                          f'for it, so only every other slot would run. Lower graceMinutes to '
                          f'{max(gap - TICK_MINUTES, 0)} (0 is safe with late-check); a line with slots under '
                          f'{TICK_MINUTES} minutes apart cannot be kicked at all')
    holds = raw.get('holds', [])
    if not isinstance(holds, list) or not all(isinstance(h, str) and HOLD_RE.match(h) for h in holds):
        raise ConfigError(f'{where}.holds must list hold names (letters, digits, . _ and -)')
    return Entry(raw['repo'], raw['workflow'], line, raw['ref'], dict(inputs), wait, tuple(holds))


def _repo(raw, where):
    if not isinstance(raw.get('repo'), str) or not REPO_RE.match(raw['repo']) or raw['repo'].split('/')[1] in ('.', '..'):
        raise ConfigError(f'{where}.repo {raw.get("repo")!r} is not OWNER/NAME')
    return raw['repo']


def _workflow(value, where):
    if not isinstance(value, str) or not WORKFLOW_RE.match(value):
        raise ConfigError(f'{where} {value!r} is not a workflow file name (name.yml)')
    return value


def _object(raw, where, keys):
    if not isinstance(raw, dict):
        raise ConfigError(f'{where} must be an object')
    unknown = set(raw) - keys
    if unknown:
        raise ConfigError(f'{where}: unknown key {sorted(unknown)[0]!r} (keys: {", ".join(sorted(keys))})')


def _heads_entry(raw, n):
    where = f'heads[{n}]'
    _object(raw, where, HEADS_KEYS)
    repo, workflow = _repo(raw, where), _workflow(raw.get('workflow'), f'{where}.workflow')
    wait = raw.get('graceMinutes', headsmod.GRACE_MINUTES)
    if type(wait) is not int or not 0 <= wait <= headsmod.MAX_GRACE_MINUTES:
        raise ConfigError(f'{where}.graceMinutes must be a whole number of minutes, 0 to {headsmod.MAX_GRACE_MINUTES}')
    per_pass = raw.get('maxPerPass', headsmod.PER_PASS)
    if type(per_pass) is not int or not 1 <= per_pass <= headsmod.MAX_PER_PASS:
        raise ConfigError(f'{where}.maxPerPass must be a whole number, 1 to {headsmod.MAX_PER_PASS}')
    # by default above the grace (a config from before quietMinutes with a long grace still loads)
    quiet = raw.get('quietMinutes', headsmod.QUIET_MINUTES if headsmod.QUIET_MINUTES > wait else 2 * wait)
    if type(quiet) is not int or not (quiet == 0 or wait < quiet <= headsmod.MAX_QUIET_MINUTES):
        raise ConfigError(f'{where}.quietMinutes must be 0 (off) or a whole number of minutes above graceMinutes '
                          f'({wait}), at most {headsmod.MAX_QUIET_MINUTES}')
    caps = []
    for key, default, top in (('maxHostedJobsPer10Minutes', headsmod.JOBS_PER_10_MINUTES, headsmod.MAX_JOBS),
                              ('maxHostedJobsPerHour', headsmod.JOBS_PER_HOUR, headsmod.MAX_JOBS),
                              ('hostedJobsPerRun', headsmod.JOBS_PER_RUN, headsmod.MAX_JOBS_PER_RUN)):
        value = raw.get(key, default)
        if type(value) is not int or not 1 <= value <= top:
            raise ConfigError(f'{where}.{key} must be a whole number, 1 to {top}')
        caps.append(value)
    hold = raw.get('maxHoldMinutes', headsmod.HOLD_MINUTES)
    if type(hold) is not int or not 1 <= hold <= headsmod.MAX_HOLD_MINUTES:
        raise ConfigError(f'{where}.maxHoldMinutes must be a whole number of minutes, 1 to {headsmod.MAX_HOLD_MINUTES}')
    return HeadsEntry(repo, workflow, wait, per_pass, caps[0], caps[1], hold, quiet, caps[2])


def _keep_on_entry(raw, n):
    where = f'keepOn[{n}]'
    _object(raw, where, KEEP_ON_KEYS)
    repo, workflows, every = _repo(raw, where), raw.get('workflows'), raw.get('every', False)
    if type(every) is not bool:
        raise ConfigError(f'{where}.every must be true or false')
    switch = raw.get('actionsSwitch', False)
    if type(switch) is not bool:
        raise ConfigError(f'{where}.actionsSwitch must be true or false')
    backoff = raw.get('maxBackoffSeconds', KEEP_ON_SWITCH_BACKOFF if switch else KEEP_ON_BACKOFF)
    if type(backoff) is not int or not 0 <= backoff <= MAX_KEEP_ON_BACKOFF:
        raise ConfigError(f'{where}.maxBackoffSeconds must be a whole number of seconds, 0 to {MAX_KEEP_ON_BACKOFF}')
    if every:
        if 'workflows' in raw:
            raise ConfigError(f'{where}: give "workflows" or "every": true, not both')
        off = raw.get('off')
        if not isinstance(off, dict) or len(off) > MAX_KEEP_ON_OFF:
            raise ConfigError(f'{where}.off must be an object of at most {MAX_KEEP_ON_OFF} workflow file names, '
                              'each with the reason it is meant to be off ({} when none is: "every" turns on all the '
                              'others)')
        for name, why in off.items():
            _workflow(name, f'{where}.off name')
            if not isinstance(why, str) or not why.strip() or len(why) > MAX_OFF_REASON:
                raise ConfigError(f'{where}.off[{name!r}] must be the reason it is meant to be off '
                                  f'(1 to {MAX_OFF_REASON} characters)')
        per_pass = raw.get('maxPerPass', KEEP_ON_PER_PASS)
        if type(per_pass) is not int or not 1 <= per_pass <= MAX_KEEP_ON_PER_PASS:
            raise ConfigError(f'{where}.maxPerPass must be a whole number, 1 to {MAX_KEEP_ON_PER_PASS}')
        return KeepOnEntry(repo, [], True, off, per_pass, backoff, switch)
    for key in ('off', 'maxPerPass'):
        if key in raw:
            raise ConfigError(f'{where}.{key} goes with "every": true (a named entry keeps on only what it names)')
    if not isinstance(workflows, list) or not 1 <= len(workflows) <= MAX_KEEP_ON_WORKFLOWS:
        raise ConfigError(f'{where}.workflows must be a list of 1 to {MAX_KEEP_ON_WORKFLOWS} workflow file names')
    names = [_workflow(w, f'{where}.workflows[{i}]') for i, w in enumerate(workflows)]
    if len(set(names)) != len(names):
        raise ConfigError(f'{where}.workflows names a workflow twice')
    return KeepOnEntry(repo, names, max_backoff=backoff, actions_switch=switch)


def _list(raw, key, most, parse, ident):
    items = raw.get(key, [])
    if not isinstance(items, list) or len(items) > most:
        raise ConfigError(f'{key} must be a list of at most {most} entries')
    out, seen = [], set()
    for n, item in enumerate(items):
        entry = parse(item, n)
        if ident(entry) in seen:
            raise ConfigError(f'{key}[{n}]: {ident(entry)} is listed twice')
        seen.add(ident(entry))
        out.append(entry)
    return out


def grace(raw, where, default):
    value = raw.get('graceMinutes', default)
    if type(value) is not int or not 0 <= value <= MAX_GRACE_MINUTES:
        raise ConfigError(f'{where}.graceMinutes must be a whole number of minutes, 0 to {MAX_GRACE_MINUTES}')
    return value


def load_config(path, root_only=False):
    """The config, every part checked; ConfigError (nothing is sent) for anything it does not know. `root_only`
    (--run-as): refused when anyone but the user this runs as, root, could have written it."""
    try:
        with open(path, 'rb') as f:
            st = os.fstat(f.fileno())
            if root_only and (st.st_uid != os.geteuid() or st.st_mode & 0o022):
                raise ConfigError(f'{path}: with --run-as it must be root\'s and not writable by group or others')
            data = f.read(MAX_CONFIG_BYTES + 1)
    except OSError as e:
        raise ConfigError(f'{path}: cannot read it ({e.strerror})') from None
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError(f'{path}: larger than {MAX_CONFIG_BYTES} bytes')
    try:
        raw = json.loads(data, object_pairs_hook=_Object)
    except ValueError as e:
        raise ConfigError(f'{path}: not JSON ({e})') from None
    if not isinstance(raw, dict):
        raise ConfigError(f'{path}: must be a JSON object')
    unknown = set(raw) - {'version', 'auth', 'authByOwner', 'entries', 'graceMinutes', 'heads', 'keepOn', '//'}
    if unknown:
        raise ConfigError(f'{path}: unknown key {sorted(unknown)[0]!r}')
    if raw.get('version') != VERSION:
        raise ConfigError(f'{path}: version must be {VERSION}')
    try:
        auth = _auth(raw.get('auth'))
        by_owner = _auth_by_owner(raw.get('authByOwner'))
        default_grace = grace(raw, 'config', GRACE_MINUTES)
        entries = raw.get('entries', [])
        if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
            raise ConfigError(f'entries must be a list of at most {MAX_ENTRIES} entries')
        out, seen = [], set()
        for n, item in enumerate(entries):
            entry = _entry(item, n, default_grace)
            if entry.key in seen:
                raise ConfigError(f'entries[{n}]: {entry.repo} {entry.workflow} is listed twice (one entry per '
                                  'workflow: the run list cannot tell two entries apart)')
            seen.add(entry.key)
            out.append(entry)
        heads = _list(raw, 'heads', MAX_HEADS, _heads_entry, lambda h: h.key)
        keep_on = _list(raw, 'keepOn', MAX_KEEP_ON, _keep_on_entry, lambda k: k.repo.lower())
        if not (out or heads or keep_on):
            raise ConfigError('nothing to do: give entries, heads or keepOn (at least one entry)')
        cfg = Config(path, auth, out, heads, keep_on, by_owner)
        for n, k in enumerate(keep_on):
            if k.actions_switch and cfg.auth_for(k.repo)[0] != 'tokenFile':
                raise ConfigError(f'keepOn[{n}].actionsSwitch needs a tokenFile login for {k.repo} (a token with '
                                  'Administration: read and write), not ghAs')
    except ConfigError as e:
        raise ConfigError(f'{path}: {e}') from None
    return cfg


def _login(kind, path):
    if kind == 'tokenFile':
        return TokenApi(read_token(path))
    return GhAsApi(path, os.path.expanduser('~'))


def _budget(name):
    """An API budget attribute of the login the last call used (kick.py and heads.py read it right after)."""
    return property(lambda self: getattr(self.last, name, None), lambda self, value: setattr(self.last, name, value))


def _routed(name):
    def call(self, repo, *args, **kwargs):
        self.last = self.logins[self.cfg.auth_for(repo)[:2]]
        return getattr(self.last, name)(repo, *args, **kwargs)
    return call


class ByOwner:
    """Each call goes to the login of its repository's owner (authByOwner, else auth). One client per login, so
    two owners with the same token file share its budget. `remaining` and the rest are those of the login the last
    call used. A rate limit or a low budget of any login still pauses every entry (as with one login): never more
    calls, only fewer."""

    remaining, reset = _budget('remaining'), _budget('reset')
    graphql_remaining, graphql_reset = _budget('graphql_remaining'), _budget('graphql_reset')
    runs_since, dispatch = _routed('runs_since'), _routed('dispatch')     # no `run`: nothing calls it here, and
    # routed to a gh-as login it would reach GhAsApi.run, the subprocess runner, with the repository as the program
    graphql, get_json = _routed('graphql'), _routed('get_json')     # heads.py's pass and its run cap
    workflows, enable = _routed('workflows'), _routed('enable')
    actions_enabled, turn_actions_on = _routed('actions_enabled'), _routed('turn_actions_on')
    latest_run = _routed('latest_run')                                  # heads.py's quiet check
    branch_exists = _routed('branch_exists')                            # keepon.py's Actions probe
    # every call heads.py, keepon.py and kick.py make on `api` is routed above, or is a budget or deadline():
    # AuthByOwner.test_by_owner_answers_every_call_its_callers_make reads the calls from their source

    def __init__(self, cfg, login=_login):
        self.cfg = cfg
        self.logins = {}
        for kind, path in [cfg.auth] + [(k, p) for _, k, p in cfg.auth_by_owner.values()]:
            if (kind, path) not in self.logins:
                self.logins[(kind, path)] = login(kind, path)
        self.last = self.logins[cfg.auth]

    def deadline(self, seconds):
        """One end for every login's calls (github.py's deadline())."""
        for login in self.logins.values():
            if hasattr(login, 'deadline'):
                login.deadline(seconds)


def make_api(cfg):
    """The default login alone (as before authByOwner), or one login per owner."""
    if not cfg.auth_by_owner:
        return _login(*cfg.auth)
    return ByOwner(cfg)


# -- state ----------------------------------------------------------------------------------------------------------

def state_folder(path):
    """The state folder, made if missing (0700); refused if it is a link or another user's."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
    except OSError as e:
        raise ConfigError(f'state folder {path}: {e.strerror}') from None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ConfigError(f'state folder {path}: not a folder of this user that only it can write')
    return path


def become(name):
    """From root to the user `name` for good (its groups too): what root read stays in memory, nothing else is done as
    root. ConfigError when that cannot be done; nothing may run after one."""
    if os.geteuid() != 0:
        raise ConfigError('--run-as must be started as root (its system unit does)')
    try:
        user = pwd.getpwnam(name)
    except KeyError:
        raise ConfigError(f'--run-as {name}: no such user (schedule-kick-install --system-keep-on makes it)') from None
    if user.pw_uid == 0 or user.pw_gid == 0:
        raise ConfigError(f'--run-as {name}: is root, or in its group')
    try:
        os.initgroups(name, user.pw_gid)
        os.setresgid(user.pw_gid, user.pw_gid, user.pw_gid)
        os.setresuid(user.pw_uid, user.pw_uid, user.pw_uid)
    except OSError as e:
        raise ConfigError(f'--run-as {name}: {e.strerror}') from None
    os.environ['HOME'] = user.pw_dir


def write_readable(path, data):
    """write_json(), and for keep-on's status file (no secret in it) readable by every user: with --run-as the ones who
    look at it, the gardener's daily report too, are not the user that wrote it."""
    write_json(path, data, 0o644 if os.path.basename(path) == 'keep-on-status.json' else 0o600)


def write_json(path, data, mode=0o600):
    """Written whole or not at all: a temporary file in the same folder, flushed, then renamed over `path`."""
    folder = os.path.dirname(path)
    tmp = os.path.join(folder, f'.{os.path.basename(path)}.tmp-{os.getpid()}')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def load_state(path, warn):
    """The state file; a missing one is empty, and a broken or unknown one is reported and read as empty (it only
    saves API calls: the run list still stops a second run)."""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {'version': VERSION, 'entries': {}}
    except (OSError, ValueError) as e:
        warn(f'state file {path} cannot be read ({e}); starting from empty state (the run list guards)')
        return {'version': VERSION, 'entries': {}}
    if not isinstance(raw, dict) or raw.get('version') != VERSION or not isinstance(raw.get('entries'), dict):
        warn(f'state file {path} is not version {VERSION} state; starting from empty state (the run list guards)')
        return {'version': VERSION, 'entries': {}}
    raw['entries'] = {k: v for k, v in raw['entries'].items() if isinstance(v, dict)}
    if not isinstance(raw.get('heads', {}), dict):
        warn(f'state file {path}: its heads part is broken; read as empty (the check suites guard)')
        raw['heads'] = {}
    return raw


def waiting_until(text, now):
    """The time in `text` while it is still ahead, but at most MAX_WAIT ahead (later means the clock jumped back:
    the wait is dropped, not kept for days); else None."""
    until = parse_time(text)
    if until is not None and now < until <= now + MAX_WAIT:
        return until
    return None


# -- the tick -------------------------------------------------------------------------------------------------------

def epoch(seconds):
    """An epoch time GitHub gave, as a UTC time; None when it is missing or no time at all."""
    try:
        return datetime.datetime.fromtimestamp(seconds, UTC) if seconds is not None else None
    except (OverflowError, ValueError, OSError, TypeError):
        return None


def counts(row, entry, slot):
    """A run that is this slot's run: `schedule` or `workflow_dispatch`, on the entry's ref, since the slot. A
    pull_request or push run (anyone can make one) or a run on another branch never holds off the dispatch."""
    return row['event'] in COUNTED_EVENTS and row['branch'] == entry.ref and row['time'] >= slot


def fail(state, key, now, message):
    """An error for one entry: it waits (BACKOFF, doubling, at most MAX_WAIT) before its next call."""
    old = state['entries'].get(key, {})
    failures = int(old.get('failures', 0)) + 1 if type(old.get('failures', 0)) is int else 1
    delay = min(BACKOFF * 2 ** min(failures - 1, 10), MAX_WAIT)
    state['entries'][key] = dict(old, failures=failures, retryAfter=iso(now + delay), error=message)


def held(entry, folder, now):
    """Why a declared hold (<state dir>/holds/<name>.json) keeps this entry from starting, or None. A file without
    `until` holds until it is removed; one that cannot be read holds too."""
    for name in entry.holds:
        try:
            with open(os.path.join(folder, 'holds', name + '.json'), encoding='utf-8') as f:
                raw = json.load(f)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            return f'{name}: unreadable hold file'
        if not isinstance(raw, dict):
            return f'{name}: unreadable hold file'
        until = parse_time(raw.get('until'))
        if raw.get('until') is not None and until is None:
            return f'{name}: unreadable hold file ("until")'
        if until is None or now < until:
            why = raw.get('why')
            return (f'{name}{f" until {iso(until)}" if until else ""}: '
                    f'{why if isinstance(why, str) and plain(why) else "no reason given"}')
    return None


def _request(entry):
    """What a dispatch sends for `entry`: a change to ref or inputs is a new request that can rescue the slot."""
    return {'ref': entry.ref, 'inputs': dict(entry.inputs)}


def refused_dispatch(e):
    """True for a 422 refusal about the dispatch request itself (wrong inputs, no workflow_dispatch trigger, missing
    ref): retrying the same request cannot fix it. A workflow or repository switched off at the moment (ENTRY_WIDE),
    rate limits, and other 4xx/5xx (401, 403, 404, 409, ...) keep the retry backoff so a transient token or access
    fault can still rescue the same slot."""
    return e.status == 422 and not e.rate_limited and not any(p.search(str(e)) for p in headsmod.ENTRY_WIDE)


def _same_refusal(old, entry, slot):
    """True when `old` is a complete refusal record of this exact slot, cron and dispatch request. An old or partial
    record (without `request` or `error`) does not match, so it cannot hide work."""
    return (old.get('result') == 'refused' and old.get('slot') == iso(slot) and old.get('cron') == entry.cron.line
            and old.get('request') == _request(entry) and isinstance(old.get('error'), str) and bool(old['error']))


def kick_one(entry, api, state, now, folder):
    """(result, message) for one entry; state['entries'][key] updated in place."""
    slot = entry.slot(now)
    old = state['entries'].get(entry.key, {})
    if old.get('slot') == iso(slot) and old.get('cron') == entry.cron.line:
        if old.get('result') in ('ran', 'dispatched'):
            return 'done', f'slot {iso(slot)} already {old["result"]}'
    hold = held(entry, folder, now)
    if hold:        # nothing recorded: the first tick after it handles the latest slot, so one run, not one per slot
        return 'held', hold
    if _same_refusal(old, entry, slot):
        return 'refused', f'slot {iso(slot)} refused (not sent again): {old["error"]}'
    wait = waiting_until(old.get('retryAfter'), now)
    if wait is not None:
        return 'waiting', f'after {old.get("failures", 1)} error(s), next try after {iso(wait)}'
    try:
        rows = api.runs_since(entry.repo, entry.workflow, entry.ref, slot)
        for row in rows:
            row['time'] = parse_time(row['created'])
        if any(row['time'] is None for row in rows):
            raise ApiError(f'runs of {entry.repo} {entry.workflow}: a run without a readable created time')
        if any(counts(row, entry, slot) for row in rows):
            result = 'ran'
        else:
            try:
                api.dispatch(entry.repo, entry.workflow, entry.ref, entry.inputs)
            except ApiError as e:
                if refused_dispatch(e):
                    error = str(e)[:300] or f'HTTP {e.status}'
                    state['entries'][entry.key] = {
                        'cron': entry.cron.line, 'slot': iso(slot), 'result': 'refused', 'at': iso(now),
                        'request': _request(entry), 'error': error, 'told': False,
                    }
                    return 'refused', f'slot {iso(slot)} refused (not sent again): {error}'
                raise
            result = 'dispatched'
    except ApiError as e:
        if e.rate_limited:      # the budget, not this entry: the pause holds every entry, no backoff of its own
            return 'paused', f'GitHub API budget used up: paused until {iso(limited(state, now, e))} ({e})'
        fail(state, entry.key, now, str(e))
        return 'error', str(e)
    state['entries'][entry.key] = {'cron': entry.cron.line, 'slot': iso(slot), 'result': result, 'at': iso(now)}
    return result, f'slot {iso(slot)}: ' + ('a run exists' if result == 'ran' else
                                             f'workflow_dispatch sent ({entry.ref})')


def pause(state, now, until=None):
    """Every entry waits until GitHub's reset: PAUSE without one (or one already past), at most MAX_WAIT. A pause
    already running that ends later stays (a retry-after, then the same answer's low budget with a nearer reset).
    Returns the end of the pause now in force."""
    if until is None or until <= now:
        until = now + PAUSE
    until = min(until, now + MAX_WAIT)
    current = waiting_until(state.get('pauseUntil'), now)
    if current is not None and current > until:
        return current
    state['pauseUntil'] = iso(until)
    return until


def limited(state, now, e):
    """GitHub refused a call for the rate limit (ApiError e): pause for its retry-after, else until its reset.
    Returns the end of the pause."""
    return pause(state, now, now + datetime.timedelta(seconds=e.retry_after) if e.retry_after else epoch(e.reset))


def tick(cfg, state_dir, api, now=None, out=sys.stdout, err=sys.stderr, alert=None):
    """One tick over every entry. Returns the exit code."""
    now = now or _now()
    folder = state_folder(state_dir)
    lock = open(os.path.join(folder, 'lock'), 'a')
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('schedule-kick: another tick is running; this one does nothing', file=out)
            return 0
        return _tick(cfg, folder, api, now, out, err, alert)
    finally:
        lock.close()


def _tick(cfg, folder, api, now, out, err, alert=None):
    state_path = os.path.join(folder, 'state.json')
    state = load_state(state_path, lambda m: print(f'schedule-kick: {m}', file=err))
    keys = {e.key for e in cfg.entries}
    state['entries'] = {k: v for k, v in state['entries'].items() if k in keys}
    state['heads'] = {k: v for k, v in state.get('heads', {}).items() if k in {h.key for h in cfg.heads}}
    status, failed, run_counts = {}, False, {}      # run_counts: the heads' run cap, one count a repository a tick
    paused = waiting_until(state.get('pauseUntil'), now)

    def heads_alert(text, **event):
        from .keepon import channel_alert
        sent, why = (alert or channel_alert)(text, **event)
        if not sent:
            print(f'schedule-kick: alert not sent ({why}): {text}', file=err)
        return sent

    jobs = [(e.key, f'{e.repo} {e.workflow}', lambda e=e: kick_one(e, api, state, now, folder),
             lambda e, m: fail(state, e.key, now, m), e) for e in cfg.entries]
    jobs += [(h.key, f'{h.repo} {h.workflow} heads',
              lambda h=h: headsmod.reconcile(h, api, state, now, parse_time, waiting_until, BACKOFF, MAX_WAIT,
                                             lambda: write_json(state_path, state),
                                             lambda e: limited(state, now, e), heads_alert,
                                             lambda: getattr(api, 'remaining', None) is not None
                                             and api.remaining < MIN_REMAINING, run_counts, folder),
              lambda h, m: headsmod.fail(state, h.key, now, m, BACKOFF, MAX_WAIT), h) for h in cfg.heads]
    for key, label, work, on_fault, item in jobs:
        if paused is not None:
            status[key] = {'result': 'paused', 'message': f'GitHub API budget: paused until {iso(paused)}'}
            continue
        before = json.dumps(state, sort_keys=True)
        try:
            result, message = work()
        except Exception as e:      # noqa: BLE001 - one entry's fault never stops the entries after it
            result, message = 'error', f'internal error: {type(e).__name__}: {e}'
            on_fault(item, message)
        low = [(n, getattr(api, f, None), getattr(api, r, None)) for n, f, r in
               (('REST', 'remaining', 'reset'), ('GraphQL', 'graphql_remaining', 'graphql_reset'))]
        low = [(n, left, reset) for n, left, reset in low if left is not None and left < MIN_REMAINING]
        if result != 'done' and low:
            resets = [t for t in (epoch(reset) for _, _, reset in low) if t is not None]
            pause(state, now, max(resets) if resets else None)
            message += ''.join(f' (only {left} {"GraphQL " if n == "GraphQL" else ""}API calls left: pausing)'
                               for n, left, _ in low)
        changed = json.dumps(state, sort_keys=True) != before
        status[key] = {'result': result, 'message': message}
        line = f'schedule-kick: {label}: {result}: {message}'
        print(line, file=err if result in ('error', 'refused') else out)
        failed |= result == 'error' or (result == 'refused' and changed)
        if changed:
            write_json(state_path, state)       # after each entry: a stop half-way keeps what is done
        paused = waiting_until(state.get('pauseUntil'), now)
        if result == 'refused' and isinstance(item, Entry):
            _tell_refused(item, state, state_path, now, heads_alert)
    for key, _, _, _, item in jobs:
        status[key]['auth'] = cfg.auth_for(item.repo)[2]       # which login, never a token
    if paused is not None:
        print(f'schedule-kick: GitHub API budget: paused until {iso(paused)}', file=err)
    else:
        state.pop('pauseUntil', None)           # over, or a time the clock jumped back from
    write_json(state_path, state)
    refused = any(v['result'] == 'refused' for v in status.values())
    tick_status = {'version': VERSION, 'at': iso(now), 'ok': not failed and paused is None and not refused,
                   'config': cfg.path, 'entries': status}
    if paused is not None:
        tick_status['pausedUntil'] = iso(paused)
    write_json(os.path.join(folder, 'status.json'), tick_status)
    if paused is not None:
        _tell_pause(state, state_path, now, paused, heads_alert)
    return 1 if failed else 0


def _tell_refused(entry, state, state_path, now, send):
    """Tell the owner once about a refused dispatch; retry at most once an hour if the send fails or stops."""
    from .keepon import ALERT_EVERY
    mark = state['entries'].get(entry.key)
    if not isinstance(mark, dict) or mark.get('result') != 'refused' or mark.get('told') is True:
        return
    tried = parse_time(mark.get('alertTriedAt'))
    if tried is not None and now - ALERT_EVERY < tried <= now:
        return
    mark['alertTriedAt'] = iso(now)
    write_json(state_path, state)       # before the send: a hang or stop waits its hour too
    if send(f'{entry.repo} {entry.workflow}: GitHub refused workflow_dispatch for slot {mark.get("slot")} '
            f'(ref {entry.ref}, not sent again for this request): {mark.get("error")}',
            event=REFUSED_EVENT):
        mark['told'] = True
        mark.pop('alertTriedAt', None)
        write_json(state_path, state)


def _tell_pause(state, state_path, now, paused, send):
    """The owner hears of a pause once (keep-on's api-budget message, keep-on's hourly limit): any tick in a pause
    sends it unless one was tried within the hour, so a tick stopped before the send leaves it to the next one. The
    try is saved first: a send that hangs and is stopped waits its hour too."""
    from .keepon import ALERT_EVERY, BUDGET_EVENT
    last = state.get('budgetTriedAt')
    if isinstance(last, str) and iso(now - ALERT_EVERY) < last <= iso(now):
        return
    state['budgetTriedAt'] = iso(now)
    write_json(state_path, state)
    send(f'schedule-kick: the GitHub API budget of its token is used up or nearly (GitHub refused a call, or few '
         f'calls are left): no scheduled run or heads dispatch goes out until {iso(paused)}. Every token of one '
         'GitHub user shares that budget, so something else is using it up. The tick goes on by itself after it.',
         event=BUDGET_EVENT)


# -- command line ---------------------------------------------------------------------------------------------------

def default_config():
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'schedule-kick', 'config.json')


def default_state_dir():
    base = os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')
    return os.path.join(base, 'schedule-kick')


def broken(e, state_dir, err):
    """The tick broke (a fault outside one entry): say so on stderr and in the status file, so `status` and
    `systemctl --user --failed` show it; the next tick tries again."""
    message = f'the tick broke: {type(e).__name__}: {e}'
    print(f'schedule-kick: {message}', file=err)
    try:
        write_json(os.path.join(state_folder(state_dir), 'status.json'),
                   {'version': VERSION, 'at': iso(_now()), 'ok': False, 'error': message, 'entries': {}})
    except Exception as e2:         # noqa: BLE001 - nothing more to do than say so
        print(f'schedule-kick: cannot write the status file either: {e2}', file=err)
    return 1


def refuse(message, state_dir, out_err, status='status.json', write=write_json):
    """Config refused: say so on stderr (the journal) and in the status file; nothing is sent."""
    print(f'schedule-kick: refused, nothing sent: {message}', file=out_err)
    if state_dir:
        try:
            folder = state_folder(state_dir)
            write(os.path.join(folder, status),
                  {'version': VERSION, 'at': iso(_now()), 'ok': False, 'error': message, 'entries': {}})
            if status == 'keep-on-status.json':
                from . import keepon
                keepon.refused(folder, message, _now(), out_err, write)
        except (ConfigError, OSError) as e:
            print(f'schedule-kick: cannot write the status file either: {e}', file=out_err)
    return 2


def main(argv, api_factory=make_api, out=sys.stdout, err=sys.stderr):
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(USAGE, file=out)
        return 0
    parser = argparse.ArgumentParser(prog='schedule-kick', add_help=False)
    parser.add_argument('command', choices=('tick', 'keep-on', 'check', 'status', 'late-check'))
    parser.add_argument('--config')
    parser.add_argument('--state-dir')
    parser.add_argument('--keep-on', dest='keep_on_status', action='store_true')
    parser.add_argument('--accept')
    parser.add_argument('--run-as')
    try:
        a = parser.parse_args(argv)
    except SystemExit:
        print(USAGE, file=err)
        return 2
    if a.command == 'late-check':
        from . import late
        return late.main(os.environ, out, err)
    state_dir = a.state_dir or default_state_dir()
    if (a.keep_on_status and a.command != 'status') or (a.accept is not None and a.command != 'keep-on') \
            or (a.run_as is not None and a.command not in ('keep-on', 'check')):
        print(USAGE, file=err)
        return 2
    if a.command == 'status':
        name = 'keep-on-status.json' if a.keep_on_status else 'status.json'
        try:
            with open(os.path.join(state_dir, name), encoding='utf-8') as f:
                status = json.load(f)
        except (OSError, ValueError) as e:
            print(f'schedule-kick: no readable status in {state_dir} ({e})', file=err)
            return 1
        print(json.dumps(status, indent=1, sort_keys=True), file=out)
        return 0 if status.get('ok') is True else 1
    write, problem, api = write_json, None, None
    try:
        cfg = load_config(a.config or default_config(), root_only=a.run_as is not None)
        if a.command == 'keep-on' and a.accept is None and cfg.keep_on:
            api = api_factory(cfg)              # reads the token files: before root is given up
    except ConfigError as e:
        problem = str(e)
    if a.run_as is not None:
        try:
            become(a.run_as)
        except ConfigError as e:
            return refuse(str(e), None, err)    # still root: no file is written
        write = write_readable
    if problem is not None:
        return refuse(problem, state_dir if a.command in ('tick', 'keep-on') else None, err,
                      'keep-on-status.json' if a.command == 'keep-on' else 'status.json', write)
    if a.command == 'keep-on':
        from . import keepon
        if a.accept is not None:
            try:
                return keepon.accept(cfg, state_folder(state_dir), a.accept, _now(), out, err, write)
            except ConfigError as e:
                print(f'schedule-kick keep-on: {e}', file=err)
                return 2
        if not cfg.keep_on:
            print(f'schedule-kick keep-on: no keepOn in {cfg.path}: nothing to do', file=out)
            return 0
        try:
            folder = state_folder(state_dir)
            return keepon.run(cfg, folder, api, _now(), out, err, write, waiting_until, pause, epoch, MIN_REMAINING)
        except ConfigError as e:
            return refuse(str(e), state_dir, err, 'keep-on-status.json', write)
        except Exception as e:      # noqa: BLE001 - a broken pass must not leave an old `ok: true` behind
            print(f'schedule-kick keep-on: the pass broke: {type(e).__name__}: {e}', file=err)
            try:
                write(os.path.join(state_folder(state_dir), 'keep-on-status.json'),
                      {'version': VERSION, 'at': iso(_now()), 'ok': False,
                       'error': f'{type(e).__name__}: {e}', 'targets': {}})
            except Exception:       # noqa: BLE001
                pass
            try:                    # the owner hears of it (at most once an hour), a full disk too
                keepon.broken(state_folder(state_dir), f'keep-on: a pass broke, nothing more is kept on until it '
                              f'is fixed: {type(e).__name__}: {e}', _now(), err)
            except Exception:       # noqa: BLE001
                pass
            return 1
    if a.command == 'check':
        now = _now()

        def login(repo):
            return f'; auth {cfg.auth_for(repo)[2]}'
        for e in cfg.entries:
            print(f'{e.repo} {e.workflow} ({e.cron.line}, ref {e.ref}, grace {e.grace.seconds // 60} min): '
                  f'slot to handle now {iso(e.slot(now))}{login(e.repo)}', file=out)
        for h in cfg.heads:
            print(f'{h.repo} {h.workflow}: heads without a run get one dispatch after {h.grace.seconds // 60} min, '
                  f'at most {h.per_pass} a pass, while the repository started fewer than {h.jobs_per_10} hosted '
                  f'jobs in 10 minutes and {h.jobs_per_hour} in an hour (held at most '
                  f'{h.max_hold.total_seconds() // 60:.0f} min); '
                  + (f'alert when one waits {int(h.quiet.total_seconds()) // 60} min and the repository has no new run'
                     if h.quiet else 'no quiet alert') + login(h.repo), file=out)
        for k in cfg.keep_on:
            if k.every:
                off = f'{len(k.off)} meant to be off: {", ".join(sorted(k.off))}' if k.off else 'none meant to be off'
                print(f'{k.repo}: keep-on turns back on every workflow ({off}; at most {k.per_pass} a pass)'
                      f'{login(k.repo)}', file=out)
            else:
                print(f'{k.repo}: keep-on turns back on {", ".join(k.workflows)}{login(k.repo)}', file=out)
            if k.actions_switch:
                print(f'{k.repo}: keep-on turns Actions itself back on too (the token needs Administration: read and '
                      'write)', file=out)
        for owner in cfg.unused_owners():
            print(f'warning: authByOwner {owner}: no entry, heads or keepOn repository of this owner uses it',
                  file=out)
        if cfg.keep_on:
            # the last keep-on pass's warnings (an `off` name that matches no workflow, workflows held since the
            # first pass): check itself makes no call, so it shows what the last pass saw
            try:
                with open(os.path.join(state_dir, 'keep-on-status.json'), encoding='utf-8') as f:
                    last = json.load(f)
            except (OSError, ValueError):
                last = None
            warnings = last.get('warnings') if isinstance(last, dict) else None
            for w in warnings if isinstance(warnings, list) else ():
                text = ''.join(c if c.isprintable() else '?' for c in f'(keep-on pass at {last.get("at")}): {w}')
                print(f'warning {text}', file=out)
            from . import keepon
            for text in keepon.channel_problems():
                print(f'warning alert channel: {text}', file=out)
        print(f'config fine: {len(cfg.entries)} entries, {len(cfg.heads)} heads, {len(cfg.keep_on)} keepOn, '
              f'auth {cfg.auth[0]}' + ''.join(f', authByOwner {o} {k}' for o, k, _ in cfg.auth_by_owner.values()),
              file=out)
        return 0
    try:
        api = api_factory(cfg)
        return tick(cfg, state_dir, api, out=out, err=err)
    except ConfigError as e:
        # after the config loaded (the login, the state folder): an old `ok: true` must not stay behind. A state
        # folder that is itself refused cannot take the status either; refuse() says so and goes on.
        return refuse(str(e), state_dir, err)
    except Exception as e:          # noqa: BLE001 - a broken tick must not leave an old `ok: true` behind
        return broken(e, state_dir, err)
