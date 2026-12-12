"""keep-on: turn the named workflows back on when something switches them off (fork-kit/schedule-kick/README.md,
Keep-on).

Something outside this repository's control sets a few workflows to `disabled_manually` on a 20-minute grid, and
GitHub drops every event of a workflow while it is off. `schedule-kick keep-on`, run by its own timer every few
seconds, makes one workflow-list call per `keepOn` entry and turns back on (PUT .../enable) each workflow the entry
names that is `disabled_manually` or `disabled_inactivity`. Every re-enable is one ALERT line in the journal, counts
in keep-on.json and is told to the owner through the machine's alert channel (fork-kit/common/README.md); a target it
cannot turn back on (missing, a state it does not know, an API refusal) is an error line, exit 1, and an alert too.
Each target sends at most one message of a kind an hour. A re-enable within that hour is not lost: `pending` is written
before the call and counts up, and goes only after a send works, so a failed send, a stop half-way or a second
switch-off is told by a later pass.

An entry with `"actionsSwitch": true` also keeps Actions itself on for the repository (the target `SWITCH`): each time
the workflow list is due, one read of the repository's Actions setting (with its ETag) comes first, and a setting that
is off is turned on, at the first pass too. It needs a token with Administration: read and write; without it the read
or the turning on is refused, which is an error and an alert, and the setting is asked for again only after HOLD (a
refusal, unlike a 304, counts against the API budget).

An entry with `"every": true` keeps every workflow of its repository on except the ones its `off` list names (without
case), each with the reason it is meant to be off. Its first pass (no `OWNER/REPO *` record yet) turns nothing on: it
holds the ones it would turn on and tells the owner once; `schedule-kick keep-on --accept OWNER/REPO` (accept())
clears the held list. A pass turns on at most maxPerPass; more is an error and none is turned on. Messages go out after
every entry's enables are done and written; each target tries one at most once an hour, and a pass stops sending at its
first failed send, so a missing or hanging alert channel never holds up the enables. A workflow a named entry kept on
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
failed enable and every other fault fail the pass at once, as before.

All of a pass's GitHub calls, their retries and a gh-as that hangs included, end within PASS_SECONDS (the client's
deadline(), shared by every entry): a call after that fails at once as a passing fault, so the pass always writes
its state, `shakyAt` included, well inside the unit's TimeoutStartSec (2 min), before it sends any alert.
"""
import datetime, fcntl, json, os, subprocess

from .github import LIST_LIMIT, ApiError, _workflow_rows, etag_text, iso

TURNED_ON = ('disabled_manually', 'disabled_inactivity')   # the off states keep-on turns back on
ALERT_EVERY = datetime.timedelta(hours=1)                    # one alert channel message per target and hour at most
VERSION = 1
KIT = 'schedule-kick'
EVENT = 'workflow-off'
SWITCH = '(Actions setting)'    # an actionsSwitch entry's target for the repository's own setting: no workflow file name
SWITCH_EVENT = 'actions-off'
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
        return {'version': VERSION, 'targets': {}, 'lists': {}}
    except (OSError, ValueError) as e:
        warn(f'keep-on state {path} cannot be read ({e}); starting from empty state')
        return {'version': VERSION, 'targets': {}, 'lists': {}}
    if not isinstance(raw, dict) or raw.get('version') != VERSION or not isinstance(raw.get('targets'), dict):
        warn(f'keep-on state {path} is not version {VERSION} state; starting from empty state')
        return {'version': VERSION, 'targets': {}, 'lists': {}}
    raw['targets'] = {k: v for k, v in raw['targets'].items() if isinstance(v, dict)}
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
        return _pass(cfg, folder, api, now, out, err, write_json, waiting_until, pause, epoch, min_remaining, send)
    finally:
        lock.close()


def refused(folder, message, now, err, write_json, send=channel_alert):
    """The config or a token was refused, so nothing is kept on: tell the owner, at most once an hour. The rest of the
    state stays as it is."""
    with open(os.path.join(folder, 'keep-on.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        path = os.path.join(folder, 'keep-on.json')
        state = _load(path, lambda m: print(f'schedule-kick keep-on: {m}', file=err))
        last = state.get('refusedAt')
        if isinstance(last, str) and iso(now - ALERT_EVERY) < last <= iso(now):
            return
        state['refusedAt'] = iso(now)
        write_json(path, state)
        sent, why = send(f'keep-on keeps nothing on: {message}')
        if not sent:
            print(f'schedule-kick keep-on: {why} (tried again in an hour)', file=err)


def _count(value):
    """A counter from the state file; 0 for anything that is not one."""
    return value if type(value) is int and value > 0 else 0


def _switch_record(t):
    """The last answer about the Actions setting in its target, as _etag() reads it, or None (asked in full)."""
    if type(t.get('enabled')) is not bool or not isinstance(t.get('fullAt'), str) or etag_text(t.get('etag')) is None:
        return None
    return t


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
        print(f'schedule-kick keep-on: {entry.repo}: that is {len(held)}, more than maxPerPass {entry.per_pass}: the '
              'next pass turns none on and alerts. Put the ones meant to be off in "off"; turn the rest on by hand '
              '(gh workflow enable), or put some in "off" for now and take them out a few at a time', file=out)
    return 0


def _pass(cfg, folder, api, now, out, err, write_json, waiting_until, pause, epoch, min_remaining, send):
    if callable(getattr(api, 'deadline', None)):
        api.deadline(PASS_SECONDS)
    path = os.path.join(folder, 'keep-on.json')
    state = _load(path, lambda m: print(f'schedule-kick keep-on: {m}', file=err))
    keys = {f'{e.repo.lower()} {w}' for e in cfg.keep_on for w in e.workflows + [SWITCH] * e.actions_switch}
    every = tuple(f'{e.repo.lower()} ' for e in cfg.keep_on if e.every)
    state['targets'] = {k: v for k, v in state['targets'].items() if k in keys or k.startswith(every)}
    lists = state['lists'] = {k: v for k, v in state['lists'].items() if k in {e.repo.lower() for e in cfg.keep_on}}
    fetched = []    # (entry, shape, rows, etag, time of the last full answer, unchanged) of each list call this pass
    status, warnings, failed = {}, [], False
    shaky = []      # (targets, message) of each list call that failed with a passing fault this pass
    paused = waiting_until(state.get('pauseUntil'), now)
    outbox = []     # alert-channel messages: sent after every entry's enables, so a hanging command cannot stall them

    def alert(t, field, label, text, done=None):
        """Queue a message. `t[field]` is when this target last tried one: sent or not, it waits an hour (a missing
        or broken channel is one line an hour, not one a pass). `done` runs once the message went out."""
        outbox.append((t, field, label, text, done, SWITCH_EVENT if label.endswith(SWITCH) else EVENT))

    def problem(key, label, message, field='alertedAt'):
        t = state['targets'].setdefault(key, {})
        line = f'schedule-kick keep-on: {label}: error: {message}'
        print(line, file=err)
        alert(t, field, label, f'{label}: keep-on cannot keep it on: {message}')
        t['error'] = message
        status[key] = {'result': 'error', 'message': message}

    def tell(entry, label, t):
        """The owner hears of the re-enables since the last message. `pending` goes only when the message went out;
        until then a later pass tries again (at most once an hour)."""
        pending = t['pending'] if isinstance(t.get('pending'), dict) else {}
        was, times = pending.get('was'), _count(pending.get('times'))
        often = f' {times} times since the last message' if times > 1 else ''
        if label.endswith(SWITCH):
            meant = ('If it is meant to be off, take "actionsSwitch" out of the keepOn entry first. Check that the '
                     'allowed actions in the repository\'s Actions settings are still the ones you chose.')
        elif entry.every:
            meant = 'If it is meant to be off, add it to "off" with the reason.'
        else:
            meant = 'If it is meant to be off, take it out of the keepOn entry.'
        alert(t, 'tellTriedAt', label, f'{label}: keep-on turned it back on{often}. It was {was}; '
              f'{WHO.get(was, "GitHub does not say who switched it off")}. {meant}', lambda: t.pop('pending', None))

    def turn_on(entry, key, label, was, call):
        """call() turns the target on. `pending` is on disk before it, so a pass that stops after the call still
        tells the owner next pass. An ApiError of the call goes to the caller, with `pending` as it was."""
        t = state['targets'].setdefault(key, {})
        before = t.get('pending')
        times = max(_count(before.get('times')), 1) if isinstance(before, dict) else 0
        t['pending'] = {'was': was, 'at': iso(now), 'times': times + 1}
        write_json(path, state)
        try:
            call()
        except ApiError:
            t.pop('pending')
            if before is not None:
                t['pending'] = before
            raise
        t.pop('error', None)
        t['reenabled'] = _count(t.get('reenabled')) + 1
        t['lastReenabled'] = iso(now)
        t['lastState'] = was
        message = f'was {was}: turned back on (re-enable number {t["reenabled"]} since the state began); {WHO[was]}'
        print(f'schedule-kick keep-on: ALERT {label}: {message}', file=out)
        tell(entry, label, t)
        status[key] = {'result': 're-enabled', 'message': message}

    def limited(e):
        nonlocal paused
        pause(state, now, now + datetime.timedelta(seconds=e.retry_after) if e.retry_after else epoch(e.reset))
        paused = waiting_until(state.get('pauseUntil'), now)

    def keep_actions_on(entry, key, label):
        """The repository's Actions setting: read it, and turn it on when it is off. False: an error."""
        t = state['targets'].setdefault(key, {})
        if waiting_until(t.get('holdUntil'), now) is not None and isinstance(t.get('error'), str):
            problem(key, label, t['error'])
            return False
        t.pop('holdUntil', None)
        doing, reading = 'cannot read the Actions setting', True
        try:
            on, etag = api.actions_enabled(entry.repo, etag=_etag(_switch_record(t), now))
            if on is None:
                on = t['enabled']
            else:
                t.update(enabled=on, etag=etag, fullAt=iso(now))
            if not on:
                doing, reading = 'Actions is off for the whole repository, and turning it on failed', False
                turn_on(entry, key, label, 'off', lambda: api.turn_actions_on(entry.repo))
                t.pop('etag', None)         # that answer predates the change: the next read is a full one
                return True
        except ApiError as e:
            if reading and e.transient and not e.rate_limited:
                shaky.append(([(key, label, None)], f'{doing}: {e}'))
                return True
            need = ' (the token needs Administration: read and write on this repository)' if e.status in (403, 404) \
                and not e.rate_limited else ''
            problem(key, label, f'{doing}: {e}{need}')
            if e.rate_limited:
                limited(e)
            elif not e.transient:
                t['holdUntil'] = iso(now + HOLD)
            return False
        t.pop('error', None)
        if 'pending' in t:
            tell(entry, label, t)
        status[key] = {'result': 'on', 'message': 'Actions is on for the repository'}
        return True

    for entry in cfg.keep_on:
        prefix = f'{entry.repo.lower()} '
        whole = (f'{prefix}*', f'{entry.repo} (every workflow)', None)
        targets = [(f'{prefix}{w}', f'{entry.repo} {w}', w) for w in entry.workflows] if not entry.every else [whole]
        switch = [(f'{prefix}{SWITCH}', f'{entry.repo} {SWITCH}', None)] if entry.actions_switch else []
        old = lists.get(entry.repo.lower())
        shape = _shape(entry, cfg.auth_for(entry.repo)[:2])
        if paused is None and not _due(old, shape, entry, now):     # unchanged lately: the last call's status holds until the wait is over
            status.update(old['status'])
            warnings.extend(old['warnings'])
            continue
        for key, label, _ in switch if paused is None else ():
            failed |= not keep_actions_on(entry, key, label)
        if paused is not None:                  # by an earlier pass or entry, or by the Actions call just made
            for key, _, _ in switch + targets:
                status.setdefault(key, {'result': 'paused', 'message': f'GitHub API budget: paused until {iso(paused)}'})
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
                continue
            for key, label, _ in targets:
                problem(key, label, f'cannot list the workflows: {e}')
            failed = True
            if e.rate_limited:
                limited(e)
            continue
        rows = old['rows'] if got is None else got      # a 304: the cached answer still holds
        fetched.append((entry, shape, rows, etag, old['fullAt'] if got is None else iso(now),
                        old is not None and rows == old['rows']))
        by_file = {}
        for r in rows:
            if r['path'].startswith('.github/workflows/'):
                by_file.setdefault(r['path'][len('.github/workflows/'):], r)
        if entry.every:
            if len(rows) >= LIST_LIMIT:
                problem(whole[0], whole[1], f'{len(rows)} workflows listed, a full page: keep-on reads one page and '
                        'cannot tell it saw them all (name the workflows instead)')
                failed = True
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
            if len(turn) > entry.per_pass:
                problem(whole[0], whole[1], f'{len(turn)} workflows to turn back on in one pass, more than maxPerPass '
                        f'{entry.per_pass}: none turned on ({", ".join(turn)}). Put the ones meant to be off in '
                        '"off", or raise maxPerPass', field='capAlertedAt')
                failed = True
                for name in turn:
                    status[f'{prefix}{name}'] = {'result': 'held', 'message': f'{by_file[name]["state"]}: over '
                                                 f'maxPerPass {entry.per_pass} this pass, not turned on'}
                held = held + turn
            else:
                base.pop('capAlertedAt', None)
            targets = [(f'{prefix}{name}', f'{entry.repo} {name}', name) for name in mine if name not in held]
            kept = {key for key, _, _ in targets + switch} | {whole[0]}
            for name in held:
                kept.add(f'{prefix}{name}')
            state['targets'] = {k: v for k, v in state['targets'].items() if not k.startswith(prefix) or k in kept}
        for key, label, workflow in targets:
            if paused is not None:          # a rate limit earlier in this pass: no more calls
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
                problem(key, label, f'was {r["state"]}, and turning it back on failed: {e}')
                failed = True
                if e.rate_limited:
                    limited(e)
        remaining = getattr(api, 'remaining', None)
        if remaining is not None and remaining < min_remaining:
            pause(state, now, epoch(getattr(api, 'reset', None)))
            paused = waiting_until(state.get('pauseUntil'), now)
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
    if paused is not None:
        print(f'schedule-kick keep-on: GitHub API budget: paused until {iso(paused)}', file=err)
    else:
        state.pop('pauseUntil', None)
    write_json(path, state)
    write_json(os.path.join(folder, 'keep-on-status.json'),
               {'version': VERSION, 'at': iso(now), 'ok': not failed, 'config': cfg.path, 'targets': status,
                'warnings': warnings, 'auth': {e.repo: cfg.auth_for(e.repo)[2] for e in cfg.keep_on}})
    for t, field, label, text, done, event in outbox:     # the enables are on disk: now the messages
        last = t.get(field)
        if isinstance(last, str) and iso(now - ALERT_EVERY) < last <= iso(now):
            continue                                # tried within the hour (this pass or before)
        t[field] = iso(now)
        write_json(path, state)                     # a send that hangs and is stopped waits its hour too
        sent, why = send(text, event=event)
        if sent and done is not None:
            done()
        write_json(path, state)
        if not sent:
            print(f'schedule-kick keep-on: {label}: {why} (tried again in an hour)', file=err)
            break                                   # one failed send a pass: the rest wait for the next pass
    return 1 if failed else 0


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
