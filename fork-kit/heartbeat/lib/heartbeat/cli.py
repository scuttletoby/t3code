"""t3-heartbeat: is the T3 server answering, and is its supervisor beating? Tells the owner once per episode when
not. It restarts, stops and signals nothing (fork-kit/heartbeat/README.md).

  t3-heartbeat check    one read: count it, keep the state, send the episode's alert (what the timer runs)
  t3-heartbeat status   the settings, the kept state and one read now; changes nothing

Settings: the machine file's "heartbeat" section (fork-kit/common/README.md). Exit codes: 0 done (whatever T3's
health), 2 the machine file, the state folder or the state file cannot be used. A check that exits 2 also tells the
owner once through the alert channel (event `check-failed`), keyed by its cause in the runtime folder: again only
for another cause, after a check that ran, or after a reboot. Lines go to stdout, which the timer's unit sends to
the journal; a good read says nothing."""
import fcntl, hashlib, json, os, socket, sys, tempfile, time

import machine_file
from . import judge, read

KIT, EVENT = 'heartbeat', 'unhealthy'   # the alert channel's FORK_KIT_ALERT_KIT and FORK_KIT_ALERT_EVENT
BROKEN_EVENT = 'check-failed'           # the event of the alert that the check itself cannot run
BROKEN_NAME = 't3-heartbeat-broken.json'   # in the runtime folder: the cause last alerted (emptied at reboot)
MACHINE_FILE = None     # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0       # tests only: the uid that must own it (root)
HEARTBEAT_NAME = 'supervisor-heartbeat.json'
ALERTS_NAME = 'supervisor-alerts.json'  # the supervisor's owner events (the top of its ladder)
OWNER_EVENT = 'supervisor-event'        # the FORK_KIT_ALERT_EVENT of one owner event
OWNER_TOLD_NAME = 'owner-events.json'   # in stateDir: the owner events sent, and their tries


def _path(value):
    return None if os.path.isabs(value) or value.startswith('~/') else 'must be an absolute path or start with ~/'


def _between(low, high):
    return lambda v: None if low <= v <= high else f'must be from {low} to {high}'


SPEC = {
    'home': (str, machine_file.REQUIRED, _path),                # the T3 home: <home>/userdata/server-runtime.json
    'reads': (int, 3, _between(2, 60)),                         # failures of the last 2 x reads that start one
    'timeoutSeconds': (int, 10, _between(1, 30)),               # how long one probe waits for the server
    'heartbeatFile': ((str, type(None)), None, lambda v: None if v is None else _path(v)),   # default <home>/userdata/HEARTBEAT_NAME
    'alertsFile': ((str, type(None)), None, lambda v: None if v is None else _path(v)),      # default <home>/userdata/ALERTS_NAME
    'stateDir': (str, '~/.local/state/t3-heartbeat', _path),
}


def settings():
    section = machine_file.read_section(KIT, MACHINE_FILE, MACHINE_OWNER)
    cfg = machine_file.fields(section, SPEC, f'{MACHINE_FILE or machine_file.default_path()}: {KIT}')
    cfg['home'] = os.path.expanduser(cfg['home'])
    cfg['stateDir'] = os.path.expanduser(cfg['stateDir'])
    cfg['heartbeatFile'] = os.path.expanduser(cfg['heartbeatFile'] or os.path.join(cfg['home'], 'userdata',
                                                                                     HEARTBEAT_NAME))
    cfg['alertsFile'] = os.path.expanduser(cfg['alertsFile'] or os.path.join(cfg['home'], 'userdata', ALERTS_NAME))
    return cfg


def channel_alert(text, run=None, event=EVENT):
    """Send `text` through the machine file's alert channel: (sent, why). Never raises."""
    import subprocess
    run = run or subprocess.run
    try:
        import alert as channel                 # fork-kit/common/alert.py, installed beside the kit
        section = channel.read(MACHINE_FILE, MACHINE_OWNER)
        if section is None:
            return False, 'no alert channel in the machine file (journal only)'
        done = run(section['command'], input=text, capture_output=True, text=True,
                   env=channel.environment(KIT, event), timeout=section['timeoutSeconds'])
        return (True, '') if done.returncode == 0 else (False, f'the alert command exited {done.returncode}')
    except Exception as ex:     # noqa: BLE001 - an alert that cannot be sent is a line, never a crash
        return False, f'{type(ex).__name__}: {ex}'


class StateError(Exception):
    pass


def load(path):
    """The kept state, or a new one when there is none or it is broken (said in the returned lines). A newer
    version than this kit knows is refused: it is never overwritten by an older kit."""
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
    except FileNotFoundError:
        return judge.new_state(), []
    except (OSError, ValueError) as ex:
        return judge.new_state(), [f'state file {path} unusable ({ex}): starting again']
    version = state.get('version') if isinstance(state, dict) else None
    if type(version) is int and version > judge.STATE_VERSION:
        raise StateError(f'{path}: version {version} is newer than this kit knows; update the kit')
    if version != judge.STATE_VERSION or set(state) != set(judge.new_state()):
        return judge.new_state(), [f'state file {path} is not one this kit knows: starting again']
    return state, []


def save(path, state):
    """Written whole or not at all: a temp file, fsynced, renamed over the old one."""
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix='.state-', dir=folder)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(state, f, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def problems_now(cfg, seen, now_wall, now_mono, server=read.server_problem, heartbeat=read.heartbeat_file):
    """(problems, seen): this read's troubles, none when healthy."""
    problems = []
    why = server(cfg['home'], cfg['timeoutSeconds'])
    if why:
        problems.append(why)
    ok, why, seen = judge.heartbeat_verdict(heartbeat(cfg['heartbeatFile']), seen, now_wall, now_mono)
    if not ok:
        problems.append(why)
    return problems, seen


class Clocks:
    """The clocks one read takes; tests pass their own."""
    boot_id = staticmethod(read.boot_id)
    suspended = staticmethod(read.suspended_total)
    awake = staticmethod(read.awake_clock)
    wall = staticmethod(time.time)


def check(cfg, say=print, clocks=Clocks, send=channel_alert, server=read.server_problem,
          heartbeat=read.heartbeat_file):
    os.makedirs(cfg['stateDir'], mode=0o700, exist_ok=True)
    lock = os.open(os.path.join(cfg['stateDir'], 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say('t3-heartbeat: another check is running: this one reads nothing')
            return 0
        return _check_locked(cfg, say, clocks, send, server, heartbeat)
    finally:
        os.close(lock)


def _check_locked(cfg, say, clocks, send, server, heartbeat):
    path = os.path.join(cfg['stateDir'], 'state.json')
    state, lines = load(path)
    boot, suspended = clocks.boot_id(), clocks.suspended()
    counts = judge.read_counts(state, boot, suspended)
    state = judge.clocks(state, boot, suspended)
    now = clocks.wall()
    problems, state['seen'] = problems_now(cfg, state['seen'], now, clocks.awake(), server, heartbeat)
    state, to_send, more = judge.step(state, {'counts': counts, 'problems': problems, 'now': now}, cfg['reads'])
    for line in lines + more:
        say(f't3-heartbeat: {line}')
    # saved before the alert and again after it: a stop in between sends it again next time (at least once), never
    # loses it
    save(path, state)
    for key, text in to_send:
        ok, why = send(f'{text} [{socket.gethostname()}]')
        state = judge.sent(state, key, ok)
        say(f't3-heartbeat: alert for {key} ' + ('sent' if ok else f'not sent: {why}'))
        if not ok and state['episode']['tries'] >= judge.MAX_TRIES:
            say(f't3-heartbeat: giving up on the alert for {key} after {judge.MAX_TRIES} tries: this journal is the '
                'only record of the episode')
        save(path, state)
    _owner_events(cfg, say, lambda text: send(text, event=OWNER_EVENT))
    return 0


def _owner_events(cfg, say, send):
    """Each event the supervisor sent up to the owner, through the alert channel once: saved before the send and
    again after it, as the episode's alert (at least once). A told file that is broken starts again."""
    alerts = read.owner_alerts(cfg.get('alertsFile') or os.path.join(cfg['home'], 'userdata', ALERTS_NAME))
    if alerts is None:
        return
    if isinstance(alerts, dict):
        say(f't3-heartbeat: owner events not read: {alerts["bad"]}')
        return
    path = os.path.join(cfg['stateDir'], OWNER_TOLD_NAME)
    try:
        with open(path, encoding='utf-8') as f:
            kept = json.load(f)
        told = kept['told'] if isinstance(kept, dict) and kept.get('version') == 1 and isinstance(
            kept.get('told'), dict) else None
    except FileNotFoundError:
        told = {}
    except (OSError, ValueError):
        told = None
    if told is None:
        say(f't3-heartbeat: {path} is not one this kit knows: starting again (an owner event may be sent again)')
        told = {}
    told, to_send = judge.owner_step(told, alerts)
    save(path, {'version': 1, 'told': told})
    for key, text in to_send:
        ok, why = send(f'{text} [{socket.gethostname()}]')
        told = judge.owner_sent(told, key, ok)
        say(f't3-heartbeat: owner event {key} ' + ('sent' if ok else f'not sent: {why}'))
        save(path, {'version': 1, 'told': told})


def status(cfg, say=print, clocks=Clocks, server=read.server_problem, heartbeat=read.heartbeat_file):
    path = os.path.join(cfg['stateDir'], 'state.json')
    state, lines = load(path)
    for line in lines:
        say(line)
    say(f'home {cfg["home"]}; heartbeat file {cfg["heartbeatFile"]}; {cfg["reads"]} reads in a row')
    episode = state['episode']
    say('episode: none' if episode is None else
        f'episode {episode["key"]} since {time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(episode["since"]))}: '
        f'{episode["why"]} (alert {"sent" if episode["sent"] else "not sent"}, {episode["tries"]} tries)')
    say(f'failed reads among the last {len(state["recent"])} counted: {sum(state["recent"])}; '
        f'good reads in a row {state["good"]}')
    seen = state['seen'] if state['bootId'] == clocks.boot_id() else None
    problems, _ = problems_now(cfg, seen, clocks.wall(), clocks.awake(), server, heartbeat)
    say('now: healthy' if not problems else 'now: ' + '; '.join(problems))
    return 0


def runtime_folder():
    """The user's runtime folder (systemd sets XDG_RUNTIME_DIR for a user unit), or None."""
    folder = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
    return folder if os.path.isabs(folder) and os.path.isdir(folder) else None


def _write_whole(path, value):
    fd, tmp = tempfile.mkstemp(prefix='.t3-heartbeat-', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def broken(why, say=print, send=channel_alert, folder=runtime_folder):
    """The check could not run because of `why` (None: it ran). Tells the owner once per cause, like cleaner's daily
    `alerting` but not every minute: the cause's key is kept in the runtime folder, written before the send (a stop
    in between never sends twice a minute) and after it; a channel that fails is tried at most judge.MAX_TRIES
    times. A check that ran forgets it, so the next break alerts again. Never raises."""
    place = folder()
    path = place and os.path.join(place, BROKEN_NAME)
    try:
        if why is None:
            if path:
                os.unlink(path)
            return
        if path is None:
            say('t3-heartbeat: no runtime folder (XDG_RUNTIME_DIR) to keep the alert in: journal only')
            return
        key = hashlib.sha256(why.encode()).hexdigest()[:16]
        try:
            with open(path, encoding='utf-8') as f:
                kept = json.load(f)
        except (FileNotFoundError, ValueError):
            kept = None
        if not isinstance(kept, dict) or kept.get('key') != key or type(kept.get('tries')) is not int:
            kept = {'key': key, 'tries': 0, 'sent': False}
        if kept.get('sent') or kept['tries'] >= judge.MAX_TRIES:
            return
        kept = {**kept, 'tries': kept['tries'] + 1}
        _write_whole(path, kept)
        ok, why_not = send(f'T3 health check cannot run, so nothing watches T3 until it is fixed: {why} '
                           f'[{socket.gethostname()}]')
        _write_whole(path, {**kept, 'sent': bool(ok)})
        say('t3-heartbeat: alert that the check cannot run ' + ('sent' if ok else f'not sent: {why_not}'))
    except FileNotFoundError:
        pass
    except OSError as ex:
        say(f't3-heartbeat: the alert that the check cannot run is not kept ({ex}): journal only')


def main(argv, say=print, send=None):
    if argv in (['--help'], ['-h']) or len(argv) != 1 or argv[0] not in ('check', 'status'):
        print(__doc__, file=sys.stdout if argv in (['--help'], ['-h']) else sys.stderr)
        return 0 if argv in (['--help'], ['-h']) else 2
    send = send or (lambda text: channel_alert(text, event=BROKEN_EVENT))
    try:
        cfg = settings()
        if argv[0] == 'status':
            return status(cfg, say)
        code = check(cfg, say)
    except (machine_file.MachineFileError, StateError, OSError) as ex:
        say(f't3-heartbeat: {ex}')
        if argv[0] == 'check':
            broken(str(ex), say, send)
        return 2
    broken(None, say, send)
    return code
