"""guard_override: shared, unforgeable one-time owner override helper for agent guards (issue #2382).

Guards that opt in (usage-guard, model-guard) call check_or_request() only when they would otherwise refuse a
start. An override can ONLY be created by a real owner click in the T3 UI ("Allow this once?" above the composer),
which records a short-lived, single-use entry in the running T3 server's process memory (bound to threadId, guard,
and exact tool-input sha256).

Why an agent cannot self-grant:
- Decisions written to disk (guard-approvals/decisions/, ledger/, config files) are NEVER trusted here.
- Prompt tags and environment variables never grant an override.
- Loopback POST /api/fork/guard-approvals/consume can only check and burn an existing in-memory approval; it can
  never create one.
- Only the loopback URL in root-owned machine.json (guard-override.serverUrl) is ever contacted. Without it there
  is no override at all: server-runtime.json and any other file the agent's own user can write could point the
  hook at a listener the agent started, which would answer "approved".
- Fail closed on every error: missing threadId, no serverUrl pin, unreachable server, expired/used/declined
  approval, or corrupt machine file all refuse.

Guards that protect against secrets, destructive deletes or public-repo leaks (DISALLOWED_GUARDS) are refused
here as defense in depth. Plain Python 3 standard library.
"""
import datetime
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

import machine_file

KIT = 'guard-override'
CONSUME_PATH = '/api/fork/guard-approvals/consume'
APPROVALS_ENV = 'T3CODE_GUARD_APPROVALS_DIR'
THREAD_ENV = 'T3CODE_THREAD_ID'
HOME_ENV = 'T3CODE_HOME'
DEFAULT_LOG = '~/.local/state/guard-overrides/uses.jsonl'
OVERRIDE_LIFE = 15 * 60.0       # 15 minutes (matches server OVERRIDE_VALID_MS)
REFUSED_LIFE = 24 * 3600.0      # a kept refusal can be asked about this long
MAX_SCAN = 2000                 # newest request files scanned for dedupe
MAX_STORED = 64_000             # longest canonical payload stored in a request file
HTTP_TIMEOUT = 3.0
APPROVAL_ID = re.compile(r'^[a-z0-9]{16}\Z')
GUARD_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}\Z')
# A refusal is no card for the owner (issue #3377): only the agent knows whether its work can go on without this.
HOW_TO_ASK = (' The owner was not asked. Take another way. Only if the work cannot go on without exactly this start, call '
              '`needs_you_step` with `step` (a title), `request` {rid}, `blocks`, `why`, `until` and `tried` (the other '
              'ways); if that tool has no `request`, leave it and `tried` out.')
WAITS = (' Request {rid} for this same start already waits for the owner in T3. Do not retry, wait or poll; on a yes T3 '
         'wakes this thread, and the same call then passes once. If you no longer need it, take it back: '
         't3_pending_request respond with `requestId` and `withdraw`.')
# Defense in depth: guards protecting secrets, destructive deletes or public-repo leaks never use this helper.
DISALLOWED_GUARDS = frozenset({'leak-guard', 'rule-guard', 'actions-disable-guard'})


def canonical_payload(tool_name, tool_input):
    """Deterministic UTF-8 JSON string of (tool_name, tool_input), hashed on both hook and server."""
    return json.dumps({'tool': str(tool_name or ''), 'input': tool_input},
                      sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def input_sha256(canonical):
    """Lowercase hex SHA-256 of canonical UTF-8 payload (matches server overrideSha)."""
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def task_title(tool_name, tool_input):
    """Short single-line task title for the UI confirmation banner."""
    raw = ''
    if isinstance(tool_input, dict):
        for key in ('title', 'description', 'task', 'prompt', 'name'):
            v = tool_input.get(key)
            if isinstance(v, str) and v.strip():
                raw = v.strip().splitlines()[0].strip()
                break
        if not raw and isinstance(tool_input.get('threads'), list):
            for t in tool_input['threads']:
                if isinstance(t, dict):
                    for key in ('title', 'task', 'prompt'):
                        v = t.get(key)
                        if isinstance(v, str) and v.strip():
                            raw = v.strip().splitlines()[0].strip()
                            break
                if raw:
                    break
    if not raw:
        raw = str(tool_name or 'start')
    cleaned = re.sub(r'[\x00-\x1f\x7f]+', ' ', raw).strip()
    cleaned = re.sub(r'\s+', ' ', cleaned)
    return (cleaned[:157] + '...') if len(cleaned) > 160 else (cleaned or 'start')


def _is_loopback_host(host):
    if not isinstance(host, str) or not host:
        return False
    h = host.strip().lower()
    if h == 'localhost':
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _validate_loopback_url(url):
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme != 'http' or not parsed.hostname or not _is_loopback_host(parsed.hostname):
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None or not (1 <= port <= 65535):
        return None
    if parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        return None
    host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
    return f'http://{host}:{port}'


def _machine_settings(machine_path=None, owner_uid=0):
    """(section dict or None, problem string or None) from root-owned machine.json.
    A missing machine file or missing section is (None, None); any other error fails closed."""
    try:
        mf = machine_file.read_file(machine_path, owner_uid=owner_uid, optional=True)
        sec = mf.section(KIT, optional=True)
        if sec is None:
            return None, None
        def _url_ok(v):
            return None if _validate_loopback_url(v) is not None else 'must be a loopback http://host:port URL'
        def _log_ok(v):
            return None if (v.strip() and '\0' not in v) else 'must be a non-empty path without NUL'
        cfg = machine_file.fields(sec, {
            'serverUrl': (str, None, _url_ok),
            'log': (str, None, _log_ok),
        }, f'{mf.path}: {KIT}')
        return cfg, None
    except machine_file.MachineFileError as e:
        return None, str(e)


def approvals_dir(env):
    """T3's guard-approvals folder (from T3CODE_GUARD_APPROVALS_DIR or $T3CODE_HOME/userdata/guard-approvals)."""
    d = env.get(APPROVALS_ENV) or ''
    if os.path.isabs(d) and '\0' not in d and os.path.isdir(d):
        return d
    home = env.get(HOME_ENV) or ''
    if os.path.isabs(home) and '\0' not in home:
        cand = os.path.join(home, 'userdata', 'guard-approvals')
        if os.path.isdir(cand):
            return cand
    return None


def _read_small(path, limit=200_000):
    """Read a regular file without following symlinks or blocking on FIFOs."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        data = os.read(fd, limit + 1)
        return data if len(data) <= limit else None
    except OSError:
        return None
    finally:
        os.close(fd)


def resolve_server_url(machine_path=None, owner_uid=0, server_url_override=None):
    """(loopback URL or None, log path, error or None). Only root-owned machine.json's serverUrl is trusted: with
    none set there is no URL (no override), and a broken machine file fails closed."""
    if server_url_override is not None:
        valid = _validate_loopback_url(server_url_override)
        return (valid, DEFAULT_LOG, None if valid else 'server_url_override must be loopback')
    cfg, err = _machine_settings(machine_path=machine_path, owner_uid=owner_uid)
    if err is not None:
        return None, DEFAULT_LOG, err
    log_path = (cfg or {}).get('log') or DEFAULT_LOG
    if cfg and cfg.get('serverUrl'):
        return _validate_loopback_url(cfg['serverUrl']), log_path, None
    return None, log_path, None


def pin_problem(machine_path=None, owner_uid=0):
    """What keeps owner overrides off on this machine (for the installers to say), or None when they can work."""
    cfg, err = _machine_settings(machine_path=machine_path, owner_uid=owner_uid)
    if err is not None:
        return f'owner overrides are off: {err}'
    if not (cfg or {}).get('serverUrl'):
        return (f'owner overrides ("Allow this once?") are off: the machine file sets no {KIT}.serverUrl, the '
                'loopback URL of the T3 server (machine.example.json)')
    return None


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def _iso_ms(ms):
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and math.isfinite(ms):
        return _iso(ms / 1000.0)
    return None


def _when(value):
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            v = float(value)
            if not math.isfinite(v):
                return None
            return v / 1000.0 if v > 1e11 else v
        if isinstance(value, str):
            t = datetime.datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
            if t.tzinfo is None:
                t = t.replace(tzinfo=datetime.timezone.utc)
            return t.timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _http_consume(url, payload, timeout=HTTP_TIMEOUT):
    """POST loopback /api/fork/guard-approvals/consume. Returns decoded dict or None on any failure."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url + CONSUME_PATH,
        method='POST',
        data=json.dumps(payload).encode('utf-8'),
        headers={'content-type': 'application/json'},
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            raw = resp.read(65_536)
            data = json.loads(raw.decode('utf-8'))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError, UnicodeDecodeError, urllib.error.URLError, http.client.HTTPException):
        return None


def _log_use(log_path, record):
    """Best-effort JSONL audit log of every override use (guard, task, thread, start/approved, end/used)."""
    try:
        path = os.path.expanduser(log_path or DEFAULT_LOG)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        line = json.dumps(record, sort_keys=True) + '\n'
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode('utf-8'))
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        pass


def _pending_requests(folder):
    found = []
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                if e.name.endswith('.json') and APPROVAL_ID.match(e.name[:-5]):
                    try:
                        found.append((e.stat(follow_symlinks=False).st_mtime, e.name))
                    except OSError:
                        pass
    except OSError:
        return []
    out = []
    for _, name in sorted(found)[-MAX_SCAN:]:
        raw = _read_small(os.path.join(folder, name), 200_000)
        if not raw:
            continue
        try:
            rec = json.loads(raw.decode('utf-8'))
        except Exception:   # noqa: BLE001
            continue
        if isinstance(rec, dict) and rec.get('version') == 1 and rec.get('id') == name[:-5]:
            out.append(rec)
    return out


def _same_start(folder, guard, thread_id, sha, now, life):
    """This thread's own record in `folder` of exactly this start, at most `life` seconds old, or None."""
    for r in _pending_requests(folder):
        created = _when(r.get('createdAt'))
        if (r.get('kind') == 'override' and r.get('threadId') == thread_id and r.get('guard') == guard
                and r.get('commandSha256') == sha and created is not None and now - created <= life):
            return r
    return None


def _drop_old(folder, now):
    """Removes refusals nobody asked the owner about within a day (T3 does so too, an older one does not)."""
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                try:
                    if now - e.stat(follow_symlinks=False).st_mtime > REFUSED_LIFE:
                        os.unlink(e.path)
                except OSError:
                    pass
    except OSError:
        pass


def _keep_refusal(folder, guard, thread_id, title, tool_name, canonical, sha, cwd, reason, now):
    """Keep the refused start where no card comes from (issue #3377), so its agent can ask the owner for it.
    Returns (status, note_text, request_id)."""
    asked = _same_start(os.path.join(folder, 'requests'), guard, thread_id, sha, now, OVERRIDE_LIFE)
    if asked is not None and isinstance(asked.get('ask'), dict):
        return 'pending', WAITS.format(rid=asked['id']), asked['id']
    refused_dir = os.path.join(folder, 'refused')
    os.makedirs(refused_dir, mode=0o700, exist_ok=True)
    # One an older kit put in requests/ by itself is asked about by the same id.
    known = asked or _same_start(refused_dir, guard, thread_id, sha, now, REFUSED_LIFE)
    if known is not None:
        return 'refused', HOW_TO_ASK.format(rid=known['id']), known['id']
    rid = secrets.token_hex(8)
    req = {
        'version': 1,
        'id': rid,
        'guard': guard,
        'kind': 'override',
        'title': title,
        'toolName': str(tool_name),
        'threadId': thread_id,
        'command': canonical,
        'commandSha256': sha,
        'cwd': cwd,
        'reason': re.sub(r'\s+', ' ', str(reason or '')).strip()[:300],
        'createdAt': _iso(now),
    }
    _drop_old(refused_dir, now)
    tmp = os.path.join(refused_dir, f'.{rid}.tmp')
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
        json.dump(req, f)
    os.replace(tmp, os.path.join(refused_dir, f'{rid}.json'))
    return 'refused', HOW_TO_ASK.format(rid=rid), rid


def works(inp, clean=lambda text: text):
    """What each start of a call is to do: its text, `clean`ed of a guard's own marker lines, white space folded. The
    route, model and title do not count. Empty when a start has no text, so it never matches."""
    starts = inp.get('threads') if isinstance(inp, dict) else None
    out = set()
    for start in starts if isinstance(starts, list) and starts else [inp]:
        texts = [start.get(k) for k in ('prompt', 'task', 'message')] if isinstance(start, dict) else []
        text = ' '.join(clean(next((t for t in texts if isinstance(t, str) and t.strip()), '')).split())
        if not text:
            return set()
        out.add(text)
    return out


def withdraw_same_work(guard, inp, clean=lambda text: text, env=None):
    """Take back this thread's open requests of `guard` whose every start is one of this call's. Runs after the
    decision and never changes it: on a fault the card stays until it expires."""
    try:
        now = works(inp, clean)
        withdraw_requests(guard, lambda asked: set() < works(asked, clean) <= now, env)
    except Exception:  # noqa: BLE001 - only the card is at stake here
        pass


def withdraw_requests(guard, same_work, env=None):
    """Remove this thread's own open requests of `guard` whose tool input `same_work(tool_input)` says is no longer
    waiting for the owner (issue #3070), so their cards leave the screen. It can only take a question away: approvals
    live in the server's memory, never in these files. A request that cannot be read stays until it expires."""
    env = os.environ if env is None else env
    thread_id = (env.get(THREAD_ENV) or '').strip()
    folder = approvals_dir(env)
    if not thread_id or not folder:
        return
    req_dir = os.path.join(folder, 'requests')
    for r in _pending_requests(req_dir):
        if r.get('kind') != 'override' or r.get('guard') != guard or r.get('threadId') != thread_id:
            continue
        try:
            if same_work(json.loads(r['command'])['input']):
                os.unlink(os.path.join(req_dir, f'{r["id"]}.json'))
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue


def check_or_request(guard, tool_name, tool_input, reason, ev=None, env=None, *,
                     machine_path=None, owner_uid=0, server_url_override=None, log_path=None, now=None):
    """Check T3 server for a UI-approved one-time override; if absent, keep the refusal so the agent can ask for it.

    Returns (status, note_or_None, info_or_None):
      - ('pass', None, {'id', 'guard', 'title', 'approvedAt', 'expiresAt'}) -> let this single call pass
      - ('declined', note, id_or_None) -> owner explicitly declined; do not file a new request
      - ('refused', note, request_id) -> no approval; the note says how the agent asks the owner for it
      - ('pending', note, request_id) -> the agent asked before, and the owner has not answered
      - ('unavailable', None, None) -> outside T3, server unreachable, or fail-closed error (no override)
    """
    if not isinstance(guard, str) or not GUARD_NAME.match(guard) or guard in DISALLOWED_GUARDS:
        return 'unavailable', None, None
    env = os.environ if env is None else env
    ev = ev if isinstance(ev, dict) else {}
    thread_id = (env.get(THREAD_ENV) or '').strip()
    folder = approvals_dir(env)
    if not thread_id or not folder:
        return 'unavailable', None, None
    cwd = ev.get('cwd') if isinstance(ev.get('cwd'), str) and os.path.isabs(ev.get('cwd')) else os.getcwd()
    if not os.path.isabs(cwd) or any(ord(c) < 32 for c in cwd):
        return 'unavailable', None, None
    try:
        canonical = canonical_payload(tool_name, tool_input)
    except (TypeError, ValueError):
        return 'unavailable', None, None
    if not canonical or len(canonical) > MAX_STORED or '\0' in canonical:
        return 'unavailable', None, None
    sha = input_sha256(canonical)
    url, cfg_log, err = resolve_server_url(machine_path=machine_path, owner_uid=owner_uid,
                                           server_url_override=server_url_override)
    if err is not None or not url:
        return 'unavailable', None, None
    now_ts = time.time() if now is None else float(now)
    tool_use_id = ev.get('tool_use_id') if isinstance(ev.get('tool_use_id'), str) else None
    body = {'guard': guard, 'threadId': thread_id, 'inputSha256': sha}
    if tool_use_id:
        body['toolUseId'] = tool_use_id
    ans = _http_consume(url, body)
    if not isinstance(ans, dict):
        return 'unavailable', None, None
    if ans.get('approved') is True:
        oid = ans.get('id')
        aguard = ans.get('guard')
        atitle = ans.get('title')
        approved_at = ans.get('approvedAt')
        expires_at = ans.get('expiresAt')
        if (isinstance(oid, str) and APPROVAL_ID.match(oid) and aguard == guard
                and isinstance(atitle, str) and isinstance(approved_at, (int, float))
                and isinstance(expires_at, (int, float))):
            _log_use(log_path or cfg_log, {
                'at': _iso(now_ts),
                'event': 'used',
                'id': oid,
                'guard': guard,
                'threadId': thread_id,
                'title': atitle,
                'toolName': str(tool_name or ''),
                'toolUseId': tool_use_id,
                'approvedAt': _iso_ms(approved_at),
                'expiresAt': _iso_ms(expires_at),
                'cwd': cwd,
            })
            return 'pass', None, {
                'id': oid,
                'guard': guard,
                'title': atitle,
                'approvedAt': approved_at,
                'expiresAt': expires_at,
            }
        # Malformed approval answer: fail closed.
        return 'unavailable', None, None
    why = ans.get('reason')
    if why == 'declined':
        rid = ans.get('id') if isinstance(ans.get('id'), str) else None
        note = (f' The owner declined this exact start (request {rid}), so no new request was filed. '
                'Do not retry or route around this guard.' if rid else
                ' The owner declined this exact start, so no new request was filed. Do not retry.')
        return 'declined', note, rid
    if why not in ('none', 'expired', 'used'):
        return 'unavailable', None, None
    title = task_title(tool_name, tool_input)
    try:
        return _keep_refusal(folder, guard, thread_id, title, str(tool_name or ''), canonical, sha, cwd, reason, now_ts)
    except OSError:
        return 'unavailable', None, None
