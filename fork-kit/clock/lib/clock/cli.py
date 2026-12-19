"""clock-check: is this machine's clock within the limit of real time, and do its time daemons match its role?
Tells the owner once per episode through the machine's alert channel (fork-kit/clock/README.md).

  clock-check check    one check: offset (SNTP, median of the servers), role, the state kept, the alert
                       (what the timer runs, as root)
  clock-check status   one check now; keeps nothing and alerts nothing

Settings: the machine file's "clock" section (none: role system). One line per run. Exit codes: 0 fine (or the
offset unknown fewer than unknownRuns checks in a row), 1 a problem (drift, unknown, role), 2 the check cannot run
(the machine file, the state folder or file); that one alerts once per cause too (event check-failed)."""
import fcntl, json, os, sys, tempfile, time

import machine_file
from . import judge, roles, settings, sntp

KIT, EVENT, BROKEN_EVENT = 'clock', 'clock-wrong', 'check-failed'
STATE_DIR = '/var/db/fork-clock' if sys.platform == 'darwin' else '/var/lib/fork-clock'
MACHINE_FILE = None     # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0       # tests only: the uid that must own it (root)
RECHECK_SECONDS = 15    # a first reading over the limit is read again this much later (a resume settles)


def channel_alert(text, event=EVENT):
    """(sent, why) through the machine file's alert channel. Never raises."""
    import subprocess
    try:
        import alert as channel                 # fork-kit/common/alert.py, installed beside the kit
        section = channel.read(MACHINE_FILE, MACHINE_OWNER)
        if section is None:
            return False, 'no alert channel in the machine file (journal only)'
        done = subprocess.run(section['command'], input=text, capture_output=True, text=True,
                              env=channel.environment(KIT, event), timeout=section['timeoutSeconds'])
        return (True, '') if done.returncode == 0 else (False, f'the alert command exited {done.returncode}')
    except Exception as ex:     # noqa: BLE001 - an alert that cannot be sent is a line, never a crash
        return False, f'{type(ex).__name__}: {ex}'


class StateError(Exception):
    pass


def load(path):
    """The kept state; a new one when there is none or it is broken (said). A newer version is refused."""
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
    except FileNotFoundError:
        return judge.new_state(), ''
    except (OSError, ValueError) as ex:
        return judge.new_state(), f'state file {path} unusable ({ex}): starting again'
    version = state.get('version') if isinstance(state, dict) else None
    if type(version) is int and version > judge.STATE_VERSION:
        raise StateError(f'{path}: version {version} is newer than this kit knows; update the kit')
    if version != judge.STATE_VERSION or set(state) != set(judge.new_state()) \
            or type(state['unknowns']) is not int or state['unknowns'] < 0 \
            or not (state['alerted'] is None or isinstance(state['alerted'], str)):
        return judge.new_state(), f'state file {path} is not one this kit knows: starting again'
    return state, ''


def save(path, state):
    """Written whole or not at all: a temp file, fsynced, renamed over the old one."""
    fd, tmp = tempfile.mkstemp(prefix='.state-', dir=os.path.dirname(path))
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


def look(cfg, ask=sntp.ask_all, run=roles.run, platform=sys.platform, pause=None, say=print):
    """One look now: (verdict, offset, answered, role seen, role problems, answers). With `pause`, a first reading
    over the limit is read again RECHECK_SECONDS later and the second one decides: a clock that a resume left
    behind is stepped within seconds, and alerting on that would alert after every sleep."""
    answers = ask(cfg['servers'])
    verdict, offset, answered = judge.reading([o for _, o, _ in answers], cfg['limitSeconds'])
    if verdict == 'drift' and pause:
        say(f'clock-check: offset {offset:+.3f} s is over the limit: reading again in {RECHECK_SECONDS} s')
        pause(RECHECK_SECONDS)
        answers = ask(cfg['servers'])
        verdict, offset, answered = judge.reading([o for _, o, _ in answers], cfg['limitSeconds'])
    seen, problems = roles.check(cfg['role'], platform, run)
    return verdict, offset, answered, seen, problems, answers


def line(cfg, verdict, offset, answered, seen, problems, unknowns=None):
    off = f'offset {offset:+.3f} s' if offset is not None else 'offset unknown'
    if verdict == 'unknown' and unknowns is not None:
        off += f' ({unknowns} of {cfg["unknownRuns"]} unknown checks before an alert)'
    status = 'ok' if not problems else 'PROBLEM: ' + '; '.join(text for _, text in problems)
    return (f'clock-check: {off}, {answered}/{len(cfg["servers"])} servers answered, limit {cfg["limitSeconds"]:g} s;'
            f' role {seen}; {status}')


def check(cfg, say=print, send=channel_alert, ask=sntp.ask_all, run=roles.run, platform=sys.platform,
          state_dir=None, pause=time.sleep):
    state_dir = state_dir or STATE_DIR
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    lock = os.open(os.path.join(state_dir, 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say('clock-check: another check is running: this one checks nothing')
            return 0
        path = os.path.join(state_dir, 'state.json')
        state, why = load(path)
        if why:
            say(f'clock-check: {why}')
        verdict, offset, answered, seen, role_problems, answers = look(cfg, ask, run, platform, pause, say)
        state, problems, informative = judge.step(state, verdict, offset, cfg['limitSeconds'], cfg['unknownRuns'],
                                                  role_problems)
        say(line(cfg, verdict, offset, answered, seen, problems, state['unknowns']))
        if verdict == 'unknown':
            say('clock-check: ' + '; '.join(f'{name}: {why or "answered"}' for name, _, why in answers))
        action, key = judge.decide(state, problems, informative)
        save(path, state)           # the count first: a run stopped during the alert keeps it, and alerts again
        if action == 'alert':
            text = (f'{os.uname().nodename}: clock-check: ' + '; '.join(t for _, t in problems)
                    + ' (fork-kit/clock/README.md)')
            sent, why = send(text)
            if sent:
                state['alerted'] = key
                save(path, state)
            else:
                say(f'clock-check: alert not sent ({why}): tried again next check')
        elif action == 'recovered':
            say('clock-check: recovered: the earlier alert is over')
            state['alerted'] = None
            save(path, state)
        return 1 if problems else 0
    finally:
        os.close(lock)


def broken(why, say, send, state_dir):
    """The check cannot run: once per cause (kept in the state folder when it can be written)."""
    say(f'clock-check: cannot check: {why}')
    marker = os.path.join(state_dir or STATE_DIR, 'broken')
    try:
        os.makedirs(state_dir or STATE_DIR, mode=0o700, exist_ok=True)
    except OSError:
        pass
    try:
        with open(marker, encoding='utf-8') as f:
            if f.read() == why:
                return 2
    except OSError:
        pass
    sent, err = send(f'{os.uname().nodename}: clock-check cannot run: {why} (fork-kit/clock/README.md)',
                     BROKEN_EVENT)
    if sent:
        try:
            with open(marker, 'w', encoding='utf-8') as f:
                f.write(why)
        except OSError:
            pass
    else:
        say(f'clock-check: alert not sent ({err})')
    return 2


def main(argv, say=print, send=channel_alert, state_dir=None, **kw):
    if not argv or argv[0] in ('-h', '--help') or argv[0] not in ('check', 'status') or len(argv) > 1:
        print(__doc__)
        return 0 if argv and argv[0] in ('-h', '--help') else 2
    try:
        cfg = settings.read(MACHINE_FILE, MACHINE_OWNER)
    except machine_file.MachineFileError as ex:
        return broken(str(ex), say, send, state_dir) if argv[0] == 'check' else (say(f'clock-check: {ex}') or 2)
    if argv[0] == 'status':
        verdict, offset, answered, seen, role_problems, answers = look(cfg, **kw)
        problems = ([('drift', judge.drift_text(offset, cfg['limitSeconds']))] if verdict == 'drift' else []) + \
            [(f'role:{reason}', t) for reason, t in role_problems]
        say(line(cfg, verdict, offset, answered, seen, problems))
        for name, off, why in answers:
            say(f'  {name}: ' + (f'{off:+.4f} s' if off is not None else why))
        return 1 if problems else 0
    try:
        code = check(cfg, say, send, state_dir=state_dir, **kw)
    except (OSError, StateError) as ex:
        return broken(str(ex), say, send, state_dir)
    try:
        os.unlink(os.path.join(state_dir or STATE_DIR, 'broken'))     # it ran: the next breakage alerts again
    except OSError:
        pass
    return code
