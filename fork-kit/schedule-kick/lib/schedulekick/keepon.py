"""keep-on: turn the named workflows back on when something switches them off (fork-kit/schedule-kick/README.md,
Keep-on).

Something outside this repository's control sets a few workflows to `disabled_manually` on a 20-minute grid, and
GitHub drops every event of a workflow while it is off. `schedule-kick keep-on`, run by its own timer every few
seconds, makes one workflow-list call per `keepOn` entry and turns back on (PUT .../enable) each workflow the entry
names that is `disabled_manually` or `disabled_inactivity`. Every re-enable is one ALERT line in the journal and
counts in keep-on-status.json; a target it cannot turn back on (missing, a state it does not know, an API refusal)
is an error line, exit 1, and an alert through the machine's alert channel (fork-kit/common/README.md), at most once
an hour for each target.

An entry with `"every": true` keeps every workflow of its repository on except the ones its `off` list names, each
with the reason it is meant to be off. The first time it turns one back on, the owner also gets an alert-channel
message (a workflow switched off on purpose but missing from `off` is noticed, not kept on silently). It reads one
page of the list; a full page is an error, since it cannot tell it saw every workflow.

Each re-enable says what GitHub's state tells about who switched it off (WHO): `disabled_manually` is a person or a
token (the repository's API does not say which), `disabled_inactivity` is GitHub itself.

It never switches a workflow off, and it never touches a workflow its entry does not name: the GitHub client has no
call that switches one off (github.py), and only the named rows (or, with `every`, the rows not in `off`) are acted on.
"""
import datetime, fcntl, json, os, subprocess

from .github import LIST_LIMIT, ApiError, iso

TURNED_ON = ('disabled_manually', 'disabled_inactivity')   # the off states keep-on turns back on
ALERT_EVERY = datetime.timedelta(hours=1)                    # one alert channel message per target and hour at most
VERSION = 1
KIT = 'schedule-kick'
EVENT = 'workflow-off'
WHO = {   # what GitHub's workflow state says about who switched a workflow off
    'disabled_manually': 'GitHub says a person or a token switched it off (the repository API does not say who; '
                         "the owner's security log does: action:workflows.disable_workflow)",
    'disabled_inactivity': 'GitHub switched it off itself, after 60 days without activity in the repository',
}
GONE = 'deleted'          # a workflow whose file is gone: nothing to keep on


def _load(path, warn):
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {'version': VERSION, 'targets': {}}
    except (OSError, ValueError) as e:
        warn(f'keep-on state {path} cannot be read ({e}); starting from empty state')
        return {'version': VERSION, 'targets': {}}
    if not isinstance(raw, dict) or raw.get('version') != VERSION or not isinstance(raw.get('targets'), dict):
        warn(f'keep-on state {path} is not version {VERSION} state; starting from empty state')
        return {'version': VERSION, 'targets': {}}
    raw['targets'] = {k: v for k, v in raw['targets'].items() if isinstance(v, dict)}
    return raw


def channel_alert(text, read_channel=None, run=subprocess.run):
    """Send `text` through the machine file's alert channel. (sent, why): (False, reason) without a channel or when
    the command fails; never raises."""
    try:
        if read_channel is None:
            import alert as alert_channel                       # fork-kit/common/alert.py, copied beside the kit
            section, env = alert_channel.read(), alert_channel.environment(KIT, EVENT)
        else:
            section, env = read_channel()
        if section is None:
            return False, 'no alert channel in the machine file (journal only)'
        r = run(section['command'], input=text, capture_output=True, text=True, env=env,
                timeout=section.get('timeoutSeconds', 60))
        return (True, '') if r.returncode == 0 else (False, f'alert command exit {r.returncode}')
    except Exception as e:      # noqa: BLE001 - an alert that cannot be sent is logged, never fatal
        return False, f'alert not sent: {type(e).__name__}: {e}'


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


def _pass(cfg, folder, api, now, out, err, write_json, waiting_until, pause, epoch, min_remaining, send):
    path = os.path.join(folder, 'keep-on.json')
    state = _load(path, lambda m: print(f'schedule-kick keep-on: {m}', file=err))
    keys = {f'{e.repo.lower()} {w}' for e in cfg.keep_on for w in e.workflows}
    every = tuple(f'{e.repo.lower()} ' for e in cfg.keep_on if e.every)
    state['targets'] = {k: v for k, v in state['targets'].items() if k in keys or k.startswith(every)}
    status, failed = {}, False
    paused = waiting_until(state.get('pauseUntil'), now)

    def problem(key, label, message):
        t = state['targets'].setdefault(key, {})
        line = f'schedule-kick keep-on: {label}: error: {message}'
        print(line, file=err)
        last = t.get('alertedAt')
        if not (isinstance(last, str) and last > iso(now - ALERT_EVERY) and last <= iso(now)):
            sent, why = send(f'{label}: keep-on cannot keep it on: {message}')
            t['alertedAt'] = iso(now)
            if not sent:
                print(f'schedule-kick keep-on: {label}: {why}', file=err)
        t['error'] = message
        status[key] = {'result': 'error', 'message': message}

    for entry in cfg.keep_on:
        prefix = f'{entry.repo.lower()} '
        whole = (f'{prefix}*', f'{entry.repo} (every workflow)', None)
        targets = [(f'{prefix}{w}', f'{entry.repo} {w}', w) for w in entry.workflows] if not entry.every else [whole]
        if paused is not None:
            for key, _, _ in targets:
                status[key] = {'result': 'paused', 'message': f'GitHub API budget: paused until {iso(paused)}'}
            continue
        try:
            rows = api.workflows(entry.repo)
        except ApiError as e:
            for key, label, _ in targets:
                problem(key, label, f'cannot list the workflows: {e}')
            failed = True
            if e.rate_limited:
                pause(state, now, now + datetime.timedelta(seconds=e.retry_after) if e.retry_after
                      else epoch(e.reset))
                paused = waiting_until(state.get('pauseUntil'), now)
            continue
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
            for name, why in entry.off.items():
                r = by_file.get(name)
                note = ('listed as off but not in the repository (renamed or deleted? the entry can drop it)'
                        if r is None else f'listed as off but {r["state"]}: keep-on never switches a workflow off'
                        if r['state'] == 'active' else f'{r["state"]}, as meant: {why}')
                status[f'{prefix}{name}'] = {'result': 'off', 'message': note}
            targets = [(f'{prefix}{name}', f'{entry.repo} {name}', name) for name in sorted(by_file)
                       if name not in entry.off and by_file[name]['state'] != GONE]
            kept = {key for key, _, _ in targets}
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
                status[key] = {'result': 'on', 'message': 'active'}
                continue
            if r['state'] not in TURNED_ON:
                problem(key, label, f'state {r["state"]}: keep-on turns on only {" and ".join(TURNED_ON)}')
                failed = True
                continue
            try:
                api.enable(entry.repo, r['id'])
            except ApiError as e:
                problem(key, label, f'was {r["state"]}, and turning it back on failed: {e}')
                failed = True
                if e.rate_limited:
                    pause(state, now, now + datetime.timedelta(seconds=e.retry_after) if e.retry_after
                          else epoch(e.reset))
                    paused = waiting_until(state.get('pauseUntil'), now)
                continue
            t = state['targets'].setdefault(key, {})
            t.pop('error', None)
            t['reenabled'] = int(t.get('reenabled', 0)) + 1 if type(t.get('reenabled', 0)) is int else 1
            t['lastReenabled'] = iso(now)
            t['lastState'] = r['state']
            message = (f'was {r["state"]}: turned back on (re-enable number {t["reenabled"]} since the state began); '
                       f'{WHO[r["state"]]}')
            print(f'schedule-kick keep-on: ALERT {label}: {message}', file=out)
            if entry.every and t['reenabled'] == 1:
                sent, why = send(f'{label}: keep-on turned it back on. It was {r["state"]} and is not in the entry\'s '
                                 f'"off" list; {WHO[r["state"]]}. If it is meant to be off, add it to "off" with the '
                                 'reason.')
                if not sent:
                    print(f'schedule-kick keep-on: {label}: {why}', file=err)
            status[key] = {'result': 're-enabled', 'message': message}
        remaining = getattr(api, 'remaining', None)
        if remaining is not None and remaining < min_remaining:
            pause(state, now, epoch(getattr(api, 'reset', None)))
            paused = waiting_until(state.get('pauseUntil'), now)
    if paused is not None:
        print(f'schedule-kick keep-on: GitHub API budget: paused until {iso(paused)}', file=err)
    else:
        state.pop('pauseUntil', None)
    write_json(path, state)
    write_json(os.path.join(folder, 'keep-on-status.json'),
               {'version': VERSION, 'at': iso(now), 'ok': not failed, 'config': cfg.path, 'targets': status})
    return 1 if failed else 0
