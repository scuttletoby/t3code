"""heartbeat.read: what one check reads (README.md, What it reads). It writes nothing and never signals a process.

  server_problem(home, timeout)   None when the home's T3 server answers on loopback, else why not
  heartbeat_file(path)            the supervisor's heartbeat file as judge.heartbeat_verdict takes it
  boot_id(), suspended_total(), awake_clock()   the clocks judge.read_counts and heartbeat_verdict take
"""
import datetime, errno, http.client, json, os, re, socket, stat, time, urllib.parse

PROBE_PATH = '/api/fork/activity'   # apps/server/src/fork/activityProbe.ts
PROBE_VERSION = 1
MAX_BYTES = 64 * 1024
BOOT_ID = '/proc/sys/kernel/random/boot_id'
LOOPBACK = re.compile(r'^(127\.\d+\.\d+\.\d+|::1|localhost)$', re.I)


def boot_id(path=BOOT_ID):
    with open(path, encoding='ascii') as f:
        return f.read().strip()


def suspended_total():
    """Seconds this boot has spent suspended: CLOCK_BOOTTIME counts them, CLOCK_MONOTONIC does not."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)


def awake_clock():
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def _read_small(path):
    """A regular file of at most MAX_BYTES, opened without following a link and without hanging on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, 'not a regular file')
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OSError(errno.EFBIG, f'larger than {MAX_BYTES} bytes')
    return data.decode('utf-8')


def _json_object(path):
    """(object, None) or (None, why)."""
    try:
        text = _read_small(path)
    except FileNotFoundError:
        return None, 'absent'
    except (OSError, UnicodeDecodeError) as ex:
        return None, f'{path} cannot be read ({getattr(ex, "strerror", None) or ex})'
    try:
        value = json.loads(text)
    except ValueError:
        return None, f'{path} is not JSON'
    return (value, None) if isinstance(value, dict) else (None, f'{path} is not a JSON object')


def is_alive(pid):
    try:
        os.kill(pid, 0)         # signal 0: only asks whether the process exists
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_count(value):
    return type(value) is int and value >= 0


def runtime_record(home):
    """((pid, port, host, recorded), None) of the server the home records, or (None, why). host is where to ask:
    the recorded origin's host when it is loopback, else 127.0.0.1; recorded is the origin's host as written."""
    path = os.path.join(home, 'userdata', 'server-runtime.json')
    value, why = _json_object(path)
    if value is None:
        return None, (f'no T3 server is running in {home} (no {path})' if why == 'absent' else why)
    pid, port, origin = value.get('pid'), value.get('port'), value.get('origin')
    if value.get('version') != 1 or not _is_count(pid) or not _is_count(port) or not 0 < port < 65536 \
            or not isinstance(origin, str):
        return None, f'{path} is not a runtime record this kit knows'
    try:
        recorded = urllib.parse.urlsplit(origin).hostname or ''
    except ValueError:
        recorded = ''
    return (pid, port, recorded if LOOPBACK.match(recorded) else '127.0.0.1', recorded), None


def _ask(host, port, timeout):
    """(status, body) or raises OSError / http.client.HTTPException. No proxy, no browser headers: the probe
    answers only a plain program on this machine."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request('GET', PROBE_PATH, headers={'Accept': 'application/json'})
        resp = conn.getresponse()
        return resp.status, resp.read(MAX_BYTES)
    finally:
        conn.close()


def _not_loopback(recorded):
    """A server that records a non-loopback origin may be bound to that address only (T3CODE_HOST), where this
    check never asks (README.md, Limits)."""
    if not recorded or LOOPBACK.match(recorded) or recorded in ('0.0.0.0', '::'):
        return ''
    return (f'; its origin is {recorded}, not loopback: a server bound only to that address (T3CODE_HOST) is never '
            'reached by this check, which asks on loopback only')


def server_problem(home, timeout, ask=_ask, alive=is_alive):
    """None when the home's server answers, else one line saying why not. Any HTTP answer from the recorded
    server's port counts as answering (the probe off, or a T3 too old to have it, still answers); the probe's own
    answer also says whether the server is stopping or cannot read its thread state, and that counts as trouble."""
    record, why = runtime_record(home)
    if record is None:
        return why
    pid, port, host, recorded = record
    if not alive(pid):
        return f'the T3 server {pid} recorded in {home} is not running'
    where = f'{host}:{port}'
    try:
        status, body = ask(host, port, timeout)
    except socket.timeout:
        return f'T3 (process {pid}) did not answer on {where} within {timeout} s' + _not_loopback(recorded)
    except (OSError, http.client.HTTPException) as ex:
        return f'T3 (process {pid}) did not answer on {where} ({getattr(ex, "strerror", None) or ex})' + \
            _not_loopback(recorded)
    if status != 200:
        return None
    try:
        answer = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(answer, dict) or answer.get('probeVersion') != PROBE_VERSION:
        return None
    if answer.get('pid') != pid:
        return f'process {answer.get("pid")} answered on {where}, but the home\'s T3 server is {pid}'
    if answer.get('state') == 'stopping':
        return f'T3 (process {pid}) is stopping'
    if answer.get('state') == 'running' and answer.get('activity') is None:
        return f'T3 (process {pid}) answers but says: {answer.get("reason") or "no thread state"}'
    return None


def _epoch(text):
    """ISO 8601 with a time zone (`Date.prototype.toISOString()`'s `Z` too) as epoch seconds, or None."""
    if not isinstance(text, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith('Z') else text)
    except ValueError:
        return None
    return None if when.tzinfo is None else when.timestamp()


def owner_alerts(path):
    """None when absent (a T3 from before the supervisor told anyone); {'bad': why}; or the owner events, a list of
    {'key', 'text'} (README.md, The owner's events)."""
    value, why = _json_object(path)
    if value is None:
        return None if why == 'absent' else {'bad': why}
    alerts = value.get('alerts')
    if value.get('version') != 1 or not isinstance(alerts, list) or not all(
            isinstance(alert, dict) and isinstance(alert.get('key'), str) and isinstance(alert.get('text'), str)
            for alert in alerts):
        return {'bad': f'{path} is not a list of owner events this kit knows (version 1, alerts with key and text)'}
    return [{'key': alert['key'], 'text': alert['text']} for alert in alerts]


def heartbeat_file(path):
    """None when absent; {'bad': why}; or {'writtenAt': epoch, 'intervalSeconds': n} (README.md, The heartbeat
    file)."""
    value, why = _json_object(path)
    if value is None:
        return None if why == 'absent' else {'bad': why}
    written, interval = _epoch(value.get('writtenAt')), value.get('intervalSeconds')
    if value.get('version') != 1 or written is None or type(interval) is not int or interval < 1:
        return {'bad': f'{path} is not a heartbeat this kit knows (version 1, writtenAt with a time zone, '
                       'intervalSeconds a whole number of at least 1)'}
    return {'writtenAt': written, 'intervalSeconds': interval}
