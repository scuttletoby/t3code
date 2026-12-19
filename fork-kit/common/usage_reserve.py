"""Usage reserve mode, shared by usage-guard and the slot filler.

When an account's weekly window is at or above its configured reserve line, only important work starts: work that
already runs goes on, new starts wait until the window resets. Read at the moment of a start; no state of its own.

Config (the `reserve` object of the usage-guard config, ~/.config/usage-guard/config.json):
  usedPercentByAccount  {account: used percent at which reserve mode starts}; no entry = never in reserve
  windows               window ids that count (default ["seven_day"])
  importantKinds        {kind: {"about": text, "evidence": regex the reason must match (optional)}}
  readOnlyAgentTypes    native Agent subagent types that cannot write (count as kind "read-only")
  minReasonChars        shortest reason accepted (default 10)
  log                   JSON-lines log of each decision in reserve mode (default
                        ~/.local/state/usage-guard/reserve.jsonl)
Top-level `cacheDir` and `maxAgeMinutes` are the usage guard's own.

A start declares itself important with one line in its text: `[important:<kind>] <reason>`.

Safe side: a reading that cannot be trusted (missing, empty, corrupt, older than maxAgeMinutes and below the line, a
bad reserve config) counts as reserve mode with the usage unknown: important work still starts, the rest waits. A
reading at or above the line stays in reserve however old it is (usage only grows inside a window) until the
window's resetsAt passes: then that window no longer counts and reserve mode ends by itself.
"""
import datetime
import json
import math
import os
import re

DEFAULT_WINDOWS = ('seven_day',)
DEFAULT_MAX_AGE_MINUTES = 90
DEFAULT_MIN_REASON = 10
DEFAULT_LOG = '~/.local/state/usage-guard/reserve.jsonl'
DEFAULT_KINDS = {
    'red-main': {'about': 'fixes a red main/default branch'},
    'deploy': {'about': 'fixes a broken deploy or live service'},
    'security': {'about': 'a security incident'},
    'data-loss': {'about': 'a data-loss incident'},
    'open-pr': {'about': 'finishes or reviews an already-open PR (fix round, merge, review); name the PR',
                'evidence': r'(#|/pull/)\d+'},
    'read-only': {'about': 'a read-only lookup'},
}
DEFAULT_READ_ONLY_AGENT_TYPES = ('Explore', 'Plan', 'claude-code-guide', 'web-fetch')
MARKER = re.compile(r'^[ \t>*-]*\[important:\s*([A-Za-z0-9_-]+)\s*\][ \t]*(.*)$', re.M)
FUTURE_SKEW_S = 60


def _number(v):
    return type(v) is int or (isinstance(v, float) and math.isfinite(v))


def _time(v):
    t = datetime.datetime.fromisoformat(v.replace('Z', '+00:00'))
    if t.tzinfo is None:
        raise ValueError('no timezone')
    return t


def _fmt(p):
    return f'{p:g}'


def config(cfg):
    """(the reserve object, None) or (None, why it is invalid); ({}, None) when reserve mode is not set up."""
    r = cfg.get('reserve') if isinstance(cfg, dict) else None
    if r is None:
        return {}, None
    if not isinstance(r, dict):
        return None, 'reserve must be an object'
    lines = r.get('usedPercentByAccount') or {}
    if not isinstance(lines, dict) or not all(isinstance(k, str) and _number(v) and 0 < v <= 100
                                              for k, v in lines.items()):
        return None, 'reserve.usedPercentByAccount must map account names to a percent (0-100]'
    wins = r.get('windows', list(DEFAULT_WINDOWS))
    if not isinstance(wins, list) or not wins or not all(isinstance(w, str) and w for w in wins):
        return None, 'reserve.windows must be a list of window ids'
    kinds = r.get('importantKinds', DEFAULT_KINDS)
    if not isinstance(kinds, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in kinds.items()):
        return None, 'reserve.importantKinds must map kind names to objects'
    for k, v in kinds.items():
        ev = v.get('evidence')
        if ev is not None:
            try:
                re.compile(ev)
            except (re.error, TypeError):
                return None, f'reserve.importantKinds.{k}.evidence is not a valid pattern'
    for key in ('readOnlyAgentTypes',):
        v = r.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            return None, f'reserve.{key} must be a list of names'
    if not _number(r.get('minReasonChars', DEFAULT_MIN_REASON)):
        return None, 'reserve.minReasonChars must be a number'
    if not isinstance(r.get('log', DEFAULT_LOG), str):
        return None, 'reserve.log must be a path'
    return r, None


def kinds_of(r):
    """The kinds that count (a config that did not validate is passed as None: the built-in kinds)."""
    return (r or {}).get('importantKinds', DEFAULT_KINDS)


def _account_state(cfg, r, acct, line, now):
    """(on, percent left or None, why) for one account."""
    cache_dir = cfg.get('cacheDir') or '~/.t3/caches'
    if not isinstance(cache_dir, str):
        return True, None, 'cacheDir is not a path'
    path = os.path.join(os.path.expanduser(cache_dir), acct + '.json')
    try:
        with open(path) as f:
            lim = json.load(f).get('usageLimits')
        if not isinstance(lim, dict):
            raise ValueError('no usageLimits')
        windows = lim.get('windows')
        if not isinstance(windows, list):
            raise ValueError('no windows')
    except Exception as e:  # noqa: BLE001 - any unreadable reading is unknown
        return True, None, f'no usage reading ({type(e).__name__})'
    wanted = set(r.get('windows', DEFAULT_WINDOWS))
    found = reset = 0
    worst = None
    for w in windows:
        if not isinstance(w, dict) or w.get('id') not in wanted:
            continue
        found += 1
        used = w.get('usedPercent')
        if not _number(used) or used < 0:
            return True, None, f'corrupt usage reading (window {w.get("id")})'
        resets = w.get('resetsAt')
        if resets is not None:
            try:
                if _time(resets) <= now:
                    reset += 1
                    continue          # the window reset since this reading: it no longer counts
            except Exception:  # noqa: BLE001
                return True, None, f'corrupt usage reading (window {w.get("id")} resetsAt)'
        if worst is None or used > worst:
            worst = used
    if not found:
        return True, None, 'usage reading has no ' + '/'.join(sorted(wanted)) + ' window'
    if worst is not None and worst >= line:
        return True, 100 - worst, None
    try:
        checked = _time(lim.get('checkedAt'))
    except Exception:  # noqa: BLE001
        return True, None, 'usage reading has no checkedAt'
    age = (now - checked).total_seconds() / 60
    max_age = cfg.get('maxAgeMinutes', DEFAULT_MAX_AGE_MINUTES)
    if not _number(max_age):
        max_age = DEFAULT_MAX_AGE_MINUTES
    if age < -FUTURE_SKEW_S / 60:
        return True, None, 'usage reading is ahead of the clock'
    if age > max_age:
        return True, None, f'usage reading is {age:.0f} min old (limit {_fmt(max_age)})'
    return False, None if worst is None else 100 - worst, None


def state(cfg, now):
    """None when no reserve line is set up. Else a dict: on (bool), account, left (percent left or None when
    unknown), why (why the usage is unknown, else None)."""
    r, bad = config(cfg)
    if bad:
        return {'on': True, 'account': 'usage-guard config', 'left': None, 'why': bad}
    lines = r.get('usedPercentByAccount') or {}
    if not lines:
        return None
    first_off = None
    for acct in sorted(lines):
        on, left, why = _account_state(cfg, r, acct, lines[acct], now)
        if on:
            return {'on': True, 'account': acct, 'left': left, 'why': why}
        first_off = first_off or {'on': False, 'account': acct, 'left': left, 'why': None}
    return first_off


def declared(r, texts, agent_type=None):
    """(kind, reason) of the first valid important marker in `texts`, or (None, why none counts). A native Agent
    of a read-only subagent type is a read-only lookup by its type."""
    kinds = kinds_of(r)
    ro = (r or {}).get('readOnlyAgentTypes', list(DEFAULT_READ_ONLY_AGENT_TYPES))
    if agent_type and agent_type in ro and 'read-only' in kinds:
        return 'read-only', f'subagent type {agent_type}'
    min_len = (r or {}).get('minReasonChars', DEFAULT_MIN_REASON)
    why = 'no [important:<kind>] line'
    for text in texts:
        if not isinstance(text, str):
            continue
        for m in MARKER.finditer(text):
            kind, reason = m.group(1).lower(), m.group(2).strip()
            if kind not in kinds:
                why = f'kind {kind} is not one of {", ".join(kinds)}'
                continue
            if len(reason) < min_len:
                why = f'[important:{kind}] needs a reason of at least {_fmt(min_len)} characters'
                continue
            ev = kinds[kind].get('evidence')
            if ev and not re.search(ev, reason):
                why = f'[important:{kind}] reason must show its evidence ({kinds[kind].get("about", ev)})'
                continue
            return kind, reason
    return None, why


def strings(value, out=None):
    """Every string inside a tool input, depth first."""
    out = [] if out is None else out
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            strings(v, out)
    elif isinstance(value, list):
        for v in value:
            strings(v, out)
    return out


def headline(st):
    if st['left'] is None:
        return f'reserve mode: {st["account"]} usage unknown ({st["why"]})'
    return f'reserve mode: {st["account"]} at {_fmt(st["left"])}% left'


def refusal(st, r, why_not=None):
    kinds = kinds_of(r)
    return (f'{headline(st)}; only important work starts; queue it for after the weekly reset. '
            'Important work names itself with one line "[important:<kind>] <reason>" in its prompt; kinds: '
            + '; '.join(f'{k} ({v.get("about", "")})' for k, v in kinds.items())
            + (f'. Not counted: {why_not}' if why_not else '') + '.')


def log(r, record, now):
    """Appends one decision as a JSON line (one write, O_APPEND). A log that cannot be written never changes the
    decision."""
    path = os.path.expanduser((r or {}).get('log') or DEFAULT_LOG)
    line = json.dumps(dict({'at': now.isoformat()}, **record), sort_keys=True) + '\n'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except OSError:
        pass
