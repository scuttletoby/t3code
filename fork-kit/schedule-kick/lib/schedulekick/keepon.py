"""keep-on: turn the named workflows back on when something switches them off (fork-kit/schedule-kick/README.md,
Keep-on).

Something outside this repository's control sets a few workflows to `disabled_manually` on a 20-minute grid, and
GitHub drops every event of a workflow while it is off. `schedule-kick keep-on`, run by its own timer every few
seconds, makes one workflow-list call per `keepOn` entry and turns back on (PUT .../enable) each workflow the entry
names that is `disabled_manually` or `disabled_inactivity`. Every re-enable is one ALERT line in the journal, counts
in keep-on.json and is told to the owner through the machine's alert channel (fork-kit/common/README.md); a target it
cannot turn back on (missing, a state it does not know, an API refusal) is an error line, exit 1, and an alert too
(GitHub's rate-limit refusal is a pause, not an error: The API budget, below).
Each target sends at most one message of a kind an hour. A re-enable within that hour is not lost: `pending` is written
before the call and counts up, and goes only after a send works, so a failed send, a stop half-way or a second
switch-off is told by a later pass.

An entry with `"actionsSwitch": true` also keeps Actions itself on for the repository (the target `SWITCH`): each time
the workflow list is due, one read of the repository's Actions setting (with its ETag) comes first, and a setting that
is off is turned on, at the first pass too. It needs a token with Administration: read and write; without it the read
or the turning on is refused, which is an error and an alert, and the setting is asked for again only after HOLD (a
refusal, unlike a 304, counts against the API budget). Turning it on sends back the policy (`allowed_actions`,
`sha_pinning_required`) of the last answer that said on, then reads the setting again and says in the re-enable
message whether the policy is as before; another one is also an error of that pass, since switching Actions off and
on must not widen which actions may run.

An entry with `"every": true` keeps every workflow of its repository on except the ones its `off` list names (without
case), each with the reason it is meant to be off. Its first pass (no `OWNER/REPO *` record yet) turns nothing on: it
holds the ones it would turn on and tells the owner once; `schedule-kick keep-on --accept OWNER/REPO` (accept())
clears the held list. A pass turns on at most maxPerPass, the first ones in name order; more is an error and an
alert (at most once an hour, whatever goes off in between), and the rest wait CAP_WAIT (`capWait`: when each began to
wait), so the owner can put one in `off`, then go on maxPerPass a pass. One whose last try failed (`failedAt`) goes
after the others, so it never keeps them off. Messages go out after every entry's enables are done and written; each
target tries one at most once an hour, and a pass stops sending at its first failed send, so a missing or hanging alert
channel never holds up the enables. A workflow a named entry kept on
(its re-enable counter) is not held at the first pass. It reads one page of the list; a full page is an error, since it
cannot tell it saw every workflow.

Each re-enable says what GitHub's state tells about who switched it off (WHO): `disabled_manually` is a person or a
token (the repository's API does not say which), `disabled_inactivity` is GitHub itself.

It never switches a workflow or Actions off, and it never touches a workflow its entry does not name: the GitHub client has no
call that switches one off (github.py), and only the named rows (or, with `every`, the rows not in `off`) are acted on.

Cheap when nothing changes (`lists` in keep-on.json, one record per repository): the list call sends the ETag of the
last answer (If-None-Match), and GitHub's 304 (free of the rate limit) reuses that answer's rows. A repository whose
list came back unchanged with nothing to turn on and no error waits longer before its next call: 30 s, 60 s, ... up
to the entry's maxBackoffSeconds (default 60, with `actionsSwitch` 15: a call every pass); its targets keep the last call's status meanwhile. Any change, enable,
error, config change of the entry or of its login, or `--accept` is back to a call every pass. A record that is
missing, broken or of another shape is no record: a full list call, as before. The 304 trusts that GitHub's ETag
changes with any row (it is a hash of the body, which has each workflow's `state`). Should it ever not, a switch-off
must not stay hidden for good: a call more than FULL_EVERY after the last full answer goes without the ETag.

A passing fault of a list call (no answer from GitHub, such as a name that does not resolve for a few seconds while
the machine's updates restart its resolver, or GitHub's 5xx; github.py has already tried it again for ~20 s) is
printed on every pass but is not an error until SHAKY_PASSES passes within SHAKY_WINDOW had one: `shakyAt` in
keep-on.json keeps the times of the last ones (missing or of another shape: none). A good pass does not set it back,
so a list that fails on every other pass is an error at its third fault too, and a pass that made no list call (the
list unchanged lately) counts for nothing. Only then does the pass exit 1 and alert. A refusal (401, 403, 404), a
failed enable and every other fault fail the pass at once, as before (a rate-limit refusal apart: a pause).

GitHub can also block Actions on a whole repository on its side: every workflow reads `active`, the repository's
Actions setting reads enabled, and still every dispatch is refused with HTTP 422 "Actions has been disabled for this
repository" (12-12, hours long). The workflow list cannot show that, so every PROBE_EVERY each entry's repository gets
one probe: a workflow_dispatch of one of its active workflows (one the entry keeps on) on PROBE_REF, a branch that does
not exist, which starts no run. Only GitHub's usual answer to that (NO_REF: 422 "No ref found for: ...") means Actions
takes dispatches; the block's 422 is the target `OWNER/REPO#actions` "Actions off (blocked by GitHub)": an error on
every pass (exit 1) until a later probe gets NO_REF, and ONE alert-channel message (`told` only after a send works; a
failed send is tried again an hour later). GitHub answers the block before it looks for the branch (12-12, tested on a
blocked repository), so a block never reads as NO_REF. Any other answer (another 4xx, a 5xx, no network, the time of
the pass; a 404 may be a login that lost access) is a warning and keeps what the last probe found. A probe GitHub
takes (204: a branch of that name exists, and it got a real run) is an error on every pass with ONE message, and that
repository is not probed again (no run every PROBE_EVERY): every PROBE_EVERY one read asks whether the branch is still
there, and the probe starts again once it is gone. `probes` in keep-on.json (one record per repository: the last
probe's time, the block, the branch found) is missing in older state and read as none: the first pass probes. A pass
whose list call fails (or that is paused, a low budget included) makes no probe and shows the last probe's status. So
does a pass that finds the setting of an `actionsSwitch` entry off: that 422 is the setting's, not a block by GitHub.

All of a pass's GitHub calls, their retries and a gh-as that hangs included, end within PASS_SECONDS (the client's
deadline(), shared by every entry): a call after that fails at once as a passing fault, so the pass always writes
its state, `shakyAt` included, well inside the unit's TimeoutStartSec (2 min), before it sends any alert.

The API budget. Every token of one GitHub user shares one budget, so something else can use it up. Fewer than
`min_remaining` calls left is a low-budget pause until GitHub's reset: keep-on tells the owner once (event
`api-budget`, at most once an hour) and goes on as before (an unchanged answer is a free 304, and turning things back
on is its job). A rate-limit refusal (403/429) is a hard pause (`pauseHard`): no call at all until it ends. It is not
an error (the budget is shared, and this kit's own calls are mostly free 304s: something else used it up): the targets
it holds read `paused`, no target alerts, the pass exits 0, and the owner is told once through the same `api-budget`
message (at most once an hour, low budget or refusal) that the budget is used up until the reset. The first pass after
it calls again; a target error left by an older version's refusal clears at its next good answer. A re-enable after a
pause began says so.

A message that cannot be sent is kept (`alertFailed` in keep-on.json, with when and why) until one goes out, and the
status file shows it as a warning of each repository, so the gardener's daily report shows a keep-on nobody hears. A
problem is told at most once an hour while it stays the same; another problem (its text up to the first colon
differs) is told at once. A pass that cannot write its state (a full disk) still makes its calls and turns things
on, and says so through broken(): at most once an hour, held by the time of the file `keep-on.alerted`, since dating
a file needs no free space.
"""
import datetime, fcntl, json, os, re, subprocess

from .github import LIST_LIMIT, ApiError, _workflow_rows, actions_blocked, actions_policy, etag_text, iso

TURNED_ON = ('disabled_manually', 'disabled_inactivity')   # the off states keep-on turns back on
ALERT_EVERY = datetime.timedelta(hours=1)                    # one alert channel message per target and hour at most
VERSION = 1
KIT = 'schedule-kick'
EVENT = 'workflow-off'
SWITCH = '(Actions setting)'    # an actionsSwitch entry's target for the repository's own setting: no workflow file name
SWITCH_EVENT = 'actions-off'
BUDGET_EVENT = 'api-budget'     # a low-budget pause began
BROKEN_EVENT = 'keep-on-broken'     # a pass that broke or cannot write its state
STAMP = 'keep-on.alerted'       # its time: the last broken() message (its own file: a full disk can still date it)
CAP_WAIT = datetime.timedelta(minutes=10)   # the owner's time to put a workflow over maxPerPass in `off`
HOLD = datetime.timedelta(minutes=5)    # after a refused read or change of the Actions setting
WHO = {   # what GitHub's workflow state says about who switched a workflow off
    'disabled_manually': 'GitHub says a person or a token switched it off (the repository API does not say who; '
                         "the owner's security log does: action:workflows.disable_workflow)",
    'disabled_inactivity': 'GitHub switched it off itself, after 60 days without activity in the repository',
    'off': "a person or a token with Administration switched Actions off for the whole repository (the owner's security "
           'log says who)',
}
GONE = 'deleted'          # a workflow whose file is gone: nothing to keep on
STEP = 15                 # seconds: the timer's period; the first longer wait is twice this
SLACK = 5                 # seconds: a timer pass a little early still counts as due
QUIET = ('on', 'off', 'held')   # the results of a pass that changed nothing
FULL_EVERY = datetime.timedelta(minutes=10)   # a list call without the ETag at least this often
SHAKY_PASSES = 3          # passes with a passing list fault within SHAKY_WINDOW before it is an error (alert, exit 1)
SHAKY_WINDOW = datetime.timedelta(minutes=10)
PROBE_EVERY = datetime.timedelta(minutes=15)   # one probe dispatch per repository at most this often
PROBE_REF = 'schedule-kick-probe-no-such-branch'   # a dispatch on a branch that does not exist starts no run
NO_REF = re.compile(r'\bNo ref found\b', re.I)  # GitHub's answer to the probe while Actions takes dispatches
PROBE = '#actions'         # the status key of a repository's probe: OWNER/REPO#actions (not a workflow target)
PASS_SECONDS = 60         # all of a pass's GitHub calls together, retries included: the unit's TimeoutStartSec is 2 min


def _record(repo, r):
    """The `lists` record of `repo` (lower case) as written by _remember(), or None (no record: a full list call).
    Its cached status names only that repository's targets: a corrupt record cannot add rows for other ones."""
    if not isinstance(r, dict) or not isinstance(r.get('shape'), str) or type(r.get('wait')) is not int \
            or r['wait'] < 0 or not isinstance(r.get('next'), (str, type(None))) \
            or not isinstance(r.get('fullAt'), (str, type(None))) \
            or (r.get('etag') is not None and etag_text(r['etag']) != r['etag']) \
            or not isinstance(r.get('warnings'), list) or not all(isinstance(w, str) for w in r['warnings']) \
            or not isinstance(r.get('status'), dict) or not all(
                isinstance(v, dict) and v.get('result') in QUIET and isinstance(v.get('message'), str)
                for v in r['status'].values()) \
            or not all(k.startswith(f'{repo} ') for k in r['status']):
        return None
    try:
        r['rows'] = _workflow_rows(r.get('rows'), 'cached rows')
    except ApiError:
        return None
    return r


def _shape(entry, login):
    """What the cached status depends on: the entry's config and the login (kind, path) its repository uses. A change
    of either makes the next pass call."""
    return json.dumps([entry.workflows, entry.every, entry.off, entry.per_pass, entry.actions_switch, list(login)],
                      sort_keys=True)


def _etag(r, now):
    """The ETag to send: the record's, unless its last full answer is FULL_EVERY old or more (or in the future)."""
    if r is None or r['fullAt'] is None or not iso(now - FULL_EVERY) < r['fullAt'] <= iso(now):
        return None
    return r['etag']


def _due(r, shape, entry, now):
    """Is a list call due? Yes without a record, after a config or login change, at no wait, or once the wait is over
    (a `next` further ahead than the longest wait is a clock that went back: due)."""
    if r is None or r['shape'] != shape or r['wait'] == 0 or r['next'] is None:
        return True
    return not iso(now) < r['next'] <= iso(now + datetime.timedelta(seconds=entry.max_backoff))


def _load(path, warn):
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {'version': VERSION, 'targets': {}, 'lists': {}, 'probes': {}}
    except (OSError, ValueError) as e:
        warn(f'keep-on state {path} cannot be read ({e}); starting from empty state')
        return {'version': VERSION, 'targets': {}, 'lists': {}, 'probes': {}}
    if not isinstance(raw, dict) or raw.get('version') != VERSION or not isinstance(raw.get('targets'), dict):
        warn(f'keep-on state {path} is not version {VERSION} state; starting from empty state')
        return {'version': VERSION, 'targets': {}, 'lists': {}, 'probes': {}}
    raw['targets'] = {k: v for k, v in raw['targets'].items() if isinstance(v, dict)}
    probes = raw.get('probes')      # missing in state from before it: no probe yet, the next pass probes
    raw['probes'] = {k: v for k, v in (probes.items() if isinstance(probes, dict) else ()) if isinstance(v, dict)}
    lists = raw.get('lists')        # missing in state from before it: no ETag, a call every pass until quiet
    raw['lists'] = {k: v for k, v in (lists.items() if isinstance(lists, dict) else ()) if _record(k, v) is not None}
    return raw


def channel_alert(text, event=EVENT, read_channel=None, run=subprocess.run):
    """Send `text` as `event` through the machine file's alert channel. (sent, why): (False, reason) without a channel or when
    the command fails; never raises."""
    try:
        if read_channel is None:
            import alert as alert_channel                       # fork-kit/common/alert.py, copied beside the kit
            section, env = alert_channel.read(), alert_channel.environment(KIT, event)
        else:
            section, env = read_channel()
        if section is None:
            return False, 'no alert channel in the machine file (journal only)'
        r = run(section['command'], input=text, capture_output=True, text=True, env=env,
                timeout=section.get('timeoutSeconds', 60))
        return (True, '') if r.returncode == 0 else (False, f'alert command exit {r.returncode}')
    except Exception as e:      # noqa: BLE001 - an alert that cannot be sent is logged, never fatal
        return False, f'alert not sent: {type(e).__name__}: {e}'


def _kind(message):
    """What makes two problems the same for the hourly limit: the text up to its first colon (the call and what went
    wrong, without the details of GitHub's answer, which can differ every time)."""
    return str(message).partition(':')[0]


def _show(policy):
    return ', '.join(f'{k} {json.dumps(v)}' for k, v in sorted(policy.items())) if policy else 'none'


def _policy_said(kept, got):
    """The re-enable message's sentence on the allowed actions: `kept` (sent back) against `got` (read after)."""
    if kept is None:
        return ('Keep-on never saw the allowed actions while Actions was on, so it could not send them back: check '
                'them in the repository\'s Actions settings.')
    if got is None or any(got.get(k) != v for k, v in kept.items()):
        return (f'GitHub now has {_show(got)} where it had {_show(kept)}: set the allowed actions again in the '
                'repository\'s Actions settings.')
    return f'The allowed actions are as before ({_show(kept)}).'


def stamp_ready(folder):
    """Make STAMP, dated 1970, when it is missing: a pass with room on the disk makes it, so a full disk later still
    has a file to date."""
    path = os.path.join(folder, STAMP)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        os.utime(path, (0, 0))
    except OSError:
        pass        # there already (the usual case), or no room: broken() says so if it is ever needed


def broken(folder, text, now, err, send=None):
    """Tell the owner keep-on cannot do its job right (a pass that broke, a state it cannot write), at most once an
    hour. The hour is held by STAMP's time, not by the state file, which may be what cannot be written. A STAMP that
    cannot be dated sends nothing (that would be a message every pass): the journal line stays."""
    path, at = os.path.join(folder, STAMP), now.timestamp()
    try:
        last = os.stat(path, follow_symlinks=False).st_mtime
        if at - ALERT_EVERY.total_seconds() < last <= at:
            return
        os.utime(path, (at, at), follow_symlinks=False)
    except OSError as e:
        print(f'schedule-kick keep-on: no message sent, {STAMP} cannot be dated ({e}): {text}', file=err)
        return
    sent, why = (send or channel_alert)(text, event=BROKEN_EVENT)
    if not sent:
        print(f'schedule-kick keep-on: {why} (tried again in an hour)', file=err)


def channel_problems():
    """Why the user this runs as cannot send an alert, [] when it can: read from the machine file, nothing is sent."""
    try:
        import alert as alert_channel
        section = alert_channel.read()
        return ['none in the machine file (journal only)'] if section is None else alert_channel.user_problems(section)
    except Exception as e:      # noqa: BLE001 - `check` says it and goes on
        return [f'{type(e).__name__}: {e}']


def run(cfg, folder, api, now, out, err, write_json, waiting_until, pause, epoch, min_remaining, send=channel_alert):
    """One keep-on pass over every keepOn entry. Returns the exit code."""
    lock = open(os.path.join(folder, 'keep-on.lock'), 'a')
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('schedule-kick keep-on: another pass is running; this one does nothing', file=out)
            return 0
        stamp_ready(folder)
        return _pass(cfg, folder, api, now, out, err, write_json, waiting_until, pause, epoch, min_remaining, send)
    finally:
        lock.close()


def refused(folder, message, now, err, write_json, send=channel_alert):
    """The config or a token was refused, so nothing is kept on: tell the owner, at most once an hour while it is the
    same refusal (another one is told at once). The rest of the state stays as it is."""
    with open(os.path.join(folder, 'keep-on.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        path = os.path.join(folder, 'keep-on.json')
        state = _load(path, lambda m: print(f'schedule-kick keep-on: {m}', file=err))
        last, kind = state.get('refusedAt'), _kind(message)
        if isinstance(last, str) and iso(now - ALERT_EVERY) < last <= iso(now) \
                and state.get('refusedWhat', kind) == kind:
            return
        state.update(refusedAt=iso(now), refusedWhat=kind)
        text = f'keep-on keeps nothing on: {message}'
        try:
            write_json(path, state)
        except OSError as e:
            stamp_ready(folder)
            broken(folder, f'{text} (and it cannot write its state in {folder}: {e})', now, err, send)
            return
        sent, why = send(text)
        if not sent:
            print(f'schedule-kick keep-on: {why} (tried again in an hour)', file=err)
            state['alertFailed'] = {'at': iso(now), 'why': why, 'label': 'keep-on'}
        elif state.pop('alertFailed', None) is None:
            return
        try:
            write_json(path, state)
        except OSError as e:
            print(f'schedule-kick keep-on: cannot write {path}: {e}', file=err)


def _count(value):
    """A counter from the state file; 0 for anything that is not one."""
    return value if type(value) is int and value > 0 else 0


def _switch_record(t):
    """The last answer about the Actions setting in its target, as _etag() reads it, or None (asked in full)."""
    if type(t.get('enabled')) is not bool or not isinstance(t.get('fullAt'), str) or etag_text(t.get('etag')) is None:
        return None
    return t


def _minutes(span):
    return f'{int(span.total_seconds()) // 60} minutes'


def _over_cap(entry, base, turn, failed_at, now):
    """(the names of `turn` to turn on in this pass, the ones that wait). `turn` is in name order; `failed_at` has the
    time of the last try of each that failed. Keeps base['capWait']: {name: when it began to wait}."""
    old = base.pop('capWait', None)
    waits = {n: at for n, at in (old.items() if isinstance(old, dict) else ()) if n in turn and isinstance(at, str)}
    ready = [n for n in turn if not iso(now - CAP_WAIT) < waits.get(n, '') <= iso(now)]
    now_on = sorted(ready, key=lambda n: (failed_at.get(n, ''), n))[:entry.per_pass]
    later = [n for n in turn if n not in now_on]
    # its wait begins once; one that was tried already (and failed) has none
    waits = {n: waits.get(n, iso(now)) for n in later if n not in failed_at}
    if waits:
        base['capWait'] = waits
    return now_on, later


def _held(t):
    """The `every` entry's names held since its first pass, or None when there was no first pass yet (no state, or
    state this version cannot read: the next pass is a first pass again, which only reports)."""
    held = t.get('held')
    return held if isinstance(held, list) and all(isinstance(h, str) for h in held) else None


def accept(cfg, folder, repo, now, out, err, write_json):
    """`schedule-kick keep-on --accept OWNER/REPO`: the owner's word that the workflows the `every` entry found off
    at its first pass may be turned on. It clears the held list; the next pass turns them on (under maxPerPass)."""
    entry = next((e for e in cfg.keep_on if e.every and e.repo.lower() == repo.lower()), None)
    if entry is None:
        print(f'schedule-kick keep-on: {repo} has no "every" entry in {cfg.path}: nothing to accept', file=err)
        return 1
    path = os.path.join(folder, 'keep-on.json')
    with open(os.path.join(folder, 'keep-on.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)            # waits for a running pass (each is at most 2 minutes)
        state = _load(path, lambda m: print(f'schedule-kick keep-on: {m}', file=err))
        t = state['targets'].get(f'{entry.repo.lower()} *')
        held = _held(t) if isinstance(t, dict) else None
        if held is None:
            print(f'schedule-kick keep-on: {entry.repo}: no first pass yet, nothing to accept (the first pass only '
                  'reports what it would turn on)', file=err)
            return 1
        t.update(held=[], heldTold=True, acceptedAt=iso(now))
        state['lists'].pop(entry.repo.lower(), None)    # the next pass calls and turns them on
        write_json(path, state)
    names = ', '.join(held) if held else 'none'
    print(f'schedule-kick keep-on: {entry.repo}: accepted; held until now: {names}. The next pass turns on the ones '
          'still off', file=out)
    if len(held) > entry.per_pass:
        print(f'schedule-kick keep-on: {entry.repo}: that is {len(held)}, more than maxPerPass {entry.per_pass}: '
              f'it turns on the first {entry.per_pass} in name order and alerts; the rest wait {_minutes(CAP_WAIT)}, '
              f'then go on {entry.per_pass} a pass. Put the ones meant to be off in "off" before that', file=out)
    return 0


def _pass(cfg, folder, api, now, out, err, write_json, waiting_until, pause, epoch, min_remaining, send):
    if callable(getattr(api, 'deadline', None)):
        api.deadline(PASS_SECONDS)
    path = os.path.join(folder, 'keep-on.json')
    state = _load(path, lambda m: print(f'schedule-kick keep-on: {m}', file=err))
    keys = {f'{e.repo.lower()} {w}' for e in cfg.keep_on for w in e.workflows + [SWITCH] * e.actions_switch}
    every = tuple(f'{e.repo.lower()} ' for e in cfg.keep_on if e.every)
    state['targets'] = {k: v for k, v in state['targets'].items() if k in keys or k.startswith(every)}
    repos = {e.repo.lower() for e in cfg.keep_on}
    lists = state['lists'] = {k: v for k, v in state['lists'].items() if k in repos}
    probes = state['probes'] = {k: v for k, v in state['probes'].items() if k in repos}
    fetched = []    # (entry, shape, rows, etag, time of the last full answer, unchanged) of each list call this pass
    status, warnings, failed = {}, [], False
    shaky = []      # (targets, message) of each list call that failed with a passing fault this pass
    paused = waiting_until(state.get('pauseUntil'), now)
    if paused is None:
        state.pop('pauseHard', None)    # that pause is over: a low-budget one begun by this pass is not hard
    hard = paused is not None and state.get('pauseHard') is True   # a rate-limit refusal: no call until it ends
    paused_before, hard_before, low_left = paused, hard, None
    outbox = []     # alert-channel messages: sent after every entry's enables, so a hanging command cannot stall them
    unsaved = None  # why the state file could not be written (a full disk): the pass goes on, broken() tells

    def save():
        nonlocal unsaved
        try:
            write_json(path, state)
        except OSError as e:
            unsaved = unsaved or f'{type(e).__name__}: {e}'

    def alert(t, field, label, text, done=None, what=None, event=None):
        """Queue a message. `t[field]` is when this target last tried one: sent or not, it waits an hour (a missing
        or broken channel is one line an hour, not one a pass), unless `what` (the kind of problem) differs from the
        last one tried. `done` runs once the message went out."""
        outbox.append((t, field, label, text, done, event or (SWITCH_EVENT if label.endswith(SWITCH) else EVENT),
                       what))

    def problem(key, label, message, field='alertedAt'):
        t = state['targets'].setdefault(key, {})
        line = f'schedule-kick keep-on: {label}: error: {message}'
        print(line, file=err)
        # the cap alert has its own field, so every one is the same problem: one an hour
        alert(t, field, label, f'{label}: keep-on cannot keep it on: {message}',
              what=None if field == 'capAlertedAt' else _kind(message))
        t['error'] = message
        status[key] = {'result': 'error', 'message': message}

    def tell(entry, label, t):
        """The owner hears of the re-enables since the last message. `pending` goes only when the message went out;
        until then a later pass tries again (at most once an hour)."""
        pending = t['pending'] if isinstance(t.get('pending'), dict) else {}
        was, times = pending.get('was'), _count(pending.get('times'))
        often = f' {times} times since the last message' if times > 1 else ''
        if label.endswith(SWITCH):
            policy = pending.get('policy')
            meant = ('If it is meant to be off, take "actionsSwitch" out of the keepOn entry first. ' + (
                policy if isinstance(policy, str) else 'Check that the allowed actions in the repository\'s Actions '
                'settings are still the ones you chose.'))
        elif entry.every:
            meant = 'If it is meant to be off, add it to "off" with the reason.'
        else:
            meant = 'If it is meant to be off, take it out of the keepOn entry.'
        budget = pending.get('pausedUntil')
        budget = (f' Its GitHub API budget was low then (paused until {budget}): something else is using up the '
                  'budget its token shares.') if isinstance(budget, str) else ''
        alert(t, 'tellTriedAt', label, f'{label}: keep-on turned it back on{often}. It was {was}; '
              f'{WHO.get(was, "GitHub does not say who switched it off")}. {meant}{budget}',
              lambda: t.pop('pending', None))

    def turn_on(entry, key, label, was, call, told=True):
        """call() turns the target on. `pending` is on disk before it, so a pass that stops after the call still
        tells the owner next pass. An ApiError of the call goes to the caller, with `pending` as it was. told=False:
        the caller tells the owner itself (after it read the setting back)."""
        t = state['targets'].setdefault(key, {})
        before = t.get('pending')
        times = max(_count(before.get('times')), 1) if isinstance(before, dict) else 0
        note = {'pausedUntil': iso(paused)} if paused is not None else {}
        t['pending'] = dict({'was': was, 'at': iso(now), 'times': times + 1}, **note)
        save()                  # a full disk: the call is made all the same (keeping it on comes first)
        try:
            call()
        except ApiError:
            t.pop('pending')
            if before is not None:
                t['pending'] = before
            raise
        t.pop('error', None)
        t.pop('failedAt', None)
        t['reenabled'] = _count(t.get('reenabled')) + 1
        t['lastReenabled'] = iso(now)
        t['lastState'] = was
        message = f'was {was}: turned back on (re-enable number {t["reenabled"]} since the state began); {WHO[was]}'
        print(f'schedule-kick keep-on: ALERT {label}: {message}', file=out)
        if told:
            tell(entry, label, t)
        status[key] = {'result': 're-enabled', 'message': message}

    def limited(e, keys=()):
        """A rate-limit refusal: a hard pause, and `keys` (the targets the refused call was for) read paused."""
        nonlocal paused, hard
        pause(state, now, now + datetime.timedelta(seconds=e.retry_after) if e.retry_after else epoch(e.reset))
        paused = waiting_until(state.get('pauseUntil'), now)
        hard = paused is not None
        if hard:
            state['pauseHard'] = True
        for key in keys:
            status[key] = {'result': 'paused',
                           'message': f'GitHub API budget used up: paused until {iso(paused)} ({e})'}

    def keep_actions_on(entry, key, label):
        """The repository's Actions setting: read it, and turn it on when it is off. False: an error."""
        t = state['targets'].setdefault(key, {})
        if waiting_until(t.get('holdUntil'), now) is not None and isinstance(t.get('error'), str):
            problem(key, label, t['error'])
            return False
        t.pop('holdUntil', None)
        doing, reading = 'cannot read the Actions setting', True
        try:
            on, etag, policy = api.actions_enabled(entry.repo, etag=_etag(_switch_record(t), now))
            if on is None:
                on = t['enabled']
            else:
                t.update(enabled=on, etag=etag, fullAt=iso(now))
                pending = t.get('pending')
                if on and isinstance(pending, dict) and not isinstance(pending.get('policy'), str):
                    # turned on by a pass that could not read it back (stopped, or a passing fault): compare now
                    pending['policy'] = _policy_said(actions_policy(t.get('policy')), policy)
                if on and policy is not None:
                    t['policy'] = policy    # what to send back should something switch Actions off
            if not on:
                kept = actions_policy(t.get('policy'))
                doing, reading = 'Actions is off for the whole repository, and turning it on failed', False
                turn_on(entry, key, label, 'off', lambda: api.turn_actions_on(entry.repo, kept), told=False)
                t.pop('etag', None)         # that answer predates the change: the next read is a full one
                doing, reading = 'Actions was turned back on, but reading the setting again failed', True
                back, etag, got = api.actions_enabled(entry.repo)
                t.update(enabled=back is True, etag=etag, fullAt=iso(now))
                if back is not True:
                    raise ApiError('GitHub still says Actions is off for the repository')
                said = t['pending']['policy'] = _policy_said(kept, got)
                if kept is None:
                    t['policy'] = got
                tell(entry, label, t)
                if said.startswith('GitHub now has'):  # an error of this pass; the message above says it already
                    message = f'Actions is back on, but its allowed actions changed: {said}'
                    print(f'schedule-kick keep-on: {label}: error: {message}', file=err)
                    status[key] = {'result': 'error', 'message': message}
                    return False
                return True
        except ApiError as e:
            if reading and e.transient and not e.rate_limited:
                shaky.append(([(key, label, None)], f'{doing}: {e}'))
                return True
            if e.rate_limited:
                limited(e, [key])
                return True
            need = ' (the token needs Administration: read and write on this repository)' if e.status in (403, 404) \
                else ''
            problem(key, label, f'{doing}: {e}{need}')
            if not e.transient:
                t['holdUntil'] = iso(now + HOLD)
            return False
        t.pop('error', None)
        if 'pending' in t:
            tell(entry, label, t)
        status[key] = {'result': 'on', 'message': 'Actions is on for the repository'}
        return True

    def probe(entry, rows, call=True):
        """The Actions probe of the entry's repository (at most every PROBE_EVERY) and its status; True: an error.
        call=False (a pass whose list call failed, or a paused one; also while an actionsSwitch entry's setting is
        off, and in the pass that turned it on): no GitHub call, the last probe's status (none
        when there was none)."""
        repo = entry.repo.lower()
        # the Actions setting off, or turned on only in this pass: the 422 would be the setting's, not GitHub's block
        setting = state['targets'].get(f'{repo} {SWITCH}', {}) if entry.actions_switch else {}
        call = call and setting.get('enabled') is not False and setting.get('lastReenabled') != iso(now)
        if not call and repo not in probes:
            return False
        p = probes.setdefault(repo, {})
        key, label = f'{repo}{PROBE}', f'{entry.repo} (Actions)'
        last = p.get('at')
        due = call and paused is None and not (isinstance(last, str) and iso(now - PROBE_EVERY) < last <= iso(now))

        def no_answer(e, what):
            warnings.append(f'{entry.repo}: {what} got no answer it knows ({e}): the last result holds')
            if e.rate_limited:
                limited(e)      # a hard pause: no more calls this pass
        if due and isinstance(p.get('refTaken'), str):
            # the probe branch exists: a dispatch would start a real run. One read instead, until it is gone
            p['at'] = iso(now)
            try:
                there = api.branch_exists(entry.repo, PROBE_REF)
            except ApiError as e:
                no_answer(e, f'the read of the branch {PROBE_REF}')
            else:
                if not there:
                    for k in ('refTaken', 'refTold', 'refTriedAt'):
                        p.pop(k, None)
                    warnings.append(f'{entry.repo}: the branch {PROBE_REF} is gone: the Actions probe starts again')
            due = False
        workflow = _probe_workflow(entry, rows) if due else None
        if workflow is not None:
            p['at'] = iso(now)
            try:
                api.dispatch(entry.repo, workflow, PROBE_REF, {}, probe=True)
            except ApiError as e:
                if actions_blocked(e):
                    p.setdefault('blockedSince', iso(now))
                    p['error'] = str(e)[:300]
                elif e.status == 422 and not e.rate_limited and NO_REF.search(str(e)):
                    for k in ('blockedSince', 'error', 'told', 'tellTriedAt'):     # GitHub's usual answer: not blocked
                        p.pop(k, None)
                    print(f'schedule-kick keep-on: {entry.repo} {workflow}: Actions probe ok ({e})', file=out)
                else:
                    no_answer(e, 'the Actions probe')
            else:
                for k in ('blockedSince', 'error', 'told', 'tellTriedAt'):          # GitHub took it: not blocked
                    p.pop(k, None)
                p.update(refTaken=iso(now), refTold=False)
        if isinstance(p.get('refTaken'), str):
            message = (f'the Actions probe dispatch of {workflow or "a workflow"} on {PROBE_REF} was taken on '
                       f'{p["refTaken"]}: a branch of that name exists and got a real run. Not probed again (no run '
                       'every 15 minutes) until the branch is deleted; whether GitHub blocks Actions is not known')
            print(f'schedule-kick keep-on: {label}: error: {message}', file=err)
            status[key] = {'result': 'error', 'message': message}
            if p.get('refTold') is not True:
                alert(p, 'refTriedAt', label, f'{entry.repo}: {message}. Delete the branch {PROBE_REF}.',
                      lambda: (p.update(refTold=True), p.pop('refTriedAt', None)))
            return True
        since = p.get('blockedSince')
        if not isinstance(since, str):
            status[key] = {'result': 'on', 'message': f'Actions takes dispatches (last probe {p.get("at", "none")})'}
            return False
        message = (f'Actions off (blocked by GitHub) since {since}: the workflows read as on, but a probe dispatch was '
                   f'refused: {p.get("error", "")}')
        print(f'schedule-kick keep-on: {label}: error: {message}', file=err)
        status[key] = {'result': 'error', 'message': message}
        if p.get('told') is not True:
            alert(p, 'tellTriedAt', label, f'{entry.repo}: {message}. Nothing on this machine can turn it back on: see '
                  "the repository's Actions tab and the account's mail from GitHub.",
                  lambda: (p.update(told=True), p.pop('tellTriedAt', None)))
        return True

    for entry in cfg.keep_on:
        prefix = f'{entry.repo.lower()} '
        whole = (f'{prefix}*', f'{entry.repo} (every workflow)', None)
        targets = [(f'{prefix}{w}', f'{entry.repo} {w}', w) for w in entry.workflows] if not entry.every else [whole]
        switch = [(f'{prefix}{SWITCH}', f'{entry.repo} {SWITCH}', None)] if entry.actions_switch else []
        old = lists.get(entry.repo.lower())
        shape = _shape(entry, cfg.auth_for(entry.repo)[:2])
        if not hard and not _due(old, shape, entry, now):     # unchanged lately: the last call's status holds until the wait is over
            status.update(old['status'])
            warnings.extend(old['warnings'])
            failed |= probe(entry, old['rows'])
            continue
        for key, label, _ in switch if not hard else ():
            failed |= not keep_actions_on(entry, key, label)
        if hard:                                # by an earlier pass or entry, or by the Actions call just made
            for key, _, _ in switch + targets:
                status.setdefault(key, {'result': 'paused', 'message': f'GitHub API budget: paused until {iso(paused)}'})
            failed |= probe(entry, None, call=False)
            continue
        try:
            sent = _etag(old, now)
            got, etag = api.workflows(entry.repo, etag=sent)
            if got is None and sent is None:
                raise ApiError(f'workflows of {entry.repo}: "not modified" without an earlier answer')
        except ApiError as e:
            if old is not None:
                old['wait'] = 0
            if e.transient and not e.rate_limited:
                shaky.append((targets, f'cannot list the workflows: {e}'))
                failed |= probe(entry, None, call=False)       # no probe, the last one's status
                continue
            if e.rate_limited:
                limited(e, [key for key, _, _ in targets])
                failed |= probe(entry, None, call=False)
                continue
            for key, label, _ in targets:
                problem(key, label, f'cannot list the workflows: {e}')
            failed = True
            probe(entry, None, call=False)
            continue
        rows = old['rows'] if got is None else got      # a 304: the cached answer still holds
        fetched.append((entry, shape, rows, etag, old['fullAt'] if got is None else iso(now),
                        old is not None and rows == old['rows']))
        by_file = {}
        for r in rows:
            if r['path'].startswith('.github/workflows/'):
                by_file.setdefault(r['path'][len('.github/workflows/'):], r)
        now_on, later = [], []      # an `every` entry's: turned on by this pass, and over maxPerPass
        if entry.every:
            if len(rows) >= LIST_LIMIT:
                problem(whole[0], whole[1], f'{len(rows)} workflows listed, a full page: keep-on reads one page and '
                        'cannot tell it saw them all (name the workflows instead)')
                failed = True
                probe(entry, rows)
                continue
            base = state['targets'].setdefault(whole[0], {})
            base.pop('error', None)
            off = {name.lower() for name in entry.off}      # GitHub's file names have a case; `off` matches without
            for name, why in entry.off.items():
                found = [f for f in sorted(by_file) if f.lower() == name.lower()]
                if not found:
                    note = 'listed as off but not in the repository (renamed or deleted? the entry can drop it)'
                    warnings.append(f'{entry.repo}: "off" names {name}, which is not in the repository (renamed or '
                                    'deleted? drop it from "off")')
                else:
                    if name not in found:
                        warnings.append(f'{entry.repo}: "off" names {name}; the repository has {", ".join(found)} '
                                        '(matched without case: write it as GitHub does)')
                    r = by_file[found[0]]
                    note = (f'listed as off but {r["state"]}: keep-on never switches a workflow off'
                            if r['state'] == 'active' else f'{r["state"]}, as meant: {why}')
                status[f'{prefix}{name}'] = {'result': 'off', 'message': note}
            mine = [name for name in sorted(by_file) if name.lower() not in off and by_file[name]['state'] != GONE]
            would = [name for name in mine if by_file[name]['state'] in TURNED_ON]
            held = _held(base)
            if held is None:
                # the first pass: the off ones are reported, none is turned on (a stale or missing `off` list must
                # not switch on, say, 29 workflows at once). `--accept` or an `off` line releases them. One a named
                # entry kept on (its re-enable counter, kept when the repository moved to `every`) is not held.
                held = [name for name in would
                        if not _count(state['targets'].get(f'{prefix}{name}', {}).get('reenabled'))]
                base.update(held=held, heldSince=iso(now), heldTold=not held)
                base.pop('acceptedAt', None)
            else:
                held = [name for name in held if name in would]    # one that came on, went into off, or is gone
                base['held'] = held
            if held and base.get('heldTold') is not True:
                alert(base, 'heldTriedAt', whole[1], f'{entry.repo}: keep-on found {len(held)} workflows off at its '
                      f'first "every" pass and turned none on: {", ".join(held)}. List each one meant to be off in '
                      f'"off" with the reason; then `schedule-kick keep-on --accept {entry.repo}` lets it turn on the '
                      'rest.', lambda base=base: (base.update(heldTold=True), base.pop('heldTriedAt', None)))
            for name in held:
                status[f'{prefix}{name}'] = {
                    'result': 'held', 'message': f'{by_file[name]["state"]} at the first pass: not turned on until '
                    f'it is in "off" or the owner runs schedule-kick keep-on --accept {entry.repo}'}
            if held:
                warnings.append(f'{entry.repo}: {len(held)} held since the first pass, not turned on: '
                                f'{", ".join(held)}')
            turn = [name for name in would if name not in held]
            tried = {name: state['targets'].get(f'{prefix}{name}', {}) for name in turn}
            failed_at = {name: t['failedAt'] for name, t in tried.items() if isinstance(t.get('failedAt'), str)}
            now_on, later = _over_cap(entry, base, turn, failed_at, now)
            for name in later:
                status[f'{prefix}{name}'] = {'result': 'held', 'message': f'{by_file[name]["state"]}: over maxPerPass '
                                             f'{entry.per_pass}, turned on by a later pass'}
                if name in failed_at:
                    status[f'{prefix}{name}'] = {'result': 'error', 'message': 'turning it back on failed at '
                                                 f'{failed_at[name]}; tried again by a later pass'}
            held = held + later
            targets = [(f'{prefix}{name}', f'{entry.repo} {name}', name) for name in mine if name not in held]
            kept = {key for key, _, _ in targets + switch} | {whole[0]}
            for name in held:
                kept.add(f'{prefix}{name}')
            state['targets'] = {k: v for k, v in state['targets'].items() if not k.startswith(prefix) or k in kept}
        first = len(outbox)
        for key, label, workflow in targets:
            if hard:                        # a rate limit earlier in this pass: no more calls
                status[key] = {'result': 'paused', 'message': f'GitHub API budget: paused until {iso(paused)}'}
                continue
            r = by_file.get(workflow)
            if r is None:
                problem(key, label, 'no such workflow in the repository (renamed or deleted? fix the config)')
                failed = True
                continue
            if r['state'] == 'active':
                t = state['targets'].setdefault(key, {})
                t.pop('error', None)
                t.pop('failedAt', None)
                if 'pending' in t:      # turned on by a pass that stopped, could not tell or told within the hour
                    tell(entry, label, t)
                status[key] = {'result': 'on', 'message': 'active'}
                continue
            if r['state'] not in TURNED_ON:
                problem(key, label, f'state {r["state"]}: keep-on turns on only {" and ".join(TURNED_ON)}')
                failed = True
                continue
            try:
                turn_on(entry, key, label, r['state'], lambda r=r: api.enable(entry.repo, r['id']))
            except ApiError as e:
                if e.rate_limited:      # a pause: turned on by the first pass after it
                    limited(e, [key])
                    continue
                problem(key, label, f'was {r["state"]}, and turning it back on failed: {e}')
                failed = True
                state['targets'][key]['failedAt'] = iso(now)
        failed |= probe(entry, rows)
        remaining = getattr(api, 'remaining', None)
        if remaining is not None and remaining < min_remaining and not hard:     # a hard pause keeps its own end
            pause(state, now, epoch(getattr(api, 'reset', None)))
            paused = waiting_until(state.get('pauseUntil'), now)
            low_left = remaining if low_left is None else min(low_left, remaining)
        if later:       # told after the tries, so it says what they did; sent before the messages of each workflow
            did = {}
            for name in now_on:
                did.setdefault(status[f'{prefix}{name}']['result'], []).append(name)
            said = [f'{text} {", ".join(did[result])}{why}' for result, text, why in (
                ('re-enabled', 'turned on', ''), ('error', 'could not turn on', ''),
                ('paused', 'not turned on yet', ' (GitHub API budget used up)')) if result in did]
            problem(whole[0], whole[1], f'more workflows to turn back on than maxPerPass {entry.per_pass} allows in a '
                    f'pass: {"; ".join(said + [", ".join(later)])} wait {_minutes(CAP_WAIT)} from when they were found '
                    f'off, then go on {entry.per_pass} a pass. Put the ones meant to be off in "off" before then',
                    field='capAlertedAt')
            outbox.insert(first, outbox.pop())
            failed = True
    # the passes with a passing list fault within SHAKY_WINDOW; a time ahead of now (a clock set back) is kept: an
    # error too early, never one lost
    before = state.pop('shakyAt', None)
    state.pop('shakyPasses', None)                  # the count of an earlier version: not used
    recent = sorted(t for t in (before if isinstance(before, list) else []) if isinstance(t, str)
                    and t > iso(now - SHAKY_WINDOW))[-SHAKY_PASSES:]
    if shaky:
        recent = (recent + [iso(now)])[-SHAKY_PASSES:]
    if recent:
        state['shakyAt'] = recent
    count, within = len(recent), f'within {int(SHAKY_WINDOW.total_seconds()) // 60} min'
    for targets, message in shaky:
        if count >= SHAKY_PASSES:
            for key, label, _ in targets:
                problem(key, label, f'{message} ({count} passes with one {within})')
            failed = True
            continue
        for key, label, _ in targets:
            print(f'schedule-kick keep-on: {label}: passing fault, pass {count} of {SHAKY_PASSES} with one {within} '
                  f'before it is an error: {message}', file=err)
            status[key] = {'result': 'error', 'message': f'{message} (pass {count} of {SHAKY_PASSES} {within})'}
    for entry, shape, rows, etag, full_at, unchanged in fetched:
        _remember(lists, entry, shape, rows, etag, full_at, unchanged, status, warnings, now)
    budget = state['budget'] if isinstance(state.get('budget'), dict) else {}
    state['budget'] = budget
    if paused is not None:
        kind = 'a rate-limit refusal: no calls' if hard else 'a low budget: calls go on'
        print(f'schedule-kick keep-on: GitHub API budget: paused until {iso(paused)} ({kind})', file=err)
        if hard and not hard_before:                # a refusal began a hard pause: told here, no target alerts
            alert(budget, 'pauseTriedAt', 'keep-on', f'keep-on: GitHub refused its calls: the GitHub API budget of '
                  f'its token is used up until {iso(paused)}. Every token of one GitHub user shares that budget, so '
                  'something else used it up. Keep-on makes no call until then (a workflow switched off meanwhile '
                  'is turned back on after it) and goes on by itself.', event=BUDGET_EVENT)
        elif paused_before is None and not hard:    # a low-budget pause began
            left = f'{low_left} calls left' if low_left is not None else 'low'
            alert(budget, 'pauseTriedAt', 'keep-on', f'keep-on: the GitHub API budget of its token is low ({left}; '
                  f'GitHub resets it at {iso(paused)}). Every token of one GitHub user shares that budget, so '
                  'something else is using it up. Keep-on goes on checking (an unchanged answer is free) and turning '
                  'things back on; should GitHub refuse its calls, it can do nothing until the reset, and says so.',
                  event=BUDGET_EVENT)
    else:
        state.pop('pauseUntil', None)
        state.pop('pauseHard', None)

    def write_status():
        nonlocal unsaved
        extra, failure = [], state.get('alertFailed')
        if isinstance(failure, dict):
            extra = [f'{e.repo}: a message to the owner could not be sent ({failure.get("at")}: {failure.get("why")}); '
                     'keep-on tries again once an hour. `schedule-kick check` shows what is wrong with the alert '
                     'channel' for e in cfg.keep_on]
        if paused is not None:
            extra += [f'{e.repo}: GitHub API budget paused until {iso(paused)} '
                      f'({"a rate-limit refusal: no calls" if hard else "low: keep-on goes on"})' for e in cfg.keep_on]
        try:
            write_json(os.path.join(folder, 'keep-on-status.json'),
                       {'version': VERSION, 'at': iso(now), 'ok': not failed and unsaved is None, 'config': cfg.path,
                        'targets': status, 'warnings': warnings + extra,
                        'auth': {e.repo: cfg.auth_for(e.repo)[2] for e in cfg.keep_on}})
        except OSError as e:
            unsaved = unsaved or f'{type(e).__name__}: {e}'
    save()
    write_status()
    if unsaved is not None:
        # a full disk (or the like): the hourly limits cannot be kept in the state file, so the pass's messages go
        # as one, at most once an hour (broken()); the enables above were made all the same
        print(f'schedule-kick keep-on: error: cannot write its state in {folder}: {unsaved}', file=err)
        texts = [text for _, _, _, text, _, _, _ in outbox]
        broken(folder, f'keep-on cannot write its state in {folder} ({unsaved}). It still turns things back on, '
               'but it cannot keep count, and its status file stays old. Free some space there.'
               + (' This pass: ' + ' | '.join(texts) if texts else ''), now, err, send)
        return 1
    told_failure = state.get('alertFailed')
    for t, field, label, text, done, event, what in outbox:     # the enables are on disk: now the messages
        last = t.get(field)
        if what is not None and t.get(f'{field}What', what) != what:
            last = None                             # another problem than the one tried last: no hour to wait
        if isinstance(last, str) and iso(now - ALERT_EVERY) < last <= iso(now):
            continue                                # tried within the hour (this pass or before)
        t[field] = iso(now)
        if what is not None:
            t[f'{field}What'] = what
        save()                                      # a send that hangs and is stopped waits its hour too
        sent, why = send(text, event=event)
        if sent and done is not None:
            done()
        if sent:
            state.pop('alertFailed', None)
        else:
            state['alertFailed'] = {'at': iso(now), 'why': why, 'label': label}
        save()
        if not sent:
            print(f'schedule-kick keep-on: {label}: {why} (tried again in an hour)', file=err)
            break                                   # one failed send a pass: the rest wait for the next pass
    if state.get('alertFailed') != told_failure:
        write_status()                              # the daily report shows a keep-on nobody hears
    return 1 if failed or unsaved is not None else 0


def _probe_workflow(entry, rows):
    """The workflow file the probe dispatches: the first active one the entry keeps on, or None (none to use)."""
    off = {name.lower() for name in entry.off}
    for r in sorted(rows, key=lambda r: r['path']):
        name = r['path'][len('.github/workflows/'):] if r['path'].startswith('.github/workflows/') else None
        if name and r['state'] == 'active' and (name.lower() not in off if entry.every else name in entry.workflows):
            return name
    return None


def _remember(lists, entry, shape, rows, etag, full_at, unchanged, status, warnings, now):
    """Write the entry's `lists` record after its list call. Unchanged with every target on, off or held (nothing
    turned on, no error, no pause): the wait doubles (30 s first, at most maxBackoffSeconds). Anything else: no wait."""
    prefix = f'{entry.repo.lower()} '
    mine = {k: v for k, v in status.items() if k.startswith(prefix)}
    old = lists.get(entry.repo.lower())
    wait = old['wait'] if old is not None and old['shape'] == shape else 0
    quiet = unchanged and all(v['result'] in QUIET for v in mine.values())
    wait = min(entry.max_backoff, wait * 2 if wait else 2 * STEP) if quiet else 0
    if any(v['result'] == 're-enabled' for v in mine.values()):
        etag = None     # the rows predate the enable: the next call is a full one, never a 304 on them
    lists[entry.repo.lower()] = {
        'etag': etag, 'rows': rows, 'shape': shape, 'wait': wait, 'fullAt': full_at,
        'next': iso(now + datetime.timedelta(seconds=wait - SLACK)) if wait > SLACK else None,
        'status': mine if quiet else {}, 'warnings': [w for w in warnings if w.startswith(f'{entry.repo}: ')]}
