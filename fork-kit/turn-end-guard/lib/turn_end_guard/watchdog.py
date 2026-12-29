"""turn_end_guard.watchdog: wake a registered thread whose wait ended after its turn without waking it.

The Stop hook accepts a live `wait:` as a wake. When that wait later ends without sending its message (T3 gave up:
thread_stopped, thread_gone, dropped, or an adapter's own such state), nothing brings the thread back, and the hook
cannot see it: the thread is not stopping. A timer runs this every 2 minutes. For each thread the config registers
it reads the thread's ledger and its project's wait list, and for every such silent end it has not woken the thread
for yet, it sends the thread one short message through T3 (common/t3_api.py, the slot filler's notify route).

Which waits: a wait named in an open ledger line (`| wake: wait:<id>`), and a wait of the thread itself (its
`threadId`) that no ledger line names yet (the hook's own rule 3). An end older than the project's
`silentEndHours`, or one the record does not date (an older T3), is left to the hook's next stop.

Idle: the hook writes `<thread>.stop.json` (when the thread's top-level session last ended a turn, and its
transcript) on every stop it lets through. A transcript written since, and written in the last `busyMinutes` (15),
says a turn is running: its own stop will be judged by the hook, so the watchdog waits for that. A transcript quiet
for longer is an idle thread whose turn ended without a stop the hook let through (Esc, a usage limit or an API
error, a kill, a guard crash): it is woken. No record (a hook older than this one, or a session that has not
stopped since) counts as idle; T3 queues the message behind a running turn anyway.

Once per wait end: before a message goes out, its ends are kept in `watchdog.json` as "sending" with the message
and its request id; once T3 answers, as what it answered. A run stopped in between sends that same message again
(T3 takes the same request id as the same message within its fixed 30-minute wake window; one that crosses the
window's edge can arrive twice: at least once), and an end that came due since goes in a message of its own: never
folded into the resend under a new request id. A state that cannot be
written sends nothing.

A wait list command that is slow (no answer in WAIT_TIMEOUT: a loaded machine) is a warning in the log. One that fails
(a server restarting) is said on every run, but fails the run only at LIST_STRIKES failures with no good read between.
A list not read for LIST_UNREAD seconds, however slow or failing, fails the run too: a command that hangs looks slow.
`watchdog-lists.json` beside the state keeps both per project, and only a run that reads the list clears them (a
missing, broken or old file: none).

T3 not reached (down, a timeout, a 5xx) is never a failed run: the wake is kept as "sending", one line says why, and
the next run sends it. Every other error fails the run, and main() prints its reason first, whatever it is.

  run(paths, client=None, now=None, dry_run=False, log=None) -> (exit code, [log line])
"""
import datetime, fcntl, hashlib, json, os, sys, time, traceback

from . import archive, guard

STATE_VERSION = 1
WAIT_TIMEOUT = 30           # seconds for the wait list command (no hook budget here)
IDLE_SLACK = 10             # seconds: transcript writes this soon after the stop record are that stop's own
KEEP_DAYS = 31              # woken ends are kept this long (silentEndHours is at most 30 days)
LIST_MAX = 8                # waits named in one message; the rest are counted
DEFAULT_TOKEN = '~/.config/slot-filler/token'
DELIVERY_STUCK = 600        # seconds since a wait fired with a delivery error
LIST_STRIKES = 3            # failed wait lists with no good read between before the run fails (a one-off is no fault)
LIST_UNREAD = 45 * 60       # seconds without a good read before the run fails: a command that hangs looks slow
BUSY_MINUTES = 15          # a transcript written this recently is a running turn; a running turn writes far more often
SETTING_KEYS = {'serverUrl', 'tokenFile', 'timeoutSeconds', 'busyMinutes'}


class Unusable(Exception):
    """The config or the state cannot be used: nothing is sent, the run exits 2."""


def stamp(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def read_config(paths):
    """(config dict or None when there is none, [log line]). Raises Unusable for a file that cannot be used."""
    try:
        with open(paths.config, 'rb') as f:
            raw = f.read(guard.CONFIG_MAX + 1)
    except FileNotFoundError:
        return None, []
    except OSError as e:
        raise Unusable(f'cannot read {paths.config} ({e})')
    try:
        if len(raw) > guard.CONFIG_MAX:
            raise ValueError('larger than 1 MiB')
        cfg = json.loads(raw.decode('utf-8'))
        if not isinstance(cfg, dict):
            raise ValueError('not a JSON object')
        if cfg.get('version') != guard.CONFIG_VERSION:
            raise ValueError(f'"version" must be {guard.CONFIG_VERSION}')
        if not isinstance(cfg.get('threads') or {}, dict) or not isinstance(cfg.get('projects') or {}, dict):
            raise ValueError('"threads" and "projects" must be objects')
        if not isinstance(cfg.get('watchdog') or {}, dict):
            raise ValueError('"watchdog" must be an object')
    except (ValueError, UnicodeDecodeError) as e:
        raise Unusable(f'{paths.config} cannot be used ({e})')
    return cfg, []


def settings(cfg, home):
    """(serverUrl, tokenFile, timeoutSeconds, busy seconds, [log line]) from the config's "watchdog" section."""
    w, log = cfg.get('watchdog') or {}, []
    unknown = sorted(set(w) - SETTING_KEYS)
    if unknown:
        log.append(f'"watchdog": unknown key(s) {", ".join(unknown)} ignored (a typo?)')
    url = w.get('serverUrl') if isinstance(w.get('serverUrl'), str) and w.get('serverUrl') else None
    token = w.get('tokenFile') if isinstance(w.get('tokenFile'), str) and w.get('tokenFile') else DEFAULT_TOKEN
    t = w.get('timeoutSeconds', 30)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not 5 <= t <= 120:
        log.append('"watchdog": "timeoutSeconds" must be a number from 5 to 120: 30 used')
        t = 30
    b = w.get('busyMinutes', BUSY_MINUTES)
    if isinstance(b, bool) or not isinstance(b, (int, float)) or not 1 <= b <= 240:
        log.append(f'"watchdog": "busyMinutes" must be a number from 1 to 240: {BUSY_MINUTES} used')
        b = BUSY_MINUTES
    return url, guard.expand(token, home), t, b * 60, log


# -- state -----------------------------------------------------------------------------------------------------------

def read_state(paths, log):
    """The woken ends: {key: {"at", "result"}}. A missing file is empty; a broken one or one of the wrong shape is
    kept beside as watchdog.json.broken and read as empty (a wait end may be woken for again: a repeat, never a
    silence), and an entry without a time is dropped, for the same reason; one of a newer version raises Unusable and
    is left as it is."""
    path = paths.watchdog()
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return set_aside(path, f'unreadable ({e})', log)
    if not isinstance(data, dict) or not isinstance(data.get('version'), int):
        return set_aside(path, 'not this kit\'s shape', log)
    if data['version'] > STATE_VERSION:
        raise Unusable(f'{path} is of version {data["version"]}, newer than this kit ({STATE_VERSION}): left as it '
                       'is; install the newer kit')
    woken = data.get('woken')
    if not isinstance(woken, dict) or not all(isinstance(v, dict) for v in woken.values()):
        return set_aside(path, 'not this kit\'s shape', log)
    return {k: v for k, v in woken.items() if dated(v)}


def set_aside(path, why, log):
    try:
        os.replace(path, path + '.broken')
        log.append(f'{path} {why}: kept as {path}.broken, started again (a wait end may be woken for twice)')
    except OSError as e:
        raise Unusable(f'{path} {why}, and it cannot be set aside ({e})')
    return {}


def strikes_path(paths):
    return os.path.join(paths.state, 'watchdog-lists.json')


def read_strikes(paths):
    """({project: failed runs since its wait list was last read}, {project: time of the first run since then that did
    not read it}); anything missing, broken or of another shape is {}."""
    try:
        with open(strikes_path(paths), encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}, {}
    failed, unread = (data.get(k) if isinstance(data, dict) else None for k in ('failedRuns', 'unreadSince'))
    return ({k: v for k, v in failed.items() if type(v) is int and v > 0} if isinstance(failed, dict) else {},
            {k: v for k, v in unread.items() if type(v) in (int, float)} if isinstance(unread, dict) else {})


def dated(v):
    return isinstance(v.get('at'), (int, float)) and not isinstance(v['at'], bool)


def pruned(woken, now):
    """The woken ends younger than KEEP_DAYS (an entry without a time goes too)."""
    keep = now - KEEP_DAYS * 86400
    return {k: v for k, v in woken.items() if dated(v) and v['at'] >= keep}


def save_state(paths, woken, now):
    guard.write_json(paths.watchdog(), {'version': STATE_VERSION, 'woken': pruned(woken, now)})


# -- what is due -----------------------------------------------------------------------------------------------------

def busy(paths, thread, now, window=BUSY_MINUTES * 60):
    """True when the thread's transcript was written after its last let-through stop, and within `window` seconds
    of now (a turn is running). Written after the stop but quiet since: the turn ended without a stop the hook let
    through (Esc, a usage limit, an API error, a kill, a guard crash), so the thread is idle."""
    try:
        with open(paths.stop_record(thread), encoding='utf-8') as f:
            rec = json.load(f)
        at, transcript = float(rec['at']), rec.get('transcript')
        if not isinstance(transcript, str):
            return False
        written = os.stat(transcript).st_mtime
        return written > at + IDLE_SLACK and now - written < window
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return False


def end_key(thread, w, ended):
    return f'{thread}\t{w["id"]}\t{ended:.0f}'


def due(thread, project, paths, waits, now):
    """[(key, wait record, ledger item or None)] of the thread's silent wait ends to wake it for (done or not)."""
    text, lines, _too_big = guard.read_ledger(paths.ledger(thread))
    named = {}
    for _n, item, wakes in lines:
        for wake in wakes:
            kind, _, ref = wake.partition(':')
            if kind.lower() == 'wait' and ref:
                named.setdefault(ref, item)
    horizon = now - project['silentEndHours'] * 3600
    out = []
    for w in sorted(waits, key=lambda w: w['id']):
        mine = w.get('threadId') == thread
        if w['id'] not in named and not (mine and w['id'] not in text):
            continue                    # not this thread's, or named by a closed line or a note (seen to)
        if not guard.silent_end(w):
            continue
        ended = guard.ended_at(w)
        if ended is None or ended < horizon:
            continue
        if w['id'] not in named and archive.mentions(paths.ledger(thread), w['id']):
            continue
        out.append((end_key(thread, w, ended), w, named.get(w['id'])))
    return out


def message(thread, ledger, ends):
    lines = ['[turn-end-guard] A wait you relied on ended after your turn, and nothing woke you for it:']
    for _key, w, item in ends[:LIST_MAX]:
        result = w.get('result') if isinstance(w.get('result'), dict) else {}
        outcome = f': {guard.clip(result.get("outcome"), 40)}' if result.get('outcome') else ''
        where = f'; ledger line "{guard.clip(item, 100)}"' if item else ''
        lines.append(f'- wait {guard.clip(w["id"], 40)} ({guard.describe_wait(w)}) ended '
                     f'{guard.clip(w.get("state"), 40)}{outcome} at {stamp(guard.ended_at(w))}{where}')
    if len(ends) > LIST_MAX:
        lines.append(f'- and {len(ends) - LIST_MAX} more')
    lines.append(f'Check each now and act on it; then close its line in {ledger} (name the wait id) or re-arm and '
                 'name the new wait. (Sent once per wait end by the turn-end-guard watchdog.)')
    text = '\n'.join(lines)
    return text if len(text) <= 1500 else text[:1499] + '…'


def resends(woken, thread):
    """[(request id, text, [key])] of this thread's messages kept as "sending" (a run stopped after the send, or T3
    not reached): sent again as they were, one per request id."""
    out = {}
    for k in sorted(woken):
        v = woken[k]
        if k.startswith(thread + '\t') and v.get('result') == 'sending' and isinstance(v.get('rid'), str) \
                and isinstance(v.get('text'), str):
            out.setdefault(v['rid'], (v['rid'], v['text'], []))[2].append(k)
    return list(out.values())


def request_id(thread, keys):
    return 'turn-end-guard-' + hashlib.sha256('\n'.join([thread] + sorted(keys)).encode()).hexdigest()[:32]


# -- the run ---------------------------------------------------------------------------------------------------------

def run(paths, client=None, now=None, dry_run=False, log=None):
    """(exit code, [log line]). 0: nothing due, everything due sent, or only "no slot free", "T3 not reached" or "no
    wait store yet" (logged; tried again next run); 1: a wake T3's client cannot send (its token unusable), a ledger
    that cannot be read, a wait list that failed LIST_STRIKES times or was not read for LIST_UNREAD seconds, or a wake
    with no slot free for guard.SENDING_ALARM seconds: tried again next run; 2: the config or the state cannot be used
    (nothing sent). A wake not delivered for guard.SENDING_ALARM seconds, whatever the reason, is escalated once.
    `log`: the caller's list, which then holds the lines so far when this raises."""
    now = time.time() if now is None else now
    log = [] if log is None else log
    try:
        cfg, more = read_config(paths)
        log += more
        if cfg is None:
            return 0, [f'no {paths.config}: no thread is registered']
        os.makedirs(paths.state, mode=0o700, exist_ok=True)
        lock_fd = os.open(paths.watchdog_lock(), os.O_RDWR | os.O_CREAT, 0o600)
    except Unusable as e:
        return 2, log + [str(e)]
    except OSError as e:
        return 2, log + [f'state folder {paths.state} unusable ({e})']
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0, log + ['another watchdog run is going: this one ends']
        try:
            os.utime(lock_fd)                   # when it last ran, for `turn-end-guard status`
        except OSError:
            pass
        try:
            woken = read_state(paths, log)
        except Unusable as e:
            return 2, log + [str(e)]
        return _run(paths, cfg, woken, client, now, dry_run, log)
    finally:
        os.close(lock_fd)


def _run(paths, cfg, woken, client, now, dry_run, log):
    url, token, timeout, busy_window, more = settings(cfg, paths.home)
    log += more
    threads, projects = cfg.get('threads') or {}, cfg.get('projects') or {}
    wait_lists, code, sent = {}, 0, 0
    for thread in sorted(threads):
        name = threads[thread]
        p = projects.get(name) if isinstance(name, str) else None
        if not isinstance(p, dict):
            log.append(f'{thread}: project {name!r} is not defined: skipped')
            continue
        project, warns = guard.check_project(name, p, paths.home)
        log += [f'{thread}: {w}' for w in warns]
        if 'waitListCommand' not in project:
            continue                    # no waits to watch for this project
        if name not in wait_lists:
            notes = []
            wait_lists[name] = guard.wait_sources(project, WAIT_TIMEOUT, notes)
            log += [f'project {name!r}: {n}' for n in notes]
        waits, errs = wait_lists[name]
        # A firing wait is still live. The adapter owns retries, even when delivery is stuck.
        for w in waits:
            if w.get('threadId') != thread or w.get('state') != 'firing' or not w.get('last_error'):
                continue
            fired = w.get('fired_at')
            if type(fired) in (int, float) and 0 < fired <= now:
                age = int(now - fired)
                log.append(f'{thread}: wait {guard.clip(w["id"])} delivery pending for {age} s, last error: '
                           f'{guard.clip(w["last_error"], 1000)}')
                if age >= DELIVERY_STUCK:
                    code = 1
        # a failing source is said (and fails the run in the end: list_strikes), but the other sources and the
        # kept messages still go: the watchdog acts only on a record it reads, so a wait of the failing source is not
        # woken for, never taken as ended
        for err in errs:
            log.append(f'{thread}: waits not read ({err}): the other sources are checked; this one again next run')
        try:
            ends = [e for e in due(thread, project, paths, waits, now) if e[0] not in woken]
        except Exception as e:  # noqa: BLE001 - one thread's bad file or record never holds back the other threads
            log.append(f'{thread}: its ledger or waits cannot be used ({type(e).__name__}: {guard.clip(e)}): no new '
                       'wait end is woken for')
            ends, code = [], 1
        pending = resends(woken, thread)
        if not ends and not pending:
            continue
        if busy(paths, thread, now, busy_window):
            log.append(f'{thread}: {len(ends) + len(pending)} wait end(s) due, but a turn is running: its stop is '
                       'judged by the hook; checked again next run')
            continue
        batches = list(pending)
        if ends:
            text = message(thread, paths.ledger(thread), ends)
            batches.append((request_id(thread, [k for k, _w, _i in ends]), text, [k for k, _w, _i in ends]))
        if dry_run:
            log += [f'{thread}: would send: {text}' for _rid, text, _keys in batches]
            continue
        if client is None:
            from t3_api import Client       # fork-kit/common: only a run that sends needs it
            client = Client(url, token, timeout)
        for rid, text, keys in batches:
            if any(woken.get(k, {}).get('result') != 'sending' for k in keys):
                for k in keys:              # kept before the send: a stop after it resends this, never folds it
                    woken[k] = {'at': now, 'result': 'sending', 'rid': rid, 'text': text}
                try:
                    save_state(paths, woken, now)
                except OSError as e:
                    return 2, log + [f'{paths.watchdog()} not written ({e}): nothing sent, tried again next run']
            result = send(client, thread, rid, len(keys), text, log)
            if result in (None, 'later', 'unreached'):      # kept as "sending": the same message next run
                late = overdue(paths, woken, thread, name, keys, text, now, log)
                # no slot for a while is a fault too: T3 says that for any dispatch error. T3 not reached never is one
                if result is None or late and result == 'later':
                    code = max(code, 1)
                continue
            for k in keys:
                woken[k] = {'at': woken[k]['at'], 'result': result}
            try:
                save_state(paths, woken, now)
            except OSError as e:
                return 2, log + [f'{paths.watchdog()} not written ({e}): the same wake is sent again next run']
            if result == 'sent':
                sent += 1
            else:
                guard.escalate(paths, thread, name, f'watchdog: {result}: {text}')
    code = max(code, list_strikes(paths, wait_lists, now, dry_run, log))
    if not dry_run and len(pruned(woken, now)) != len(woken):
        try:
            save_state(paths, woken, now)       # drops ends older than KEEP_DAYS
        except OSError as e:
            return 2, log + [f'{paths.watchdog()} not written ({e})']
    log.append(f'{sent} thread(s) woken')
    return code, log


def list_strikes(paths, wait_lists, now, dry_run, log):
    """1 when a project's wait list failed LIST_STRIKES times or was not read for LIST_UNREAD seconds, with no good
    read between (or that cannot be kept), else 0."""
    old_failed, old_unread = read_strikes(paths)
    failed, unread, code = {}, {}, 0
    for name, (_waits, errs) in sorted(wait_lists.items()):
        if not errs:
            continue                    # a good read: both start again
        slow = all(isinstance(e, guard.Slow) for e in errs)     # adds no failure, but clears none either
        n = old_failed.get(name, 0) + (not slow)
        if n:
            failed[name] = n
        since = old_unread.get(name, now)
        unread[name] = since = since if since <= now else now   # the clock was set back
        if n >= LIST_STRIKES:
            log.append(f'project {name!r}: its wait list failed {n} times with no good read between: a fault')
            code = 1
        elif now - since >= LIST_UNREAD:
            log.append(f'project {name!r}: its wait list was not read for {int((now - since) // 60)} min (slow, or it '
                       'hangs): a fault')
            code = 1
        elif slow:
            log.append(f'project {name!r}: its wait list is slow (a fault after {LIST_UNREAD // 60} min without a good '
                       'read)')
        else:
            log.append(f'project {name!r}: its wait list failed ({n} of {LIST_STRIKES} with no good read between '
                       'before that is a fault)')
    if not dry_run and (failed, unread) != (old_failed, old_unread):
        try:
            guard.write_json(strikes_path(paths), {'version': STATE_VERSION, 'failedRuns': failed, 'unreadSince': unread})
        except OSError as e:
            log.append(f'{strikes_path(paths)} not written ({e}): a wait list that is not read fails the run')
            code = 1 if unread else code
    return code


def overdue(paths, woken, thread, project, keys, text, now, log):
    """True when this message has been kept as `sending` for over guard.SENDING_ALARM seconds: logged on every run,
    and escalated once (escalations.log; `turn-end-guard status` warns while it lasts)."""
    first = min(woken[k]['at'] for k in keys)
    if now - first <= guard.SENDING_ALARM:
        return False
    mins = int((now - first) // 60)
    log.append(f'{thread}: a wake has not been delivered for {mins} min (escalated)')
    if not any(woken[k].get('alarmed') for k in keys):
        guard.escalate(paths, thread, project, f'watchdog: a wake not delivered for {mins} min (no agent slot free, '
                       f'or T3 refuses or is down): {text}')
        for k in keys:
            woken[k]['alarmed'] = now
        try:
            save_state(paths, woken, now)
        except OSError as e:
            log.append(f'{paths.watchdog()} not written ({e}): escalated again next run')
    return True


def send(client, thread, rid, count, text, log):
    """'sent', a lasting refusal ('gone: ...', 'refused: ...'), or, with the same message next run, 'later' (no slot
    free: no fault), 'unreached' (T3 down, a timeout, a 5xx: no fault) or None (an error a retry does not mend)."""
    from t3_api import ApiError
    try:
        answer = client.notify(thread, rid, text)
    except ApiError as e:
        log.append(f'{thread}: not sent ({e}): tried again next run')
        return 'unreached' if e.transient else None
    state = answer.get('state') if isinstance(answer, dict) else None
    if state == 'sent':
        log.append(f'{thread}: woken for {count} wait end(s)')
        return 'sent'
    code = answer.get('code') if isinstance(answer, dict) else None
    if code == 'slots_full':
        log.append(f'{thread}: no agent slot free to wake it: the same message next run')
        return 'later'
    if code == 'parent_missing':
        log.append(f'{thread}: T3 says the thread is gone: not woken, and not tried again for these ends')
        return 'gone: parent_missing'
    log.append(f'{thread}: T3 refused the wake ({guard.clip(code, 40)}: '
               f'{guard.clip((answer or {}).get("message"), 120)}): not tried again for these ends')
    return f'refused: {code}'


def main(argv, environ):
    dry = argv == ['--dry-run']
    if argv not in ([], ['--dry-run']):
        sys.stderr.write('usage: turn-end-guard watchdog [--dry-run]\n')
        return 2
    log = []
    try:
        code, log = run(guard.Paths(environ), dry_run=dry, log=log)
    except Exception as e:  # noqa: BLE001 - never a failed run without its reason, on one line
        at = traceback.extract_tb(e.__traceback__)[-1]
        code = 1
        log.append(f'failed ({type(e).__name__}: {guard.clip(e)}) at {os.path.basename(at.filename)}:{at.lineno}')
    for line in log:
        print(f'turn-end-guard watchdog: {line}', file=sys.stderr if code else sys.stdout)
    return code
