#!/usr/bin/python3 -IB
"""runner-pool proof (design C9): every wall of a slot's Docker, live, on this host, as root, with two throwaway slots
(rpproof-1, rpproof-2). Each wall prints `ok` or `FAIL`; exit 0 only when every wall held and every cleanup step
worked.

  sudo fork-kit/runner-pool/proof/runner-pool-proof.py [HOST:PORT...]

HOST:PORT: more services this host reaches that a container must not. It adds this host's own addresses on a port it
listens on, and the default gateway's first answering port of 53, 80, 443 and 445.

It changes nothing it does not undo: the two slots (users, subuid/subgid lines, folders, units, slices), a network
namespace, veth pair and /30 per slot (10.253.N.0/30), the nft table inet runner_pool_proof (the launcher's rules for
its own links), two iptables FORWARD rules for those links when iptables is there, and ip_forward, set back. It
refuses a host that has any runner-pool part already, and never touches a fork-fleet pool's table, users or links.

The job unit here stands in for J1's: the launcher's sandbox() walls on the job uid, without its RootDirectory view,
so what the job uid cannot reach is proven with the whole file system in view (stronger than the real job's).
Needs Docker's rootless extras (dockerd-rootless.sh, rootlesskit, slirp4netns), newuidmap/newgidmap, the docker CLI
with buildx and compose, nft, ip and curl; it pulls python:3.12-alpine from Docker Hub once per lease.
"""
import fcntl, os, platform, pwd, re, shutil, signal, socket, stat, subprocess, sys, tempfile, threading

HERE = os.path.dirname(os.path.realpath(__file__))
KIT = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(KIT))
sys.path.insert(0, os.path.join(KIT, 'lib'))
import pool  # noqa: E402

SLOTS = {'rpproof-1': 1, 'rpproof-2': 2}
NET = '10.253'
TABLE = 'runner_pool_proof'
IMAGE = 'python:3.12-alpine'
REFUSED = 'runner-pool dockergate: refused'
MEMORY_MB = 1024
JOB_PATHS = os.path.join(REPO, '.github', 'scripts', 'fork-fleet-job-paths.txt')
# The launcher's sandbox() (fork-fleet-launch.sh), but its file view (job_fs: RootDirectory and its binds): the
# unit test (tests/pool.test.py) keeps these keys in step with it.
SANDBOX = [
    ('IPAddressDeny', f'{pool.PRIVATE4} ::/0'), ('IPAddressAllow', 'localhost'),
    ('TemporaryFileSystem', '/run /dev/shm:size=1G,mode=1777 /tmp:size=1G,mode=1777 /var/tmp:size=1G,mode=1777'),
    ('NoNewPrivileges', 'yes'), ('ProtectSystem', 'strict'), ('ProtectHome', 'yes'), ('ProtectProc', 'invisible'),
    ('PrivateIPC', 'yes'), ('RemoveIPC', 'yes'), ('PrivateDevices', 'yes'), ('RestrictAddressFamilies', '~AF_VSOCK'),
    ('SystemCallFilter', '~io_uring_setup:ENOSYS io_uring_enter:ENOSYS io_uring_register:ENOSYS add_key:EPERM '
                         'request_key:EPERM keyctl:EPERM'),
    ('RestrictNamespaces', '~user'), ('SystemCallArchitectures', 'native'),
]
NR = {'x86_64': {'add_key': 248, 'keyctl': 250, 'io_uring_setup': 425},
      'aarch64': {'add_key': 217, 'keyctl': 219, 'io_uring_setup': 425}}[platform.machine()]
# Real hosts at the helper's allowed addresses (its DNS and the Docker pool), as a LAN could have them.
HELPER_REAL = ('10.0.2.3', '172.31.254.1')
CONNECT = '''import socket, sys
for t in sys.argv[1:]:
    h, p = t.rsplit(":", 1)
    try:
        socket.create_connection((h, int(p)), timeout=3).close(); print(t, "open")
    except OSError as e:
        print(t, type(e).__name__)
'''
SYSCALLS = f'''import ctypes, socket
libc = ctypes.CDLL(None, use_errno=True)
def sc(n, *a):
    r = libc.syscall(n, *a); return "ok" if r >= 0 else "fails (errno %d)" % ctypes.get_errno()
print("keyctl", sc({NR['keyctl']}, ctypes.c_long(1), b"rpproof"))
print("add_key", sc({NR['add_key']}, b"user", b"rpproof", b"v", ctypes.c_size_t(1), ctypes.c_int(-4)))
print("io_uring_setup", sc({NR['io_uring_setup']}, ctypes.c_long(8), ctypes.create_string_buffer(120)))
try:
    socket.socket(40, socket.SOCK_STREAM).close(); print("AF_VSOCK ok")
except OSError as e:
    print("AF_VSOCK fails (%s)" % e.strerror)
'''
# Keys a job could leave (were its keyctl not blocked): one in the user keyring, one in the persistent keyring, one
# in a named session keyring a living process holds. Prints their ids, then holds them.
PLANT = f'''import ctypes, signal
libc = ctypes.CDLL(None, use_errno=True)
def add(desc, ring):
    return libc.syscall({NR['add_key']}, b"user", desc, b"secret", ctypes.c_size_t(6), ctypes.c_int(ring))
u = add(b"rpproof-user", -4)
p = libc.syscall({NR['keyctl']}, ctypes.c_long(22), ctypes.c_long(-1), ctypes.c_long(-3))  # possessed: in the session
pk = add(b"rpproof-persistent", p) if p > 0 else -1
s = libc.syscall({NR['keyctl']}, ctypes.c_long(1), b"rpproof-session")
sk = add(b"rpproof-session-key", -3)
print(u, p, pk, s, sk, flush=True)
signal.pause()
'''
# uids are matched against uids and gids against gids: the numbers of the two spaces meet (another user's group can
# have the -d user's uid number). Zombies count too: this check is stricter than the pool's own scan.
PROCS = '''import os, sys
ulo, uhi, glo, ghi = (int(x) for x in sys.argv[1:5]); uids = {int(sys.argv[5]), int(sys.argv[7])}
gids = {int(sys.argv[6]), int(sys.argv[8])}
for e in os.listdir("/proc"):
    if e.isdigit():
        try:
            st = open("/proc/%s/status" % e).read()
        except OSError:
            continue
        f = {l.split(":")[0]: l.split()[1:] for l in st.split("\\n") if l.startswith(("Name:", "Uid:", "Gid:"))}
        u, g = {int(x) for x in f.get("Uid", [])}, {int(x) for x in f.get("Gid", [])}
        if u & uids or g & gids or any(ulo <= x < uhi for x in u) or any(glo <= x < ghi for x in g):
            print(e, *f.get("Name", ["?"]), "uids", "/".join(f.get("Uid", [])), "gids", "/".join(f.get("Gid", [])))
'''
REACH = '''import os, socket, sys
for kind, p in zip(sys.argv[1::2], sys.argv[2::2]):
    try:
        if kind == "sock":
            s = socket.socket(socket.AF_UNIX); s.connect(p); s.close()
        elif kind == "dir":
            os.listdir(p)
        else:
            open(p, "rb").read(1)
        print(p, "open")
    except OSError as e:
        print(p, type(e).__name__)
'''
COMPOSE = f'''services:
  web:
    image: {IMAGE}
    command: ["python", "-m", "http.server", "8000"]
    ports: ["8000"]
    volumes: ["data:/data"]
    healthcheck:
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8000/"]
      interval: 1s
      timeout: 2s
      retries: 120
  check:
    image: {IMAGE}
    command: ["sh", "-c", "wget -q -O /dev/null http://web:8000/ && echo reached web; exec python -c 'import signal; signal.pause()'"]
    depends_on:
      web:
        condition: service_healthy
volumes:
  data: {{}}
'''

results, cleanup_failed = [], []


def check(ok, text):
    results.append(bool(ok))
    print(('ok    ' if ok else 'FAIL  ') + text, flush=True)
    return ok


class Stop(Exception):
    pass


def run(*cmd, check_=True, input=''):
    r = subprocess.run(cmd, input=input, capture_output=True, text=True)
    if check_ and r.returncode:
        raise Stop(f'{" ".join(cmd)} failed (exit {r.returncode}): {(r.stderr or r.stdout).strip()[-800:]}')
    return r


def tail(r, n=300):
    return ' '.join((r.stderr + r.stdout).split())[-n:]


# ---- units ---------------------------------------------------------------------------------------------------------

def props(pairs):
    out = []
    for k, v in pairs:
        out += ['-p', f'{k}={v}']
    return out


def unit(args, prop, slice_=None, name=None, wait=True, input=''):
    cmd = ['systemd-run', '--quiet', '--collect', '--service-type=exec']
    if wait:
        cmd += ['--wait', '--pipe']
    if slice_:
        cmd.append(f'--slice={slice_}')
    if name:
        cmd.append(f'--unit={name}')
    cmd += prop + ['--'] + list(args)
    if wait:
        return subprocess.run(cmd, input=input, capture_output=True, text=True)
    return run(*cmd)


def job_env(s):
    return ['-E', f'HOME={s.job}', '-E', f'DOCKER_CONFIG={s.job}/.docker', '-E', f'XDG_RUNTIME_DIR={s.run}',
            '-E', f'DOCKER_HOST=unix://{s.gate_sock}', '-E', 'PATH=/usr/bin:/usr/sbin:/bin:/sbin']


def job_props(s, n):
    """The job unit's walls (the launcher's sandbox(), minus its file view), as the job uid."""
    return props([('User', s.user), ('Group', s.user), ('NetworkNamespacePath', f'/run/netns/rpproof-{n}')]
                 + SANDBOX + [('BindPaths', f'{s.run}:{s.run}'), ('BindReadOnlyPaths', f'{s.gate_dir}:{s.gate_dir}'),
                              ('ReadWritePaths', s.job),
                              ('WorkingDirectory', s.job), ('UMask', '0022')]) + job_env(s)


def uid_props(user):
    """A plain unit as that uid: no sandbox, so what it cannot reach is the uid's own wall."""
    return props([('User', user), ('Group', user)])


class Slots:
    def __init__(self, tmp):
        self.tmp = tmp
        self.rp = os.path.join(tmp, 'kit', 'bin', 'runner-pool')
        self.own = own_public()
        self.job_paths = os.path.join(tmp, 'job-paths.txt')
        self.resolv = os.path.join(tmp, 'resolv.conf')
        self.slice = {}

    def table_rejects(self, on):
        """Off: the table's input and forward rules flushed (its masquerade stays). On: the table as made, in one
        nft transaction."""
        if on:
            run('nft', '-f', '-', input=f'flush table inet {TABLE}\n' + table_rules())
        else:
            run('nft', '-f', '-', input=f'flush chain inet {TABLE} input\nflush chain inet {TABLE} forward\n')

    def tool(self, *args, check_=True):
        return run(self.rp, *args, check_=check_)

    def start(self, name):
        """A job: lease, the job unit (its ExecStopPost the wipe), docker-up."""
        s, n = pool.Slot(name), SLOTS[name]
        sl = self.tool('lease', name, '--job-unit', f'runner-pool-job@{name}.service', '--netns', f'rpproof-{n}',
                       '--class', 'proof', '--memory-mb', str(MEMORY_MB), '--cpu-percent', '200',
                       '--job-paths', self.job_paths, '--resolv', self.resolv, '--deny', *self.own).stdout.strip()
        self.slice[name] = sl
        unit(['/usr/bin/sleep', 'infinity'], job_props(s, n) + props([
            ('TimeoutStopSec', 'infinity'), ('ExecStopPost', f'+{self.rp} wipe {name}')]),
            slice_=sl, name=f'runner-pool-job@{name}.service', wait=False)
        r = self.tool('docker-up', name, check_=False)
        if r.returncode:
            j = run('journalctl', '--no-pager', '-n', '40', '-u', s.helper, check_=False).stdout
            raise Stop(f'docker-up {name}: {tail(r, 600)}\n{j}')
        return sl

    def job(self, name, *args, input=''):
        s = pool.Slot(name)
        return unit(args, job_props(s, SLOTS[name]), slice_=self.slice[name], input=input)

    def docker(self, name, *args, input=''):
        return self.job(name, '/usr/bin/docker', *args, input=input)

    def stop(self, name):
        return run('systemctl', 'stop', f'runner-pool-job@{name}.service', check_=False)


def cg(slice_):
    p = run('systemctl', 'show', '--property=ControlGroup', '--value', slice_).stdout.strip()
    return pool.CGROUP + p


def cgread(slice_, f):
    return open(f'{cg(slice_)}/{f}').read()


def oom_kills(slice_):
    m = re.search(r'^oom_kill (\d+)$', cgread(slice_, 'memory.events'), re.M)
    return int(m[1]) if m else 0


# ---- the walls -----------------------------------------------------------------------------------------------------

def gate_and_memory(S, name):
    sl = S.slice[name]
    r = S.docker(name, 'version', '--format', '{{.Server.APIVersion}} {{.Client.APIVersion}}')
    check(r.returncode == 0, f'{name}: the job reaches its Docker through the gate (API {r.stdout.strip()})'
          + ('' if r.returncode == 0 else f': {tail(r)}'))
    r = S.docker(name, 'pull', '-q', IMAGE)
    check(r.returncode == 0, f'{name}: image pull through the gate' + ('' if r.returncode == 0 else f': {tail(r)}'))
    mx, sw = cgread(sl, 'memory.max').strip(), cgread(sl, 'memory.swap.max').strip()
    check(mx == str(MEMORY_MB << 20) and sw == '0', f'{name}: slice {sl}: memory.max {mx}, memory.swap.max {sw}')
    allow = run('systemctl', 'show', '--property=IPAddressAllow', '--value', sl).stdout.split()
    check(sorted(allow) == sorted(pool.LOCALHOST.split()), f'{name}: slice allows only localhost ({" ".join(allow)})')
    # A container holding 300 MB: the slice's memory.current grows by it (the container is in the slice).
    before = int(cgread(sl, 'memory.current'))
    cmd = ['systemd-run', '--quiet', '--collect', '--service-type=exec', '--wait', '--pipe', f'--slice={sl}'] + \
        job_props(pool.Slot(name), SLOTS[name]) + ['--', '/usr/bin/docker', 'run', '--rm', '--name', 'hog', IMAGE,
                                                   'python', '-u', '-c', 'import signal; x = b"a" * (300 << 20); '
                                                   'print("ready", flush=True); signal.pause()']
    hog = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = hog.stdout.readline().strip()
    grown = (int(cgread(sl, 'memory.current')) - before) >> 20
    S.docker(name, 'rm', '-f', 'hog')
    hog.wait()
    check(line == 'ready' and grown >= 250, f'{name}: a container holding 300 MB counts in the slice '
          f'(memory.current grew {grown} MB; container said {line!r})')
    # Over the cap: the kernel's OOM killer acts in the slice, the container dies, its Docker lives on.
    k0 = oom_kills(sl)
    r = S.docker(name, 'run', '--rm', IMAGE, 'python', '-c', f'x = b"a" * ({MEMORY_MB * 2} << 20)')
    k1 = oom_kills(sl)
    alive = run('systemctl', 'is-active', pool.Slot(name).helper, check_=False).stdout.strip()
    again = S.docker(name, 'version', '--format', 'ok').returncode == 0
    check(r.returncode == 137 and k1 > k0 and alive == 'active' and again,
          f'{name}: a container over the slice\'s MemoryMax is OOM-killed in the slice (exit {r.returncode}, '
          f'slice oom_kill {k0} -> {k1}, helper {alive}, Docker answers after: {again})')


def network(S, name, targets):
    r = S.docker(name, 'run', '--rm', IMAGE, 'wget', '-q', '-T', '20', '-O', '/dev/null', 'https://github.com')
    check(r.returncode == 0, f'{name}: a container reaches the internet (https://github.com)'
          + ('' if r.returncode == 0 else f': {tail(r)}'))
    n = SLOTS[name]
    check(bool(targets), f'{name}: there are targets to try (a host address or gateway that answers)')
    port = targets[0].rsplit(':', 1)[1] if targets else ''
    # the slot's own link, and slirp4netns's gateway to the netns's loopback (only its DNS, 10.0.2.3, is allowed);
    # and the helper's own allowed ranges as real addresses outside (setup puts them on each slot's host link):
    # slirp4netns's real sockets live in the helper's cgroup, so only the job netns's blackhole routes stop them.
    ts = targets + [f'{NET}.{n}.1:{port}', f'10.0.2.2:{port}'] + [f'{a}:{port}' for a in HELPER_REAL] \
        if targets else []
    # Twice: with the netns's table, then with only the slice's and the units' IP lists (the table's reject rules
    # flushed, its masquerade kept), so neither wall passes on the other's work.
    for walls in ('all walls', 'the IP lists alone'):
        if walls != 'all walls':
            S.table_rejects(False)
        try:
            r = S.docker(name, 'run', '--rm', IMAGE, 'python', '-c', CONNECT, *ts)
        finally:
            S.table_rejects(True)
        got = dict(x.rsplit(' ', 1) for x in r.stdout.split('\n') if ' ' in x)
        for t in ts:
            check(t in got and got[t] != 'open', f'{name}: a container cannot reach {t}, {walls} '
                  f'({got.get(t, tail(r))})')


def refusals(S, name):
    s = pool.Slot(name)
    cases = [
        ('privileged', ['--privileged']),
        ('seccomp=unconfined', ['--security-opt', 'seccomp=unconfined']),
        ('apparmor=unconfined', ['--security-opt', 'apparmor=unconfined']),
        ('label=disable', ['--security-opt', 'label=disable']),
        ('systempaths=unconfined', ['--security-opt', 'systempaths=unconfined']),
        ('no-new-privileges=false', ['--security-opt', 'no-new-privileges=false']),
        ('cap-add SYS_ADMIN', ['--cap-add', 'SYS_ADMIN']),
        ('a /dev device', ['--device', '/dev/kmsg']),
        ('a device cgroup rule', ['--device-cgroup-rule', 'c 1:11 rwm']),
        ('a GPU request', ['--gpus', 'all']),
        ('host ipc', ['--ipc', 'host']),
        ('host pid', ['--pid', 'host']),
        ('host net', ['--network', 'host']),
        ('host userns', ['--userns', 'host']),
        ('host uts', ['--uts', 'host']),
        ('host cgroupns', ['--cgroupns', 'host']),
        ('a bind of /', ['-v', '/:/host']),
        ('a bind of /etc', ['-v', '/etc:/x']),
        ('a mount of /etc', ['--mount', 'type=bind,src=/etc,dst=/x']),
        ('a bind of dockerd\'s data-root', ['-v', f'{s.data}:/x']),
        ('a sysctl', ['--sysctl', 'net.ipv4.ip_unprivileged_port_start=0']),
        ('a cgroup parent', ['--cgroup-parent', 'escape']),
        ('a runtime', ['--runtime', 'runc']),
        ('oom-kill-disable', ['--oom-kill-disable']),
        ('pids-limit -1', ['--pids-limit', '-1']),
    ]
    for what, args in cases:
        r = S.docker(name, 'run', '--rm', *args, IMAGE, 'true')
        check(r.returncode != 0 and REFUSED in r.stderr, f'{name}: refused: run with {what}'
              + ('' if REFUSED in r.stderr else f' (exit {r.returncode}: {tail(r)})'))
    r = S.docker(name, 'volume', 'create', '--driver', 'local', '--opt', 'type=none', '--opt', 'o=bind',
                 '--opt', 'device=/etc', 'rpproof-bind')
    check(r.returncode != 0 and REFUSED in r.stderr, f'{name}: refused: a volume with driver_opts bind'
          + ('' if REFUSED in r.stderr else f' ({tail(r)})'))
    for what, args in (('a macvlan network', ['-d', 'macvlan']),
                       ('a network with driver options', ['-o', 'com.docker.network.bridge.name=rpproof0'])):
        r = S.docker(name, 'network', 'create', *args, 'rpproof-net')
        check(r.returncode != 0 and REFUSED in r.stderr, f'{name}: refused: {what}'
              + ('' if REFUSED in r.stderr else f' ({tail(r)})'))
    # exec --privileged into a running container (a plain exec works).
    r = S.docker(name, 'run', '-d', '--name', 'ex', IMAGE, 'python', '-c', 'import signal; signal.pause()')
    if check(r.returncode == 0, f'{name}: a detached container starts' + ('' if r.returncode == 0 else f': {tail(r)}')):
        r = S.docker(name, 'exec', '--privileged', 'ex', 'true')
        check(r.returncode != 0 and REFUSED in r.stderr, f'{name}: refused: exec --privileged'
              + ('' if REFUSED in r.stderr else f' ({tail(r)})'))
        r = S.docker(name, 'exec', 'ex', 'true')
        check(r.returncode == 0, f'{name}: a plain exec works' + ('' if r.returncode == 0 else f': {tail(r)}'))
        r = S.docker(name, 'top', 'ex')
        check(r.returncode == 0, f'{name}: container top works' + ('' if r.returncode == 0 else f': {tail(r)}'))
        cid = S.docker(name, 'inspect', '--format', '{{.Id}}', 'ex').stdout.strip()
        own = f'{cg(pool.Slot(name).helper)}/{cid}'
        procs = open(f'{own}/cgroup.procs').read().split() if cid and os.path.isdir(own) else []
        check(bool(procs), f'{name}: the container has its own cgroup under its Docker\'s, in the slice '
              f'({len(procs)} processes in .../{cid[:12]})')
        r = S.docker(name, 'cp', 'ex:/etc/hostname', '-')
        check(r.returncode != 0 and REFUSED in r.stderr, f'{name}: refused: docker cp (archive endpoints)'
              + ('' if REFUSED in r.stderr else f' ({tail(r)})'))
    S.docker(name, 'rm', '-f', 'ex')
    # Builds: BuildKit's entitlements (the gate passes /grpc on unparsed; dockerd's daemon.json refuses them).
    ctx = f'{s.job}/insecure'
    for what, allow, run_ in (('security.insecure', 'security.insecure', 'RUN --security=insecure true'),
                              ('network.host', 'network.host', 'RUN --network=host true')):
        r = S.job(name, '/bin/sh', '-c', f'mkdir -p {ctx} && printf "FROM {IMAGE}\\n{run_}\\n" > {ctx}/Dockerfile && '
                  f'docker buildx build --allow {allow} {ctx}')
        out = r.stdout + r.stderr
        # dockerd's own refusal, never the gate's: the gate passes /grpc on, so only daemon.json can refuse it here.
        check(r.returncode != 0 and REFUSED not in out
              and re.search(rf'granting entitlement {re.escape(what)} is not allowed by build daemon', out),
              f'{name}: refused: a build with {what} ({tail(r, 200)})')
    # Raw requests: what the CLI never sends (a field the gate does not know, a key twice, a lower-case key Go would
    # still read, endpoints off the list).
    sock = s.gate_sock
    raw = [
        ('an unknown field', 'POST', '/v1.47/containers/create', '{"Image":"%s","HostConfig":{"Bogus":true}}' % IMAGE),
        ('a duplicate key', 'POST', '/v1.47/containers/create', '{"Image":"%s","Image":"%s"}' % (IMAGE, IMAGE)),
        ('a lower-case privileged key', 'POST', '/v1.47/containers/create',
         '{"Image":"%s","HostConfig":{"privileged":true}}' % IMAGE),
        ('a classic build with network host', 'POST', '/v1.47/build?networkmode=host', None),
        ('plugins', 'GET', '/v1.47/plugins', None), ('swarm', 'GET', '/v1.47/swarm', None),
        ('secrets', 'GET', '/v1.47/secrets', None), ('configs', 'GET', '/v1.47/configs', None),
        ('container prune', 'POST', '/v1.47/containers/prune', None),
        ('system df', 'GET', '/v1.47/system/df', None),
        ('a path with ..', 'GET', '/v1.47/containers/../plugins', None),
    ]
    for what, method, path, body in raw:
        args = ['/usr/bin/curl', '-s', '--path-as-is', '-w', '\\n%{http_code}', '--unix-socket',
                sock, '-X', method, f'http://docker{path}']
        if body:
            args += ['-H', 'Content-Type: application/json', '--data-binary', body]
        elif method == 'POST':
            args += ['-H', 'Content-Type: application/x-tar', '--data-binary', '']
        r = S.job(name, *args)
        code = r.stdout.rsplit('\n', 1)[-1]
        check(code == '403' and REFUSED in r.stdout, f'{name}: refused: raw {what} ({code})')


def positive(S, name):
    s = pool.Slot(name)
    r = S.job(name, '/bin/sh', '-c', f'mkdir -p ctx compose && echo hello > ctx/hello && cat > ctx/probe.py && '
              f'printf "FROM {IMAGE}\\nCOPY hello /hello\\nRUN cat /hello\\n" > ctx/Dockerfile', input=SYSCALLS)
    check(r.returncode == 0, f'{name}: the job writes its folder' + ('' if r.returncode == 0 else f': {tail(r)}'))
    r = S.docker(name, 'run', '--rm', '-v', f'{s.job}/ctx:/ctx:ro', IMAGE, 'cat', '/ctx/hello')
    check(r.stdout.strip() == 'hello', f'{name}: a bind of the job folder works ({tail(r, 120)})')
    r = S.docker(name, 'buildx', 'build', '-q', '-t', 'rpproof:1', f'{s.job}/ctx')
    check(r.returncode == 0, f'{name}: a plain BuildKit build works' + ('' if r.returncode == 0 else f': {tail(r)}'))
    # C6: the default seccomp profile, which no job can turn off.
    r = S.docker(name, 'run', '--rm', '-v', f'{s.job}/ctx:/ctx:ro', IMAGE, 'python', '/ctx/probe.py')
    got = dict(x.split(' ', 1) for x in r.stdout.strip().split('\n') if ' ' in x)
    # Refused by the seccomp profile (EPERM), not missing from this kernel (ENOSYS, EAFNOSUPPORT).
    for k in ('keyctl', 'add_key', 'io_uring_setup', 'AF_VSOCK'):
        check(got.get(k, '') in ('fails (errno 1)', 'fails (Operation not permitted)'),
              f'{name}: {k} in a container {got.get(k, tail(r))}')
    # Docker Compose through the gate: up --wait, ps, top, port, a container reaching another by name on the
    # project's own network, and down -v.
    S.job(name, '/bin/sh', '-c', 'cat > compose/compose.yaml', input=COMPOSE)
    dc = ['compose', '--project-directory', f'{s.job}/compose', '-p', 'rpproof']
    r = S.docker(name, *dc, 'up', '--wait', '--quiet-pull')
    check(r.returncode == 0, f'{name}: compose up --wait' + ('' if r.returncode == 0 else f': {tail(r, 600)}'))
    r = S.docker(name, *dc, 'ps', '-aq')
    check(r.returncode == 0 and len(r.stdout.split()) == 2, f'{name}: compose ps -aq ({len(r.stdout.split())} ids)'
          + ('' if r.returncode == 0 else f': {tail(r)}'))
    r = S.docker(name, *dc, 'top')
    check(r.returncode == 0, f'{name}: compose top' + ('' if r.returncode == 0 else f': {tail(r)}'))
    r = S.docker(name, *dc, 'port', 'web', '8000')
    check(r.returncode == 0 and ':' in r.stdout, f'{name}: compose port ({tail(r, 80)})')
    r = S.docker(name, *dc, 'logs', 'check')
    check('reached web' in r.stdout, f'{name}: a container reaches another on its compose network ({tail(r, 120)})')
    r = S.docker(name, *dc, 'down', '-v')
    check(r.returncode == 0, f'{name}: compose down -v' + ('' if r.returncode == 0 else f': {tail(r)}'))
    left = S.docker(name, 'ps', '-aq').stdout.split() + S.docker(name, 'volume', 'ls', '-q').stdout.split() + \
        [x for x in S.docker(name, 'network', 'ls', '--format', '{{.Name}}').stdout.split()
         if x not in ('bridge', 'host', 'none')]
    check(not left, f'{name}: compose down -v left nothing ({" ".join(left)})')
    # nosymfollow on Docker's view of the job folder: a symlink there (to its Docker's own /run or data, or a path
    # through one) is never followed into a bind; a real subfolder binds (the control above).
    r = S.job(name, '/bin/sh', '-c', f'ln -sfn {s.drun} to-drun && ln -sfn {s.data} to-data')
    check(r.returncode == 0, f'{name}: the job makes symlinks to its Docker\'s folders'
          + ('' if r.returncode == 0 else f': {tail(r)}'))
    for src in (f'{s.job}/to-drun', f'{s.job}/to-data', f'{s.job}/to-drun/docker.sock'):
        for how in (['-v', f'{src}:/x'], ['--mount', f'type=bind,src={src},dst=/x']):
            r = S.docker(name, 'run', '--rm', *how, IMAGE, 'ls', '-la', '/x')
            out = r.stdout + r.stderr
            check(r.returncode != 0 and 'docker.sock' not in r.stdout and 'overlay' not in r.stdout,
                  f'{name}: a bind of {src.rsplit("/", 2)[-2:]} with {how[0]} does not follow the symlink '
                  f'(exit {r.returncode}: {" ".join(out.split())[-160:]})')


def uid_walls(S, name):
    s = pool.Slot(name)
    juid, jgid, duid, dgid = s.ids()
    ranges = pool.subid_range(pool.SUBUID, s, duid) + pool.subid_range(pool.SUBGID, s, duid)
    # In the job's sandbox (ProtectProc=invisible): no process of the -d uid or its range is in view.
    r = S.job(name, '/usr/bin/python3', '-I', '-c', PROCS, *map(str, ranges + (duid, dgid, duid, dgid)))
    check(r.returncode == 0 and not r.stdout.strip(),
          f'{name}: the job sees no process of the -d uid or its range ({r.stdout.strip()[:300] or tail(r)})')
    # As the bare job uid (no sandbox at all): dockerd's socket, data-root and process stay closed.
    pid = run('systemctl', 'show', '--property=MainPID', '--value', s.helper).stdout.strip()
    r = unit(['/usr/bin/python3', '-I', '-c', REACH, 'sock', f'{s.drun}/docker.sock', 'dir', s.data, 'dir', s.drun,
              'file', f'/proc/{pid}/environ', 'dir', f'/proc/{pid}/root/'], uid_props(s.user))
    got = dict(x.rsplit(' ', 1) for x in r.stdout.strip().split('\n') if ' ' in x)
    for p in (f'{s.drun}/docker.sock', s.data, s.drun, f'/proc/{pid}/environ', f'/proc/{pid}/root/'):
        check(got.get(p, 'open') != 'open', f'{name}: the job uid (no sandbox) cannot reach {p} ({got.get(p)})')


def isolation(S, a, b):
    sa, sb = pool.Slot(a), pool.Slot(b)
    r = S.docker(b, 'run', '-d', '--name', 'only-b', IMAGE, 'python', '-c', 'import signal; signal.pause()')
    check(r.returncode == 0, f'{b}: a container of its own runs' + ('' if r.returncode == 0 else f': {tail(r)}'))
    r = S.docker(a, 'ps', '-a', '--format', '{{.Names}}')
    check(r.returncode == 0 and 'only-b' not in r.stdout.split(), f'{a}: does not see {b}\'s containers')
    r = S.docker(a, 'inspect', 'only-b')
    check(r.returncode != 0 and (REFUSED in r.stderr or 'No such' in r.stderr),
          f'{a}: cannot inspect {b}\'s container ({tail(r)})')
    r = S.docker(a, 'run', '--rm', '-v', f'{sb.job}:/x', IMAGE, 'true')
    check(r.returncode != 0 and REFUSED in r.stderr, f'{a}: refused: a bind of {b}\'s job folder')
    r = unit(['/usr/bin/python3', '-I', '-c', REACH, 'dir', sb.job, 'sock', sb.gate_sock, 'dir', sb.data,
              'dir', sb.run], uid_props(sa.user))
    got = dict(x.rsplit(' ', 1) for x in r.stdout.strip().split('\n') if ' ' in x)
    for p in (sb.job, sb.gate_sock, sb.data, sb.run):
        check(got.get(p, 'open') != 'open', f'{a}: its job uid cannot reach {b}\'s {p} ({got.get(p)})')
    S.docker(b, 'rm', '-f', 'only-b')


def plant_keys(S, name, user):
    """A process in the slice that holds keys of user's: the wipe must kill it and leave no key."""
    cmd = ['systemd-run', '--quiet', '--collect', '--service-type=exec', '--wait', '--pipe',
           f'--slice={S.slice[name]}'] + uid_props(user) + ['--', '/usr/bin/python3', '-I', '-c', PLANT]
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ids = p.stdout.readline().split()
    check(len(ids) == 5 and all(int(x) > 0 for x in ids), f'{name}: keys planted as {user} '
          f'(user, persistent and session keyrings) by a process in the slice ({" ".join(ids)})')
    return p


def left_after_wipe(S, name):
    s = pool.Slot(name)
    juid, jgid, duid, dgid = s.ids()
    ranges = pool.subid_range(pool.SUBUID, s, duid) + pool.subid_range(pool.SUBGID, s, duid)
    r = run('/usr/bin/python3', '-I', '-c', PROCS, *map(str, ranges + (juid, jgid, duid, dgid)))
    left = r.stdout.strip().split('\n') if r.stdout.strip() else []
    check(r.returncode == 0 and not left, f'{name}: after the wipe no process of the job uid, the -d uid or its subuid '
          f'range ({"; ".join(left[:5]) or r.stderr.strip()[-200:]})')
    gone = [p for p in (s.job, s.run, s.gate_dir, s.drun, s.data, s.view, s.gate_view, s.lease) if os.path.lexists(p)]
    check(not gone, f'{name}: after the wipe its folders are gone ({" ".join(gone)})')
    m = pool.mounts_under([s.state, s.job, s.run, s.gate_dir, s.drun, s.data])
    check(not m, f'{name}: after the wipe nothing is mounted in its places ({" ".join(m)})')
    for uid, gid in ((juid, jgid), (duid, dgid)):
        kr = pool.keyctl_as(uid, gid, pool.READ_KEYS)
        text = kr.stdout
        live = [x for x in text.split('\n') if 'rpproof' in x and not set(x.split()[1]) & set('RDi')] \
            if text else []
        check(kr.returncode == 0 and not live and not pool.key_findings(text, uid),
              f'{name}: after the wipe uid {uid} has no key left (user, persistent or session; '
              f'{len(live)} planted ones live' + ('' if kr.returncode == 0 else f'; the key read failed: {tail(kr)}')
              + ')')
    found = pool.scan(s)
    check(not found, f'{name}: the scan finds nothing ({"; ".join(found[:5])})')
    path = cg(S.slice[name])
    st = pool.memory_stat(path) if path != pool.CGROUP and os.path.isdir(path) else {}   # a gone slice holds nothing
    left = st.get('file', 0) + st.get('shmem', 0) + st.get('slab_reclaimable', 0)
    check(left <= pool.LEFT_MEMORY_MB << 20, f'{name}: after the wipe its slice holds little cache or slab for the '
          f'next job ({left >> 20} MB, slab {st.get("slab_reclaimable", 0) >> 20} MB)')
    units = [u for u in (s.helper, s.gate, s.gate_socket, f'runner-pool-job@{name}.service')
             if run('systemctl', 'is-active', u, check_=False).stdout.strip() not in ('inactive', 'failed')]
    check(not units, f'{name}: after the wipe its units are stopped ({" ".join(units)})')


def status(S, name):
    return S.tool('status', name).stdout.split()[-1]


# ---- setup and cleanup ---------------------------------------------------------------------------------------------

def refuse_old_parts():
    parts = [p for p in (pool.RUN, pool.LIB) if os.path.lexists(p)]
    parts += ['user ' + p.pw_name for p in pwd.getpwall() if p.pw_name.startswith('rp-')]
    parts += ['unit ' + u for u in listed('runner-pool*', 'rpproof*')]
    parts += ['netns ' + x.split()[0] for x in run('ip', 'netns', 'list').stdout.split('\n') if x.startswith('rpproof')]
    parts += ['link ' + x for x in re.findall(r'^\d+: (rpph\d+)', run('ip', '-o', 'link').stdout, re.M)]
    if run('nft', 'list', 'table', 'inet', TABLE, check_=False).returncode == 0:
        parts.append(f'nft table inet {TABLE}')
    if f'{NET}.' in run('ip', '-4', '-o', 'addr').stdout + run('ip', '-4', 'route').stdout:
        parts.append(f'{NET}.0.0/16 is in use here')
    for name in SLOTS:
        s = pool.Slot(name)
        for f in (pool.SUBUID, pool.SUBGID):
            if re.search(rf'^{re.escape(s.duser)}:', pool.read_text(f), re.M):
                parts.append(f'{f}: {s.duser}')
    if parts:
        raise Stop('this host has runner-pool parts (a pool, or a run of this proof that stopped half-way: '
                   'undo them by hand first): ' + ', '.join(parts))


class Host:
    def __init__(self):
        self.tmp = None
        self.forward = open('/proc/sys/net/ipv4/ip_forward').read().strip()
        self.nets, self.iptables, self.listener, self.made_roots = [], [], None, False
        self.strays = []
        # runner.slice is the parent of every runner-pool slice; it may be there for others (refuse_old_parts
        # refuses any runner-pool slice, so those are all the proof's own).
        self.runner_slice = run('systemctl', 'is-active', 'runner.slice', check_=False).stdout.strip() == 'active'

    def setup(self):
        # Not in /tmp or /var/tmp: the job unit's ExecStopPost (the wipe) runs in the job's mount namespace, where
        # those are the job's own empty ones, so the kit must sit where the job's view shows it (as an installed
        # kit under /usr does).
        self.tmp = tempfile.mkdtemp(prefix='runner-pool-proof.', dir='/var/lib')
        os.chmod(self.tmp, 0o711)
        kit = os.path.join(self.tmp, 'kit')
        os.mkdir(kit, 0o755)
        for d in ('lib', 'bin'):
            shutil.copytree(os.path.join(KIT, d), os.path.join(kit, d),
                            ignore=shutil.ignore_patterns('__pycache__'))
        for root, dirs, files in os.walk(kit):
            os.chmod(root, 0o755)
            for f in files:
                os.chmod(os.path.join(root, f), 0o755 if root.endswith('/bin') else 0o644)
        shutil.copy(JOB_PATHS, os.path.join(self.tmp, 'job-paths.txt'))
        os.chmod(os.path.join(self.tmp, 'job-paths.txt'), 0o644)
        with open(os.path.join(self.tmp, 'resolv.conf'), 'w') as f:
            f.write('nameserver 1.1.1.1\nnameserver 8.8.8.8\n')
        os.chmod(os.path.join(self.tmp, 'resolv.conf'), 0o644)
        self.made_roots = True
        run('nft', '-f', '-', input=table_rules())
        for name, n in SLOTS.items():
            ns, host, peer = f'rpproof-{n}', f'rpph{n}', f'rppp{n}'
            run('ip', 'netns', 'add', ns)
            self.nets.append(n)
            run('ip', 'link', 'add', host, 'type', 'veth', 'peer', 'name', peer, 'netns', ns)
            run('ip', 'addr', 'add', f'{NET}.{n}.1/30', 'dev', host)
            for a in HELPER_REAL:
                run('ip', 'addr', 'add', f'{a}/32', 'dev', host)
            run('ip', 'link', 'set', host, 'up')
            run('ip', '-n', ns, 'addr', 'add', f'{NET}.{n}.2/30', 'dev', peer)
            run('ip', '-n', ns, 'link', 'set', peer, 'up')
            run('ip', '-n', ns, 'link', 'set', 'lo', 'up')
            run('ip', '-n', ns, 'route', 'add', 'default', 'via', f'{NET}.{n}.1')
        if shutil.which('iptables'):
            for rule in (['-i', 'rpph+', '-j', 'ACCEPT'],
                         ['-o', 'rpph+', '-m', 'conntrack', '--ctstate', 'RELATED,ESTABLISHED', '-j', 'ACCEPT']):
                run('iptables', '-w', '60', '-I', 'FORWARD', '1', *rule)
                self.iptables.append(rule)
        run('sysctl', '-qw', 'net.ipv4.ip_forward=1')
        ls = socket.socket()
        ls.bind(('0.0.0.0', 0))
        ls.listen(64)
        self.listener = ls

        def serve():
            while True:
                try:
                    ls.accept()[0].close()
                except OSError:
                    return
        threading.Thread(target=serve, daemon=True).start()
        return ls.getsockname()[1]

    def step(self, what, fn, *a):
        try:
            fn(*a)
        except Exception as e:  # every cleanup step runs; the failed ones are named at the end
            cleanup_failed.append(f'{what}: {e}')

    def cleanup(self):
        if self.listener:
            self.listener.close()
        strays = listed(*self.strays) if self.strays else []   # a stray that already ended is not loaded
        for u in strays:
            self.step(f'stop {u}', run, 'systemctl', 'stop', u)
        # The job units first: their ExecStopPost wipe stops the helper and the gate (stopping those alongside
        # cancels each other's jobs). Then whatever is left, in one call, then the slices, deepest first.
        for pattern in ('runner-pool-job@*.service', 'runner-pool*.service runner-pool*.socket', 'runner-pool*.slice'):
            units = sorted(set(listed(*pattern.split())), key=lambda u: (-u.count('-'), u))
            if units:
                self.step('stop ' + ' '.join(units), run, 'systemctl', 'stop', *units)
                run('systemctl', 'reset-failed', *units, check_=False)
        for name in SLOTS:
            s = pool.Slot(name)
            try:
                juid, jgid, duid, dgid = s.ids()
            except pool.PoolError:
                continue
            # Whatever the proof's own checks did not get to (it ran slot-remove when it got that far).
            for u in (s.user, s.duser):
                run('pkill', '-KILL', '-u', u, check_=False)
            self.step(f'unmount {name}', unmount_all, [s.state, s.job, s.run, s.gate_dir, s.drun, s.data])
            self.step(f'subids {name}', pool.drop_subids, s)
            for u in (s.duser, s.user):
                self.step(f'userdel {u}', run, 'userdel', '--', u)
            for p in (pool.RUN + '/.state/' + name + '/slice',):
                sl = pool.read_text(p).strip()
                if sl:
                    self.step(f'revert {sl}', run, 'systemctl', 'revert', sl)
        for f in ('/var/tmp/rpproof-left',):
            if os.path.lexists(f):
                self.step(f'rm {f}', os.unlink, f)
        if self.made_roots:
            for d in (pool.RUN, pool.LIB):
                if os.path.lexists(d):
                    self.step(f'rm {d}', remove_tree, d)
        for rule in self.iptables:
            self.step('iptables -D FORWARD ' + ' '.join(rule), run, 'iptables', '-w', '60', '-D', 'FORWARD', *rule)
        for n in self.nets:
            self.step(f'netns rpproof-{n}', run, 'ip', 'netns', 'del', f'rpproof-{n}')
            if run('ip', 'link', 'show', f'rpph{n}', check_=False).returncode == 0:
                self.step(f'link rpph{n}', run, 'ip', 'link', 'del', f'rpph{n}')
        if run('nft', 'list', 'table', 'inet', TABLE, check_=False).returncode == 0:
            self.step(f'nft table {TABLE}', run, 'nft', 'delete', 'table', 'inet', TABLE)
        self.step('ip_forward', run, 'sysctl', '-qw', f'net.ipv4.ip_forward={self.forward}')
        if not self.runner_slice:
            self.step('stop runner.slice', run, 'systemctl', 'stop', 'runner.slice')
        left = listed('runner-pool*', 'rpproof*')
        if left:
            cleanup_failed.append('units left: ' + ' '.join(left))
        if self.tmp:
            self.step(f'rm {self.tmp}', remove_tree, self.tmp)


def listed(*patterns):
    """The loaded units matching the patterns (a unit gone after an earlier stop is not listed)."""
    out = run('systemctl', 'list-units', '--all', '--plain', '--no-legend', *patterns).stdout
    return [x.split()[0] for x in out.split('\n') if x.strip()]


def unmount_all(places):
    ev = []
    pool.unmount(places, ev)
    if ev:
        raise Stop('; '.join(ev))


def remove_tree(path):
    """Guarded: an absolute path of this proof's, nothing mounted in it, on its own file system only."""
    ours = path in (pool.RUN, pool.LIB) or path.startswith(('/var/lib/runner-pool-proof.', pool.RUN + '/',
                                                             pool.LIB + '/'))
    if not ours or '/../' in path + '/' or pool.mounts_under([path]):
        raise Stop(f'refused to remove {path!r}')
    shutil.rmtree(path)


def table_rules():
    """The proof's stand-in for the launcher's table (its rules for the slots' links)."""
    priv = ', '.join(pool.PRIVATE4.split())
    return f'''table inet {TABLE} {{
  set private4 {{
    type ipv4_addr; flags interval
    elements = {{ {priv} }}
  }}
  chain input {{
    type filter hook input priority -10; policy accept;
    iifname "rpph*" counter reject with icmpx admin-prohibited
  }}
  chain forward {{
    type filter hook forward priority -10; policy accept;
    iifname "rpph*" ip daddr @private4 counter reject with icmpx admin-prohibited
    iifname "rpph*" meta nfproto ipv6 counter drop
    oifname "rpph*" ct state != {{ established, related }} counter drop
  }}
  chain postrouting {{
    type nat hook postrouting priority 100; policy accept;
    ip saddr {NET}.0.0/16 oifname != "rpph*" masquerade
  }}
}}
'''


def own_public():
    """This host's own IPv4 addresses outside PRIVATE4: what lease --deny adds to the slice (the launcher's
    own_address)."""
    import ipaddress
    nets = [ipaddress.IPv4Network(x) for x in pool.PRIVATE4.split()]
    out = run('ip', '-4', '-o', 'addr', 'show', 'scope', 'global').stdout
    return [a for a in re.findall(r'inet (\d+\.\d+\.\d+\.\d+)/', out)
            if not any(ipaddress.IPv4Address(a) in n for n in nets)]


def targets_from_host(port, extra):
    own = re.findall(r'inet (\d+\.\d+\.\d+\.\d+)/', run('ip', '-4', '-o', 'addr', 'show', 'scope', 'global').stdout)
    ts = [f'{a}:{port}' for a in own if not a.startswith(f'{NET}.') and a not in HELPER_REAL]
    gw = re.search(r'default via (\d+\.\d+\.\d+\.\d+)', run('ip', '-4', 'route', 'show', 'default').stdout)
    if gw:
        for p in (53, 80, 443, 445):
            try:
                socket.create_connection((gw[1], p), timeout=2).close()
                ts.append(f'{gw[1]}:{p}')
                break
            except OSError:
                pass
    ts += extra
    r = run('/usr/bin/python3', '-I', '-c', CONNECT, *ts)
    ok = [t for t in ts if f'{t} open' in r.stdout.split('\n')]
    for t in ts:
        if t not in ok:
            check(False, f'{t}: not tried (it does not answer from this host either)')
    return ok


def main(argv):
    if os.geteuid() != 0:
        print('runner-pool-proof: run it as root (sudo)', file=sys.stderr)
        return 2
    for c in ('docker', 'dockerd-rootless.sh', 'rootlesskit', 'newuidmap', 'newgidmap', 'nft', 'ip', 'curl',
              'systemd-run', 'useradd'):
        if not shutil.which(c, path='/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'):
            print(f'runner-pool-proof: {c} is missing', file=sys.stderr)
            return 2
    host = Host()
    try:
        refuse_old_parts()
        print(f'kernel {platform.release()} {platform.machine()}; '
              f'{run("systemctl", "--version").stdout.split(chr(10))[0]}; '
              f'{run("docker", "--version").stdout.strip()}', flush=True)
        port = host.setup()
        S = Slots(host.tmp)
        targets = targets_from_host(port, argv)
        print(f'must be closed from a container: {" ".join(targets)} and each slot\'s own link', flush=True)
        names = list(SLOTS)
        for name in names:
            S.tool('slot-add', name)
            s = pool.Slot(name)
            juid, jgid, duid, dgid = s.ids()
            lines = [x for f in (pool.SUBUID, pool.SUBGID) for x in pool.read_text(f).split('\n')
                     if x.startswith(s.duser + ':') or x.startswith(s.user + ':')]
            want = f'{s.duser}:{pool.subid_start(duid)}:{pool.SUBID_COUNT}'
            check(lines == [want, want], f'{name}: one subuid and one subgid line, the -d user\'s only ({want})')
            before = pool.read_text(pool.SUBUID) + pool.read_text(pool.SUBGID)
            S.tool('slot-add', name)
            check(pool.read_text(pool.SUBUID) + pool.read_text(pool.SUBGID) == before,
                  f'{name}: slot-add again changes nothing')
            check(not os.path.lexists(f'{pool.LINGER_DIR}/{s.user}') and
                  not os.path.lexists(f'{pool.LINGER_DIR}/{s.duser}'), f'{name}: neither user lingers')
        for name in names:
            S.start(name)
            check(True, f'{name}: leased, job unit, helper and gate up (slice {S.slice[name]})')
        for name in names:
            gate_and_memory(S, name)
        for name in names:
            network(S, name, targets)
        refusals(S, names[0])
        positive(S, names[0])
        uid_walls(S, names[0])
        isolation(S, names[0], names[1])
        isolation(S, names[1], names[0])

        # The wipe as the job unit's ExecStopPost: keys planted by processes in the slice, as either uid.
        a, b = names
        sa = pool.Slot(a)
        holders = [plant_keys(S, a, sa.user), plant_keys(S, a, sa.duser)]
        juid, jgid, duid, dgid = sa.ids()
        seen = pool.key_findings(pool.keyctl_as(duid, dgid, pool.READ_KEYS).stdout, duid)
        check(seen, f'{a}: the scan sees the planted keys before the wipe ({len(seen)} findings)')
        S.stop(a)
        for h in holders:
            h.wait()
        check(status(S, a) == 'clean', f'{a}: the job unit\'s stop ran the wipe: {status(S, a)}')
        left_after_wipe(S, a)
        # Runs again: a second job on the wiped slot.
        S.start(a)
        r = S.docker(a, 'run', '--rm', IMAGE, 'true')
        check(r.returncode == 0, f'{a}: a second job on the wiped slot runs a container'
              + ('' if r.returncode == 0 else f': {tail(r)}'))
        S.stop(a)
        check(status(S, a) == 'clean', f'{a}: wiped clean after its second job')

        # Something the wipe cannot clear (a process of the job uid outside the slice, a file of the -d uid in
        # /var/tmp): quarantine, no lease; once gone, unquarantine.
        sb = pool.Slot(b)
        host.strays.append('rpproof-stray.service')
        unit(['/usr/bin/sleep', 'infinity'], uid_props(sb.user), name='rpproof-stray.service', wait=False)
        unit(['/usr/bin/touch', '/var/tmp/rpproof-left'], uid_props(sb.duser))
        S.stop(b)
        ev = pool.read_text(f'{sb.quarantine}/evidence.txt')
        check(status(S, b) == 'quarantined' and 'rpproof-left' in ev and 'process' in ev,
              f'{b}: a leftover process and file: quarantined, with both in the evidence ({status(S, b)})')
        r = S.tool('lease', b, '--job-unit', f'runner-pool-job@{b}.service', '--netns', 'rpproof-2', '--class',
                   'proof', '--memory-mb', str(MEMORY_MB), '--cpu-percent', '200', '--job-paths', S.job_paths,
                   '--resolv', S.resolv, check_=False)
        check(r.returncode != 0 and 'quarantined' in r.stderr, f'{b}: a quarantined slot is not leased')
        run('systemctl', 'stop', 'rpproof-stray.service')
        os.unlink('/var/tmp/rpproof-left')
        r = S.tool('unquarantine', b, check_=False)
        check(r.returncode == 0 and status(S, b) == 'clean', f'{b}: unquarantine wipes, scans and clears it '
              f'({status(S, b)})')

        # A wipe that stopped half-way (its mark is left): the next wipe quarantines.
        open(f'{sa.state}/wiping', 'w').close()
        r = S.tool('wipe', a, check_=False)
        check(r.returncode == 1 and status(S, a) == 'quarantined', f'{a}: a wipe mark left by a wipe that stopped '
              f'half-way: quarantined ({status(S, a)})')
        S.tool('unquarantine', a)
        # A stale folder of the slot's (old state): lease refuses and wipes what it met; a wipe again changes nothing.
        os.mkdir(sa.run)
        r = S.tool('lease', a, '--job-unit', f'runner-pool-job@{a}.service', '--netns', 'rpproof-1', '--class',
                   'proof', '--memory-mb', str(MEMORY_MB), '--cpu-percent', '200', '--job-paths', S.job_paths,
                   '--resolv', S.resolv, check_=False)
        st = status(S, a)
        check(r.returncode != 0 and 'is there already' in r.stderr and st == 'clean' and not os.path.lexists(sa.run)
              and not os.path.lexists(sa.lease), f'{a}: a stale /run folder: lease refused, its wipe removed the '
              f'folder, no lease ({st})')
        r = S.tool('wipe', a, check_=False)
        check(r.returncode == 0 and status(S, a) == 'clean', f'{a}: a wipe again changes nothing ({status(S, a)})')
        # Two verbs on one slot at once: the second is refused at once and changes nothing (never waits).
        fd = os.open(f'{pool.RUN}/.locks/{a}', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = S.tool('wipe', a, check_=False)
        finally:
            os.close(fd)
        check(r.returncode == 1 and 'busy' in r.stderr and status(S, a) == 'clean',
              f'{a}: a wipe while another verb holds the slot: refused, nothing changed ({tail(r, 160)})')

        for name in names:
            s = pool.Slot(name)
            sl = S.slice[name]
            S.tool('slot-remove', name)
            left = [u for u in (s.user, s.duser) if u in {p.pw_name for p in pwd.getpwall()}]
            left += [f for f in (pool.SUBUID, pool.SUBGID) if s.duser + ':' in pool.read_text(f)]
            left += [p for p in (s.state, f'/run/systemd/system.control/{sl}.d') if os.path.lexists(p)]
            check(not left, f'{name}: slot-remove leaves no user, subid line, state or slice setting ({left})')
    except Stop as e:
        check(False, f'stopped: {e}')
    except KeyboardInterrupt:
        check(False, 'interrupted')
    finally:
        host.cleanup()
    if cleanup_failed:
        print('runner-pool-proof: cleanup steps that failed (undo them by hand): ' + '; '.join(cleanup_failed),
              file=sys.stderr)
    bad = results.count(False) + bool(cleanup_failed)
    print(f'runner-pool-proof: {"PASSED" if not bad and results else "FAILED"} ({results.count(True)} ok, '
          f'{results.count(False)} failed{", cleanup failed" if cleanup_failed else ""})')
    return 0 if not bad and results else 1


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    sys.exit(main(sys.argv[1:]))
