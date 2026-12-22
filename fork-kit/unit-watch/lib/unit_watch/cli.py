"""unit-watch: tells a T3 thread within minutes when a systemd unit fails, once per failure streak, with a reminder
every day while it stays failed; a recovery alone sends nothing. It starts, stops and resets nothing but its own
failed runs (fork-kit/unit-watch/README.md).

  unit-watch scan [--woken-by UNIT]   read the failed units, keep the state, send what is new (what the timer and
                                      the OnFailure= drop-in run); --woken-by only names the unit in the log
  unit-watch status                   the settings, the kept state, the queued messages and the failed units now;
                                      changes nothing
  unit-watch test                     queue one test message for the thread and send what is queued
  unit-watch note TEXT                queue TEXT (another kit's report, e.g. a service that crashed and restarts)
                                      and send what is queued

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
TIMER_PROPS = ('Id', 'UnitFileState', 'ActiveState', 'SubState', 'NextElapseUSecRealtime', 'NextElapseUSecMonotonic',
               'Unit', 'StateChangeTimestamp', 'LastTriggerUSec', 'TimersMonotonic', 'TimersCalendar')
TIMER_FILE_STATES = ('enabled', 'enabled-runtime', 'static', 'indirect', 'linked', 'linked-runtime', 'generated')
UNIT_ACTIVE = ('active', 'activating', 'reloading', 'deactivating')
LINE_MAX = 200          # characters of one journal line in a message
SYSTEMD_TIMEOUT = 30    # seconds for one systemctl or journalctl call
UNIT_SUCCESS = '7ad2d189f7e94e70a38c781354912448'   # sd-messages.h SD_MESSAGE_UNIT_SUCCESS: a run that ended well
ONE_OFF_WINDOW = 6 * 3600   # seconds: a unit's next failure within this after a one-off is alerted (fails on and off)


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
    'remindHours': (int, 24, _between(1, 168)),
    'holdMinutes': (int, 15, _between(0, 120)),     # a first failure waits this long for the unit's next run; 0: none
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
        return self._entries(([['--user', '-u', unit], [f'--user-unit={unit}']] if scope == 'user'
                              else [['-u', unit]]), n)

    def journal_tagged(self, scope, tag, since, n):
        """The last `n` entries logged under the syslog identifier `tag` since `since` (systemd's own timestamp
        text), as raw JSON lines. Under load journald can read a short-lived unit's output only after the process
        ended: those lines lose the unit field, so `-u` misses them, but they keep the identifier."""
        match = [f'--identifier={tag}', f'--since={since}']
        return self._entries(([['--user', *match], match] if scope == 'user' else [match]), n)

    def _entries(self, tries, n):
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

    def ran_ok_since(self, scope, unit, since):
        """Whether the journal has a run of the unit that ended well (systemd's "Deactivated successfully",
        systemd 248 and later) at or after `since` (epoch seconds). False when this user can read none."""
        tries = ([['--user', '-u', unit], [f'--user-unit={unit}']] if scope == 'user' else [['-u', unit]])
        for match in tries:
            try:
                r = subprocess.run([self.cfg['journalctl'], *match, f'MESSAGE_ID={UNIT_SUCCESS}',
                                    f'--since=@{int(since)}', '-n', '1', '--no-pager', '-q', '-o', 'cat'],
                                   capture_output=True, text=True, timeout=SYSTEMD_TIMEOUT, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if r.stdout.strip():
                return True
        return False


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


def _parse_show(text):
    """List of (props, multi) dicts from `systemctl show` output (chunks separated by blank lines)."""
    out = []
    for chunk in text.strip().split('\n\n'):
        if not chunk.strip():
            continue
        props, multi = {}, {}
        for line in chunk.splitlines():
            if '=' not in line:
                continue
            k, v = line.split('=', 1)
            props[k] = v
            if k in ('TimersMonotonic', 'TimersCalendar') and v.strip():
                multi.setdefault(k, []).append(v)
        if props:
            out.append((props, multi))
    return out


def _completed_oneshot_timer(props, multi):
    """Whether an elapsed timer is a one-shot boot/startup/active timer that already fired once (no OnCalendar, no
    OnUnitActive/OnUnitInactive, non-empty LastTriggerUSec): normal for e.g. a boot-only timer."""
    if props.get('LastTriggerUSec', '').strip() in ('', 'n/a', '0'):
        return False
    mono = multi.get('TimersMonotonic') or []
    if multi.get('TimersCalendar') or not mono:
        return False
    return not any('OnUnitActiveUSec=' in t or 'OnUnitInactiveUSec=' in t for t in mono)


def _is_elapsed_no_next(p):
    return (p.get('ActiveState') == 'active'
            and p.get('SubState') == 'elapsed'
            and p.get('NextElapseUSecRealtime', '').strip() in ('', 'n/a')
            and p.get('NextElapseUSecMonotonic', '').strip() in ('', 'n/a', '0', 'infinity'))


def stuck_timers(cfg, world, scope):
    """{name: facts} of active timers in `scope` that are stuck (SubState=elapsed, no next realtime or monotonic
    elapse, and not a one-shot boot/startup timer that already ran) while the unit they trigger is not running.
    Reads all timers in one `systemctl show` call, checks candidate triggered units in one batched call, and
    re-reads surviving timers so a service that finished mid-scan does not cause a false alert."""
    out = world.systemctl(scope, 'show', '--property=' + ','.join(TIMER_PROPS), '--', '*.timer')
    candidates = []
    for p, multi in _parse_show(out):
        name = p.get('Id', '')
        if not name.endswith('.timer'):
            continue
        file_state = p.get('UnitFileState', '').strip()
        if not cfg['transient'] and (file_state == 'transient' or TRANSIENT.fullmatch(name)):
            continue
        if file_state != 'transient' and file_state not in TIMER_FILE_STATES:
            continue
        if allowed(cfg, judge.key(scope, name)):
            continue
        if not _is_elapsed_no_next(p):
            continue
        if _completed_oneshot_timer(p, multi):
            continue
        target = p.get('Unit', '').strip() or (name[:-len('.timer')] + '.service')
        candidates.append((name, target, p))
    if not candidates:
        return {}
    targets = sorted({target for _, target, _ in candidates if target})
    states = {}
    if targets:
        shown = world.systemctl(scope, 'show', '--property=Id,Names,ActiveState', '--', *targets)
        for p, _ in _parse_show(shown):
            st = p.get('ActiveState', '')
            for alias in [p.get('Id', '')] + p.get('Names', '').split():
                if alias:
                    states.setdefault(alias, st)
    surviving = [(name, target, p, states.get(target, '')) for name, target, p in candidates
                 if states.get(target, '') not in UNIT_ACTIVE]
    if not surviving:
        return {}
    recheck = {}
    shown = world.systemctl(
        scope, 'show',
        '--property=Id,Names,ActiveState,SubState,NextElapseUSecRealtime,NextElapseUSecMonotonic',
        '--', *sorted({name for name, _, _, _ in surviving}))
    for p, _ in _parse_show(shown):
        for alias in [p.get('Id', '')] + p.get('Names', '').split():
            if alias:
                recheck.setdefault(alias, p)
    stuck = {}
    for name, target, p, unit_state in surviving:
        now_p = recheck.get(name)
        if not now_p or not _is_elapsed_no_next(now_p):
            continue
        stuck[name] = {'stuck': True, 'unit': target, 'unitState': unit_state or 'inactive',
                       'result': 'elapsed', 'status': '', 'failedAt': p.get('StateChangeTimestamp') or ''}
    return stuck


def read_failed(cfg, world, say):
    """({key: facts}, judged scopes, own failed runs, problems): the failed units and stuck timers to judge; a scope
    systemd does not answer for is left out of the judged ones, so nothing kept of it is called recovered."""
    failed, judged, own, problems = {}, [], [], []
    for scope in cfg['scopes']:
        try:
            units = failed_units(cfg, world, scope)
            stuck = stuck_timers(cfg, world, scope)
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
        for name, facts in stuck.items():
            failed.setdefault(judge.key(scope, name), facts)
    return failed, judged, own, problems


def run_tag(world, scope, unit):
    """(SyslogIdentifier, ExecMainStartTimestamp) of the unit's last run; ('', '') when it sets no identifier, its
    run has no start time, or systemd does not answer. Only an identifier the unit sets is used: the default one
    (the program's name, e.g. `python3`) would bring in other programs' lines."""
    try:
        out = world.systemctl(scope, 'show', '--property=SyslogIdentifier,ExecMainStartTimestamp', '--', unit)
    except Broken:
        return '', ''
    p = dict(line.split('=', 1) for line in out.splitlines() if '=' in line)
    tag, since = p.get('SyslogIdentifier', '').strip(), p.get('ExecMainStartTimestamp', '').strip()
    return (tag, since) if tag and since not in ('', 'n/a') else ('', '')


def merged(reads, n):
    """The last `n` entries of several journal reads, each entry once (by its cursor), oldest first."""
    seen = {}
    for raw in reads:
        for line in raw:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            try:
                stamp = int(e.get('__REALTIME_TIMESTAMP'))
            except (TypeError, ValueError):
                stamp = 0
            seen.setdefault(e.get('__CURSOR') or line, (stamp, len(seen), line))
    return [line for _, _, line in sorted(seen.values())][-n:]


def add_journal(cfg, world, facts, k):
    if cfg['journalLines'] <= 0 or facts.get('stuck'):
        return facts
    scope, unit = k.split(':', 1)
    n = cfg['journalLines']
    raw = world.journal(scope, unit, n)
    tag, since = run_tag(world, scope, unit)
    if tag:     # the failed run's lines journald read too late to tag with the unit
        raw = merged([raw, world.journal_tagged(scope, tag, since, n)], n)
    lines = journal_lines(raw)
    note = None if lines else ('no journal lines this user can read' + (
        ': add it to the systemd-journal group for system units' if scope == 'system' else ''))
    return dict(facts, journal=lines, journalNote=note)


# --- the state file -------------------------------------------------------------------------------------------

def load(path, say, read_only=False):
    """The kept state; a new one when there is none, or it is empty, broken or holds an entry of the wrong shape
    (kept beside as state.json.broken, said in the journal; `read_only`: left where it is). A newer version than
    this kit knows raises Broken and is left as it is."""
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
    except FileNotFoundError:
        return judge.new_state()
    except (OSError, ValueError) as ex:
        say(f'unit-watch: state file {path} unusable ({ex}): starting again; units failed now are alerted again')
        if not read_only:
            _aside(path)
        return judge.new_state()
    version = state.get('version') if isinstance(state, dict) else None
    if type(version) is int and version > judge.STATE_VERSION:
        raise Broken(f'{path}: version {version} is newer than this kit knows; update the kit')
    why = 'not one this kit knows' if version != judge.STATE_VERSION else _shape_problem(state)
    if why:
        say(f'unit-watch: state file {path} is {why}: starting again; units failed now are alerted again')
        if not read_only:
            _aside(path)
        return judge.new_state()
    return state


def _num(x):
    return type(x) in (int, float)


def _key(k):
    return isinstance(k, str) and k.split(':', 1)[0] in SCOPES and len(k.split(':', 1)) == 2


def _shape_problem(state):
    """Why the state's entries cannot be used (a scan would crash on them), or None."""
    if not isinstance(state.get('units'), dict) or not isinstance(state.get('outbox'), list) \
            or type(state.get('seq')) is not int:
        return 'not one this kit knows'
    for k, u in state['units'].items():
        if not (_key(k) and isinstance(u, dict) and _num(u.get('since')) and _num(u.get('alertedAt'))
                and type(u.get('alerts')) is int and isinstance(u.get('failedAt'), str)
                and _num(u.get('seenAt', 0))):
            return f'holding a unit entry of the wrong shape ({str(k)[:80]})'
    for m in state['outbox']:
        if not (isinstance(m, dict) and isinstance(m.get('id'), str) and isinstance(m.get('text'), str)
                and _num(m.get('queuedAt')) and type(m.get('tries')) is int and isinstance(m.get('error'), str)
                and type(m.get('batch', 0)) is int and type(m.get('count', 1)) is int
                and isinstance(m.get('events', []), list)
                and all(_event(e) for e in m.get('events', []))):
            return 'holding a queued message of the wrong shape'
    return None


def _event(e):
    return (isinstance(e, list) and len(e) == 4 and e[0] in judge.KINDS and _key(e[1]) and isinstance(e[2], dict)
            and isinstance(e[3], dict) and _num(e[3].get('since', 0))
            and all(isinstance(x, str) for x in e[2].get('journal') or []))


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


def enqueue(state, texts, now, say, events=(), fold=None):
    """Add one scan's messages (one batch) to the outbox, each printed whole, so the journal has it whatever happens
    to it. The batch's first message keeps the scan's `events`; `fold(events, waited)` renders a digest's texts.

    While T3 cannot take them, batches are folded: every waiting batch with events, except the oldest message (the
    only one that may have reached T3 already, so it keeps its request id), becomes one digest of all their events,
    each unit named once per kind. An outage ends with a few messages, not one per scan, and no unit that is still
    failed goes unnamed."""
    outbox = list(state['outbox'])
    seq, outbox = _add(outbox, state['seq'], texts, now, say,
                       [[kind, k, facts, {'since': kept.get('since'), **({'stuck': True} if kept.get('stuck') else {})}]
                        for kind, k, facts, kept in events], 1)
    folded = [m for m in outbox[1:] if _batch_has_events(outbox[1:], m.get('batch'))]
    if fold and len({m.get('batch') for m in folded}) > 1:
        events = _merge([e for m in folded for e in m.get('events') or []])
        n = sum(m.get('count', 1) for m in folded if m.get('events'))
        first = min(m['queuedAt'] for m in folded)
        kept = [m for m in outbox[1:] if m not in folded]
        seq, new = _add([], seq, fold([tuple(e) for e in events], (n, first)), now, say, events, n, first)
        say(f'unit-watch: folded the waiting {", ".join(m["id"] for m in folded)} into '
            f'{", ".join(m["id"] for m in new)} (the texts above)')
        outbox = outbox[:1] + kept + new
    return dict(state, seq=seq, outbox=outbox)


def _add(outbox, seq, texts, now, say, events, count, queued_at=None):
    """(seq, outbox) with one batch of messages added: the first holds the events and how many batches it stands for."""
    batch = seq + 1
    for i, text in enumerate(texts):
        seq += 1
        msg = {'id': f'unit-watch:{seq}:{int(now)}', 'text': text, 'queuedAt': now if queued_at is None else queued_at,
               'tries': 0, 'error': '', 'batch': batch, 'events': events if i == 0 else [],
               'count': count if i == 0 else 0}
        say(f'unit-watch: queued {msg["id"]}:\n{text}')
        outbox = outbox + [msg]
    return seq, outbox


def _batch_has_events(outbox, batch):
    return batch is not None and any(m.get('batch') == batch and m.get('events') for m in outbox)


def _merge(events):
    """One event per unit and kind, the latest; a reminder is left out where the same unit's failure is there. A
    recovery takes the unit's waiting failure and reminder with it: nobody heard of them, so none of it is said."""
    last = {}
    for e in events:
        if e[0] == 'recovered' and [x for x in ('failed', 'reminder') if last.pop((x, e[1]), None)]:
            continue
        last[(e[0], e[1])] = e
    return [list(e) for (kind, k), e in last.items() if not (kind == 'reminder' and ('failed', k) in last)]


def _alerts(events):
    """Whether the events ask for a look: a recovery alone does not."""
    return any(e[0] != 'recovered' for e in events)


def drop_ended(state, now, say, fold):
    """`state` without the queued failures and reminders of units that ended well since (the scan no longer keeps
    them), in the messages T3 was never asked to take (tries 0). What is left of such a message is written again;
    one with no failure left is dropped."""
    seq, out = state['seq'], []
    redone = set()
    for m in state['outbox']:
        if m.get('batch') in redone:
            continue                      # the other parts of a message written again or dropped
        events = m.get('events') or []
        live = [e for e in events if e[0] == 'recovered' or e[1] in state['units']]
        if m['tries'] or not events or (live == events and _alerts(events)):
            out.append(m)
            continue
        redone.add(m.get('batch'))
        say(f'unit-watch: {m["id"]} was never sent and names units that ended well since: '
            + ('written again without them' if _alerts(live) else 'dropped'))
        if _alerts(live):
            n = m.get('count', 1)
            texts = fold([tuple(e) for e in live], (n, m['queuedAt']) if n > 1 else None)
            seq, new = _add([], seq, texts, now, say, live, n, m['queuedAt'])
            out += new
    return dict(state, seq=seq, outbox=out)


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

def _lock(cfg):
    os.makedirs(cfg['stateDir'], mode=0o700, exist_ok=True)
    return os.open(os.path.join(cfg['stateDir'], 'lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)


def _state_path(cfg):
    return os.path.join(cfg['stateDir'], 'state.json')


def _rescan_path(cfg):
    return os.path.join(cfg['stateDir'], 'rescan')


def scan(cfg, world, say=print, woken_by=None):
    """One scan, or none when another is running: then this wake is left as the `rescan` mark, and the running scan
    scans once more before it lets the lock go. N failures at once (a logout, a shared dependency) start N scan
    units, but only one waits on T3; the others end at once."""
    marker, code = _rescan_path(cfg), 0
    os.makedirs(cfg['stateDir'], mode=0o700, exist_ok=True)
    with open(marker, 'w'):          # marked before the lock is tried: the holder sees it when it lets go
        pass
    while os.path.exists(marker):
        lock = _lock(cfg)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                say(f'unit-watch: a scan is running; it scans again for this wake'
                    + (f' ({woken_by})' if woken_by and woken_by != 'timer' else ''))
                return code
            while os.path.exists(marker):
                os.unlink(marker)
                code = _scan(cfg, world, say, woken_by, _state_path(cfg))
                woken_by = None
        finally:
            os.close(lock)
    return code


def _scan(cfg, world, say, woken_by, path):
    state = load(path, say)
    if woken_by and woken_by != 'timer':
        say(f'unit-watch: woken by the failure of {woken_by}')
    failed, judged, own, problems = read_failed(cfg, world, say)
    for why in problems:
        say(f'unit-watch: {why}: that scope is not judged this time')
    now = world.now()
    failed = {k: _again(world, state['units'].get(k), f, k) for k, f in failed.items()}
    state, failed = hold(cfg, world, state, failed, judged, now, say)
    failed = still_running(cfg, world, state, failed, judged)
    failed = {k: (f if k in state['units'] and not f.get('again')
                  and bool(state['units'][k].get('stuck')) == bool(f.get('stuck'))
                  and not _due(state['units'][k], now, cfg)
                  else add_journal(cfg, world, f, k)) for k, f in failed.items()}
    state, events = judge.step(state, failed, judged, now, cfg['remindHours'] * 3600, lambda k: allowed(cfg, k))

    def render(evs, waited=None):
        return judge.message(evs, cfg['machineName'], now, cfg['remindHours'], t3_api.NOTIFY_MAX, waited)
    if _alerts(events):
        # journal lines are redacted where they are read (journal_lines); unit names and systemd's facts are not
        state = enqueue(state, render(events), now, say, events, render)
    elif events:
        say('unit-watch: journal only:\n' + '\n'.join(render(events)))
    state = drop_ended(state, now, say, render)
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


def _held_entries(state):
    """The held units of the state, the well-shaped ones only (state from before holding has none)."""
    held = state.get('held')
    return {k: h for k, h in held.items() if _key(k) and isinstance(h, dict) and _num(h.get('since'))
            and isinstance(h.get('failedAt'), str)} if isinstance(held, dict) else {}


def _one_offs(state, now):
    """{key: [epoch of a one-off, ...]} of the state, the ones younger than ONE_OFF_WINDOW (a time in the future, a
    clock set back, is kept: an alert too early, never one lost); anything of the wrong shape is none."""
    got = state.get('oneOffs')
    out = {}
    for k, times in (got.items() if isinstance(got, dict) else ()):
        keep = [t for t in times if _num(t) and now - t < ONE_OFF_WINDOW][-4:] if isinstance(times, list) else []
        if _key(k) and keep:
            out[k] = keep
    return out


def ended_well(world, k, since):
    """Proof that a run of the unit ended well at or after `since`: systemd's "Deactivated successfully" in the
    journal, or the unit now active or inactive with Result=success (a run that ended well, a service up again, a
    reset-failed, a unit that is gone). A unit that is running again (activating: a run that may hang until its
    TimeoutStartSec and fail again, which is what an outage looks like) is no proof, nor is a systemd that does not
    answer."""
    scope, unit = k.split(':', 1)
    if world.ran_ok_since(scope, unit, since):
        return True
    try:
        out = world.systemctl(scope, 'show', '--property=ActiveState,Result', '--', unit)
    except Broken:
        return False
    p = dict(line.split('=', 1) for line in out.splitlines() if '=' in line)
    return p.get('ActiveState') in ('active', 'inactive') and p.get('Result') == 'success'


def hold(cfg, world, state, failed, judged, now, say):
    """(state, failed): a unit's first failure is held, not alerted, for up to holdMinutes. It is dropped as a
    one-off (a journal line only: a name not resolved for a minute while updates restart the resolver, a GitHub 5xx)
    only on proof that a run of it ended well since the hold began (ended_well): a unit that is merely not failed
    now (running again) stays held. It is alerted once it fails again (a new failure time), when the hold is over
    and no run of it has ended well (still failed, or running again: a run that hangs every time), and at once when
    it had a one-off already within ONE_OFF_WINDOW (it fails on and off: every other run). A unit of a scope not
    read this scan stays held; an alerted streak is never held again. holdMinutes 0, a scope no longer watched or
    an allowlisted unit clears what is held of it."""
    seconds = cfg['holdMinutes'] * 60
    keep = (lambda k: seconds > 0 and k.split(':', 1)[0] in cfg['scopes'] and not allowed(cfg, k))
    held = {k: h for k, h in _held_entries(state).items() if keep(k) and k not in state['units']}
    one_offs = {k: t for k, t in _one_offs(state, now).items() if keep(k)}
    out = {}
    for k, facts in failed.items():
        h = held.get(k)
        if seconds <= 0 or k in state['units'] or facts.get('stuck'):
            held.pop(k, None)
            out[k] = facts
        elif h is None and k in one_offs:
            out[k] = dict(facts, oneOffAt=one_offs.pop(k)[-1])
        elif h is None:
            held[k] = {'since': now, 'failedAt': facts.get('failedAt') or '', 'result': facts.get('result') or '',
                       'status': facts.get('status') or ''}
            say(f'unit-watch: {k} failed ({facts.get("failedAt") or "?"}): held up to {seconds // 60} min; alerted '
                'if its next run fails too, or no run of it ended well by then')
        elif (facts.get('failedAt') and facts['failedAt'] != h['failedAt']) or not 0 <= now - h['since'] < seconds:
            held.pop(k)
            out[k] = dict(facts, firstFailedAt=h['failedAt'])
        # else: still held
    for k in sorted(set(held) - set(failed)):
        if k.split(':', 1)[0] not in judged:
            continue
        h = held[k]
        if ended_well(world, k, h['since']):
            held.pop(k)
            one_offs[k] = one_offs.get(k, []) + [now]
            say(f'unit-watch: {k} ran well again (failed at {h["failedAt"] or "?"}): a one-off, not alerted; a '
                f'second failure within {ONE_OFF_WINDOW // 3600} h is')
        elif not 0 <= now - h['since'] < seconds:
            held.pop(k)
            out[k] = {'result': h.get('result') if isinstance(h.get('result'), str) else '',
                      'status': h.get('status') if isinstance(h.get('status'), str) else '',
                      'failedAt': h['failedAt'], 'firstFailedAt': h['failedAt'], 'noGoodRun': True}
        else:
            say(f'unit-watch: {k} is not failed now, but no run of it has ended well since it failed (running '
                'again?): still held')
    return dict(state, held=held, oneOffs=one_offs), out


def still_running(cfg, world, state, failed, judged):
    """`failed`, plus each kept (alerted) unit that is not failed now but has no run that ended well since a scan
    last saw it failed (ended_well: it is running again, as a run that hangs until it times out): it is not called
    recovered, so a unit that hangs on every run is one streak with its reminders, not an alert and a "recovered"
    line each run."""
    out = dict(failed)
    for k, kept in state['units'].items():
        if k in failed or kept.get('stuck') or k.split(':', 1)[0] not in judged or allowed(cfg, k):
            continue
        if not ended_well(world, k, kept.get('seenAt', kept.get('alertedAt'))):
            out[k] = {'result': '', 'status': '', 'failedAt': kept.get('failedAt') or '', 'running': True}
    return out


def _again(world, kept, facts, k):
    """`facts`, with again=True when the kept unit failed again after a run that ended well since a scan last saw
    it failed (it flapped between two scans): a new failure, not the same streak."""
    if not kept or kept.get('stuck') or facts.get('stuck') or not facts.get('failedAt') \
            or facts['failedAt'] == kept.get('failedAt'):
        return facts
    scope, unit = k.split(':', 1)
    seen = kept.get('seenAt', kept.get('alertedAt'))
    return dict(facts, again=True) if world.ran_ok_since(scope, unit, seen) else facts


def _due(kept, now, cfg):
    at = kept.get('alertedAt')
    return not (isinstance(at, (int, float)) and 0 <= now - at < cfg['remindHours'] * 3600)


def test(cfg, world, say=print):
    return note(cfg, world, f'[unit-watch] {cfg["machineName"]}: test message. Failed systemd units of this machine '
                'are reported to this thread.', say)


def note(cfg, world, text, say=print):
    """Queue one message another kit wrote (redacted, cut to what T3 takes) and send what is queued: the same
    outbox, retries and exit codes as a scan's alerts."""
    text = alert.redact(text)
    text = text if len(text) <= t3_api.NOTIFY_MAX else text[:t3_api.NOTIFY_MAX - 3] + '...'
    lock = _lock(cfg)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = _state_path(cfg)
        state = load(path, say)
        state = enqueue(state, [text], world.now(), say)
        save(path, state)
        code = flush(cfg, world, state, path, say)[1]
    finally:
        os.close(lock)
    if os.path.exists(_rescan_path(cfg)):          # a scan woken meanwhile left it to the lock holder
        scan(cfg, world, say)
    return code


def status(cfg, world, say=print):
    path = _state_path(cfg)
    state = load(path, lambda line: say(line.replace('starting again', 'a scan would start again')), read_only=True)
    say(f'thread {cfg["threadId"] or "(none: journal only)"}; scopes {", ".join(cfg["scopes"])}; reminder every '
        f'{cfg["remindHours"]} h; allow {cfg["allow"] or "nothing"}')
    for k, h in sorted(_held_entries(state).items()):
        say(f'held: {k} failed at {h["failedAt"] or "?"}, seen {judge.when(h["since"])}: alerted if it fails again '
            'or no run of it ends well in time')
    for k, times in sorted(_one_offs(state, world.now()).items()):
        say(f'one-off: {k} at {judge.when(times[-1])}: its next failure within {ONE_OFF_WINDOW // 3600} h is alerted '
            'at once')
    for k, u in sorted(state['units'].items()):
        say(f'kept: {k} {"stuck" if u.get("stuck") else "failing"} since {judge.when(u.get("since"))}, '
            f'{u.get("alerts")} alert(s), last {judge.when(u.get("alertedAt"))}')
    for m in state['outbox']:
        say(f'queued: {m["id"]} since {judge.when(m["queuedAt"])}, {m["tries"]} tries, {m["error"] or "not tried"}')
    failed, _, own, problems = read_failed(cfg, world, say)
    for why in problems:
        say(f'now: {why}')
    stuck_now = sorted(k for k, f in failed.items() if f.get('stuck'))
    failed_now = sorted(k for k, f in failed.items() if not f.get('stuck'))
    say('now failed: ' + (', '.join(failed_now) or 'none')
        + (f'; now stuck: {", ".join(stuck_now)}' if stuck_now else '')
        + (f'; own failed runs: {", ".join(own)}' if own else ''))
    return 0


def main(argv, say=print, world=None):
    cmd = argv[0] if argv else ''
    woken = None
    if cmd == 'scan' and len(argv) == 3 and argv[1] == '--woken-by':
        woken, argv = re.sub(r'[^A-Za-z0-9@._:\\-]', '?', argv[2])[:200], argv[:1]
    text = None
    if cmd == 'note' and len(argv) == 2 and argv[1].strip():
        text, argv = argv[1], argv[:1]
    if argv in (['--help'], ['-h']) or len(argv) != 1 or cmd not in ('scan', 'status', 'test', 'note') \
            or (cmd == 'note' and text is None):
        print(__doc__, file=sys.stdout if argv in (['--help'], ['-h']) else sys.stderr)
        return 0 if argv in (['--help'], ['-h']) else 2
    try:
        cfg = settings()
        world = world or World(cfg)
        if cmd == 'status':
            return status(cfg, world, say)
        if cmd == 'test':
            return test(cfg, world, say)
        if cmd == 'note':
            return note(cfg, world, text, say)
        return scan(cfg, world, say, woken)
    except (machine_file.MachineFileError, Broken, OSError) as ex:
        say(f'unit-watch: {ex}')
        return 2
