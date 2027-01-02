"""Usage reserve mode, shared by usage-guard and the slot filler.

When an account's weekly window is at or above its configured reserve line, only important work starts on it: work
that already runs goes on, new starts wait until the window resets. Read at the moment of a start; no state of its
own. Callers may pass `accounts` to `state()` to gate per target account/provider (as usage-guard does, so one
provider's reserve does not block another provider's starts) or omit it for the machine-wide view.

Config (the `reserve` object of the usage-guard config, ~/.config/usage-guard/config.json; other keys are refused):
  usedPercentByAccount  {account: used percent at which reserve mode starts}; no entry = never in reserve
  windows               window ids that count for accounts without a windowsByAccount entry (default: seven_day for
                        Claude/other accounts, gemini-weekly for antigravity*, weekly-kind window for codex*)
  windowsByAccount      {account: [window id, ...]} per-account override of `windows`
  importantKinds        {kind: {"about": text, "evidence": regex the reason must match}}, merged over the built-in
                        kinds (a kind set to null is removed)
  readOnlyAgentTypes    native Agent subagent types that cannot write (count as read-only)
  minReasonChars        shortest reason accepted (default 10)
  staleMarginPoints     a reading older than maxAgeMinutes still counts while it is this many points or more below
                        the line (default 10) and no older than staleMaxMinutes: usage only grows inside a week, so
                        within a few hours it cannot have crossed the line unseen
  staleMaxMinutes       the oldest reading the margin is trusted for (default 240); older is usage unknown
  log                   JSON-lines log of each decision in reserve mode (default
                        ~/.local/state/usage-guard/reserve.jsonl)
  exemptProjects        projects the reserve does not hold back: [{"name", "paths", "projectIds", "repos",
                        "maxUsedPercent"}]. A start is in a project when the session it starts from began in one of
                        `paths` (or below it; a T3 child always runs in its parent's project: its parent's checkout,
                        worktree or project root), when it names one of `projectIds` as the T3 project of a new
                        thread, or (slot filler) when its parent thread's repository is one of `repos`. Missing or
                        empty: no project is exempt. Optional `maxUsedPercent` (a percent [0-100] or {account: percent}
                        map) overrides the usage guard's global hard stop for starts matched to that project; omitted,
                        the global hard stop still holds. 0 closes the account for agents, and no override opens an
                        account the global limits close (t3_codex_usage.closed_problem).
Top-level `cacheDir` and `maxAgeMinutes` are the usage guard's own.

A start declares itself important with one line in its text: `[important:<kind>] <reason>`. Read-only work is never
declared, only shown by its shape: a native Agent of a read-only subagent type, or an MCP start with
`interactionMode: "plan"` (leaving plan mode needs approval). `outsideInput` is not read-only: it limits only T3 host
tools, and the thread keeps Edit, Write and Bash.

Safe side: a reading that cannot be trusted (missing, empty, corrupt, no checkedAt, ahead of the clock, older than
maxAgeMinutes and less than staleMarginPoints below the line or older than staleMaxMinutes, a bad reserve config, a fault in this code) counts as
reserve mode with the usage unknown: important work still starts, the rest waits. A reading at or above the line
stays in reserve however old it is (usage only grows inside a window) until the window's resetsAt passes: then the
window counts as a new week at 0% used from that time, so reserve mode ends by itself (its age counts from resetsAt).
"""
import datetime
import json
import math
import os
import re

import daytime_review

DEFAULT_WINDOWS = ('seven_day',)
ANTIGRAVITY_WINDOWS = ('gemini-weekly',)
CODEX_FALLBACK_WINDOWS = ('secondary',)
DEFAULT_MAX_AGE_MINUTES = 45    # usage-guard's own default for maxAgeMinutes
DEFAULT_MIN_REASON = 10
DEFAULT_STALE_MARGIN = 10
DEFAULT_STALE_MAX_MINUTES = 240
DEFAULT_LOG = '~/.local/state/usage-guard/reserve.jsonl'
# A reference a reader can follow: an issue or PR number, a run, or a commit.
REFERENCE = r'#\d+|/(issues|pull)/\d+|/actions/runs/\d+|\brun\s+\d{5,}|\b[0-9a-f]{7,40}\b'
DEFAULT_KINDS = {
    'red-main': {'about': 'fixes a red main/default branch; name the run, commit or issue', 'evidence': REFERENCE},
    'deploy': {'about': 'fixes a broken deploy or live service; name the run, commit or issue', 'evidence': REFERENCE},
    'security': {'about': 'a security incident'},
    'data-loss': {'about': 'a data-loss incident'},
    'open-pr': {'about': daytime_review.OPEN_PR_WORK,
                'evidence': r'(?i)\bPR\s*#?\d+|/pull/\d+'},
}
READ_ONLY = 'read-only'
DEFAULT_READ_ONLY_AGENT_TYPES = ('Explore', 'Plan', 'claude-code-guide', 'web-fetch')
RESERVE_KEYS = ('usedPercentByAccount', 'windows', 'windowsByAccount', 'importantKinds', 'readOnlyAgentTypes',
                'minReasonChars', 'staleMarginPoints', 'staleMaxMinutes', 'log', 'exemptProjects')
EXEMPT_MATCH_KEYS = ('paths', 'projectIds', 'repos')
EXEMPT_KEYS = ('name', *EXEMPT_MATCH_KEYS, 'maxUsedPercent')
EXEMPT = 'exempt-project'
REPO_NAME = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
KIND_NAME = re.compile(r'^[a-z0-9_-]+$')
MARKER = re.compile(r'^[ \t>*-]*(?:\d+[.)][ \t]*)?\[(?i:important):\s*([A-Za-z0-9_-]+)\s*\][ \t]*(.*)$', re.M)
FUTURE_SKEW_S = 60


def _number(v):
    return type(v) is int or (isinstance(v, float) and math.isfinite(v))


def valid_percent(v):
    """A hard-stop limit; 0 means closed for agents (t3_codex_usage.closed_problem)."""
    return _number(v) and 0 <= v <= 100


def _time(v):
    t = datetime.datetime.fromisoformat(v.replace('Z', '+00:00'))
    if t.tzinfo is None:
        raise ValueError('no timezone')
    return t


def _fmt(p):
    return f'{p:g}'


def config(cfg):
    """(the reserve object with its kinds merged, None) or (None, why it is invalid); ({}, None) when reserve mode is
    not set up."""
    r = cfg.get('reserve') if isinstance(cfg, dict) else None
    if r is None:
        return {}, None
    if not isinstance(r, dict):
        return None, 'reserve must be an object'
    odd = sorted(k for k in r if k not in RESERVE_KEYS)
    if odd:
        return None, f'reserve has unknown key {", ".join(map(str, odd))[:120]} (it takes {", ".join(RESERVE_KEYS)})'
    lines = r.get('usedPercentByAccount', {})
    if not isinstance(lines, dict) or not all(isinstance(k, str) and k and _number(v) and 0 < v <= 100
                                              for k, v in lines.items()):
        return None, 'reserve.usedPercentByAccount must map account names to a percent (0-100]'
    wins = r.get('windows', list(DEFAULT_WINDOWS))
    if not isinstance(wins, list) or not wins or not all(isinstance(w, str) and w for w in wins):
        return None, 'reserve.windows must be a list of window ids'
    wins_by_acct = r.get('windowsByAccount', {})
    if not isinstance(wins_by_acct, dict) or not all(
            isinstance(k, str) and k and isinstance(v, list) and v and all(isinstance(w, str) and w for w in v)
            for k, v in wins_by_acct.items()):
        return None, 'reserve.windowsByAccount must map account names to lists of window ids'
    extra = r.get('importantKinds', {})
    if not isinstance(extra, dict):
        return None, 'reserve.importantKinds must map kind names to objects'
    kinds = dict(DEFAULT_KINDS)
    for k, v in extra.items():
        name = k.lower() if isinstance(k, str) else k
        if not isinstance(name, str) or not KIND_NAME.match(name) or name == READ_ONLY:
            return None, (f'reserve.importantKinds: {str(k)[:40]} is not a kind name (a-z, 0-9, _ and -; '
                          f'{READ_ONLY} is shown by its shape, never declared)')
        if v is None:
            kinds.pop(name, None)
            continue
        if not isinstance(v, dict) or not isinstance(v.get('about', ''), str):
            return None, f'reserve.importantKinds.{name} must be an object with an "about" text'
        ev = v.get('evidence')
        if ev is not None:
            try:
                re.compile(ev)
            except (re.error, TypeError):
                return None, f'reserve.importantKinds.{name}.evidence is not a valid pattern'
        kinds[name] = v
    ro = r.get('readOnlyAgentTypes', list(DEFAULT_READ_ONLY_AGENT_TYPES))
    if not isinstance(ro, list) or not all(isinstance(x, str) for x in ro):
        return None, 'reserve.readOnlyAgentTypes must be a list of names'
    for key, default in (('minReasonChars', DEFAULT_MIN_REASON), ('staleMarginPoints', DEFAULT_STALE_MARGIN),
                         ('staleMaxMinutes', DEFAULT_STALE_MAX_MINUTES)):
        v = r.get(key, default)
        if not _number(v) or v < 0:
            return None, f'reserve.{key} must be a number of 0 or more'
    if not isinstance(r.get('log', DEFAULT_LOG), str) or '\0' in r.get('log', DEFAULT_LOG):
        return None, 'reserve.log must be a path'
    bad = _exempt_problem(r.get('exemptProjects', []))
    if bad:
        return None, bad
    return dict(r, importantKinds=kinds), None


def _exempt_problem(projects):
    """Why reserve.exemptProjects is invalid, else None."""
    if not isinstance(projects, list):
        return 'reserve.exemptProjects must be a list of projects'
    for i, p in enumerate(projects):
        where = f'reserve.exemptProjects[{i}]'
        if not isinstance(p, dict):
            return f'{where} must be an object'
        odd = sorted(str(k) for k in p if k not in EXEMPT_KEYS)
        if odd:
            return f'{where} has unknown key {", ".join(odd)[:80]} (it takes {", ".join(EXEMPT_KEYS)})'
        if not isinstance(p.get('name'), str) or not p['name'].strip():
            return f'{where} needs a "name"'
        lists = {k: p.get(k, []) for k in EXEMPT_MATCH_KEYS}
        if not all(isinstance(v, list) and all(isinstance(x, str) and x and '\0' not in x for x in v)
                   for v in lists.values()):
            return f'{where}: paths, projectIds and repos must be lists of names'
        if not any(lists.values()):
            return f'{where} names no paths, projectIds or repos'
        for path in lists['paths']:
            if not os.path.isabs(path) or os.path.normpath(path) == '/':
                return f'{where}.paths: {path[:80]} must be an absolute folder other than /'
        for repo in lists['repos']:
            if not REPO_NAME.match(repo):
                return f'{where}.repos: {repo[:80]} is not owner/name'
        if 'maxUsedPercent' in p:
            mp = p['maxUsedPercent']
            if isinstance(mp, dict):
                if not all(isinstance(k, str) and k and valid_percent(v) for k, v in mp.items()):
                    return f'{where}.maxUsedPercent must be a percent [0-100] or map account names to a percent [0-100]'
            elif not valid_percent(mp):
                return f'{where}.maxUsedPercent must be a percent [0-100] or map account names to a percent [0-100]'
    return None


def _under(directory, root):
    return directory == root or directory.startswith(root.rstrip('/') + '/')


def exempt_entry(r, directory=None, project_id=None, repo=None):
    """The matched exemptProjects entry a start runs in, else None: `directory` (the folder its session began in) at
    or below one of a project's paths (as written or with links resolved), `project_id` one of its projectIds, or
    `repo` (owner/name, any case) one of its repos. A config that did not validate (None) exempts nothing."""
    dirs = []
    if isinstance(directory, str) and os.path.isabs(directory) and '\0' not in directory:
        dirs = {os.path.normpath(directory), os.path.realpath(directory)}
    for p in (r or {}).get('exemptProjects') or []:
        roots = {f(x) for x in p.get('paths', []) for f in (os.path.normpath, os.path.realpath)}
        if any(_under(d, root) for d in dirs for root in roots):
            return p
        if isinstance(project_id, str) and project_id in p.get('projectIds', []):
            return p
        if isinstance(repo, str) and repo.lower() in {x.lower() for x in p.get('repos', [])}:
            return p
    return None


def exempt(r, directory=None, project_id=None, repo=None):
    """The name of the exempt project a start runs in, else None."""
    p = exempt_entry(r, directory=directory, project_id=project_id, repo=repo)
    return p['name'] if p else None


def entry_max_used_percent(entry, account):
    """The project-scoped hard-stop override for `account` from a validated exemptProjects entry, else None."""
    if not isinstance(entry, dict) or 'maxUsedPercent' not in entry:
        return None
    mp = entry['maxUsedPercent']
    if isinstance(mp, dict):
        v = mp.get(account)
        return v if valid_percent(v) else None
    return mp if valid_percent(mp) else None


def kinds_of(r):
    """The kinds that count (a config that did not validate is passed as None: the built-in kinds)."""
    return (r or {}).get('importantKinds', DEFAULT_KINDS)


def _is_antigravity(acct):
    return acct == 'antigravity' or acct.startswith('antigravity_')


def _is_codex(acct):
    return acct == 'codex' or acct.startswith('codex_')


def match_windows(r, acct, windows):
    """(matching window dicts, description of expected windows) for one account."""
    by_acct = r.get('windowsByAccount')
    if isinstance(by_acct, dict) and acct in by_acct:
        wanted = set(by_acct[acct])
    elif 'windows' in r:
        wanted = set(r['windows'])
    elif _is_antigravity(acct):
        wanted = set(ANTIGRAVITY_WINDOWS)
    elif _is_codex(acct):
        weekly = [w for w in windows if isinstance(w, dict) and w.get('kind') == 'weekly']
        if weekly:
            return weekly, 'weekly'
        wanted = set(CODEX_FALLBACK_WINDOWS)
        return [w for w in windows if isinstance(w, dict) and isinstance(w.get('id'), str) and w['id'] in wanted], 'weekly'
    else:
        wanted = set(DEFAULT_WINDOWS)
    matched = [w for w in windows if isinstance(w, dict) and isinstance(w.get('id'), str) and w['id'] in wanted]
    return matched, '/'.join(sorted(wanted))


_match_windows = match_windows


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
    matched, expected = _match_windows(r, acct, windows)
    worst = None
    reset_at = []                     # when each window is known to have restarted at 0%, or None
    for w in matched:
        wid = w.get('id') if isinstance(w.get('id'), str) else 'window'
        used = w.get('usedPercent')
        if not _number(used) or used < 0:
            return True, None, f'corrupt usage reading (window {wid})'
        resets = w.get('resetsAt')
        known = None
        if resets is not None:
            try:
                if _time(resets) <= now:
                    used = 0          # the window reset since this reading: a new week
                    known = _time(resets)
            except Exception:  # noqa: BLE001
                return True, None, f'corrupt usage reading (window {wid} resetsAt)'
        reset_at.append(known)
        if worst is None or used > worst:
            worst = used
    if not matched:
        return True, None, f'usage reading has no {expected} window'
    if worst >= line:
        return True, 100 - worst, None
    try:
        checked = _time(lim.get('checkedAt'))
    except Exception:  # noqa: BLE001
        return True, None, 'usage reading has no checkedAt'
    # A reset window was 0% at its resetsAt, so it is known from then; any other from checkedAt.
    age = (now - min(max(checked, k) if k else checked for k in reset_at)).total_seconds() / 60
    max_age = cfg.get('maxAgeMinutes', DEFAULT_MAX_AGE_MINUTES)
    if not _number(max_age):
        max_age = DEFAULT_MAX_AGE_MINUTES
    if age < -FUTURE_SKEW_S / 60:
        return True, None, 'usage reading is ahead of the clock'
    margin = r.get('staleMarginPoints', DEFAULT_STALE_MARGIN)
    stale_max = r.get('staleMaxMinutes', DEFAULT_STALE_MAX_MINUTES)
    if age > max_age and worst > line - margin:
        return True, None, (f'usage reading is {age:.0f} min old (limit {_fmt(max_age)}) and was within '
                            f'{_fmt(margin)} points of the line')
    if age > max(max_age, stale_max):
        return True, None, f'usage reading is {age:.0f} min old (limit {_fmt(max(max_age, stale_max))})'
    return False, 100 - worst, None


def state(cfg, now, accounts=None):
    """None when no reserve line applies (none set up, or none of `accounts` is listed). `accounts`: iterable of
    account names to check, or None to check every configured account. Else a dict: on (bool), account, left
    (percent left or None when unknown), why (why the usage is unknown, else None). Never raises: a fault counts as
    usage unknown."""
    try:
        r, bad = config(cfg)
        if bad:
            return {'on': True, 'account': 'usage-guard config', 'left': None, 'why': bad}
        lines = r.get('usedPercentByAccount', {})
        if not lines:
            return None
        if accounts is None:
            check_accts = sorted(lines)
        else:
            check_accts = sorted({a for a in accounts if a in lines})
            if not check_accts:
                return None
        first_off = None
        for acct in check_accts:
            on, left, why = _account_state(cfg, r, acct, lines[acct], now)
            if on:
                return {'on': True, 'account': acct, 'left': left, 'why': why}
            first_off = first_off or {'on': False, 'account': acct, 'left': left, 'why': None}
        return first_off
    except Exception as e:  # noqa: BLE001 - a fault here must neither block all work nor let all work through
        return {'on': True, 'account': 'usage reserve', 'left': None, 'why': f'internal error {type(e).__name__}'}


def declared(r, texts, read_only=None):
    """(kind, reason) of the first valid important marker in `texts`, or (None, why none counts). `read_only` is
    what shows a start cannot write (a read-only subagent type, plan mode), else None: read-only
    work counts by that shape alone, never by a marker."""
    if read_only:
        return READ_ONLY, read_only
    kinds = kinds_of(r)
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
                why = f'[important:{kind}] reason must show its evidence ({kinds[kind].get("about") or ev})'
                continue
            return kind, reason
    return None, why


def read_only_agent(r, agent_type):
    """The shape that shows a native Agent cannot write, else None."""
    ro = (r or {}).get('readOnlyAgentTypes', list(DEFAULT_READ_ONLY_AGENT_TYPES))
    return f'subagent type {agent_type}' if isinstance(agent_type, str) and agent_type in ro else None


def read_only_start(inp):
    """The shape that shows an MCP child start cannot write (plan mode: leaving it needs approval), else None.
    outsideInput is not such a shape: it limits only T3 host tools, the thread keeps Edit, Write and Bash."""
    if not isinstance(inp, dict):
        return None
    if inp.get('interactionMode') == 'plan':
        return 'interactionMode plan'
    return None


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
    mode = 'pace mode' if st.get('pace') else 'reserve mode'
    if st['left'] is None:
        return f'{mode}: {st["account"]} usage unknown ({st["why"]})'
    if st.get('pace'):
        return f'pace mode: {st["pace"]}'
    return f'reserve mode: {st["account"]} at {_fmt(st["left"])}% left'


def refusal(st, r, why_not=None, next_step=None):
    kinds = kinds_of(r)
    action = next_step or ('queue it until the account is back within its pace' if st.get('pace')
                           else 'queue it for after the weekly reset')
    return (f'{headline(st)}; only important work starts; {action}. '
            'Important work names itself with one line "[important:<kind>] <reason>" in its prompt; kinds: '
            + '; '.join(f'{k} ({v.get("about", "")})' for k, v in kinds.items())
            + '; read-only work counts by its shape (a read-only agent type or plan mode)'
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
    except (OSError, ValueError, TypeError):
        pass
