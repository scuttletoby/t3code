"""t3-heartbeat: is the T3 server answering, and is its supervisor beating? Tells the owner once per episode when
not. It restarts, stops and signals nothing (fork-kit/heartbeat/README.md).

  t3-heartbeat check    one read: count it, keep the state, send the episode's alert (what the timer runs)
  t3-heartbeat status   the settings, the kept state and one read now; changes nothing

Settings: the machine file's "heartbeat" section (fork-kit/common/README.md). Exit codes: 0 done (whatever T3's
health), 2 the machine file, the state folder or the state file cannot be used. Lines go to stdout, which the
timer's unit sends to the journal; a good read says nothing."""
import fcntl, json, os, socket, sys, tempfile, time

import machine_file
from . import judge, read

KIT, EVENT = 'heartbeat', 'unhealthy'   # the alert channel's FORK_KIT_ALERT_KIT and FORK_KIT_ALERT_EVENT
MACHINE_FILE = None     # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0       # tests only: the uid that must own it (root)
HEARTBEAT_NAME = 'supervisor-heartbeat.json'


def _path(value):
    return None if os.path.isabs(value) or value.startswith('~/') else 'must be an absolute path or start with ~/'


def _between(low, high):
    return lambda v: None if low <= v <= high else f'must be from {low} to {high}'


SPEC = {
    'home': (str, machine_file.REQUIRED, _path),                # the T3 home: <home>/userdata/server-runtime.json
    'reads': (int, 3, _between(2, 60)),                         # failed (or good) reads in a row that start (end) one
    'timeoutSeconds': (int, 10, _between(1, 30)),               # how long one probe waits for the server
    'heartbeatFile': ((str, type(None)), None, lambda v: None if v is None else _path(v)),   # default <home>/userdata/HEARTBEAT_NAME
    'stateDir': (str, '~/.local/state/t3-heartbeat', _path),
}


def settings():
    section = machine_file.read_section(KIT, MACHINE_FILE, MACHINE_OWNER)
    cfg = machine_file.fields(section, SPEC, f'{MACHINE_FILE or machine_file.default_path()}: {KIT}')
    cfg['home'] = os.path.expanduser(cfg['home'])
    cfg['stateDir'] = os.path.expanduser(cfg['stateDir'])
    cfg['heartbeatFile'] = os.path.expanduser(cfg['heartbeatFile'] or os.path.join(cfg['home'], 'userdata',
                                                                                     HEARTBEAT_NAME))
    return cfg


def channel_alert(text, run=None):
    """Send `text` through the machine file's alert channel: (sent, why). Never raises."""
    import subprocess
    run = run or subprocess.run
    try:
        import alert as channel                 # fork-kit/common/alert.py, installed beside the kit
        section = channel.read(MACHINE_FILE, MACHINE_OWNER)
        if section is None:
            return False, 'no alert channel in the machine file (journal only)'
        done = run(section['command'], input=text, capture_output=True, text=True,
                   env=channel.environment(KIT, EVENT), timeout=section['timeoutSeconds'])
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
    return 0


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
    say(f'failed reads in a row {state["bad"]}, good reads in a row {state["good"]}')
    seen = state['seen'] if state['bootId'] == clocks.boot_id() else None
    problems, _ = problems_now(cfg, seen, clocks.wall(), clocks.awake(), server, heartbeat)
    say('now: healthy' if not problems else 'now: ' + '; '.join(problems))
    return 0


def main(argv, say=print):
    if argv in (['--help'], ['-h']) or len(argv) != 1 or argv[0] not in ('check', 'status'):
        print(__doc__, file=sys.stdout if argv in (['--help'], ['-h']) else sys.stderr)
        return 0 if argv in (['--help'], ['-h']) else 2
    try:
        cfg = settings()
        return check(cfg, say) if argv[0] == 'check' else status(cfg, say)
    except (machine_file.MachineFileError, StateError, OSError) as ex:
        say(f't3-heartbeat: {ex}')
        return 2
