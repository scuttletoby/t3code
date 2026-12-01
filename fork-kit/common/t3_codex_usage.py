"""Read one Codex instance's T3 usage. Linked environments can run this reader over stdin/stdout."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

DEFAULT_COOLDOWN_HOURS = 4
FUTURE_SKEW_S = 60
CONFIG_KEYS = ('unsupportedCooldownHours', 'stateDatabase', 'remoteCodexUsage')
METER_KEYS = ('unsupportedCooldownHours', 'maxUsedPercentByAccount', 'maxUsedPercent', 'maxAgeMinutes')


def valid_instance_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', value) is not None


def read_time(value):
    time = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if time.tzinfo is None:
        raise ValueError('timestamp has no timezone')
    return time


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
        unsupported = not windows and (usage.get('unavailable') or {}).get('reason') == 'unsupported'
        if not unsupported:
            if not windows:
                return f'no usage reading for {instance}'
            checked = read_time(usage['checkedAt'])
            max_used = (cfg.get('maxUsedPercentByAccount') or {}).get(instance) or cfg.get('maxUsedPercent') or 95
            for window in windows:
                reset = window.get('resetsAt')
                if reset and read_time(reset) <= now:
                    continue
                if (window.get('usedPercent') or 0) >= max_used:
                    return f'{instance} is full ({window.get("label", window.get("id"))} {window["usedPercent"]}%)'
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
