"""Relay Codex T3 usage checks over an outbound SSH connection.

  t3_codex_usage_relay.py serve PEER [--config FILE] [--state-dir DIR]
      Receiving end (pinned in authorized_keys): holds one private Unix socket for PEER, forwards
      each JSON request line from the socket to stdout, and returns the peer's validated JSON answer.

  t3_codex_usage_relay.py ask PEER [--config FILE] [--state-dir DIR]
      Caller end (configured in remoteCodexUsage): sends one JSON request from stdin over PEER's
      private socket and writes the peer's validated JSON answer line to stdout.

  t3_codex_usage_relay.py connect --config FILE [--once]
      Outbound machine end: starts the configured SSH command, runs the local t3_codex_usage.py for
      each incoming request, and sends the reader's validated JSON object back. `readings` are always
      those of the configured allowedInstances. A name outside that list changes only the hold.

Only valid JSON objects within MAX_MESSAGE_BYTES (32 KiB) cross. No other field of an allowed
instance's answer is stripped or added, so new fields from t3_codex_usage.py arrive untouched.
"""
import argparse
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time

if os.name == 'nt':
    import msvcrt
    fcntl = None
else:
    import fcntl
    msvcrt = None

MAX_MESSAGE_BYTES = 32768
MAX_CONFIG_BYTES = 65536
ASK_TIMEOUT_S = 4.0
SERVE_TIMEOUT_S = 3.0
READER_TIMEOUT_S = 2.0
PIPE_WRITE_CHUNK = 4096
SSH_KEEPALIVE = (('ServerAliveInterval', 15), ('ServerAliveCountMax', 3))
UNLISTED_HOLD = 'Unconfigured Codex instance'   # t3_codex_usage.py on the asking machine knows these words
DEFAULT_BRIDGE_CONFIG = Path('~/.config/usage-relay/bridge.json')
DEFAULT_STATE_DIR = Path('~/.local/state/usage-reader')

PEER_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
INSTANCE_ID_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,63}\Z')

BRIDGE_CONFIG_KEYS = frozenset({'peers', 'stateDir', 'askTimeoutSeconds', 'serveTimeoutSeconds'})
CLIENT_CONFIG_KEYS = frozenset({
    'sshCommand', 'allowedInstances', 't3Home', 'reader', 'python',
    'readerUser', 'readerGroup', 'readerExtraGroups', 'readerTimeoutSeconds',
    'lockFile', 'reconnectSeconds',
})


class ConfigError(ValueError):
    """Invalid or missing relay configuration (exit 2)."""


class RelayError(RuntimeError):
    """Transient transport, locking, or peer failure (exit 1)."""


def valid_peer_name(value):
    return isinstance(value, str) and PEER_NAME_RE.fullmatch(value) is not None


def valid_instance_id(value):
    return isinstance(value, str) and INSTANCE_ID_RE.fullmatch(value) is not None


def _finite_number(value):
    return type(value) is int or (isinstance(value, float) and math.isfinite(value))


def _no_constant(name):
    raise ValueError(f'{name} is not valid JSON')


def _no_duplicate_keys(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f'duplicate JSON key {key!r}')
        out[key] = val
    return out


def parse_json_object(raw, max_bytes=MAX_MESSAGE_BYTES):
    """Decode and validate one UTF-8 JSON object within max_bytes, rejecting NaN/Infinity."""
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError('message must be bytes')
    if not raw or len(raw) > max_bytes:
        raise ValueError('message is empty or exceeds size limit')
    try:
        text = bytes(raw).decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('message is not valid UTF-8') from exc
    try:
        value = json.loads(text, parse_constant=_no_constant)
    except ValueError as exc:
        raise ValueError(f'message is not valid JSON: {exc}') from exc
    if not isinstance(value, dict):
        raise ValueError('message must be a JSON object')
    return value


def encode_json_line(value, max_bytes=MAX_MESSAGE_BYTES):
    """Serialize one JSON object as a single newline-terminated UTF-8 line within max_bytes."""
    if not isinstance(value, dict):
        raise ValueError('message must be a JSON object')
    try:
        encoded = json.dumps(value, separators=(',', ':'), allow_nan=False).encode('utf-8') + b'\n'
    except (TypeError, ValueError) as exc:
        raise ValueError(f'cannot encode JSON message: {exc}') from exc
    if len(encoded) > max_bytes:
        raise ValueError('encoded message exceeds size limit')
    return encoded


def _load_json_config(path):
    cfg_path = Path(path).expanduser()
    try:
        with cfg_path.open('rb') as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f'cannot read config {cfg_path}: {exc}') from exc
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f'config {cfg_path} exceeds {MAX_CONFIG_BYTES} bytes')
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ConfigError(f'invalid JSON config {cfg_path}: {exc}') from exc
    if not isinstance(data, dict):
        raise ConfigError(f'config {cfg_path} must be a JSON object')
    return cfg_path, data


def _check_positive_timeout(data, key, default, low, high, cfg_path):
    if key not in data or data[key] is None:
        return default
    val = data[key]
    if not _finite_number(val) or not low <= val <= high:
        raise ConfigError(f'{cfg_path}: {key} must be a number between {low} and {high}')
    return float(val)


def load_bridge_config(path, state_dir_override=None):
    cfg_path, data = _load_json_config(path)
    unknown = sorted(set(data) - BRIDGE_CONFIG_KEYS)
    if unknown:
        raise ConfigError(f'{cfg_path}: unknown config key(s): {", ".join(unknown)}')
    peers = data.get('peers')
    if not isinstance(peers, list) or not peers or not all(valid_peer_name(p) for p in peers):
        raise ConfigError(f'{cfg_path}: peers must be a non-empty list of valid peer names')
    state_dir = state_dir_override
    if state_dir is None:
        raw_dir = data.get('stateDir')
        if raw_dir is None:
            state_dir = DEFAULT_STATE_DIR
        elif isinstance(raw_dir, str) and raw_dir:
            state_dir = Path(raw_dir)
        else:
            raise ConfigError(f'{cfg_path}: stateDir must be a non-empty string')
    return {
        'peers': frozenset(peers),
        'stateDir': Path(state_dir).expanduser(),
        'askTimeoutSeconds': _check_positive_timeout(data, 'askTimeoutSeconds', ASK_TIMEOUT_S, 0.1, 30.0, cfg_path),
        'serveTimeoutSeconds': _check_positive_timeout(
            data, 'serveTimeoutSeconds', SERVE_TIMEOUT_S, 0.1, 30.0, cfg_path),
    }


def _default_python():
    exe = sys.executable
    if os.name == 'nt':
        exe_path = Path(exe)
        if exe_path.name.lower() == 'pythonw.exe':
            console = exe_path.with_name('python.exe')
            if console.is_file():
                return str(console)
    return exe


def _with_keepalive(command):
    """`command` with ssh's own check for a dead link, unless it sets one. Without it ssh waits forever on a link that
    died without a word (sleep, a dropped network, a host without power), and `connect` never opens a new one."""
    if PureWindowsPath(command[0]).name.lower() not in ('ssh', 'ssh.exe'):   # splits at / and at \\
        return list(command)
    given = ' '.join(command).lower()
    options = [arg for name, value in SSH_KEEPALIVE if name.lower() not in given for arg in ('-o', f'{name}={value}')]
    return [command[0], *options, *command[1:]]


def load_client_config(path):
    cfg_path, data = _load_json_config(path)
    unknown = sorted(set(data) - CLIENT_CONFIG_KEYS)
    if unknown:
        raise ConfigError(f'{cfg_path}: unknown config key(s): {", ".join(unknown)}')
    ssh_cmd = data.get('sshCommand')
    if not isinstance(ssh_cmd, list) or not ssh_cmd or not all(isinstance(a, str) and a for a in ssh_cmd):
        raise ConfigError(f'{cfg_path}: sshCommand must be a non-empty list of non-empty strings')
    allowed = data.get('allowedInstances')
    if not isinstance(allowed, list) or not allowed or not all(valid_instance_id(i) for i in allowed):
        raise ConfigError(f'{cfg_path}: allowedInstances must be a non-empty list of valid Codex instance IDs')

    def _opt_str(key, default):
        if key not in data or data[key] is None:
            return default
        val = data[key]
        if not isinstance(val, str) or not val:
            raise ConfigError(f'{cfg_path}: {key} must be a non-empty string')
        return val

    reader_user = _opt_str('readerUser', None)
    reader_group = _opt_str('readerGroup', None)
    extra_groups = data.get('readerExtraGroups')
    if extra_groups is not None:
        if not isinstance(extra_groups, list) or not all(isinstance(g, str) and g for g in extra_groups):
            raise ConfigError(f'{cfg_path}: readerExtraGroups must be a list of non-empty strings')
    if os.name == 'nt' and (reader_user is not None or reader_group is not None or extra_groups is not None):
        raise ConfigError(f'{cfg_path}: readerUser/readerGroup/readerExtraGroups are POSIX-only')

    t3_home = Path(_opt_str('t3Home', '~/.t3')).expanduser()
    default_reader = str(Path(__file__).resolve().with_name('t3_codex_usage.py'))
    reader = Path(_opt_str('reader', default_reader)).expanduser()
    python = _opt_str('python', _default_python())
    lock_file = Path(_opt_str('lockFile', str(cfg_path.resolve().parent / 'reader.lock'))).expanduser()
    reader_timeout = _check_positive_timeout(data, 'readerTimeoutSeconds', READER_TIMEOUT_S, 0.1, 10.0, cfg_path)
    reconnect = _check_positive_timeout(data, 'reconnectSeconds', 0.0, 0.0, 3600.0, cfg_path)

    return {
        'sshCommand': _with_keepalive(ssh_cmd),
        'allowedInstances': frozenset(allowed),
        't3Home': str(t3_home),
        'reader': str(reader),
        'python': python,
        'readerUser': reader_user,
        'readerGroup': reader_group,
        'readerExtraGroups': [] if extra_groups is None else list(extra_groups),
        'readerTimeoutSeconds': reader_timeout,
        'lockFile': lock_file,
        'reconnectSeconds': reconnect,
    }


def _install_stop_signals():
    def _stop(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)
    if hasattr(signal, 'SIGHUP'):
        signal.signal(signal.SIGHUP, _stop)


class FdLineReader:
    """Line-delimited reader over a POSIX file descriptor with a strict wall-clock deadline."""

    def __init__(self, fd):
        self._fd = fd
        self._buf = bytearray()
        self._eof = False

    def has_buffered(self):
        return bool(self._buf)

    def read_line(self, max_bytes=MAX_MESSAGE_BYTES, timeout=SERVE_TIMEOUT_S):
        deadline = time.monotonic() + timeout
        while True:
            nl = self._buf.find(b'\n')
            if nl != -1:
                if nl + 1 > max_bytes:
                    raise ValueError('message exceeds size limit')
                line = bytes(self._buf[:nl + 1])
                del self._buf[:nl + 1]
                return line
            if len(self._buf) > max_bytes:
                raise ValueError('message exceeds size limit')
            if self._eof:
                if self._buf:
                    raise ValueError('incomplete message before EOF')
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('timed out waiting for message')
            ready, _, _ = select.select([self._fd], [], [], remaining)
            if not ready:
                raise TimeoutError('timed out waiting for message')
            chunk = os.read(self._fd, max_bytes + 1 - len(self._buf))
            if not chunk:
                self._eof = True
                continue
            self._buf.extend(chunk)


def _write_all_fd(fd, data, timeout):
    deadline = time.monotonic() + timeout
    view = memoryview(data)
    while view:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('timed out writing message')
        _, writable, _ = select.select([], [fd], [], remaining)
        if not writable:
            raise TimeoutError('timed out writing message')
        written = os.write(fd, view[:PIPE_WRITE_CHUNK])
        if written <= 0:
            raise OSError('short write')
        view = view[written:]


def _write_all_sock(sock, data, timeout):
    deadline = time.monotonic() + timeout
    view = memoryview(data)
    while view:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('timed out writing socket')
        sock.settimeout(remaining)
        written = sock.send(view)
        if written <= 0:
            raise OSError('socket closed during write')
        view = view[written:]


def _require_posix(mode):
    if os.name == 'nt' or not hasattr(socket, 'AF_UNIX') or fcntl is None:
        raise ConfigError(f'{mode} requires POSIX Unix sockets and file locking')


def _check_allowed_peer(peer, cfg):
    if not valid_peer_name(peer) or peer not in cfg['peers']:
        raise ConfigError(f'peer {peer!r} is not allowed by config')


def _ensure_private_state_dir(base):
    os.umask(0o077)
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(base)
    if not stat.S_ISDIR(st.st_mode):
        raise RelayError(f'state directory {base} is not a real directory')
    if st.st_uid != os.geteuid():
        raise RelayError(f'state directory {base} is not owned by the current user')
    if st.st_mode & 0o077:
        os.chmod(base, 0o700)


def _check_private_socket(base, sock_path):
    try:
        dir_st = os.lstat(base)
    except OSError as exc:
        raise RelayError(f'peer socket directory {base} is unavailable: {exc}') from exc
    if not stat.S_ISDIR(dir_st.st_mode) or dir_st.st_uid != os.geteuid() or (dir_st.st_mode & 0o077):
        raise RelayError(f'peer socket directory {base} is not private to the current user')
    try:
        sock_st = os.lstat(sock_path)
    except OSError as exc:
        raise RelayError(f'no relay peer connected at {sock_path}') from exc
    if not stat.S_ISSOCK(sock_st.st_mode) or sock_st.st_uid != os.geteuid() or (sock_st.st_mode & 0o077):
        raise RelayError(f'relay socket {sock_path} is not a private socket')


def _open_posix_lock(lock_path):
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        raise RelayError(f'cannot open lock {lock_path}: {exc}') from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RelayError(f'lock path {lock_path} is not a regular file')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise
    except BaseException:
        os.close(fd)
        raise
    return fd


def serve(peer, cfg, stdin_fd=None, stdout_fd=None):
    """Run the receiving Unix-socket server for one configured peer."""
    _require_posix('serve')
    _check_allowed_peer(peer, cfg)
    _install_stop_signals()

    base = cfg['stateDir']
    _ensure_private_state_dir(base)
    lock_path = base / f'{peer}.lock'
    sock_path = base / f'{peer}.sock'
    timeout = cfg['serveTimeoutSeconds']
    in_fd = sys.stdin.fileno() if stdin_fd is None else stdin_fd
    out_fd = sys.stdout.fileno() if stdout_fd is None else stdout_fd

    try:
        lock_fd = _open_posix_lock(lock_path)
    except BlockingIOError as exc:
        raise RelayError(f'usage relay server for {peer!r} is already running') from exc

    bound = False
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            existing = os.lstat(sock_path)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if not stat.S_ISSOCK(existing.st_mode):
                raise RelayError(f'{sock_path} exists and is not a socket')
            os.unlink(sock_path)

        listener.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        bound = True
        listener.listen(10)

        peer_reader = FdLineReader(in_fd)
        while True:
            if peer_reader.has_buffered():
                break
            ready, _, _ = select.select([listener, in_fd], [], [])
            if in_fd in ready:
                break
            try:
                client, _ = listener.accept()
            except OSError:
                continue
            with client:
                try:
                    raw_req = FdLineReader(client.fileno()).read_line(MAX_MESSAGE_BYTES, timeout)
                    if raw_req is None:
                        continue
                    req_line = encode_json_line(parse_json_object(raw_req, MAX_MESSAGE_BYTES), MAX_MESSAGE_BYTES)
                except (OSError, TimeoutError, ValueError):
                    continue

                try:
                    _write_all_fd(out_fd, req_line, timeout)
                    raw_ans = peer_reader.read_line(MAX_MESSAGE_BYTES, timeout)
                    if raw_ans is None:
                        break
                    ans_line = encode_json_line(parse_json_object(raw_ans, MAX_MESSAGE_BYTES), MAX_MESSAGE_BYTES)
                except (OSError, TimeoutError, ValueError):
                    break

                try:
                    _write_all_sock(client, ans_line, timeout)
                except (OSError, TimeoutError):
                    pass
    finally:
        listener.close()
        if bound:
            try:
                os.unlink(sock_path)
            except FileNotFoundError:
                pass
        os.close(lock_fd)
    return 0


def ask(peer, cfg, stdin_stream=None, stdout_stream=None):
    """Send one JSON request from stdin to PEER's private socket and write the validated answer."""
    _require_posix('ask')
    _check_allowed_peer(peer, cfg)

    in_stream = sys.stdin.buffer if stdin_stream is None else stdin_stream
    out_stream = sys.stdout.buffer if stdout_stream is None else stdout_stream
    raw_req = in_stream.read(MAX_MESSAGE_BYTES + 1)
    try:
        req_line = encode_json_line(parse_json_object(raw_req, MAX_MESSAGE_BYTES), MAX_MESSAGE_BYTES)
    except ValueError as exc:
        raise RelayError(f'invalid usage request: {exc}') from exc

    base = cfg['stateDir']
    sock_path = base / f'{peer}.sock'
    _check_private_socket(base, sock_path)

    deadline = time.monotonic() + cfg['askTimeoutSeconds']
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('timed out before connect')
            client.settimeout(remaining)
            client.connect(str(sock_path))
            _write_all_sock(client, req_line, max(0.0, deadline - time.monotonic()))
            raw_ans = FdLineReader(client.fileno()).read_line(
                MAX_MESSAGE_BYTES, max(0.0, deadline - time.monotonic()))
            if raw_ans is None:
                raise RelayError(f'relay peer {peer!r} closed without an answer')
            ans_line = encode_json_line(parse_json_object(raw_ans, MAX_MESSAGE_BYTES), MAX_MESSAGE_BYTES)
        except RelayError:
            raise
        except (OSError, TimeoutError, ValueError) as exc:
            raise RelayError(f'relay peer {peer!r} did not answer: {exc}') from exc

    out_stream.write(ans_line)
    out_stream.flush()
    return 0


def _acquire_client_lock(lock_path):
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        handle = lock_path.open('a+b')
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            handle.close()
            raise RelayError('usage relay client is already running') from exc
        return handle
    try:
        return _open_posix_lock(lock_path)
    except BlockingIOError as exc:
        raise RelayError('usage relay client is already running') from exc


def _release_client_lock(token):
    if os.name == 'nt':
        token.close()
    else:
        os.close(token)


def _run_reader(cfg, req_bytes):
    reader_opts = {}
    if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
        reader_opts['creationflags'] = subprocess.CREATE_NO_WINDOW
    if cfg['readerUser'] is not None:
        reader_opts['user'] = cfg['readerUser']
    if cfg['readerGroup'] is not None:
        reader_opts['group'] = cfg['readerGroup']
    if cfg['readerUser'] is not None or cfg['readerGroup'] is not None:
        reader_opts['extra_groups'] = list(cfg['readerExtraGroups'])

    result = subprocess.run(
        [cfg['python'], '-I', '-B', cfg['reader'], '--t3-home', cfg['t3Home']],
        input=req_bytes,
        capture_output=True,
        timeout=cfg['readerTimeoutSeconds'],
        check=True,
        **reader_opts,
    )
    return parse_json_object(result.stdout, MAX_MESSAGE_BYTES)


def _answer(cfg, req):
    """The reader's answer to `req` with the readings of the allowed instances only. An account can have another name
    on the asking machine, so a name outside that list still gets the readings; the reader never hears that name."""
    allowed = cfg['allowedInstances']
    listed = req['instanceId'] in allowed
    asked = req if listed else {**req, 'instanceId': min(allowed)}
    try:
        answer = _run_reader(cfg, encode_json_line(asked, MAX_MESSAGE_BYTES))
    except (OSError, ValueError, subprocess.SubprocessError):
        if listed:
            raise
        return {'hold': UNLISTED_HOLD}
    if 'readings' in answer:
        found = answer['readings'] if isinstance(answer['readings'], list) else []
        answer['readings'] = [r for r in found if isinstance(r, dict) and isinstance(r.get('instanceId'), str)
                              and r['instanceId'] in allowed]
    if listed:
        return answer
    return {'hold': UNLISTED_HOLD, **{k: v for k, v in answer.items() if k == 'readings'}}


def run_connection(cfg):
    """Run one outbound SSH session until the peer closes or a protocol/reader error occurs.
    Returns True on a clean peer close (exit code 0), False otherwise."""
    popen_opts = {}
    if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
        popen_opts['creationflags'] = subprocess.CREATE_NO_WINDOW
    clean_eof = False
    try:
        proc = subprocess.Popen(
            cfg['sshCommand'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL if os.name == 'nt' else None,
            **popen_opts,
        )
    except OSError:
        return False
    with proc as conn:
        try:
            while True:
                raw = conn.stdout.readline(MAX_MESSAGE_BYTES + 1)
                if not raw:
                    clean_eof = True
                    break
                if not raw.endswith(b'\n') or len(raw) > MAX_MESSAGE_BYTES:
                    break
                req = parse_json_object(raw, MAX_MESSAGE_BYTES)
                if not valid_instance_id(req.get('instanceId')):
                    break
                conn.stdin.write(encode_json_line(_answer(cfg, req), MAX_MESSAGE_BYTES))
                conn.stdin.flush()
        except (OSError, ValueError, subprocess.SubprocessError):
            clean_eof = False
        finally:
            if conn.stdin is not None:
                try:
                    conn.stdin.close()
                except OSError:
                    pass
            if conn.stdout is not None:
                try:
                    conn.stdout.close()
                except OSError:
                    pass
            if conn.poll() is None:
                try:
                    conn.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    clean_eof = False
                    conn.terminate()
                    try:
                        conn.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        conn.kill()
                        try:
                            conn.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            pass
    return clean_eof and conn.returncode == 0


def connect(cfg, once=False):
    """Hold one outbound relay connection per lockFile, reconnecting when reconnectSeconds > 0."""
    if not Path(cfg['reader']).is_file():
        raise ConfigError(f'usage reader not found: {cfg["reader"]}')
    _install_stop_signals()

    lock = _acquire_client_lock(cfg['lockFile'])
    try:
        while True:
            ok = run_connection(cfg)
            if once or cfg['reconnectSeconds'] <= 0:
                return 0 if ok else 1
            time.sleep(cfg['reconnectSeconds'])
    finally:
        _release_client_lock(lock)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='t3_codex_usage_relay.py',
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest='mode', required=True)

    p_serve = sub.add_parser('serve', help='accept local usage queries on a private Unix socket and relay via stdio')
    p_serve.add_argument('peer', help='configured peer name')
    p_serve.add_argument('--config', default=str(DEFAULT_BRIDGE_CONFIG), type=Path)
    p_serve.add_argument('--state-dir', default=None, type=Path)

    p_ask = sub.add_parser('ask', help='query one peer through its private Unix socket')
    p_ask.add_argument('peer', help='configured peer name')
    p_ask.add_argument('--config', default=str(DEFAULT_BRIDGE_CONFIG), type=Path)
    p_ask.add_argument('--state-dir', default=None, type=Path)

    p_conn = sub.add_parser('connect', help='open an outbound SSH connection and serve local reader answers')
    p_conn.add_argument('--config', required=True, type=Path)
    p_conn.add_argument('--once', action='store_true', help='exit after one connection even if reconnectSeconds > 0')

    args = parser.parse_args(argv)
    try:
        if args.mode == 'serve':
            return serve(args.peer, load_bridge_config(args.config, args.state_dir))
        if args.mode == 'ask':
            return ask(args.peer, load_bridge_config(args.config, args.state_dir))
        return connect(load_client_config(args.config), once=args.once)
    except ConfigError as exc:
        print(f't3_codex_usage_relay: {exc}', file=sys.stderr)
        return 2
    except RelayError as exc:
        print(f't3_codex_usage_relay: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    sys.exit(main())
