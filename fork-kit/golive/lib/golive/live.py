"""What the kit reads about a T3 home and its running server; it writes nothing.

File names and shapes are upstream's (tests/contract.test.py checks they still exist in the server code):
<home>/runtime/service-state.json, .restart-pending, .service-stopping, db-backup/<id>/.restore-pending,
versions/<v>/t3; <home>/userdata/server-runtime.json and statev2.sqlite.
"""
import ctypes, glob, hashlib, http.client, ipaddress, json, os, platform, re, signal, socket, sqlite3, struct, \
    subprocess, sys, tarfile, tempfile

from golive.config import EXACT_VERSION

DATABASE = 'statev2.sqlite'
REPORT_VERSION = 1
REPORT_TIMEOUT = 120
HTTP_TIMEOUT = 5
LOOPBACK = '127.0.0.1'
ENVIRONMENT = '/.well-known/t3/environment'  # upstream's, without a login: it names the server's version


class NotLive(Exception):
    pass


# A t3 build the kit runs gets this environment only: no T3CODE_RELEASE_BASE_URL (or anything else) can point it
# elsewhere.
T3_ENV = ('HOME', 'PATH', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'TMPDIR', 'XDG_RUNTIME_DIR',
          'DBUS_SESSION_BUS_ADDRESS', 'T3CODE_INSTALL_BIN_DIR')
PR_SET_PDEATHSIG = 1


def t3_env():
    return {k: v for k, v in os.environ.items() if k in T3_ENV}


def _dies_with(parent):
    """A preexec_fn: the child gets SIGKILL when the process that started it dies (Linux PR_SET_PDEATHSIG), and
    exits at once if that already happened before the request took hold."""
    prctl = ctypes.CDLL(None, use_errno=True).prctl if sys.platform.startswith('linux') else None

    def preexec():
        if prctl is not None and prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
            os._exit(126)
        if os.getppid() != parent:
            os._exit(126)
    return preexec


def _kill_group(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_t3(argv, timeout, cwd='/'):
    """(exit code, stdout, stderr) of a t3 build run with T3_ENV only. The exit code is None when it could not run
    or ran past `timeout` (then killed). The child runs in its own process group (a Ctrl-C in the terminal does not
    reach it: the run decides) and dies with this process (a killed run never leaves a `t3 update` going beside the
    guard's way back); anything raised while it runs kills its group first."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, errors='replace', cwd=cwd, env=t3_env(), start_new_session=True,
                             preexec_fn=_dies_with(os.getpid()))
    except OSError as e:
        return None, '', str(e)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(p)
        out, err = p.communicate()
        return None, out, f'{err}\nkilled: still running after {timeout} s'
    except BaseException:
        _kill_group(p)
        p.wait()
        raise
    return p.returncode, out, err


def compare_versions(left, right):
    """Upstream's compareExactServiceVersions (serviceProtocol.ts): -1, 0 or 1."""
    def parse(v):
        v = v.split('+', 1)[0]
        core, _, pre = v.partition('-')
        return [int(x) for x in (core.split('.') + ['0', '0'])[:3]], (pre.split('.') if pre else [])
    (a, ap), (b, bp) = parse(left), parse(right)
    if a != b:
        return -1 if a < b else 1
    if not ap or not bp:
        return 0 if len(ap) == len(bp) else (1 if not ap else -1)
    for x, y in zip(ap, bp):
        if x == y:
            continue
        xn, yn = x.isdigit(), y.isdigit()
        if xn and yn:
            return -1 if int(x) < int(y) else 1
        if xn != yn:
            return -1 if xn else 1
        return -1 if x < y else 1
    return 0 if len(ap) == len(bp) else (-1 if len(ap) < len(bp) else 1)


def service_state(home):
    """(activeVersion, pendingUpdate or None) from runtime/service-state.json; NotLive when missing or bad."""
    path = os.path.join(home, 'runtime', 'service-state.json')
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
    except FileNotFoundError:
        raise NotLive(f'{path} is missing: this home was not installed as a boot service') from None
    except (OSError, ValueError) as e:
        raise NotLive(f'{path} cannot be read: {e}') from None
    if not isinstance(state, dict):
        state = {}
    active = state.get('activeVersion')
    if state.get('protocol') not in (3, 4) or not isinstance(active, str) or not EXACT_VERSION.match(active):
        raise NotLive(f'{path} is not a service state this kit knows (protocol 3 or 4)')
    update = state.get('update')
    return active, (update if isinstance(update, dict) and update.get('status') == 'pending' else None)


def markers(home):
    """Upstream markers that mean an update, a stop or a restore is in flight."""
    runtime = os.path.join(home, 'runtime')
    found = [os.path.join(runtime, m) for m in ('.restart-pending', '.service-stopping')
             if os.path.lexists(os.path.join(runtime, m))]
    return found + sorted(glob.glob(os.path.join(glob.escape(runtime), 'db-backup', '*', '.restore-pending')))


def _proc(pid):
    """(exe path, parent pid) of a live process, or None. A binary deleted or replaced on disk keeps its
    " (deleted)" suffix, so it never matches a runtime path."""
    try:
        exe = os.readlink(f'/proc/{pid}/exe')
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            stat = f.read()
    except OSError:
        return None
    return exe, int(stat[stat.rindex(')') + 2:].split()[1])


def service_build(home, service_main_pid):
    """The build the boot service's main process (upstream's `__service-launcher`) runs, when its binary is a runtime
    of this home; else None (no such process, or another binary: nothing is claimed). An in-app update of upstream
    starts the new server under the launcher it has (#1656): until the service restarts, the main process stays on
    the old build, and a tool that takes the build from the main process takes the old one."""
    proc = _proc(service_main_pid) if type(service_main_pid) is int and service_main_pid > 0 else None
    if proc is None:
        return None
    versions = os.path.realpath(os.path.join(home, 'runtime', 'versions'))
    m = re.fullmatch(re.escape(versions) + r'/([^/]+)/t3', proc[0])
    return m.group(1) if m else None


def live_server(home, service_main_pid):
    """The server serving `home`, found from its own runtime file and its process (never from PATH):
    {'pid', 'version', 'binary', 'host', 'port'} (host: None when the record names none). NotLive with the reason when
    anything disagrees."""
    path = os.path.join(home, 'userdata', 'server-runtime.json')
    try:
        with open(path, encoding='utf-8') as f:
            rt = json.load(f)
    except FileNotFoundError:
        raise NotLive(f'{path} is missing: no server is running for this home') from None
    except (OSError, ValueError) as e:
        raise NotLive(f'{path} cannot be read: {e}') from None
    if not isinstance(rt, dict):
        rt = {}
    pid = rt.get('pid')
    if rt.get('version') != 1 or type(pid) is not int or pid <= 0:
        raise NotLive(f'{path} is not a server runtime record this kit knows')
    proc = _proc(pid)
    if proc is None:
        raise NotLive(f'the server pid {pid} in {path} is not running')
    exe, ppid = proc
    versions = os.path.realpath(os.path.join(home, 'runtime', 'versions'))
    m = re.fullmatch(re.escape(versions) + r'/([^/]+)/t3', exe)
    if exe.endswith(' (deleted)'):
        raise NotLive(f'pid {pid} runs {exe}: its binary was deleted or replaced on disk')
    if m is None:
        raise NotLive(f'pid {pid} runs {exe}, not a runtime of this home')
    if service_main_pid is None or ppid != service_main_pid:
        raise NotLive(f'pid {pid} is not started by the boot service (its parent is {ppid}, '
                      f'the service runs {service_main_pid})')
    version = m.group(1)
    if rt.get('serverVersion') not in (None, version):
        raise NotLive(f'{path} says version {rt.get("serverVersion")} but the process runs {version}')
    return {'pid': pid, 'version': version, 'binary': exe, 'host': rt.get('host'), 'port': rt.get('port')}


def _own_addresses(host):
    """The addresses a recorded host names that this machine has now (the kernel binds no other one). [] for none,
    for all addresses (0.0.0.0, ::: loopback reaches those) and for a missing or unreadable host."""
    found = []
    try:
        named = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM) if isinstance(host, str) and host else []
    except (OSError, ValueError):
        return found
    for family, kind, proto, _, address in named:
        try:
            with socket.socket(family, kind, proto) as s:
                s.bind(address)
        except OSError:
            continue
        if not ipaddress.ip_address(address[0]).is_unspecified:
            found.append(address[0])
    return found


def _listeners(port):
    """{address: inodes of the sockets that listen on it at `port`}, as this machine's kernel lists them."""
    found = {}
    for path in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            with open(path, encoding='ascii') as f:
                rows = [line.split() for line in f.readlines()[1:]]
        except OSError:  # no IPv6 here
            continue
        for row in rows:
            words, _, at = row[1].partition(':')
            if row[3] == '0A' and int(at, 16) == port:  # LISTEN; the address is 32-bit words in this CPU's byte order
                ip = ipaddress.ip_address(b''.join(struct.pack('=I', int(words[i:i + 8], 16))
                                                   for i in range(0, len(words), 8)))
                found.setdefault(getattr(ip, 'ipv4_mapped', None) or ip, set()).add(row[9])
    return found


def _listens(pid, address, port):
    """Whether a connection to address:port reaches process `pid`: the kernel hands it to the socket on that very
    address, else to the one on all addresses. False when that cannot be read."""
    own, listeners = set(), _listeners(port)
    try:
        for fd in os.listdir(f'/proc/{pid}/fd'):
            try:
                own.add(os.readlink(f'/proc/{pid}/fd/{fd}'))
            except FileNotFoundError:  # closed meanwhile
                continue
    except OSError:
        return False
    ip = ipaddress.ip_address(address)
    ip = getattr(ip, 'ipv4_mapped', None) or ip
    for bound in (ip, ipaddress.ip_address('0.0.0.0' if ip.version == 4 else '::'), ipaddress.ip_address('::')):
        if bound in listeners:
            return all(f'socket:[{inode}]' in own for inode in listeners[bound])
    return False


def _get(server, address, path, limit=1 << 16):
    """((status, body), url) of the live server's answer on this address, or (None, what went wrong)."""
    port = server['port']
    url = f'http://{f"[{address}]" if ":" in address else address}:{port}'
    conn = http.client.HTTPConnection(address, port, timeout=HTTP_TIMEOUT)  # no proxy, and no redirect is followed
    try:
        conn.connect()
        if not _listens(server['pid'], address, port):  # before a request: another program's answer is never read
            return None, f'{url} is not the live server: pid {server["pid"]} does not listen there'
        conn.request('GET', path)
        answer = conn.getresponse()
        return (answer.status, answer.read(limit)), url
    except (OSError, http.client.HTTPException) as e:
        return None, f'{url} does not answer: {e or type(e).__name__}'
    finally:
        conn.close()


def _ask(server, address):
    """(whether the live server answers HTTP on this address, what happened)."""
    got, said = _get(server, address, ENVIRONMENT)
    if got is None:
        return False, said
    status, body = got
    try:
        version = json.loads(body).get('serverVersion')
    except (ValueError, AttributeError):  # any HTTP answer counts (a login page, say): the process is the right one
        version = None
    if version not in (None, server['version']):
        return False, f'{said} answers as t3 {version}, not t3 {server["version"]}'
    return True, f'{said} answers (HTTP {status})'


def page(server, path, limit):
    """(body, None) of the file the live server serves at `path`, or (None, why). Asked as http_answers asks."""
    said = 'the server recorded no port to ask'
    for address in dict.fromkeys([*_own_addresses(server['host']), LOOPBACK]) if type(server['port']) is int else ():
        got, said = _get(server, address, path, limit)
        if got is not None:
            return (got[1], None) if got[0] == 200 else (None, f'{said}{path} answers HTTP {got[0]}')
    return None, said


def http_answers(server):
    """(True, what answered) when the live server (live_server()) answers HTTP, with any status; else (False, why,
    naming each address asked). Asks this machine only: the host the server recorded while it is an address of this
    machine, then 127.0.0.1. Only an answer from the server's own process counts, and when it names a version, only
    the server's own."""
    host, port = server['host'], server['port']
    if type(port) is not int or not 0 < port < 65536:
        return False, f'the server recorded no port to ask ({port})'
    own, said = _own_addresses(host), []
    for address in dict.fromkeys([*own, LOOPBACK]):
        ok, what = _ask(server, address)
        if ok:
            return True, what
        said.append(what)
    if host and not own and host not in ('0.0.0.0', '::', '[::]'):
        said.append(f'the host the server recorded ({host}) is not an address of this machine now, so it was not asked')
    return False, '; '.join(said)


def traces(home):
    """Files that say T3 ran in `home` as a service: its service state, its server runtime file, markers."""
    found = [p for p in (os.path.join(home, 'runtime', 'service-state.json'),
                         os.path.join(home, 'userdata', 'server-runtime.json')) if os.path.lexists(p)]
    return found + markers(home)


def database_aside(home):
    """Other files named like the database (a copy moved aside, for example), not its WAL or index."""
    userdata = os.path.join(home, 'userdata')
    return sorted(p for p in glob.glob(os.path.join(glob.escape(userdata), DATABASE + '?*'))
                  if not p.endswith(('-wal', '-shm', '-journal')))


def database_bytes(home):
    """Size of the database with its WAL, or None when there is no database."""
    db = os.path.join(home, 'userdata', DATABASE)
    if not os.path.isfile(db):
        return None
    wal = db + '-wal'
    return os.path.getsize(db) + (os.path.getsize(wal) if os.path.isfile(wal) else 0)


def platform_key():
    arch = {'x86_64': 'x64', 'amd64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine().lower())
    os_name = 'linux' if sys.platform.startswith('linux') else sys.platform
    return f'{os_name}-{arch}' if arch else None


def _sha256(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b''):
        h.update(chunk)
    return h.hexdigest()


def staged_archive(stage_dir, version):
    """(archive path, sha256) of the staged release archive of `version` for this machine, once SHA256SUMS lists
    it and its bytes match that line. Raises NotLive with the reason. Reads only."""
    key = platform_key()
    if key is None or key.startswith('win32'):
        raise NotLive(f'no release archive for this machine ({sys.platform} {platform.machine()})')
    archive = f't3-{version}-{key}.tar.gz'
    sums = os.path.join(stage_dir, 'SHA256SUMS')
    try:
        with open(sums, encoding='utf-8') as f:
            listed = {m.group(2): m.group(1).lower() for m in
                      (re.match(r'^([0-9a-fA-F]{64})\s+\*?(\S.*)$', line.strip()) for line in f) if m}
    except OSError as e:
        raise NotLive(f'{sums} cannot be read: {e}') from None
    if archive not in listed:
        raise NotLive(f'{archive} is not listed in {sums}')
    archive_path = os.path.join(stage_dir, archive)
    try:
        with open(archive_path, 'rb') as f:
            if _sha256(f) != listed[archive]:
                raise NotLive(f'{archive_path} does not match its SHA256SUMS line')
    except OSError as e:
        raise NotLive(f'{archive_path} cannot be read: {e}') from None
    return archive_path, listed[archive]


class _Hashing:
    """A read-only stream that hashes every byte read through it (tarfile reads the archive once, in order)."""

    def __init__(self, f):
        self.f, self.h = f, hashlib.sha256()

    def read(self, n=-1):
        data = self.f.read(n)
        self.h.update(data)
        return data

    def rest(self):
        for chunk in iter(lambda: self.f.read(1 << 20), b''):
            self.h.update(chunk)
        return self.h.hexdigest()


def runtime_matches(archive_path, runtime, extra_ok=()):
    """Check that the runtime folder holds exactly the archive's files, byte for byte (no links; `extra_ok`: names
    at its top the archive lacks, such as upstream's .install-complete). Returns the sha256 of the archive bytes it
    compared against, read in the same pass, so a caller that wants a given archive compares that sum. Raises
    NotLive. Reads only."""
    archive = os.path.basename(archive_path)
    seen = set()
    try:
        with open(archive_path, 'rb') as raw:
            stream = _Hashing(raw)
            with tarfile.open(fileobj=stream, mode='r|gz') as tar:
                for member in tar:
                    parts = member.name.split('/', 1)
                    if len(parts) < 2 or not parts[1] or member.isdir():
                        continue
                    rel = parts[1]
                    if rel.startswith('/') or '..' in rel.split('/') or not member.isfile():
                        raise NotLive(f'{archive} holds {rel}, which is not a plain file')
                    seen.add(rel)
                    local = os.path.join(runtime, rel)
                    try:
                        if os.path.islink(local):
                            raise OSError('a link')
                        with open(local, 'rb') as f:
                            same = _sha256(f) == _sha256(tar.extractfile(member))
                    except OSError:
                        raise NotLive(f'{local} is missing: extract {archive} into {runtime} '
                                      '(tar -xzf ... --strip-components=1)') from None
                    if not same:
                        raise NotLive(f'{local} differs from the file in {archive}')
            digest = stream.rest()
    except OSError as e:
        raise NotLive(f'{archive_path} cannot be read: {e}') from None
    except (tarfile.TarError, EOFError) as e:
        raise NotLive(f'{archive_path} cannot be read as an archive: {e}') from None
    extra, links = [], []
    for d, dirs, names in (os.walk(runtime) if os.path.isdir(runtime) else ()):
        for n in dirs + names:
            rel = os.path.relpath(os.path.join(d, n), runtime)
            if os.path.islink(os.path.join(d, n)):
                links.append(rel)  # os.walk does not go into a linked folder, and a linked file is not the archive's
            elif n in names and rel not in seen and rel not in extra_ok:
                extra.append(rel)
    if links:
        raise NotLive(f'{runtime} holds links, which the archive does not: {", ".join(sorted(links)[:5])}')
    extra.sort()
    if extra:
        raise NotLive(f'{runtime} holds files that are not in {archive}: {", ".join(extra[:5])}')
    if 't3' not in seen or not os.access(os.path.join(runtime, 't3'), os.X_OK):
        raise NotLive(f'{os.path.join(runtime, "t3")} is not an executable from {archive}')
    return digest


def staged_build(stage_dir, version):
    """(t3 path, archive sha256) of the staged release: SHA256SUMS lists the archive and its hash matches, and the
    extracted runtime in <stage>/<version>/ holds exactly the archive's files, byte for byte. Raises NotLive."""
    archive_path, digest = staged_archive(stage_dir, version)
    runtime = os.path.join(stage_dir, version)
    if runtime_matches(archive_path, runtime) != digest:
        raise NotLive(f'{archive_path} changed while it was read: stage it again')
    return os.path.join(runtime, 't3'), digest


def staged_runtime(stage_dir, version):
    """The staged release's t3 path, checked as staged_build() checks it. Raises NotLive with the reason."""
    return staged_build(stage_dir, version)[0]


COUNTS = ('projects', 'projectsArchived', 'threads', 'threadsArchived')


def compare_counts(before, after):
    """Fork #181: the differences between the database counts of two fork reports ([] when every count is equal).
    A report counts every project and every thread that is not deleted (sub-agent and archived threads included,
    across all projects), so counts are compared report with report, made the same way (for example the copy's
    against the same data after the target build migrated it), never with `t3 thread list`, which lists one project
    and leaves sub-agents out. A count either report could not read (no report, no database, a schema that lacks
    the table: null) or that is not a whole number cannot be compared, and is named as a difference: unknown is
    never equal."""
    def counts(report):
        db = report.get('database') if isinstance(report, dict) else None
        return db.get('counts') if isinstance(db, dict) and isinstance(db.get('counts'), dict) else {}
    a, b = counts(before), counts(after)
    said = []
    for key in COUNTS:
        x, y = a.get(key), b.get(key)
        if not all(type(v) is int for v in (x, y)):
            said.append(f'{key} cannot be compared ({x} before, {y} after): a report could not count it')
        elif x != y:
            said.append(f'{key}: {x} before, {y} after')
    return said


FORK_BUILD = re.compile(r'\.fork\.\d+$')  # a fork build's version: its upstream nightly's, then `.fork.N`


def fork_build(version):
    """Whether `version` names a fork build (it has a fork report and fork features), not an upstream one."""
    return isinstance(version, str) and FORK_BUILD.search(version) is not None


def features_list(fork):
    """The report's `featuresOn` when it is a list of names, else None (a report without it says nothing)."""
    on = fork.get('featuresOn') if isinstance(fork, dict) else None
    return list(on) if isinstance(on, list) and all(isinstance(n, str) for n in on) else None


def features_state(fork):
    """What a report's `fork` says the fork features are, in a form that compares whole and in any order:
    {'values': every feature's value (`usagePacingGate: advise` and `enforce` both count as on, so the names alone
    do not say which), 'on': the names on, sorted, 'where': each feature's places (server, project:<id>,
    thread:<id>, policy), sorted}. None when the report has no `featuresOn` list or no `features` map."""
    on = features_list(fork)
    values = fork.get('features') if isinstance(fork, dict) else None
    if on is None or not isinstance(values, dict):
        return None
    where = fork.get('featuresWhere') if isinstance(fork.get('featuresWhere'), dict) else {}
    return {'values': {str(k): values[k] for k in sorted(values, key=str)}, 'on': sorted(on),
            'where': {str(k): sorted(map(str, where[k])) for k in sorted(where, key=str)
                      if isinstance(where[k], list) and where[k]}}


def features_differ(was, now, was_said='before', now_said='now'):
    """How two features_state()s differ, feature by feature ('' when they are the same)."""
    if was is None or now is None:
        return '' if was == now else f'no fork feature list {was_said if was is None else now_said}'
    said = []
    for name in sorted(set(was['values']) | set(now['values']) | set(was['on']) | set(now['on'])):
        a, b = (json.dumps(s['values'].get(name)) if name in s['values'] else 'not in its report' for s in (was, now))
        if a != b:
            said.append(f'{name}: {a} {was_said}, {b} {now_said}')
        elif (name in was['on']) != (name in now['on']):
            said.append(f'{name}: {"on" if name in was["on"] else "off"} {was_said}, '
                        f'{"on" if name in now["on"] else "off"} {now_said}')
        elif was['where'].get(name, []) != now['where'].get(name, []):
            said.append(f'{name}: on in {", ".join(was["where"].get(name, [])) or "no place"} {was_said}, '
                        f'in {", ".join(now["where"].get(name, [])) or "no place"} {now_said}')
    return '; '.join(said)


def features_off_in_one(was, now):
    """The features only one of two features_state()s reports, and reports as plainly off (value `off`, not in its
    `featuresOn`, on in no place): a build that does not know the feature runs without it, so nothing changes."""
    return [name for name in sorted(set(was['values']) ^ set(now['values']))
            if (was['values'] if name in was['values'] else now['values'])[name] == 'off'
            and not any(name in s['on'] or name in s['where'] for s in (was, now))]


def features_on(fork):
    """The report's fork features that are on, each with where (`handoff (project:p1, thread:t1)`), so an operator
    knows which project override or thread entry to clear. A report without `featuresWhere` names the features only."""
    where = fork.get('featuresWhere') if isinstance(fork.get('featuresWhere'), dict) else {}
    on = fork.get('featuresOn') if isinstance(fork.get('featuresOn'), list) else []
    return ', '.join(f'{name} ({", ".join(map(str, where[name]))})' if isinstance(where.get(name), list) and where[name]
                     else str(name) for name in on)


def fork_report(binary, home, run=subprocess.run):
    """Run `<binary> __fork-report --base-dir <home>` (fork PR "read-only report command": it writes nothing,
    takes no lock and is safe beside a running server) with an empty HOME and a bare PATH. Returns the report.
    run: what starts it (the rehearsal's space.Watch.run)"""
    with tempfile.TemporaryDirectory(prefix='golive-report-') as empty_home:
        try:
            p = run([binary, '__fork-report', '--base-dir', home], capture_output=True, text=True,
                    timeout=REPORT_TIMEOUT, stdin=subprocess.DEVNULL, cwd=empty_home,
                    env={'HOME': empty_home, 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
        except (OSError, subprocess.TimeoutExpired) as e:
            raise NotLive(f'the report command failed: {e}') from None
    out = p.stdout
    start = re.search(r'^\{', out, re.M)  # log lines before the JSON are tolerated
    try:
        report, _ = json.JSONDecoder().raw_decode(out[start.start():]) if start else (None, 0)
    except ValueError:
        report = None
    if not isinstance(report, dict):
        raise NotLive(f'the report command printed no report (exit {p.returncode}): {p.stderr.strip()[:300]}')
    if report.get('reportVersion') != REPORT_VERSION:
        raise NotLive(f'the report has version {report.get("reportVersion")}; this kit reads {REPORT_VERSION}')
    return report


def build_migrations(binary):
    """The migration list built into `binary`, read via `__fork-report` on a tiny empty probe SQLite file (never
    touching any live home). Returns {'head': int, 'ids': [int, ...]} (or 'migrations' if the build emits named
    entries); raises NotLive when the build does not report a valid non-empty migration list."""
    with tempfile.TemporaryDirectory(prefix='golive-mig-probe-') as probe:
        ud = os.path.join(probe, 'userdata')
        os.makedirs(ud, mode=0o700)
        conn = sqlite3.connect(os.path.join(ud, DATABASE))
        try:
            conn.execute('CREATE TABLE _golive_probe (x INTEGER)')
            conn.commit()
        finally:
            conn.close()
        report = fork_report(binary, probe)
    db = report.get('database')
    if not isinstance(db, dict):
        raise NotLive('the report gave no database section')
    head = db.get('buildMigrationHead')
    if type(head) is not int or head < 1:
        raise NotLive(f'the report gave no valid buildMigrationHead ({head!r})')
    built = db.get('buildMigrations')
    if isinstance(built, list) and built:
        return {'head': head, 'migrations': built}
    pending = db.get('pendingMigrations')
    if not (isinstance(pending, list) and pending and all(type(i) is int for i in pending)):
        raise NotLive('the report gave no built-in migration id list')
    if max(pending) != head:
        raise NotLive(f'built-in migration list max {max(pending)} disagrees with buildMigrationHead {head}')
    return {'head': head, 'ids': pending}


def rehearsal_needed(live_binary, target_binary, target_pending):
    """(need_bool, reason): False ONLY when the target has no pending migrations on the live home AND both builds
    report identical non-empty built-in migration lists (never guessing from version strings). Fails closed (True)
    whenever either build cannot be probed or anything differs."""
    if target_pending != []:
        return True, f'target has pending migrations {target_pending}'
    try:
        live_migs = build_migrations(live_binary)
    except NotLive as e:
        return True, f'cannot read built-in migrations of the live build ({e})'
    try:
        target_migs = build_migrations(target_binary)
    except NotLive as e:
        return True, f'cannot read built-in migrations of the target build ({e})'
    live_list = live_migs.get('migrations') or live_migs.get('ids') or []
    target_list = target_migs.get('migrations') or target_migs.get('ids') or []
    if live_migs != target_migs:
        return True, (f'built-in migrations differ (live: head {live_migs["head"]}, {len(live_list)} entries; '
                      f'target: head {target_migs["head"]}, {len(target_list)} entries)')
    return False, (f'live and target builds have identical built-in migrations '
                   f'({len(target_list)} migrations, head {target_migs["head"]}, 0 pending)')
