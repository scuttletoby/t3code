"""Read one Codex instance's T3 usage. Linked environments can run this reader over stdin/stdout."""
import sys
import time

# A timeout can kill ssh before any JSON comes back. Flush each checkpoint before
# the work starts, including the imports. Never put paths or request data here.
if __name__ == '__main__':
    _started = time.monotonic()
    print('usage-stage imports 0', file=sys.stderr, flush=True)

import argparse
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess

DEFAULT_COOLDOWN_HOURS = 4
FUTURE_SKEW_S = 60
RESERVE_RELEASE_S = 12 * 3600
DEFAULT_PACE_BAND = 5.0
WINDOW_KINDS = ('session', 'weekly', 'monthly', 'other')
CONFIG_KEYS = ('unsupportedCooldownHours', 'stateDatabase', 'remoteCodexUsage',
               'usageReadingsDir', 'remoteAntigravityUsage', 'pacing', 'usagePacing')
METER_KEYS = ('unsupportedCooldownHours', 'maxUsedPercentByAccount', 'maxUsedPercent', 'maxAgeMinutes',
              'pacing', 'usagePacing')
READER_TIMEOUT_S = 5
UNLISTED_HOLD = 'Unconfigured Codex instance'   # the relay's hold for a name its machine does not list
STAGES = ('imports', 'request', 'instance', 'directory', 'cache', 'database', 'query', 'reply', 'done')


def _stage(name):
    if __name__ == '__main__':
        elapsed = round((time.monotonic() - _started) * 1000)
        print(f'usage-stage {name} {elapsed}', file=sys.stderr, flush=True)


def valid_instance_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', value) is not None


def read_time(value):
    time = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if time.tzinfo is None:
        raise ValueError('timestamp has no timezone')
    return time


def _finite_number(value):
    return type(value) is int or (isinstance(value, float) and math.isfinite(value))


def closed_problem(cfg, account, project_limit=None):
    """Why `account` is closed for agents, else None: a used-percent limit of 0 means closed, for every provider. Ask
    this before any usage reading: a closed account stays closed at 0% used and with a stale or missing reading.
    `project_limit` is a project's own limit: its 0 closes the account for that project, no other value opens one."""
    by_acct = cfg.get('maxUsedPercentByAccount')
    limit = by_acct.get(account) if isinstance(by_acct, dict) else None
    if limit is None:
        limit = cfg.get('maxUsedPercent')
    if any(_finite_number(v) and v == 0 for v in (limit, project_limit)):
        return f'{account} is closed for agents in the usage config (limit 0)'
    return None


def _pacing_entry(cfg, meter):
    """Resolve effective pacing settings for `meter`, or None when pacing is not configured."""
    if not isinstance(cfg, dict):
        return None
    p_cfg = cfg.get('pacing')
    up_cfg = cfg.get('usagePacing')
    entry = {}
    active = False
    if isinstance(p_cfg, dict):
        if p_cfg.get('enabled') is True:
            active = True
        for key in ('reservePercent', 'bandPercent', 'burnFirst', 'burnFirstWindows', 'noLimits', 'enabled'):
            if key in p_cfg:
                entry[key] = p_cfg[key]
        if 'reservePercent' in p_cfg and p_cfg.get('enabled') is not False:
            active = True
        accounts = p_cfg.get('accounts')
        if isinstance(accounts, dict) and isinstance(accounts.get(meter), dict):
            entry.update(accounts[meter])
            active = entry.get('enabled', True) is not False
    if isinstance(up_cfg, dict) and isinstance(up_cfg.get(meter), dict):
        entry.update(up_cfg[meter])
        active = entry.get('enabled', True) is not False
    if not active or entry.get('enabled') is False or entry.get('noLimits') is True:
        return None
    return entry


def pacing_on(cfg, meter):
    """True when the `pacing` or `usagePacing` config paces `meter`."""
    return _pacing_entry(cfg, meter) is not None


def _burn_first_window_kinds(entry):
    """Match T3's burnFirstWindowKinds: none without burnFirst, all kinds without a list,
    exact listed kinds when a list is given (an empty list means even pace for every window)."""
    if entry.get('burnFirst') is not True:
        return ()
    if 'burnFirstWindows' not in entry or entry['burnFirstWindows'] is None:
        return WINDOW_KINDS
    bf_windows = entry['burnFirstWindows']
    if not isinstance(bf_windows, list):
        return ()
    return tuple(k for k in bf_windows if k in WINDOW_KINDS)


def _validate_pacing_entry(entry, meter):
    reserve = entry.get('reservePercent', 0)
    band = entry.get('bandPercent', DEFAULT_PACE_BAND)
    if not _finite_number(reserve) or not 0 <= reserve <= 100:
        return None, None, f'invalid pacing reservePercent for {meter}'
    if not _finite_number(band) or not 0 <= band <= 100:
        return None, None, f'invalid pacing bandPercent for {meter}'
    return float(reserve), float(band), None


def _pace_window_verdict(entry, reserve, band, meter, window, now):
    """Evaluate one window against T3's UsagePacer math. Returns (verdict, reason, message)."""
    if not isinstance(window, dict):
        return 'unknown', 'invalid', f'corrupt usage reading for {meter}'
    label = window.get('label') or window.get('id') or 'window'
    used = window.get('usedPercent')
    if not _finite_number(used) or used < 0:
        return 'unknown', 'invalid', f'corrupt usage reading for {meter} ({label})'
    reset_raw = window.get('resetsAt')
    secs_left = None
    if reset_raw is not None:
        if not isinstance(reset_raw, str) or not reset_raw:
            return 'unknown', 'invalid', f'corrupt usage reading for {meter} ({label})'
        try:
            reset_at = read_time(reset_raw)
        except ValueError:
            return 'unknown', 'invalid', f'corrupt usage reading for {meter} ({label})'
        secs_left = (reset_at - now).total_seconds()
        if secs_left <= 0:
            return 'unknown', 'resetPassed', f'{meter} usage window expired ({label} resetPassed)'
    dur_raw = window.get('windowDurationMins')
    dur_mins = float(dur_raw) if _finite_number(dur_raw) and dur_raw > 0 else None
    pace_pct = None
    if secs_left is not None and dur_mins is not None:
        length_s = dur_mins * 60.0
        elapsed = max(0.0, min(1.0, (length_s - secs_left) / length_s))
        pace_pct = elapsed * 100.0
    hours_left_share = None if secs_left is None else min(1.0, secs_left / RESERVE_RELEASE_S)
    effective_reserve = 0.0 if reserve == 0 else (None if hours_left_share is None else reserve * hours_left_share)
    ceiling = None if effective_reserve is None else 100.0 - effective_reserve
    w_kind = window.get('kind')
    window_burns_first = w_kind in _burn_first_window_kinds(entry)
    if ceiling is None:
        target = None
    elif window_burns_first:
        target = ceiling
    elif pace_pct is None:
        target = None
    else:
        target = min(pace_pct, ceiling)
    if target is None or ceiling is None:
        return 'unknown', 'noResetClock', f'{meter} usage pace unknown ({label} noResetClock)'
    ceiling_binds = window_burns_first or pace_pct is None or ceiling < pace_pct
    if used >= ceiling:
        return 'ahead', 'reserve', f'{meter} is over usage reserve ({label} {used:g}% >= {ceiling:.0f}% ceiling)'
    if ceiling_binds:
        return 'behind', None, None
    gap = used - target
    if gap > band:
        return 'ahead', 'pace', f'{meter} is ahead of usage pace ({label} {used:g}% used, pace {pace_pct:.0f}%)'
    if gap < -band:
        return 'behind', None, None
    return 'onPace', None, None


def pace_problem(cfg, meter, window, now):
    """None when `window` is within its configured pace line and reserve, else why it is held."""
    entry = _pacing_entry(cfg, meter)
    if entry is None:
        return None
    reserve, band, err = _validate_pacing_entry(entry, meter)
    if err:
        return err
    verdict, _, msg = _pace_window_verdict(entry, reserve, band, meter, window, now)
    return msg if verdict in ('ahead', 'unknown') else None


def pace_windows_problem(cfg, meter, windows, now):
    """Evaluate a window set with T3's UsagePacer instanceVerdict semantics.
    None when the instance has pace room (or pacing is off), else why it is held."""
    entry = _pacing_entry(cfg, meter)
    if entry is None:
        return None
    reserve, band, err = _validate_pacing_entry(entry, meter)
    if err:
        return err
    if not isinstance(windows, list) or not windows:
        return f'{meter} usage pace unknown (emptyRead)'
    seen_ids = set()
    for w in windows:
        if not isinstance(w, dict):
            return f'corrupt usage reading for {meter}'
        wid = w.get('id')
        if isinstance(wid, str) and wid:
            if wid in seen_ids:
                return f'{meter} usage pace unknown ({wid} ambiguous)'
            seen_ids.add(wid)
    results = [_pace_window_verdict(entry, reserve, band, meter, w, now) for w in windows]
    timed = [r for r in results if r[1] != 'noResetClock']
    for verdict, _, msg in timed:
        if verdict == 'ahead':
            return msg
    for verdict, _, msg in timed:
        if verdict == 'unknown':
            return msg
    if not timed:
        return f'{meter} usage pace unknown (noResetClock)'
    return None


def last_limit_stop(database, instance, since, now):
    # The per-run instance survives later provider switches. Use the same typed root failure
    # and partial index predicate as T3's getLimitRecoveryCandidates, including stops without resetAt.
    # Linked hosts and the caller can differ slightly. Include recent stops within that skew.
    latest = now + timedelta(seconds=FUTURE_SKEW_S)
    _stage('database')
    uri = Path(database).expanduser().resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        _stage('query')
        return db.execute("""
            SELECT run.completed_at
            FROM orchestration_v2_projection_turn_items item
            JOIN orchestration_v2_projection_runs run ON run.run_id = item.run_id
            WHERE item.type = 'error' AND item.status = 'failed'
              AND CASE WHEN json_valid(item.payload_json) THEN
                json_extract(item.payload_json, '$.failure.class') = 'usage_limit'
                ELSE 0 END
              AND run.provider_instance_id = ? AND run.status = 'failed'
              AND item.node_id IS json_extract(run.payload_json, '$.rootNodeId')
              AND julianday(run.completed_at) > julianday(?)
              AND julianday(run.completed_at) <= julianday(?)
              AND item.turn_item_id = (
                SELECT error.turn_item_id
                FROM orchestration_v2_projection_turn_items error
                WHERE error.run_id = run.run_id AND error.node_id IS item.node_id
                  AND error.type = 'error' AND error.status = 'failed'
                ORDER BY error.updated_at DESC, error.ordinal DESC, error.turn_item_id DESC
                LIMIT 1
              )
            ORDER BY julianday(run.completed_at) DESC
            LIMIT 1
        """, (instance, since.isoformat(), latest.isoformat())).fetchone()


def reading_fault(instance, usage, now):
    """Why this usage reading cannot be used at all (missing, corrupt or future-dated), else None."""
    windows = usage.get('windows')
    if usage.get('unavailable') is not None or not isinstance(windows, list) or not windows:
        return f'no usage reading for {instance}'
    if not isinstance(usage.get('checkedAt'), str):
        return f'corrupt usage reading for {instance}'
    try:
        if read_time(usage['checkedAt']) > now + timedelta(seconds=FUTURE_SKEW_S):
            return f'usage reading for {instance} is ahead of clock'
        for window in windows:
            if not isinstance(window, dict):
                return f'corrupt usage reading for {instance}'
            used = window.get('usedPercent')
            if not _finite_number(used) or used < 0:
                return f'corrupt usage reading for {instance}'
            reset = window.get('resetsAt')
            if reset is not None:
                if not isinstance(reset, str) or not reset:
                    return f'corrupt usage reading for {instance}'
                read_time(reset)
    except ValueError:
        return f'no usage reading for {instance}'
    return None


def reading_problem(cfg, instance, usage, now):
    """Why this usage reading holds `instance`, by its limits in `cfg`; None when it has usage left."""
    fault = reading_fault(instance, usage, now)
    if fault:
        return fault
    windows = usage['windows']
    by_acct = cfg.get('maxUsedPercentByAccount')
    max_used = by_acct.get(instance) if isinstance(by_acct, dict) else None
    if max_used is None:
        max_used = cfg.get('maxUsedPercent')
    if max_used is None:
        max_used = 95
    if not _finite_number(max_used):
        return f'invalid maxUsedPercent for {instance}'
    active = [w for w in windows if w.get('resetsAt') is None or read_time(w['resetsAt']) > now]
    if not active:
        return f'usage reading for {instance} has expired windows'
    for window in active:
        used = window['usedPercent']
        if used >= max_used:
            return f'{instance} is full ({window.get("label", window.get("id", "window"))} {used:g}%)'
    pace_why = pace_windows_problem(cfg, instance, windows, now)
    if pace_why:
        return pace_why
    age = (now - read_time(usage['checkedAt'])).total_seconds() / 60
    max_age = cfg.get('maxAgeMinutes')
    if max_age is None:
        max_age = 90
    if not _finite_number(max_age) or max_age < 0:
        return f'invalid maxAgeMinutes for {instance}'
    if age > max_age:
        return f'usage reading for {instance} is {age:.0f} min old'
    return None


def cache_dir(cfg, home):
    return Path(cfg.get('cacheDir') or home / 'caches').expanduser()


def account_of(snapshot):
    """T3's hashed account of a Codex cache file (UsageReadingsHistory.accountOf), so no email leaves the machine.
    None unless the login names its workspace: one email can have several workspaces, each with its own usage."""
    auth = snapshot.get('auth') if snapshot.get('driver') == 'codex' else None
    email, workspace = (auth.get('email'), auth.get('workspaceId')) if isinstance(auth, dict) else (None, None)
    if not (isinstance(email, str) and email.strip() and isinstance(workspace, str) and workspace):
        return None
    base = f'codex:{email.strip().lower()}'
    return '.'.join(hashlib.sha256(text.encode()).hexdigest()[:16] for text in (base, f'{base}:{workspace}'))


def account_readings(cfg, now, home=Path('~/.t3')):
    """This machine's valid Codex readings whose account is known. A file that cannot be used is left out."""
    readings = []
    try:
        _stage('directory')
        paths = sorted(cache_dir(cfg, home).glob('*.json'))
    except (OSError, TypeError, ValueError, RuntimeError):
        return readings
    for path in paths:
        try:
            _stage('cache')
            snapshot = json.loads(path.read_text(encoding='utf-8'))
            account, usage = account_of(snapshot), snapshot['usageLimits']
            if account and valid_instance_id(path.stem) and not reading_fault(path.stem, usage, now):
                readings.append({'instanceId': path.stem, 'account': account, 'checkedAt': usage['checkedAt'],
                                 'windows': usage['windows']})
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return readings


def local_problem(cfg, instance, now, home=Path('~/.t3')):
    if not valid_instance_id(instance):
        return 'invalid Codex provider instance id'
    closed = closed_problem(cfg, instance)
    if closed:
        return closed
    try:
        _stage('instance')
        raw = json.loads((cache_dir(cfg, home) / (instance + '.json')).read_text(encoding='utf-8'))
        usage = raw['usageLimits'] if isinstance(raw, dict) else None
        if not isinstance(usage, dict):
            return f'no usage reading for {instance}'
        unavail = usage.get('unavailable')
        reason = unavail.get('reason') if isinstance(unavail, dict) else unavail
        if usage.get('windows') or reason != 'unsupported':
            return reading_problem(cfg, instance, usage, now)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return f'no usage reading for {instance}'

    hours = cfg.get('unsupportedCooldownHours')
    if hours is None:
        hours = DEFAULT_COOLDOWN_HOURS
    if type(hours) is not int or hours < 1:
        return 'unsupportedCooldownHours must be a positive whole number'
    try:
        cooldown = timedelta(hours=hours)
        database = cfg.get('stateDatabase') or home / 'userdata' / 'statev2.sqlite'
        row = last_limit_stop(database, instance, now - cooldown, now)
        if row:
            return f'{instance} hit a usage limit until {(read_time(row[0]) + cooldown).isoformat()}'
    except (OSError, sqlite3.Error, OverflowError, TypeError, ValueError):
        return f'usage-limit history for {instance} is unreadable'
    return None


def _checked_readings(readings, now):
    """The usable part of a reader's `readings`, by this machine's clock."""
    return [r for r in (readings if isinstance(readings, list) else ())
            if isinstance(r, dict) and valid_instance_id(r.get('instanceId')) and isinstance(r.get('account'), str)
            and r['account'] and not reading_fault(r['instanceId'], r, now)]


def _reader_progress(stderr):
    """Use only complete, bounded checkpoints. Older commands and relays may send none."""
    previous, at, longest, slow = None, 0, 0, None
    for line in stderr.rpartition('\n')[0].splitlines():
        match = re.fullmatch(r'usage-stage ([a-z]+) ([0-9]{1,6})', line)
        if not match or match[1] not in STAGES or int(match[2]) < at:
            continue
        elapsed = int(match[2])
        if previous and elapsed - at > longest:
            longest, slow = elapsed - at, previous
        previous, at = match[1], elapsed
    if not previous:
        return ''
    detail = f', slowest {slow} {longest} ms' if slow else ''
    return f', reader {at} ms to {previous}{detail}'


def _last_error(stderr):
    # Only emit fixed phrases. Even a single word of arbitrary stderr can be a
    # hostname or credential. SSH often prefixes or suffixes these with an address.
    line = stderr.rstrip().split('\n')[-1].lower()
    if not line or line.startswith('usage-stage '):
        return ''
    for reason in ('Connection timed out during banner exchange', 'Connection timed out',
                   'Connection reset', 'Connection refused', 'Connection closed', 'Broken pipe',
                   'Could not resolve hostname', 'No route to host', 'Network is unreachable',
                   'Host key verification failed', 'Permission denied', 'No such file or directory',
                   'database is locked', 'unable to open database file', 'Traceback', 'SyntaxError',
                   'ModuleNotFoundError'):
        if reason.lower() in line:
            return f': {reason}'
    return ': stderr redacted'


def remote_answer(provider, command, request, log=None):
    """Shared linked usage protocol. A failed command always holds, including a partial reply."""
    started = time.monotonic()
    stderr = b''
    try:
        result = subprocess.run(command, input=json.dumps(request).encode(), capture_output=True,
                                timeout=READER_TIMEOUT_S, check=True)
        stderr = result.stderr
        answer = json.loads(result.stdout)
        hold = answer['hold']
        if hold is None or (isinstance(hold, str) and hold):
            elapsed = time.monotonic() - started
            if log and elapsed >= 2:
                progress = _reader_progress(stderr.decode(errors='replace'))
                log(f'{provider} usage reader took {elapsed:.3f} s{progress}')
            return answer
        reason = 'bad answer'
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or b''
        reason = f'timeout after {READER_TIMEOUT_S:.1f} s'
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or b''
        program = 'ssh' if Path(command[0]).name.lower() in ('ssh', 'ssh.exe') else 'reader'
        reason = f'{program} exit {exc.returncode}' + _last_error(stderr.decode(errors='replace'))
    except OSError as exc:
        reason = f'could not start reader (errno {exc.errno})'
    except subprocess.SubprocessError:
        reason = 'reader process failed'
    except (ValueError, RecursionError):
        reason = 'bad JSON'
    except (KeyError, TypeError):
        reason = 'bad answer'
    elapsed = time.monotonic() - started
    progress = _reader_progress(stderr.decode(errors='replace'))
    return {'hold': f'{provider} usage reader did not return a reading: {reason} (elapsed {elapsed:.3f} s{progress})'}


def usage_answer(cfg, env, instance, now, log=None):
    """(hold, account readings) of one machine. A reader installed before `readings` existed gives none. The readings
    are None when only the asked name is the reason: an older relay gives them for a name it lists."""
    if not env or env == cfg.get('localEnvironmentId'):
        return local_problem(cfg, instance, now), account_readings(cfg, now)
    readers = cfg.get('remoteCodexUsage') or {}
    if not isinstance(readers, dict):
        return 'invalid Codex usage readers', []
    command = readers.get(env)
    if command is None:
        return f'no Codex usage reader for environment {env}', []
    if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
        return f'invalid Codex usage reader for environment {env}', []
    request = {'instanceId': instance, 'now': now.isoformat(), 'usage': {key: cfg.get(key) for key in METER_KEYS}}
    answer = remote_answer('Codex', command, request, log)
    if answer['hold'] == UNLISTED_HOLD and 'readings' not in answer:
        return answer['hold'], None
    return answer['hold'], _checked_readings(answer.get('readings'), now)


def usage_problem(cfg, env, instance, now):
    """One machine's own answer."""
    return closed_problem(cfg, instance) or usage_answer(cfg, env, instance, now)[0]


class SharedUsage:
    """Usage answers for one pass, where the newest valid reading of an account decides on every machine that uses it.
    Keeps nothing on disk. Each other machine is asked at most once, also when it does not answer. Only an older relay
    that does not list the asked name is asked again, once for each next name. A later question that fails or brings
    an older reading removes nothing: each account keeps its newest reading, with that reading's own time."""

    def __init__(self, log=None):
        self.log = log
        self.newest = {}     # account -> its newest valid reading of this pass, from any machine
        self.asked = set()   # environments, and (environment, instance) where only that name had no readings

    def _ask(self, cfg, env, instance, now):
        hold, readings = usage_answer(cfg, env, instance, now, self.log)
        self.asked.add((env, instance) if readings is None else env)
        for reading in readings or ():
            kept = self.newest.get(reading['account'])
            if kept is None or read_time(reading['checkedAt']) > read_time(kept['checkedAt']):
                self.newest[reading['account']] = reading
        return hold, readings or []

    def problem(self, cfg, env, instance, now):
        closed = closed_problem(cfg, instance)
        if closed:
            return closed
        local = cfg.get('localEnvironmentId')
        env = None if not env or env == local else env
        hold, readings = self._ask(cfg, env, instance, now)
        own = next((r for r in readings if r['instanceId'] == instance), None)
        if own is None:   # no valid reading, or no proof of its account: this machine's own answer stands
            return hold
        remotes = cfg.get('remoteCodexUsage')
        for other in (None, *(remotes if isinstance(remotes, dict) else ())):
            if self.asked.isdisjoint((other, (other, instance))) and (other is None or other != local):
                self._ask(cfg, other, instance, now)
        newest = self.newest[own['account']]
        if read_time(newest['checkedAt']) <= read_time(own['checkedAt']):
            return hold
        return reading_problem(cfg, instance, newest, now)


if __name__ == '__main__':
    _stage('request')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--t3-home', default='~/.t3', type=Path)
    args = parser.parse_args()
    request = json.load(sys.stdin)
    usage_cfg, at = {k: request['usage'].get(k) for k in METER_KEYS}, read_time(request['now'])
    hold = local_problem(usage_cfg, request['instanceId'], at, args.t3_home)
    readings = account_readings(usage_cfg, at, args.t3_home)
    _stage('reply')
    print(json.dumps({'hold': hold, 'readings': readings}), flush=True)
    _stage('done')
