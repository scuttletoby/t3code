"""unit-watch: tells a T3 thread within minutes when a systemd unit fails, once per failure streak, with a reminder
every few hours while it stays failed and a line when it recovers. It starts, stops and resets nothing but its own
failed runs (fork-kit/unit-watch/README.md).

  unit-watch scan [--woken-by UNIT]   read the failed units, keep the state, send what is new (what the timer and
                                      the OnFailure= drop-in run); --woken-by only names the unit in the log
  unit-watch status                   the settings, the kept state, the queued messages and the failed units now;
                                      changes nothing
  unit-watch test                     queue one test message for the thread and send what is queued

Settings: the machine file's "unit-watch" section (fork-kit/common/README.md). Exit codes: 0 everything sent (or
nothing to send); 1 a message is still queued (T3 down, its token unusable, no slot to wake the thread: tried again
on the next scan); 2 the settings, the state or systemd cannot be used, no thread is set, or T3 says the thread is
gone: the run fails so `systemctl --user --failed` and the gardener's daily `units` check show it. Every message is
also printed, so the journal holds it whatever T3 does."""
import fcntl, fnmatch, json, os, re, socket, subprocess, sys, tempfile, time

import alert, machine_file, t3_api
from . import judge

KIT = 'unit-watch'
MACHINE_FILE = None     # tests only: read this file instead of the fixed path
MACHINE_OWNER = 0       # tests only: the uid that must own it (root)
SCOPES = ('user', 'system')
OWN = re.compile(r'unit-watch@.*\.service')       # this kit's own runs: their failure is a queued message, below
TRANSIENT = re.compile(r'run-u[0-9]+\.[a-z]+')    # systemd-run's run-u<N> names (gardener's units check: the same)
PROPS = ('Id', 'Names', 'LoadState', 'ActiveState', 'Result', 'ExecMainStatus', 'StateChangeTimestamp')
LINE_MAX = 200          # characters of one journal line in a message
SYSTEMD_TIMEOUT = 30    # seconds for one systemctl or journalctl call


def _path(value):
    return None if (os.path.isabs(value) or value.startswith('~/')) and '\0' not in value else \
        'must be an absolute path or start with ~/'


def _abs(value):
    return None if os.path.isabs(value) else 'must be an absolute path'


def _between(low, high):
    return lambda v: None if low <= v <= high else f'must be from {low} to {high}'


def _names(value):
    return None if all(isinstance(x, str) and x and x.strip() == x and '\0' not in x for x in value) else \
        'must be a list of names or shell-style patterns'


def _scopes(value):
    return None if value and len(set(value)) == len(value) and all(x in SCOPES for x in value) else \
        f'must name one or both of {", ".join(SCOPES)}'


def _thread(value):
    return None if not value or (len(value) <= 200 and not any(c.isspace() for c in value)) else \
        'must be a T3 thread id (no blanks, at most 200 characters)'


def _token_file(value):
    return None if value.startswith('file:') and not _path(value[5:]) else \
        'must be "file:<path>" (an absolute path or ~/...) of a file only this user can read'


SPEC = {
    'threadId': (str, '', _thread),            # the T3 thread the alerts go to; empty: journal only, and exit 2
    'serverUrl': (str, t3_api.DEFAULT_URL, lambda v: None if re.match(r'^https?://[^\s/]+/?$', v) else
                  'must be http(s)://host:port'),
    'tokenFile': (str, 'file:~/.config/slot-filler/token', _token_file),
    'timeoutSeconds': (int, 30, _between(5, 120)),   # one call to T3
    'scopes': (list, ['user'], _scopes),
    'allow': (list, [], _names),               # units failed on purpose or not ours: never alerted
    'transient': (bool, False, None),          # also systemd-run's run-u<N> units
    'remindHours': (int, 6, _between(1, 168)),
    'journalLines': (int, 5, _between(0, 20)),
    'machineName': (str, '', lambda v: None if len(v) <= 64 and '\n' not in v else 'must be one short line'),
    'stateDir': (str, '~/.local/state/unit-watch', _path),
    'systemctl': (str, '/usr/bin/systemctl', _abs),
    'journalctl': (str, '/usr/bin/journalctl', _abs),
}


def settings():
    path = MACHINE_FILE or machine_file.default_path()
    section = machine_file.read_section(KIT, MACHINE_FILE, MACHINE_OWNER)
    cfg = machine_file.fields(section, SPEC, f'{path}: {KIT}')
    cfg['stateDir'] = os.path.expanduser(cfg['stateDir'])
    cfg['tokenFile'] = os.path.expanduser(cfg['tokenFile'][len('file:'):])
    cfg['machineName'] = cfg['machineName'] or socket.gethostname()
    return cfg


class Broken(Exception):
    """The scan cannot be trusted (systemd does not answer, the state file is newer than this kit)."""


def allowed(cfg, k):
    scope, unit = k.split(':', 1)
    return any(fnmatch.fnmatchcase(unit, g) or fnmatch.fnmatchcase(k, g) for g in cfg['allow'])


class World:
    """systemd, the journal, T3 and the clock. Tests give their own."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.api = t3_api.Client(cfg['serverUrl'], cfg['tokenFile'], cfg['timeoutSeconds'])

    def now(self):
        return time.time()

    def systemctl(self, scope, *args):
        try:
            r = subprocess.run([self.cfg['systemctl'], f'--{scope}', '--no-pager', *args], capture_output=True,
                               text=True, timeout=SYSTEMD_TIMEOUT, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as ex:
            raise Broken(f'systemctl --{scope} {args[0]}: {ex}')
        if r.returncode != 0:
            raise Broken(f'systemctl --{scope} {args[0]} exited {r.returncode}: '
                         f'{(r.stderr or r.stdout).strip()[-200:]}')
        return r.stdout

    def journal(self, scope, unit, n):
        """The unit's last `n` journal entries as raw JSON lines ([] when this user can read none)."""
        tries = ([['--user', '-u', unit], [f'--user-unit={unit}']] if scope == 'user' else [['-u', unit]])
        for match in tries:
            try:
                r = subprocess.run([self.cfg['journalctl'], *match, '-n', str(n), '--no-pager', '-q', '-o', 'json',
                                    '--output-fields=MESSAGE,SYSLOG_IDENTIFIER'], capture_output=True, text=True,
                                   timeout=SYSTEMD_TIMEOUT, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                continue
            lines = [x for x in r.stdout.splitlines() if x.strip()]
            if lines:
                return lines
        return []


def journal_lines(raw):
    """Short, redacted lines from journalctl -o json: "HH:MM:SS ident: message", each at most LINE_MAX."""
    out = []
    for line in raw:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get('MESSAGE')
        if isinstance(msg, list):          # journald gives bytes that are not UTF-8 as a list of numbers
            msg = bytes(x for x in msg if isinstance(x, int) and 0 <= x < 256).decode('utf-8', 'replace')
        try:
            stamp = time.strftime('%H:%M:%S', time.localtime(int(e.get('__REALTIME_TIMESTAMP')) / 1e6))
        except (TypeError, ValueError):
            stamp = '?'
        text = alert.redact(f'{stamp} {e.get("SYSLOG_IDENTIFIER") or "?"}: {msg or ""}'.replace('\n', ' '))
        out.append(text if len(text) <= LINE_MAX else text[:LINE_MAX - 3] + '...')
    return out


def failed_units(cfg, world, scope):
    """{name: properties} of the scope's failed units, own runs included (the caller splits them off)."""
    names = [line.split()[0] for line in world.systemctl(scope, 'list-units', '--state=failed', '--all', '--plain',
                                                          '--no-legend').splitlines() if line.strip()]
    if not names:
        return {}
    got = {}
    for chunk in world.systemctl(scope, 'show', '--property=' + ','.join(PROPS), '--', *names).strip().split('\n\n'):
        p = dict(line.split('=', 1) for line in chunk.splitlines() if '=' in line)
        for name in [p.get('Id', '')] + p.get('Names', '').split():
            if name:
                got.setdefault(name, p)
    return {n: got.get(n, {}) for n in names}


def read_failed(cfg, world, say):
    """({key: facts}, judged scopes, own failed runs, problems): the failed units to judge; a scope systemd does not
    answer for is left out of the judged ones, so nothing kept of it is called recovered."""
    failed, judged, own, problems = {}, [], [], []
    for scope in cfg['scopes']:
        try:
            units = failed_units(cfg, world, scope)
        except Broken as ex:
            problems.append(str(ex))
            continue
        judged.append(scope)
        for name, p in units.items():
            if scope == 'user' and OWN.fullmatch(name):
                own.append(name)
                continue
            if not cfg['transient'] and TRANSIENT.fullmatch(name):
                continue
            k = judge.key(scope, name)
            if allowed(cfg, k) or p.get('ActiveState', 'failed') != 'failed':
                continue
            failed[k] = {'result': p.get('Result') or '', 'status': p.get('ExecMainStatus') or '',
                         'failedAt': p.get('StateChangeTimestamp') or ''}
    return failed, judged, own, problems


def add_journal(cfg, world, facts, k):
    if cfg['journalLines'] <= 0:
        return facts
    scope, unit = k.split(':', 1)
    lines = journal_lines(world.journal(scope, unit, cfg['journalLines']))
    note = None if lines else ('no journal lines this user can read' + (
        ': add it to the systemd-journal group for system units' if scope == 'system' else ''))
    return dict(facts, journal=lines, journalNote=note)


# --- the state file -------------------------------------------------------------------------------------------

def load(path, say):
    """The kept state; a new one when there is none, or it is empty or broken (kept beside as state.json.broken,
    said in the journal). A newer version than this kit knows raises Broken and is left as it is."""
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
    except FileNotFoundError:
        return judge.new_state()
    except (OSError, ValueError) as ex:
        say(f'unit-watch: state file {path} unusable ({ex}): starting again; units failed now are alerted again')
        _aside(path)
        return judge.new_state()
    version = state.get('version') if isinstance(state, dict) else None
    if type(version) is int and version > judge.STATE_VERSION:
        raise Broken(f'{path}: version {version} is newer than this kit knows; update the kit')
    if version != judge.STATE_VERSION or not isinstance(state.get('units'), dict) \
            or not isinstance(state.get('outbox'), list) or type(state.get('seq')) is not int:
        say(f'unit-watch: state file {path} is not one this kit knows: starting again')
        _aside(path)
        return judge.new_state()
    return state


def _aside(path):
    try:
        os.replace(path, path + '.broken')
    except OSError:
        pass


def save(path, state):
    """Written whole or not at all: a temp file, fsynced, renamed over the old one."""
    fd, tmp = tempfile.mkstemp(prefix='.state-', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(state, f, sort_keys=True, indent=1)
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


def enqueue(state, text, now, say):
    """Add one message to the outbox (printed whole, so the journal has it whatever happens to it)."""
    seq = state['seq'] + 1
    msg = {'id': f'unit-watch:{seq}:{int(now)}', 'text': text, 'queuedAt': now, 'tries': 0, 'error': ''}
    say(f'unit-watch: queued {msg["id"]}:\n{text}')
    outbox = state['outbox'] + [msg]
    for old in outbox[:-judge.OUTBOX_MAX]:
        say(f'unit-watch: dropped queued {old["id"]} (more than {judge.OUTBOX_MAX} waiting); its text is in this '
            f'journal from {judge.when(old["queuedAt"])}')
    return dict(state, seq=seq, outbox=outbox[-judge.OUTBOX_MAX:])


def flush(cfg, world, state, path, say):
    """Send the queued messages oldest first, saving after each one. (state, exit code): 0 all sent, 1 one is
    still queued and is tried again next scan, 2 no thread or T3 says the thread is gone."""
    while state['outbox']:
        msg = state['outbox'][0]
        if not cfg['threadId']:
            say(f'unit-watch: no threadId in the machine file\'s "{KIT}" section: {len(state["outbox"])} message(s) '
                'kept, journal only (above) until one is set')
            return state, 2
        try:
            ans = world.api.notify(cfg['threadId'], msg['id'], msg['text'])
        except t3_api.ApiError as ex:
            ans = {'state': 'error', 'code': 'down', 'message': str(ex)}
        if isinstance(ans, dict) and ans.get('state') == 'sent':
            state = dict(state, outbox=state['outbox'][1:])
            save(path, state)
            say(f'unit-watch: sent {msg["id"]} to thread {cfg["threadId"]}')
            continue
        code = ans.get('code') if isinstance(ans, dict) else None
        why = f'{code}: {str(ans.get("message") if isinstance(ans, dict) else ans)[:200]}'
        msg = dict(msg, tries=msg['tries'] + 1, error=why)
        state = dict(state, outbox=[msg] + state['outbox'][1:])
        save(path, state)
        if code == 'parent_missing':
            say(f'unit-watch: T3 says thread {cfg["threadId"]} is gone ({why}): fix threadId in the machine file; '
                f'{len(state["outbox"])} message(s) kept, journal only (above)')
            return state, 2
        say(f'unit-watch: {msg["id"]} not sent ({why}); kept, tried again on the next scan (try {msg["tries"]})')
        return state, 1
    return state, 0


# --- the commands ----------------------------------------------------------------------------------------------

def locked(cfg, fn):
    os.makedirs(cfg['stateDir'], mode=0o700, exist_ok=True)
    lock = os.open(os.path.join(cfg['stateDir'], 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)      # one scan at a time; a second (another unit failed) waits its turn
        return fn(os.path.join(cfg['stateDir'], 'state.json'))
    finally:
        os.close(lock)


def scan(cfg, world, say=print, woken_by=None):
    return locked(cfg, lambda path: _scan(cfg, world, say, woken_by, path))


def _scan(cfg, world, say, woken_by, path):
    state = load(path, say)
    if woken_by and woken_by != 'timer':
        say(f'unit-watch: woken by the failure of {woken_by}')
    failed, judged, own, problems = read_failed(cfg, world, say)
    for why in problems:
        say(f'unit-watch: {why}: that scope is not judged this time')
    now = world.now()
    kept = set(state['units'])
    failed = {k: (f if k in kept and not _due(state['units'][k], now, cfg) else add_journal(cfg, world, f, k))
              for k, f in failed.items()}
    state, events = judge.step(state, failed, judged, now, cfg['remindHours'] * 3600, lambda k: allowed(cfg, k))
    if events:
        text = judge.message(events, cfg['machineName'], now, cfg['remindHours'], t3_api.NOTIFY_MAX)
        state = enqueue(state, alert.redact(text), now, say)
    save(path, state)          # the verdict and its message together: a stop after this sends it on the next scan
    state, code = flush(cfg, world, state, path, say)
    if code == 0 and own:
        # this kit's own failed runs were queued messages, all sent now: clear them, so they do not stay failed
        try:
            world.systemctl('user', 'reset-failed', '--', *own)
            say(f'unit-watch: everything sent: reset its own failed runs ({", ".join(own)})')
        except Broken as ex:
            say(f'unit-watch: {ex}')
    return 2 if problems else code


def _due(kept, now, cfg):
    at = kept.get('alertedAt')
    return not (isinstance(at, (int, float)) and 0 <= now - at < cfg['remindHours'] * 3600)


def test(cfg, world, say=print):
    def run(path):
        state = load(path, say)
        state = enqueue(state, f'[unit-watch] {cfg["machineName"]}: test message. Failed systemd units of this '
                               'machine are reported to this thread.', world.now(), say)
        save(path, state)
        return flush(cfg, world, state, path, say)[1]
    return locked(cfg, run)


def status(cfg, world, say=print):
    path = os.path.join(cfg['stateDir'], 'state.json')
    state = load(path, lambda line: say(line.replace('starting again', 'a scan would start again')))
    say(f'thread {cfg["threadId"] or "(none: journal only)"}; scopes {", ".join(cfg["scopes"])}; reminder every '
        f'{cfg["remindHours"]} h; allow {cfg["allow"] or "nothing"}')
    for k, u in sorted(state['units'].items()):
        say(f'kept: {k} failing since {judge.when(u.get("since"))}, {u.get("alerts")} alert(s), last '
            f'{judge.when(u.get("alertedAt"))}')
    for m in state['outbox']:
        say(f'queued: {m["id"]} since {judge.when(m["queuedAt"])}, {m["tries"]} tries, {m["error"] or "not tried"}')
    failed, _, own, problems = read_failed(cfg, world, say)
    for why in problems:
        say(f'now: {why}')
    say('now failed: ' + (', '.join(sorted(failed)) or 'none') + (f'; own failed runs: {", ".join(own)}' if own else ''))
    return 0


def main(argv, say=print, world=None):
    cmd = argv[0] if argv else ''
    woken = None
    if cmd == 'scan' and len(argv) == 3 and argv[1] == '--woken-by':
        woken, argv = re.sub(r'[^A-Za-z0-9@._:\\-]', '?', argv[2])[:200], argv[:1]
    if argv in (['--help'], ['-h']) or len(argv) != 1 or cmd not in ('scan', 'status', 'test'):
        print(__doc__, file=sys.stdout if argv in (['--help'], ['-h']) else sys.stderr)
        return 0 if argv in (['--help'], ['-h']) else 2
    try:
        cfg = settings()
        world = world or World(cfg)
        if cmd == 'status':
            return status(cfg, world, say)
        if cmd == 'test':
            return test(cfg, world, say)
        return scan(cfg, world, say, woken)
    except (machine_file.MachineFileError, Broken, OSError) as ex:
        say(f'unit-watch: {ex}')
        return 2
