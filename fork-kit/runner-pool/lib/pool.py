"""runner-pool: slots, their Docker helper and gate, the per-job slice, and the wipe, scan and quarantine (design J0:
C, F1, W, B4, B8, C7). Root only; Linux with systemd and cgroup v2. Standard library only.

A slot `<repo>-<N>` has two users made here: `rp-<slot>` (the job's) and `rp-<slot>-d` (owns dockerd, its files and
its processes; a member of the job's group, so dockerd can read the job folder). Its places:

  /run/runner-pool/<slot>             the job's /run folder (0700, job user): XDG_RUNTIME_DIR, the gate's docker.sock
  /run/runner-pool/<slot>-d           the -d user's (0700): dockerd's own socket, rootlesskit's state, its HOME
  /run/runner-pool/.state/<slot>      root's (0700): the wiping and clean marks, lease.json, the slice's name, views
  /var/lib/runner-pool/job/<slot>     the job folder (0710, job user and group)
  /var/lib/runner-pool/docker/<slot>  dockerd's data-root (0700, -d user)
  /var/lib/runner-pool/quarantine/<slot>  a quarantined slot's evidence (survives a reboot)

Marks in /run are gone after a boot: every slot is then dirty and is wiped before its next lease."""
import ctypes, errno, fcntl, ipaddress, json, os, pwd, grp, re, select, shutil, signal, stat, subprocess, sys, time

RUN = '/run/runner-pool'
LIB = '/var/lib/runner-pool'
SUBUID, SUBGID = '/etc/subuid', '/etc/subgid'
LINGER_DIR = '/var/lib/systemd/linger'
CGROUP = '/sys/fs/cgroup'
SLOT = re.compile(r'([a-z0-9][a-z0-9-]{0,21})-([0-9]{1,4})')  # rp-<slot>-d stays within 32 characters
CLASS = re.compile(r'[a-z0-9][a-z0-9-]{0,40}')
UNIT = re.compile(r'[A-Za-z0-9@_.:-]{1,200}\.service')
NETNS = re.compile(r'[A-Za-z0-9_.-]{1,64}')
PLAIN_PATH = re.compile(r'(/[A-Za-z0-9._@+-]+)+')
# Each -d uid's range: one fixed 65536-id block, from its uid, high above every uid a system gives out.
SUBID_BASE, SUBID_COUNT, MAX_D_UID = 1 << 30, 65536, 16384
# The private ranges a job never reaches (the launcher's PRIVATE4), and Docker's own networks in the helper: the
# slice lets dockerd's containers reach each other there, nothing else private (the netns's table blocks the rest too).
PRIVATE4 = ('0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.168.0.0/16 '
            '198.18.0.0/15 224.0.0.0/4 240.0.0.0/4')
DOCKER_POOL = '172.31.0.0/16'
DAEMON_JSON = {
    'features': {'containerd-snapshotter': True},
    # /grpc (BuildKit's own API) reaches dockerd unparsed (dockergate.py): these refuse its two entitlements.
    'builder': {'entitlements': {'network-host': False, 'security-insecure': False}},
    'default-address-pools': [{'base': DOCKER_POOL, 'size': 24}],
}
# PrivateTmp= as the launcher's sandbox does it: a tmpfs in the unit's own mount namespace, gone with its last process
# (systemd's PrivateTmp folders on the host outlive the ExecStopPost that wipes, and the scan would race their removal).
PRIVATE_TMP = '/tmp:size=1G,mode=1777 /var/tmp:size=1G,mode=1777 /dev/shm:size=1G,mode=1777'
SYSCALLS = {'x86_64': {'keyctl': 250}, 'aarch64': {'keyctl': 219}}
KEYCTL_JOIN_SESSION_KEYRING, KEYCTL_CLEAR, KEYCTL_INVALIDATE, KEYCTL_GET_PERSISTENT = 1, 7, 21, 22
# The crash folders too: apport writes a crash (and its core) owned by the crashing uid, which the next job of the
# slot's would read. The helper and the gate run with LimitCORE=0; a crash file of the slot's ids found here is
# evidence.
SCAN_PLACES = ('/tmp', '/var/tmp', '/dev/shm', '/dev/mqueue', '/var/crash', '/var/lib/apport/coredump',
               '/var/lib/systemd/coredump')
# The slot's two /run folders are tmpfs mounts of their own, so a job cannot fill the host's /run (their pages count
# against the slice's memory as well).
RUN_TMPFS_MB = 256
LEFT_MEMORY_MB = 64   # reclaimable memory a wiped slice may still hold (the next job's head room)


class PoolError(Exception):
    pass


def say(msg):
    print(f'runner-pool: {msg}', file=sys.stderr, flush=True)


def enter_host_mounts():
    """ExecStopPost=+ runs with full privileges, yet (systemd 255) still in the job unit's mount and IPC namespaces:
    its own empty /run, /tmp and /var/tmp, its file view, its own System V objects. Every verb works on the host's,
    so it joins PID 1's first."""
    for kind, flag in (('ipc', os.CLONE_NEWIPC), ('mnt', os.CLONE_NEWNS)):
        if os.readlink(f'/proc/self/ns/{kind}') == os.readlink(f'/proc/1/ns/{kind}'):
            continue
        fd = os.open(f'/proc/1/ns/{kind}', os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.setns(fd, flag)   # mnt: also sets this process's root and working folder to that namespace's /
        except OSError as e:
            raise PoolError(f"cannot join the host's {kind} namespace: {e}") from None
        finally:
            os.close(fd)
    os.chdir('/')


def slot_lock(name):
    """One root verb per slot at a time (lease, wipe, slot-add, slot-remove, unquarantine). Never waits: a wipe that
    waited for a lease's wipe would deadlock it (that wipe waits for the slice, this one included, to empty), and
    the holder does the work anyway. The lock goes with this process."""
    slot = Slot(name)
    root_dir(RUN, 0o711)
    root_dir(RUN + '/.locks', 0o700)
    fd = os.open(f'{RUN}/.locks/{slot.name}', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise PoolError(f'slot {name} is busy: another runner-pool verb runs on it (changed nothing)') from None
    return fd


def join_own_session_keyring():
    """As the job unit's ExecStopPost the wipe holds that unit's session keyring, owned by the job uid: the kernel
    would never collect it while the wipe waits for exactly that. A new anonymous session keyring of root's drops
    the reference."""
    nr = SYSCALLS.get(os.uname().machine, {}).get('keyctl')
    if nr is None:
        raise PoolError(f'no keyctl number known for {os.uname().machine}')
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(nr, ctypes.c_long(KEYCTL_JOIN_SESSION_KEYRING), ctypes.c_long(0)) < 0:
        raise PoolError(f'cannot join a session keyring of its own: {os.strerror(ctypes.get_errno())}')


# ---- names ---------------------------------------------------------------------------------------------------------

class Slot:
    def __init__(self, name):
        m = SLOT.fullmatch(name or '')
        if not m:
            raise PoolError(f'{name!r} is not a slot name (<repo>-<N>: [a-z0-9-], at most 27 characters)')
        self.name, self.repo, self.n = name, m[1], m[2]
        self.user, self.duser = f'rp-{name}', f'rp-{name}-d'
        self.run, self.drun = f'{RUN}/{name}', f'{RUN}/{name}-d'
        # The gate's socket, in a folder root owns (0750, the job's group): never in one the job can write, where
        # systemd making and chowning the socket would meet whatever the job put at that path.
        self.gate_dir = f'{RUN}/{name}.gate'
        self.gate_sock = f'{self.gate_dir}/docker.sock'
        self.state = f'{RUN}/.state/{name}'
        self.job = f'{LIB}/job/{name}'
        self.data = f'{LIB}/docker/{name}'
        self.quarantine = f'{LIB}/quarantine/{name}'
        self.view, self.gate_view = f'{self.state}/root', f'{self.state}/gate'
        self.wiping, self.clean = f'{self.state}/wiping', f'{self.state}/clean'
        self.lease, self.slice_file = f'{self.state}/lease.json', f'{self.state}/slice'
        self.helper = f'runner-pool-docker@{name}.service'
        self.gate = f'runner-pool-dockergate@{name}.service'
        self.gate_socket = f'runner-pool-dockergate@{name}.socket'

    def slice(self, cls):
        if not CLASS.fullmatch(cls or ''):
            raise PoolError(f'{cls!r} is not a class name')
        # A dash is a level in a slice name: the repo's and the class's own dashes become _ (no slot name has one),
        # so every slot's slice has the same depth and no slot's is another's, or another's parent.
        return f'runner-pool-{self.repo.replace("-", "_")}-{cls.replace("-", "_")}-{self.n}.slice'

    def ids(self):
        """(job uid, job gid, -d uid, -d gid); the users must be there."""
        try:
            j, d = pwd.getpwnam(self.user), pwd.getpwnam(self.duser)
        except KeyError:
            raise PoolError(f'slot {self.name} has no users ({self.user}, {self.duser}): runner-pool slot-add first')
        return j.pw_uid, j.pw_gid, d.pw_uid, d.pw_gid


# ---- subordinate ids (C7) ------------------------------------------------------------------------------------------

def subid_start(duid):
    if not 0 < duid < MAX_D_UID:
        raise PoolError(f'-d uid {duid} is outside 1..{MAX_D_UID - 1}: its fixed subuid block would not fit')
    return SUBID_BASE + duid * SUBID_COUNT


def parse_subids(text, path):
    out = []
    for n, line in enumerate(text.split('\n'), 1):
        if line == '':
            continue
        m = re.fullmatch(r'([^:\s]+):([0-9]{1,10}):([0-9]{1,10})', line)
        if not m:
            raise PoolError(f'{path} line {n} does not parse (name:start:count): refused, fix it by hand')
        out.append((m[1], int(m[2]), int(m[3])))
    return out


def check_subids(entries, path, slot, juid, duid):
    """True when the -d user's line must be added, False when it is there already, exactly. Refuses any other line
    of the slot's users and any range of anyone else that overlaps the -d user's block (every line is read)."""
    start = subid_start(duid)
    end, have = start + SUBID_COUNT, False
    for name, s, c in entries:
        if name in (slot.user, str(juid)):
            raise PoolError(f'{path}: {name} (the job user) has a range: refused (a job user has none, B4)')
        if name in (slot.duser, str(duid)):
            if (s, c) != (start, SUBID_COUNT) or have:
                raise PoolError(f'{path}: {name} has {name}:{s}:{c}, not just {slot.duser}:{start}:{SUBID_COUNT}: '
                                'refused, fix it by hand')
            have = True
            continue
        if c and s < end and start < s + c:
            raise PoolError(f'{path}: {name}:{s}:{c} overlaps {slot.duser}:{start}:{SUBID_COUNT}: refused')
        if c and any(s <= i < s + c for i in (juid, duid)):
            raise PoolError(f'{path}: {name}:{s}:{c} holds uid or gid {juid} or {duid} of slot {slot.name}: refused')
    return not have


class SubidLock:
    """shadow-utils' lock (the one usermod and newusers take): a link from <file>.lock to a file holding our pid. A
    lock whose pid is gone is stale and taken over; a live one refuses (no waiting)."""

    def __init__(self, path):
        self.lock = path + '.lock'

    def __enter__(self):
        tmp = f'{self.lock}.{os.getpid()}'
        with open(tmp, 'x') as f:
            f.write(str(os.getpid()))
        try:
            try:
                os.link(tmp, self.lock)
            except FileExistsError:
                try:
                    pid = int(open(self.lock).read().strip() or '0')
                except (OSError, ValueError):
                    pid = 0
                if pid > 0 and os.path.exists(f'/proc/{pid}'):
                    raise PoolError(f'{self.lock} is held by process {pid}: try again when it is done')
                os.unlink(self.lock)
                os.link(tmp, self.lock)
        finally:
            os.unlink(tmp)
        return self

    def __exit__(self, *exc):
        os.unlink(self.lock)


def read_text(path):
    try:
        with open(path) as f:
            return f.read()
    except FileNotFoundError:
        return ''


def replace_file(path, text):
    """Writes path whole by rename (the old one's mode and owner; 0644 root for a new one)."""
    try:
        st = os.stat(path)
        mode, uid, gid = stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid
    except FileNotFoundError:
        mode, uid, gid = 0o644, 0, 0
    tmp = path + '+'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    try:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        os.write(fd, text.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rename(tmp, path)


def add_subids(slot, juid, duid):
    line = f'{slot.duser}:{subid_start(duid)}:{SUBID_COUNT}\n'
    with SubidLock(SUBUID), SubidLock(SUBGID):
        texts = {p: read_text(p) for p in (SUBUID, SUBGID)}
        need = {p: check_subids(parse_subids(t, p), p, slot, juid, duid) for p, t in texts.items()}
        for p, t in texts.items():
            if need[p]:
                replace_file(p, t + ('' if t == '' or t.endswith('\n') else '\n') + line)


def user_exists(name):
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def drop_subids(slot):
    with SubidLock(SUBUID), SubidLock(SUBGID):
        for p in (SUBUID, SUBGID):
            t = read_text(p)
            kept = [x for x in t.split('\n') if x.split(':', 1)[0] != slot.duser]
            if len(kept) != len(t.split('\n')):
                replace_file(p, '\n'.join(kept))


def subid_range(path, slot, duid):
    for name, s, c in parse_subids(read_text(path), path):
        if name in (slot.duser, str(duid)):
            return s, s + c
    return None


# ---- users (B4) ----------------------------------------------------------------------------------------------------

def run(*cmd, check=True, **kw):
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, **kw)
    if check and r.returncode:
        raise PoolError(f'{" ".join(cmd)} failed (exit {r.returncode}): {(r.stderr or r.stdout).strip()[:500]}')
    return r


def ensure_user(name):
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        run('useradd', '--system', '--user-group', '--no-create-home', '--home-dir', '/nonexistent', '--shell',
            '/usr/sbin/nologin', '-K', 'SUB_UID_COUNT=0', '-K', 'SUB_GID_COUNT=0', '--', name)
        pw = pwd.getpwnam(name)
    if pw.pw_shell not in ('/usr/sbin/nologin', '/sbin/nologin', '/bin/false') or pw.pw_dir != '/nonexistent':
        raise PoolError(f'{name} exists with a shell or home of a login user: refused (not a slot user)')
    if grp.getgrgid(pw.pw_gid).gr_name != name or pw.pw_uid == 0:
        raise PoolError(f'{name} exists without a group of its own: refused (not a slot user)')
    return pw


def groups_of(name):
    pw = pwd.getpwnam(name)
    return set(os.getgrouplist(name, pw.pw_gid))


def check_users(slot):
    juid, jgid, duid, dgid = slot.ids()
    for u in (slot.user, slot.duser):
        if os.path.lexists(f'{LINGER_DIR}/{u}'):
            raise PoolError(f'{u} lingers ({LINGER_DIR}/{u}): refused (loginctl disable-linger {u})')
    if juid == duid or 0 in (juid, duid):
        raise PoolError(f'{slot.user} and {slot.duser} must be two users, neither root')
    if groups_of(slot.user) != {jgid}:
        raise PoolError(f'{slot.user} is in other groups: a job user is in its own group only')
    if groups_of(slot.duser) != {dgid, jgid}:
        raise PoolError(f'{slot.duser} must be in its own group and {slot.user}\'s only')
    subid_start(duid)
    return juid, jgid, duid, dgid


def slot_add(name):
    slot = Slot(name)
    ensure_user(slot.user)
    ensure_user(slot.duser)
    if groups_of(slot.duser) != {pwd.getpwnam(slot.duser).pw_gid, pwd.getpwnam(slot.user).pw_gid}:
        run('usermod', '--append', '--groups', slot.user, '--', slot.duser)
    juid, _, duid, _ = check_users(slot)
    add_subids(slot, juid, duid)
    say(f'slot {name}: {slot.user} ({juid}), {slot.duser} ({duid}), subids {subid_start(duid)}:{SUBID_COUNT}')


def slot_remove(name):
    slot = Slot(name)
    if os.path.exists(slot.quarantine):
        raise PoolError(f'slot {name} is quarantined: read {slot.quarantine}, then runner-pool unquarantine {name}')
    users = [u for u in (slot.duser, slot.user) if user_exists(u)]
    if len(users) == 2:
        juid, jgid, duid, dgid = slot.ids()
        if not wipe(name):
            raise PoolError(f'slot {name}: the wipe failed (quarantined): not removed')
        revert_slice(slot)
    # A stop half-way leaves the -d user's line with or without users: a rerun drops it by name, then the users.
    drop_subids(slot)
    for u in users:
        run('userdel', '--', u)
    for p in (slot.wiping, slot.clean):
        if os.path.lexists(p):
            os.unlink(p)
    if os.path.isdir(slot.state):
        os.rmdir(slot.state)
    say(f'slot {name} removed')


# ---- folders and views ---------------------------------------------------------------------------------------------

def root_dir(path, mode):
    """A root-owned folder: made if missing; one there must be root's, a real folder, and not writable by others."""
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        raise PoolError(f'{path} is not a root-owned folder only root writes: refused')
    os.chmod(path, mode)


def new_dir(path, mode, uid, gid):
    """A new, empty folder: one there already is something a wipe left (refused; the lease's wipe removes it)."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        raise PoolError(f'{path} is there already (a wipe stopped half-way?): refused')
    os.chown(path, uid, gid, follow_symlinks=False)
    os.chmod(path, mode)


def write_new(path, text, mode=0o644):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'w') as f:
        f.write(text)


def root_only(path, what):
    """path and every folder above it: root's, and no one else can change them (a sticky folder like /var/tmp counts:
    there no one else can rename or remove root's entries)."""
    real = os.path.realpath(path)
    p, child = real, True
    while True:
        st = os.stat(p)
        if st.st_uid != 0 or (st.st_mode & 0o022 and (child or not st.st_mode & stat.S_ISVTX)):
            raise PoolError(f'{p} is not root-owned or others can change it: refused as {what} ({real})')
        if p == '/':
            return real
        p, child = os.path.dirname(p), False


def safe_code_dir(path):
    """The gate's code: only root can change it, all the way up (the gate runs it as the -d uid)."""
    return root_only(path, 'the gate\'s code')


def plain(p):
    return PLAIN_PATH.fullmatch(p) and '/../' not in p + '/' and '/./' not in p + '/'


def read_job_paths(path):
    """The jobs' read-only paths, one per line (the launcher's JOB_PATHS file, fork-fleet-job-paths.txt; # comments).
    A link becomes the same link in the view; a path that is there is bound read-only (its real path, at its name);
    one that is missing is left out. Returns (binds, links)."""
    root_only(path, 'the job paths list')
    binds, links = [], []
    for line in read_text(path).split('\n'):
        p = line.strip()
        if not p or p.startswith('#'):
            continue
        if not plain(p):
            raise PoolError(f'{path}: {p!r} is not a plain path')
        if os.path.islink(p):
            links.append((p, os.readlink(p)))
        elif os.path.exists(p):
            real = os.path.realpath(p)
            if not plain(real):
                raise PoolError(f'{path}: {p} is {real!r}, not a plain path')
            binds.append((p, real))
    return binds, links


def make_root(root, passwd, group, links, extra=()):
    """A unit's RootDirectory: its own /etc entries and the list's links; everything else is bound in."""
    os.mkdir(root, 0o755)
    os.mkdir(root + '/etc', 0o755)
    hosts = '127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n'
    for name, text in (('passwd', passwd), ('group', group), ('hosts', hosts)) + tuple(extra):
        write_new(f'{root}/etc/{name}', text)
    for p, target in links:
        os.makedirs(os.path.dirname(root + p), 0o755, exist_ok=True)
        os.symlink(target, root + p)


def build_views(slot, job_paths, resolv, code_dir):
    juid, jgid, duid, dgid = check_users(slot)
    ro, links = read_job_paths(job_paths)
    resolv = root_only(resolv, 'resolv.conf')
    start = subid_start(duid)
    sub = f'{slot.duser}:{start}:{SUBID_COUNT}\n'
    passwd = f'root:x:0:0:root:/root:/usr/sbin/nologin\n{slot.duser}:x:{duid}:{dgid}::{slot.drun}:/usr/sbin/nologin\n'
    group = f'root:x:0:\n{slot.duser}:x:{dgid}:\n{slot.user}:x:{jgid}:{slot.duser}\n'
    make_root(slot.view, passwd, group, links, (('subuid', sub), ('subgid', sub)))
    os.mkdir(slot.view + '/etc/docker', 0o755)
    write_new(slot.view + '/etc/docker/daemon.json', json.dumps(DAEMON_JSON, indent=1) + '\n')
    # The job folder, seen by dockerd through a nosymfollow mount: a link a job puts there leads nowhere, so a bind
    # the gate allowed by its path cannot reach dockerd's own files through it.
    os.makedirs(slot.view + slot.job, 0o755)
    run('mount', '--bind', '-o', 'nosymfollow,nosuid,nodev', slot.job, slot.view + slot.job)
    make_root(slot.gate_view, passwd, group, links)
    binds = ' '.join(f'{s}:{d}:norbind' for d, s in ro)
    return binds, f'{resolv}:/etc/resolv.conf', code_dir


# ---- the per-job slice (F1) ----------------------------------------------------------------------------------------

# The `localhost` keyword of IPAddressAllow, written out: set-property takes the keyword only on its own, and it
# writes one drop-in per property, so a second IPAddressAllow= would replace the first, not add to it.
LOCALHOST = '127.0.0.0/8 ::1/128'
# dockerd lives in rootlesskit's slirp4netns network (see helper_props), whose DNS forwarder is 10.0.2.3: a name
# lookup of dockerd's (pulls) or a container's goes there and slirp4netns sends it on to the resolv.conf the lease
# gives (public servers). Only the helper unit allows it; slirp4netns's own sockets to real addresses stay under the
# slice's deny, and its host gateway (10.0.2.2) is off (--disable-host-loopback, dockerd-rootless.sh's default).
SLIRP_DNS = '10.0.2.3/32'
HELPER_ALLOW = f'{SLIRP_DNS} {DOCKER_POOL}'


def slice_props(memory_mb, cpu_percent, tasks, deny=()):
    """F1: one assignment per property (see LOCALHOST). deny: the host's own public addresses (the launcher's
    own_address), which PRIVATE4 does not hold."""
    return [f'MemoryMax={memory_mb}M', 'MemorySwapMax=0', f'CPUQuota={cpu_percent}%', f'TasksMax={tasks}',
            f'IPAddressDeny={" ".join((PRIVATE4, *deny))} ::/0', f'IPAddressAllow={LOCALHOST}']


def deny_list(values):
    """--deny ADDR[/LEN]...: IPv4 only (all of IPv6 is denied already), each one an address or network."""
    out = []
    for v in values or ():
        try:
            out.append(str(ipaddress.IPv4Network(v, strict=False)))
        except ValueError:
            raise PoolError(f'--deny {v!r} is not an IPv4 address or network')
    return tuple(out)


def set_slice(slice_name, memory_mb, cpu_percent, tasks, deny=()):
    run('systemctl', 'set-property', '--runtime', slice_name, *slice_props(memory_mb, cpu_percent, tasks, deny))


def revert_slice(slot):
    name = read_text(slot.slice_file).strip()
    if name:
        run('systemctl', 'revert', name, check=False)
        run('systemctl', 'stop', name, check=False)   # empty after the wipe; its parents are shared with other slots
        os.unlink(slot.slice_file)


# ---- lease and docker-up -------------------------------------------------------------------------------------------

def lease(name, job_unit, netns, cls, memory_mb, cpu_percent, tasks, job_paths, resolv, code_dir, deny=()):
    """Makes the slot's folders new and its slice, for one job. The slot must be clean (else it is wiped first) and
    not quarantined. The job unit itself is started by its launcher (J1) in the slice printed here."""
    slot = Slot(name)
    if not UNIT.fullmatch(job_unit or '') or not NETNS.fullmatch(netns or ''):
        raise PoolError('lease needs --job-unit NAME.service and --netns NAME')
    if not os.path.exists(f'/run/netns/{netns}'):
        raise PoolError(f'no network namespace {netns}')
    if not (64 <= memory_mb and 1 <= cpu_percent and 64 <= tasks):
        raise PoolError('memory, CPU or task limits too small')
    code_dir = safe_code_dir(code_dir)
    deny = deny_list(deny)
    slice_name = slot.slice(cls)
    for d, mode in ((RUN, 0o711), (RUN + '/.state', 0o700), (LIB, 0o711), (LIB + '/job', 0o711),
                    (LIB + '/docker', 0o711), (LIB + '/quarantine', 0o700), (slot.state, 0o700)):
        root_dir(d, mode)
    if os.path.exists(slot.quarantine):
        raise PoolError(f'slot {name} is quarantined ({slot.quarantine})')
    if os.path.lexists(slot.lease):
        raise PoolError(f'slot {name} is leased already ({slot.lease})')
    if not os.path.exists(slot.clean) and not wipe(name):
        raise PoolError(f'slot {name} was dirty and its wipe failed: quarantined')
    juid, jgid, duid, dgid = check_users(slot)
    os.unlink(slot.clean)
    # From here the slot is dirty: a failure wipes it (clean again, or quarantined), and a kill leaves no clean mark,
    # so the next lease wipes first. lease.json is written last: a slot is leased only when all of it is there.
    try:
        old = read_text(slot.slice_file).strip()
        if old and old != slice_name:
            run('systemctl', 'revert', old, check=False)
        replace_file(slot.slice_file, slice_name + '\n')
        new_dir(slot.run, 0o700, juid, jgid)
        new_dir(slot.gate_dir, 0o750, 0, jgid)
        new_dir(slot.drun, 0o700, duid, dgid)
        for d, uid, gid in ((slot.run, juid, jgid), (slot.drun, duid, dgid)):
            run('mount', '-t', 'tmpfs', '-o', f'size={RUN_TMPFS_MB}m,mode=0700,uid={uid},gid={gid},nosuid,nodev',
                'runner-pool', d)
        new_dir(slot.job, 0o710, juid, jgid)
        new_dir(slot.data, 0o700, duid, dgid)
        binds, resolv, _ = build_views(slot, job_paths, resolv, code_dir)
        set_slice(slice_name, memory_mb, cpu_percent, tasks, deny)
        # The helper's IP allow (Docker's pool, slirp's DNS) also covers slirp4netns's real sockets in the job's
        # netns: there those ranges lead nowhere, so the allow reaches only what is inside rootlesskit's own netns.
        for net in HELPER_ALLOW.split():
            run('ip', '-n', netns, 'route', 'replace', 'blackhole', net)
        replace_file(slot.lease, json.dumps({'slot': name, 'job_unit': job_unit, 'netns': netns, 'class': cls,
                                             'slice': slice_name, 'code_dir': code_dir, 'binds': binds,
                                             'resolv': resolv}) + '\n')
    except BaseException:
        wipe(name, ignore_marker=True)
        raise
    print(slice_name)


def read_lease(slot):
    try:
        return json.loads(read_text(slot.lease) or 'null')
    except ValueError:
        return None


def helper_props(slot, lease_, juid, jgid, duid, dgid):
    """C2/C3: root starts it as the -d uid; every wall that does not force NoNewPrivileges (newuidmap is setuid)."""
    job = lease_['job_unit']
    return [
        '-p', 'Type=notify', '-p', 'NotifyAccess=all', '-p', 'TimeoutStartSec=infinity',
        '-p', f'User={slot.duser}', '-p', f'Group={slot.duser}', '-p', 'Delegate=yes', '-p', 'KillMode=control-group',
        '-p', f'BindsTo={job}', '-p', f'PartOf={job}',
        '-p', f'NetworkNamespacePath=/run/netns/{lease_["netns"]}',
        '-p', f'RootDirectory={slot.view}', '-p', 'MountAPIVFS=yes', '-p', 'MountFlags=private',
        '-p', f'BindReadOnlyPaths={lease_["binds"]}', '-p', f'BindReadOnlyPaths={lease_["resolv"]}',
        '-p', f'BindPaths={slot.data}:{slot.data}:norbind {slot.drun}:{slot.drun}:norbind',
        '-p', f'ReadWritePaths={slot.job}',
        '-p', 'ProtectSystem=strict', '-p', 'ProtectHome=yes', '-p', f'TemporaryFileSystem={PRIVATE_TMP}',
        '-p', 'PrivateIPC=yes', '-p', 'RemoveIPC=yes', '-p', 'DevicePolicy=closed', '-p', 'DeviceAllow=/dev/net/tun rw',
        '-p', 'UMask=0077',
        '-E', f'XDG_RUNTIME_DIR={slot.drun}', '-E', f'HOME={slot.drun}', '-E', 'PATH=/usr/bin:/usr/sbin:/bin:/sbin',
        # cgroup v2 lets a cgroup with processes give no controllers to its children: rootlesskit moves itself and
        # dockerd into a child of the delegated cgroup (in their own cgroup and pid namespaces), so the cgroupfs
        # driver can make each container its own cgroup beside it (docker top, --memory, --pids-limit). Only
        # without detach-netns does rootlesskit mount that cgroup namespace's own /sys/fs/cgroup; with it, runc
        # sees the host's tree, cannot write there and leaves every container in dockerd's cgroup.
        '-E', 'DOCKERD_ROOTLESS_ROOTLESSKIT_FLAGS=--pidns --cgroupns --evacuate-cgroup2=dockerd',
        '-E', 'DOCKERD_ROOTLESS_ROOTLESSKIT_DETACH_NETNS=false',
        # A unit's IP lists join its slice's, and an allow wins: this one covers dockerd and the containers (child
        # cgroups of this unit: Docker's own networks, the slirp DNS forwarder) and nothing of the job's. It covers
        # slirp4netns too: lease makes those ranges blackholes in the job's netns.
        '-p', f'IPAddressAllow={HELPER_ALLOW}',
        '-p', 'ProtectProc=invisible', '-p', 'LimitCORE=0',
    ]


def gate_props(slot, lease_, juid, jgid, duid, dgid):
    """C4: the -d uid with every wall, NoNewPrivileges, no network at all (its socket comes from systemd)."""
    job = lease_['job_unit']
    return [
        '-p', f'User={slot.duser}', '-p', f'Group={slot.duser}', '-p', 'SupplementaryGroups=',
        '-p', f'BindsTo={job}', '-p', f'PartOf={job}', '-p', f'BindsTo={slot.helper}', '-p', f'After={slot.helper}',
        '-p', f'RootDirectory={slot.gate_view}', '-p', 'MountAPIVFS=yes', '-p', 'MountFlags=private',
        '-p', f'BindReadOnlyPaths={lease_["binds"]}',
        '-p', f'BindReadOnlyPaths={lease_["code_dir"]}:/runner-pool:norbind {slot.drun}:{slot.drun}:norbind',
        '-p', 'NoNewPrivileges=yes', '-p', 'PrivateNetwork=yes', '-p', 'RestrictAddressFamilies=AF_UNIX',
        '-p', 'ProtectSystem=strict', '-p', 'ProtectHome=yes', '-p', f'TemporaryFileSystem={PRIVATE_TMP}',
        '-p', 'PrivateDevices=yes',
        '-p', 'PrivateIPC=yes', '-p', 'RemoveIPC=yes', '-p', 'ProtectProc=invisible', '-p', 'ProcSubset=pid',
        '-p', 'ProtectKernelTunables=yes', '-p', 'ProtectKernelModules=yes', '-p', 'ProtectKernelLogs=yes',
        '-p', 'ProtectControlGroups=yes', '-p', 'ProtectClock=yes', '-p', 'ProtectHostname=yes',
        '-p', 'RestrictNamespaces=yes', '-p', 'RestrictRealtime=yes', '-p', 'RestrictSUIDSGID=yes',
        '-p', 'LockPersonality=yes', '-p', 'MemoryDenyWriteExecute=yes', '-p', 'CapabilityBoundingSet=',
        '-p', 'SystemCallFilter=@system-service', '-p', 'SystemCallFilter=~@privileged @resources',
        '-p', 'SystemCallArchitectures=native', '-p', 'UMask=0077', '-p', 'LimitCORE=0',
    ]


def docker_up(name):
    """Starts the slot's dockerd (the helper) and its gate, in the leased slice, bound to the job unit."""
    slot = Slot(name)
    lease_ = read_lease(slot)
    if not lease_ or 'binds' not in lease_:
        raise PoolError(f'slot {name} is not leased: runner-pool lease first')
    juid, jgid, duid, dgid = check_users(slot)
    rootless = shutil.which('dockerd-rootless.sh', path='/usr/bin:/usr/sbin:/bin:/sbin')
    if not rootless:
        raise PoolError('no dockerd-rootless.sh (docker-ce-rootless-extras) on this host')
    for u in (slot.gate_socket, slot.gate, slot.helper):
        run('systemctl', 'reset-failed', u, check=False)
    sl = lease_['slice']
    run('systemd-run', '--quiet', '--collect', f'--unit={slot.helper}', f'--slice={sl}',
        *helper_props(slot, lease_, juid, jgid, duid, dgid), '--', rootless,
        '--data-root', slot.data, '--config-file', '/etc/docker/daemon.json',
        '--exec-opt', 'native.cgroupdriver=cgroupfs', '--host', f'unix://{slot.drun}/docker.sock')
    try:
        check_nosymfollow(slot)
    except PoolError:
        run('systemctl', 'stop', slot.helper, check=False)
        raise
    job = lease_['job_unit']
    run('systemd-run', '--quiet', '--collect', f'--unit={slot.gate}', f'--slice={sl}',
        f'--socket-property=ListenStream={slot.gate_sock}', f'--socket-property=SocketUser={slot.duser}',
        f'--socket-property=SocketGroup={slot.user}', '--socket-property=SocketMode=0660',
        '--socket-property=DirectoryMode=0700', f'--socket-property=BindsTo={job}',
        f'--socket-property=PartOf={job}', '--socket-property=RemoveOnStop=yes',
        *gate_props(slot, lease_, juid, jgid, duid, dgid), '--', '/usr/bin/python3', '-I', '-B',
        '/runner-pool/dockergate.py', '--upstream', f'{slot.drun}/docker.sock', '--job-dir', slot.job)
    print(slot.gate_sock)


def check_nosymfollow(slot):
    """The gate allows a bind by its path inside the job folder; only nosymfollow on dockerd's view of that folder
    keeps a link there from leading to dockerd's own socket or data. Fails closed unless the running helper has it."""
    pid = run('systemctl', 'show', '--property=MainPID', '--value', slot.helper).stdout.strip()
    if not pid.isdigit() or pid == '0':
        raise PoolError(f'{slot.helper} has no main process')
    opts = None
    for line in read_text(f'/proc/{pid}/mountinfo').split('\n'):
        f = line.split(' ')
        if len(f) > 5 and f[4].replace('\\040', ' ') in (slot.job, slot.view + slot.job):
            opts = f[5].split(',')   # the last one listed is the one on top
    if opts is None or 'nosymfollow' not in opts:
        raise PoolError(f'dockerd\'s view of {slot.job} is not nosymfollow ({",".join(opts or ["not mounted"])}): '
                        'refused')


# ---- wipe (W2) -----------------------------------------------------------------------------------------------------

def own_cgroup():
    for line in read_text('/proc/self/cgroup').split('\n'):
        if line.startswith('0::'):
            return line[3:]
    return None


def wait_empty(cg_path):
    """Waits for cgroup.events "populated 0" (an event, no clock); a cgroup removed meanwhile is empty too."""
    try:
        fd = os.open(f'{cg_path}/cgroup.events', os.O_RDONLY)
    except FileNotFoundError:
        return
    try:
        p = select.poll()
        p.register(fd, select.POLLPRI | select.POLLERR)
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                text = os.read(fd, 4096).decode()
            except OSError:
                return
            if 'populated 0' in text.split('\n') or not os.path.exists(cg_path):
                return
            p.poll()
    finally:
        os.close(fd)


def kill_pid(pid):
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return None
    try:
        signal.pidfd_send_signal(fd, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return fd


def memory_stat(path):
    return {k: int(v) for k, v in (x.split() for x in read_text(f'{path}/memory.stat').split('\n') if x.strip())}


def reclaim_slice(slice_name, evidence):
    """The slice outlives its jobs, and the kernel memory a job made (the dentries and inodes of every file it wrote
    or deleted) stays charged to it. A next job's dockerd met a slice full of that cache and was OOM-killed: a
    filesystem allocation (GFP_NOFS) cannot shrink the filesystem's own caches. So the wipe reclaims the slice (the
    job's processes are dead; with no swap only caches go) and checks what stays."""
    cg = run('systemctl', 'show', '--property=ControlGroup', '--value', slice_name, check=False).stdout.strip()
    path = CGROUP + cg
    if not cg or not os.path.isdir(path):
        return
    try:
        with open(f'{path}/memory.reclaim', 'w') as f:
            f.write(read_text(f'{path}/memory.current').strip())
    except OSError as e:
        if e.errno != errno.EAGAIN:   # EAGAIN: less than asked could go (the wipe's own process, kernel stacks)
            raise
    st = memory_stat(path)
    left = st.get('file', 0) + st.get('shmem', 0) + st.get('slab_reclaimable', 0)
    if left > LEFT_MEMORY_MB << 20:
        evidence.append(f'the slice still holds {left >> 20} MB of cache, tmpfs or slab after reclaim '
                        f'(file {st.get("file", 0) >> 20}, shmem {st.get("shmem", 0) >> 20}, '
                        f'slab {st.get("slab_reclaimable", 0) >> 20})')


def kill_slice(slice_name):
    """W2 step 2: cgroup.kill the per-job slice (the job, dockerd and its containers). Run as the job unit's
    ExecStopPost the wipe itself is in the slice: then every other cgroup in it is killed, and in its own cgroup
    every other process (by pidfd), and it waits on each."""
    cg = run('systemctl', 'show', '--property=ControlGroup', '--value', slice_name, check=False).stdout.strip()
    path = CGROUP + cg
    if not cg or not os.path.isdir(path):
        return False
    own = own_cgroup() or ''
    inside = own == cg or own.startswith(cg + '/')
    killed = []
    if not inside:
        open(f'{path}/cgroup.kill', 'w').write('1')
        killed.append(path)
    else:
        def walk(p, rel):
            for e in os.scandir(p):
                if not e.is_dir(follow_symlinks=False):
                    continue
                r = rel + '/' + e.name
                if own == r:
                    continue
                if own.startswith(r + '/'):
                    walk(e.path, r)
                    continue
                open(f'{e.path}/cgroup.kill', 'w').write('1')
                killed.append(e.path)
        walk(path, cg)
        while True:   # a process forked meanwhile is in the list on the next read
            fds = []
            for line in read_text(CGROUP + own + '/cgroup.procs').split():
                if int(line) != os.getpid():
                    fd = kill_pid(int(line))
                    if fd is not None:
                        fds.append(fd)
            if not fds:
                break
            for fd in fds:
                select.select([fd], [], [])
                os.close(fd)
    for k in killed:
        wait_empty(k)
    return inside


def mounts_under(prefixes):
    out = []
    for line in read_text('/proc/self/mountinfo').split('\n'):
        f = line.split(' ')
        if len(f) > 4:
            target = f[4].replace('\\040', ' ')
            if any(target == p or target.startswith(p + '/') for p in prefixes):
                out.append(target)
    return sorted(out, key=len, reverse=True)


def unmount(prefixes, evidence):
    """W2 step 3: lazy-unmount whatever is mounted in the slot's places (the job folder's nosymfollow bind)."""
    libc = ctypes.CDLL(None, use_errno=True)
    for t in mounts_under(prefixes):
        if libc.umount2(t.encode(), 2) != 0:  # MNT_DETACH
            evidence.append(f'unmount {t}: {os.strerror(ctypes.get_errno())}')
    left = mounts_under(prefixes)
    if left:
        evidence.append(f'still mounted: {" ".join(left)}')


def delete(paths, evidence):
    """W2 step 4. Never into a mount (step 3 must have left none: else nothing here is deleted)."""
    if mounts_under(paths):
        evidence.append('not deleted: mounts are left in the slot\'s places')
        return
    for p in paths:
        if not os.path.lexists(p):
            continue
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                remove_tree(p)
            else:
                os.unlink(p)
        except OSError as e:
            evidence.append(f'delete {p}: {e}')


def remove_tree(path):
    """rmtree without recursion (a job can nest folders deeper than Python's stack, and rmtree recurses) and without
    following a link: each folder found one level down is moved up into path itself, so no walk goes deeper than
    two levels. Only for a tree no process writes to any more."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    top = os.open(path, flags)
    try:
        n = 0
        while True:
            os.lseek(top, 0, os.SEEK_SET)   # scandir on a kept fd goes on from where the last one stopped
            with os.scandir(top) as it:
                entries = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
            if not entries:
                break
            for name, is_dir in entries:
                if not is_dir:
                    os.unlink(name, dir_fd=top)
                    continue
                sub = os.open(name, flags, dir_fd=top)
                try:
                    with os.scandir(sub) as it:
                        inner = [(e.name, e.is_dir(follow_symlinks=False)) for e in it]
                    for iname, idir in inner:
                        if not idir:
                            os.unlink(iname, dir_fd=sub)
                            continue
                        while True:
                            n += 1
                            try:
                                os.stat(f'.rp-up-{n}', dir_fd=top, follow_symlinks=False)
                            except FileNotFoundError:
                                break
                        os.rename(iname, f'.rp-up-{n}', src_dir_fd=sub, dst_dir_fd=top)
                finally:
                    os.close(sub)
                os.rmdir(name, dir_fd=top)
    finally:
        os.close(top)
    os.rmdir(path)


def keyctl_as(uid, gid, code):
    """Runs a small keyctl program as uid (keys are per uid: root neither sees nor clears another uid's)."""
    nr = SYSCALLS.get(os.uname().machine, {}).get('keyctl')
    if nr is None:
        raise PoolError(f'no keyctl number known for {os.uname().machine}')
    prog = ('import ctypes, sys\nlibc = ctypes.CDLL(None, use_errno=True)\n'
            f'def k(*a): return libc.syscall({nr}, *[ctypes.c_long(x) for x in a])\n' + code)
    return subprocess.run([sys.executable, '-I', '-B', '-c', prog], user=uid, group=gid, extra_groups=[],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd='/')


CLEAR_KEYS = ('def must(r, what):\n'
              '    if r < 0:\n'
              '        sys.exit(f"{what}: {__import__(\'os\').strerror(ctypes.get_errno())}")\n'
              '    return r\n'
              f'must(k({KEYCTL_CLEAR}, -4), "clear the user keyring")\n'
              f'must(k({KEYCTL_CLEAR}, -5), "clear the user-session keyring")\n'
              f'p = must(k({KEYCTL_GET_PERSISTENT}, -1, -2), "get the persistent keyring")\n'  # made if missing ...
              f'must(k({KEYCTL_INVALIDATE}, p), "invalidate the persistent keyring")\n')   # ... the kernel collects it
READ_KEYS = 'sys.stdout.write(open("/proc/keys").read())\n'


def clear_keys(uids, evidence):
    for uid, gid in uids:
        r = keyctl_as(uid, gid, CLEAR_KEYS)
        if r.returncode:
            evidence.append(f'clearing uid {uid}\'s keyrings failed: {r.stderr.strip()[:300]}')


def wait_keys_collected(slot, uids, evidence):
    """The processes are dead, but the keys their session keyrings held go only when the kernel's key garbage
    collector has run (after an RCU grace period, a few ms). Waits for that by looking again. It stops at once when a
    process of the slot's is alive: that one may hold them, and the scan reports it."""
    told = False
    for uid, gid in uids:
        if any(e.startswith(f'clearing uid {uid}\'s') for e in evidence):
            continue   # what it could not clear stays: no collecting to wait for, the scan reports it
        while True:
            r = keyctl_as(uid, gid, READ_KEYS)
            if r.returncode or not key_findings(r.stdout, uid) or slot_processes(slot):
                break
            if not told:
                say(f'waiting for the kernel to collect the keys of dead processes (uid {uid})')
                told = True
            time.sleep(0.01)


def wipe(name, ignore_marker=False):
    """W1/W2: every step runs; the slot is clean only when each passed and the scan found nothing. Else quarantine
    (W4) with the evidence. True when clean."""
    slot = Slot(name)
    juid, jgid, duid, dgid = slot.ids()
    for d, mode in ((RUN, 0o711), (RUN + '/.state', 0o700), (slot.state, 0o700)):
        root_dir(d, mode)
    evidence = []
    if os.path.lexists(slot.wiping) and not ignore_marker:
        evidence.append('a "wiping" mark: an earlier wipe stopped half-way (crash, kill or reboot mid-wipe)')
    if os.path.lexists(slot.clean):
        os.unlink(slot.clean)
    replace_file(slot.wiping, f'{os.getpid()}\n')
    lease_ = read_lease(slot)
    slice_name = read_text(slot.slice_file).strip()
    if os.path.lexists(slot.lease) and not lease_:
        evidence.append(f'{slot.lease} does not parse')

    def step(what, fn, *args, **kw):
        """Any failure of a step is evidence: a wipe ends clean or quarantined, never in a crash."""
        try:
            return fn(*args, **kw)
        except Exception as e:
            evidence.append(f'{what}: {type(e).__name__}: {e}'[:500])
    step('own session keyring', join_own_session_keyring)
    before = len(evidence)
    inside = (step('cgroup.kill', kill_slice, slice_name) or False) if slice_name else False
    killed = len(evidence) == before
    # Inside the job unit's ExecStopPost a blocking stop would wait for the stop that runs it.
    step('stop the units', run, 'systemctl', 'stop', *(('--no-block',) if inside else ()), slot.gate_socket,
         slot.gate, slot.helper, check=False)
    places = [slot.view, slot.gate_view, slot.job, slot.run, slot.gate_dir, slot.drun, slot.data]
    step('unmount', unmount, places, evidence)
    if killed:
        step('delete', delete, places, evidence)
    else:   # a process that may still live could write on while it deletes: left for the person who looks
        evidence.append('not deleted: the slice was not killed')
    uids = ((juid, jgid), (duid, dgid))
    step('clear keys', clear_keys, uids, evidence)
    step('wait for keys', wait_keys_collected, slot, uids, evidence)
    if os.path.lexists(slot.lease):
        step('remove the lease', os.unlink, slot.lease)
    found = step('scan', scan, slot)
    evidence += found if found is not None else []
    if slice_name:   # last: the wipe's own lookups (the scan walks /tmp and /proc) are charged to the slice too
        step('reclaim the slice\'s memory', reclaim_slice, slice_name, evidence)
    if evidence:
        quarantine(slot, evidence)
        return False
    os.unlink(slot.wiping)   # then clean: a stop between the two leaves neither mark, and the next lease wipes again
    replace_file(slot.clean, '')
    return True


# ---- scan (W3) -----------------------------------------------------------------------------------------------------

def proc_ids(status):
    out = {}
    for line in status.split('\n'):
        k, _, v = line.partition(':')
        if k in ('Uid', 'Gid', 'State', 'Name'):
            out[k] = v.split() if k in ('Uid', 'Gid') else v.strip()
    return out


def key_findings(text, uid):
    """The keys uid still has that the wipe should have cleared: a non-empty user or user-session keyring, a live
    persistent keyring, or any key that is not a keyring and still in use. Keys revoked, dead or invalidated are
    being collected; a dead process's session keyring goes once its last reference does (the kernel's own garbage
    collector, after an RCU grace period), and holds nothing a later job could reach."""
    out = []
    for line in text.split('\n'):
        f = line.split(None, 8)
        if len(f) < 9 or not f[5].isdigit() or int(f[5]) != uid:
            continue
        flags, usage, kind, desc = f[1], f[2], f[7], f[8]
        if set(flags) & set('RDi'):
            continue
        label, _, summary = desc.rpartition(': ')
        if kind == 'keyring':
            if label.startswith(('_uid.', '_uid_ses.')) and summary != 'empty':
                out.append(f'keyring {label} of uid {uid} holds {summary} key(s)')
            elif label.startswith('_persistent.'):
                out.append(f'persistent keyring {label} of uid {uid}')
        elif usage.isdigit() and int(usage) > 0:
            out.append(f'{kind} key {label or desc} of uid {uid}')
    return out


def walk_owned(top, uids, gids, uid_range, gid_range, out, cap=40):
    try:
        st = os.lstat(top)
    except FileNotFoundError:
        return
    dev, found = st.st_dev, 0
    stack = [top]
    while stack:
        p = stack.pop()
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            continue
        if p != top and (st.st_uid in uids or st.st_gid in gids or uid_range[0] <= st.st_uid < uid_range[1]
                         or gid_range[0] <= st.st_gid < gid_range[1]):
            found += 1
            if found <= cap:
                out.append(f'file {p} (uid {st.st_uid}, gid {st.st_gid})')
        if stat.S_ISDIR(st.st_mode) and st.st_dev == dev:
            try:
                stack.extend(e.path for e in os.scandir(p))
            except OSError as e:
                out.append(f'cannot read {p}: {e}')
    if found > cap:
        out.append(f'... {found - cap} more in {top}')


def slot_ids(slot):
    """(uids, gids, subuid range, subgid range) of the slot; an empty range (0, 0) when its line is missing."""
    juid, jgid, duid, dgid = slot.ids()
    return ({juid, duid}, {jgid, dgid}, subid_range(SUBUID, slot, duid) or (0, 0),
            subid_range(SUBGID, slot, duid) or (0, 0))


def slot_processes(slot):
    """The living processes of the slot's uids, gids or subid ranges (zombies aside: they hold no memory, file or
    key; their parent or init reaps them)."""
    uids, gids, ur, gr = slot_ids(slot)
    out = []
    for e in os.scandir('/proc'):
        if not e.name.isdigit():
            continue
        s = proc_ids(read_text(f'/proc/{e.name}/status') if os.path.exists(e.path) else '')
        if not s.get('Uid') or s.get('State', '').startswith('Z'):
            continue  # gone, or a zombie (it holds no memory, file or key; its parent or init reaps it)
        ids_u, ids_g = {int(x) for x in s['Uid']}, {int(x) for x in s['Gid']}
        if ids_u & uids or ids_g & gids or any(ur[0] <= x < ur[1] for x in ids_u) or \
                any(gr[0] <= x < gr[1] for x in ids_g):
            out.append(f'process {e.name} ({s.get("Name")}) uids {"/".join(s["Uid"])} gids {"/".join(s["Gid"])}')
    return out


def scan(slot):
    """W3: what is left of the slot's uids, its -d uid and that uid's subuid range. A list of findings."""
    juid, jgid, duid, dgid = slot.ids()
    uids, gids, ur, gr = slot_ids(slot)
    out = []
    if ur == (0, 0) or gr == (0, 0):
        out.append(f'{slot.duser} has no range in {SUBUID} or {SUBGID}')
    out += slot_processes(slot)
    for top in (slot.job, slot.run, slot.drun, slot.data) + SCAN_PLACES:
        walk_owned(top, uids, gids, ur, gr, out)
    for kind in ('shm', 'msg', 'sem'):
        lines = read_text(f'/proc/sysvipc/{kind}').split('\n')
        head = lines[0].split() if lines else []
        for line in lines[1:]:
            f = line.split()
            if len(f) != len(head):
                continue
            row = dict(zip(head, f))
            for col in ('uid', 'cuid', 'gid', 'cgid'):
                v = int(row.get(col, -1))
                if v in uids | gids or ur[0] <= v < ur[1] or gr[0] <= v < gr[1]:
                    out.append(f'System V {kind} {row.get("key")} ({col} {v})')
                    break
    for uid, gid in ((juid, jgid), (duid, dgid)):
        r = keyctl_as(uid, gid, READ_KEYS)
        if r.returncode:
            out.append(f'cannot read uid {uid}\'s keys: {r.stderr.strip()[:300]}')
        out += key_findings(r.stdout, uid)
    seen = {}
    for uid, gid in ((juid, jgid), (duid, dgid)):
        r = keyctl_as(uid, gid, READ_KEYS)
        seen[uid] = sum(1 for x in r.stdout.split('\n') if len(x.split()) > 5 and x.split()[5] == str(uid))
    # Read after /proc/keys: the kernel only takes keys away meanwhile, so more here than seen there is a key the uid
    # cannot see (its view permission taken away) that the wipe could not clear.
    for line in read_text('/proc/key-users').split('\n'):
        k, _, v = line.partition(':')
        if not k.strip().isdigit() or not v.split():
            continue
        uid, nkeys = int(k), int(v.split()[1].split('/')[0])
        if ur[0] <= uid < ur[1] and nkeys:
            out.append(f'subuid {uid} has keys ({v.strip()})')
        if uid in seen and nkeys > seen[uid]:
            out.append(f'uid {uid} owns {nkeys} keys, of which it sees only {seen[uid]}')
    return out


# ---- quarantine (W4-W7) --------------------------------------------------------------------------------------------

def quarantine(slot, evidence):
    root_dir(LIB, 0o711)
    root_dir(LIB + '/quarantine', 0o700)
    root_dir(slot.quarantine, 0o700)
    stamp = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    with open(slot.quarantine + '/evidence.txt', 'a') as f:
        f.write(f'== {stamp} wipe of {slot.name}\n' + ''.join(f'{x}\n' for x in evidence))
    say(f'QUARANTINE slot {slot.name}: {len(evidence)} finding(s); evidence in {slot.quarantine}/evidence.txt')
    for x in evidence[:20]:
        say(f'  {x}')


def unquarantine(name):
    """W7: a full wipe and scan; the mark goes only when both pass."""
    slot = Slot(name)
    if not os.path.isdir(slot.quarantine):
        raise PoolError(f'slot {name} is not quarantined')
    if not wipe(name, ignore_marker=True):
        raise PoolError(f'slot {name}: the wipe or the scan failed again: still quarantined')
    shutil.rmtree(slot.quarantine)
    say(f'slot {name} is out of quarantine (wiped and scanned clean)')


def status(names):
    rows = []
    for name in names:
        slot = Slot(name)
        if os.path.isdir(slot.quarantine):
            st = 'quarantined'
        elif os.path.lexists(slot.wiping):
            st = 'wiping'
        elif os.path.lexists(slot.lease):
            st = 'leased'
        elif os.path.lexists(slot.clean):
            st = 'clean'
        else:
            st = 'dirty'
        rows.append(f'{name} {st}')
    return rows


def all_slots():
    names = set()
    for pw in pwd.getpwall():
        m = re.fullmatch(r'rp-(.+)-d', pw.pw_name)
        if m and SLOT.fullmatch(m[1]):
            names.add(m[1])
    return sorted(names)
