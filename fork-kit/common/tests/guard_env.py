"""Keeps the guard tests away from the T3 they run in (issue #2407). Every guard suite imports this before any guard
code (guards_fixture.py does it for the suites that use it; guard_override.test.py checks that none is missed).

An agent runs these suites inside a T3 thread. A guard under test then read that thread's id, approvals folder and
server from the environment and filed real "Allow this once?" cards for the owner. So the import:
  - drops every T3CODE_* variable and points the approvals folder and HOME (the override log is under it) at a
    temporary folder that goes when the process ends;
  - fails the run when a test still gets at the live T3: this process opens a file of its approvals folder or the real
    override log, or connects to its server; or a child process is started with an environment through which a guard
    could. The attempt is stopped before it happens, and the exit status is 1 even if the code under test swallowed
    the error (guards catch a lot on purpose).

A test about approvals gives its hook a thread id and an approvals folder of its own. With both, a guard also asks the
server the machine file names, and hooks run with -I, so nothing can be patched from outside: the test's runner must
point machine_file.default_path at a file of the test, and say so by setting MACHINE_VAR to that path.
"""
import atexit, json, os, shutil, sys, tempfile

THREAD, HOME, APPROVALS, PORT = 'T3CODE_THREAD_ID', 'T3CODE_HOME', 'T3CODE_GUARD_APPROVALS_DIR', 'T3CODE_PORT'
MACHINE_VAR = 'GUARD_TEST_MACHINE'   # read by no guard: only the check below and the tests' runners know it
MACHINE = ('/Library/Application Support/fork-kit/machine.json' if sys.platform == 'darwin'
           else '/etc/fork-kit/machine.json')


class LiveT3(BaseException):
    """A test got at the live T3. Not an Exception: the guards' own `except Exception` must not hide it."""


def _json(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _both(path):
    return {os.path.abspath(path), os.path.realpath(path)}


def _approvals_dirs(get):
    """The approvals folders a guard finds through an environment (guard_override.approvals_dir)."""
    return [d for d in (get(APPROVALS), get(HOME) and os.path.join(get(HOME), 'userdata', 'guard-approvals')) if d]


def _live():
    """(thread id, real home, files and folders, ports) of the T3 and the override log this process could reach."""
    home, paths, ports = os.path.expanduser('~'), set(), set()
    for d in _approvals_dirs(lambda n: os.environ.get(n) or '') + [os.path.join(home, '.t3/userdata/guard-approvals')]:
        paths |= _both(d)
        ports.add(_json(os.path.join(os.path.dirname(os.path.realpath(d)), 'server-runtime.json')).get('port'))
    machine = _json(MACHINE).get('guard-override')
    machine = machine if isinstance(machine, dict) else {}
    for log in ('~/.local/state/guard-overrides/uses.jsonl', machine.get('log')):
        if isinstance(log, str) and log:
            paths |= _both(os.path.expanduser(log))
    for port in (os.environ.get(PORT), str(machine.get('serverUrl')).rstrip('/').rpartition(':')[2]):
        ports.add(int(port) if port and port.isdecimal() else None)
    return os.environ.get(THREAD) or None, os.path.realpath(home), paths, ports - {None}


LIVE_THREAD, REAL_HOME, LIVE_PATHS, LIVE_PORTS = _live()
_tripped = []


def _trip(what):
    _tripped.append(what)
    raise LiveT3(f'a guard test {what} (fork-kit/common/tests/guard_env.py)')


def _on_open(path, *_):
    if isinstance(path, (str, bytes, os.PathLike)):
        path = os.path.abspath(os.fsdecode(path))
        if any(path == p or path.startswith(p + os.sep) for p in LIVE_PATHS):
            _trip('opens a file of the live T3 or the real override log')


def _on_connect(_sock, address):
    if isinstance(address, tuple) and address[1] in LIVE_PORTS:
        _trip('connects to the live T3 server')


def _on_child(env):
    env = {os.fsdecode(k): os.fsdecode(v) for k, v in (os.environ if env is None else env).items()}
    get = lambda name: env.get(name) or ''  # noqa: E731
    dirs = _approvals_dirs(get)
    if LIVE_THREAD and get(THREAD) == LIVE_THREAD:
        _trip('starts a process with the live thread id')
    if any(_both(d) & LIVE_PATHS for d in dirs):
        _trip('starts a process with the live approvals folder')
    if get(THREAD) and any(os.path.isdir(d) for d in dirs):
        if not get('HOME') or os.path.realpath(get('HOME')) == REAL_HOME:
            _trip('starts a process that can approve and would log to the real override log: give it a HOME')
        if not get(MACHINE_VAR):
            _trip(f'starts a process that asks the server of the real machine file: see MACHINE_VAR ({MACHINE_VAR})')


_WATCH = {'open': _on_open, 'socket.connect': _on_connect,
          'subprocess.Popen': lambda _exe, _args, _cwd, env: _on_child(env),
          'os.posix_spawn': lambda _path, _argv, env: _on_child(env),
          'os.exec': lambda _path, _args, env: _on_child(env)}


def _audit(event, args):
    if event in _WATCH:
        _WATCH[event](*args)


def _finish(folder, pid):
    if os.getpid() != pid:
        return
    shutil.rmtree(folder, ignore_errors=True)
    if _tripped:
        print('FAILED: guard tests reached for the live T3:', *sorted(set(_tripped)), sep='\n  ', file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)   # an exit status set here is the only one that holds after unittest.main's


def _isolate():
    folder = tempfile.mkdtemp(prefix='guard-env-')
    atexit.register(_finish, folder, os.getpid())
    for name in [n for n in os.environ if n.startswith('T3CODE_') or n == MACHINE_VAR]:
        del os.environ[name]
    os.environ['HOME'] = os.path.join(folder, 'home')
    os.environ[APPROVALS] = os.path.join(folder, 'userdata', 'guard-approvals')
    for name in ('HOME', APPROVALS):
        os.makedirs(os.environ[name], mode=0o700)
    sys.addaudithook(_audit)


_isolate()
