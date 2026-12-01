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


def _window_duration_mins(window):
    dur = window.get('windowDurationMins')
    if _finite_number(dur) and dur > 0:
        return float(dur)
    wid = str(window.get('id') or '').lower()
    kind = str(window.get('kind') or '').lower()
    if wid == 'five_hour' or wid.endswith('-5h') or kind == 'session':
        return 300.0
    if wid == 'seven_day' or wid.startswith('seven_day_') or wid.endswith('-weekly') or kind == 'weekly':
        return 10080.0
    return None


def pace_problem(cfg, meter, window, now):
    """None when `window` is within its configured pace line and reserve, else why it is held."""
    entry = _pacing_entry(cfg, meter)
    if entry is None:
        return None
    reserve = entry.get('reservePercent', 0)
    band = entry.get('bandPercent', DEFAULT_PACE_BAND)
    if not _finite_number(reserve) or not 0 <= reserve <= 100:
        return f'invalid pacing reservePercent for {meter}'
    if not _finite_number(band) or not 0 <= band <= 100:
        return f'invalid pacing bandPercent for {meter}'
    used = window.get('usedPercent')
    if not _finite_number(used):
        return None
    label = window.get('label') or window.get('id') or 'window'
    reset_raw = window.get('resetsAt')
    if not isinstance(reset_raw, str) or not reset_raw:
        if reserve > 0 and used >= 100.0 - reserve:
            return f'{meter} is over usage reserve ({label} {used:g}% >= {100.0 - reserve:.0f}% ceiling)'
        return None
    try:
        reset_at = read_time(reset_raw)
    except ValueError:
        return None
    secs_left = (reset_at - now).total_seconds()
    if secs_left <= 0:
        return None
    effective_reserve = 0.0 if reserve == 0 else reserve * min(1.0, max(0.0, secs_left / RESERVE_RELEASE_S))
    ceiling = 100.0 - effective_reserve
    if used >= ceiling:
        return f'{meter} is over usage reserve ({label} {used:g}% >= {ceiling:.0f}% ceiling)'
    dur_mins = _window_duration_mins(window)
    burn_first = entry.get('burnFirst') is True
    bf_windows = entry.get('burnFirstWindows')
    w_kind = window.get('kind') or ('session' if dur_mins == 300.0 else 'weekly' if dur_mins == 10080.0 else 'other')
    window_burns_first = burn_first and (not isinstance(bf_windows, list) or not bf_windows or w_kind in bf_windows)
    if not window_burns_first and dur_mins is not None:
        length_s = dur_mins * 60.0
        elapsed = max(0.0, min(1.0, (length_s - secs_left) / length_s))
        pace_pct = elapsed * 100.0
        target = min(pace_pct, ceiling)
        if ceiling >= pace_pct and used - target > band:
            return f'{meter} is ahead of usage pace ({label} {used:g}% used, pace {pace_pct:.0f}%)'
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
        usage = json.loads((cache / (instance + '.json')).read_text(encoding='utf-8'))['usageLimits']
        windows = usage.get('windows') or []
        unavail = usage.get('unavailable')
        unavail_reason = unavail.get('reason') if isinstance(unavail, dict) else (unavail if isinstance(unavail, str) else None)
        unsupported = not windows and unavail_reason == 'unsupported'
        if not unsupported:
            if unavail_reason or not windows:
                return f'no usage reading for {instance}'
            checked = read_time(usage['checkedAt'])
            max_used = (cfg.get('maxUsedPercentByAccount') or {}).get(instance) or cfg.get('maxUsedPercent') or 95
            for window in windows:
                reset = window.get('resetsAt')
                if reset and read_time(reset) <= now:
                    continue
                if (window.get('usedPercent') or 0) >= max_used:
                    return f'{instance} is full ({window.get("label", window.get("id"))} {window["usedPercent"]}%)'
                pace_why = pace_problem(cfg, instance, window, now)
                if pace_why:
                    return pace_why
            age = (now - checked).total_seconds() / 60
            if age > (cfg.get('maxAgeMinutes') or 90):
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
