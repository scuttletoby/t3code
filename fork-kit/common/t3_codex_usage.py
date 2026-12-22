"""Read one Codex instance's T3 usage. Linked environments can run this reader over stdin/stdout."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

DEFAULT_COOLDOWN_HOURS = 4
FUTURE_SKEW_S = 60
RESERVE_RELEASE_S = 12 * 3600
DEFAULT_PACE_BAND = 5.0
WINDOW_KINDS = ('session', 'weekly', 'monthly', 'other')
CONFIG_KEYS = ('unsupportedCooldownHours', 'stateDatabase', 'remoteCodexUsage',
               'usageReadingsDir', 'remoteAntigravityUsage', 'pacing', 'usagePacing')
METER_KEYS = ('unsupportedCooldownHours', 'maxUsedPercentByAccount', 'maxUsedPercent', 'maxAgeMinutes',
              'pacing', 'usagePacing')


def valid_instance_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', value) is not None


def read_time(value):
    time = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if time.tzinfo is None:
        raise ValueError('timestamp has no timezone')
    return time


def _finite_number(value):
    return type(value) is int or (isinstance(value, float) and math.isfinite(value))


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
    uri = Path(database).expanduser().resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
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


def local_problem(cfg, instance, now, home=Path('~/.t3')):
    if not valid_instance_id(instance):
        return 'invalid Codex provider instance id'
    try:
        cache = Path(cfg.get('cacheDir') or home / 'caches').expanduser()
        raw = json.loads((cache / (instance + '.json')).read_text(encoding='utf-8'))
        usage = raw['usageLimits'] if isinstance(raw, dict) else None
        if not isinstance(usage, dict):
            return f'no usage reading for {instance}'
        windows_raw = usage.get('windows')
        unavail = usage.get('unavailable')
        if isinstance(unavail, dict):
            unavail_reason = unavail.get('reason') or 'unavailable'
        elif isinstance(unavail, str) and unavail:
            unavail_reason = unavail
        elif unavail is not None:
            unavail_reason = 'unavailable'
        else:
            unavail_reason = None
        unsupported = (not windows_raw) and unavail_reason == 'unsupported'
        if not unsupported:
            if unavail_reason or not isinstance(windows_raw, list) or not windows_raw:
                return f'no usage reading for {instance}'
            checked_raw = usage.get('checkedAt')
            if not isinstance(checked_raw, str):
                return f'corrupt usage reading for {instance}'
            checked = read_time(checked_raw)
            if checked > now + timedelta(seconds=FUTURE_SKEW_S):
                return f'usage reading for {instance} is ahead of clock'
            by_acct = cfg.get('maxUsedPercentByAccount')
            max_used = by_acct.get(instance) if isinstance(by_acct, dict) else None
            if max_used is None:
                max_used = cfg.get('maxUsedPercent')
            if max_used is None:
                max_used = 95
            if not _finite_number(max_used):
                return f'invalid maxUsedPercent for {instance}'
            active_windows = []
            for window in windows_raw:
                if not isinstance(window, dict):
                    return f'corrupt usage reading for {instance}'
                used = window.get('usedPercent')
                if not _finite_number(used) or used < 0:
                    return f'corrupt usage reading for {instance}'
                reset = window.get('resetsAt')
                if reset is not None:
                    if not isinstance(reset, str) or not reset:
                        return f'corrupt usage reading for {instance}'
                    if read_time(reset) <= now:
                        continue
                active_windows.append(window)
            if not active_windows:
                return f'usage reading for {instance} has expired windows'
            for window in active_windows:
                used = window['usedPercent']
                if used >= max_used:
                    return f'{instance} is full ({window.get("label", window.get("id", "window"))} {used:g}%)'
            pace_why = pace_windows_problem(cfg, instance, windows_raw, now)
            if pace_why:
                return pace_why
            age = (now - checked).total_seconds() / 60
            max_age = cfg.get('maxAgeMinutes')
            if max_age is None:
                max_age = 90
            if not _finite_number(max_age) or max_age < 0:
                return f'invalid maxAgeMinutes for {instance}'
            if age > max_age:
                return f'usage reading for {instance} is {age:.0f} min old'
            return None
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


def usage_problem(cfg, env, instance, now):
    if not env or env == cfg.get('localEnvironmentId'):
        return local_problem(cfg, instance, now)
    try:
        command = (cfg.get('remoteCodexUsage') or {}).get(env)
        if command is None:
            return f'no Codex usage reader for environment {env}'
        if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
            return f'invalid Codex usage reader for environment {env}'
        request = {'instanceId': instance, 'now': now.isoformat(), 'usage': {key: cfg.get(key) for key in METER_KEYS}}
        answer = subprocess.run(command, input=json.dumps(request), capture_output=True, text=True, timeout=5,
                                check=True)
        hold = json.loads(answer.stdout)['hold']
        if hold is None or (isinstance(hold, str) and hold):
            return hold
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return f'Codex usage reader for environment {env} did not return a reading for {instance}'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--t3-home', default='~/.t3', type=Path)
    args = parser.parse_args()
    request = json.load(sys.stdin)
    hold = local_problem({k: request['usage'].get(k) for k in METER_KEYS}, request['instanceId'],
                         read_time(request['now']), args.t3_home)
    print(json.dumps({'hold': hold}))
