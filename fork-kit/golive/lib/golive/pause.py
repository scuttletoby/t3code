"""The host pause (#2627 S3): `t3-golive pause` stops new starts on this machine with its own `preHooks` (the jobs
that start agents), `t3-golive resume` starts them again with its `postHooks`. While the pause is on, the marker
`<stateDir>/paused.json` is there. A golive run (a switch, copy or back) runs the same hooks around its stop, and its
pre hooks write the marker too. The marker goes only once every post hook ran ok, and says whose pause it is:

- a run's own (`by` names the run's command): the run's post hooks, or its guard, end it.
- a held one (`by` is `t3-golive pause`): `resume` ends it. A run inside it runs the pre hooks again but neither
  resumes the jobs nor removes the marker. The marker decides that, never the journal: a guard with a journal it
  cannot read, and a back that finishes another run's W1, must know it too.

A held pause may name an owner (a user unit) and a longest time (`until`). `pause-watch` then ends it by itself when
the owner is gone or the time is up. It runs as the user unit WATCH_UNIT, enabled, so a kill or a reboot of the
machine does not end the watch. It never ends the pause while a golive run is between its pre and post hooks or a W1
holds the home, nor when the owner handed the pause on (`pause-hand-over`). What it does goes to `<stateDir>/pause.log`.

A thread that must wait for the end of the pause registers a T3 file wait on the marker (`until: "gone"`) and ends
its turn. A T3 wait is not background work, so the quiet check does not count it, and it is kept across a restart of
T3; a shell loop that waits is background work and holds the very switch it waits for.

The marker and the hooks share `<stateDir>/pause.lock` (an flock, gone with its holder), so the marker always says
what the last hook run left. No command here takes the run lock: a rollout that waits for its quiet point holds it,
and the pause is what lets that wait end. The hooks change only the machine's own jobs, never the T3 home.
"""
import calendar
import fcntl
import json
import os
import time
from contextlib import contextmanager

MARKER = 'paused.json'
LOCK = 'pause.lock'
LOG = 'pause.log'
BY = 't3-golive pause'            # `by` of a held pause
RUNS = ('copy', 'switch', 'back')  # `by` of a run's own: `t3-golive <command>`
WATCH_UNIT = 't3-golive-pause-watch.service'
WATCH_POLL = 10       # seconds between two looks at the owner and the clock
WATCH_RETRY = 60      # and after a post hook failed
STILL_RUNNING = 75    # EX_TEMPFAIL: a pre hook's "a job I stopped still runs, call me again"
STILL_LINE = 'still-running:'  # and the line of its output that names such a job's unit
WAIT_POLL = 2         # seconds between two calls of such a hook (it waits in itself too)
WAIT_MARGIN = 60      # on top of a job's own systemd limit
NO_LIMIT_WAIT = 3600  # for a job with no limit of its own, or one the hook did not name


def marker_path(state_dir):
    return os.path.join(state_dir, MARKER)


def wait_line(state_dir):
    """The T3 wait a thread registers to wake when the pause ends (met at once when it is not on)."""
    spec = {'kind': 'file', 'file': {'path': marker_path(state_dir), 'until': 'gone'}}
    return f'wait_for {json.dumps(spec)}'


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def hooks_lock(state_dir):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(state_dir, LOCK), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # held at most for one round of hooks (the kit kills a hook at HOOK_TIMEOUT)
        yield
    finally:
        os.close(fd)


def _write(path, text):
    """Durable, and whole or not there."""
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(path))


def _utc(seconds=None):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _now():
    return time.time()  # tests only change it


def read(state_dir):
    """The marker's facts, None when no pause is on, {} when there is one that cannot be read."""
    try:
        with open(marker_path(state_dir), encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def held(marker):
    """True for a pause that only `resume` (or its watch) ends: any marker but a run's own. One that cannot be read
    counts as held: ending someone's pause is worse than a pause that says it is still on."""
    return marker is not None and marker.get('by') not in [f't3-golive {c}' for c in RUNS]


def _by(marker):
    reason = f' ({marker["reason"]})' if marker.get('reason') else ''
    return f'the pause that was on since {marker.get("since", "an unknown time")}{reason}'


def mark(state_dir, by, reason, **more):
    """The pause is on, durable before any hook. A run keeps a marker that is there (a held pause; or a killed run's,
    which it takes over, so its post hooks end it); a held pause is written over a run's own."""
    old = read(state_dir)
    if old is not None and (by != BY or (held(old) and not more)):
        return
    _write(marker_path(state_dir), json.dumps({'by': by, 'since': _utc(), 'reason': reason, **more}))


def unmark(state_dir):
    try:
        os.unlink(marker_path(state_dir))
    except FileNotFoundError:
        return
    _fsync_dir(state_dir)


def kept(state_dir):
    """What a run says instead of running its post hooks inside a held pause, or None: then it runs them."""
    marker = read(state_dir)
    return (f'no post hook ran: {_by(marker)} stays on; `t3-golive resume` ends it') if held(marker) else None


def run_post_hooks(state_dir, paths, run_one, end_held=False, unless=lambda: None):
    """Every post hook, then the end of the pause when each ran ok. Details of each run, in order. A held pause is
    kept, and no hook runs, unless end_held. unless() is asked under the lock: a reason there leaves all as it is."""
    with hooks_lock(state_dir):
        why = unless() or (None if end_held else kept(state_dir))
        if why:
            return [why]
        results = [run_one(p) for p in paths]
        if all(ok for ok, _ in results):
            unmark(state_dir)
    return [detail for _, detail in results]


def _guard_did(state_dir, run_id):
    """True once a killed copy's guard put T3 and the jobs back: it writes that to its log, never to the journal."""
    from golive import coldcopy
    try:
        with open(os.path.join(state_dir, coldcopy.GUARD_LOG), encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return False
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get('run') == run_id and 'did' in rec:
            return True
    return False


def hooks_pending(steps):
    """The marker can be present before the first hook. Older runs started with pre-hooks."""
    began = ('pause-marker', 'started') in steps or ('pre-hooks', 'started') in steps or ('pre-hooks', 'done') in steps
    return began and ('post-hooks', 'done') not in steps


def marker_only_failure(run):
    """A failed worker left cleanup pending for its own marker, before any hook or stop."""
    from golive import coldcopy, journal

    if not run or run['command'] not in ('switch', 'copy') or not run['end'] or not journal.needs_settling(run):
        return False
    steps = {(s['step'], s['phase']) for s in run['steps']}
    if not hooks_pending(steps) or ('pause-marker', 'started') not in steps:
        return False
    if ('stopping', 'started') in steps or ('stop-service', 'started') in steps:
        return False
    cleanup = coldcopy.pending_cleanup(run)
    return bool(cleanup and cleanup['markerOnly'])


def clear_failed_marker(state_dir, run):
    """Under the hooks lock, leave an unrelated pause for its own recovery or explicit resume."""
    marker = read(state_dir)
    if marker is None:
        return 'no pre hook ran'
    if marker.get('runId') == run['id'] and marker.get('by') == f't3-golive {run["command"]}':
        unmark(state_dir)
        return 'removed the pause marker left before the first hook'
    return None


def _resume_state(state_dir, by_itself=False):
    from golive import journal

    try:
        runs, _ = journal.read(state_dir)
    except (journal.Damaged, OSError) as e:
        return f'the journal cannot be read ({e}), so a golive run may be between its pause and its resume', None
    last = runs[-1] if runs else None
    return _in_a_run(state_dir, last, by_itself), last


def _in_a_run(state_dir, last, by_itself):
    """Why `resume` must wait: the last golive run paused the jobs for its stop and is not past its own post hooks
    (or its guard, which stand for them), or the journal cannot be read. None when it may resume. The same inside a
    held pause, where those post hooks only say that it stays on. by_itself (nobody asked, the watch does): also while
    a way back holds the jobs because the home may be half-restored."""
    from golive import journal
    if last is None or last['settled']:
        return None
    steps = {(s['step'], s['phase']) for s in last['steps']}
    if ('post-hooks', 'done') in steps:
        return None
    if last['end'] is None:
        if hooks_pending(steps) and not (last['command'] == 'copy' and _guard_did(state_dir, last['id'])):
            return (f'{journal.describe(last)}; it paused the jobs for its stop, and its own post hooks (or its guard) '
                    'come first')
    if by_itself and last['command'] in ('switch', 'back') and journal.needs_settling(last):
        return f'{journal.describe(last)}; it may hold the jobs on purpose (`t3-golive status` says what to do)'
    return None


# --- the watch over a pause with an owner or a longest time ---

def _log(state_dir, what, marker, why, say):
    owner = marker.get('owner') if isinstance(marker.get('owner'), dict) else {}
    rec = {'at': _utc(), 'what': what, 'why': why, 'owner': owner.get('unit'), 'since': marker.get('since'),
           'reason': marker.get('reason')}
    say(f'{what}: {why} ({_by(marker)})')
    try:
        with open(os.path.join(state_dir, LOG), 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec) + '\n')
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        say(f'{os.path.join(state_dir, LOG)} cannot be written: {e}')


def _watched(marker):
    return held(marker) and bool(marker.get('owner') or marker.get('until'))


def _over(marker, adapter):
    """Why a held pause with an owner or a longest time is over, or None."""
    from golive import osadapter
    until = marker.get('until')
    if until:
        try:
            end = calendar.timegm(time.strptime(until, '%Y-%m-%dT%H:%M:%SZ'))
        except (TypeError, ValueError):
            return f'its longest time {until!r} cannot be read'
        if _now() >= end:
            return f'its longest time is up ({until})'
    owner = marker.get('owner')
    if not owner:
        return None
    try:
        now = adapter.unit_run(owner['unit'])
    except osadapter.AdapterError:
        return None  # cannot tell now: asked again at the next look
    except (KeyError, TypeError):
        return 'its owner cannot be read'
    if now is None:
        return f'its owner {owner["unit"]} is gone and neither ended it nor handed it on'
    if now != owner.get('run'):
        return f'its owner {owner["unit"]} is gone (another start of that unit runs now)'
    return None


def _unit_text(argv):
    words = ' '.join('"{}"'.format(a.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$'))
                     for a in argv)
    # Always restarted (a kill, no memory), but not once it exits 0: the pause is over. Enabled: also after a reboot.
    return ('[Unit]\nDescription=t3-golive: ends a pause whose owner is gone or whose time is up\n'
            'StartLimitIntervalSec=0\n\n'
            f'[Service]\nExecStart={words}\nRestart=always\nRestartPreventExitStatus=0\nRestartSec=10\n\n'
            '[Install]\nWantedBy=default.target\n')


def _start_watch(state_dir, adapter):
    """Under hooks_lock. The watch waits for that lock before its first look, so starting it before the marker is
    written leaves no moment with a marker and no watch."""
    from golive import coldcopy
    path = os.path.join(state_dir, WATCH_UNIT)
    _write(path, _unit_text([coldcopy.KIT_BIN, 'pause-watch']))
    adapter.keep_running(path)


def _stop_watch(state_dir, adapter, say):
    """Under hooks_lock, so never a watch that a new pause just started. The watch ends itself by exit 0."""
    from golive import osadapter
    try:
        adapter.forget(WATCH_UNIT)
        os.unlink(os.path.join(state_dir, WATCH_UNIT))
    except FileNotFoundError:
        pass
    except (osadapter.AdapterError, OSError) as e:  # it starts again at the next boot, finds no pause and tries again
        say(f'{WATCH_UNIT} could not be removed: {e}')


def watch(cfg, adapter, run_one, say, sleep=time.sleep):
    """`t3-golive pause-watch`, the watch's unit. Ends when there is no pause to watch any more."""
    said = None
    while True:
        with hooks_lock(cfg.state_dir):
            marker = read(cfg.state_dir)
            if not _watched(marker):
                _stop_watch(cfg.state_dir, adapter, say)
                return 0
            over, wait = _over(marker, adapter), WATCH_POLL
            if over:
                now, _ = _resume_state(cfg.state_dir, by_itself=True)
                if now is None:
                    results = [run_one(p) for p in cfg.post_hooks]
                    if all(ok for ok, _ in results):
                        unmark(cfg.state_dir)
                        _log(cfg.state_dir, 'resumed', marker, over, say)
                        _stop_watch(cfg.state_dir, adapter, say)
                        return 0
                    wait, now = WATCH_RETRY, f'a post hook failed: {next(d for ok, d in results if not ok)}'
                if (over, now) != said:  # once per reason, not once per look
                    said = (over, now)
                    _log(cfg.state_dir, 'not resumed yet', marker, f'{over}, but {now}', say)
        sleep(wait)


# --- the commands ---

def _still_running(out):
    return [line.strip()[len(STILL_LINE):].strip() for line in out.splitlines()
            if line.strip().startswith(STILL_LINE)]


class _Waits:
    """How long `pause` calls a hook again that says a job still runs: each job as long as systemd lets it run in the
    state it is in, from when it was first seen there, plus a margin. A job seen again in a state gets no more time."""

    def __init__(self, adapter):
        self.adapter, self.ends = adapter, {}

    def problem(self, units):
        """Why not to call it again, or None."""
        from golive import osadapter
        for unit in units or ['']:
            state, limit = '', None
            if unit:
                try:
                    state, limit = self.adapter().unit_limit(unit)
                except (osadapter.AdapterError, osadapter.Unsupported):
                    pass  # not known: the longest wait
            limit = NO_LIMIT_WAIT if limit is None else limit + WAIT_MARGIN
            end = self.ends.setdefault((unit, state), (time.monotonic() + limit, limit))
            if time.monotonic() >= end[0]:
                return f'{unit or "a job"} still runs after {end[1]:.0f} s, longer than it may'
        return None


def _pause(cfg, run_hook, adapter, reason, owner, max_seconds, say, err):
    from golive import osadapter
    if not cfg.pre_hooks:
        return err('the machine file has no golive.preHooks: nothing here pauses new starts')
    with hooks_lock(cfg.state_dir):
        old, more = read(cfg.state_dir), {}
        if owner or max_seconds:
            if held(old) and not _watched(old):
                say(f'{_by(old)} has no owner and no longest time, and stays as it is: only `t3-golive resume` ends it')
            else:
                try:
                    if owner:
                        owner = osadapter.unit_name(owner)
                        run = adapter().unit_run(owner)
                        if run is None:
                            return err(f'--owner {owner}: no such user unit runs now; nothing was paused')
                        now = old.get('owner') if held(old) else None
                        if now and now.get('unit') != owner and _over(old, adapter()) is None:
                            return err(f'{_by(old)} is owned by {now.get("unit")}, which still runs: it hands it on '
                                       'with `t3-golive pause-hand-over`; nothing was changed')
                        more['owner'] = {'unit': owner, 'run': run}
                    elif held(old) and old.get('owner'):
                        return err(f'{_by(old)} is owned by {old["owner"].get("unit")}: name --owner too, or pass '
                                   'neither for a pause that only `t3-golive resume` ends; nothing was changed')
                    if max_seconds:
                        more['until'] = _utc(_now() + max_seconds)
                    _start_watch(cfg.state_dir, adapter())
                except (osadapter.AdapterError, osadapter.Unsupported, OSError) as e:
                    return err(f'the pause cannot be watched, so nothing was paused: {e}')
        elif _watched(old):  # someone wants it on whatever becomes of the owner
            more['took'] = old.get('owner') or old.get('until')
        mark(cfg.state_dir, BY, reason, **more)
        mine = read(cfg.state_dir)
    waits = _Waits(adapter)
    while True:
        with hooks_lock(cfg.state_dir):
            if read(cfg.state_dir) is None:  # `resume`, or the watch, between two rounds
                return err('the pause was ended while it still waited for a job')
            results = [run_hook(p) for p in cfg.pre_hooks]
        bad = [d for code, d, _ in results if code not in (0, STILL_RUNNING)]
        busy = [u for code, _, text in results if code == STILL_RUNNING for u in _still_running(text) or ['']]
        why = waits.problem(busy) if busy and not bad else None
        if bad or why or not busy:
            break
        say(f'waiting for a job that still runs: {", ".join(u or "one the hook does not name" for u in busy)}')
        time.sleep(WAIT_POLL)
    for _, detail, _ in results:
        say(detail)
    if bad or why:
        return err(f'{"a pre hook failed" if bad else why}: some jobs may be paused. The pause stays on until '
                   '`t3-golive resume` ends ok' + (', its owner is gone or its time is up' if _watched(mine) else ''))
    ends = ['with `t3-golive resume`'] + ([f'when {mine["owner"]["unit"]} is gone'] if mine.get('owner') else []) + (
        [f'at {mine["until"]}'] if mine.get('until') else [])
    say(f'paused new starts ({mine.get("reason", reason)}). It ends {" or ".join(ends)}, never with a golive run '
        f'inside it. To wake a thread at its end, without a shell loop that would hold the switch: '
        f'{wait_line(cfg.state_dir)}')
    return 0


def _hand_over(cfg, adapter, to, step, max_seconds, say, err):
    from golive import osadapter
    if step and not max_seconds:
        return err('--next names no unit that could be seen to end, so it needs --max-seconds')
    with hooks_lock(cfg.state_dir):
        old = read(cfg.state_dir)
        if not _watched(old):
            return err('no pause is on' if old is None else 'the pause that is on has no owner and no longest time: '
                       'nothing ends it but `t3-golive resume` or the run that set it')
        new = {k: v for k, v in old.items() if k not in ('owner', 'next')}
        try:
            if to:
                to = osadapter.unit_name(to)
                run = adapter().unit_run(to)
                if run is None:
                    return err(f'--to {to}: no such user unit runs now; the pause stays as it was')
                new['owner'] = {'unit': to, 'run': run}
            else:
                new['next'] = step
            if max_seconds:
                new['until'] = _utc(_now() + max_seconds)
            elif (why := _over({'until': new.get('until')}, None)):
                return err(f'{why}: give the next step its own with --max-seconds; the pause stays as it was')
            _start_watch(cfg.state_dir, adapter())  # there already, unless someone removed it
        except (osadapter.AdapterError, osadapter.Unsupported, OSError) as e:
            return err(f'the pause stays as it was: {e}')
        _write(marker_path(cfg.state_dir), json.dumps(new))
        until = f', until {new["until"]}' if new.get('until') else ''
        _log(cfg.state_dir, 'handed on', old, f'to {to or step}{until}', say)
    return 0


def main(args, cfg, run_hook, adapter, out=None, err=None):
    """`t3-golive pause`, `pause-hand-over`, `pause-watch` or `resume`. run_hook(path): (exit code or None, detail,
    output). adapter(): the OS adapter, asked for only when a unit is. Exit 0 ok, 1 refused or a hook failed."""
    def say(line):
        print(line, file=out, flush=True)

    def refuse(line):
        print(f't3-golive {args.command}: {line}', file=err, flush=True)
        return 1

    def run_one(path):
        code, detail, _ = run_hook(path)
        return code == 0, detail

    if args.command == 'pause':
        return _pause(cfg, run_hook, adapter, args.reason, args.owner, args.max_seconds, say, refuse)
    if args.command == 'pause-hand-over':
        return _hand_over(cfg, adapter, args.to, args.next, args.max_seconds, say, refuse)
    if args.command == 'pause-watch':
        return watch(cfg, adapter(), run_one, say)
    not_now = []

    def unless():
        why, last = _resume_state(cfg.state_dir)
        if marker_only_failure(last):
            return clear_failed_marker(cfg.state_dir, last)
        not_now.extend([why] if why else [])
        return why
    details = run_post_hooks(cfg.state_dir, cfg.post_hooks, run_one, end_held=True, unless=unless)
    if not_now:
        return refuse(f'not now: {not_now[0]}')
    for detail in details:
        say(detail)
    if os.path.lexists(marker_path(cfg.state_dir)):
        return refuse('a post hook failed: the pause stays on; run `t3-golive resume` again')
    say('resumed: the pause is over')
    return 0
