"""stacks.core: named Docker compose stacks on one host, with port leases, holds and a stale-stack finder.

    stacks = Stacks(root, prefix, port_base, block, max_stacks)
    with stacks.hold(name, owner):              # one command per stack at a time (non-blocking; busy -> StackBusy)
        lease = stacks.acquire(name, offsets)   # the same lease again for a known name; else a free port block
        ...                                     # the caller runs `docker compose -p lease['project'] ...`
        stacks.teardown(name)                   # containers, volumes and networks of the stack gone (idempotent)
        stacks.release(name)                    # teardown + the lease gone (idempotent)
    stacks.list()                               # every stack: lease, containers, busy (by whom, since), stale reason
    stacks.in_use()                             # [(name, why)] of held or running stacks: the host is busy (free/v1)

A lease is a JSON file <root>/<name>.json: {"schema": "stack-lease/1", "name", "project", "slot", "ports": {key: host
port}, "owner", "created"}, written by tmp+fsync+rename. Port block N is port_base + N*block .. +block-1; a block is
only leased when every port of it is free on the host. A lease file that does not parse, has another schema or
another prefix's project is damaged: its port block is unknown, so no new lease is made until the owner removes it, and the kit never deletes it.
A hold is an flock on <root>/.locks/<name>.lock, so the kernel drops it when its process ends however it ends;
<name>.holder beside it says who holds it and since when (only believed while the lock is held).
"""
import contextlib, datetime, fcntl, hashlib, json, os, re, socket, sys, time
from pathlib import Path

from stacks.docker import Docker, StackBusy, StackError

SCHEMA = 'stack-lease/1'
NAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,30}$')


def check_name(name):
    if not NAME_RE.match(name or ''):
        raise StackError(f'bad stack name {name!r}: 1-31 of a-z, 0-9 and -, starting with a letter or digit')
    return name


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def port_free(port, address='0.0.0.0'):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((address, port))
            return True
        except OSError:
            return False


def write_json(path, doc, mode=0o600):
    tmp = path.with_name(path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w') as f:
        f.write(json.dumps(doc, indent=1) + '\n')
        f.flush()
        os.fsync(f.fileno())       # a power cut after the rename must not leave an empty lease
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Stacks:
    def __init__(self, root, prefix, port_base, block, max_stacks, docker=None, free=port_free, owner_alive=None,
                 optional=()):
        self.root, self.prefix = Path(root), prefix
        self.optional = frozenset(optional)  # services that come and go (a helper per run): never make a stack stale
        self.port_base, self.block, self.max = int(port_base), int(block), int(max_stacks)
        self.docker = docker or Docker()
        self.free = free
        self.owner_alive = owner_alive      # owner -> False when it has ended (None: owners are not checked)
        self._held = set()

    def project(self, name):
        return self.prefix + check_name(name)

    def _lease_ok(self, doc, name):
        """A lease this host's facts made: its project is prefix + name, so teardown reaches its containers."""
        return (isinstance(doc, dict) and doc.get('schema') == SCHEMA and doc.get('name') == name
                and doc.get('project') == self.prefix + name and type(doc.get('slot')) is int
                and isinstance(doc.get('ports'), dict))

    def _lease_file(self, name):
        return self.root / f'{check_name(name)}.json'

    def _lock_file(self, name):
        return self.root / '.locks' / f'{name}.lock'

    def _holder_file(self, name):
        return self.root / '.locks' / f'{name}.holder'

    @contextlib.contextmanager
    def _flock(self, path, wait, busy_msg=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            # not waiting still tries for a moment: busy() of another process takes the lock for a few microseconds
            for attempt in range(1 if wait else 8):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if attempt == 7:
                        raise StackBusy(busy_msg() if busy_msg else f'{path.stem} is busy')
                    time.sleep(0.04)
            yield
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def host_lock(self, what):
        """One command at a time on this host for `what` (for example a memory check and the start after it). Waits,
        and says so when it has to; the kernel drops it when the process ends."""
        path = self.root / '.locks' / f'.host-{what}.lock'
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(f'waiting for another command on this host to finish its {what} step ...', file=sys.stderr,
                      flush=True)
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def hold(self, name, owner=None, token=None):
        """The stack for this command alone; StackBusy at once (naming the holder) if another command holds it.
        token: a value the holder made; a command it runs later shows it to act under this hold (held_with, join)."""
        check_name(name)
        if name in self._held:
            raise StackBusy(f'{name} is already held by this process')

        def busy_msg():
            h = self.holder(name)
            return f'{name} is busy: held by {h.get("owner") or "?"} since {h.get("since") or "?"}' if h else \
                f'{name} is busy: another command holds it'
        with self._flock(self._lock_file(name), wait=False, busy_msg=busy_msg):
            self._held.add(name)
            try:
                write_json(self._holder_file(name), {'owner': owner, 'since': now(), 'pid': os.getpid(),
                                                     'tokenSha256': _sha(token) if token else None})
            except OSError:
                pass   # e.g. a full disk: the hold (the flock) still counts, only its "held by" line is missing
            try:
                yield
            finally:
                with contextlib.suppress(FileNotFoundError):
                    self._holder_file(name).unlink()
                self._held.discard(name)

    @contextlib.contextmanager
    def join(self, name, token):
        """Act under the hold another process made with this token (a command its holder runs); StackBusy when the
        stack is not held with it."""
        if not self.held_with(name, token):
            raise StackBusy(f'{name} is not held with the token given')
        self._held.add(name)
        try:
            yield
        finally:
            self._held.discard(name)

    def holder(self, name):
        """{owner, since, pid} of the command that holds the stack now, or None."""
        if not self.busy(name):
            return None
        try:
            return json.loads(self._holder_file(name).read_text())
        except (OSError, ValueError):
            return {}

    def held_with(self, name, token):
        """True when a command holds the stack now and is the hold that was made with this token."""
        if not token or not self.busy(name):
            return False
        try:
            return json.loads(self._holder_file(name).read_text()).get('tokenSha256') == _sha(token)
        except (OSError, ValueError, AttributeError):
            return False

    def _need(self, name):
        if name not in self._held:
            raise StackError(f'{name}: call this inside stacks.hold("{name}")')

    def busy(self, name):
        path = self._lock_file(check_name(name))
        if name in self._held:
            return True
        if not path.exists():
            return False
        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)   # shared: two lookers never see each other as a holder
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    def get(self, name):
        try:
            doc = json.loads(self._lease_file(name).read_text())
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            doc = None
        if not self._lease_ok(doc, name):
            raise StackError(f'lease {self._lease_file(name)} is damaged or not {SCHEMA}: the kit keeps it; tear '
                             f'{name} down, then remove the file by hand')
        return doc

    def damaged(self):
        """Names whose lease file cannot be used (its port block is unknown)."""
        return sorted(n for n, l in self._leases().items() if l is None)

    def _leases(self):
        """{name: lease, or None when it is damaged} of every lease file."""
        out = {}
        try:
            files = sorted(n for n in os.listdir(self.root) if n.endswith('.json'))
        except FileNotFoundError:
            return out          # no state root yet; one that cannot be listed raises (a glob would say "no leases")
        for n in files:
            try:
                doc = json.loads((self.root / n).read_text())
            except (OSError, ValueError):
                doc = None
            out[n[:-5]] = doc if self._lease_ok(doc, n[:-5]) else None
        return out

    def ports(self, slot, offsets):
        base = self.port_base + slot * self.block
        return {k: base + off for k, off in offsets.items()}

    def acquire(self, name, offsets, owner=None):
        """The lease of the stack: the existing one, or a new one on the lowest free port block."""
        self._need(name)
        bad = {k: o for k, o in offsets.items() if not (0 <= int(o) < self.block)}
        if bad:
            raise StackError(f'port offsets outside the block of {self.block}: {bad}')
        with self._flock(self.root / '.locks' / '.slots.lock', wait=True):
            lease = self.get(name)
            if lease:
                if lease['ports'] != self.ports(lease['slot'], offsets):
                    raise StackError(f'{name} holds a lease with other ports (the port layout changed): release '
                                     f'{name} and acquire it again for the new ports')
                return lease
            leases = self._leases()
            bad = sorted(n for n, l in leases.items() if l is None)
            if bad:
                raise StackError(f'lease of {", ".join(bad)} is damaged: its port block is unknown, so no new lease '
                                 f'is made until the owner removes it')
            taken = {l['slot'] for l in leases.values()}
            for slot in range(self.max):
                if slot in taken:
                    continue
                ports = self.ports(slot, offsets)
                if all(self.free(p) for p in ports.values()):
                    break
            else:
                raise StackError(f'no free port block: {len(taken)} stacks hold leases (at most {self.max}); '
                                 f'list shows stale ones')
            lease = {'schema': SCHEMA, 'name': name, 'project': self.project(name), 'slot': slot, 'ports': ports,
                     'owner': owner, 'created': now()}
            self.root.mkdir(parents=True, exist_ok=True)
            write_json(self._lease_file(name), lease)
            return lease

    def teardown(self, name, stop_seconds=180):
        """Stops and removes every container, volume and network of the stack. Idempotent; the lease stays."""
        self._need(name)
        project = self.project(name)
        self.docker.compose(project, None, ['down', '-v', '--remove-orphans', '-t', str(stop_seconds)], check=False)
        left = self.docker.containers(project)
        if left:
            self.docker.run(['rm', '-f', *[c['name'] for c in left]])
        for v in self.docker.volumes(project):
            self.docker.run(['volume', 'rm', '-f', v])
        for n in self.docker.networks(project):     # left when `compose down` failed half-way
            self.docker.run(['network', 'rm', n], check=False)
        if self.docker.containers(project) or self.docker.volumes(project) or self.docker.networks(project):
            raise StackError(f'{name}: containers, volumes or networks are still there after teardown; run it again')

    def release(self, name, stop_seconds=180):
        """teardown, then the lease is dropped. Idempotent. A damaged lease is kept (StackError after the teardown)."""
        self.teardown(name, stop_seconds)
        if self.get(name) is not None:
            with contextlib.suppress(FileNotFoundError):
                self._lease_file(name).unlink()

    def list(self):
        """[{name, project, lease, containers, busy, heldBy, stale}] of every leased stack and every orphan."""
        leases = self._leases()
        names = set(leases) | {p[len(self.prefix):] for p in self.docker.projects(self.prefix)}
        out = []
        for name in sorted(names):
            if not NAME_RE.match(name):
                continue
            lease, cs, busy = leases.get(name), self.docker.containers(self.project(name)), self.busy(name)
            out.append({'name': name, 'project': self.project(name), 'lease': lease, 'containers': cs, 'busy': busy,
                        'heldBy': self.holder(name) if busy else None,
                        'stale': None if busy else self._stale(name, name in leases, lease, cs)})
        return out

    def in_use(self):
        """[(name, why)] of the stacks that make this host busy (#994 S4): every held stack, leased or not, every
        leased stack that runs (not stale), and every damaged lease (whether it runs cannot be told). Stale stacks and
        orphans are not in use. No state root: none. Docker is asked only for a lease that is not held. A state root
        or lock folder that cannot be listed raises OSError, never "none in use"."""
        try:
            locks = os.listdir(self.root / '.locks')
        except FileNotFoundError:
            locks = []
        held = {n[:-5] for n in locks if n.endswith('.lock') and NAME_RE.match(n[:-5]) and self.busy(n[:-5])}
        leases, out = self._leases(), []
        for name in sorted(held | set(leases)):
            if name in held:
                h = self.holder(name) or {}
                out.append((name, f'held by {str(h.get("owner") or "?")[:60]} since {h.get("since") or "?"}'))
            elif leases[name] is None:
                out.append((name, 'damaged lease: whether it runs cannot be told'))
            elif self._stale(name, True, leases[name], self.docker.containers(self.project(name))) is None:
                out.append((name, 'runs'))
        return out

    def _stale(self, name, leased, lease, containers):
        if not leased:
            return 'orphan: containers or volumes without a lease'
        if lease is None:
            return 'damaged lease'
        if self.owner_alive and lease.get('owner') and self.owner_alive(lease['owner']) is False:
            return f'owner {lease["owner"]} has ended'
        containers = [c for c in containers if c['service'] not in self.optional]
        if not containers:
            return 'leased, but nothing runs'
        stopped = sorted(c['service'] or c['name'] for c in containers if c['state'] != 'running')
        if stopped:
            return f'not running: {", ".join(stopped)}'
        return None
