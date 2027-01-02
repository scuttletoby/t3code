"""`heavy facts` (lib/heavy_facts.py) and its two thin callers, bin/t3-capacity and bin/agent-slots, on a fake kernel
tree (HEAVY_FACTS_ROOT: /proc and /sys), a temporary queue, home and cache. No systemd, no T3, no root.

  python3 -I -B fork-kit/heavy/tests/facts.test.py

What the lenses attack, one test each: T3 down or not installed (the kernel still answers), agent scopes counted
(unlabelled = writer), every heavy ticket a job (unknown kinds: the job default, up to the job ceiling), other
users' jobs and agents, the Basic tier (never free), an unreadable signal (elevated, never ok), container limits,
reservations (own folder, other folder, sibling folder, with and without '/', through a link, ended, broken,
missing, cut short, their processes gone), the machine file's holds (in use or not, its own users, missing or
unreadable cgroup files, a missing, empty, broken or changed machine file), the state question (a second call
within 5 s, an old, future, broken, empty, foreign or other-settings cache, no cache folder at all, a writer
stopped half-way, a broken cost file), two callers at once, and a caller whose `heavy facts` is slow or fails (5 s,
never free). Expected numbers come from capacity-rule.json, never copied
here. RedCheck takes fix lines out of a copy of lib/heavy_facts.py and shows their tests fail.
"""
import ast, contextlib, datetime, fcntl, importlib.machinery, importlib.util, io, json, os, shutil, stat, subprocess
import inspect, math, pwd, re, sys, tempfile, textwrap, time, types, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACTS = os.path.join(KIT, 'lib', 'heavy_facts.py')
HEAVY = os.path.join(KIT, 'bin', 'heavy')
T3CAP = os.path.join(KIT, 'bin', 't3-capacity')
SLOTS = os.path.join(KIT, 'bin', 'agent-slots')
MB = 1 << 20
UID = os.getuid()
MANAGER = f'/sys/fs/cgroup/user.slice/user-{UID}.slice/user@{UID}.service'
AGENTS = MANAGER + '/app.slice/app-t3code.slice/app-t3code-agents.slice/app-t3code-agents-a1.slice'
NOW = datetime.datetime(2026, 11, 20, 12, 0, 0, tzinfo=datetime.timezone.utc)
OTHER = '/sys/fs/cgroup/user.slice/user-4000000001.slice/user@4000000001.service'     # another user's manager


def psi(some=0.0, full=0.0):
    """A memory.pressure file as the kernel writes it."""
    return (f'some avg10={some:.2f} avg60=0.00 avg300=0.00 total=0\n'
            f'full avg10={full:.2f} avg60=0.00 avg300=0.00 total=0\n')


CALM = psi()


def load_module(name, path, source=None):
    if source is None:
        loader = importlib.machinery.SourceFileLoader(name, path)
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        loader.exec_module(mod)
        return mod
    mod = types.ModuleType(name)
    mod.__file__ = path
    exec(compile(source, path, 'exec'), mod.__dict__)
    return mod


def read_json(path):
    with open(path) as f:
        return json.load(f)


hf = load_module('heavy_facts', FACTS)
rv = load_module('reservation_vectors', os.path.join(KIT, 'tests', 'reservation_vectors.py'))
hq = load_module('heavy_queue', os.path.join(KIT, 'lib', 'heavy_queue.py'))
cr = hf.cr
RULE = cr.shipped_rule()
WRITER = RULE['unknownKinds']['other']          # what an unlabelled agent scope counts as
BUILD_MB = RULE['kinds']['job-build']['startMb']    # a build ticket that reserved just its kind's cost


class Machine:
    """A fake machine: 16 GB, 12 GB available, 4 GB swap free, calm PSI, 8 cores, cgroup v2 with a user manager."""

    def __init__(self, tmp):
        self.tmp, self.root = tmp, os.path.join(tmp, 'root')
        self.home, self.queue = os.path.join(tmp, 'home'), os.path.join(tmp, 'queue')
        self.reserve, self.cache = os.path.join(tmp, 'reserve.d'), os.path.join(tmp, 'cache', 'heavy-facts.json')
        self.held = []
        self.starts = {}
        for d in (self.home, os.path.join(self.queue, 'heavy.slice'), self.reserve, os.path.dirname(self.cache)):
            os.makedirs(d)
        os.makedirs(self.root, mode=0o755)
        os.chmod(self.root, 0o755)      # the machine file's folders on the way: never group-writable (umask 002)
        os.chmod(self.home, 0o700)      # a home others cannot write (umask 002 would make it 775: #951 refuses it)
        self.write('/proc/meminfo', self.meminfo(16384, 12288))
        self.write('/proc/pressure/memory', CALM)
        self.write('/proc/loadavg', '1.50 1.00 0.50 2/300 4000\n')
        self.write('/sys/devices/system/cpu/online', '0-7\n')
        self.write('/sys/fs/cgroup/cgroup.controllers', 'cpu memory pids\n')
        self.write(MANAGER + '/heavy.slice/memory.pressure', CALM)
        os.makedirs(self.root + MANAGER + '/app.slice')

    @staticmethod
    def meminfo(total, avail, swap_total=4096, swap_free=4096):
        return (f'MemTotal: {total * 1024} kB\nMemFree: 1000 kB\nMemAvailable: {avail * 1024} kB\n'
                f'SwapTotal: {swap_total * 1024} kB\nSwapFree: {swap_free * 1024} kB\n')

    def write(self, path, text):
        full = self.root + path if path.startswith('/') else path
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w') as f:
            f.write(text)

    def agent(self, name, demand_mb, pids=(), peak_mb=None, unit=None):
        folder = f'{AGENTS}/{unit or f"t3code-{name}-0a1b2c3d.scope"}'
        self.write(folder + '/memory.stat', f'anon {demand_mb * MB}\nfile 999999999\nshmem 0\n')
        if peak_mb is not None:                     # memory.peak: the cgroup's high-water mark (current, with cache)
            self.write(folder + '/memory.peak', f'{peak_mb * MB}\n')
        self.write(folder + '/cgroup.procs', ''.join(f'{p}\n' for p in pids))
        # Existing fixtures model independent, established agents, with the same clock as facts.
        stamp = self.starts.setdefault(folder, NOW_S - 7200 - 60 * len(self.starts))
        os.utime(self.root + folder, (stamp, stamp))
        for box in (MANAGER + '/app.slice/app-t3code.slice', AGENTS):   # every v2 cgroup has one (PSI on)
            self.write(box + '/memory.pressure', CALM)

    def job(self, kind, mb, demand_mb=None, state='admitted', hold=True, raw=None, seq=None, scope=None, step=None):
        seq = seq or len(os.listdir(os.path.join(self.queue, 'heavy.slice'))) + 1
        scope = scope or f'run-j{seq}.scope'
        path = os.path.join(self.queue, 'heavy.slice', f't-{seq}-{os.getpid()}.json')
        with open(path, 'w') as f:
            f.write(raw if raw is not None else json.dumps(
                dict({'v': 1, 'kind': kind, 'mb': mb, 'pid': os.getpid(), 'seq': seq, 'state': state, 'scope': scope},
                     **({'step': step} if step is not None else {}))))
        if demand_mb is not None:
            self.write(f'{MANAGER}/heavy.slice/{scope}/memory.stat', f'anon {demand_mb * MB}\nshmem 0\n')
        if hold:                                    # a live heavy holds its ticket
            fd = os.open(path, os.O_RDONLY)
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.held.append(fd)

    def process(self, pid, cwd, rss_mb):
        os.makedirs(cwd, exist_ok=True)
        os.makedirs(f'{self.root}/proc/{pid}')
        os.symlink(cwd, f'{self.root}/proc/{pid}/cwd')
        self.write(f'/proc/{pid}/status', f'Name:\tx\nRssAnon:\t{rss_mb * 1024} kB\nRssShmem:\t0 kB\n')

    def env(self, **more):
        # HEAVY_FACTS_DISK_FREE_MB: the free disk t3-capacity reads (#982), 100 GB unless a test says otherwise
        return dict(dict(os.environ, HEAVY_TESTING='1', HEAVY_FACTS_ROOT=self.root, HEAVY_FACTS_CACHE=self.cache,
                         HEAVY_QUEUE_ROOT=self.queue,
                         HEAVY_CONFIG=os.path.join(self.tmp, 'no-config.json'), HOME=self.home,
                         T3_CAPACITY_RESERVE_DIR=self.reserve, HEAVY_FACTS_DISK_FREE_MB=str(100 * 1024)), **more)

    def close(self):
        for fd in self.held:
            os.close(fd)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='facts-test-')
        self.m = Machine(self.tmp)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(self.m.close)
        self.work = os.path.join(self.tmp, 'work')
        os.makedirs(self.work)
        real = pwd.getpwuid                         # #951: never this user's real home (the cache's last folder)

        def entry(uid):
            e = real(uid)
            return pwd.struct_passwd(e[:5] + (self.m.home,) + e[6:]) if uid == UID else e
        for patch in (mock.patch.object(pwd, 'getpwuid', entry), mock.patch.dict(os.environ, {'HOME': self.m.home})):
            patch.start()
            self.addCleanup(patch.stop)

    def facts(self, *args, now=NOW, cwd=None, mod=None, env=None):
        """In-process `heavy facts` at a fixed time: (exit code, object or None)."""
        mod = mod or hf
        cwd = cwd or self.work
        out = io.StringIO()
        old = os.getcwd()
        with mock.patch.dict(os.environ, dict(self.m.env(PWD=cwd), **(env or {})), clear=True), \
                mock.patch.object(mod, 'ROOT', self.m.root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            os.chdir(cwd)
            try:
                code = mod.facts_main(list(args), 'heavy.slice', self.m.queue, hq, now=now)
            finally:
                os.chdir(old)
        text = out.getvalue()
        return code, json.loads(text) if text else None

    def cli(self, argv, timeout=30, cwd=None, **env):
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd or self.work,
                           env=self.m.env(PWD=cwd or self.work, **env))
        return p.returncode, p.stdout, p.stderr

    def cost(self, kind):
        return RULE['kinds'][kind]['startMb']

    def owed(self, *demands, kind=WRITER):
        """What live agents of `kind` at these demands owe at their start cost (#882 S7): each its usual use less its
        demand, and the growthRoom's share of them (max(keptGrowths, ceil(n / agentsPerKeptGrowth))) the rest."""
        cost, usual, room = self.cost(kind), cr.usual_mb(RULE, kind), RULE['growthRoom']
        lacks = [min(cost - d, max(0, usual - d)) for d in demands]
        rests = sorted((cost - d - u for d, u in zip(demands, lacks)), reverse=True)
        kept = max(room['keptGrowths'], -(-len(demands) // room['agentsPerKeptGrowth']))
        return sum(lacks) + sum(rests[:kept])

    def machine_file(self, data, mode=0o644):
        path = self.m.root + '/etc/fork-kit/machine.json'
        for folder in ('/etc', '/etc/fork-kit'):
            os.makedirs(self.m.root + folder, exist_ok=True)
            os.chmod(self.m.root + folder, 0o755)
        with open(path, 'w') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        os.chmod(path, mode)


class Ledger(Case):
    def test_t3_down_or_not_installed_still_answers_from_the_kernel(self):
        code, d = self.facts('--kind', WRITER)
        self.assertEqual(code, 0, d)
        self.assertEqual((d['free'], d['tier'], d['level'], d['queue']), (True, 'full', 'ok',
                                                                          {'running': 0, 'waiting': 0, 'agents': 0}))
        self.assertEqual(d['memory']['owedMb'], 0)
        self.assertEqual(set(d['fits']), set(k for k in RULE['kinds']))
        self.assertGreater(d['fits'][WRITER], 0)
        shutil.rmtree(self.m.root + MANAGER + '/app.slice')            # T3 never ran here
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[0], 0)

    def test_agent_scopes_count_as_writers(self):
        idle = self.facts('--kind', WRITER)[1]
        for i in range(3):
            self.m.agent(f'a{i}', 100)
        self.m.write(MANAGER + '/app.slice/app-t3code.slice/other.service/x.scope/memory.stat', 'anon 1\n')
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(d['queue']['agents'], 3)
        self.assertEqual(d['memory']['owedMb'], self.owed(100, 100, 100), 'unlabelled agents owe a writer each')
        self.assertLess(d['fits'][WRITER], idle['fits'][WRITER])
        self.assertLess(d['memory']['freeMb'], idle['memory']['freeMb'])

    def test_established_idle_agents_owe_their_usual_use_and_a_few_growths(self):
        # #882 S7: six agents at 100 MB owe their usual use (6 x 284) and two whole growths (2 x 384): 2472, so a light
        # agent fits (5500 - 1639 - 2472 = 1389) once their startup window ends. Their whole debts
        # (6 x 668 = 4008) would leave no room.
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 5500))
        for i in range(6):
            self.m.agent(f'a{i}', 100)
        code, d = self.facts('--kind', 'agent-light', '--fresh')
        self.assertEqual((code, d['memory']['owedMb']), (0, self.owed(*[100] * 6)), d)
        self.assertEqual(self.owed(*[100] * 6), 2472)

    def test_agent_scopes_with_an_escaped_label_or_outside_the_agents_slice_count(self):
        # #800: an escaped label (systemd's \x2d) or T3 under a slice of another name never gives 0 agents
        self.m.write(AGENTS + '/t3code-my\\x2dthread-0a1b2c3d.scope/memory.stat', f'anon {100 * MB}\nshmem 0\n')
        self.m.write(AGENTS + '/run-u1.scope/memory.stat', f'anon {100 * MB}\nshmem 0\n')   # any scope in it
        self.m.write(MANAGER + '/app.slice/my-t3.slice/t3code-b-0a1b2c3d.scope/memory.stat',
                     f'anon {100 * MB}\nshmem 0\n')
        self.m.write(MANAGER + '/app.slice/app-t3code.slice/other.service/x.scope/memory.stat', 'anon 1\n')  # no
        for box in (MANAGER + '/app.slice/app-t3code.slice', AGENTS):
            self.m.write(box + '/memory.pressure', CALM)
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['queue']['agents'], 3)
        self.assertEqual(d['memory']['owedMb'], 3 * (self.cost(WRITER) - 100))
        self.assertTrue(any('t3code-b-0a1b2c3d.scope is not below an app-t3code slice' in n for n in d['notes']),
                        d['notes'])

    def test_a_scope_with_no_process_left_counts_nothing_and_an_unreadable_one_still_counts(self):
        """systemd 255 kept hundreds of tmux-spawn-*.scope folders active below one agent slice after their panes
        ended (cgroup.events: populated 0, no process, 0 MB): each owed a whole agent and every start was refused.
        Empty is gone, for this user's agents and plain heavy jobs and another user's alike; a missing, unreadable
        or garbled cgroup.events still counts (fail closed), and so does a folder too young to be sure (systemd makes
        it a moment before it moves the process in) or whose age cannot be read; a live ticket owes its cost however
        its scope reads."""
        def scope(folder, events, age=60):
            self.m.write(folder + '/memory.stat', 'anon 0\nshmem 0\n')
            if events is not None:
                self.m.write(folder + '/cgroup.events', events)
            then = time.time() - age
            os.utime(self.m.root + folder, (then, then))
        self.m.agent('live', 100)
        self.m.write(f'{AGENTS}/t3code-live-0a1b2c3d.scope/cgroup.events', 'populated 1\nfrozen 0\n')
        for i in range(40):                                                     # the leak: 40 empty pane scopes
            scope(f'{AGENTS}/tmux-spawn-{i:08x}-0000-4000-8000-000000000000.scope', 'populated 0\nfrozen 0\n')
        scope(MANAGER + '/heavy.slice/run-empty.scope', 'populated 0\nfrozen 0\n')          # a plain heavy job
        self.m.write(MANAGER + '/heavy.slice/memory.pressure', CALM)
        scope(OTHER + '/app.slice/app-t3code.slice/t3code-z-1.scope', 'populated 0\nfrozen 0\n')  # another user's
        scope(OTHER + '/heavy.slice/run-x1.scope', 'populated 0\nfrozen 0\n')
        self.m.write(OTHER + '/heavy.slice/memory.pressure', CALM)
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(d['queue'], {'running': 0, 'waiting': 0, 'agents': 1}, d['notes'])
        self.assertEqual(d['memory']['owedMb'], self.owed(100))
        self.assertTrue(any(n.startswith('43 empty scope(s) not counted') for n in d['notes']), d['notes'])
        # fail closed: no file (an old kernel or a fake tree), a garbled one, an unreadable one each count in full
        scope(f'{AGENTS}/run-none.scope', None)
        scope(f'{AGENTS}/run-garbled.scope', 'populated\nfrozen 0\n')
        scope(f'{AGENTS}/run-locked.scope', 'populated 0\n')
        real = hf._read

        def refused(path, limit=1 << 16):
            if path.endswith('/run-locked.scope/cgroup.events'):
                raise PermissionError(13, 'Permission denied')
            return real(path, limit)
        with mock.patch.object(hf, '_read', refused):
            d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['queue']['agents'], 4, d['notes'])
        self.assertEqual(d['memory']['owedMb'], 4 * self.cost(WRITER) - 100)
        # just made: systemd has not moved its process in yet, so populated 0 is not proof; nor is an unknown age
        for name in ('run-none', 'run-garbled', 'run-locked'):
            shutil.rmtree(f'{self.m.root}{AGENTS}/{name}.scope')
        scope(f'{AGENTS}/run-starting.scope', 'populated 0\n', age=0)
        scope(f'{AGENTS}/run-ageless.scope', 'populated 0\n')
        real_stat = os.stat

        def no_age(path, *a, **k):
            if str(path).endswith('/run-ageless.scope'):
                raise PermissionError(13, 'Permission denied')
            return real_stat(path, *a, **k)
        with mock.patch.object(hf.os, 'stat', no_age):
            d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['queue']['agents'], 3, d['notes'])
        self.assertEqual(d['memory']['owedMb'], 3 * self.cost(WRITER) - 100)
        self.assertTrue(any(n.startswith('43 empty scope(s) not counted') for n in d['notes']), d['notes'])
        # a live ticket whose scope reads empty (it is between its start and its job) still owes its cost
        for name in ('run-starting', 'run-ageless'):
            shutil.rmtree(f'{self.m.root}{AGENTS}/{name}.scope')
        build = 'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job']
        self.m.job('build', BUILD_MB, seq=7)
        scope(MANAGER + '/heavy.slice/run-j7.scope', 'populated 0\n')
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['queue']['running'], 1, d['notes'])
        self.assertEqual(d['memory']['owedMb'], self.cost(WRITER) - 100 + self.cost(build))

    def test_heavy_jobs_live_waiting_stale_and_garbled(self):
        build = 'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job']
        self.m.job('build', BUILD_MB, demand_mb=1000)                       # live, admitted
        self.m.job('build', BUILD_MB, state='waiting')                      # counted as waiting only
        self.m.job('build', BUILD_MB, hold=False)                           # its heavy is gone: not counted, not removed
        code, d = self.facts('--kind', build)
        self.assertEqual(d['queue'], {'running': 1, 'waiting': 1, 'agents': 0})
        self.assertEqual(d['memory']['owedMb'], self.cost(build) - 1000)
        self.assertEqual(len(os.listdir(os.path.join(self.m.queue, 'heavy.slice'))), 3)
        self.m.job('?', 0, raw='{not json')                             # live but unreadable: the expensive default
        d = self.facts('--fresh')[1]
        self.assertEqual(d['queue']['running'], 2)
        self.assertEqual(d['memory']['owedMb'], self.cost(build) - 1000 + self.cost(RULE['unknownKinds']['job']))

    def test_waiters_of_another_kit_and_with_a_failing_check_are_noted(self):
        """#2886: `heavy facts` was clean while every waiter of an older kit got an error at each look; it names them."""
        kit = os.path.dirname(os.path.dirname(os.path.realpath(HEAVY)))
        for n, more in enumerate(({'kit': kit}, {}, {'kit': kit, 'checkError': 'heavy facts: exit 1 (broken)'}), 1):
            self.m.job('build', BUILD_MB, state='waiting', seq=n, raw=json.dumps(dict(
                {'v': 1, 'kind': 'build', 'mb': BUILD_MB, 'pid': n, 'seq': n, 'state': 'waiting',
                 'scope': f'run-j{n}.scope'}, **more)))
        notes = [n for n in self.facts('--fresh')[1]['notes'] if n.startswith('waiting job')]
        self.assertEqual(notes, ['waiting job build (pid 2) runs an older kit, not the one installed now',
                                 'waiting job build (pid 3): its capacity check gives an error, not an answer: '
                                 'heavy facts: exit 1 (broken)'])

    def test_a_jobs_labelled_containers_count_as_its_demand(self):
        """#2698: Docker runs a job's container outside its scope, so its memory was in the machine's reading and
        in the job's debt too. The cgroups its heavy noted (lib/heavy_queue.py note_containers) count as the job's
        demand; without a note it owes its cost less its scope, as before."""
        build = 'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job']
        self.m.job('build', BUILD_MB, demand_mb=11)
        container = MANAGER[len('/sys/fs/cgroup'):] + '/user.slice/docker-' + 'c' * 64 + '.scope'
        self.m.write('/sys/fs/cgroup' + container + '/memory.stat', f'anon {1000 * MB}\nshmem 0\n')
        self.assertEqual(self.facts('--kind', build)[1]['memory']['owedMb'], self.cost(build) - 11)
        with open(os.path.join(self.m.queue, 'heavy.slice', 'c-run-j1.scope.json'), 'w') as f:
            json.dump({'v': 1, 'scope': 'run-j1.scope', 'pid': os.getpid(), 'cgroups': [container]}, f)
        self.assertEqual(self.facts('--kind', build, '--fresh')[1]['memory']['owedMb'], self.cost(build) - 1011)

    def test_a_hold_without_named_containers_says_so_and_named_ones_come_off_it(self):
        """#2467: 9100 MB held for a server start whose servers already used 4600 MB of it."""
        ticket = {'v': 1, 'kind': 'server.wake', 'mb': 9100, 'pid': os.getpid(), 'seq': 1, 'state': 'admitted',
                  'scope': 'run-j1.scope', 'hold': True}
        build = 'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job']
        self.m.job('server.wake', 9100, demand_mb=0, raw=json.dumps(ticket))
        before = self.facts('--kind', build)[1]
        self.assertEqual(len([n for n in before['notes'] if 'server.wake' in n and '--containers' in n]), 1)
        with open(os.path.join(self.m.queue, 'heavy.slice', f't-1-{os.getpid()}.json'), 'w') as f:
            json.dump(dict(ticket, containers='net=a'), f)
        container = '/docker/' + 'c' * 64
        self.m.write('/sys/fs/cgroup' + container + '/memory.stat', f'anon {4600 * MB}\nshmem 0\n')
        with open(os.path.join(self.m.queue, 'heavy.slice', 'c-run-j1.scope.json'), 'w') as f:
            json.dump({'v': 1, 'scope': 'run-j1.scope', 'pid': os.getpid(), 'cgroups': [container], 'hold': True}, f)
        after = self.facts('--kind', build, '--fresh')[1]
        self.assertEqual(before['memory']['owedMb'] - after['memory']['owedMb'], 4600)
        self.assertFalse([n for n in after['notes'] if '--containers' in n])

    def test_a_heavy_scope_whose_heavy_is_gone_is_no_job_and_the_first_job_still_starts(self):
        """#2624: a cancelled CI job left a plain heavy scope whose heavy (and guard) were gone: counted as a running
        job owing unknownKinds.job's whole cost, it took the first-job floor and ~3 GB from every job of its slice for
        a day. With each process's parent in the scope, pid 1 or the user manager, its heavy is gone: no job, no
        debt (its memory is in MemAvailable already). A live heavy (a parent outside) and a kept scope still count."""
        unknown = RULE['unknownKinds']['job']

        def scope(name, procs):
            folder = f'{MANAGER}/heavy.slice/{name}'
            self.m.write(folder + '/memory.stat', f'anon {200 * MB}\nshmem 0\n')
            self.m.write(folder + '/cgroup.events', 'populated 1\nfrozen 0\n')
            self.m.write(folder + '/cgroup.procs', ''.join(f'{pid}\n' for pid, _ in procs))
            for pid, ppid in procs:
                self.m.write(f'/proc/{pid}/stat', f'{pid} (python3 x) S {ppid} {pid} {pid} 0 -1\n')
        self.m.write(MANAGER + '/init.scope/cgroup.procs', '900\n')
        scope('heavy-gradle-0a1b2c3d.scope', [(901, 900), (902, 901)])     # reparented to the user manager
        scope('heavy-sh-0a1b2c3e.scope', [(911, 1)])                       # to pid 1
        self.m.write(OTHER + '/init.scope/cgroup.procs', '950\n')
        self.m.write(OTHER + '/heavy.slice/memory.pressure', CALM)
        folder = OTHER + '/heavy.slice/heavy-x-0a1b2c3f.scope'              # another user's, its heavy gone too
        self.m.write(folder + '/memory.stat', f'anon {200 * MB}\nshmem 0\n')
        self.m.write(folder + '/cgroup.procs', '951\n')
        self.m.write('/proc/951/stat', '951 (x) S 950 951 951 0 -1\n')
        code, d = self.facts('--kind', unknown, '--fresh')
        self.assertEqual(d['queue']['running'], 0, d['notes'])
        self.assertEqual(d['memory']['owedMb'], 0, d['notes'])
        self.assertTrue(any(n.startswith('3 heavy scope(s) whose heavy is gone') for n in d['notes']), d['notes'])
        self.assertEqual(code, 0, d)
        # a live heavy (the parent of its command, outside the scope), a kept scope and a parent that cannot be
        # read are jobs as before (fail closed)
        scope('heavy-sh-1a1b2c3d.scope', [(921, 920)])
        scope('heavy-keep-sh-1a1b2c3e.scope', [(931, 900)])
        scope('heavy-sh-1a1b2c3f.scope', [(941, 900), (942, 941)])
        os.remove(f'{self.m.root}/proc/942/stat')
        d = self.facts('--kind', unknown, '--fresh')[1]
        self.assertEqual(d['queue']['running'], 3, d['notes'])
        self.assertEqual(d['memory']['owedMb'], 3 * (self.cost(unknown) - 200), d['notes'])

    def test_basic_tier_counts_no_agents_so_it_is_never_free(self):
        self.m.agent('a', 100)
        full = self.facts()[1]
        os.unlink(self.m.root + '/sys/fs/cgroup/cgroup.controllers')
        code, d = self.facts('--fresh')
        self.assertEqual(d['tier'], 'basic')
        self.assertEqual(d['queue']['agents'], 0)
        m = RULE['margin']
        base100 = max(m['minMb'] * 100, 16384 * m['totalPercent'])
        self.assertEqual(full['memory']['marginMb'], -(-base100 // 100))
        self.assertEqual(d['memory']['marginMb'], -(-base100 * m['noSwapOrNoCapsPercent'] // 10000))
        self.assertGreater(d['memory']['marginMb'], full['memory']['marginMb'])
        self.assertIn(hf.BASIC_WHY, d['notes'])
        for args in ((), ('--kind', WRITER), ('--kind', 'build'), ('--mb', '1')):
            code, d = self.facts(*args)
            self.assertEqual((code, d['free'], set(d['fits'].values())), (75, False, {0}), args)
            self.assertIn('basic tier', d['reason'])
        self.m.write('/sys/fs/cgroup/cgroup.controllers', 'memory\n')      # cgroup v2, no user manager, no user.slice
        shutil.rmtree(self.m.root + '/sys/fs/cgroup/user.slice')           # (a cgroup namespace, say)
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual((code, d['tier'], set(d['fits'].values())), (75, 'basic', {0}))

    def test_the_memory_cap_the_work_runs_under_is_its_room(self):
        # #951 point 1: the shared reader caps only the cgroup root; a CI runner's service with MemoryMax= (machine
        # tier: its work runs in its own cgroup) or a user-<uid>.slice with one (full tier: heavy jobs and agents
        # start under the user manager) was told OK for a size that fits the machine but not that cap
        mib = 1024 * 1024
        def cap(folder, high='max', mx='max', current=None, inactive=0):
            for name, v in (('memory.high', high), ('memory.max', mx)):
                self.m.write(f'{folder}/{name}', v if isinstance(v, str) else f'{v * mib}\n')
            if current is not None:
                self.m.write(folder + '/memory.current', f'{current * mib}\n')
                self.m.write(folder + '/memory.stat', f'anon 1\ninactive_file {inactive * mib}\n')
        self.assertEqual(self.facts('--mb', '64')[1]['memory']['availableMb'], 12288)
        user = f'/sys/fs/cgroup/user.slice/user-{UID}.slice'
        cap(user, mx=4096, current=1536, inactive=512)              # 1 GB used, 512 MB clean cache that can go
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['tier'], d['memory']['availableMb']), (0, 'full', 3072), d.get('reason'))
        self.assertTrue(any(n.startswith(f'memory cap of {user[len("/sys/fs/cgroup"):]}: 4096 MB')
                            for n in d['notes']), d['notes'])
        code, d = self.facts('--mb', '3500', '--fresh')
        self.assertEqual(code, 75, 'fits the machine, not the cap')
        # #2732: the busy reason says which memory holds it: the user slice's cap, not the machine's
        self.assertIn(f'held by the memory cap of {user[len("/sys/fs/cgroup"):]} (4096 MB, 3072 MB of it free)',
                      d['reason'])
        self.assertEqual(self.facts('--mb', '64')[1]['memory']['availableMb'], 3072, 'runs again: the cache')
        # #2732, #2773: reclaimable slab and the clean active cache are free too, all of them as MemAvailable counts
        # them (capacity_readings.cgroup_held): 8325 MB used of a 9216 MB cap leave 9216 - (8325 - 4688 - 2394) =
        # 7973 MB, not the 6582 of half of them (#2732) or the 5087 of inactive_file alone
        cap(user, mx=9216, current=8325)
        self.m.write(user + '/memory.stat', f'anon {1094 * mib}\ninactive_file {4196 * mib}\nactive_file {596 * mib}\n'
                     f'file_mapped {100 * mib}\nfile_dirty {4 * mib}\nfile_writeback 0\n'
                     f'slab_reclaimable {2394 * mib}\n')
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['availableMb'], 7973)
        cap(user, high=2048, mx=4096, current=1536, inactive=512)  # memory.high below memory.max: the tighter one
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['availableMb'], 1024)
        cap(MANAGER, mx=512, current=0)                             # the manager's own cap, below the slice's
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['availableMb'], 512)
        for path in (MANAGER + '/memory.high', MANAGER + '/memory.max'):
            os.unlink(self.m.root + path)                           # no memory controller there: no cap
        cap(user, high='max', mx='max', current=1536)
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['availableMb'], 12288, '"max": none')
        cap(user, mx='garbage\n')                                   # a cap that cannot be read: busy for every kind
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['memory']['availableMb']), (75, None))
        self.assertTrue(any('cannot be read' in n for n in d['notes']), d['notes'])
        cap(user, mx=4096)
        os.unlink(self.m.root + user + '/memory.current')           # its use cannot be read: no room known
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['availableMb'], None)
        shutil.rmtree(self.m.root + user)                           # (user.slice stays: the machine tier)
        # the machine tier: the caller's own cgroup and every one above it
        runner = '/sys/fs/cgroup/system.slice/runner.service'
        self.m.write('/proc/self/cgroup', '0::/system.slice/runner.service\n')
        cap(runner, mx=8192, current=512)
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['tier'], d['memory']['availableMb']), (0, 'machine', 7680), d.get('reason'))
        self.assertEqual(self.facts('--mb', '7000', '--fresh')[0], 75, 'fits the machine, not the cap')
        cap('/sys/fs/cgroup/system.slice', mx=4096, current=256)
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['availableMb'], 3840)
        self.m.write('/proc/self/cgroup', '0::/system.slice/other.service\n')   # another caller, not capped itself
        d = self.facts('--mb', '64')[1]                             # the cached machine readings, its own caps
        self.assertEqual(d['memory']['availableMb'], 3840, 'its parent\'s cap holds it too')
        self.m.write('/proc/self/cgroup', '0::/user.slice/x.scope\n')            # no cap on its way
        self.assertEqual(self.facts('--mb', '64')[1]['memory']['availableMb'], 12288, 'never another\'s cached cap')
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual((d['tier'], d['memory']['availableMb']), ('machine', 12288))
        m = RULE['margin']
        wide = -(-max(m['minMb'] * 100, 16384 * m['totalPercent']) * m['noSwapOrNoCapsPercent'] // 10000)
        self.assertEqual(d['memory']['marginMb'], wide, 'the caller\'s own work runs in no heavy scope: no piece caps')

    def in_slices(self, path):
        """The caller's process in a scope below the cgroup `path`, every level of it there with no limit."""
        self.m.write('/proc/self/cgroup', f'0::{path[len("/sys/fs/cgroup"):]}/run-r1.scope\n')
        at = path
        while at != '/sys/fs/cgroup':
            self.room(at)
            at = os.path.dirname(at)

    def room(self, folder, limit='max', used=0, cache=0, cpu=0.0):
        """A cgroup's memory limit and use in MB (cache: clean cache that can go) and its CPU pressure in percent."""
        for name, text in (('memory.max', limit if limit == 'max' else limit * MB), ('memory.high', 'max'),
                           ('memory.current', used * MB), ('memory.stat', f'anon 1\ninactive_file {cache * MB}'),
                           ('cpu.pressure', f'some avg10={cpu:.2f} avg60=0.00 avg300=0.00 total=0')):
            self.m.write(f'{folder}/{name}', f'{text}\n')

    LIGHT = {'T3_CAPACITY_BOX': 'ci-light.slice'}

    def test_only_a_live_capped_descendant_can_explain_a_slice_with_room(self):
        box = MANAGER + '/heavy.slice'
        child = box + '/run-j1.scope/nested'
        self.m.job('job-test', 768, 357)
        self.room(box, 8192, 1024)
        self.room(child, used=357)
        self.m.write(child + '/memory.high', str(357 * MB))
        self.m.write(child + '/memory.pressure', psi(12, 11.5))
        self.m.write(box + '/memory.pressure', psi(12, 11.5))
        self.m.write('/proc/pressure/memory', psi(6, 5.85))
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'ok')
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'ok')  # same cached sample
        for reason in ('slice full', 'slice unknown', 'child gone', 'other slice'):
            with self.subTest(reason):
                self.room(box, 8192, 8192 if reason == 'slice full' else 1024)
                if reason == 'slice unknown':
                    os.unlink(self.m.root + box + '/memory.high')
                if reason == 'child gone':
                    shutil.rmtree(self.m.root + child)
                if reason == 'other slice':
                    self.room(box + '-other', 357, 357)
                    self.m.write(box + '-other/memory.pressure', psi(12, 11.5))
                os.unlink(self.m.cache)  # each refusal must stand on its own
                self.assertEqual(self.facts('--mb', '64')[1]['level'], 'severe')

    def test_the_slice_a_job_names_is_its_room_and_its_cpu(self):
        # #1711: a job in a slice of the user manager (full tier: the caps are the manager's and above it) was told OK
        # for what fits the machine, not the slice it runs in. $T3_CAPACITY_BOX names that slice: its memory room and
        # its CPU pressure count too, per call (the cache is the machine's)
        box = MANAGER + '/ci.slice/ci-light.slice'
        self.in_slices(box)
        self.room(box, 4096, used=1536, cache=512, cpu=95)
        self.assertEqual(self.facts('--kind', 'job-build')[0], 0, 'without the setting: the machine alone')
        code, d = self.facts('--kind', 'job-build', env=self.LIGHT)
        self.assertEqual((code, d['memory']['availableMb'], d['cpu']['pressureSome10']), (75, 3072, 95.0), d['notes'])
        self.assertIn('job-build: cpu pressure 95%', d['reason'])
        self.assertIn('T3_CAPACITY_BOX ci-light.slice', d['reason'], 'it says which check refused')
        code, d = self.facts('--kind', WRITER, env=self.LIGHT)
        self.assertEqual(code, 75, 'an agent is braked by the slice CPU too (#882 S7)')
        self.assertIn(f'{WRITER}: cpu pressure 95%', d['reason'])
        self.room(box, 4096, used=1536, cache=512, cpu=1)
        self.assertEqual(self.facts('--mb', '2048', env=self.LIGHT)[0], 0)
        self.assertEqual(self.facts('--mb', '3500', env=self.LIGHT)[0], 75, 'fits the machine, not the slice')
        self.assertEqual(self.facts('--mb', '3500')[0], 0, 'a caller without it: never the slice\'s cached room')

    def test_a_small_slice_never_makes_a_full_machine_ok(self):
        # #1711: the margin was worked out from the slice's limit while the available memory was still the machine's,
        # so a 64 GB machine at level severe said OK to a job that named its empty 8 GB slice
        box = MANAGER + '/ci.slice/ci-light.slice'
        self.in_slices(box)
        self.room(box, 8192)
        for avail, mb, want in ((8000, 3072, 75), (8000, 6000, 75), (3000, 1024, 75), (2100, 1024, 75),
                                (30000, 3072, 0)):
            with self.subTest(avail=avail, mb=mb):
                self.m.write('/proc/meminfo', self.m.meminfo(65536, avail))
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.m.cache)                         # a first reading: no level carried on
                alone, d1 = self.facts('--mb', str(mb))
                named, d2 = self.facts('--mb', str(mb), env=self.LIGHT)
                self.assertEqual((alone, named), (want, want), (d1, d2))
                self.assertEqual(d2['level'], d1['level'])
                self.assertLessEqual(d2['memory']['freeMb'], d1['memory']['freeMb'])
                self.assertTrue(all(d2['fits'][k] <= n for k, n in d1['fits'].items()), (d1['fits'], d2['fits']))

    def test_a_calm_slice_does_not_lift_the_machines_load_brake(self):
        # no CPU pressure reading on the machine: its load brakes a job, whatever the slice's own pressure says
        box = MANAGER + '/ci.slice/ci-light.slice'
        self.in_slices(box)
        self.m.write('/proc/loadavg', '99.00 1.00 0.50 2/300 4000\n')
        for env in ({}, self.LIGHT):
            code, d = self.facts('--kind', 'job-build', env=env)
            self.assertEqual(code, 75, d)
            self.assertIn('cpu load 99', d['reason'])

    def test_a_full_slice_above_the_named_one_is_busy(self):
        # a limit on ci.slice binds everything in ci-light.slice; so does one on an outer slice of the same name
        for top in (MANAGER, '/sys/fs/cgroup/system.slice'):
            for above, box in (('/ci.slice', '/ci.slice/ci-light.slice'),
                               ('/ci.slice/ci-light.slice', '/ci.slice/ci-light.slice/x.slice/ci-light.slice')):
                with self.subTest(top=top, above=above):
                    self.in_slices(top + box)
                    self.assertEqual(self.facts('--mb', '1024', env=self.LIGHT)[0], 0)
                    self.room(top + above, 4096, used=4096)
                    code, d = self.facts('--mb', '1024', env=self.LIGHT)
                    self.assertEqual((code, d['memory']['availableMb']), (75, 0), d)
                    self.room(top + above, 4096, cpu=95)
                    self.room(top + box, 8192, cpu=1)
                    code, d = self.facts('--kind', 'job-build', env=self.LIGHT)
                    self.assertEqual((code, d['cpu']['pressureSome10']), (75, 95.0), d)

    def test_a_named_slice_that_cannot_be_checked_is_busy_for_every_kind(self):
        box = MANAGER + '/ci.slice/ci-light.slice'

        def busy(why, name='ci-light.slice'):
            for ask in (('--mb', '64'), ('--kind', WRITER)):
                code, d = self.facts(*ask, env={'T3_CAPACITY_BOX': name})
                self.assertEqual((code, d['memory']['availableMb']), (75, None), d)
                self.assertIn(why, d['reason'])
                self.assertTrue(any(n.startswith('memory cap of ') and why in n for n in d['notes']), d['notes'])
        self.in_slices(box)
        for name, why in (('ci-heavy.slice', 'does not run in it'), ('../x.slice', 'not a slice name'),
                          ('ci-light', 'not a slice name'), ('', 'not a slice name')):
            with self.subTest(name=name):
                busy(why, name)
        for folder in (box, MANAGER + '/ci.slice'):                 # the named one, and one above it
            for name, text in (('memory.max', None), ('memory.high', None), ('memory.max', 'garbage\n'),
                               ('memory.current', None), ('cpu.pressure', 'garbage\n')):
                with self.subTest(folder=folder, name=name, text=text):
                    self.in_slices(box)
                    self.room(folder, 8192)
                    if text is None:
                        os.unlink(f'{self.m.root}{folder}/{name}')
                    else:
                        self.m.write(f'{folder}/{name}', text)
                    busy('its use cannot be read' if name == 'memory.current' else f'{name} cannot be read')
        with self.subTest('a kernel without CPU pressure: the memory decides, with a note'):
            self.in_slices(box)
            os.unlink(f'{self.m.root}{box}/cpu.pressure')
            code, d = self.facts('--kind', 'job-build', env=self.LIGHT)
            self.assertEqual(code, 0, d)
            self.assertTrue(any('no cpu pressure reading' in n for n in d['notes']), d['notes'])
        with self.subTest('its folder is not there (a sandbox that shows part of the tree)'):
            shutil.rmtree(self.m.root + box)
            busy('cannot be seen')
        with self.subTest('no /proc/self/cgroup'):
            os.unlink(self.m.root + '/proc/self/cgroup')
            busy('does not run in it')

    def test_ready_refuses_a_slice_that_cannot_be_checked_at_once(self):
        # heavy's own start reads the setting too, and no wait makes a wrong name right
        box = MANAGER + '/ci.slice/ci-light.slice'
        self.in_slices(box)
        for name, why in (('ci-light.slice', None), ('ci-heavy.slice', 'does not run in it'), ('', 'not a slice name')):
            with self.subTest(name=name), mock.patch.object(hf, 'ROOT', self.m.root), \
                    mock.patch.dict(os.environ, self.m.env(T3_CAPACITY_BOX=name), clear=True):
                got = hf.ready(hq, 'heavy.slice')
                self.assertIsNone(got) if why is None else self.assertIn(why, got or '')

    def test_a_cgroup_path_outside_the_namespace_root_is_busy_not_uncapped(self):
        # #996 item 5: /proc/self/cgroup names a path above the cgroup namespace's root (`0::/..`) for a process
        # outside it. That path cannot be read, so its caps are unknown: busy for every kind, never "no cap" as for
        # the root itself
        shutil.rmtree(self.m.root + MANAGER)                        # the machine tier: the caller's own cgroup
        for line in ('0::/..', '0::/../other.slice', '0::/system.slice/../..', '0::/./x'):
            with self.subTest(line=line):
                self.m.write('/proc/self/cgroup', line + '\n')
                for _ in range(2):                                  # runs again: the same answer
                    code, d = self.facts('--mb', '64', '--fresh')
                    self.assertEqual((code, d['memory']['availableMb']), (75, None), d['notes'])
                    self.assertTrue(any('cannot be used' in n for n in d['notes']), d['notes'])
        for line in ('0::/', '0:://'):                              # the root (a namespace's): the shared reader's
            with self.subTest(line=line):
                self.m.write('/proc/self/cgroup', line + '\n')
                code, d = self.facts('--mb', '64', '--fresh')
                self.assertEqual((code, d['memory']['availableMb']), (0, 12288), d['notes'])

    def test_ready_refuses_a_cgroup_outside_the_namespace_at_once(self):
        # #998 item 2: a caller outside its cgroup namespace (`0::/..`, no user manager) is busy for every kind, and
        # that never clears; ready() let heavy wait its whole --wait (7200 s) for it. Now ready() refuses it at once
        def ready():
            with mock.patch.dict(os.environ, self.m.env(), clear=True), mock.patch.object(hf, 'ROOT', self.m.root):
                return hf.ready(hq, 'heavy.slice')
        shutil.rmtree(self.m.root + MANAGER)                        # the machine tier: the caller's own cgroup
        for line in ('0::/..', '0::/../other.slice', '0::/system.slice/../..', '0::/./x'):
            with self.subTest(line=line):
                self.m.write('/proc/self/cgroup', line + '\n')
                for _ in range(2):                                  # runs again: the same answer
                    why = ready() or ''
                    self.assertIn('outside this cgroup namespace', why)
                    self.assertIn('never free', why)
        for text in ('0::/\n', '0::/user.slice/x.scope\n', '', '1:memory:/x\n'):    # root, plain, empty, v1 alone
            with self.subTest(text=text):
                self.m.write('/proc/self/cgroup', text)
                self.assertIsNone(ready())
        os.unlink(self.m.root + '/proc/self/cgroup')                # no /proc: nothing above the root to refuse
        self.assertIsNone(ready())

    def test_ready_refuses_a_basic_tier_machine_at_once(self):
        # #981 leftover 2: a basic tier is never free, so a plain heavy there waited its whole --wait (7200 s) for an
        # answer that never comes; ready() (asked before any wait) names it, as it names a kit that cannot answer
        def ready(slice_name='heavy.slice'):
            with mock.patch.dict(os.environ, self.m.env(), clear=True), mock.patch.object(hf, 'ROOT', self.m.root):
                return hf.ready(hq, slice_name)
        self.assertIsNone(ready())
        self.assertIsNone(ready(), 'runs again: the same answer')
        box = self.m.root + MANAGER + '/heavy.slice'
        shutil.rmtree(box)                                          # no heavy job ran yet: no box, still fine
        self.assertIsNone(ready())
        controllers = self.m.root + '/sys/fs/cgroup/cgroup.controllers'
        os.unlink(controllers)                                      # no cgroup v2
        self.assertIn('basic tier', ready() or '')
        self.assertIn('no cgroup v2', ready())
        self.m.write('/sys/fs/cgroup/cgroup.controllers', '')       # v2, empty: still v2
        self.assertIsNone(ready())
        shutil.rmtree(self.m.root + MANAGER)                        # no manager, user.slice: the machine tier
        self.assertIsNone(ready())
        shutil.rmtree(self.m.root + '/sys/fs/cgroup/user.slice')    # neither
        self.assertIn('basic tier', ready() or '')
        os.makedirs(box)
        if os.geteuid() != 0:                                       # root lists every folder
            os.chmod(controllers, 0)                                # unreadable: not known to be v2
            self.addCleanup(os.chmod, controllers, 0o644)
            self.assertIn('basic tier', ready() or '')
            os.chmod(controllers, 0o644)
            os.chmod(box, 0)                                        # a heavy box that cannot be listed
            self.addCleanup(os.chmod, box, 0o755)
            self.assertIn('cannot be listed', ready() or '')
            os.chmod(box, 0o755)
            self.assertIsNone(ready())
        self.assertIsNone(ready(None), 'no slice named (another caller): no box to list')

    def test_delegated_service_counts_its_jobs_and_caps_the_whole_unit(self):
        shutil.rmtree(self.m.root + '/sys/fs/cgroup/user.slice')
        service = '/work.slice/build.service'
        root = '/sys/fs/cgroup' + service
        self.m.write('/proc/self/cgroup', f'0::{service}/heavy-agents\n')
        self.m.write(root + '/cgroup.procs', '')
        self.m.write(root + '/heavy-agents/cgroup.procs', '123\n')
        self.m.write(root + '/memory.max', str(8192 * MB))
        self.m.write(root + '/memory.current', str(1024 * MB))
        self.m.write(root + '/memory.stat', f'anon {1024 * MB}\ninactive_file 0\nshmem 0\n')
        self.m.write(root + '/cgroup.controllers', 'memory pids\n')
        self.m.write(root + '/cgroup.subtree_control', 'memory\n')
        scope = 'heavy-compile-a1.scope'
        self.m.write(root + '/heavy.slice/' + scope + '/memory.stat', f'anon {256 * MB}\nshmem 0\n')
        self.m.write(root + '/heavy.slice/memory.pressure', CALM)
        d = self.facts('--fresh')[1]
        self.assertEqual((d['tier'], d['queue']['running'], d['memory']['availableMb']), ('full', 1, 7168))
        self.m.write('/proc/self/cgroup', f'0::{service}/heavy.slice/{scope}\n')
        with mock.patch.object(hf, 'ROOT', self.m.root):
            self.assertEqual(hf.own_job('heavy.slice'), scope)
        self.m.write(root + '/memory.max', 'max')
        self.assertEqual(self.facts('--fresh')[1]['tier'], 'basic')

    def test_no_user_manager_gets_the_machine_wide_answer(self):
        # #844: a CI runner's user (no lingering, no login session) has no user manager; every other user's agents
        # and heavy jobs are still read from user.slice, so it gets the answer a caller with a manager gets
        self.m.write(OTHER + '/heavy.slice/run-x1.scope/memory.stat', f'anon {10 * MB}\nshmem 0\n')
        self.m.write(OTHER + '/heavy.slice/memory.pressure', CALM)
        self.m.write(OTHER + '/app.slice/app-t3code.slice/t3code-z-1.scope/memory.stat', f'anon {10 * MB}\nshmem 0\n')
        answers = {}
        for tier in ('full', 'machine'):
            if tier == 'machine':
                shutil.rmtree(self.m.root + MANAGER)
            answers[tier] = [self.facts(*args, '--fresh') for args in (('--kind', WRITER), ('--mb', '1024'))]
        m = RULE['margin']
        wide = -(-max(m['minMb'] * 100, 16384 * m['totalPercent']) * m['noSwapOrNoCapsPercent'] // 10000)
        for (code, d), (full_code, full) in zip(answers['machine'], answers['full']):
            self.assertEqual((code, d['free'], d['tier'], d['level']), (0, True, 'machine', 'ok'), d.get('reason'))
            self.assertEqual((full_code, full['tier']), (0, 'full'))
            self.assertEqual(d['queue'], full['queue'])
            # #951: the caller's own work runs in no heavy scope, so no piece caps: the rule's wider margin
            self.assertEqual(d['memory']['marginMb'], wide)
            self.assertGreater(wide, full['memory']['marginMb'])
            same = ('availableMb', 'reservedMb', 'owedMb', 'holdMb', 'costMb', 'swapFreeMb', 'swapUsedPercent')
            self.assertEqual({k: d['memory'][k] for k in same}, {k: full['memory'][k] for k in same})
            self.assertEqual(d['memory']['freeMb'], full['memory']['freeMb'] - (wide - full['memory']['marginMb']))
            for k in d['fits']:
                self.assertLessEqual(d['fits'][k], full['fits'][k], k)
            self.assertEqual(d['queue'], {'running': 1, 'waiting': 0, 'agents': 1})
            self.assertIn(hf.MACHINE_WHY, d['notes'])
            self.assertNotIn(hf.BASIC_WHY, d['notes'])
        code, d = self.facts('--mb', '99999', '--fresh')
        self.assertEqual((code, d['tier']), (75, 'machine'))
        self.assertIn('machine-wide numbers', d['reason'])
        self.m.write(OTHER + '/app.slice/app-t3code.slice/t3code-z-2.scope/memory.stat', 'anon 0\nshmem 0\n')
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['queue']['agents'], 2, 'still counts every user\'s agents')

    def test_the_machine_and_full_tiers_see_every_person_s_reservations(self):
        # #945: a caller with no user manager is often another user (a CI runner, root) with another home: it reads
        # every person's reserve.d, so it never takes the room the owner keeps; one it cannot read: never free
        owner_home = '/home/owner'
        uid = 4000000001
        self.m.write('/etc/login.defs', 'UID_MIN 1000\nUID_MAX 4294967294\n')
        self.m.write('/etc/passwd', f'root:x:0:0::/root:/bin/sh\nowner:x:{uid}:{uid}::{owner_home}:/bin/sh\n'
                                    f'me:x:{UID}:{UID}::/home/me:/bin/sh\n')
        os.chmod(self.m.root + '/etc', 0o755)        # the machine file's folders: no one else can write them
        game = os.path.join(self.tmp, 'game')
        conf = owner_home + '/.config/t3-capacity/reserve.d'      # in the fake machine
        owner_reserve = self.m.root + conf
        self.m.write(conf + '/game.conf', f'1536 {game}/\n')
        self.m.write('/root/.config/t3-capacity/reserve.d/x.conf', '9999 /x/\n')       # root: not read
        self.m.write('/home/me/.config/t3-capacity/reserve.d/x.conf', '9999 /x/\n')    # the caller's: its own dir
        self.m.process(4001, game, 300)             # the caller's process in the owner's folder: not the owner's use
        os.makedirs(self.m.root + OTHER)
        full = self.facts('--mb', '64')[1]
        self.assertEqual((full['tier'], full['memory']['holdMb']), ('full', 1536), '#800: the full tier sees it too')
        if os.geteuid() != 0:                       # #800: in the full tier one that cannot be read is a note
            os.chmod(owner_reserve, 0)
            code, d = self.facts('--mb', '64', '--fresh')
            os.chmod(owner_reserve, 0o755)
            self.assertEqual((code, d['tier'], d['memory']['holdMb']), (0, 'full', 0), d.get('reason'))
            self.assertIn('reservations of user owner cannot be read (Permission denied): not counted', d['notes'])
        shutil.rmtree(self.m.root + MANAGER)
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['tier']), (0, 'machine'), d.get('reason'))
        self.assertEqual(d['memory']['holdMb'], 1536, (d['reservations'], d['notes']))
        self.assertEqual([(r['name'], r['mb'], r['useMb']) for r in d['reservations']], [('owner:game', 1536, 0)])
        room = d['memory']['freeMb']
        os.unlink(owner_reserve + '/game.conf')
        free = self.facts('--mb', '64', '--fresh')[1]['memory']['freeMb']
        self.assertEqual(free, room + 1536)
        self.m.write(conf + '/game.conf', f'1536 {game}/\n')
        code, d = self.facts('--mb', str(room + 1), '--fresh', cwd=self.work)
        self.assertEqual(code, 75, 'it fits only in the owner\'s reserved room')
        code, d = self.facts('--mb', str(room + 1), '--fresh', cwd=game)
        self.assertEqual(code, 0, 'a caller working in the reserved folder is the work it is kept for')
        os.mkfifo(owner_reserve + '/pipe.conf')     # never waits on a FIFO; not a plain file: cannot be read
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['tier'], set(d['fits'].values())), (75, 'basic', {0}))
        self.assertTrue(any(n.startswith('reservation owner:pipe.conf cannot be read') for n in d['notes']), d['notes'])
        os.unlink(owner_reserve + '/pipe.conf')
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['tier'], 'machine')
        if os.geteuid() != 0:                       # root reads every folder
            os.chmod(owner_reserve, 0)              # a home closed to others (mode 750 or 700)
            self.addCleanup(os.chmod, owner_reserve, 0o755)
            code, d = self.facts('--mb', '64', '--fresh')
            self.assertEqual((code, d['tier']), (75, 'basic'))
            self.assertTrue(any('reservations of user owner cannot be read' in n for n in d['notes']), d['notes'])
            os.chmod(owner_reserve, 0o755)
        os.makedirs(self.m.root + '/sys/fs/cgroup/user.slice/user-4000000002.slice')   # a session, no home known
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['tier']), (75, 'basic'))
        self.assertTrue(any('user 4000000002 has a session' in n for n in d['notes']), d['notes'])

    def test_a_folder_the_machine_file_names_holds_a_person_s_reservations_when_their_home_is_closed(self):
        # #844, #800 item 2: a CI runner's user cannot read the owner's home (750 is a common default), so the
        # machine tier was "never free" there. The owner names an open folder in heavy.capacity.reserveDirs; it is
        # read for that person in place of their home's, by every caller.
        uid = 4000000001
        self.m.write('/etc/login.defs', 'UID_MIN 1000\nUID_MAX 4294967294\n')
        self.m.write('/etc/passwd', f'owner:x:{uid}:{uid}::/home/owner:/bin/sh\nme:x:{UID}:{UID}::/home/me:/bin/sh\n')
        os.chmod(self.m.root + '/etc', 0o755)
        game = os.path.join(self.tmp, 'game')
        closed = self.m.root + '/home/owner/.config/t3-capacity/reserve.d'
        self.m.write('/home/owner/.config/t3-capacity/reserve.d/game.conf', f'1536 {game}/\n')
        listed = '/var/lib/t3-capacity/owner/reserve.d'
        self.m.write(listed + '/game.conf', f'1536 {game}/\n')
        os.makedirs(self.m.root + OTHER)
        shutil.rmtree(self.m.root + MANAGER)        # the machine tier: a caller with no user manager
        if os.geteuid() != 0:                       # root reads every folder: no closed home to show
            os.chmod(closed, 0)
            self.addCleanup(os.chmod, closed, 0o755)
            code, d = self.facts('--mb', '64', '--fresh')
            self.assertEqual((code, d['tier']), (75, 'basic'), 'before: a closed home is never free')
        dirs = [{'user': 'owner', 'dir': listed}]
        self.machine_file({'version': 1, 'heavy': {'capacity': {'reserveDirs': dirs}}})
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.m.cache)                 # other settings start "elevated" (#945): a first call here
        os.makedirs(game)
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual((code, d['tier']), (0, 'machine'), (d.get('reason'), d['notes']))
        self.assertEqual([(r['name'], r['mb']) for r in d['reservations']], [('owner:game', 1536)])
        self.assertEqual(d['memory']['holdMb'], 1536)
        self.assertFalse([n for n in d['notes'] if 'cannot be read' in n], d['notes'])
        code, d = self.facts('--mb', str(d['memory']['freeMb'] + 1), '--fresh', cwd=game)
        self.assertEqual(code, 0, 'a caller working in the reserved folder is the work it is kept for')
        os.unlink(self.m.root + listed + '/game.conf')   # the folder is the person's: their home's is not read
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 0)
        shutil.rmtree(self.m.root + '/var/lib/t3-capacity/owner')   # not there (yet): nothing held, still machine
        self.assertEqual(self.facts('--mb', '64', '--fresh')[:1], (0,))
        self.m.write(listed + '/game.conf', f'1536 {game}/\n')
        if os.geteuid() != 0:                       # a named folder others cannot read: never free, as a home
            os.chmod(self.m.root + listed, 0)
            code, d = self.facts('--mb', '64', '--fresh')
            os.chmod(self.m.root + listed, 0o755)
            self.assertEqual((code, d['tier']), (75, 'basic'))
            self.assertTrue(any('reservations of user owner cannot be read' in n for n in d['notes']), d['notes'])
        # a name not in the password database: its folder still holds, with a note
        self.machine_file({'version': 1, 'heavy': {'capacity': {'reserveDirs': [{'user': 'ghost', 'dir': listed}]}}})
        os.chmod(closed, 0o755)
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual(sorted(r['name'] for r in d['reservations']), ['ghost:game', 'owner:game'], d['notes'])
        self.assertIn('reserveDirs: user ghost is not known here: its reservations hold for everyone', d['notes'])

    def test_the_caller_s_own_folder_in_the_machine_file_is_its_own_and_read_once(self):
        # #844: the owner's own calls see their named folder as their own (a caller inside it is not held back), and
        # a folder that is also their T3_CAPACITY_RESERVE_DIR is read once
        game = os.path.join(self.tmp, 'game')
        listed = '/srv/t3-capacity/me/reserve.d'      # in the fake machine
        self.m.write(listed + '/game.conf', f'1536 {game}/\n')
        os.makedirs(game)
        self.machine_file({'version': 1, 'heavy': {'capacity': {
            'reserveDirs': [{'user': hf.user_name(), 'dir': listed}]}}})
        code, d = self.facts('--mb', '64', '--fresh')
        self.assertEqual([(r['name'], r['mb'], r['own']) for r in d['reservations']], [('game', 1536, False)])
        self.assertEqual(d['memory']['holdMb'], 1536)
        code, d = self.facts('--mb', '64', '--fresh', cwd=game)
        self.assertEqual([r['own'] for r in d['reservations']], [True])
        code, d = self.facts('--mb', '64', '--fresh', env={'T3_CAPACITY_RESERVE_DIR': self.m.root + listed})
        self.assertEqual([r['name'] for r in d['reservations']], ['game'], 'read once, not twice')

    def test_reserve_dirs_that_are_broken_are_refused(self):
        good = {'user': 'owner', 'dir': '/var/lib/t3-capacity/owner/reserve.d'}
        self.machine_file({'version': 1, 'heavy': {'capacity': {'reserveDirs': [good]}}})
        self.assertEqual(self.facts('--fresh')[0], 0)
        for bad in ([dict(good, dir='relative/reserve.d')], [dict(good, dir='/a/../b')], [dict(good, dir='/')],
                    [dict(good, dir='/a/')], [dict(good, dir='/a//b')], [dict(good, user='bad name')],
                    [dict(good, user='')], [{'user': 'owner'}], [dict(good, more=1)], [good, good],
                    [dict(good, user=f'u{i}') for i in range(9)], 'not a list'):
            with self.subTest(bad=bad):
                self.machine_file({'version': 1, 'heavy': {'capacity': {'reserveDirs': bad}}})
                self.assertEqual(self.facts('--fresh'), (1, None))
        self.machine_file({'version': 1, 'heavy': {'capacity': {
            'reserveDirs': [dict(good, user=f'u{i}') for i in range(8)]}}})
        self.assertEqual(self.facts('--fresh')[0], 0, 'at most 8')

    def test_a_machine_sets_its_own_safety_stop_and_a_broken_one_fails_closed(self):
        # #882 S7: the rule's ceilings are a safety stop; a machine file may set its own, never a broken one
        self.m.write('/sys/devices/system/cpu/online', '0-63\n')
        self.m.write('/proc/meminfo', self.m.meminfo(65536, 60000))
        for i in range(3):
            self.m.agent(f'a{i}', 300, pids=(100 + i,))
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[0], hf.EXIT_FREE, 'the rule: memory decides')
        self.machine_file({'version': 1, 'heavy': {'capacity': {'ceilings': {'agent': 3}}}})
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn('ceiling', d['reason'])
        self.assertEqual(self.facts('--kind', 'job-build', '--fresh')[0], hf.EXIT_FREE, 'the job stop is the rule\'s')
        for bad in ({'agent': 0}, {'agent': 257}, {'agent': '3'}, {'agent': 3.5}, {'agent': True}, {'other': 3}, []):
            with self.subTest(bad=bad):
                self.machine_file({'version': 1, 'heavy': {'capacity': {'ceilings': bad}}})
                self.assertEqual(self.facts('--fresh'), (1, None))

    def test_a_home_behind_an_automount_is_read_only_for_a_person_with_a_session(self):
        # #951: the machine tier read every passwd home on every call, so an autofs /home mounted them all; a home
        # behind a trigger that is not mounted is read only while its person has a session (then it is mounted)
        far, near = 4000000003, 4000000004
        self.m.write('/etc/login.defs', 'UID_MIN 1000\nUID_MAX 4294967294\n')
        self.m.write('/etc/passwd', f'far:x:{far}:{far}::/net/home/far:/bin/sh\n'
                                    f'near:x:{near}:{near}::/net/home/near/:/bin/sh\n')
        os.chmod(self.m.root + '/etc', 0o755)
        for name, mb in (('far', 1024), ('near', 512)):
            self.m.write(f'/net/home/{name}/.config/t3-capacity/reserve.d/r.conf', f'{mb} /{name}/\n')
        mounts = ('22 1 0:20 / / rw - ext4 /dev/vda1 rw\n'
                  '40 22 0:40 / /net/home rw,relatime - autofs systemd-1 rw,fd=5\n'
                  '41 40 0:41 / /net/home/near rw - nfs4 srv:/near rw\n')
        self.m.write('/proc/self/mountinfo', mounts)
        shutil.rmtree(self.m.root + MANAGER)        # the machine tier
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual(d['tier'], 'machine', d.get('reason'))
        self.assertEqual([r['name'] for r in d['reservations']], ['near:r'], d['notes'])
        self.assertIn('reservations not read for 1 people without a session whose home is not mounted (autofs): far',
                      d['notes'])
        os.makedirs(self.m.root + f'/sys/fs/cgroup/user.slice/user-{far}.slice')     # far logs in: it is mounted
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual(sorted(r['name'] for r in d['reservations']), ['far:r', 'near:r'], d['notes'])
        self.assertFalse(any('autofs' in n for n in d['notes']), d['notes'])
        os.rmdir(self.m.root + f'/sys/fs/cgroup/user.slice/user-{far}.slice')
        for broken in ('', 'not a mount table\n'):  # empty or unreadable mount table: every home read, as before
            self.m.write('/proc/self/mountinfo', broken)
            d = self.facts('--mb', '64', '--fresh')[1]
            self.assertEqual(sorted(r['name'] for r in d['reservations']), ['far:r', 'near:r'], (broken, d['notes']))

    def automount_people(self, far_home='/net/home/far', near_home='/net/home/near'):
        """far and near (no session), homes behind the autofs /net/home, each with a reservation; their uids."""
        far, near = 4000000003, 4000000004
        self.m.write('/etc/login.defs', 'UID_MIN 1000\nUID_MAX 4294967294\n')
        self.m.write('/etc/passwd', f'far:x:{far}:{far}::{far_home}:/bin/sh\n'
                                    f'near:x:{near}:{near}::{near_home}:/bin/sh\n')
        os.chmod(self.m.root + '/etc', 0o755)
        for name, home in (('far', far_home), ('near', near_home)):
            self.m.write(f'{home}/.config/t3-capacity/reserve.d/r.conf', f'512 /{name}/\n')
        return far, near

    def test_a_hung_home_is_given_up_in_time_and_never_counts_as_free(self):
        # #998 item 4: every person's reserve.d was read with no time limit, so one hung network or autofs home
        # stalled every `heavy facts` call (and so every heavy start, t3-capacity and agent-slots). Each home now has
        # HOME_SECONDS: one not read in time is unread, as a home that cannot be read is (never free in the machine
        # tier, a note in the full tier); the homes after it are still read
        self.automount_people()                     # far and near, each with a reservation
        self.m.write('/proc/self/mountinfo', '22 1 0:20 / / rw - ext4 /dev/vda1 rw\n')    # no automount: all read
        hung = self.m.root + '/net/home/far/.config/t3-capacity/reserve.d'
        real = hf.reservation_files

        def slow(cfg_dir, *args, **kw):
            if cfg_dir == hung:
                time.sleep(8)                       # (a hung NFS read never returns; this one ends the test's wait)
            return real(cfg_dir, *args, **kw)

        def facts():
            start = time.monotonic()
            with mock.patch.object(hf, 'HOME_SECONDS', 0.5, create=True), \
                    mock.patch.object(hf, 'reservation_files', slow):
                code, d = self.facts('--mb', '64', '--fresh')
            self.assertLess(time.monotonic() - start, 4, 'it waited for the hung home')
            return code, d
        for tier in ('full', 'machine'):
            with self.subTest(tier=tier):
                if tier == 'machine':
                    shutil.rmtree(self.m.root + MANAGER)
                for _ in range(2):                  # runs again: the same answer, never the whole wait
                    code, d = facts()
                    self.assertEqual([r['name'] for r in d['reservations']], ['near:r'], d['notes'])
                    self.assertTrue(any(n.startswith('reservations of user far cannot be read (not read within 0.5 s')
                                        for n in d['notes']), d['notes'])
                    self.assertEqual((code, d['tier']), (75, 'basic') if tier == 'machine' else (0, 'full'))
        d = self.facts('--mb', '64', '--fresh')[1]  # the home answers again: both read
        self.assertEqual((d['tier'], sorted(r['name'] for r in d['reservations'])), ('machine', ['far:r', 'near:r']))
        self.assertFalse(any('not read within' in n for n in d['notes']), d['notes'])

    def test_a_mounted_home_with_a_non_ascii_name_is_read(self):
        # #996 item 4: the mount table was decoded as ASCII and its octal escapes made one character per byte, so a
        # mounted home with a non-ASCII name (/net/home/jürgen: \303\274 in the table) did not match its passwd
        # line and read as "behind an unmounted autofs": the reservation of that person was not read
        self.automount_people(near_home='/net/home/jürgen')
        self.m.write('/proc/self/mountinfo', '22 1 0:20 / / rw - ext4 /dev/vda1 rw\n'
                                             '40 22 0:40 / /net/home rw - autofs systemd-1 rw,fd=5\n'
                                             '41 40 0:41 / /net/home/j\\303\\274rgen rw - nfs4 srv:/j rw\n')
        shutil.rmtree(self.m.root + MANAGER)        # the machine tier
        for _ in range(2):                          # runs again: the same answer
            d = self.facts('--mb', '64', '--fresh')[1]
            self.assertEqual([r['name'] for r in d['reservations']], ['near:r'], d['notes'])
            self.assertIn('reservations not read for 1 people without a session whose home is not mounted (autofs): '
                          'far', d['notes'])

    def test_a_mount_table_cut_at_its_limit_is_named_and_reads_every_home(self):
        # #996 item 4: the mount table was cut at 4 MiB without a note, so a home whose mount line fell past the cut
        # read as "behind an unmounted autofs" and was skipped. A table longer than the limit is read as unreadable
        # (every home read, as before #951), with a note
        self.automount_people()
        head = '22 1 0:20 / / rw - ext4 /dev/vda1 rw\n40 22 0:40 / /net/home rw - autofs systemd-1 rw,fd=5\n'
        filler = ''.join(f'{100 + i} 22 0:99 / /mnt/filler-{i:06d} rw - tmpfs tmpfs rw\n' for i in range(90000))
        self.assertGreater(len(head + filler), hf.MOUNTS_LIMIT)
        self.m.write('/proc/self/mountinfo', head + filler + '41 40 0:41 / /net/home/near rw - nfs4 srv:/near rw\n')
        shutil.rmtree(self.m.root + MANAGER)        # the machine tier
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual(sorted(r['name'] for r in d['reservations']), ['far:r', 'near:r'], d['notes'])
        self.assertTrue(any('mount table' in n and 'every home is read' in n for n in d['notes']), d['notes'])

    def test_sessions_that_cannot_be_listed_never_skip_a_home(self):
        # #996 item 6: when user.slice could not be listed, no one had a session, so the automount rule skipped the
        # homes of people who are logged in too. Sessions that cannot be known: every home is read (as with an
        # unreadable mount table), with a note. (heavy facts answers busy then anyway, as other_users is blind; the
        # list of homes is asked here directly so the rule holds on its own.)
        far, near = self.automount_people()
        self.m.write('/proc/self/mountinfo', '22 1 0:20 / / rw - ext4 /dev/vda1 rw\n'
                                             '40 22 0:40 / /net/home rw - autofs systemd-1 rw,fd=5\n')
        os.makedirs(self.m.root + f'/sys/fs/cgroup/user.slice/user-{far}.slice')     # far is logged in
        users = self.m.root + '/sys/fs/cgroup/user.slice'

        def homes():
            with mock.patch.object(hf, 'ROOT', self.m.root):
                dirs, blind, notes = hf.other_reserve_dirs(UID)
            return [n for n, _, _ in dirs], blind, notes
        self.assertEqual(homes(), (['far'], [], ['reservations not read for 1 people without a session whose home is '
                                                 'not mounted (autofs): near']))
        os.chmod(users, 0o300)                      # cannot be listed (its folders can still be reached)
        self.addCleanup(os.chmod, users, 0o755)
        for _ in range(2):                          # runs again: the same answer
            names, blind, notes = homes()
            self.assertEqual((names, blind), (['far', 'near'], []))
            self.assertEqual(len(notes), 1, notes)
            self.assertIn('sessions cannot be known', notes[0])
        os.chmod(users, 0o755)                      # listed again: back to the rule
        self.assertEqual(homes()[0], ['far'])
        os.unlink(self.m.root + '/proc/self/mountinfo')   # no mount table either: every home, as before #951
        self.assertEqual(homes(), (['far', 'near'], [], []))

    def test_an_unreadable_signal_is_elevated_never_ok(self):
        self.m.write('/proc/pressure/memory', 'some garbage\nfull avg10=x\n')
        code, d = self.facts('--mb', '64')
        self.assertEqual((code, d['free'], d['level']), (75, False, 'elevated'))
        self.m.write('/proc/pressure/memory', CALM)
        self.m.write(MANAGER + '/heavy.slice/memory.pressure', 'nonsense\n')
        os.unlink(self.m.cache)                     # (else the elevated reading carries: calm must last first)
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'ok', 'no job of its own: the box passes nothing')
        self.m.job('build', BUILD_MB, demand_mb=100)
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['level'], 'elevated')
        os.unlink(self.m.root + MANAGER + '/heavy.slice/memory.pressure')     # a box without its PSI file
        os.unlink(self.m.cache)
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'elevated')
        shutil.rmtree(self.m.root + MANAGER + '/heavy.slice')                 # a live job, its box missing
        os.unlink(self.m.cache)
        code, d = self.facts('--mb', '64')
        self.assertEqual(d['level'], 'elevated')
        self.assertEqual(d['memory']['owedMb'], self.cost('job-build'), 'its scope is missing: it owes in full')
        for name in os.listdir(os.path.join(self.m.queue, 'heavy.slice')):    # the job ended: no box, no signal
            os.unlink(os.path.join(self.m.queue, 'heavy.slice', name))
        os.unlink(self.m.cache)
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'ok')
        self.m.agent('a', 100)
        os.unlink(self.m.root + MANAGER + '/app.slice/app-t3code.slice/memory.pressure')
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['level'], 'ok', 'the job box answers a --mb ask')
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[1]['level'], 'elevated')
        os.unlink(self.m.root + '/proc/pressure/memory')                     # a kernel without PSI: none anywhere
        self.assertEqual(self.facts('--kind', WRITER, '--fresh', now=NOW + datetime.timedelta(hours=1))[1]['level'],
                         'ok')
        self.m.write('/proc/meminfo', 'MemTotal: 16777216 kB\n')                # facts that cannot be read: busy
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual((code, d['free'], d['memory']['freeMb']), (75, False, None))
        self.assertIn('unreadable', d['reason'])
        self.assertEqual(set(d['fits'].values()), {0})

    def test_the_mb_question_and_the_answer_is_free_v1(self):
        fc = hf.load('free_contract', 'common/free_contract.py')
        code, d = self.facts('--mb', '1024')
        free_mb = d['memory']['freeMb']
        self.assertEqual(code, 0)
        self.assertEqual(self.facts('--mb', str(free_mb))[0], 0)
        code, d = self.facts('--mb', str(free_mb + 1))
        self.assertEqual(code, 75)
        self.assertEqual(fc.judge(code, json.dumps(d).encode(), NOW)[0], 'busy')
        self.assertLessEqual(len(json.dumps(d)), fc.MAX_BYTES)
        self.assertEqual(self.facts('--kind', 'build')[1]['kind'],
                         'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job'])

    def test_mb_alone_keeps_a_job_s_ceiling_and_cores_and_few_cores_never_refuse_the_first(self):
        asks = (('--mb', '3072'), ('--kind', 'job-default', '--mb', '3072'))
        for cores, jobs, why in (('0-1', 0, None), ('0-3', 1, 'cores'), ('0-63', RULE['ceilings']['job'], 'ceiling')):
            with self.subTest(cores=cores, jobs=jobs):
                self.m.write('/sys/devices/system/cpu/online', cores + '\n')
                for _ in range(jobs - len(self.m.held)):
                    self.m.job('build', 64, demand_mb=2048)
                for ask in asks:
                    code, d = self.facts(*ask, '--fresh')
                    self.assertEqual(code, hf.EXIT_BUSY if why else hf.EXIT_FREE, (ask, d))
                    self.assertIn(f': {why} (' if why else '', d.get('reason', ''))

    def test_wrong_calls(self):
        pending = [['--pending', f'{WRITER}=1'], ['--kind', WRITER, '--pending', ''],
                   ['--kind', WRITER, '--pending', f'{WRITER}=0'], ['--kind', WRITER, '--pending', f'{WRITER}=1000'],
                   ['--kind', WRITER, '--pending', f'{WRITER}=1,{WRITER}=2'], ['--kind', WRITER, '--pending', 'Bad=1'],
                   ['--kind', WRITER, '--pending', ','.join(f'k{i}=1' for i in range(hf.PENDING_KINDS + 1))]]
        for args in (['--kind'], ['--kind', 'Bad Kind'], ['--mb', 'x'], ['--mb', '1', '--mb', '2'], ['extra'],
                     *pending):
            self.assertEqual(self.facts(*args)[0], 2, args)


class Reservations(Case):
    def test_own_other_ended_broken_and_missing(self):
        mine, other = os.path.join(self.tmp, 'mine'), os.path.join(self.tmp, 'other')
        self.m.process(4001, other + '/sub', 300)
        self.m.process(4002, os.path.join(self.tmp, 'otherwise'), 900)      # prefix of a word: not under other/
        with open(os.path.join(self.m.reserve, 'a.conf'), 'w') as f:
            f.write(f'# comment\n\n2000 {other}/\n1000 {mine}/\n')
        with open(os.path.join(self.m.reserve, 'b.conf'), 'w') as f:
            f.write(f'500 {other}/ until=2026-11-19\nlots of words\n700 relative/path\n')
        base = Case.facts(self, '--mb', '64', cwd=self.work)[1]
        os.makedirs(mine + '/deep', exist_ok=True)
        code, d = self.facts('--mb', '64', '--fresh', cwd=mine + '/deep')
        held = {(r['name'], r['mb']): (r['useMb'], r['own']) for r in d['reservations']}
        self.assertEqual(held, {('a', 2000): (300, False), ('a', 1000): (0, True)})
        self.assertEqual(d['memory']['holdMb'], 2000 - 300, 'own reservation does not hold its caller back')
        self.assertEqual(base['memory']['holdMb'], 2000 - 300 + 1000)
        self.assertEqual(sorted(n.split(' ')[1] for n in d['notes']), ['b.conf:1', 'b.conf:2', 'b.conf:3'])
        shutil.rmtree(self.m.reserve)
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 0)

    def test_a_reservation_file_that_cannot_be_read_holds_nothing(self):
        with open(os.path.join(self.m.reserve, 'bin.conf'), 'wb') as f:
            f.write(b'\xff\xfe 1000 /x\n')
        d = self.facts()[1]
        self.assertEqual(d['memory']['holdMb'], 0)
        self.assertIn('cannot be read', d['notes'][0])


    def test_a_reservation_file_cut_short_holds_its_whole_lines(self):
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'half.conf'), 'w') as f:
            f.write(f'1000 {other}/\n20')               # its writer stopped half-way through the second line
        d = self.facts('--mb', '64')[1]
        self.assertEqual(d['memory']['holdMb'], 1000)
        self.assertEqual([n.split(' ')[1] for n in d['notes']], ['half.conf:2'])

    def test_an_agent_or_job_working_in_the_folder_is_counted_once(self):
        # #923: one idle 300 MB agent under a 1536 MB reservation holds 1536 MB in all (its use and its debt to the
        # rule together), not its debt on top of the reservation's 1536 - 300
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'1536 {other}/\n')
        self.m.process(4001, other + '/sub', 300)
        self.m.agent('a', 300, pids=(4001,))
        code, d = self.facts('--mb', '64')
        owed = self.cost(WRITER) - 300
        self.assertLessEqual(self.cost(WRITER), 1536, 'the example needs a writer that fits the reservation')
        self.assertEqual(d['memory']['owedMb'], owed)
        self.assertEqual(d['memory']['holdMb'], 1536 - 300 - owed)
        self.assertEqual(d['memory']['owedMb'] + d['memory']['holdMb'] + 300, 1536)
        self.assertEqual([(r['useMb'], r['owedMb']) for r in d['reservations']], [(300, owed)])
        self.m.agent('b', 100, pids=(4002,))         # an agent working elsewhere: its debt is its own
        self.m.process(4002, os.path.join(self.tmp, 'elsewhere'), 100)
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual((d['memory']['holdMb'], d['memory']['owedMb']),
                         (1536 - 300 - owed, owed + self.cost(WRITER) - 100))
        build = 'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job']
        self.m.job('build', BUILD_MB, demand_mb=200)    # a heavy job started in the folder: never held twice either
        self.m.write(f'{MANAGER}/heavy.slice/run-j1.scope/sub/cgroup.procs', '4003\n')
        self.m.process(4003, other, 200)
        d = self.facts('--mb', '64', '--fresh')[1]
        job_owed = self.cost(build) - 200
        self.assertEqual(d['memory']['holdMb'], max(0, 1536 - 500 - owed - job_owed))
        self.assertEqual(d['reservations'][0]['owedMb'], owed + job_owed)

    def reserve(self, name, *lines):
        with open(os.path.join(self.m.reserve, f'{name}.conf'), 'w') as f:
            f.write(''.join(f'{mb} {folder}/\n' for mb, folder in lines))

    def spanning(self):
        """Two reserved folders a (4096) and b (2048), one folder of b's reserved again below it (b/y, 1024), and
        work across them: an agent (demand 400) with a 300 MB process in a and a 100 MB one in b/y, and a heavy
        build (demand 200) with 150 MB in a and 50 MB in b. (reserved MB in all, MB its processes use, debts)."""
        a, b = os.path.join(self.tmp, 'a'), os.path.join(self.tmp, 'b')
        self.reserve('a', (4096, a))
        self.reserve('b', (2048, b), (1024, b + '/y'))
        self.m.agent('w', 400, pids=(4001, 4002))
        self.m.process(4001, a + '/src', 300)
        self.m.process(4002, b + '/y/z', 100)
        self.m.job('build', BUILD_MB, demand_mb=200)
        self.m.write(f'{MANAGER}/heavy.slice/run-j1.scope/cgroup.procs', '4003\n4004\n')
        self.m.process(4003, a, 150)
        self.m.process(4004, b, 50)
        build = 'job-build' if 'job-build' in RULE['kinds'] else RULE['unknownKinds']['job']
        return 4096 + 2048 + 1024, 600, (self.cost(WRITER) - 400, self.cost(build) - 200)

    def test_two_folders_nested_folders_and_work_across_them_count_each_debt_once(self):
        # #945: a piece with processes in two reserved folders, or in nested ones, had its whole debt taken off each,
        # so it was counted zero times. Now every process counts toward one reservation (the deepest), and a piece's
        # debt is split over its processes by their use: held + owed + used is exactly what is reserved
        total, used, (agent, job) = self.spanning()
        self.assertTrue(agent % 4 == 0 and job % 4 == 0, 'the shares below are whole MB')
        code, d = self.facts('--mb', '64')
        mem = d['memory']
        self.assertEqual(mem['owedMb'], agent + job)
        self.assertEqual(mem['holdMb'] + mem['owedMb'] + used, total, d['reservations'])
        got = {r['mb']: (r['useMb'], r['owedMb']) for r in d['reservations']}
        self.assertEqual(got, {4096: (450, agent * 3 // 4 + job * 3 // 4), 2048: (50, job // 4),
                               1024: (100, agent // 4)})
        # the same folder in two files: the first by name takes it, never both
        shutil.rmtree(self.m.reserve)
        os.makedirs(self.m.reserve)
        a = os.path.join(self.tmp, 'a')
        self.reserve('a', (4096, a))
        self.reserve('a2', (4096, a))
        d = self.facts('--mb', '64', '--fresh')[1]
        got = [(r['name'], r['useMb'], r['owedMb']) for r in d['reservations']]
        self.assertEqual(got, [('a', 450, agent * 3 // 4 + job * 3 // 4), ('a2', 0, 0)])
        self.assertEqual(d['memory']['holdMb'] + sum(r['owedMb'] for r in d['reservations']) + 450, 8192)

    def test_cached_folder_shares_follow_the_charge_and_the_caller(self):
        total, used, (agent, job) = self.spanning()
        self.facts('--mb', '0')
        data = read_json(self.m.cache)
        data['facts']['pieces'][0]['owesMb'] = hq.still_owes([(300, 200)], 1201, 200)
        zero = [{'agents': 1, 'mb': 0}]
        room = hf.answer(RULE, data, need_mb=0)[1]['memory']['budgetMb'] - (total - used)
        for mode in ('real', 'shadow', 'reserve'):
            with self.subTest(mode=mode):
                code, out = hf.answer(RULE, data, need_mb=room + 1, mode=mode, points=zero, shadow=[])
                owed = 0 if mode == 'real' else agent + job
                self.assertEqual((code, out['memory']['freeMb']), (hf.EXIT_BUSY, room))
                self.assertEqual(out['memory']['holdMb'], total - used - owed)
                self.assertEqual(sum(r['owedMb'] for r in out['reservations']), owed)
                if mode != 'reserve':
                    for name in ('realAdmit', 'reserveAdmit'):
                        self.assertFalse(out['agentGrowth'][name])
                    fits = hf.answer(RULE, data, need_mb=room, mode=mode, points=zero, shadow=[])[1]
                    self.assertTrue(fits['agentGrowth']['realAdmit'] and fits['agentGrowth']['reserveAdmit'])
        # Only the agent's share remains when the caller's job is excluded. Its folder is still protected
        # for a caller working elsewhere. Inside a, only the other two holds apply.
        for cwds, holds in (((), total - used - agent), ((os.path.join(self.tmp, 'a'),), 3072 - 150 - agent // 4)):
            out = hf.answer(RULE, data, need_mb=0, job='run-j1.scope', cwds=cwds)[1]
            self.assertEqual(out['memory']['holdMb'], holds)
            self.assertEqual([r['owedMb'] for r in out['reservations']], [agent * 3 // 4, 0, agent // 4])
        data['facts']['pieces'][0]['owesMb'] = 40
        out = hf.answer(RULE, data, need_mb=room, mode='real', points=zero)[1]
        self.assertEqual([r['owedMb'] for r in out['reservations']], [30, 10, 0])
        self.assertTrue(out['free'])

    def test_only_charged_agents_release_folder_room(self):
        for i in range(5):
            folder = os.path.join(self.tmp, str(i))
            self.reserve(str(i), (1024, folder))
            self.m.process(4100 + i, folder, 100)
            self.m.agent(str(i), 100, pids=(4100 + i,))
        self.facts('--mb', '0')
        data = read_json(self.m.cache)
        pieces = data['facts']['pieces']
        pieces[3]['starting'] = True
        pieces[4]['demandMb'] = None
        # A pending writer, like an unreserved job, has no folder credit to give.
        for amount in (0, 300, 5000):
            out = hf.answer(RULE, data, kind=WRITER, mode='real', pending=((WRITER, 1),),
                            points=[{'agents': 6, 'mb': amount}])[1]
            credits = [r['owedMb'] for r in out['reservations']]
            self.assertEqual(credits[3:], [self.cost(WRITER) - 100, self.cost(WRITER)])
            self.assertEqual(sum(credits[:3]), min(amount, 3 * (self.cost(WRITER) - 100)))
            self.assertEqual(out['memory']['owedMb'], sum(credits) + self.cost(WRITER))
            self.assertEqual(out['memory']['holdMb'], 5 * 924 - sum(credits))
        # Measured with one starting, the starting agent shares the amount: its folder is credited its share only.
        out = hf.answer(RULE, data, kind=WRITER, mode='real', points=[{'agents': 6, 'mb': 300}],
                        starts=[{'agents': 1, 'mb': 400}])[1]
        self.assertEqual([r['owedMb'] for r in out['reservations']], [100] * 4 + [self.cost(WRITER)])
        # A depleted agent has no claim on the pool. Without a matching folder the other agent's
        # share stays charged in addition to the holds, even if an old credit lingers in the cache.
        pieces[0]['demandMb'] = self.cost(WRITER)
        pieces[1].pop('folderShares', None)
        data['reservations'][0]['owedMb'] = 999
        out = hf.answer(RULE, data, need_mb=0, mode='real', points=[{'agents': 5, 'mb': 300}])[1]
        self.assertEqual([r['owedMb'] for r in out['reservations'][:3]], [0, 0, 150])
        self.assertEqual(out['memory']['reservedMb'], 5 * 924 + 150)
        # Reserve keeps only the largest growths, clipped further by the optional trial cap.
        data = read_json(self.m.cache)
        for blocks in (False, True):
            rule = dict(RULE, growthBlocks=blocks, growthRoom=dict(RULE['growthRoom'], trialCapMb=50))
            out = hf.answer(rule, data, need_mb=0)[1]
            self.assertEqual(out['memory']['reservedMb'], 5 * 924)
            self.assertEqual(sum(r['owedMb'] for r in out['reservations']), out['memory']['owedMb'])

    def test_never_looser_than_main_beyond_counting_each_debt_once(self):
        # main held each reservation's MB less every matching process's use, and counted every debt again on top.
        # For the same facts the answer here may only be looser by the debts of the pieces working in reserved
        # folders (now counted once, #923), each piece once; with no piece working in one it is never looser at all
        a, b = os.path.join(self.tmp, 'a'), os.path.join(self.tmp, 'b')
        self.reserve('a', (2048, a))
        self.reserve('b', (2048, b), (1024, b + '/y'))
        self.m.process(4101, b + '/y', 300)         # not an agent's or a job's: in b/y and (as main saw it) in b
        self.m.process(4102, a, 200)

        def main_hold(procs):
            """main's hold: each reservation's MB less every matching process's use."""
            res = [(2048, a), (2048, b), (1024, b + '/y')]
            return sum(max(0, mb - sum(rss for cwd, rss in procs if (cwd + '/').startswith(f + '/')))
                       for mb, f in res)
        base = [(b + '/y', 300), (a, 200)]
        d = self.facts('--mb', '64')[1]
        main_free = d['memory']['freeMb'] + d['memory']['holdMb'] - main_hold(base)
        self.assertLessEqual(d['memory']['freeMb'], main_free)
        code, d = self.facts('--mb', str(main_free + 1), '--fresh')
        self.assertEqual(code, 75, 'main said NOT OK: so does this')
        # an agent working across a and b/y: looser than main by at most its debt, once
        self.m.agent('w', 400, pids=(4001, 4002))
        self.m.process(4001, a + '/src', 300)
        self.m.process(4002, b + '/y/z', 100)
        d = self.facts('--mb', '64', '--fresh')[1]
        procs = base + [(a + '/src', 300), (b + '/y/z', 100)]
        main_free = d['memory']['freeMb'] + d['memory']['holdMb'] - main_hold(procs)
        self.assertLessEqual(d['memory']['freeMb'], main_free + self.cost(WRITER) - 400)
        code, d = self.facts('--mb', str(main_free + self.cost(WRITER) - 400 + 1), '--fresh')
        self.assertEqual(code, 75)

    def test_a_reservation_whose_processes_are_gone_still_holds_it_all(self):
        other = os.path.join(self.tmp, 'other')
        self.m.process(4001, other, 300)
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'2000 {other}/\n')
        self.assertEqual(self.facts('--mb', '64')[1]['memory']['holdMb'], 1700)
        shutil.rmtree(f'{self.m.root}/proc/4001')    # its process ended: the room is still kept for it
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 2000)


    def reserve_line(self, line, age_s=0):
        """One reservation file written age_s seconds before NOW (its mtime: what ttl= and idle= count from)."""
        path = os.path.join(self.m.reserve, 'r.conf')
        with open(path, 'w') as f:
            f.write(line + '\n')
        os.utime(path, (NOW.timestamp() - age_s,) * 2)
        return path

    def test_a_reservation_by_kind_is_sized_from_the_rule_and_heavy_s_peaks(self):
        # #861: sized from measured use per job kind, not a guessed MB that is held for good
        folder = os.path.join(self.tmp, 'game')
        self.reserve_line(f'build {folder}/')
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual([(r['name'], r['mb']) for r in d['reservations']], [('r', self.cost('job-build'))])
        state = os.path.join(self.m.home, '.local', 'state', 'heavy')
        os.makedirs(state)
        with open(os.path.join(state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'build': [self.cost('job-build') * 2]}}, f)
        learned = hq.reservation('build', self.cost('job-build'), state, out=lambda m: None)[0]
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['reservations'][0]['mb'], learned)
        self.reserve_line(f'tsc {folder}/')                  # a kind the rule does not know: the expensive job default
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['reservations'][0]['mb'],
                         self.cost(RULE['unknownKinds']['job']))
        with open(os.path.join(state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'test': [1718], 'test.light': [386], 'test.heavy': [1718],
                                         'default': [4600]}}, f)
        default_learned = hq.reservation('default', self.cost(RULE['unknownKinds']['job']), state,
                                         out=lambda m: None)[0]
        self.assertGreater(default_learned, self.cost(RULE['unknownKinds']['job']))
        self.reserve_line(f'test.light {folder}/')
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['reservations'][0]['mb'], self.cost('job-test'))
        self.reserve_line(f'test.heavy {folder}/')
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['reservations'][0]['mb'],
                         hq.reservation('test.heavy', self.cost('job-test'), state, out=lambda m: None)[0])
        # Legacy stored reservation names with malformed dots are kept (never dropped) and sized as unknown-job.
        self.reserve_line(f'build. {folder}/')
        res = self.facts('--mb', '64', '--fresh')[1]['reservations']
        self.assertEqual([(r['name'], r['mb']) for r in res], [('r', default_learned)])

    def test_ttl_ends_a_reservation_its_writer_stopped_renewing(self):
        folder = os.path.join(self.tmp, 'game')
        path = self.reserve_line(f'1536 {folder}/ ttl=2h', age_s=2 * 3600 + 1)
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual(d['memory']['holdMb'], 0)
        self.assertTrue(any(n.startswith('reservation r.conf:1 expired: its ttl=') for n in d['notes']), d['notes'])
        os.utime(path, (NOW.timestamp() - 60,) * 2)     # renewed (touched) a minute ago
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 1536)
        os.utime(path, (NOW.timestamp() + 3600,) * 2)   # written "in the future" (a clock that went back): holds
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 1536)

    def test_idle_releases_a_reservation_nobody_works_in(self):
        # #861: 1536 MB held while using 0 for a long time kept other work out for memory nobody used
        folder = os.path.join(self.tmp, 'game')
        os.makedirs(folder)
        path = self.reserve_line(f'1536 {folder}/ idle=30m', age_s=31 * 60)
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual(d['memory']['holdMb'], 0)
        self.assertTrue(any('reservation r is idle' in n for n in d['notes']), d['notes'])
        self.m.process(4001, folder + '/sub', 0)        # someone works there again (using nothing yet): it holds
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 1536)
        shutil.rmtree(f'{self.m.root}/proc/4001')
        os.utime(path, (NOW.timestamp() - 60,) * 2)     # nobody there, but written a minute ago: it holds
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 1536)

    def test_idle_keeps_holding_while_someone_works_in_a_deeper_reservation_s_folder(self):
        # a process counts its use toward the deepest reservation only (#945), but it works in the outer folder too:
        # the outer one's idle= must not release it while work goes on below it
        folder = os.path.join(self.tmp, 'game')
        self.reserve_line(f'1536 {folder}/ idle=30m', age_s=31 * 60)
        inner = os.path.join(self.m.reserve, 'inner.conf')
        with open(inner, 'w') as f:
            f.write(f'512 {folder}/sub/\n')
        os.utime(inner, (NOW.timestamp(),) * 2)
        self.m.process(4001, folder + '/sub/deep', 0)
        d = self.facts('--mb', '64', '--fresh')[1]
        self.assertEqual(d['memory']['holdMb'], 1536 + 512, d['notes'])
        self.assertFalse(any('reservation r is idle' in n for n in d['notes']), d['notes'])
        shutil.rmtree(f'{self.m.root}/proc/4001')      # nobody works anywhere below it now: the outer one is idle
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 512)

    def test_a_bad_or_unknown_option_never_makes_a_line_hold_less(self):
        folder = os.path.join(self.tmp, 'game')
        for line in (f'1536 {folder}/ ttl=soon', f'1536 {folder}/ idle=-1m', f'1536 {folder}/ # the game',
                     f'1536 {folder}/ ttl=', f'1536 {folder}/ owner=me'):
            with self.subTest(line=line):
                self.reserve_line(line, age_s=86400)
                self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['memory']['holdMb'], 1536)
                self.reserve_line(line, age_s=86400 * 8)    # but every line ends: a bad one at the default end
                d = self.facts('--mb', '64', '--fresh')[1]
                self.assertEqual(d['memory']['holdMb'], 0)
                self.assertEqual(sum(bool(hf.EXPIRED_RE.match(n)) for n in d['notes']), 1, d['notes'])

    def test_idle_is_not_applied_to_a_reservation_whose_processes_cannot_be_seen(self):
        # another person's reservation (the machine tier): a caller that is not root cannot see their working
        # folders, so it cannot tell idle from busy: it holds (stricter, never looser)
        if os.geteuid() == 0:
            self.skipTest('root sees every folder')
        folder = os.path.join(self.tmp, 'game')
        r = {'name': 'owner:game', 'prefixes': [folder + '/'], 'mb': 1536, 'useMb': 0, 'owedMb': 0,
             'uid': os.getuid() + 1, 'idleAt': 0, 'procs': 0}
        self.assertEqual(hf.release_idle([r], NOW.timestamp()), [])
        self.assertEqual(r['mb'], 1536)



class ReservationVectors(Case):
    """tests/reservation-vectors.json, the rules of a reservation line (one source with the gardener's reservations
    check): every case through the gate (heavy facts: what it holds, its expired notes) and the listing."""

    def setUp(self):
        super().setUp()
        self.doc = rv.load()
        self.now = rv.now(self.doc)
        self.vwork = os.path.join(self.tmp, 'vwork')      # not the caller's folder: its own reservations would not hold

    def write(self, case):
        folder = tempfile.mkdtemp(dir=self.tmp, prefix='reserve-')
        rv.write_case(case, folder, self.now, self.vwork, os.path.join(self.tmp, 'gone'))
        return folder

    def test_the_vectors_know_the_kit_s_default(self):
        self.assertEqual(self.doc['defaultDays'], hf.RESERVE_DEFAULT_DAYS)
        self.assertGreaterEqual(len(self.doc['cases']), 15)

    def test_every_case_through_the_gate(self):
        for case in self.doc['cases']:
            with self.subTest(case=case['name']):
                want = case['expect']
                folder = self.write(case)
                code, d = self.facts('--mb', '64', '--fresh', now=self.now, env={'T3_CAPACITY_RESERVE_DIR': folder})
                self.assertIsNotNone(d, case['name'])
                self.assertEqual(d['memory']['holdMb'], want['holdsMb'], d['notes'])
                self.assertEqual(sum(bool(hf.EXPIRED_RE.match(n)) for n in d['notes']), want['expired'], d['notes'])
                rest = [n for n in d['notes'] if not hf.EXPIRED_RE.match(n) and ' ignored (' not in n
                        and 'cannot be read' not in n]
                if 'notes' in want:
                    self.assertEqual(len(rest), len(want['notes']), rest)
                    for got, part in zip(rest, want['notes']):
                        self.assertIn(part, got)
                held = [r for r in d['reservations'] if r.get('until')]
                self.assertEqual(sum(r['mb'] for r in held), want['holdsMb'])

    def test_every_case_through_the_listing(self):
        for case in self.doc['cases']:
            with self.subTest(case=case['name']):
                want = case['expect']
                folder = self.write(case)
                with mock.patch.dict(os.environ, {'T3_CAPACITY_RESERVE_DIR': folder}):
                    got = hf.reservation_listing(self.now)
                self.assertEqual((got['v'], got['dir'], got['defaultDays']), (1, folder, hf.RESERVE_DEFAULT_DAYS))
                self.assertEqual(datetime.datetime.fromisoformat(got['at']), self.now)
                self.assertEqual(len(got['entries']), len(want['entries']), got['entries'])
                for e, w in zip(got['entries'], want['entries']):
                    self.assertEqual(rv.entry_part(e, w), w)
                    if e['state'] in ('active', 'expired'):     # an end that reads back, and on the right side of now
                        ends = datetime.datetime.fromisoformat(e['endsAt'])
                        self.assertEqual(e['state'] == 'active', ends > self.now, e)

    def test_an_expired_line_says_so_once_and_names_how_to_end_it(self):
        case = next(c for c in self.doc['cases'] if c['name'] == 'old format, written 8 days ago')
        folder = self.write(case)
        d = self.facts('--mb', '64', '--fresh', now=self.now, env={'T3_CAPACITY_RESERVE_DIR': folder})[1]
        self.assertEqual(len(d['notes']), 1, d['notes'])
        self.assertRegex(d['notes'][0], r'^reservation r\.conf:1 expired: it has no until=, so it ended '
                                        r'2026-11-27T12:00Z, 7 days after .*delete the line')

    def test_a_reservations_folder_that_cannot_be_read_holds_nothing_and_says_so(self):
        if os.geteuid() == 0:
            self.skipTest('root reads every folder')
        folder = os.path.join(self.tmp, 'shut')
        os.makedirs(folder)
        with open(os.path.join(folder, 'r.conf'), 'w') as f:
            f.write(f'1536 {self.vwork}/\n')
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, 0o700)
        code, d = self.facts('--mb', '64', '--fresh', env={'T3_CAPACITY_RESERVE_DIR': folder})
        self.assertEqual(code, 0)
        self.assertEqual(d['memory']['holdMb'], 0)
        self.assertTrue(any('reservations folder cannot be read' in n for n in d['notes']), d['notes'])
        with mock.patch.dict(os.environ, {'T3_CAPACITY_RESERVE_DIR': folder}):
            got = hf.reservation_listing(self.now)
        self.assertEqual([e['state'] for e in got['entries']], ['unreadable'])

    def test_an_end_before_1970_or_past_a_date_never_breaks_the_reading(self):
        for line, state in (('1 /x until=0001-01-01', 'expired'), ('1 /x until=9999-12-31T23:59Z', 'active'),
                            ('1 /x ttl=99999999999999999999999d', 'active'), ('1 /x until=2026-02-30', 'active'),
                            ('1 /x until=2026-11-28T25:00Z', 'active'), ('1 /x until=', 'active')):
            with self.subTest(line=line):
                folder = self.write({'files': {'r.conf': {'text': line + '\n', 'ageHours': 1}}})
                with mock.patch.dict(os.environ, {'T3_CAPACITY_RESERVE_DIR': folder}):
                    got = hf.reservation_listing(self.now)
                self.assertEqual([e['state'] for e in got['entries']], [state], got)
                datetime.datetime.fromisoformat(got['entries'][0]['endsAt'])


class Holds(Case):
    """heavy.capacity.holds of the machine file: a cgroup outside the user managers (here a CI runners' slice) that
    is in use keeps its budget less its use for every other user."""
    CG = '/sys/fs/cgroup/ci.slice/ci-runners.slice'

    def holds(self, *holds):
        self.machine_file({'version': 1, 'heavy': {'capacity': {'holds': list(holds)}}})

    def runners(self, anon_mb, limit='4294967296'):
        self.m.write(self.CG + '/memory.stat', f'anon {anon_mb * MB}\nshmem 0\n')
        if limit is not None:
            self.m.write(self.CG + '/memory.max', f'{limit}\n')

    def held(self, *args):
        code, d = self.facts('--mb', '64', '--fresh', *args)
        return code, d, {r['name']: (r['mb'], r['useMb']) for r in d['reservations']} if d else None

    def test_a_cgroup_in_use_holds_its_budget_less_its_use(self):
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.runners(2000)
        code, d, held = self.held()
        self.assertEqual((code, held), (0, {'ci-slice': (4096, 2000)}))
        self.assertEqual(d['memory']['holdMb'], 4096 - 2000)
        self.runners(1000)                          # at most inUseFromMb (1024): idle, holds nothing
        self.assertEqual(self.held()[2], {})
        self.runners(5000)                          # more than its budget: holds nothing more
        code, d, held = self.held()
        self.assertEqual((held, d['memory']['holdMb']), ({'ci-slice': (4096, 5000)}, 0))
        self.runners(2000, 'max')                   # no limit: the hold's budgetMb (6144)
        self.assertEqual(self.held()[2], {'ci-slice': (6144, 2000)})
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice', 'budgetMb': 3000, 'inUseFromMb': 0})
        self.assertEqual(self.held()[2], {'ci-slice': (3000, 2000)})

    def test_its_own_users_the_missing_cgroup_and_unreadable_files(self):
        me = hf.user_name()
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice', 'users': ['nobody-*', me[:1] + '*']})
        self.runners(2000)
        self.assertEqual(self.held()[2], {}, 'a hold is never held back from its own users')
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        shutil.rmtree(self.m.root + self.CG)
        code, d, held = self.held()
        self.assertEqual((code, d['level'], held), (75, 'elevated', {}), 'other settings: the cached level is not '
                         'carried over, so it starts "elevated" (#945), never ok straight away')
        os.unlink(self.m.cache)                     # no cache at all: a first call
        code, d, held = self.held()
        self.assertEqual((code, held), (0, {}), 'no cgroup: nothing runs in it (also a machine without cgroup v2)')
        self.runners(2000, limit=None)              # memory.max cannot be read: the hold's budgetMb
        code, d, held = self.held()
        self.assertEqual(held, {'ci-slice': (6144, 2000)})
        self.assertTrue(any(n.startswith('hold ci-slice: its memory.max') for n in d['notes']), d['notes'])
        self.m.write(self.CG + '/memory.stat', 'anon 1')   # cut short: no shmem line, so its use is not known
        code, d, held = self.held()
        self.assertEqual(held, {'ci-slice': (6144, 0)}, 'use not known: the whole budget is held')
        self.assertTrue(any('memory.stat cannot be read' in n for n in d['notes']), d['notes'])

    def test_a_cgroup_without_a_memory_controller_holds_its_whole_budget(self):
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice', 'budgetMb': 5000})
        os.makedirs(self.m.root + self.CG)          # there, but no memory.stat: the controller is off for it
        code, d, held = self.held()
        self.assertEqual((code, held), (0, {'ci-slice': (5000, 0)}), 'it fails closed, not open')
        self.assertEqual(d['memory']['holdMb'], 5000)
        self.assertTrue(any(n.startswith('hold ci-slice: no memory controller') for n in d['notes']), d['notes'])

    def test_a_cgroup_that_ends_between_the_two_looks_holds_nothing(self):
        self.runners(2000)
        hold = dict(label='ci-slice', cgroup='ci.slice/ci-runners.slice', inUseFromMb=1024, budgetMb=6144, users=[])

        def ended(host, version, scope):
            shutil.rmtree(self.m.root + self.CG)
            return {'gone': True}
        with mock.patch.object(hf, 'ROOT', self.m.root), mock.patch.object(hf.rd, 'read_piece_demand', ended):
            self.assertEqual(hf.held_cgroups(hf.rd.RealHost(self.m.root), [hold], 'someone'), ([], []))

    def test_its_swap_is_not_counted_as_ram_it_uses(self):
        # memory.max limits RAM only: with max 4096, anon 3000 and 1500 swapped out it can still take 1096 MB of RAM
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.runners(3000)
        self.m.write(self.CG + '/memory.swap.current', f'{1500 * MB}\n')
        code, d, held = self.held()
        self.assertEqual((held, d['memory']['holdMb']), ({'ci-slice': (4096, 3000)}, 1096))
        self.runners(500)                           # mostly swapped out: in use (1500 > 1024), RAM use 500
        self.m.write(self.CG + '/memory.swap.current', f'{1000 * MB}\n')
        self.assertEqual(self.held()[2], {'ci-slice': (4096, 500)})

    def test_memory_max_of_max_is_no_limit_not_an_unreadable_file(self):
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.runners(2000, 'max')
        code, d, held = self.held()
        self.assertEqual(held, {'ci-slice': (6144, 2000)})
        self.assertFalse([n for n in d['notes'] if 'memory.max' in n], d['notes'])

    # #949: a slice in a user's own systemd manager (a "CI light" slice for small tooling steps)
    LIGHT = f'user.slice/user-{UID}.slice/user@{UID}.service/ci-light.slice'

    def light(self, anon_mb, limit=str(2048 * MB)):
        self.m.write(f'/sys/fs/cgroup/{self.LIGHT}/memory.stat', f'anon {anon_mb * MB}\nshmem 0\n')
        if limit is not None:
            self.m.write(f'/sys/fs/cgroup/{self.LIGHT}/memory.max', f'{limit}\n')

    def test_a_user_manager_slice_in_use_holds_its_budget_less_its_use(self):
        self.holds({'label': 'ci-light', 'cgroup': self.LIGHT, 'inUseFromMb': 64})
        self.light(500)                             # busy: every caller keeps what it can still grow to
        code, d, held = self.held()
        self.assertEqual((code, held), (0, {'ci-light': (2048, 500)}), d['notes'])
        self.assertEqual(d['memory']['holdMb'], 2048 - 500)
        self.light(10)                              # idle (at most inUseFromMb): holds nothing
        code, d, held = self.held()
        self.assertEqual((held, d['memory']['holdMb']), ({}, 0))
        self.light(500, 'max')                      # no limit of its own: the hold's budgetMb
        self.assertEqual(self.held()[2], {'ci-light': (6144, 500)})
        self.holds({'label': 'ci-light', 'cgroup': self.LIGHT, 'inUseFromMb': 64, 'users': [hf.user_name()]})
        self.assertEqual(self.held()[2], {}, 'its own users are not held back, as with every hold')

    def test_a_nested_user_manager_slice_is_accepted(self):
        cgroup = f'user.slice/user-{UID}.slice/user@{UID}.service/ci.slice/ci-light.slice'
        self.holds({'label': 'ci-light', 'cgroup': cgroup, 'inUseFromMb': 64})
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.stat', f'anon {500 * MB}\nshmem 0\n')
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.max', f'{1024 * MB}\n')
        self.assertEqual(self.held()[2], {'ci-light': (1024, 500)})

    def test_a_missing_user_manager_slice_is_idle(self):
        self.holds({'label': 'ci-light', 'cgroup': self.LIGHT, 'inUseFromMb': 64})
        code, d, held = self.held()                 # the slice is not there
        self.assertEqual((code, held), (0, {}), d['notes'])
        other = 'user.slice/user-4242.slice/user@4242.service/ci-light.slice'
        self.holds({'label': 'ci-light', 'cgroup': other, 'inUseFromMb': 64})
        os.unlink(self.m.cache)                     # other settings start "elevated" (#945): a first call here
        code, d, held = self.held()                 # its user manager is not there either
        self.assertEqual((code, held), (0, {}), d['notes'])

    def test_an_unreadable_user_manager_slice_holds_its_whole_budget(self):
        # fails closed, as an unreadable hold outside user.slice does: there, but its use cannot be known
        self.holds({'label': 'ci-light', 'cgroup': self.LIGHT, 'inUseFromMb': 64})
        os.makedirs(f'{self.m.root}/sys/fs/cgroup/{self.LIGHT}')    # there, no memory.stat (no memory controller)
        code, d, held = self.held()
        self.assertEqual((code, held), (0, {'ci-light': (6144, 0)}), d['notes'])
        self.assertTrue(any(n.startswith('hold ci-light: no memory controller') and 'whole budget 6144 MB' in n
                            for n in d['notes']), d['notes'])
        self.m.write(f'/sys/fs/cgroup/{self.LIGHT}/memory.stat', 'anon 1')     # cut short: its use is not known
        code, d, held = self.held()
        self.assertEqual((code, held), (0, {'ci-light': (6144, 0)}), d['notes'])
        self.assertTrue(any('memory.stat cannot be read' in n and 'whole budget' in n for n in d['notes']), d['notes'])
        self.light(500)
        hold = dict(label='ci-light', cgroup=self.LIGHT, inUseFromMb=64, budgetMb=6144, users=[])
        with mock.patch.object(hf, 'ROOT', self.m.root), \
                mock.patch.object(hf.rd, 'read_piece_demand', side_effect=PermissionError(13, 'denied')):
            held, notes = hf.held_cgroups(hf.rd.RealHost(self.m.root), [hold], 'someone')
        self.assertEqual([(r['name'], r['mb'], r['useMb']) for r in held], [('ci-light', 6144, 0)],
                         'a read error never crashes the answer and holds the whole budget')
        self.assertTrue(any('cannot be read' in n and 'whole budget 6144 MB' in n for n in notes), notes)

    def test_a_user_manager_slice_that_is_counted_already_is_not_held(self):
        # heavy's own slice and T3's agent slices are pieces of the ledger: holding them too would count them twice
        manager = f'user.slice/user-{UID}.slice/user@{UID}.service'
        self.m.write(f'{MANAGER}/heavy.slice/memory.stat', f'anon {3000 * MB}\nshmem 0\n')
        self.m.agent('a', 3000)
        for cgroup in (manager + '/heavy.slice', manager + '/heavy.slice/x.slice', manager + '/app.slice',
                       manager + '/app.slice/app-t3code.slice', manager + '/app.slice/app-t3code.slice/z.slice'):
            with self.subTest(cgroup=cgroup):
                self.holds({'label': 'x', 'cgroup': cgroup})
                self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.stat', f'anon {3000 * MB}\nshmem 0\n')
                code, d, held = self.held()
                self.assertEqual(held, {}, d['notes'])
                self.assertTrue(any(n.startswith('hold x: ') and 'counted already' in n for n in d['notes']))
        self.m.write(f'{MANAGER}/other.slice/t3code-x-1.scope/memory.stat', f'anon {3000 * MB}\nshmem 0\n')
        self.m.write(f'{MANAGER}/other.slice/memory.stat', f'anon {3000 * MB}\nshmem 0\n')
        self.holds({'label': 'x', 'cgroup': manager + '/other.slice'})
        code, d, held = self.held()
        self.assertEqual(held, {}, 'it holds an agent scope: counted already')
        self.assertTrue(any(n.startswith('hold x: ') and 'counted already' in n for n in d['notes']), d['notes'])

    @contextlib.contextmanager
    def closed(self, rel, mode=0o600):
        """The cgroup folder rel (below the cgroup root) can't be entered: chmod for a non-root caller (below
        user@<uid>.service the folders are its user's, who can chmod them); as root (chmod does not stop root) its
        stat and scandir fail with EACCES for it and everything below it, as the kernel does for others."""
        path = f'{self.m.root}/sys/fs/cgroup/{rel}'
        if os.geteuid() != 0:
            os.chmod(path, mode)
            try:
                yield
            finally:
                os.chmod(path, 0o755)
            return
        real_stat, real_scandir = os.stat, os.scandir

        def denied(p, below_only):
            p = os.fspath(p) if not isinstance(p, int) else ''
            return p.startswith(path + '/') or (not below_only and p == path)

        def fake_stat(p, *a, **k):
            if denied(p, True):
                raise PermissionError(13, 'Permission denied', p)
            return real_stat(p, *a, **k)

        def fake_scandir(p='.'):
            if denied(p, False):
                raise PermissionError(13, 'Permission denied', p)
            return real_scandir(p)
        with mock.patch.object(os, 'stat', fake_stat), mock.patch.object(os, 'scandir', fake_scandir):
            yield

    def test_a_user_manager_slice_whose_parent_cannot_be_entered_holds_its_whole_budget(self):
        # code lens: a busy light slice whose parent its user chmods is there but unreadable, never "not there"
        cgroup = f'user.slice/user-{UID}.slice/user@{UID}.service/ci.slice/ci-light.slice'
        self.holds({'label': 'ci-light', 'cgroup': cgroup, 'inUseFromMb': 64})
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.stat', f'anon {500 * MB}\nshmem 0\n')
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.max', f'{1024 * MB}\n')
        self.assertEqual(self.held()[2], {'ci-light': (1024, 500)})
        with self.closed(f'user.slice/user-{UID}.slice/user@{UID}.service/ci.slice'):
            code, d, held = self.held()
        self.assertEqual((code, d['tier'], held), (hf.EXIT_BUSY, 'basic', {'ci-light': (6144, 0)}),
                         d['notes'])
        self.assertTrue(any(n.startswith('hold ci-light: ') and 'whole budget 6144 MB' in n for n in d['notes']),
                        d['notes'])

    def test_held_cgroups_holds_a_slice_behind_a_closed_folder(self):
        # state lens: held_cgroups itself, a non-owner caller, the parent ci.slice 0600
        cgroup = f'user.slice/user-{UID}.slice/user@{UID}.service/ci.slice/ci-light.slice'
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.stat', f'anon {500 * MB}\nshmem 0\n')
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.max', f'{2048 * MB}\n')
        hold = dict(label='ci-light', cgroup=cgroup, inUseFromMb=64, budgetMb=2048, users=[])

        def held():
            with mock.patch.object(hf, 'ROOT', self.m.root):
                out, notes = hf.held_cgroups(hf.rd.RealHost(self.m.root), [hold], 'someone', '/heavy.slice')
            return [(r['name'], r['mb'], r['useMb']) for r in out], notes
        self.assertEqual(held()[0], [('ci-light', 2048, 500)])
        with self.closed(f'user.slice/user-{UID}.slice/user@{UID}.service/ci.slice'):
            out, notes = held()
        self.assertEqual(out, [('ci-light', 2048, 0)], 'there but unreadable: its whole budget')
        self.assertTrue(any(n.startswith('hold ci-light: ') and 'cannot be read' in n for n in notes), notes)
        with self.closed(f'user.slice/user-{UID}.slice'):       # far up: still there, still unreadable
            self.assertEqual(held()[0], [('ci-light', 2048, 0)])
        shutil.rmtree(f'{self.m.root}/sys/fs/cgroup/{cgroup}')
        self.assertEqual(held(), ([], []), 'not there (ENOENT): idle, no note')
        shutil.rmtree(f'{self.m.root}/sys/fs/cgroup/{os.path.dirname(cgroup)}')
        self.m.write(f'/sys/fs/cgroup/{os.path.dirname(cgroup)}', 'a file')     # ENOTDIR below it: not there
        self.assertEqual(held(), ([], []))

    def test_a_hold_outside_user_slice_behind_a_closed_folder_holds_its_whole_budget(self):
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.runners(2000)
        self.assertEqual(self.held()[2], {'ci-slice': (4096, 2000)})
        with self.closed('ci.slice'):
            code, d, held = self.held()
        self.assertEqual((code, held), (0, {'ci-slice': (6144, 0)}), d['notes'])
        self.assertTrue(any(n.startswith('hold ci-slice: ') and 'cannot be read' in n for n in d['notes']), d['notes'])

    def test_a_user_manager_slice_with_a_sub_slice_it_cannot_list_holds_its_whole_budget(self):
        # code lens: counted_already never skips a sub-slice it can't list (a T3 scope there would count twice)
        cgroup = f'user.slice/user-{UID}.slice/user@{UID}.service/ci.slice'
        self.holds({'label': 'ci', 'cgroup': cgroup, 'inUseFromMb': 64})
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.stat', f'anon {500 * MB}\nshmem 0\n')
        self.m.write(f'/sys/fs/cgroup/{cgroup}/memory.max', f'{1024 * MB}\n')
        self.m.write(f'/sys/fs/cgroup/{cgroup}/sub.slice/memory.stat', f'anon {100 * MB}\nshmem 0\n')
        self.assertEqual(self.held()[2], {'ci': (1024, 500)})
        with self.closed(cgroup + '/sub.slice', 0):
            code, d, held = self.held()
        self.assertEqual((code, d['tier'], held), (hf.EXIT_BUSY, 'basic', {'ci': (6144, 0)}),
                         d['notes'])
        self.assertTrue(any(n.startswith('hold ci: ') and 'cannot be listed' in n and 'whole budget 6144 MB' in n
                            for n in d['notes']), d['notes'])

    def test_a_user_manager_cgroup_that_is_not_a_slice_of_it_is_refused(self):
        for cgroup in ('user.slice/x', f'user.slice/user-{UID}.slice', f'user.slice/user-{UID}.slice/session-1.scope',
                       f'user.slice/user-{UID}.slice/user@{UID}.service',
                       f'user.slice/user-{UID}.slice/user@{UID + 1}.service/ci-light.slice',
                       f'user.slice/user-{UID}.slice/user@{UID}.service/x.service',
                       f'user.slice/user-{UID}.slice/user@{UID}.service/ci-light.slice/x.scope'):
            with self.subTest(cgroup=cgroup):
                self.holds({'label': 'x', 'cgroup': cgroup})
                self.assertEqual(self.facts('--fresh'), (1, None))

    def test_at_most_8_holds(self):
        many = [{'label': f'r{i}', 'cgroup': f'r{i}.slice'} for i in range(9)]   # 9 distinct labels and cgroups
        self.holds(*many[:8])
        self.assertEqual(self.facts('--fresh')[0], 0)
        self.holds(*many)
        self.assertEqual(self.facts('--fresh'), (1, None), 'a 9th hold is refused')

    def test_nested_holds_are_refused(self):
        a = {'label': 'ci', 'cgroup': 'ci.slice'}
        b = {'label': 'ci-runners', 'cgroup': 'ci.slice/ci-runners.slice'}
        for holds in ((a, b), (b, a), (b, dict(a, cgroup=b['cgroup']))):
            self.holds(*holds)
            self.assertEqual(self.facts('--fresh'), (1, None), holds)
        self.holds({'label': 'x', 'cgroup': 'ci.slice/a'}, {'label': 'y', 'cgroup': 'ci.slice/ab'})
        self.assertEqual(self.facts('--fresh')[0], 0, 'siblings sharing first letters are not nested')

    def test_a_reservation_file_with_a_holds_name_gets_a_note(self):
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.runners(2000)
        with open(os.path.join(self.m.reserve, 'ci-slice.conf'), 'w') as f:
            f.write('1000 /x/app\n1000 /x/web\n')
        code, d, _ = self.held()
        self.assertEqual(sorted((r['name'], r['mb']) for r in d['reservations']),
                         [('ci-slice', 1000), ('ci-slice', 1000), ('ci-slice', 4096)], 'all of them still hold')
        self.assertEqual([n for n in d['notes'] if 'name of a machine-file hold' in n],
                         ['reservation ci-slice.conf has the name of a machine-file hold: both hold; rename the file'])

    def test_the_machine_file_missing_empty_or_broken(self):
        self.runners(2000)
        for data in (None, {'version': 1}, {'version': 1, 'heavy': {}}, {'version': 1, 'heavy': {'queue': {}}},
                     {'version': 1, 'heavy': {'capacity': {}}}):
            if data is not None:
                self.machine_file(data)
            code, d, held = self.held()
            self.assertEqual((code, held), (0, {}), data)
        hold = {'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'}
        for data, mode in (('', 0o644), ('{"version": 1, "heavy": {"capac', 0o644),
                           ({'version': 1, 'heavy': {'capacity': {'holds': [hold]}}}, 0o666),
                           ({'version': 1, 'heavy': {'capacity': {'holds': [hold, hold]}}}, 0o644),
                           ({'version': 1, 'heavy': {'capacity': {'holds': [dict(hold, cgroup='user.slice/x')]}}},
                            0o644),
                           ({'version': 1, 'heavy': {'capacity': {'holds': [dict(hold, cgroup='a/../b')]}}}, 0o644),
                           ({'version': 1, 'heavy': {'capacity': {'holds': [dict(hold, budget=1)]}}}, 0o644),
                           ({'version': 1, 'heavy': {'capacity': {'holds': [{'label': 'x'}]}}}, 0o644),
                           ({'version': 1, 'heavy': {'capacity': {'slots': 2}}}, 0o644)):
            self.machine_file(data, mode)
            self.assertEqual(self.facts('--fresh'), (1, None), data)    # never free on a broken machine file
        code, out, err = self.cli([T3CAP, '--long', '64'])
        self.assertEqual(code, 1)
        self.assertRegex(out.splitlines()[-1], r'^NOT OK: heavy facts: .*heavy\.capacity')

    def test_a_changed_machine_file_is_read_again_within_5_s(self):
        self.runners(2000)
        self.assertEqual(self.facts('--mb', '64')[1]['reservations'], [])
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.assertEqual([r['name'] for r in self.facts('--mb', '64')[1]['reservations']], ['ci-slice'])

    def test_t3_capacity_shows_the_hold(self):
        self.holds({'label': 'ci-slice', 'cgroup': 'ci.slice/ci-runners.slice'})
        self.runners(2000)
        code, out, _ = self.cli([T3CAP, '--long', '64'])
        self.assertEqual(code, 0, out)
        self.assertIn('available=10192MB', out.splitlines()[0])
        self.assertEqual(out.splitlines()[1], 'reservations: ci-slice:4096MB(using 2000,holding 2096)')

    def light_of(self, uid, anon_mb, limit=str(2048 * MB)):
        """A "CI light" slice in user uid's own manager, using anon_mb (#949)."""
        folder = f'/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/ci.slice/ci-light.slice'
        self.m.write(folder + '/memory.stat', f'anon {anon_mb * MB}\nshmem 0\n')
        self.m.write(folder + '/memory.max', f'{limit}\n')
        self.m.write(folder + '/run-light.scope/memory.stat', f'anon {anon_mb * MB}\nshmem 0\n')   # the step
        return folder[len('/sys/fs/cgroup/'):]

    def test_a_slice_in_a_user_manager_holds_its_room_while_it_is_busy(self):
        # #949: while a light step runs, every caller (its own user's builds too) keeps what the slice can still grow
        # to, not just what it uses now
        other = int(OTHER.split('user@')[1].split('.')[0])
        for uid in (other, UID):
            with self.subTest(uid=uid):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.m.cache)         # other settings start "elevated" (#945): a first call here
                cgroup = self.light_of(uid, 1500)
                self.holds({'label': 'ci-light', 'cgroup': cgroup})
                code, d, held = self.held()
                self.assertEqual((code, held), (0, {'ci-light': (2048, 1500)}), d and d['notes'])
                self.assertEqual(d['memory']['holdMb'], 2048 - 1500)
                self.assertEqual(d['memory']['owedMb'], 0, 'its step is not a heavy job: counted once, as the hold')
                self.light_of(uid, 500)                # idle (at most inUseFromMb, 1024): holds nothing
                self.assertEqual(self.held()[2], {})
                self.light_of(uid, 1500)
                code, out, _ = self.cli([T3CAP, '--long', '64'])   # t3-capacity, the callers' command, names it
                self.assertEqual(code, 0, out)
                self.assertEqual(out.splitlines()[1], 'reservations: ci-light:2048MB(using 1500,holding 548)')
                self.holds({'label': 'ci-light', 'cgroup': cgroup, 'users': [hf.user_name()]})
                self.assertEqual(self.held()[2], {}, 'users still leaves a hold\'s own users out')
                shutil.rmtree(self.m.root + '/sys/fs/cgroup/' + cgroup)
        shutil.rmtree(self.m.root + MANAGER)        # the machine tier (a CI runner's user) holds it too
        os.unlink(self.m.cache)
        cgroup = self.light_of(other, 1500)
        self.holds({'label': 'ci-light', 'cgroup': cgroup})
        code, d, held = self.held()
        self.assertEqual((d['tier'], held), ('machine', {'ci-light': (2048, 1500)}), d['notes'])

    def test_the_example_machine_file_is_accepted(self):
        with open(os.path.join(os.path.dirname(KIT), 'common', 'machine.example.json')) as f:
            self.machine_file(f.read())
        self.assertEqual(self.facts('--fresh')[0], 0)
        self.assertEqual([h['label'] for h in hf.capacity_settings(
            hq.machine_file, hq.SECTION, self.m.root + '/etc/fork-kit/machine.json', os.getuid())['holds']],
            ['ci-slice'])

    def test_the_sweep_and_the_queue_accept_the_capacity_part(self):
        sweep = load_module('heavy_sweep', os.path.join(KIT, 'lib', 'heavy_sweep.py'))
        self.assertIn('capacity', sweep.SECTION_SPEC)
        self.assertIn('capacity', hq.SECTION)


class State(Case):
    def test_a_second_call_within_5_s_uses_the_cache_and_later_reads_again(self):
        first = self.facts('--mb', '64')[1]
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 6000))
        self.assertEqual(self.facts('--mb', '64', now=NOW + datetime.timedelta(seconds=4.9))[1]['memory'],
                         first['memory'])
        later = self.facts('--mb', '64', now=NOW + datetime.timedelta(seconds=5))[1]
        self.assertEqual(later['memory']['availableMb'], 6000)
        self.assertEqual(os.stat(self.m.cache).st_mode & 0o777, 0o600)

    def test_a_future_broken_empty_or_foreign_cache_is_read_again(self):
        self.facts()
        with open(self.m.cache) as f:
            good = f.read()
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 6000))
        for text, mode in ((good, 0o644), ('', 0o600), ('{"v": 1', 0o600), ('[1]', 0o600),
                           (json.dumps(dict(json.loads(good), v=hf.CACHE_VERSION + 1)), 0o600),
                           (json.dumps(dict({k: v for k, v in json.loads(good).items() if k != 'key'}, v=1)), 0o600),
                           (json.dumps(dict(json.loads(good), key='other.slice\n/q\n/r')), 0o600),
                           (json.dumps(dict(json.loads(good), extra=1)), 0o600), ('{"v": NaN}', 0o600)):
            with self.subTest(text=text[:20], mode=oct(mode)):
                with open(self.m.cache, 'w') as f:
                    f.write(text)
                os.chmod(self.m.cache, mode)
                self.assertEqual(self.facts()[1]['memory']['availableMb'], 6000)
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 7000))
        self.assertEqual(self.facts(now=NOW - datetime.timedelta(seconds=1))[1]['memory']['availableMb'], 7000,
                         'a cache from the future is not used')
        os.unlink(self.m.cache)
        os.symlink(os.path.join(self.tmp, 'elsewhere'), self.m.cache)
        self.assertEqual(self.facts()[1]['memory']['availableMb'], 7000)

    def test_a_writer_stopped_half_way_leaves_no_trace_that_matters(self):
        stale = self.m.cache + '.123.abcd.tmp'
        fresh = self.m.cache + '.124.abcd.tmp'
        for p in (stale, fresh):
            with open(p, 'w') as f:
                f.write('{"v": 1, "half')
        os.utime(stale, (time.time() - 120, time.time() - 120))
        code, d = self.facts()
        self.assertEqual(code, 0)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.m.cache))),
                         sorted([os.path.basename(self.m.cache), os.path.basename(fresh)]))
        os.chmod(os.path.dirname(self.m.cache), 0o500)             # cannot write: still answers, says so
        self.addCleanup(os.chmod, os.path.dirname(self.m.cache), 0o700)
        code, d = self.facts('--fresh')
        self.assertEqual(code, 0)
        self.assertTrue(any(n.startswith('cache not written') for n in d['notes']))

    def test_pressure_changes_only_and_the_deciding_reading_survive_a_torn_log(self):
        log = os.path.join(self.m.home, '.local', 'state', 'heavy', 'pressure.jsonl')
        self.m.job('job-test', 768, 357)
        self.facts()
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, 'w') as f:
            f.write('{"atMs":')
        self.m.write(MANAGER + '/heavy.slice/memory.pressure', psi(13, 12))
        for seconds in (6, 12):
            self.facts(now=NOW + datetime.timedelta(seconds=seconds))
        self.m.write(MANAGER + '/heavy.slice/memory.pressure', CALM)
        wait = RULE['pressure']['severeClearSeconds']
        for seconds in (18, 18 + wait):
            self.facts(now=NOW + datetime.timedelta(seconds=seconds))
        rows = list(hf.hist.rows(log))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], {'atMs': int(NOW.timestamp() * 1000) + 6000, 'group': 'job',
                                   'from': 'ok', 'to': 'severe', 'signal': 'box full 12%'})
        self.assertEqual(rows[1]['signal'], f'severe clear {wait}s')

    def test_an_empty_slice_recovers_one_job_only_after_raw_calm(self):
        box = MANAGER + '/heavy.slice'
        self.m.write(box + '/cgroup.events', 'populated 0\n')
        os.utime(self.m.root + box, (1, 1))
        self.m.write('/proc/pressure/memory', psi(13, 11.26))

        def at(seconds, kind='job-test'):
            return self.facts('--fresh', '--kind', kind, now=NOW + datetime.timedelta(seconds=seconds))[1]['level']

        self.assertEqual(at(0), 'severe')
        self.m.write('/proc/pressure/memory', CALM)
        wait = RULE['pressure']['elevatedConfirmSeconds']
        self.assertEqual(at(5), 'severe')
        self.m.write(box + '/cgroup.events', 'populated 1\n')
        self.assertEqual(at(5 + wait), 'severe')
        self.m.write(box + '/cgroup.events', 'populated 0\n')
        self.assertEqual(at(10 + wait), 'severe')
        self.assertEqual(at(10 + 2 * wait), 'elevated')
        self.assertEqual(at(10 + 2 * wait, WRITER), 'severe')
        self.m.write('/proc/pressure/memory', psi(13, 11.26))
        self.assertEqual(at(15 + 2 * wait), 'severe')

    def test_pressure_carries_from_the_last_reading(self):
        self.m.write('/proc/pressure/memory', psi(50))
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'elevated')
        self.m.write('/proc/pressure/memory', CALM)
        wait = RULE['pressure']['elevatedClearSeconds']
        t = NOW + datetime.timedelta(seconds=6)
        self.assertEqual(self.facts('--mb', '64', now=t)[1]['level'], 'elevated', 'calm starts, the wait begins')
        t2 = t + datetime.timedelta(seconds=wait)
        hops = [self.facts('--mb', '64', now=t + datetime.timedelta(seconds=s))[1]['level']
                for s in range(6, wait, 6)]
        self.assertEqual(set(hops), {'elevated'})
        self.assertEqual(self.facts('--mb', '64', now=t2)[1]['level'], 'ok')
        self.m.write('/proc/pressure/memory', psi(50))
        self.facts('--fresh', now=t2 + datetime.timedelta(seconds=6))
        self.m.write('/proc/pressure/memory', CALM)
        later = t2 + datetime.timedelta(seconds=6 + hf.CARRY_SECONDS + 1)
        self.assertEqual(self.facts('--mb', '64', now=later)[1]['level'], 'ok', 'a reading older than 5 min is not carried')

    def test_the_last_swap_reading_carries_to_the_next_call(self):
        # #839: swap that fills between two `heavy facts` calls is seen only through the swap free carried in the
        # cache (the trend); without it each call would see no trend and stay "ok". The trend counts only where the
        # machine has no PSI (#882 S7), so this machine has none.
        os.unlink(self.m.root + '/proc/pressure/memory')
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288, swap_free=600))
        self.assertEqual(self.facts('--mb', '64')[1]['level'], 'ok', 'no trend yet')
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288, swap_free=500))
        t = NOW + datetime.timedelta(seconds=6)
        fill = RULE['pressure']['swapFillingMb']
        self.assertLess(fill, 100)
        self.assertEqual(self.facts('--mb', '64', now=t)[1]['level'], 'ok',
                         f'it fell 100 MB (more than {fill}) since the last call, under 15% free: filling, a first read')
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288, swap_free=400))
        t = t + datetime.timedelta(seconds=RULE['pressure']['elevatedConfirmSeconds'])
        self.assertEqual(self.facts('--mb', '64', now=t)[1]['level'], 'elevated', 'still filling: the second in a row')
        os.unlink(self.m.cache)                     # the same reading without the carried one: no trend
        self.assertEqual(self.facts('--mb', '64', now=t)[1]['level'], 'ok')
        with open(self.m.cache) as f:
            self.assertEqual(json.load(f)['pressure']['job']['swapFreeMb'], 400, 'kept for the next call')

    def test_cost_file_missing_learned_broken(self):
        build = 'job-build'
        if build not in RULE['kinds']:
            self.skipTest('no job-build kind in the rule')
        self.m.job('build', BUILD_MB, demand_mb=0)
        start = self.facts('--fresh')[1]['memory']['owedMb']
        self.assertEqual(start, self.cost(build))
        state = os.path.join(self.m.home, '.local', 'state', 'heavy')
        os.makedirs(state)
        with open(os.path.join(state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'build': [self.cost(build) * 2]}}, f)
        learned = self.facts('--fresh')[1]['memory']['owedMb']
        self.assertEqual(learned, hq.reservation('build', self.cost(build), state, out=lambda m: None)[0])
        self.assertGreater(learned, start)
        # #2850: one old outlier: the capacity rule charges what the queue books, by the same heavy.queue.booking
        runs = [self.cost(build) * 3] + [self.cost(build)] * 12
        with open(os.path.join(state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'build': runs}, 'steps': {'build': {'s': {'runs': [[r, 1] for r in runs],
                                                                                   'at': 1}}}}, f)
        charged = {}
        for booking in ('recent', 'highest'):
            self.machine_file({'version': 1, 'heavy': {'queue': {'booking': booking}}})
            want = hq.reservation('build', self.cost(build), state, out=lambda m: None, booking=booking)[0]
            charged[booking] = want
            self.assertEqual(self.facts('--fresh')[1]['memory']['owedMb'], want, booking)
            self.assertEqual(self.facts('--kind', 'build', '--step', 's', '--mb', '128', '--fresh')[1]['memory']['costMb'],
                             want, booking)
        self.assertLess(charged['recent'], charged['highest'])
        for text in ('{broken', '', '[]'):
            with open(os.path.join(state, 'peaks.json'), 'w') as f:
                f.write(text)
            self.assertEqual(self.facts('--fresh')[1]['memory']['owedMb'], start, text)

    def step_history(self, start):
        """peaks.json: a build kind that one big run taught twice its start value, and its steps (#2650)."""
        state = os.path.join(self.m.home, '.local', 'state', 'heavy')
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'build': [start * 2, 600, 300]},
                       'steps': {'build': {'small': {'runs': [[300, 1]], 'at': 1},
                                           'mid': {'runs': [[2400, 1], [1900, 1]], 'at': 2},
                                           'unsure': {'runs': [[300, 0]], 'at': 3},      # failed or stopped only
                                           'cold': {'runs': [[start * 2, 1]], 'at': 4}}}}, f)
        kind = hq.reservation('build', start, state, out=lambda m: None)[0]
        self.assertGreater(kind, start)
        return state, kind

    def test_a_job_whose_step_has_learned_is_charged_its_steps_peak_asking_and_running(self):
        """#2650: one big build taught its kind twice the start value, and every build was charged that. A step that
        has learned (heavy_queue.step_runs, the queue's own rule) is charged its own peak x 1.15 instead, when it asks
        (--step) and while it runs (its ticket's step), never under its kind's start value."""
        start = self.cost('job-build')
        state, kind = self.step_history(start)
        mid = hq._learned(2400)                         # 2816 MB: above the start value, below the kind's
        self.assertTrue(start < mid < kind)
        ask = lambda *step: self.facts('--kind', 'build', '--mb', '128', *step, '--fresh')[1]['memory']['costMb']
        self.assertEqual((ask('--step', 'small'), ask('--step', 'mid'), ask()), (start, mid, kind),
                         'a small step costs the start value (its floor), a bigger one its own peak, no step the kind')
        self.assertEqual(ask('--step', 'cold'), kind, 'a step whose own peak is the big one costs that')
        self.m.job('build', 384, demand_mb=0, step='small')         # running: the queue reserved the step's 384 MB
        self.m.job('build', mid, demand_mb=0, step='mid')
        self.assertEqual(self.facts('--fresh')[1]['memory']['owedMb'], start + mid,
                         'running jobs owe what their steps were charged when they asked')
        for argv in (['--step', 'small'], ['--kind', 'build', '--step', 'Bad Step'], ['--kind', 'build', '--step']):
            self.assertEqual(self.facts(*argv)[0], 2, f'{argv}: a usage error, never a cheaper answer')

    def test_a_step_that_has_not_learned_is_charged_its_kinds_value(self):
        """#2650 S2: no step (an older heavy's ticket or ask), a new step, one with only failed or stopped runs, a
        history without steps (an older heavy's file) or one that cannot be read: the kind's value, as before."""
        start = self.cost('job-build')
        state, kind = self.step_history(start)
        self.m.job('build', 384, demand_mb=0)                       # an older heavy's ticket: no step
        self.m.job('build', 384, demand_mb=0, step='unsure')
        self.m.job('build', 384, demand_mb=0, step='new')
        d = self.facts('--kind', 'build', '--step', 'unsure', '--mb', '128', '--fresh')[1]['memory']
        self.assertEqual((d['owedMb'], d['costMb']), (3 * kind, kind))
        self.m.job('build', 384, demand_mb=0, step='small')
        for text, want in ((json.dumps({'v': 1, 'kinds': {'build': [start * 2]}}), kind), ('{broken', start)):
            with open(os.path.join(state, 'peaks.json'), 'w') as f:
                f.write(text)
            d = self.facts('--kind', 'build', '--step', 'small', '--mb', '128', '--fresh')[1]['memory']
            self.assertEqual((d['owedMb'], d['costMb']), (4 * want, want), text)

    def test_two_callers_at_once(self):
        self.m.agent('a', 100)
        procs = [subprocess.Popen([HEAVY, 'facts', '--mb', '64'], stdout=subprocess.PIPE, cwd=self.work,
                                  env=self.m.env(PWD=self.work)) for _ in range(6)]
        outs = [(p.communicate(timeout=60)[0], p.returncode) for p in procs]
        for out, code in outs:
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out)['queue']['agents'], 1)
        self.assertEqual(os.listdir(os.path.dirname(self.m.cache)), [os.path.basename(self.m.cache)])
        with open(self.m.cache) as f:
            data = json.load(f)
        folder = hf.given_folder(os.path.dirname(self.m.cache))[0]
        self.addCleanup(folder.close)
        name = os.path.basename(self.m.cache)
        self.assertEqual(hf.read_cache(folder, name, data['atMs'], data['key'])[0]['queue']['agents'], 1)
        self.assertEqual(hf.read_cache(folder, name, data['atMs'], 'another key'), (None, hf.no_carry()))

    def test_without_a_cache_folder_the_level_never_drops_straight_to_ok(self):
        tmp_root = os.path.join(self.tmp, 'tmp')
        os.makedirs(os.path.join(tmp_root, f'heavy-facts-{UID}'), mode=0o700)
        os.chmod(os.path.join(tmp_root, f'heavy-facts-{UID}'), 0o777)    # planted first, open to others
        home = self.loose_home()                                            # and no home that can hold one (#951)
        env = {'HEAVY_FACTS_CACHE': '', 'HOME': home}
        with self.no_run_user(tmp_root, self.passwd_home(home)):
            for i in range(3):                      # a calm machine, called again and again: every call starts over
                code, d = self.facts('--mb', '64', now=NOW + datetime.timedelta(minutes=i * 10), env=env)
                self.assertEqual((code, d['level']), (75, 'elevated'), i)
            code, d = self.facts('--kind', WRITER, env=env)
            self.assertEqual((code, d['level']), (0, 'elevated'), 'the floor still admits')
            self.assertTrue(any(n.startswith('no cache: ') for n in d['notes']), d['notes'])
        self.assertFalse(os.path.exists(self.m.cache))
        self.assertEqual(os.listdir(os.path.join(tmp_root, f'heavy-facts-{UID}')), [])

    def test_a_cache_of_another_version_never_skips_the_hold_down(self):
        # #945: a cache file that is there but cannot be used (once per user after a version change, or while an
        # old heavy writes it too) carried nothing, so the level went straight to the raw one, past the hold-down.
        # Now it starts "elevated", as with no cache folder; a missing or old (> 5 min) one carries nothing, as before
        self.facts('--mb', '64')
        with open(self.m.cache) as f:
            good = json.loads(f.read())
        for name, text in (('old version', json.dumps(dict(good, v=hf.CACHE_VERSION - 1))),
                           ('other settings', json.dumps(dict(good, key='other'))), ('broken', '{"v": 2')):
            with self.subTest(cache=name):
                with open(self.m.cache, 'w') as f:
                    f.write(text)
                code, d = self.facts('--mb', '64', now=NOW + datetime.timedelta(seconds=10))
                self.assertEqual((code, d['level']), (75, 'elevated'))
        later = NOW + datetime.timedelta(seconds=10 + RULE['pressure']['elevatedClearSeconds'])
        self.assertEqual(self.facts('--mb', '64', now=later)[0], 0, 'calm long enough: ok again')
        os.unlink(self.m.cache)
        self.assertEqual(self.facts('--mb', '64', now=later)[1]['level'], 'ok', 'no cache file yet: as before')
        with open(self.m.cache) as f:
            good = json.loads(f.read())
        with open(self.m.cache, 'w') as f:
            f.write(json.dumps(dict(good, atMs=good['atMs'] + 60000)))
        self.assertEqual(self.facts('--mb', '64', now=later)[1]['level'], 'elevated', 'from the future')

    def test_without_a_temporary_folder_it_can_write_there_is_no_cache(self):
        # #945: tempfile.gettempdir() ends in the working folder when no temporary folder can be written, so a
        # read-only sandbox got a heavy-facts-<uid>/ folder in the job's tree. Now: $TMPDIR, else /tmp, else none
        if os.geteuid() == 0:
            self.skipTest('root can write every folder')
        closed = os.path.join(self.tmp, 'closed')
        os.makedirs(closed)
        os.chmod(closed, 0o555)
        self.addCleanup(os.chmod, closed, 0o755)
        home = self.loose_home()
        with mock.patch.object(hf, 'RUN_USER', os.path.join(self.tmp, 'no-run')), \
                mock.patch.object(hf, 'TMP_DIRS', (closed,), create=True), mock.patch.object(tempfile, 'tempdir', None), \
                mock.patch.object(tempfile, '_candidate_tempdir_list', lambda: [closed, os.getcwd()]):
            with self.passwd_home(home):
                code, d = self.facts('--mb', '64', env={'HEAVY_FACTS_CACHE': '', 'TMPDIR': closed, 'HOME': home})
            self.assertEqual(os.listdir(self.work), [], 'a cache folder was made in the working folder')
            self.assertEqual((code, d['level']), (75, 'elevated'))
            self.assertTrue(any(n.startswith('no cache: no temporary folder') for n in d['notes']), d['notes'])
            # #951: a home that can hold it: the cache goes there instead, with a note
            code, d = self.facts('--mb', '64', now=NOW + datetime.timedelta(hours=1),
                                 env={'HEAVY_FACTS_CACHE': '', 'TMPDIR': closed})
        self.assertEqual(os.listdir(self.work), [], 'a cache folder was made in the working folder')
        self.assertEqual((code, d['level']), (0, 'ok'), d['notes'])
        self.assertTrue(any(n.startswith('no temporary folder') and os.path.join(self.m.home, '.cache') in n
                            for n in d['notes']), d['notes'])

    def test_without_run_user_the_cache_is_a_private_temporary_folder(self):
        # #844: a user with no user manager has no /run/user/<uid>; without a cache every call would start
        # "elevated" and a --mb ask would never be OK. A folder only it can use in the temporary folder keeps it
        tmp_root = os.path.join(self.tmp, 'tmp')
        os.makedirs(tmp_root)
        folder = os.path.join(tmp_root, f'heavy-facts-{UID}')
        with mock.patch.object(hf, 'RUN_USER', os.path.join(self.tmp, 'no-run')), \
                mock.patch.object(hf, 'TMP_ROOT', tmp_root):
            code, d = self.facts('--mb', '64', env={'HEAVY_FACTS_CACHE': ''})
            self.assertEqual((code, d['level']), (0, 'ok'), 'as with /run/user: a calm machine is free')
            self.m.write('/proc/meminfo', self.m.meminfo(16384, 6000))
            again = self.facts('--mb', '64', now=NOW + datetime.timedelta(seconds=4), env={'HEAVY_FACTS_CACHE': ''})
            self.assertEqual(again[1]['memory'], d['memory'], 'a second call within 5 s is answered from the cache')
            self.assertEqual(os.lstat(folder).st_mode & 0o777, 0o700)
            self.assertEqual(len(os.listdir(folder)), 1)
            self.assertRegex(os.listdir(folder)[0], r'^heavy-facts-v%d-[0-9a-f]{16}\.json$' % hf.CACHE_VERSION)
            for planted in ('link', 'file', 'open'):     # a folder that is not one only this user can use: no cache
                with self.subTest(planted=planted):
                    shutil.rmtree(folder)
                    if planted == 'link':
                        os.makedirs(os.path.join(self.tmp, 'elsewhere'), mode=0o700, exist_ok=True)
                        os.symlink(os.path.join(self.tmp, 'elsewhere'), folder)
                    elif planted == 'file':
                        open(folder, 'w').close()
                    else:
                        os.mkdir(folder)
                        os.chmod(folder, 0o755)
                    home = self.loose_home()        # and no home that can hold one (#951: else it goes there)
                    with self.passwd_home(home):
                        code, d = self.facts('--mb', '64', now=NOW + datetime.timedelta(seconds=30),
                                             env={'HEAVY_FACTS_CACHE': '', 'HOME': home})
                    self.assertEqual((code, d['level']), (75, 'elevated'))
                    self.assertTrue(any(n.startswith('no cache: ') for n in d['notes']), d['notes'])
                    self.assertEqual(os.listdir(os.path.join(self.tmp, 'elsewhere')) if planted == 'link' else [], [])
                    if planted == 'open':
                        os.rmdir(folder)
                    else:
                        os.unlink(folder)
                    os.mkdir(folder, 0o700)

    def no_run_user(self, tmp_root, *more):
        """No /run/user/<uid>, and <tmp_root> as the temporary folder (with more patches)."""
        stack = contextlib.ExitStack()
        for p in (mock.patch.object(hf, 'RUN_USER', os.path.join(self.tmp, 'no-run')),
                  mock.patch.object(hf, 'TMP_ROOT', tmp_root)) + more:
            stack.enter_context(p)
        return stack

    def loose_home(self):
        """A home in a folder others can write that is not sticky: no cache may go there (#951). Its path."""
        loose = os.path.join(self.tmp, 'loose')
        home = os.path.join(loose, 'home')
        os.makedirs(home, 0o700, exist_ok=True)
        os.chmod(loose, 0o777)
        return home

    def passwd_home(self, home):
        """pwd.getpwuid with this user's home as `home` (other users' as they are)."""
        import pwd
        real = pwd.getpwuid

        def entry(uid):
            e = real(uid)
            return types.SimpleNamespace(pw_name=e.pw_name, pw_dir=home, pw_uid=e.pw_uid) if uid == UID else e
        return mock.patch.object(pwd, 'getpwuid', entry)

    def test_a_swappable_home_gets_no_agent_or_growth_history(self):
        home = self.loose_home()
        self.m.agent(None, 200, unit='t3code-claude-writer-00000001.scope')
        # The safe password database home can hold a cache but cannot vouch for the state path under HOME.
        _, d = self.facts('--kind', 'test', '--fresh', env={'HOME': home})
        with mock.patch.dict(os.environ, HOME=home):
            hf.record_decision(os.path.join(home, '.local', 'state', 'heavy'), 'test', d)
        self.assertEqual(os.listdir(home), [])

    def test_a_taken_temporary_cache_name_falls_back_to_a_private_folder_in_the_home(self):
        # #951 point 2: another user can make <tmp>/heavy-facts-<uid> (or a file of that name) before this user
        # does; heavy refused it and ran without a cache, so every call started "elevated" and a --mb ask was never
        # OK. Now the cache goes in a folder only this user can use in its home (~/.cache) instead
        tmp_root = os.path.join(self.tmp, 'tmp')
        os.makedirs(tmp_root)
        taken = os.path.join(tmp_root, f'heavy-facts-{UID}')
        elsewhere = os.path.join(self.tmp, 'elsewhere')
        os.makedirs(elsewhere, 0o700)
        cache_root = os.path.join(self.m.home, '.cache')
        env = {'HEAVY_FACTS_CACHE': ''}

        def fallback():
            names = os.listdir(cache_root)
            self.assertEqual(len(names), 1, names)
            self.assertTrue(names[0].startswith('heavy-facts'), names)
            return os.path.join(cache_root, names[0])
        with self.no_run_user(tmp_root):
            for i, planted in enumerate(('file', 'open', 'link')):
                with self.subTest(planted=planted):
                    if planted == 'file':
                        open(taken, 'w').close()
                    elif planted == 'open':
                        os.unlink(taken)
                        os.mkdir(taken)
                        os.chmod(taken, 0o777)
                    else:
                        os.rmdir(taken)
                        os.symlink(elsewhere, taken)
                    at = NOW + datetime.timedelta(minutes=10 * i)      # past the carry window of the call before
                    self.m.write('/proc/meminfo', self.m.meminfo(16384, 12000))
                    code, d = self.facts('--mb', '64', now=at, env=env)
                    self.assertEqual((code, d['level']), (0, 'ok'), d['notes'])
                    self.assertTrue(any(taken in n for n in d['notes']), d['notes'])
                    self.m.write('/proc/meminfo', self.m.meminfo(16384, 6000))
                    again = self.facts('--mb', '64', now=at + datetime.timedelta(seconds=4), env=env)
                    self.assertEqual(again[1]['memory'], d['memory'], 'runs again: answered from the cache')
                    folder = fallback()
                    self.assertEqual(os.lstat(folder).st_mode & 0o777, 0o700)
                    self.assertEqual(len(os.listdir(folder)), 1, os.listdir(folder))
                    self.assertRegex(os.listdir(folder)[0], r'^heavy-facts-v%d-[0-9a-f]{16}\.json$' % hf.CACHE_VERSION)
                    self.assertEqual(os.listdir(elsewhere), [], 'nothing was written through the planted link')
            # stopped half-way: the fallback folder gone (or never made past ~/.cache): made again
            shutil.rmtree(fallback())
            self.assertEqual(self.facts('--mb', '64', now=NOW + datetime.timedelta(hours=1), env=env)[0], 0)
            fallback()
            # the hold of a NOT OK is kept there too (the same root as facts(): its machine id names the folder)
            with mock.patch.dict(os.environ, dict(env, HOME=self.m.home)), mock.patch.object(hf, 'ROOT', self.m.root):
                self.assertEqual(hf.hold('k:1', 'busy', 1_000_000)[:2], ('busy', None))
                self.assertEqual(hf.hold('k:1', 'free', 1_000_001)[0], 'busy', 'held in the fallback folder')
            self.assertIn(hf.HOLD_FILE, os.listdir(fallback()))
            # a ~/.cache that is a link or open to others, or a home in a folder others can write: no cache, as before
            shutil.rmtree(cache_root)
            for bad in ('link', 'open', 'home'):
                with self.subTest(bad=bad):
                    home = self.m.home
                    if bad == 'link':
                        os.symlink(elsewhere, cache_root)
                    elif bad == 'open':
                        os.mkdir(cache_root)
                        os.chmod(cache_root, 0o777)
                    else:
                        loose = os.path.join(self.tmp, 'loose')
                        os.makedirs(os.path.join(loose, 'home'), 0o700)
                        os.chmod(loose, 0o777)          # not sticky: another user could swap home for theirs
                        home = os.path.join(loose, 'home')
                    with self.passwd_home(home):
                        code, d = self.facts('--mb', '64', now=NOW + datetime.timedelta(hours=2),
                                             env=dict(env, HOME=home))
                    self.assertEqual((code, d['level']), (75, 'elevated'), d['notes'])
                    self.assertTrue(any(n.startswith('no cache: ') for n in d['notes']), d['notes'])
                    self.assertEqual(os.listdir(elsewhere), [])
                    if bad == 'home':
                        self.assertEqual(os.listdir(home), [], 'nothing made in a home others can swap')
                    elif bad == 'link':
                        os.unlink(cache_root)
                    else:
                        os.rmdir(cache_root)

    def test_two_machines_with_one_home_and_one_host_name_never_share_the_home_cache(self):
        # #996 item 3: the home cache folder was named by the host name only, so two machines that share a home and
        # a host name (clones, cloud images) read each other's 5 s readings. Now the machine id is in the name too
        tmp_root = os.path.join(self.tmp, 'tmp')
        os.makedirs(tmp_root)
        open(os.path.join(tmp_root, f'heavy-facts-{UID}'), 'w').close()     # the temporary name taken: the home
        cache_root = os.path.join(self.m.home, '.cache')
        env = {'HEAVY_FACTS_CACHE': ''}
        one, two = '0123456789abcdef' * 2, 'fedcba9876543210' * 2

        def on(machine, avail, at):
            self.m.write('/etc/machine-id', machine + '\n')
            os.chmod(self.m.root + '/etc', 0o755)           # (the machine file's folder must be closed to others)
            self.m.write('/proc/meminfo', self.m.meminfo(16384, avail))
            return self.facts('--mb', '64', now=at, env=env)[1]['memory']['availableMb']
        with self.no_run_user(tmp_root):
            self.assertEqual(on(one, 12000, NOW), 12000)
            self.assertEqual(on(one, 6000, NOW + datetime.timedelta(seconds=1)), 12000, 'runs again: the cache')
            self.assertEqual(on(two, 6000, NOW + datetime.timedelta(seconds=2)), 6000, 'never the other one\'s')
            folders = sorted(os.listdir(cache_root))
            self.assertEqual(len(folders), 2, folders)
            self.assertTrue(all(f.startswith(f'heavy-facts-{hf.host_name()}-') for f in folders), folders)
            # the previous kit's folder (host name only) is never read and never removed: another machine of this
            # home may still run that kit
            old = os.path.join(cache_root, f'heavy-facts-{hf.host_name()}')
            os.rename(os.path.join(cache_root, folders[0]), old)
            before = {n: os.stat(os.path.join(old, n)).st_mtime_ns for n in os.listdir(old)}
            self.assertEqual(on(one, 3000, NOW + datetime.timedelta(seconds=3)), 3000, 'the old cache was read')
            self.assertEqual({n: os.stat(os.path.join(old, n)).st_mtime_ns for n in os.listdir(old)}, before)
        # no machine id (or an unset one, "uninitialized" on a first boot): the boot id; neither: the host name
        with mock.patch.object(hf, 'ROOT', self.m.root):
            self.assertEqual(hf.machine_tag(), f'{hf.host_name()}-{one[:16]}')
            os.unlink(self.m.root + '/etc/machine-id')
            self.m.write('/proc/sys/kernel/random/boot_id', '01234567-89ab-cdef-0123-456789abcdef\n')
            # #998 item 3: a boot id is marked "boot" (its stale folders are removed: their names are this kit's)
            self.assertEqual(hf.machine_tag(), f'{hf.host_name()}-boot-0123456789abcdef')
            self.m.write('/etc/machine-id', 'uninitialized\n')
            self.assertEqual(hf.machine_tag(), f'{hf.host_name()}-boot-0123456789abcdef')
            self.m.write('/var/lib/dbus/machine-id', two + '\n')     # D-Bus's own machine id: steady, before the boot id
            self.assertEqual(hf.machine_tag(), f'{hf.host_name()}-{two[:16]}')
            os.unlink(self.m.root + '/var/lib/dbus/machine-id')
            os.unlink(self.m.root + '/proc/sys/kernel/random/boot_id')
            self.assertEqual(hf.machine_tag(), hf.host_name())

    def test_stale_boot_id_cache_folders_of_this_kit_are_removed(self):
        # #998 item 3: without a machine id the home cache folder is named by the boot id, so each boot made a new one
        # and nothing removed the old ones. A "boot" folder of this host name (not this boot's) whose files were not
        # written for STALE_BOOT_SECONDS is removed; the old kit's host-only folder, machine-id folders, other hosts'
        # and anything not a plain folder of plain files are never touched
        tmp_root = os.path.join(self.tmp, 'tmp')
        os.makedirs(tmp_root)
        open(os.path.join(tmp_root, f'heavy-facts-{UID}'), 'w').close()     # the temporary name taken: the home
        cache_root = os.path.join(self.m.home, '.cache')
        host = hf.host_name()
        one, two = '0123456789abcdef', 'fedcba9876543210'

        def boot(ident):
            return f'heavy-facts-{host}-boot-{ident}'

        def on(ident, at=NOW):
            self.m.write('/proc/sys/kernel/random/boot_id', ident * 2 + '\n')
            code, d = self.facts('--mb', '64', now=at, env={'HEAVY_FACTS_CACHE': ''})
            self.assertEqual(code, 0, d)
            return sorted(os.listdir(cache_root))

        def age(path):
            old = time.time() - 2 * 86400
            for name in os.listdir(path) if os.path.isdir(path) else ():
                os.utime(os.path.join(path, name), (old, old), follow_symlinks=False)
            os.utime(path, (old, old), follow_symlinks=False)

        def made(name, files=('heavy-facts-v4-0123456789abcdef.json',), folder=True):
            path = os.path.join(cache_root, name)
            if folder:
                os.makedirs(path, 0o700)
                for f in files:                     # a/: a folder; @a: a link; else a plain file
                    if f.endswith('/'):
                        os.makedirs(os.path.join(path, f))
                    elif f.startswith('@'):
                        os.symlink(os.path.join(self.tmp, 'elsewhere'), os.path.join(path, f))
                    else:
                        open(os.path.join(path, f), 'w').close()
            else:
                open(path, 'w').close()
            age(path)
            return name
        with self.no_run_user(tmp_root):
            self.assertEqual(on(one), [boot(one)])
            self.assertEqual(on(two, NOW + datetime.timedelta(seconds=1)), [boot(one), boot(two)],
                             'a boot folder written just now is kept (a clone of this host name may use it)')
            age(os.path.join(cache_root, boot(one)))
            kept = [made(f'heavy-facts-{host}'),                    # the old kit's host-only folder
                    made(f'heavy-facts-{host}-{one}'),              # a machine-id folder (another machine's)
                    made(f'heavy-facts-other-host-boot-{one}'),     # another host name's
                    made(boot('0' * 16), folder=False),             # not a folder
                    made(boot('1' * 16), files=('sub/',)),          # holds a folder
                    made(boot('6' * 16), files=('a.json', '@link')),  # holds a link
                    made(boot('2' * 15))]                           # not a name this kit makes
            for i in range(2):                                      # runs again: the same answer
                self.assertEqual(on(two, NOW + datetime.timedelta(seconds=2 + i)), sorted(kept + [boot(two)]))
            # stopped half-way: a stale folder that lost some of its files (its own time is new) and an empty one
            half = made(boot('3' * 16), files=('a.json', 'b.lock'))
            os.unlink(os.path.join(cache_root, half, 'a.json'))
            empty = made(boot('4' * 16), files=())
            self.assertEqual(on(two, NOW + datetime.timedelta(seconds=5)), sorted(kept + [boot(two)]))
            self.assertFalse(os.path.exists(os.path.join(cache_root, empty)))
            if os.geteuid() != 0:                                   # root reads every folder
                shut = made(boot('5' * 16))
                os.chmod(os.path.join(cache_root, shut), 0)         # cannot be read: kept, the answer unchanged
                self.addCleanup(os.chmod, os.path.join(cache_root, shut), 0o700)
                self.assertEqual(on(two, NOW + datetime.timedelta(seconds=6)), sorted(kept + [boot(two), shut]))

    def test_the_cache_folder_swapped_after_its_check_is_not_followed(self):
        # #951 point 3: the private temporary folder was checked, then used by its path, so a swap between the two
        # (a $TMPDIR that others can write and that is not sticky) pointed the cache and the hold at another folder.
        # Now it is opened once (O_DIRECTORY | O_NOFOLLOW) and every later step goes through that handle
        tmp_root = os.path.join(self.tmp, 'tmp')
        os.makedirs(tmp_root)
        folder = os.path.join(tmp_root, f'heavy-facts-{UID}')
        elsewhere = os.path.join(self.tmp, 'elsewhere')
        os.makedirs(elsewhere, 0o700)

        def swap():
            if not os.path.islink(folder):
                os.rename(folder, folder + '.moved')
                os.symlink(elsewhere, folder)

        def after_swap(real):
            def call(*a, **k):
                swap()
                return real(*a, **k)
            return call
        with self.no_run_user(tmp_root, mock.patch.object(hf, 'read_machine', after_swap(hf.read_machine))):
            code, d = self.facts('--mb', '64', env={'HEAVY_FACTS_CACHE': ''})
        self.assertEqual(code, 0, d)
        self.assertEqual(os.listdir(elsewhere), [], 'the cache was written in the swapped-in folder')
        self.assertEqual(len(os.listdir(folder + '.moved')), 1, 'written in the folder that was checked')
        for f in (folder, folder + '.moved'):           # again for the hold, stopped by nothing: a fresh folder
            os.unlink(f) if os.path.islink(f) else shutil.rmtree(f)
        with self.no_run_user(tmp_root, mock.patch.object(hf, '_hold_lock', after_swap(hf._hold_lock))), \
                mock.patch.dict(os.environ, {'HEAVY_FACTS_CACHE': ''}):
            self.assertEqual(hf.hold('k:1', 'busy', 1_000_000)[:2], ('busy', None))
        self.assertEqual(os.listdir(elsewhere), [], 'the hold was kept in the swapped-in folder')
        self.assertEqual(sorted(os.listdir(folder + '.moved')), sorted([hf.HOLD_FILE, hf.HOLD_LOCK]))

    def test_callers_with_other_settings_taking_turns_each_reach_ok(self):
        # #945: two callers of one user with other settings (here another reservations folder) shared one cache file
        # and each read the other's as unusable, so every call started "elevated": NOT OK on a calm machine for as
        # long as they took turns. Now each has its own file: the first call beside another caller's recent file
        # starts "elevated" (never straight to ok), then each one's own hold-down steps down
        run = os.path.join(self.tmp, 'run')
        os.makedirs(os.path.join(run, str(UID)), mode=0o700)
        other = os.path.join(self.tmp, 'reserve-b.d')
        os.makedirs(other)
        callers = ({'HEAVY_FACTS_CACHE': ''}, {'HEAVY_FACTS_CACHE': '', 'T3_CAPACITY_RESERVE_DIR': other})
        seen = []
        with mock.patch.object(hf, 'RUN_USER', run):
            for i in range(12):                     # A and B take turns every 20 s on a calm machine
                code, d = self.facts('--mb', '64', now=NOW + datetime.timedelta(seconds=20 * i), env=callers[i % 2])
                seen.append((code, d['level']))
        self.assertEqual(seen[:2], [(0, 'ok'), (75, 'elevated')], 'B starts "elevated" beside A\'s fresh file')
        self.assertEqual(seen[-6:], [(0, 'ok')] * 6, seen)
        files = sorted(os.listdir(os.path.join(run, str(UID))))
        self.assertEqual(len(files), 2, files)
        # a cache file of other settings past the carry window carries nothing and is removed on the next write
        stale = os.path.join(run, str(UID), 'heavy-facts.json')     # an older kit's
        open(stale, 'w').close()
        os.utime(stale, (time.time() - hf.CARRY_SECONDS - 60,) * 2)
        with mock.patch.object(hf, 'RUN_USER', run):
            self.facts('--mb', '64', '--fresh', now=NOW + datetime.timedelta(seconds=240), env=callers[0])
        self.assertFalse(os.path.exists(stale))
        self.assertEqual(sorted(os.listdir(os.path.join(run, str(UID)))), files)


# #882 D5: the server's agent learning, as its docs give it (slotObserve.ts learnedAgentMb), spelled out here so the
# tests below fail on main on what a writer costs, not on a name main lacks
RUNS_FILE = 'agent-runs-v4.json'
LEGACY_RUNS_FILE = 'agent-runs.json'          # a kit before v4 writes this one (#2641)
RUNS_TO_LOWER, PEAK_RUNS = 10, 200
LATER = NOW + datetime.timedelta(seconds=30)        # a scope read at NOW and LATER lasted a run (SlotGate.runEnded)
NOW_S, LATER_S = int(NOW.timestamp()), int(LATER.timestamp())


def timed(runs, at_s=NOW_S):
    """Runs (MB) as an agent runs file keeps them: each with when it ended (epoch ms)."""
    return [{'mb': mb, 'atMs': at_s * 1000} for mb in runs]


def learned_mb(runs, kind):
    """The p95 of runs that all ended within the last 24 hours: the highest without the top 5 % (at least one) x 1.15,
    up to 128 MB; the start cost the floor below 10 runs, then half of it; at most 4x it."""
    start, runs = RULE['kinds'][kind]['startMb'], runs[-PEAK_RUNS:]
    out = max(1, len(runs) * 5 // 100)
    runs = sorted(runs)[:-out] + [0] * out                      # left out, but still counted as runs
    b = RULE['learnedBounds']
    floor = -(-start * b['minPercent'] // 100) if len(runs) >= RUNS_TO_LOWER else start
    return min(start * b['maxPercent'] // 100, max(floor, -(-max(runs) * 115 // (100 * 128)) * 128))


class AgentCosts(Case):
    """#882 D5, the kit's half: agent scopes cost what agents here really use, learned from their finished scopes
    with the server's numbers (capacity_rule.learned_agent_mb, held to agent-learning.json), each kind from the runs
    of the units the server's gate learns from (agent-units.json)."""

    LIGHT = 'agent-light'

    def state(self):
        return os.path.join(self.m.home, '.local', 'state', 'heavy', RUNS_FILE)

    def file(self):
        """The agent runs file ({} while there is none)."""
        try:
            with open(self.state()) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def runs(self):
        """Each kind's runs (MB), without the times they ended."""
        return {kind: [run['mb'] for run in runs] for kind, runs in self.file().get('runs', {}).items()}

    @staticmethod
    def unit(i, tag='writer', agent='claude'):
        return f't3code-{agent}-{tag}-{i:08x}.scope'

    def finish(self, i, demand_mb, tag='writer', agent='claude', peak_mb=None, reads=(NOW, LATER), folder=None,
               unit=None):
        """One agent scope that lived with demand_mb and ended; the reads (at `reads`) see it live, then gone.
        folder: the working folder the agent runs in (its project), else none can be read. unit: another unit name."""
        unit = unit or self.unit(i, tag, agent)
        self.m.agent(None, demand_mb, unit=unit, peak_mb=peak_mb, pids=self.started_in(folder) if folder else ())
        for at in reads:
            self.facts('--kind', WRITER, '--fresh', now=at)
        shutil.rmtree(self.m.root + f'{AGENTS}/{unit}')

    def started_in(self, folder):
        """An agent process started in `folder` and one tool process it started later in another folder: (pids)."""
        pids = []
        for where, tick in ((folder, 100), (os.path.join(self.tmp, 'elsewhere'), 200)):
            self.pid = getattr(self, 'pid', 70000) + 1
            pid = self.pid
            self.m.process(pid, where, 10)
            self.m.write(f'/proc/{pid}/stat', f'{pid} (a b) S ' + ' '.join(['0'] * 18) + f' {tick} 0\n')
            pids.append(pid)
        return pids

    def worktree(self, main, name):
        """A git worktree of the checkout `main` (its .git a file that links to main's .git/worktrees/<name>)."""
        gitdir, folder = os.path.join(main, '.git', 'worktrees', name), os.path.join(self.tmp, 'wt', name)
        os.makedirs(gitdir)
        os.makedirs(folder)
        with open(os.path.join(gitdir, 'commondir'), 'w') as f:
            f.write('../..\n')
        with open(os.path.join(folder, '.git'), 'w') as f:
            f.write(f'gitdir: {gitdir}\n')
        return folder

    def test_each_project_learns_its_own_agent_cost_and_any_other_uses_the_machine_wide_one(self):
        # 12-22: agents of one project ran type checks in their own scopes (3.4-3.7 GB, three at once) and every
        # agent on the machine, of any project, was charged that growth (#882)
        big, small, few = (os.path.join(self.tmp, n) for n in ('big', 'small', 'few'))
        os.makedirs(os.path.join(small, '.git'))
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 1500, folder=big)
            self.finish(100 + i, 300, folder=self.worktree(small, f'w{i}'))     # every worktree is its checkout
        for i in range(RUNS_TO_LOWER + 2):
            self.finish(200 + i, 2500, folder=os.path.join(self.tmp, 'huge'))
        for i in range(3):
            self.finish(300 + i, 100, folder=few)
        keys = {run.get('project') for run in self.file()['runs'][WRITER]}
        self.assertEqual(len(keys), 4)
        self.assertTrue(all(hf.PROJECT_RE.match(k) for k in keys), 'a key, never a path')
        machine = learned_mb([1504] * 10 + [320] * 10 + [2528] * 12 + [128] * 3, WRITER)
        own_big, own_small = learned_mb([1504] * 10, WRITER), learned_mb([320] * 10, WRITER)
        self.assertLess(own_small, own_big)
        self.assertLess(own_big, machine)
        usual, kept = cr.usual_mb(RULE, WRITER), RULE['growthRoom']['keptGrowths']
        for i, folder in enumerate((big, small, small, small)):
            self.m.agent(None, 250, unit=self.unit(400 + i), pids=self.started_in(folder))
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['memory']['costMb'], machine, 'a caller of no project: the machine-wide cost')
        self.assertEqual(d['memory']['owedMb'], 4 * (usual - 250) + (own_big - usual) + (own_small - usual),
                         'each live agent owes growth to its own project cost: the largest two shares')
        # a project with too few runs, an agent whose project cannot be read: the machine-wide cost, never lower
        self.m.agent(None, 250, unit=self.unit(410), pids=self.started_in(few))
        self.m.agent(None, 250, unit=self.unit(411))
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['memory']['owedMb'], 6 * (usual - 250) + kept * (machine - usual))
        # a run kept by a kit before projects (v3, no project) counts machine-wide only
        data = self.file()
        for run in data['runs'][WRITER]:
            run.pop('project', None)
        with open(self.state(), 'w') as f:
            json.dump(data, f)
        d = self.facts('--kind', WRITER, '--fresh', now=LATER)[1]
        self.assertEqual(d['memory']['owedMb'], 6 * (usual - 250) + kept * (machine - usual))

    def test_untagged_agents_learn_their_own_cost_apart_from_the_tagged_writers(self):
        """#1816: two orchestrator threads (untagged scopes) of a project whose writers run builds were charged that
        project's writer cost while they used ~250 MB, and held both kept growths (5376 MB). Untagged agents learn
        their own runs, in a file of their own; once their project has 10, they owe what those give. The tagged
        writers' cost never moves for them, and until then they owe the writer cost as before."""
        fork = os.path.join(self.tmp, 'fork')
        untagged = 't3code-claude-{:08x}.scope'.format
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 2500, folder=fork)                       # tagged writers that run builds
        writer, usual = learned_mb([2528] * 10, WRITER), cr.usual_mb(RULE, WRITER)

        def owed_of_two():
            units = [untagged(900 + n) for n in range(2)]
            for u in units:
                self.m.agent(None, 250, unit=u, pids=self.started_in(fork))
            d = self.facts('--kind', WRITER, '--fresh')[1]
            for u in units:
                shutil.rmtree(self.m.root + f'{AGENTS}/{u}')
            return d['memory']['owedMb']
        self.assertEqual(owed_of_two(), 2 * (usual - 250) + 2 * (writer - usual), 'too few runs: as before')
        for i in range(RUNS_TO_LOWER):
            self.finish(100 + i, 250, folder=fork, unit=untagged(100 + i))
        self.assertEqual(owed_of_two(), 2 * (usual - 250), 'they owe their own use: no kept growth for them')
        self.assertEqual(self.runs()[WRITER], [2528] * 10, 'never in the tagged writers\' runs')
        with open(os.path.join(os.path.dirname(self.state()), 'agent-runs-untagged.json')) as f:
            self.assertEqual([r['mb'] for r in json.load(f)['runs'][WRITER]], [256] * 10)   # the 10th: ended above

    def test_a_kit_before_v4_beside_this_one_never_drops_projects_and_the_learned_costs_carry_over(self):
        # 12-23: after an update, heavy jobs started before it and a test of an old version ran `heavy facts` of a
        # kit before projects, which wrote every run back without its project: per-project costs never lasted (#2641)
        small, legacy = os.path.join(self.tmp, 'small'), os.path.join(os.path.dirname(self.state()), LEGACY_RUNS_FILE)
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 300, folder=small)
        for i in range(RUNS_TO_LOWER):
            self.finish(100 + i, 2000, folder=os.path.join(self.tmp, 'big'))
        own = learned_mb([320] * 10, WRITER)
        self.facts('--kind', WRITER, '--fresh', now=LATER)        # the last scope's end is read: 20 runs
        mine = self.file()
        # an existing v3 file, as the kit before this one left it: its learned costs carry over, it is never changed
        os.replace(self.state(), legacy)
        with open(legacy) as f:
            kept = f.read()
        unit = self.unit(500)
        self.m.agent(None, 250, unit=unit, pids=self.started_in(small))
        self.m.write('/proc/self/cgroup', f'0::{AGENTS[len("/sys/fs/cgroup"):]}/{unit}\n')    # asked from inside it
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[1]['memory']['costMb'], own)
        self.assertEqual(self.file()['runs'], mine['runs'], 'the v4 file starts with the v3 runs, projects kept')
        with open(legacy) as f:
            self.assertEqual(f.read(), kept)
        # the old kit writes its file again, without projects, beside this one (and again later): nothing is lost
        old = json.loads(kept)
        for run in old['runs'][WRITER]:
            run.pop('project')
        with open(legacy, 'w') as f:
            json.dump(dict(old, runs={WRITER: old['runs'][WRITER][:3]}), f)
        self.finish(600, 300, folder=small)
        self.assertEqual(self.facts('--kind', WRITER, '--fresh', now=LATER)[1]['memory']['costMb'], own)
        self.assertEqual(len(self.file()['runs'][WRITER]), 2 * RUNS_TO_LOWER + 1)
        self.assertTrue(all(hf.PROJECT_RE.match(r.get('project', '')) for r in self.file()['runs'][WRITER]))
        # keys a later kit adds are kept as they are; only plain short ones, so a broken file cannot grow through them
        data = self.file()
        later = {'later': 'x', 'n': 2, 'gone': None, 'long': 'y' * 65, 'list': [1], 'x' * 33: 1}
        data['runs'][WRITER][0].update(later)
        data['live'][f'{AGENTS}/{unit}'].update(later)
        with open(self.state(), 'w') as f:
            json.dump(data, f)
        self.finish(601, 300, folder=small, reads=(LATER,))
        data = self.file()
        for entry in (data['runs'][WRITER][0], data['live'][f'{AGENTS}/{unit}']):
            self.assertEqual({k: entry.get(k, '-') for k in later}, {'later': 'x', 'n': 2, 'gone': None, 'long': '-',
                                                                      'list': '-', 'x' * 33: '-'}, entry)
        self.assertEqual(data['runs'][WRITER][0]['mb'], 320, 'a known key is never taken from the extras')
        self.assertEqual(data['v'], 4)

    def test_a_new_agent_costs_its_callers_project_cost(self):
        small = os.path.join(self.tmp, 'small')
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 300, folder=small)
        for i in range(RUNS_TO_LOWER):
            self.finish(100 + i, 2000, folder=os.path.join(self.tmp, 'big'))
        own, machine = learned_mb([320] * 10, WRITER), learned_mb([320] * 10 + [2016] * 10, WRITER)
        self.assertLess(own, machine)
        unit = self.unit(500)
        self.m.agent(None, 250, unit=unit, pids=self.started_in(small))
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[1]['memory']['costMb'], machine)
        self.m.write('/proc/self/cgroup', f'0::{AGENTS[len("/sys/fs/cgroup"):]}/{unit}\n')    # asked from inside it
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[1]['memory']['costMb'], own)
        self.assertEqual(self.facts('--kind', WRITER, '--mb', str(own + 100), '--fresh')[1]['memory']['costMb'],
                         own + 100, 'an asked size is still a floor')

    @staticmethod
    def live(mb, kind=WRITER, first=NOW_S, last=NOW_S, peak=NOW_S):
        return {'kind': kind, 'mb': mb, 'first': first, 'last': last, 'peak': peak}

    def test_a_fresh_machine_costs_the_start_value_until_enough_runs_ended(self):
        self.m.agent('live', 250)
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual((d['memory']['costMb'], d['memory']['owedMb']), (self.cost(WRITER), self.cost(WRITER) - 250),
                         'no runs yet: the start cost')
        for i in range(RUNS_TO_LOWER - 1):
            self.finish(i, 300)
        self.finish(98, 300, reads=(NOW,))             # read once (a failed start): it never lowers a cost
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(self.runs(), {WRITER: [320] * (RUNS_TO_LOWER - 1)})
        self.assertEqual(d['memory']['owedMb'], self.cost(WRITER) - 250, 'few runs only raise a cost')
        self.finish(99, 300)
        d = self.facts('--kind', WRITER, '--fresh')[1]
        learned = learned_mb([320] * RUNS_TO_LOWER, WRITER)
        self.assertLess(learned, self.cost(WRITER))
        self.assertEqual((d['memory']['costMb'], d['memory']['owedMb']), (learned, learned - 250),
                         'ten ended scopes: a new writer and a live one cost their learned value')
        self.assertEqual(self.runs(), {WRITER: [320] * RUNS_TO_LOWER}, 'a peak is kept rounded up to 32 MB')

    def test_terminals_the_preview_browser_and_untagged_scopes_are_never_runs(self):
        # The state lens's repro: 12 terminals that each used 12 MB and closed lowered the writer to the floor.
        names = ['t3code-terminal-%08x.scope', 't3code-preview-browser-%08x.scope', 't3code-claude-%08x.scope',
                 't3code-codex-%08x.scope']
        for i in range(12):
            unit = names[i % len(names)] % i
            self.m.agent(None, 12, unit=unit)
            self.facts('--kind', WRITER, '--fresh')
            shutil.rmtree(self.m.root + f'{AGENTS}/{unit}')
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(self.runs(), {}, 'no run of a scope the gate does not learn from')
        self.assertEqual(d['memory']['costMb'], self.cost(WRITER))
        self.m.agent(None, 12, unit='t3code-terminal-0000abcd.scope')
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['memory']['owedMb'], self.cost(WRITER) - 12, 'a live terminal still owes as a writer')
        # An installed kit without agent-units.json learns nothing and says so, once a reading
        real_load = cr.load

        def load(name, *more):
            if name == 'agent-units.json':
                raise FileNotFoundError(name)
            return real_load(name, *more)
        with mock.patch.object(hf, '_AGENT_UNITS', []), mock.patch.object(cr, 'load', load):
            self.finish(77, 300)
            d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(self.runs(), {})
        self.assertEqual(sum('agent-units.json cannot be read' in n for n in d['notes']), 1, d['notes'])

    def test_light_runs_are_learned_apart_and_never_lower_the_writer(self):
        # The code lens's repro B: one 1500 MB writer, then 20 light runs, gave a writer cost of 384.
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 1500)
        writer = learned_mb([1504] * RUNS_TO_LOWER, WRITER)
        self.assertGreater(writer, self.cost(WRITER))
        for i in range(PEAK_RUNS):
            self.finish(100 + i, 100, tag='light')
        light = learned_mb([128] * PEAK_RUNS, self.LIGHT)
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['memory']['costMb'], writer, 'light runs are no evidence of what a writer needs')
        self.assertEqual(self.runs(), {WRITER: [1504] * RUNS_TO_LOWER, self.LIGHT: [128] * PEAK_RUNS})
        d = self.facts('--kind', self.LIGHT, '--fresh')[1]
        self.assertEqual(d['memory']['costMb'], light)
        # Running agents owe their own kind's learned cost (round 2's major: a live light agent owed a writer's)
        self.m.agent(None, 50, unit=self.unit(200, 'light'))
        self.m.agent(None, 60, unit=self.unit(201))
        d = self.facts('--kind', self.LIGHT, '--fresh')[1]
        self.assertEqual(d['memory']['owedMb'], (light - 50) + (writer - 60))
        # ...and a live light piece never changes what a light ask costs: its learned cost, below the start cost
        self.assertLess(light, self.cost(self.LIGHT))
        self.assertEqual(d['memory']['costMb'], light)

    def test_pending_starts_each_cost_their_own_kinds_price_and_mb_alone_stays_a_floor(self):
        # #2523: T3 passed its pending starts as one --mb, which is the asked piece's floor: max(1664, sum), so three
        # pending writers cost one. With --pending each enters the rule as an unmeasured piece (demandMb None) at its
        # own kind's learned price, so owedMb, group_live, ceiling and floor all see them while costMb stays the ask's.
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 1500)
        writer, light, job = learned_mb([1504] * RUNS_TO_LOWER, WRITER), self.cost(self.LIGHT), \
            self.cost(RULE['unknownKinds']['job'])
        calm = LATER + datetime.timedelta(seconds=65)
        alone = self.facts('--kind', WRITER, '--fresh', now=calm)[1]
        self.assertEqual((alone['memory']['costMb'], alone['accepts']), (writer, ['pending']))
        self.assertNotIn('pendingMb', alone['memory'])
        code, d = self.facts('--kind', WRITER, '--pending', f'{WRITER}=3,{self.LIGHT}=1', now=calm)
        self.assertEqual(code, 0, d)
        self.assertEqual((d['memory']['costMb'], d['memory']['pendingMb']), (writer, 3 * writer + light))
        self.assertGreater(d['memory']['owedMb'], alone['memory']['owedMb'], 'pending starts owe memory as pieces')
        self.assertEqual(d['memory']['freeMb'], alone['memory']['freeMb'] - (d['memory']['owedMb'] - alone['memory']['owedMb']))
        # --mb with it is the asked piece's own floor; a kind the rule does not know is a job of its unknown kind
        d = self.facts('--kind', WRITER, '--mb', str(writer + 100), '--pending', f'{WRITER}=1,someday=2', now=calm)[1]
        self.assertEqual(d['memory']['costMb'], writer + 100)
        self.assertEqual(d['memory']['pendingMb'], writer + 2 * job)
        self.assertEqual(d['memory']['owedMb'] - alone['memory']['owedMb'], writer + 2 * job)
        # an old T3's form is read as before: one sum, a floor of the piece's cost (an ask below it costs the learned)
        for mb, cost in ((4 * writer, 4 * writer), (100, writer)):
            self.assertEqual(self.facts('--kind', WRITER, '--mb', str(mb), now=calm)[1]['memory']['costMb'], cost)
        # many pending jobs owe far past available memory: busy (never dropped as a unit slip)
        many = ','.join(f'job-k{i}=999' for i in range(hf.PENDING_KINDS))
        code, d = self.facts('--kind', WRITER, '--pending', many, now=calm)
        self.assertEqual((code, d['memory']['costMb']), (hf.EXIT_BUSY, writer))
        self.assertLess(d['memory']['freeMb'], 0)
        # a heavy job of a kind that adds a declared size still keeps its own cost while pending agents owe beside it
        d = self.facts('--kind', 'job-server', '--mb', '1000', '--pending', f'{WRITER}=1', now=calm)[1]
        self.assertEqual(d['memory']['costMb'], self.cost('job-server') + 1000)
        self.assertEqual(d['memory']['pendingMb'], writer)
        self.assertEqual(d['memory']['owedMb'] - alone['memory']['owedMb'], writer)

    def test_pending_starts_count_as_unread_pieces_for_ceiling_floor_and_agent_growth(self):
        # #2523 point 5: --pending starts count as unmeasured pieces (demandMb None), so group_live,
        # ceilings, floors and agentGrowth all see them, not only MB.
        ceiling = RULE['ceilings']['agent']
        self.m.write('/proc/meminfo', self.m.meminfo(65536, 50000))
        for i in range(ceiling - 2):
            self.m.agent(f'a{i}', 100)
        # 22 live + 1 pending = 23 < 24 ceiling: fits.
        code, d = self.facts('--kind', WRITER, '--pending', f'{WRITER}=1', '--fresh')
        self.assertEqual(code, 0, d)
        # 22 live + 2 pending = 24 >= 24 ceiling: refused by ceiling (not budget!).
        code, d = self.facts('--kind', WRITER, '--pending', f'{WRITER}=2')
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn('ceiling', d['reason'])
        # Floor: 0 live + 2 pending fills the agent floor (2), so elevated refuses the 3rd.
        for i in range(ceiling - 2):
            shutil.rmtree(self.m.root + f'{AGENTS}/t3code-a{i}-0a1b2c3d.scope')
        self.m.write('/proc/pressure/memory', psi(some=12.0))
        self.facts('--kind', WRITER, '--fresh', now=NOW)
        elevated_at = NOW + datetime.timedelta(seconds=30)
        code, d = self.facts('--kind', WRITER, '--fresh', now=elevated_at)
        self.assertEqual(code, 0, f'floor admits with 0 live: {d}')
        code, d = self.facts('--kind', WRITER, '--pending', f'{WRITER}=2', now=elevated_at)
        self.assertEqual(code, hf.EXIT_BUSY, f'2 pending fill the floor: {d}')
        self.assertIn('elevated', d['reason'])
        # Under agentGrowth (mode real), pending starts owe their full cost outside the pool.
        self.m.write('/proc/pressure/memory', CALM)
        calm_at = elevated_at + datetime.timedelta(seconds=120)
        self.facts('--kind', WRITER, '--fresh', now=elevated_at + datetime.timedelta(seconds=10))
        with mock.patch.object(hf, 'ROOT', self.m.root):
            readings = hf.read_machine(RULE, {'slice': 'heavy.slice', 'queueDir': os.path.join(self.m.queue, 'heavy.slice'),
                                              'reserveDir': self.m.reserve, 'learned': lambda _n: {},
                                              'holds': (), 'reserveDirs': (), 'user': hf.user_name(), 'key': 'k'},
                                       None, calm_at)
        _, real_d = hf.answer(RULE, readings, kind=WRITER, pending=((WRITER, 3),),
                              mode='real', points=[{'agents': 1, 'mb': 0}])
        self.assertEqual(real_d['memory']['owedMb'], 3 * self.cost(WRITER))
        self.assertEqual(real_d['memory']['costMb'], self.cost(WRITER))

    def test_a_new_agent_owes_outside_the_shared_amount_until_its_scope_is_ten_minutes_old(self):
        self.shadow_machine()
        born = lambda i, at_s: os.utime(self.m.root + AGENTS + '/' + self.unit(i), (at_s, at_s))
        for i in range(2):
            born(i, NOW_S)
        # The age is the scope's: a reader with no memory (another cache each time, a restarted T3) says the same. The
        # job owes 368, each new agent 3072 - 200.
        for age in (0, 6, 180, 599):
            self.assertEqual(self.ask_mode('real', after_s=age)[1], 368 + 2 * 2872, f'age {age}')
        self.assertEqual(self.ask_mode('real', after_s=606)[1], 368 + 900)
        # both settled in one moment: they share the amount (900 x 3 / 2), the one after them owes on its own
        self.m.agent(None, 200, unit=self.unit(2))
        born(2, NOW_S + 606)
        self.assertEqual(self.ask_mode('real', after_s=612)[1], 368 + 1350 + 2872)
        self.assertEqual(self.ask_mode('reserve', after_s=618)[1], 368 + 2 * 2872 + 2872)

    def test_read_only_gate_matches_t3_for_agent_light(self):
        # #2523 point 6: agent-light uses the same read-only gate as T3's readOnlyGate.
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 10000, swap_total=4096, swap_free=2048))
        for i in range(RULE['floors']['agent']):
            self.m.agent(f'a{i}', 200)
        self.m.write('/proc/pressure/memory', psi(some=12.0))
        self.facts('--kind', WRITER, '--fresh', now=NOW)
        t2 = NOW + datetime.timedelta(seconds=30)
        # Elevated with swap >= 1024 and available >= 1024 and budget fitting: writer refused, light free.
        code_w, dw = self.facts('--kind', WRITER, '--fresh', now=t2)
        self.assertEqual(code_w, hf.EXIT_BUSY, dw)
        self.assertEqual(dw['level'], 'elevated')
        code_l, dl = self.facts('--kind', self.LIGHT, now=t2)
        self.assertEqual(code_l, 0, dl)
        self.assertTrue(dl['free'])
        # Elevated with swap < 1024: light stays refused for elevated.
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 10000, swap_total=4096, swap_free=512))
        code_ns, dns = self.facts('--kind', self.LIGHT, '--fresh', now=t2 + datetime.timedelta(seconds=1))
        self.assertEqual(code_ns, hf.EXIT_BUSY, dns)
        self.assertIn('elevated', dns['reason'])
        # Elevated with enough swap but budget tight: light refused for budget (not elevated).
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 2000, swap_total=4096, swap_free=2048))
        code_b, db = self.facts('--kind', self.LIGHT, '--fresh', now=t2 + datetime.timedelta(seconds=2))
        self.assertEqual(code_b, hf.EXIT_BUSY, db)
        self.assertIn('budget', db['reason'])
        # Severe: light stays refused for severe even with free swap and budget.
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 10000, swap_total=4096, swap_free=2048))
        self.m.write('/proc/pressure/memory', psi(some=15.0, full=15.0))
        code_s, ds = self.facts('--kind', self.LIGHT, '--fresh', now=t2 + datetime.timedelta(seconds=3))
        self.assertEqual(code_s, hf.EXIT_BUSY, ds)
        self.assertIn('severe', ds['reason'])

    def test_cost_learned_flag_distinguishes_cold_start_from_learned_costs(self):
        # #2523 point 7: output memory.costLearned so T3 does not let cold start prices replace learned costs.
        cold = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertIs(cold['memory'].get('costLearned'), False)
        # 1 run is not enough to learn.
        self.finish(0, 1500)
        one = self.facts('--kind', WRITER, '--fresh', now=LATER + datetime.timedelta(seconds=1))[1]
        self.assertIs(one['memory'].get('costLearned'), False)
        # 2 big runs raise above startMb: learned!
        self.finish(1, 1500)
        raised = self.facts('--kind', WRITER, '--fresh', now=LATER + datetime.timedelta(seconds=2))[1]
        self.assertIs(raised['memory'].get('costLearned'), True)
        self.assertGreater(raised['memory']['costMb'], self.cost(WRITER))
        # Light kind: 9 small runs (below RUNS_TO_LOWER) stay at startMb and not learned; 10th learns and lowers.
        for i in range(RUNS_TO_LOWER - 1):
            self.finish(10 + i, 150, tag='light')
        nine = self.facts('--kind', self.LIGHT, '--fresh', now=LATER + datetime.timedelta(seconds=3))[1]
        self.assertIs(nine['memory'].get('costLearned'), False)
        self.finish(10 + RUNS_TO_LOWER - 1, 150, tag='light')
        ten = self.facts('--kind', self.LIGHT, '--fresh', now=LATER + datetime.timedelta(seconds=4))[1]
        self.assertIs(ten['memory'].get('costLearned'), True)
        self.assertLess(ten['memory']['costMb'], self.cost(self.LIGHT))
        # Learned cost that happens to equal startMb (224 MB step * 1.15 -> 384 MB) still reports costLearned: True.
        for i in range(RUNS_TO_LOWER):
            self.finish(30 + i, 200, tag='light')
        at_start = self.facts('--kind', self.LIGHT, '--fresh', now=LATER + datetime.timedelta(seconds=5))[1]
        self.assertEqual(at_start['memory']['costMb'], self.cost(self.LIGHT))
        self.assertIs(at_start['memory'].get('costLearned'), True)
        # Older cache without 'learned' key (kit upgraded mid-cache): handles both startMb and moved cost.
        with mock.patch.object(hf, 'ROOT', self.m.root):
            readings = hf.read_machine(RULE, {'slice': 'heavy.slice', 'queueDir': os.path.join(self.m.queue, 'heavy.slice'),
                                              'reserveDir': self.m.reserve, 'learned': lambda _n: {},
                                              'holds': (), 'reserveDirs': (), 'user': hf.user_name(), 'key': 'k'},
                                       None, LATER)
        readings['learned'] = {WRITER: {'mb': self.cost(WRITER)}, self.LIGHT: {'mb': 256}}
        self.assertIs(hf.answer(RULE, readings, kind=WRITER)[1]['memory']['costLearned'], False)
        self.assertIs(hf.answer(RULE, readings, kind=self.LIGHT)[1]['memory']['costLearned'], True)

    def test_memory_peak_is_never_learned_only_anon_shmem_and_swap(self):
        # memory.peak counts page cache: an agent that used 300 MB but read 1.5 GB of files is a 320 MB run, and a
        # scope whose memory.stat cannot be read (only its peak can) teaches nothing.
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 200)
        unit, blind = self.unit(50), self.unit(51)
        self.m.agent(None, 300, unit=unit, peak_mb=1500)
        self.m.agent(None, 300, unit=blind, peak_mb=1500)
        os.unlink(self.m.root + f'{AGENTS}/{blind}/memory.stat')
        for at in (NOW, LATER):
            self.facts('--kind', WRITER, '--fresh', now=at)
        self.assertEqual(self.file().get('live'), {f'{AGENTS}/{unit}': self.live(320, last=LATER_S)})
        for u in (unit, blind):
            shutil.rmtree(self.m.root + f'{AGENTS}/{u}')
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(self.runs(), {WRITER: [224] * RUNS_TO_LOWER + [320]})
        self.assertEqual(d['memory']['costMb'], learned_mb([224] * RUNS_TO_LOWER + [320], WRITER))

    def test_a_scope_keeps_its_highest_demand_and_the_second_big_run_raises_the_cost(self):
        for i in range(RUNS_TO_LOWER):
            self.finish(i, 200)
        for n, cost in ((1, 384), (2, 1792)):                   # 384: half the start cost; 1504 x 1.15, up to 128
            unit = self.unit(50 + n)
            for demand in (300, 1500, 400):                     # it fell again: its peak stays
                self.m.agent(None, demand, unit=unit)
                self.facts('--kind', WRITER, '--fresh')
            # Read only at NOW (under 30 s): still a run, as it used more than its kind's cost
            self.assertEqual(self.file().get('live'), {f'{AGENTS}/{unit}': self.live(1504)})
            shutil.rmtree(self.m.root + f'{AGENTS}/{unit}')
            d = self.facts('--kind', WRITER, '--fresh')[1]
            self.assertEqual(self.runs(), {WRITER: [224] * RUNS_TO_LOWER + [1504] * n})
            self.assertEqual(d['memory']['costMb'], cost)

    def test_a_run_keeps_how_long_it_took_to_reach_its_peak(self):
        # #1816 item 6: tuning agentSettledSeconds needs how long agents take to reach their peak. A run keeps the
        # seconds from its first reading to the one that saw its peak (peakS); an entry from a kit before it, whose
        # peak never rose again, keeps none (unknown, never a guess), and runs without it still teach the cost.
        unit = self.unit(1)
        for demand, at in ((100, NOW), (300, LATER), (250, NOW + datetime.timedelta(seconds=90))):
            self.m.agent(None, demand, unit=unit)
            self.facts('--kind', WRITER, '--fresh', now=at)
        shutil.rmtree(self.m.root + f'{AGENTS}/{unit}')
        self.facts('--kind', WRITER, '--fresh', now=NOW + datetime.timedelta(seconds=120))
        self.assertEqual(self.file()['runs'][WRITER], [{'mb': 320, 'atMs': (NOW_S + 120) * 1000, 'peakS': 30, 'ranS': 120}])
        old = self.unit(2)
        self.m.agent(None, 200, unit=old)
        data = self.file()
        data['live'] = {f'{AGENTS}/{old}': {'kind': WRITER, 'mb': 224, 'first': NOW_S, 'last': LATER_S}}
        data['runs'][WRITER] += timed([200] * (RUNS_TO_LOWER - 1))
        with open(self.state(), 'w') as f:
            json.dump(data, f)
        self.facts('--kind', WRITER, '--fresh', now=LATER)
        shutil.rmtree(self.m.root + f'{AGENTS}/{old}')
        d = self.facts('--kind', WRITER, '--fresh', now=LATER)[1]
        self.assertEqual(self.file()['runs'][WRITER][-1], {'mb': 224, 'atMs': LATER_S * 1000, 'ranS': 30})
        self.assertEqual(d['memory']['costMb'], learned_mb([320] + [200] * (RUNS_TO_LOWER - 1) + [224], WRITER))

    def test_the_first_job_records_both_answers_and_later_facts_sample_the_queue(self):
        state = os.path.dirname(self.state())
        _, d = self.facts('--kind', 'test', '--fresh')
        self.assertFalse(os.path.exists(state))
        self.assertIs(hf.record_decision(state, 'test', d), False)
        self.assertEqual(os.stat(state).st_mode & 0o777, 0o700)
        _, again = self.facts('--kind', 'test', '--fresh')
        hf.record_decision(state, 'test', again)
        with open(os.path.join(state, 'growth-decisions.jsonl')) as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual(
            [(r['on'], r['admit'], r['otherAdmit'], r['owedMb'], r['otherOwedMb']) for r in rows],
            [(False, True, True, 0, 0)] * 2,
        )
        self.assertEqual(read_json(os.path.join(state, 'agent-growth.jsonl'))['waiting'], 0)
        with mock.patch.object(hf.hist, 'KEEP_OTHER', (14, 500, 1 << 20)):         # full pieces: every row stays
            for _ in range(20):
                hf.record_decision(state, 'test', again)
        path = os.path.join(state, 'growth-decisions.jsonl')
        self.assertGreater(len(hf.hist.dated(path)), 2)
        self.assertEqual(sum(1 for _ in hf.hist.rows(path)), 22)

    def test_growth_blocks_switch_on_the_same_reading_with_a_live_job(self):
        for i in range(2):
            self.m.agent(None, 200, unit=self.unit(i))
        self.m.job('test', 768, demand_mb=400)
        self.m.job('test', 1600, state='waiting')
        self.m.write('/proc/meminfo', self.m.meminfo(15720, 9128))
        state = os.path.dirname(self.state())
        os.makedirs(state, exist_ok=True)
        with open(self.state(), 'w') as f:
            json.dump({'v': 3, 'runs': {WRITER: timed([3000] * 2)}, 'live': {}}, f)
        for value in (None, True, 1, 'true', [], False, True, None):
            cap = {} if value is None else {'growthBlocks': value}
            self.machine_file({'version': 1, 'heavy': {'capacity': cap}})
            code, d = self.facts('--kind', 'test', '--mb', '1600')
            on = value is True
            self.assertEqual((code, d['memory']['owedMb']), (0, 5856) if on else (75, 6112), d)
            self.assertEqual(d['growth'], {'on': on, 'otherAdmit': not on, 'otherOwedMb': 6112 if on else 5856})
            self.assertEqual(hf.record_decision(state, 'test', d), on)
        with open(os.path.join(state, 'growth-decisions.jsonl')) as f:
            checks = [json.loads(line) for line in f]
        self.assertEqual(len(checks), 8)
        self.assertEqual([(c['admit'], c['otherAdmit']) for c in checks[-2:]], [(True, False), (False, True)])

    @staticmethod
    def growth_log(hours, step=lambda i: 0, line=None, end_s=NOW_S):
        """Recorder lines every 60 s up to end_s: two agents that use 400 MB, and step(i) more in line i."""
        n = hours * 60
        return [dict({'atS': end_s - (n - i) * 60, 'agents': 2, 'tagged': 1, 'untagged': 1, 'growMb': [],
                      'otherGrowMb': [], 'agentsMb': 400, 'usedMb': 400 + step(i)}, **(line or {})) for i in range(n + 1)]

    def test_what_all_agents_grow_together_is_measured_from_a_day_of_the_recorders_lines(self):
        # Every 100 minutes they use 900 MB more for a minute: 10 % of the 10-minute windows see it. Once in the day
        # they use 5000 more: under 1 % of the windows, so the p99 leaves it out.
        def step(i):
            return 5000 if i == 1400 else 900 if i % 100 == 50 else 0

        def counts(rows, *of):                  # of: (from line, agents); a count's own size of growth: 100 x agents
            for start, n in of:
                for i, row in enumerate(rows):
                    if i >= start:
                        row.update(agents=n, usedMb=400 + (100 * n if i % 100 == 50 else 0))
            return rows
        day = self.growth_log(25, step)
        old = [{k: v for k, v in row.items() if k != 'usedMb'} for row in day]
        # A kit before usedMb: an agent 3500 above its usual use counts up to the largest charge (3072 - 384).
        for i, row in enumerate(old):
            if step(i) == 900:
                row.update(growMb=[3500], agentsMb=400 + 3500)
        cases = (
            ('a day', day, [(2, 900)]),
            ('half a day', self.growth_log(12, step), None),
            ('nothing', [], None),
            ('two halves with a night between them',
             self.growth_log(13, step, end_s=NOW_S - 86400) + self.growth_log(13, step), [(2, 900)]),
            ('older than a week', self.growth_log(25, step, end_s=NOW_S - 8 * 86400), None),
            ('a recorder that sees no agents (#2841)', self.growth_log(25, step, {'tagged': 0, 'untagged': 0}), None),
            ('agents that never grew', self.growth_log(25), None),
            ('lines too far apart', day[::3], None),
            ('lines of an older kit', old, [(2, 2688)]),
            ('broken values', [dict(row, usedMb='x') for row in day], None),
            ('each number of agents by itself; one hour of 9 is too little',
             counts(self.growth_log(25), (0, 4), (700, 7), (1440, 9)), [(4, 400), (7, 700)]),
            ('more agents that grew less keep the amount of fewer',
             counts(self.growth_log(25), (0, 7), (700, 4), (1000, 3)), [(3, 300), (4, 400), (7, 700)]),
            ('and the highest count with enough readings carries it',
             [dict(r, agents=8, usedMb=400) if i > 700 else r for i, r in enumerate(day)], [(8, 900)]),
        )
        for name, rows, want in cases:
            with self.subTest(name):
                got, starts, _seen = hf.growth_amounts(RULE, rows, NOW_S)
                self.assertEqual(got and [(p['agents'], p['mb']) for p in got], want)
                self.assertIsNone(starts, 'no line says how many agents started')

    def test_what_all_agents_grow_while_some_start_is_measured_from_the_same_lines(self):
        # 25 h of lines: calm agents grow 300, with one starting (hours 2 and 3) 900, with three (hours 6 to 8) 2000.
        def hour(i):
            return i // 60

        def began(i):
            return 1 if 2 <= hour(i) < 4 else 3 if 6 <= hour(i) < 9 else 0

        def step(i):
            return {0: 300, 1: 900, 3: 2000}[began(i)] if i % 20 == 15 else 0
        day = self.growth_log(25, step)
        told = [dict(row, starting=began(i)) for i, row in enumerate(day)]
        # The same starts from the runs still on file, for the lines of a kit before `starting`: one that ends a minute
        # after its start is new for that minute only, the others for 10 minutes, then the next ones start.
        at = [row['atS'] for row in day]
        runs = [(at[i], at[i] + 7200) for i in range(0, 25 * 60, 10) for _ in range(began(i))]
        runs += [(at[i], at[i] + 60) for i in range(360, 540, 10)]
        cases = (
            ('told by the lines', told, (), [(1, 2000), (3, 2000)]),
            ('from the runs of a kit before', day, runs, [(1, 2000), (3, 2000)]),
            ('the lines win over the runs', [dict(row, starting=0) for row in day], runs, None),
            ('no run known', day, (), None),
            ('one hour of starts is too little', [dict(r, starting=int(i < 60)) for i, r in enumerate(day)], (), None),
            ('broken counts', [dict(r, starting='3') for r in told], (), None),
            ('less than a day of lines', told[:720], (), None),
        )
        for name, rows, known, want in cases:
            with self.subTest(name):
                points, starts, _ = hf.growth_amounts(RULE, rows, NOW_S, known)
                if want is None:
                    self.assertIsNone(starts)
                    continue
                self.assertEqual(points, [{'agents': 2, 'mb': 2000}])
                self.assertEqual(starts, [{'agents': want[-1][0], 'mb': want[-1][1]}], 'the most that three were seen for')
        # Three starting hold more than one: 21 hours with one starting grow 900, then 2 hours with three grow 2000 once.
        rows = [dict(row, starting=1 if i < 1260 else 3 if i < 1380 else 0) for i, row in enumerate(
            self.growth_log(25, lambda i: 2000 if i == 1320 else 900 if i % 20 == 15 and i < 1260 else 0))]
        self.assertEqual(hf.growth_amounts(RULE, rows, NOW_S)[1], [{'agents': 1, 'mb': 900}, {'agents': 3, 'mb': 2000}])

    def test_growth_uses_dated_pieces_once_and_caches_the_result(self):
        path = os.path.join(self.tmp, hf.AGENT_GROWTH_FILE)
        rows = self.growth_log(25, lambda i: (900 if i < 500 else 100) if i % 100 == 50 else 0)
        # Force two rotations at known sample times. The oldest piece alone contains the larger rises.
        for i, row in enumerate(rows):
            hq.hist.append(path, row)
            if i in (499, 999):
                os.utime(path, (row['atS'], row['atS']))
                with mock.patch.dict(hq.hist.KEEP, {hf.AGENT_GROWTH_FILE: (30, 1, 1 << 20)}):
                    hq.hist.rotate(path, now=NOW_S)
        self.assertEqual(len(hq.hist.dated(path)), 2)
        with mock.patch.object(hf, 'writable_state_home', return_value=True):
            points, starts, seen = hf.agent_growth(hq, RULE, self.tmp, NOW_S)
            self.assertEqual((points, starts, seen), ([{'agents': 2, 'mb': 900}], None, 25 * 3600))
            for i in range(2):
                self.m.agent(str(i), 100)
            self.facts('--mb', '0')
            out = hf.answer(RULE, read_json(self.m.cache), need_mb=0, mode='real', points=points)[1]
            self.assertEqual(out['memory']['owedMb'], 900)
            with mock.patch.object(hq.hist, 'rows', side_effect=AssertionError('rescanned fresh history')):
                self.assertEqual(hf.agent_growth(hq, RULE, self.tmp, NOW_S + 1), (points, None, seen))
            self.assertEqual(hf.agent_growth(hq, RULE, self.tmp, NOW_S + 8 * 86400), (None, None, 0))

    def shadow_machine(self):
        """The reading of test_growth_blocks: today's rule owes 6112 (free 1444), with 900 MB for both agents 368 + 900
        (free 6288); a day of the recorder's lines that gives the 900."""
        for i in range(2):
            self.m.agent(None, 200, unit=self.unit(i))
        self.m.job('test', 768, demand_mb=400)
        self.m.write('/proc/meminfo', self.m.meminfo(15720, 9128))
        state = os.path.dirname(self.state())
        os.makedirs(state, exist_ok=True)
        with open(self.state(), 'w') as f:
            json.dump({'v': 3, 'runs': {WRITER: timed([3000] * 2)}, 'live': {}}, f)
        with open(os.path.join(state, 'agent-growth.jsonl'), 'w') as f:
            f.write('{"atS": 1, "usedMb":\n')                # half-written, by a recorder that was stopped
            f.writelines(json.dumps(r) + '\n' for r in self.growth_log(25, lambda i: 900 if i % 100 == 50 else 0))
        return state

    def ask_mode(self, mode, job=1, mb=1600, after_s=0, **extra):
        """One waiting job's start check (its heavy names it) in that mode: (exit code, owedMb, agentGrowth)."""
        self.machine_file({'version': 1, 'heavy': {'capacity': {} if mode is None else {'mode': mode, **extra}}})
        code, d = self.facts('--kind', 'test', '--mb', str(mb), now=NOW + datetime.timedelta(seconds=after_s),
                             env={hf.FOR_ENV: f'job:{job}-1'})
        return code, d['memory']['owedMb'], d['agentGrowth']

    def shadow_log(self, *keys):
        with open(os.path.join(os.path.dirname(self.state()), hf.SHADOW_FILE)) as f:
            return [tuple(json.loads(line)[k] for k in keys) for line in f]

    def test_the_capacity_mode_picks_the_answer(self):
        state = self.shadow_machine()
        log, kept = os.path.join(state, 'agent-growth.jsonl'), os.path.join(state, hf.AGENT_AMOUNT_FILE)
        os.rename(log, log + '.away')
        none = {'mb': None, 'byAgents': None, 'byStarting': None}
        self.assertEqual(self.ask_mode('real'), (75, 6112, dict(none, mode='real')), 'no log yet: today\'s rule')
        os.unlink(kept)
        os.rename(log + '.away', log)
        both = {'mb': 900, 'byAgents': [{'agents': 2, 'mb': 900}], 'byStarting': None, 'heldMb': 0, 'reserveAdmit': False,
                'reserveOwedMb': 6112, 'realAdmit': True, 'realOwedMb': 1268}
        for mode, want in ((None, (75, 6112, dict(none, mode='reserve'))),
                           ('shadow', (75, 6112, dict(both, mode='shadow'))),
                           ('real', (0, 1268, dict(both, mode='real'))),
                           ('Real', (75, 6112, dict(none, mode='reserve'))),
                           ('reserve', (75, 6112, dict(none, mode='reserve')))):
            with self.subTest(mode):
                self.assertEqual(self.ask_mode(mode), want)
        with open(kept, 'w') as f:
            f.write('{"v": 1, "atS":')                        # a broken kept amount is worked out again
        self.assertEqual(self.ask_mode('real')[:2], (0, 1268))
        self.assertEqual(self.shadow_log('mode', 'event', 'chargeMb', 'availableMb', 'marginMb', 'severeMb'),
                         [('shadow', 'start', 1600, 9128, 1572, 786)], 'one job, one start')
        os.unlink(kept)
        os.unlink(log)
        # With no usable history a deliberate zero must not fall back to per-agent growth. Keep the
        # running job's 368 MB and the 1572 MB margin. A typo or a return to reserve cannot opt in.
        code, owed, growth = self.ask_mode('real', job=2, mb=7200, zeroAgentGrowth=True)
        self.assertEqual((code, owed, growth['mb'], growth['byAgents']), (75, 368, 0, [{'agents': 1, 'mb': 0}]))
        self.assertEqual(self.ask_mode('real', job=2, mb=7100, zeroAgentGrowth=True)[:2], (0, 368))
        self.assertEqual(self.ask_mode('real', zeroAgentGrowth='true')[1], 6112)
        self.assertEqual(self.ask_mode('reserve', zeroAgentGrowth=True)[1], 6112)

    def test_mode_real_holds_what_starting_agents_were_measured_to_grow(self):
        # #2523: two agents that just started owe their whole debts (the 6112 of the reading, as in mode reserve) until
        # two starting ones were measured. Then all agents hold the 900 measured while two started, beside the job.
        state = self.shadow_machine()
        log, kept = os.path.join(state, 'agent-growth.jsonl'), os.path.join(state, hf.AGENT_AMOUNT_FILE)
        for i in range(2):
            os.utime(self.m.root + f'{AGENTS}/{self.unit(i)}', (NOW_S, NOW_S))
        whole = self.ask_mode('reserve')[1]
        self.assertEqual(self.ask_mode('real')[1], whole, 'not measured: the whole debts')
        os.unlink(log)                          # the recorder's line of these readings is no part of the day below
        with open(log, 'w') as f:
            f.writelines(json.dumps(dict(r, starting=2)) + '\n'
                         for r in self.growth_log(25, lambda i: 900 if i % 100 == 50 else 0))
        with open(kept) as f:                   # the amount a kit before `byStarting` kept is worked out again
            old = json.load(f)
        del old['byStarting']
        with open(kept, 'w') as f:
            json.dump(old, f)
        code, owed, growth = self.ask_mode('real')
        self.assertEqual((code, owed, growth['byStarting']), (0, 1268, [{'agents': 2, 'mb': 900}]))
        self.assertEqual(self.ask_mode('reserve')[1], whole)
        self.assertEqual(self.ask_mode('shadow')[2]['realOwedMb'], 1268)
        self.assertEqual(self.ask_mode('real', zeroAgentGrowth=True)[1], whole, 'zero is for settled agents only')
        # Memory really short: the same starting agents, and nothing starts.
        self.m.write('/proc/meminfo', self.m.meminfo(15720, 2900))
        self.assertEqual(self.ask_mode('real', after_s=60)[0], 75)

    def test_the_parts_of_what_is_held_back_add_up(self):
        # #3427: a start waited 14 minutes and nothing said for what. Five new agents where two were measured: the 900
        # in proportion (2250), not 900 and three whole costs; with the margin, the job and free that is all there is.
        state = self.shadow_machine()
        for i in range(5):
            self.m.agent(None, 200, unit=self.unit(i))
            os.utime(self.m.root + f'{AGENTS}/{self.unit(i)}', (NOW_S, NOW_S))
        with open(os.path.join(state, 'agent-growth.jsonl'), 'w') as f:
            f.writelines(json.dumps(dict(r, starting=2)) + '\n'
                         for r in self.growth_log(25, lambda i: 900 if i % 100 == 50 else 0))
        self.machine_file({'version': 1, 'heavy': {'capacity': {'mode': 'real'}}})
        memory = self.facts('--kind', 'test', '--mb', '1600')[1]['memory']
        self.assertEqual(memory['owedParts'], {
            'agentsMb': 2250, 'newAgents': 5, 'unreadAgentsMb': 0, 'jobsMb': 368,
            'jobs': [{'kind': 'job-test', 'mb': 368, 'useMb': 400}]})
        self.assertEqual(memory['availableMb'],
                         memory['marginMb'] + 2250 + 368 + memory['holdMb'] + memory['freeMb'])
        out = self.cli([T3CAP, '--long', '--kind', 'test', '1600'])[1]
        available, free = (int(re.search(rf' {k}=(-?\d+)MB', ' ' + out).group(1)) for k in ('available', 'free'))
        parts = re.search(r'\nheld back: margin (\d+)MB, agents (\d+)MB \(\d+ new\), jobs (\d+)MB \(job-test:368\), '
                          r'reservations (\d+)MB\n', out)
        self.assertIsNotNone(parts, out)
        self.assertEqual(available - free, sum(map(int, parts.groups())), out)

    def test_mode_real_charges_a_running_job_only_what_it_can_still_grow(self):
        """#2850: a build charged 4992 that uses 1000; its kind has 5 runs that peaked at 2000 MB by 300 s."""
        self.m.write('/proc/meminfo', self.m.meminfo(15720, 9128))
        state = os.path.dirname(self.state())
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, 'measured.jsonl'), 'w') as f:
            f.writelines(json.dumps({'v': 1, 'kind': 'build', 'end': 'exited', 'code': 0, 'needMb': 2000,
                                     'seconds': 300}) + '\n' for _ in range(5))

        def owed(mode, age_s):
            for name in os.listdir(os.path.join(self.m.queue, 'heavy.slice')):
                os.unlink(os.path.join(self.m.queue, 'heavy.slice', name))
            ticket = {'v': 1, 'kind': 'build', 'mb': 4992, 'pid': os.getpid(), 'seq': 1, 'state': 'admitted',
                      'scope': 'run-j1.scope', 'admittedAt': NOW.timestamp() - age_s}
            self.m.job('build', 4992, demand_mb=1000, raw=json.dumps(ticket), seq=1)
            if os.path.exists(self.m.cache):        # a new job: read again (heavy asks with --fresh)
                os.unlink(self.m.cache)
            return self.ask_mode(mode)[1]
        # at 100 s it can still reach 2000 x 1.15 (2304): 1304 more; past every run's peak, unknown: 20 minutes
        self.assertEqual([owed('real', 100), owed('real', 400), owed('real', 1200)], [1304, 3992, 0])
        self.assertEqual([owed(mode, 1200) for mode in (None, 'shadow', 'reserve')], [3992] * 3, 'only mode real')

    def test_shadow_counts_the_starts_it_would_have_made_against_the_free_memory(self):
        """Free 6288 by the new rule: three jobs of 1600 fit, the fourth does not until one of them is over."""
        state = self.shadow_machine()
        with open(os.path.join(state, 'measured.jsonl'), 'w') as f:        # its kind usually runs 300 s
            f.writelines(json.dumps({'kind': 'test', 'seconds': s}) + '\n' for s in (20, 300, 9000))

        def ask(job, **kw):
            code, _owed, growth = self.ask_mode('shadow', job, **kw)
            return code, growth['realAdmit'], growth['heldMb']
        self.assertEqual([ask(j) for j in (1, 2, 3, 4)],
                         [(75, True, 0), (75, True, 1600), (75, True, 3200), (75, False, 4800)])
        self.assertEqual(ask(1, after_s=10), (75, True, 3200), 'it asks again: still one start')
        self.assertEqual(ask(4, after_s=299), (75, False, 4800))
        starts = os.path.join(state, hf.SHADOW_STARTS_FILE)
        self.assertEqual(ask(4, after_s=301), (75, True, 0), 'the first three are over')
        self.assertEqual(ask(1, after_s=302), (75, True, 1600))
        self.assertEqual(ask(5, after_s=303), (75, True, 1600), 'a job whose time was over did not start again')
        self.m.write('/proc/meminfo', self.m.meminfo(15720, 13800))         # today's rule lets job 4 in too
        self.assertEqual(ask(4, after_s=304)[0], 0)
        self.assertEqual(ask(6, after_s=305)[2], 1600, 'job 4 is in the readings now, only job 5 is held')
        self.assertEqual(self.shadow_log('id', 'event', 'untilS'), [
            ('job:1-1', 'start', NOW_S + 300), ('job:2-1', 'start', NOW_S + 300), ('job:3-1', 'start', NOW_S + 300),
            ('job:4-1', None, NOW_S), ('job:4-1', 'start', NOW_S + 601), ('job:5-1', 'start', NOW_S + 603),
            ('job:4-1', 'started', NOW_S + 304)])
        self.m.write('/proc/meminfo', self.m.meminfo(15720, 9128))
        for name, text in (('missing', None), ('half-written', '{"v": 1, "jobs": {"job:5-1": {'),
                           ('another version', '{"v": 2}'),
                           ('one broken entry', '{"v": 1, "jobs": {"job:5-1": {"mb": -1}}}'),
                           ('from the future', json.dumps({'v': 1, 'jobs': {'job:5-1': {
                               'kind': 'job-test', 'mb': 1600, 'atS': LATER_S + 9**9, 'untilS': LATER_S + 9**9,
                               'state': 'held'}}}))):
            with self.subTest(name):
                os.unlink(starts)
                if text is not None:
                    with open(starts, 'w') as f:
                        f.write(text)
                self.assertEqual(ask(7, after_s=400), (75, True, 0))
        with open(starts + '.lock') as f:                                   # another check holds the list
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertNotIn('realAdmit', self.ask_mode('shadow', 8, after_s=401)[2])
        self.assertEqual(self.ask_mode('real', 9, after_s=402)[2]['heldMb'], 0, 'mode real holds nothing of it')

    def test_agents_above_their_usual_use_at_once_are_recorded_every_15_seconds(self):
        # #1816 item 6: agentsPerKeptGrowth needs how many agents are above their usual use at the same time, which
        # the runs' peaks cannot show. A reading writes one line every 15 s at most: the live agents, the tagged ones,
        # how far each tagged one is above its kind's usual use (largest first, none at or below it), and beside them
        # the agents slice's demand and MemAvailable, so a short dip shows
        usual = RULE['kinds'][WRITER]['usualMb']
        for i, demand in enumerate((usual + 500, usual - 100, usual + 40)):
            self.m.agent(None, demand, unit=self.unit(i))
        self.m.agent(None, usual + 200, unit='t3code-claude-0000000a.scope')     # untagged (an orchestrator): #1816
        box = MANAGER + '/app.slice/app-t3code.slice'                   # T3's whole agents slice: its demand
        self.m.write(box + '/memory.stat', f'anon {(3 * usual + 440) * MB}\nfile 999999999\nshmem 0\n')
        os.utime(self.m.root + f'{AGENTS}/{self.unit(2)}', (NOW_S, NOW_S))      # one of them just started
        path = os.path.join(os.path.dirname(self.state()), 'agent-growth.jsonl')
        for at in (NOW, NOW + datetime.timedelta(seconds=10), NOW + datetime.timedelta(seconds=16)):
            self.facts('--kind', WRITER, '--fresh', now=at)
            if at == NOW:                       # the line's own time: the fake clock, not the file system's
                os.utime(path, (NOW_S, NOW_S))
        with open(path) as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual([{k: x[k] for k in ('atS', 'agents', 'tagged', 'growMb', 'untagged', 'otherGrowMb')}
                          for x in lines],
                         [{'atS': NOW_S + d, 'agents': 4, 'tagged': 3, 'growMb': [500, 40], 'untagged': 1,
                           'otherGrowMb': [200]} for d in (0, 16)])
        self.assertEqual([x['starting'] for x in lines], [1, 1])
        for x in lines:
            self.assertEqual((x['level'], x['waiting']), ('ok', 0))
            self.assertEqual(x['agentsMb'], 3 * usual + 440)
            # #2850: each counted up to its charge, the start cost here: usual + 500 is above it
            self.assertEqual(x['usedMb'], self.cost(WRITER) + 3 * usual + 140)
            self.assertIsInstance(x['availableMb'], int)

    def test_overshoot_shows_only_the_largest_processes_in_each_over_budget_agent(self):
        cost = self.cost(WRITER)
        self.m.agent(None, cost, pids=(10,), unit=self.unit(1))
        self.m.agent(None, cost + 100, pids=(20, 21, 22, 23, 24), unit=self.unit(2))
        self.m.agent(None, cost + 200, pids=(30,), unit='t3code-codex-00000003.scope')
        other = AGENTS.replace(MANAGER, OTHER) + '/' + self.unit(4)
        self.m.write(other + '/memory.stat', f'anon {(cost + 300) * MB}\nshmem 0\n')
        self.m.write(other + '/cgroup.procs', '40\n')
        # 24 and 30 exited before the process read. A file-backed mapping should not win.
        for pid, parent, name, anon, swap in ((10, 1, 'at-cost', cost, 0), (40, 1, 'private', cost + 300, 0),
                                              (20, 1, 'provider', 80, 0), (21, 20, 'shell', 1, 0),
                                              (22, 21, 'compiler', cost - 10, 20), (23, 21, 'worker', 9, 0)):
            self.m.write(f'/proc/{pid}/status', f'Name:\t{name}\nPPid:\t{parent}\nRssAnon:\t{anon * 1024} kB\n'
                         f'VmSwap:\t{swap * 1024} kB\nRssFile:\t9999999 kB\n')
        self.facts('--kind', WRITER, '--fresh')
        row = read_json(os.path.join(os.path.dirname(self.state()), hf.AGENT_GROWTH_FILE))
        self.assertEqual(row['usedMb'], 4 * cost)
        self.assertEqual(row['overshoots'], [
            {'tagged': False, 'demandMb': cost + 200, 'chargeMb': cost, 'top': []},
            {'tagged': True, 'demandMb': cost + 100, 'chargeMb': cost, 'top': [
                {'name': 'compiler', 'mb': cost + 10, 'child': True},
                {'name': 'provider', 'mb': 80, 'child': False},
                {'name': 'worker', 'mb': 9, 'child': True},
            ]},
        ])

    def test_growth_sees_the_same_other_users_agents_as_capacity_without_learning_their_costs(self):
        folder = AGENTS.replace(MANAGER, OTHER)
        usual = RULE['kinds'][WRITER]['usualMb']
        for unit, mb in ((self.unit(1), usual + 20), ('t3code-codex-00000002.scope', usual + 40)):
            self.m.write(f'{folder}/{unit}/memory.stat', f'anon {mb * MB}\nshmem 0\n')
        state = os.path.dirname(self.state())
        os.makedirs(state)
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['queue']['agents'], 2)
        self.assertEqual(d['memory']['owedMb'], 2 * (self.cost(WRITER) - usual) - 60)
        row = read_json(os.path.join(state, hf.AGENT_GROWTH_FILE))
        self.assertEqual((row['agents'], row['tagged'], row['untagged']), (2, 1, 1))
        self.assertEqual((row['growMb'], row['otherGrowMb']), ([20], [40]))
        self.assertEqual((row['agentsMb'], row['usedMb']), (2 * usual + 60,) * 2)
        self.assertFalse(self.file())
        self.assertFalse(os.path.exists(os.path.join(state, hf.AGENT_RUNS_OTHER_FILE)))

    def test_growth_distinguishes_an_unreadable_agent_tree_from_an_idle_machine(self):
        path = os.path.join(os.path.dirname(self.state()), hf.AGENT_GROWTH_FILE)
        os.makedirs(os.path.dirname(path))
        self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(read_json(path)['agents'], 0)
        os.unlink(path)
        self.m.write(OTHER + '/app.slice/app-t3code.slice/t3code-codex-00000002.scope/memory.stat',
                     f'anon {100 * MB}\nshmem 0\n')
        scandir = os.scandir

        self.m.agent('own', 100)
        self.machine_file({'version': 1, 'heavy': {'capacity': {'ceilings': {'agent': 2}}}})
        for manager in (OTHER, MANAGER):
            def denied(folder, manager=manager):
                if folder == self.m.root + manager + '/app.slice':
                    raise PermissionError(13, 'Permission denied', folder)
                return scandir(folder)

            with self.subTest(manager=manager), mock.patch('os.scandir', denied):
                code, d = self.facts('--kind', WRITER, '--fresh')
                self.assertTrue(any('cannot list all agent scopes' in note for note in d['notes']))
                row = read_json(path)
                self.assertIn('cannot', row['agentError'])
                for key in ('agents', 'tagged', 'untagged', 'agentsMb', 'usedMb'):
                    self.assertIsNone(row[key])
                self.assertEqual((code, d['tier'], d['fits'][WRITER]), (hf.EXIT_BUSY, 'basic', 0))
            os.unlink(path)
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual((code, d['tier'], d['queue']['agents']), (hf.EXIT_BUSY, 'full', 2))
        self.assertEqual(read_json(path)['agents'], 2)

        def gone(folder):
            if folder == self.m.root + OTHER + '/app.slice':
                raise FileNotFoundError(2, 'Gone', folder)
            return scandir(folder)

        with mock.patch('os.scandir', gone):
            code, d = self.facts('--kind', WRITER, '--fresh')
            self.assertEqual((code, d['tier'], d['queue']['agents']), (hf.EXIT_FREE, 'full', 1))

    def test_a_scope_that_is_still_there_never_ends_even_when_its_demand_cannot_be_read(self):
        # memory.stat gone: the scope is not counted at all; unreadable (EACCES) or broken: it owes its full cost.
        # Either way its folder is still there, so it is no finished run and its last good reading stays.
        for i, (how, spoil, owed) in enumerate((('gone', os.unlink, 0),
                                                ('unreadable', lambda p: os.chmod(p, 0), self.cost(WRITER)),
                                                ('broken', lambda p: open(p, 'w').write('x'), self.cost(WRITER)))):
            if how == 'unreadable' and os.geteuid() == 0:
                continue                                        # root reads a mode-0 file
            with self.subTest(how):
                unit = self.unit(i)
                self.m.agent(None, 300, unit=unit)
                self.facts('--kind', WRITER, '--fresh')
                spoil(self.m.root + f'{AGENTS}/{unit}/memory.stat')
                d = self.facts('--kind', WRITER, '--fresh')[1]
                self.assertEqual(d['memory']['owedMb'], owed)
                self.assertEqual(self.file(), {'v': hf.AGENT_RUNS_VERSION, 'runs': {}, 'live': {f'{AGENTS}/{unit}': self.live(320)}})
                shutil.rmtree(self.m.root + f'{AGENTS}/{unit}')
                os.unlink(self.state())

    def test_two_readers_at_once_record_one_run_once(self):
        # The state lens's order: reader A reads scope S alive; S ends; reader B records S; then A takes the lock.
        # Then it runs again: later readings record nothing more.
        unit = self.unit(1)
        self.m.agent(None, 300, unit=unit)
        for at in (NOW, LATER):
            self.facts('--kind', WRITER, '--fresh', now=at)
        real = fcntl.flock
        reader_b = []

        def flock(fd, op):
            if not reader_b and op & fcntl.LOCK_EX and os.readlink(f'/proc/self/fd/{fd}').endswith(
                    RUNS_FILE + '.lock'):
                reader_b.append(True)
                shutil.rmtree(self.m.root + f'{AGENTS}/{unit}')
                self.facts('--kind', WRITER, '--fresh')
            return real(fd, op)
        with mock.patch.object(fcntl, 'flock', flock):
            self.facts('--kind', WRITER, '--fresh')
        self.assertTrue(reader_b, 'reader A tried the lock')
        for _ in range(2):
            self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(self.runs(), {WRITER: [320]}, 'one ended agent is one run')
        self.assertEqual(self.file().get('live'), {})

    def test_other_users_agents_keep_the_start_cost(self):
        # The lenses' repro C: another user's 10 MB agent owed this user's learned cost less 10. This user's runs
        # are no evidence about another's agents, lower or higher: they owe the start cost.
        self.m.write(OTHER + '/app.slice/app-t3code.slice/t3code-claude-writer-0000000f.scope/memory.stat',
                     f'anon {10 * MB}\nshmem 0\n')
        self.m.agent('now', 100)
        for run_mb, peak in ((200, 224), (1500, 1504)):
            with self.subTest(run_mb):
                for i in range(RUNS_TO_LOWER):
                    self.finish(1000 * run_mb + i, run_mb)
                learned = learned_mb([peak] * RUNS_TO_LOWER, WRITER)
                self.assertNotEqual(learned, self.cost(WRITER))
                d = self.facts('--kind', WRITER, '--fresh')[1]
                self.assertEqual(d['memory']['owedMb'], (learned - 100) + (self.cost(WRITER) - 10))

    def test_a_missing_broken_old_or_newer_file_costs_the_start_value(self):
        self.m.agent(None, 100, unit=self.unit(7))
        os.makedirs(os.path.dirname(self.state()))
        v1 = json.dumps({'v': 1, 'runs': [1] * 20, 'live': {}})            # the first draft's: any T3 scope
        v2 = json.dumps({'v': 2, 'runs': {WRITER: [1] * 20}, 'live': {}})   # runs with no time: old, no runs
        for text, written in (('{broken', True), ('', True), ('[]', True), (v1, True), (v2, True),
                              ('{"v": 3, "runs": [1], "live": {}}', True),
                              ('{"v": 5, "runs": {}, "live": {}}', False)):
            with open(self.state(), 'w') as f:
                f.write(text)
            d = self.facts('--kind', WRITER, '--fresh')[1]
            self.assertEqual(d['memory']['owedMb'], self.cost(WRITER) - 100, text)
            with open(self.state()) as f:
                self.assertEqual(f.read() != text, written, text)
        self.assertTrue(any('newer kit' in n for n in d['notes']), d['notes'])
        bad = [{'mb': mb, 'atMs': NOW_S * 1000} for mb in (0, -4, 'x', True)] + [1, {'mb': 1}, {'mb': 1, 'atMs': 'x'}]
        hostile = {'v': 3, 'runs': {WRITER: timed([1] * 30) + bad, 'job-build': timed([1] * 20), 'x': 5},
                   'live': {'rel': {'kind': WRITER, 'mb': 5}, '/x': {'kind': WRITER, 'mb': -1},
                            '/y': {'kind': 'job-build', 'mb': 5}, '/z': 7}}
        with open(self.state(), 'w') as f:
            json.dump(hostile, f)
        d = self.facts('--kind', WRITER, '--fresh')[1]
        self.assertEqual(d['memory']['owedMb'], learned_mb([1] * 30, WRITER) - 100,
                         'a hostile file lowers a writer to the rule floor at most')
        self.assertEqual(learned_mb([1] * 30, WRITER),
                         RULE['kinds'][WRITER]['startMb'] * RULE['learnedBounds']['minPercent'] // 100)
        self.assertEqual(self.file().get('live'), {f'{AGENTS}/{self.unit(7)}': self.live(128)},
                         'odd live entries are dropped')

    def test_a_writer_stopped_half_way_leaves_no_trace_that_matters(self):
        self.finish(1, 300)
        self.facts('--kind', WRITER, '--fresh')
        folder = os.path.dirname(self.state())
        os.makedirs(folder, exist_ok=True)
        stale = os.path.join(folder, RUNS_FILE + '.123.dead.tmp')
        with open(stale, 'w') as f:
            f.write('{"v": 3, "ru')
        os.utime(stale, (time.time() - 3600,) * 2)
        self.finish(2, 300)
        self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(self.runs(), {WRITER: [320, 320]})
        self.assertFalse(os.path.exists(stale))

    def test_a_busy_lock_learns_nothing_and_never_holds_the_answer(self):
        self.finish(1, 300)
        os.makedirs(os.path.dirname(self.state()), exist_ok=True)
        fd = os.open(self.state() + '.lock', os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        started = time.monotonic()
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(code, 0)
        self.assertEqual(self.runs().get(WRITER, []), [], 'nothing written while another caller holds the lock')
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(self.runs(), {WRITER: [320]})

    def test_every_unit_case_of_agent_learning_json(self):
        cases = cr.load('agent-learning.json')
        for case in cases['units']:
            with self.subTest(case['unit']):
                got = hf.agent_unit(case['unit'])
                self.assertEqual(None if got is None else {'name': got[0], 'kind': got[1]}, case['expect'])
        for case in cases['names']:
            with self.subTest(case):
                got = hf.agent_unit(f't3code-{case["expect"]}-0a1b2c3d.scope')
                tagged = case['expect'] != case['name']
                self.assertEqual(got, (case['name'], case['kind'] if tagged else None))


class FirstJob(Case):
    def test_the_first_queued_job_starts_past_what_many_agents_owe_and_the_next_waits_for_its_end(self):
        """#1762's second reading, through the queue's own gate and the capacity rule: no job runs, three jobs wait. The 7
        agents owe 3084 MB (#882 S7: usual use 5 x 116 + 2 x 228, max(2, ceil(7 / 6)) = two growths of 1024), where
        their whole debts were 6220 MB of the 7703 available: free 7703 - 1190 - 3084 = 3429, which the first job's 2304
        leaves too small for either other."""
        self.m.write('/proc/meminfo', self.m.meminfo(11900, 7703, swap_free=2610))
        state = os.path.join(self.m.home, '.local', 'state', 'heavy')
        os.makedirs(state)
        with open(os.path.join(state, RUNS_FILE), 'w') as f:
            json.dump({'v': 3, 'runs': {WRITER: timed([1200] * 2)}, 'live': {}}, f)    # x 1.15: 1408 MB
        for i in range(7):
            tag, use = ('writer', 268) if i < 5 else ('light', 124)
            self.m.agent(None, use, unit=f't3code-claude-{tag}-{i:08x}.scope')
        for folder in (self.m.queue, os.path.join(self.m.queue, 'heavy.slice')):
            os.chmod(folder, 0o700)
        cg = '/sys/fs/cgroup'
        box = hq.Box('heavy.slice', MANAGER[len(cg):] + '/heavy.slice', 6144 * MB, cg_root=self.m.root + cg,
                     meminfo=self.m.root + '/proc/meminfo', queue_root=self.m.queue, state_dir=state)
        answers = []

        def capacity(kind, mb, step=None):          # heavy's own check: its ticket's step goes with it (#2650)
            code, d = self.facts('--kind', kind, *(['--step', step] if step else []), '--mb', str(mb), '--fresh')
            answers.append((d['memory']['marginMb'], d['memory']['owedMb'], d['memory']['freeMb']))
            return code == hf.EXIT_FREE, d.get('reason', 'free'), d.get('level')
        q = hq.Queue(box, hq.machine_file.fields({}, hq.SETTINGS, 'test'), out=lambda m: None, capacity=capacity)
        with q:
            first, second, third = (q.create('test', mb, f'heavy-test-{i}.scope', 'x')
                                    for i, mb in enumerate((2304, 2048, 2304)))
            for t in (second, third):
                self.addCleanup(hq.close, t)
            self.assertEqual(q.look(first)[:2], (True, 'fits'))
            self.assertEqual(answers, [(1190, 3084, 3429)])
            first.data['state'] = 'admitted'                    # as Queue.enter does
            q.write(first)
            for t in (second, third):
                ok, why, _ = q.look(t)
                self.assertFalse(ok)
                self.assertIn('job-test: budget', why)
            hq.release(q, first)
            self.assertEqual(q.look(second)[:2], (True, 'fits'))

    def test_a_job_beside_a_running_one_gets_what_two_growing_writers_leave(self):
        """The follow-up of #1762: 5 writers that use 234 to 363 MB and one build, with the writers' real last 20 runs.
        Their p95 (832 left out, 768 x 1.15 = 883) prices a writer at 896 MB. Owed (#882 S7): the build's 1594, each
        writer's usual use (422) and two whole growths of 896 - 384: 1594 + 422 + 2 x 512 = 3040, free 7282 - 1190 -
        3040 = 3052 MB, so a 3072 MB job waits. At the highest run (832, so 1024 MB a writer) owed is 3296."""
        self.m.write('/proc/meminfo', self.m.meminfo(11900, 7282, swap_free=2610))
        runs = [320, 288, 320, 768, 352, 352, 288, 320, 352, 832, 288, 480, 480, 320, 288, 224, 384, 352, 256, 320]
        path = os.path.join(self.m.home, '.local', 'state', 'heavy', RUNS_FILE)
        os.makedirs(os.path.dirname(path))
        for i, use in enumerate((234, 280, 300, 321, 363)):
            self.m.agent(None, use, unit=f't3code-claude-writer-{i:08x}.scope')
        self.m.job('build', 2048, demand_mb=454)

        def runs_file(mbs, at_s=NOW_S):
            return json.dumps({'v': 3, 'runs': {WRITER: timed(mbs, at_s)}, 'live': {}})
        for name, text, owed, largest in (
                ('the real runs', runs_file(runs), 3040, 3052),
                # the 5120 is left out, the 832 counts: 957, up to 1024 a writer; growths 2 x 640
                ('one 5120 MB run', runs_file(runs[:-1] + [5120]), 3296, 2796),
                ('runs older than 24 hours: the start cost', runs_file(runs, NOW_S - 86400), 2784, 3308),
                ('a damaged file: the start cost', '{"v": 3, "ru', 2784, 3308)):
            with self.subTest(name):
                with open(path, 'w') as f:
                    f.write(text)
                for kind in (('--kind', 'test'), ('--kind', 'job-default'), ()):        # MB alone: the same answer
                    if kind[-1:] == ('job-default',) and largest < self.cost('job-default'):
                        continue                                # a default job asks at least its start cost
                    code, d = self.facts(*kind, '--mb', str(largest), '--fresh')
                    self.assertEqual((code, d['memory']['marginMb'], d['memory']['owedMb'], d['memory']['costMb']),
                                     (hf.EXIT_FREE, 1190, owed, largest), kind)
                    code, d = self.facts(*kind, '--mb', str(largest + 1), '--fresh')
                    self.assertEqual(code, hf.EXIT_BUSY, kind)
                    self.assertIn(': budget (', d['reason'])
                    # free is the room the rule used (#882 S7: one number), not a figure of whole debts
                    self.assertEqual(d['memory']['freeMb'], largest, kind)
                    self.assertIn(f'({largest} MB free, ', d['reason'])
        with open(path, 'w') as f:
            f.write(runs_file(runs))
        # really low: 5000 - 1190 - 1594 (the build) - 422 (usual use) - 1024 (two that grow) = 770
        high, low = (self.m.meminfo(11900, mb, swap_free=2610) for mb in (7282, 5000))
        self.m.write('/proc/meminfo', low)
        self.assertEqual([self.facts('--mb', mb, '--fresh')[0] for mb in ('770', '771')],
                         [hf.EXIT_FREE, hf.EXIT_BUSY])
        with open(path, 'w') as f:                              # the CLI runs at the real time, not at NOW
            f.write(runs_file(runs, int(time.time())))
        self.m.write('/proc/meminfo', high)
        os.unlink(self.m.cache)
        for mb, ok in (('3072', False), ('1536', True)):        # before a build, before a writer
            code, out, err = self.cli([T3CAP, mb])
            want = f'OK: free=3052MB need={mb}MB available=7282MB' if ok else f'NOT OK: {mb} MB: budget ('
            self.assertEqual((code, out.startswith(want)), (0 if ok else 1, True), out + err)
        self.m.write('/proc/meminfo', low)
        os.unlink(self.m.cache)
        for mb in ('3072', '1536'):
            code, out, err = self.cli([T3CAP, mb])
            self.assertEqual((code, out.startswith(f'NOT OK: {mb} MB: budget (')), (1, True), out + err)

    def test_mb_alone_beside_fresh_agents_gets_no_first_job_room(self):
        """MB alone never counts as a job, so with no job running every asker would get the first job's room. 8 fresh
        writers at the start cost: 7000 - 1190 - 8 x 334 (usual use) - 2 x 384 (max(2, ceil(8 / 6)) that grow) = 2370; heavy's
        first job, which then counts, 7000 - 1190 - 2 x 718 = 4374."""
        self.m.write('/proc/meminfo', self.m.meminfo(11900, 7000, swap_free=2610))
        for i in range(8):
            self.m.agent(None, 50, unit=f't3code-claude-writer-{i:08x}.scope')
        for ask, largest in ((('--kind', 'test'), 4374), ((), 2370)):
            self.assertEqual([self.facts(*ask, '--mb', str(mb), '--fresh')[0] for mb in (largest, largest + 1)],
                             [hf.EXIT_FREE, hf.EXIT_BUSY], ask)
        self.m.job('test', 768, demand_mb=768)                  # beside a job that owes nothing: the same
        self.assertEqual([self.facts('--mb', mb, '--fresh')[0] for mb in ('2370', '2371')],
                         [hf.EXIT_FREE, hf.EXIT_BUSY])

    def test_the_first_job_leaves_a_reservation_whole_that_agents_work_in(self):
        """Three agents work in the folder. They owe their usual use and both of the kept growths
        (equal rests, first two in scope order). Only the other agents' usual use falls outside the hold.
        The first job may still start down to the severe line (7703 - 2764 - 4344 = 595)."""
        self.m.write('/proc/meminfo', self.m.meminfo(11900, 7703, swap_free=2610))
        state = os.path.join(self.m.home, '.local', 'state', 'heavy')
        os.makedirs(state)
        with open(os.path.join(state, RUNS_FILE), 'w') as f:
            json.dump({'v': 3, 'runs': {WRITER: timed([1200] * 2)}, 'live': {}}, f)    # x 1.15: 1408 MB
        app = os.path.join(self.tmp, 'app')
        with open(os.path.join(self.m.reserve, 'app.conf'), 'w') as f:
            f.write(f'3500 {app}/\n')
        for i in range(5):
            folder, use = (app, 268) if i < 3 else (os.path.join(self.tmp, 'elsewhere'), 200)
            self.m.process(4001 + i, f'{folder}/{i}', use)
            self.m.agent(None, use, pids=(4001 + i,), unit=f't3code-claude-writer-{i:08x}.scope')
        code, d = self.facts('--kind', 'test', '--mb', '4344', '--fresh')
        credit = 3 * 116 + 2 * 1024
        self.assertEqual(d['reservations'][0]['owedMb'], credit)
        self.assertEqual((code, d['memory']['marginMb'], d['memory']['owedMb'], d['memory']['holdMb']),
                         (hf.EXIT_FREE, 1190, credit + 2 * 184, 3500 - 804 - credit))
        self.assertEqual(self.facts('--kind', 'test', '--mb', '4345', '--fresh')[0], hf.EXIT_BUSY)

    def test_once_no_job_runs_the_head_of_the_queue_goes_before_a_later_job(self):
        """With the 20 s hold of a NOT OK (hf.hold), as heavy asks: the head was told NOT OK while the first job ran,
        a later job was not asked at all, so nothing held that one."""
        self.m.write('/proc/meminfo', self.m.meminfo(11900, 7703, swap_free=2610))
        for i in range(7):
            self.m.agent(None, 124, unit=f't3code-claude-writer-{i:08x}.scope')
        for folder in (self.m.queue, os.path.join(self.m.queue, 'heavy.slice')):
            os.chmod(folder, 0o700)
        cg, clock = '/sys/fs/cgroup', [NOW.timestamp()]
        box = hq.Box('heavy.slice', MANAGER[len(cg):] + '/heavy.slice', 6144 * MB, cg_root=self.m.root + cg,
                     meminfo=self.m.root + '/proc/meminfo', queue_root=self.m.queue,
                     state_dir=os.path.join(self.tmp, 'state'))

        ends = []
        self.addCleanup(lambda: [hq.close(t) for t in ends])

        def capacity(kind, mb, step=None):          # heavy's own check: its ticket's step goes with it (#2650)
            code, d = self.facts('--kind', kind, *(['--step', step] if step else []), '--mb', str(mb), '--fresh')
            verdict, held, _ = hf.hold(f'{kind}:{mb}', 'free' if code == hf.EXIT_FREE else 'busy',
                                       now_ms=int(clock[0] * 1000), folder=holds, who=f'{kind}-{mb}')
            return verdict == 'free', held or d.get('reason', 'free'), d.get('level')

        for name, head_mb, head_looks, head_goes in (('fits', 3072, True, True), ('never fits', 5400, True, False),
                                                     ('stopped', 3072, False, False)):
            for t in ends:                                      # closed: the next look deletes it
                hq.close(t)
            q = hq.Queue(box, hq.machine_file.fields({}, hq.SETTINGS, 'test'), out=lambda m: None, capacity=capacity,
                         now=lambda: clock[0], monotonic=lambda: clock[0])
            with self.subTest(head=name), q:
                holds = tempfile.mkdtemp(dir=self.tmp)
                first, head, later = (q.create(kind, mb, f'heavy-{kind}-{mb}.scope', 'x')
                                      for kind, mb in (('test', 2304), ('build', head_mb), ('test', 2048)))
                ends.extend((first, head, later))
                self.assertTrue(q.look(first)[0])
                first.data['state'] = 'admitted'
                q.write(first)
                for seconds in (2, 700, 2, 2):                  # past the head's pass limit
                    clock[0] += seconds
                    self.assertFalse(q.look(head)[0])
                self.assertFalse(q.look(later)[0])
                hq.release(q, first)
                began, went = clock[0], None
                while went is None and clock[0] < began + 60:
                    if q.look(later)[0]:                        # the later job always looks first
                        went = later
                    elif head_looks and q.look(head)[0]:
                        went = head
                    else:
                        clock[0] += 2
                self.assertIs(went, head if head_goes else later)
                self.assertLessEqual(clock[0] - began, 2 if name == 'never fits' else 30)


def fake_heavy(tmp, body):
    path = os.path.join(tmp, 'fake-heavy')
    with open(path, 'w') as f:
        f.write('#!/bin/sh\n' + body + '\n')
    os.chmod(path, 0o755)
    return path


class T3Capacity(Case):
    FIRST = r'^available=\d+MB swapfree=\d+MB load=[0-9.]+/\d+cores agents=\d+ jobs=\d+ waiting=\d+ ' \
            r'reserved=\d+MB need=\d+MB free=-?\d+MB level=\w+ tier=\w+ disk=\d+GB(<\d+GB)?$'

    def test_the_mb_argument_first_line_and_exit_codes(self):
        code, out, err = self.cli([T3CAP, '--long', '1536'])
        self.assertEqual(code, 0, out + err)
        lines = out.splitlines()
        self.assertRegex(lines[0], self.FIRST)
        self.assertIn('need=1536MB', lines[0])
        self.assertEqual(lines[-1], 'OK')
        self.assertTrue(any(line.startswith('fits: ') for line in lines))
        code, out, err = self.cli([T3CAP, '--long', '99999'])
        self.assertEqual(code, 1)
        self.assertTrue(out.splitlines()[-1].startswith('NOT OK: 99999 MB'))
        self.assertIn('never pipe it', err)
        out_file = os.path.join(self.tmp, 'cap.txt')
        with open(out_file, 'w') as f:   # #931: output to a file keeps the status; the line says so, not "a pipe hides"
            p = subprocess.run([T3CAP, '--long', '99999'], stdout=f, stderr=subprocess.PIPE, text=True, timeout=30,
                               cwd=self.work, env=self.m.env(PWD=self.work))
        self.assertEqual(p.returncode, 1)
        self.assertNotIn('pipe', p.stderr)
        self.assertIn('exit status is kept', p.stderr)
        with open(out_file) as f:
            self.assertTrue(f.read().splitlines()[-1].startswith('NOT OK'))
        with open(os.devnull, 'w') as f:   # the usual gate, `t3-capacity N >/dev/null && cmd`: no "file" there
            p = subprocess.run([T3CAP, '--long', '99999'], stdout=f, stderr=subprocess.PIPE, text=True, timeout=30,
                               cwd=self.work, env=self.m.env(PWD=self.work))
        self.assertEqual(p.returncode, 1)
        self.assertNotIn('pipe', p.stderr)
        self.assertNotIn('to a file', p.stderr)
        self.assertIn('/dev/null', p.stderr)
        self.assertIn('exit status is kept', p.stderr)
        self.assertIn('need=3072MB', self.cli([T3CAP, '--long'])[1].splitlines()[0])
        # #882: with a kind, MB is only a floor of its cost: need= is the cost the rule used, not the smaller MB asked
        self.assertIn(f'need={BUILD_MB}MB', self.cli([T3CAP, '--kind', 'job-build', '1000'])[1])
        self.assertIn(f'need={BUILD_MB}MB', self.cli([T3CAP, '--long', '--kind', 'job-build', '1000'])[1])
        code, out, _ = self.cli([T3CAP, '--long', '--kind', WRITER])
        self.assertEqual((code, out.splitlines()[-1]), (0, 'OK'))
        for bad in (['x'], ['1', '2'], ['--kind']):
            self.assertEqual(self.cli([T3CAP, '--long'] + bad)[0], 2, bad)

    SHORT_OK = (r'^OK: free=-?\d+MB need=\d+MB available=\d+MB( held=\d+MB)? swapfree=\d+MB '
                r'disk=(\d+GB(<\d+GB)?|off|\?)( notes=\d+)?$')

    def test_the_default_output_is_one_line_with_the_long_outputs_numbers(self):
        """#1150: one line, the answer first, so nobody pipes it to see the answer; --long is the older output."""
        code, out, err = self.cli([T3CAP, '1536'])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertRegex(out.strip(), self.SHORT_OK)
        long_first = self.cli([T3CAP, '--long', '1536'])[1].splitlines()[0]
        for key in ('available', 'swapfree', 'need'):
            # the slot filler reads available= and swapfree= from the first line that has available= in it
            pattern = key + r'=(\d+)MB'
            self.assertEqual(re.search(pattern, out).group(1), re.search(pattern, long_first).group(1))
        code, out, err = self.cli([T3CAP, '99999'])
        self.assertEqual(code, 1)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertRegex(out.strip(),
                         r'^NOT OK: 99999 MB.* \(free=-?\d+MB need=99999MB available=\d+MB swapfree=\d+MB ')
        self.assertRegex(out.strip(), r' disk=\S+\)$')     # free= is the room it used: no second number
        self.assertIn('never pipe it', err)
        code, out, _ = self.cli([T3CAP, '--kind', WRITER])
        self.assertEqual((code, len(out.splitlines())), (0, 1))
        self.assertTrue(out.startswith('OK: '), out)
        code, out, _ = self.cli([T3CAP, '-l', '64'])
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[-1], 'OK')
        self.assertRegex(out.splitlines()[0], self.FIRST)

    def test_the_one_line_says_not_ok_when_the_kit_cannot_answer(self):
        code, out, _ = self.cli([T3CAP, '64'], T3_CAPACITY_HEAVY=os.path.join(self.tmp, 'no-such-heavy'))
        self.assertEqual(code, 1)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertTrue(out.startswith('NOT OK: '), out)
        self.assertIn('available=0MB swapfree=0MB', out)

    def test_help_is_exit_0_and_a_wrong_call_exit_2(self):
        for flag in ('-h', '--help'):
            code, out, err = self.cli([T3CAP, flag])
            self.assertEqual((code, err), (0, ''))
            self.assertTrue(out.startswith('t3-capacity: '), out)
            self.assertIn('--long', out)
        for bad in (['x'], ['1', '2'], ['--kind'], ['--longer']):
            code, out, err = self.cli([T3CAP] + bad)
            self.assertEqual((code, out), (2, ''), bad)
            self.assertIn('usage: t3-capacity', err)

    def test_free_disk_under_the_floor_is_not_ok_with_the_reason_in_the_first_line(self):
        # #982: a disk at 97% failed a CI job with "disk full" while t3-capacity said OK. The floor is 25 GB unless
        # the machine file's heavy.disk.floorGb says otherwise; free disk is read on the home folder's filesystem
        code, out, _ = self.cli([T3CAP, '--long', '64'], HEAVY_FACTS_DISK_FREE_MB=str(26 * 1024))
        self.assertEqual((code, out.splitlines()[-1]), (0, 'OK'), out)
        self.assertTrue(out.splitlines()[0].endswith(' disk=26GB'), out)
        code, out, _ = self.cli([T3CAP, '--long', '64'], HEAVY_FACTS_DISK_FREE_MB=str(24 * 1024))
        self.assertEqual(code, 1, out)
        first, last = out.splitlines()[0], out.splitlines()[-1]
        self.assertTrue(first.endswith(' disk=24GB<25GB'), first)
        self.assertEqual(last, f'NOT OK: disk: 24 GB free on {self.m.home}, under the floor of 25 GB '
                               '(heavy.disk.floorGb)')
        # the same with the machine file's floor and folder; a floor of 0 is off
        self.machine_file({'version': 1, 'heavy': {'disk': {'floorGb': 40, 'path': self.work}}})
        code, out, _ = self.cli([T3CAP, '--long', '64'], HEAVY_FACTS_DISK_FREE_MB=str(30 * 1024))
        self.assertEqual(code, 1, out)
        self.assertTrue(out.splitlines()[0].endswith(' disk=30GB<40GB'), out)
        self.assertIn(f'30 GB free on {self.work}, under the floor of 40 GB', out.splitlines()[-1])
        self.machine_file({'version': 1, 'heavy': {'disk': {'floorGb': 0}}})
        code, out, _ = self.cli([T3CAP, '--long', '64'], HEAVY_FACTS_DISK_FREE_MB='1')
        self.assertEqual((code, out.splitlines()[-1]), (0, 'OK'), out)

    def test_a_disk_it_cannot_read_or_a_broken_disk_setting_is_never_ok(self):
        self.machine_file({'version': 1, 'heavy': {'disk': {'path': os.path.join(self.tmp, 'not-there')}}})
        code, out, _ = self.cli([T3CAP, '--long', '64'], HEAVY_FACTS_DISK_FREE_MB='')
        self.assertEqual(code, 1, out)
        self.assertTrue(out.splitlines()[0].endswith(' disk=?'), out)
        self.assertRegex(out.splitlines()[-1], r'^NOT OK: disk: cannot read the free space of .*not-there')
        for bad in ({'floorGb': -1}, {'floorGb': '25'}, {'path': 'relative/folder'}, {'floor': 25}):
            with self.subTest(bad=bad):
                self.machine_file({'version': 1, 'heavy': {'disk': bad}})
                code, out, _ = self.cli([T3CAP, '--long', '64'])
                self.assertEqual(code, 1, out)
                self.assertIn('heavy.disk', out.splitlines()[-1])

    def test_a_floor_of_0_is_off_and_reads_no_disk(self):
        # floorGb 0 turns the floor off: the disk is not read, so a path it cannot read is no NOT OK either
        missing = os.path.join(self.tmp, 'not-there')
        self.machine_file({'version': 1, 'heavy': {'disk': {'floorGb': 0, 'path': missing}}})
        code, out, _ = self.cli([T3CAP, '--long', '64'], HEAVY_FACTS_DISK_FREE_MB='')
        self.assertEqual((code, out.splitlines()[-1]), (0, 'OK'), out)
        self.assertTrue(out.splitlines()[0].endswith(' disk=off'), out)

    def test_a_disk_setting_is_no_unknown_key_for_the_rest_of_the_kit(self):
        self.machine_file({'version': 1, 'heavy': {'disk': {'floorGb': 25}}})
        self.assertEqual(self.facts('--fresh')[0], 0, 'heavy facts accepts the section with a disk key')
        self.assertIsNone(hf.ready(hq), 'heavy\'s own check before a job too')

    def test_a_not_ok_holds_20_s_for_the_same_question(self):
        # #861: the check flipped OK / NOT OK within seconds, so "check, then start" could start work just before it
        # turned NOT OK; the orchestrator checked twice, 20 s apart. Now a NOT OK holds that long by itself.
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 2048))      # busy for 1536 MB
        code, out, _ = self.cli([T3CAP, '--long', '1536'])
        self.assertEqual(code, 1)
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288))     # free again a second later
        os.unlink(self.m.cache)
        code, out, _ = self.cli([T3CAP, '--long', '1536'])
        self.assertEqual(code, 1, 'held')
        self.assertRegex(out.splitlines()[0], self.FIRST, 'the first line callers parse is unchanged')
        self.assertTrue(out.splitlines()[-1].startswith('NOT OK: held: NOT OK '), out)
        self.assertEqual(self.cli([T3CAP, '--long', '1024'])[0], 0, 'another question is not held')
        hold_file = os.path.join(os.path.dirname(self.m.cache), hf.HOLD_FILE)
        with open(hold_file) as f:
            state = json.load(f)
        state['busy'] = {k: v - 21_000 for k, v in state['busy'].items()}     # 21 s later
        with open(hold_file, 'w') as f:
            json.dump(state, f)
        self.assertEqual(self.cli([T3CAP, '--long', '1536'])[0], 0, 'the hold has ended')

    def test_heavy_s_own_checks_share_t3_capacity_s_hold(self):
        """#866 with #861: heavy's capacity check (a queued job's and a plain job's) is hf.checked too, so a NOT OK
        that t3-capacity gave holds 20 s for heavy's same question, and heavy's own NOT OK holds its next ask."""
        ask = ('import importlib.machinery, importlib.util, sys; l = importlib.machinery.SourceFileLoader("h", '
               'sys.argv[1]); m = importlib.util.module_from_spec(importlib.util.spec_from_loader("h", l)); '
               'l.exec_module(m); c = m.capacity_check(); a = sys.argv[3] or None; '
               'print(repr(c(a, int(sys.argv[2]) if sys.argv[2] else None)))')

        def heavy_check(kind=None, mb=None):
            code, out, err = self.cli([sys.executable, '-I', '-B', '-c', ask, HEAVY, '' if mb is None else str(mb),
                                       kind or ''])
            self.assertEqual(code, 0, err)
            return eval(out)[:3]        # (free?, why, level) from our own print (its 4th: the MB short, #2742)
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 2048))      # busy for a build of 2048 MB and a job
        self.assertEqual(self.cli([T3CAP, '--long', '--kind', 'job-build', '2048'])[0], 1)
        self.assertFalse(heavy_check()[0])                               # heavy's plain ask: busy, held from now
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288))     # free again a second later
        os.unlink(self.m.cache)
        free, why, _ = heavy_check('job-build', 2048)
        self.assertEqual((free, why.startswith('held: NOT OK ')), (False, True), f't3-capacity\'s NOT OK: {why}')
        free, why, _ = heavy_check()
        self.assertEqual((free, why.startswith('held: NOT OK ')), (False, True), f'heavy\'s own NOT OK: {why}')
        self.assertEqual(heavy_check('job-test', 512), (True, '', 'ok'), 'another question is not held')

    def test_the_hold_runs_again_and_meets_old_broken_or_foreign_state(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        path = os.path.join(folder, hf.HOLD_FILE)
        t = 1_000_000_000_000
        self.assertEqual(hf.hold('k:1', 'free', t, folder)[:2], ('free', None))
        self.assertFalse(os.path.exists(path), 'nothing to keep: nothing written')
        self.assertEqual(hf.hold('k:1', 'busy', t, folder)[:2], ('busy', None))
        self.assertEqual(hf.hold('k:1', 'free', t + 19_999, folder)[0], 'busy')
        self.assertEqual(hf.hold('k:1', 'free', t + 19_999, folder)[0], 'busy', 'runs again: still held')
        self.assertEqual(hf.hold('k:1', 'free', t + 20_000, folder)[0], 'free', 'a held answer did not extend it')
        self.assertEqual(json.load(open(path))['busy'], {}, 'an ended hold is dropped')
        self.assertEqual(hf.hold('k:1', 'unavailable', t, folder)[0], 'unavailable')
        self.assertEqual(hf.hold('k:1', 'free', t - 5_000, folder)[0], 'busy', 'a clock that went back: held')
        self.assertEqual(hf.hold('k:1', 'free', t + 14_999, folder)[0], 'busy', 'and started again then')
        self.assertEqual(hf.hold('k:1', 'free', t + 15_000, folder)[0], 'free', '20 s from then, not from t (#981)')
        for bad in ('{broken', '', '{"v": 2, "busy": {}}', '{"v": 1, "busy": {"k:1": "x"}}', '[]'):
            with self.subTest(bad=bad):
                with open(path, 'w') as f:
                    f.write(bad)
                verdict, why, _ = hf.hold('k:1', 'free', t, folder)
                self.assertEqual(verdict, 'busy', 'a hold file that cannot be read holds (fails closed)')
                self.assertIn('cannot be read', why)
                self.assertEqual(hf.hold('k:1', 'free', t + 20_000, folder)[0], 'free', 'written again: it heals')
        os.unlink(path)
        os.symlink(os.path.join(self.tmp, 'elsewhere'), path)          # a link planted there
        self.assertEqual(hf.hold('k:1', 'free', t, folder)[0], 'busy')
        self.assertFalse(os.path.islink(path), 'replaced by a file of its own')
        os.chmod(path, 0o644)                                           # open to others
        self.assertEqual(hf.hold('k:1', 'free', t + 40_000, folder)[0], 'busy')
        for name in os.listdir(folder):                                 # a writer stopped half-way leaves a .tmp
            self.assertFalse(name.endswith('.tmp'), name)
        with mock.patch.object(hf, 'state_folder', lambda: (None, 'no temporary folder')):
            self.assertEqual(hf.hold('k:1', 'free', t)[0::2], ('free', 'no hold of a NOT OK (no temporary folder)'))

    def flapping(self, ids, askers=8, poll_ms=10_000, minutes=15):
        """the workspace host 11-28: free memory hovering at the need dips below it for 1 s in every 8; `askers` callers ask the
        same question every poll_ms (one every 1.25 s in all), each until its first OK. {asker: seconds to its OK}"""
        folder = os.path.join(self.tmp, f'line-{ids}')
        os.makedirs(folder, mode=0o700)
        t0 = 1_000_000_000_000
        asks = sorted((t0 + i * 1250 + k * poll_ms, i) for i in range(askers)
                      for k in range(minutes * 60_000 // poll_ms))
        ok = {}
        for t, i in asks:
            if i not in ok:
                machine = 'busy' if (t - t0) // 1000 % 8 == 0 else 'free'
                if hf.hold(':3072', machine, t, folder, who=f'agent-{i}' if ids else None)[0] == 'free':
                    ok[i] = (t - t0) // 1000
        return ok

    def test_many_askers_at_a_flapping_check_each_get_a_turn_in_order(self):
        # the workspace host 11-28: `t3-capacity 3072` NOT OK for 10-20+ min with ~7 GB available: every dip one of the many
        # askers read started the shared 20 s hold again, so it never ended (starvation)
        self.assertEqual(self.flapping(ids=False), {}, 'without a place in line: nobody in 15 minutes (as before)')
        ok = self.flapping(ids=True)
        self.assertEqual(sorted(ok), list(range(8)), f'every asker gets in: {ok}')
        self.assertLessEqual(max(ok.values()), 8 * hf.TURN_SECONDS + 60, ok)
        first = sorted(ok, key=ok.get)[:4]
        self.assertEqual(first, [0, 1, 2, 3], f'first in line, first in: {ok}')
        times = sorted(ok[i] for i in first)
        self.assertTrue(all(b - a >= hf.TURN_SECONDS for a, b in zip(times, times[1:])), f'one turn per 20 s: {ok}')

    def test_a_turn_keeps_the_hold_s_safety(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000

        def ask(who, verdict, at, q='k:1'):
            return hf.hold(q, verdict, at, folder, who=who)
        self.assertEqual(ask('a', 'busy', t)[0], 'busy')
        verdict, why, _ = ask('a', 'free', t + 6_000)
        self.assertEqual(verdict, 'busy', 'a lone caller one flip after its NOT OK: held, as before (#861)')
        self.assertIn('place 1 of 1 in line, waited 6 s', why)
        self.assertEqual(ask('b', 'busy', t + 16_000)[0], 'busy')               # b reads a dip: the hold goes on
        self.assertEqual(ask('a', 'free', t + 20_000)[0], 'busy', 'a has waited 20 s, but the dip was 4 s ago')
        self.assertEqual(ask('b', 'free', t + 21_000)[0], 'busy', 'b is second in line')
        self.assertEqual(ask('a', 'busy', t + 22_000)[0], 'busy')               # a NOT OK keeps a's place
        self.assertEqual(ask('a', 'free', t + 26_999)[0], 'busy', 'never the reading next to a dip')
        verdict, why, note = ask('a', 'free', t + 27_000)
        self.assertEqual((verdict, why), ('free', None), 'its turn: first in line, waited 27 s, the dip 5 s ago')
        self.assertIn('first of 2 in line', note)
        self.assertEqual(ask('a', 'free', t + 28_000)[0], 'busy', 'a turn is one OK: asked again, a is at the back')
        self.assertEqual(ask('a', 'busy', t + 40_000)[0], 'busy')               # another dip: the hold goes on
        verdict, why, _ = ask(None, 'free', t + 41_000)
        self.assertEqual(verdict, 'busy')
        self.assertIn('no place in line', why, 'a caller without a name is held as before')
        self.assertEqual(ask('b', 'free', t + 46_999)[0], 'busy', 'one turn per 20 s')
        verdict, why, note = ask('b', 'free', t + 47_000)
        self.assertEqual(verdict, 'free', 'then the next in line')
        self.assertIn("this caller's turn", note)
        self.assertEqual(ask('c', 'free', t + 90_000, q='k:2')[0], 'free', 'another question is not held')
        self.assertEqual(ask('a', 'free', t + 200_000)[0], 'free', 'the hold has ended: OK for everyone, as before')
        state = read_json(os.path.join(folder, hf.HOLD_FILE))
        self.assertEqual(state, {'v': 1, 'busy': {}}, 'nothing left: no line, no turn')

    def test_an_absent_first_in_line_blocks_nobody_and_keeps_its_place(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000
        self.assertEqual(hf.hold('k:1', 'busy', t, folder, who='slow')[0], 'busy')      # first, asks every 5 min
        for s in range(1, 61, 10):                                                      # fast reads dips 1..51 s
            self.assertEqual(hf.hold('k:1', 'busy', t + s * 1000, folder, who='fast')[0], 'busy')
        verdict, why, _ = hf.hold('k:1', 'free', t + 60_000, folder, who='fast')
        self.assertEqual(verdict, 'busy', 'slow asked within PLACE_SECONDS: fast waits behind it')
        self.assertIn('place 2 of 2 in line', why)
        absent = t + hf.PLACE_SECONDS * 1000
        hf.hold('k:1', 'busy', absent - hf.TURN_QUIET_SECONDS * 1000, folder, who='fast')
        self.assertEqual(hf.hold('k:1', 'free', absent, folder, who='fast')[0], 'free', 'slow is away: fast goes')
        hf.hold('k:1', 'busy', t + 300_000, folder, who='new')
        verdict, why, _ = hf.hold('k:1', 'free', t + 302_000, folder, who='slow')
        self.assertEqual(verdict, 'busy', 'the dip was 2 s ago')
        self.assertIn('place 1 of 2 in line, waited 302 s', why, 'slow kept its place ahead of new')

    def test_a_place_kept_past_its_time_goes(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000
        hf.hold('k:1', 'busy', t, folder, who='gone')
        hf.hold('k:1', 'busy', t + hf.KEEP_SECONDS * 1000 - 1, folder, who='other')
        self.assertIn('gone', read_json(os.path.join(folder, hf.HOLD_FILE))['waiting']['k:1'])
        hf.hold('k:1', 'busy', t + hf.KEEP_SECONDS * 1000, folder, who='other')
        self.assertEqual(list(read_json(os.path.join(folder, hf.HOLD_FILE))['waiting']['k:1']), ['other'],
                         'not asked for in KEEP_SECONDS: its place is gone')

    def test_the_line_runs_again_and_meets_old_broken_full_or_future_state(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        path = os.path.join(folder, hf.HOLD_FILE)
        t = 1_000_000_000_000

        def put(state):
            with open(path, 'w') as f:
                json.dump(state, f)
            os.chmod(path, 0o600)
        put({'v': 1, 'busy': {'k:1': t - 1_000}})                              # an older kit's file: no line
        self.assertEqual(hf.hold('k:1', 'free', t, folder, who='a')[0], 'busy', 'its NOT OK holds')
        state = read_json(path)
        self.assertEqual(state['waiting'], {'k:1': {'a': [t, t]}}, 'and a line starts')
        self.assertEqual((state['v'], state['busy']), (1, {'k:1': t - 1_000}),
                         'an older kit still reads its hold from this file (v 1, busy as before)')
        for bad in ({'v': 1, 'busy': {}, 'waiting': {'k:1': {'a': [1]}}}, {'v': 1, 'busy': {}, 'turns': {'k:1': 'x'}},
                    {'v': 1, 'busy': {}, 'waiting': {'k:1': {'a b': [1, 1]}}}, {'v': 1, 'busy': {}, 'waiting': []},
                    {'v': 1, 'busy': {}, 'waiting': {'k:1': {f'w{i}': [t, t] for i in range(hf.MAX_WAITING + 1)}}}):
            with self.subTest(bad=str(bad)[:80]):
                put(bad)
                verdict, why, _ = hf.hold('k:1', 'free', t, folder, who='a')
                self.assertEqual(verdict, 'busy', 'a line that cannot be read holds (fails closed), no turn')
                self.assertIn('cannot be read', why)
                self.assertEqual(hf.hold('k:1', 'free', t + 20_000, folder, who='a')[0], 'free', 'it heals')
        # the clock went back: a place's times and a turn's start again now, so no turn comes from the future
        put({'v': 1, 'busy': {'k:1': t - 10_000}, 'turns': {'k:1': t + 3_600_000},
             'waiting': {'k:1': {'a': [t - 60_000, t + 3_600_000]}}})
        self.assertEqual(hf.hold('k:1', 'free', t, folder, who='a')[0], 'busy', 'a turn in the future: none now')
        self.assertEqual(read_json(path)['turns'], {'k:1': t})
        self.assertEqual(hf.hold('k:1', 'free', t + hf.TURN_SECONDS * 1000, folder, who='a')[0], 'free')
        # a full line: one more caller waits without a place, held as before
        put({'v': 1, 'busy': {'k:1': t - 1_000},
             'waiting': {'k:1': {f'w{i}': [t - 60_000, t] for i in range(hf.MAX_WAITING)}}})
        verdict, why, note = hf.hold('k:1', 'free', t, folder, who='late')
        self.assertEqual(verdict, 'busy')
        self.assertIn('no place in line', why)
        self.assertIn('line of waiters is full', note)
        # a turn that cannot be written is not given (the next one would come at once)
        put({'v': 1, 'busy': {'k:1': t - 10_000}, 'waiting': {'k:1': {'a': [t - 60_000, t - 1_000]}}})
        with mock.patch.object(hf, 'write_cache', side_effect=PermissionError(13, 'Permission denied')):
            verdict, why, note = hf.hold('k:1', 'free', t, folder, who='a')
        self.assertEqual(verdict, 'busy')
        self.assertIn('turn could not be written', why)
        self.assertEqual(hf.hold('k:1', 'free', t, folder, who='a')[0], 'free', 'written: given')
        self.assertEqual(hf.hold('k:1', 'free', t, folder, who='a')[0], 'busy', 'runs again: no second turn')
        for name in os.listdir(folder):
            self.assertFalse(name.endswith('.tmp'), name)

    def test_a_cached_not_ok_starts_the_hold_once(self):
        # askers who read one cached NOT OK (heavy facts keeps a reading 5 s) start the hold from that reading,
        # not each from its own now
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000
        hf.hold('k:1', 'busy', t, folder, read_ms=t)
        hf.hold('k:1', 'busy', t + 4_000, folder, read_ms=t)                    # the same reading, 4 s on
        self.assertEqual(hf.hold('k:1', 'free', t + 20_000, folder)[0], 'free', '20 s from the reading')
        hf.hold('k:2', 'busy', t, folder, read_ms=t - 3_600_000)                 # a reading far older than the cache
        self.assertEqual(hf.hold('k:2', 'free', t + 14_999, folder)[0], 'busy', 'never earlier than the cache keeps')

    def test_no_turn_on_a_cached_free_reading_made_beside_the_dip(self):
        # lens 1239: the quiet time is from the reading, not only the ask (a cached reading can be 5 s older)
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000
        self.assertEqual(hf.hold('k:1', 'busy', t, folder, who='a', read_ms=t)[0], 'busy')
        dip = t + 20_000
        self.assertEqual(hf.hold('k:1', 'busy', dip, folder, who='b', read_ms=dip)[0], 'busy')
        verdict, why, note = hf.hold('k:1', 'free', dip + 5_200, folder, who='a', read_ms=dip + 500)
        self.assertEqual(verdict, 'busy', f'a free reading 0.5 s after the NOT OK gives no turn: {note}')
        self.assertIn('place 1 of 2 in line', why)
        verdict, why, note = hf.hold('k:1', 'free', dip + 5_200, folder, who='a', read_ms=dip + 5_000)
        self.assertEqual((verdict, why), ('free', None), 'a reading 5 s after it does')
        self.assertIn("this caller's turn", note)

    def test_no_turn_without_the_hold_lock(self):
        # lens 1239: unlocked, two callers could both read the turns and both take one in the same 20 s
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000
        hf.hold('k:1', 'busy', t, folder, who='a')
        hf.hold('k:1', 'busy', t + 15_000, folder, who='b')
        fd = os.open(os.path.join(folder, hf.HOLD_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with mock.patch.object(hf, 'HOLD_LOCK_SECONDS', 0.05):
            verdict, why, note = hf.hold('k:1', 'free', t + 21_000, folder, who='a')
        self.assertEqual(verdict, 'busy', 'its turn is due, but not without the lock')
        self.assertIn('needs the hold lock', why)
        self.assertIn('held without it', note)
        fcntl.flock(fd, fcntl.LOCK_UN)
        verdict, why, note = hf.hold('k:1', 'free', t + 21_500, folder, who='a')
        self.assertEqual((verdict, why), ('free', None), 'asked again with the lock: its turn, as it kept its place')
        self.assertIn("this caller's turn", note)

    def test_a_caller_working_in_its_own_reservation_is_not_held_by_a_not_ok_outside_it(self):
        self.assertEqual(hf.question(None, 3072), ':3072', 'the key of a caller outside every reservation is as before')
        self.assertEqual(hf.question('job-build', None, ['kotoba', 'kotoba']), 'job-build::own=kotoba')
        # #1711: a full slice ($T3_CAPACITY_BOX) holds its own callers only, the same way
        self.assertEqual(hf.question(None, 3072, box='ci-light.slice'), ':3072:box=ci-light.slice')
        self.assertEqual(hf.question(None, 3072, box=''), ':3072:box=', 'set but empty: busy, never the others\' hold')
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)

        def answer(free, own):
            return 'free' if free else 'busy', '', {'at': NOW.isoformat(), 'notes': [],
                                                     'reservations': [{'name': 'kotoba', 'own': own}]}
        with mock.patch.object(hf, 'state_folder', lambda: hf.given_folder(folder)), \
                mock.patch.object(hf, 'caller_id', lambda: 'x'):
            with mock.patch.object(hf, 'ask', lambda *a: answer(False, False)):
                self.assertEqual(hf.checked('heavy', None, 3072)[0], 'busy')     # outside: it reads a dip
            with mock.patch.object(hf, 'ask', lambda *a: answer(True, True)):
                self.assertEqual(hf.checked('heavy', None, 3072)[0], 'free', 'inside: not held by it')
            with mock.patch.object(hf, 'ask', lambda *a: answer(True, False)):
                self.assertEqual(hf.checked('heavy', None, 3072)[0], 'busy', 'outside: held')

    def test_the_caller_is_its_cgroup(self):
        with open('/proc/self/cgroup') as f:
            own = next(line[3:].strip() for line in f if line.startswith('0::'))
        with mock.patch.dict(os.environ, {'HEAVY_TESTING': ''}):
            if hf.CALLER_RE.match(own):
                self.assertEqual(hf.caller_id(), own, 'an agent\'s scope: the same for every command it runs')
            else:
                self.assertRegex(hf.caller_id(), r'^h:[0-9a-f]{32}$')
        long = '0::/' + 'x' * 300 + '\n'
        with mock.patch.object(hf, '_read', lambda *a: long), mock.patch.dict(os.environ, {'HEAVY_TESTING': ''}):
            self.assertRegex(hf.caller_id(), r'^h:[0-9a-f]{32}$', 'a long one by its hash')
        with mock.patch.object(hf, '_read', side_effect=OSError), mock.patch.dict(os.environ, {'HEAVY_TESTING': ''}):
            self.assertIsNone(hf.caller_id(), 'none to read: no place')
        with mock.patch.dict(os.environ, {'HEAVY_TESTING': '1', 'HEAVY_HOLD_CALLER': ''}):
            self.assertIsNone(hf.caller_id())

    def test_t3_capacity_keeps_its_caller_s_place_in_line(self):
        # #848: every call runs on a fixed hold clock (HEAVY_HOLD_NOW_MS). On the real clock, slow CLI calls on a busy
        # machine (~9 s each) ran the 20 s hold out by themselves, and a wall clock that stepped back (seen: 7.5 s
        # under load) made the free reading look older than the dip. The fixed clock is in 2001, before any real
        # reading, so a reading's time (min(read_ms, now)) is always the fixed now. Each call reads afresh (no cache):
        # a cache from a clock that stepped back is in the future, and carries no pressure (elevated)
        t = 1_000_000_000_000

        def cap(at, who, *argv):
            return self.cli([T3CAP, *argv, '1536'], HEAVY_HOLD_CALLER=who, HEAVY_HOLD_NOW_MS=str(t + at))
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 2048))      # busy for 1536 MB
        self.assertEqual(cap(0, 'agent-a')[0], 1)
        hold_file = os.path.join(os.path.dirname(self.m.cache), hf.HOLD_FILE)
        state = read_json(hold_file)
        self.assertEqual(state['waiting'][':1536'], {'agent-a': [t, t]})
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288))     # free again
        os.unlink(self.m.cache)
        code, out, _ = cap(1_000, 'agent-b')
        self.assertEqual(code, 1, out)
        self.assertIn('place 2 of 2 in line', out)
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 2048))      # a dip again, 15 s on: c waits too
        os.unlink(self.m.cache)
        self.assertEqual(cap(15_000, 'agent-c')[0], 1)
        self.assertEqual(read_json(hold_file)['busy'], {':1536': t + 15_000})
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288))
        os.unlink(self.m.cache)
        code, out, _ = cap(25_000, 'agent-a', '--long')                 # 25 s waited, the dip 10 s ago
        self.assertEqual(code, 0, out)
        self.assertIn("note: held, but this caller's turn", out)
        os.unlink(self.m.cache)
        code, out, _ = cap(25_000, 'agent-b')
        self.assertEqual(code, 1, 'b is first in line now and has waited 24 s, but one turn per 20 s')
        self.assertIn('place 1 of 2 in line, waited 24 s', out)

    def test_the_hold_clock_is_fixed_only_while_testing(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        t = 1_000_000_000_000                       # long ago: on the real clock this NOT OK holds nothing now
        hf.hold('k:1', 'busy', t, folder)
        with mock.patch.dict(os.environ, {'HEAVY_TESTING': '1', 'HEAVY_HOLD_NOW_MS': str(t + 1_000)}):
            self.assertEqual(hf.hold('k:1', 'free', None, folder)[0], 'busy', 'fixed 1 s after the NOT OK: held')
        with mock.patch.dict(os.environ, {'HEAVY_TESTING': '', 'HEAVY_HOLD_NOW_MS': str(t + 1_000)}):
            self.assertEqual(hf.hold('k:1', 'free', None, folder)[0], 'free', 'leaked into a real caller: the clock')
        # not a number: the real clock. A NOT OK at the real now first, so only the real clock holds it: a crash
        # (int('²') after isdigit()) or a fixed time of any value fails here (lens 1301)
        for bad in ('soon', '\u00b2', '1\u00b2', ''):
            with self.subTest(bad=bad):
                hf.hold('k:2', 'busy', int(time.time() * 1000), folder)
                with mock.patch.dict(os.environ, {'HEAVY_TESTING': '1', 'HEAVY_HOLD_NOW_MS': bad}):
                    self.assertEqual(hf.hold('k:2', 'free', None, folder)[0], 'busy', 'not a number: the clock')
                os.unlink(os.path.join(folder, hf.HOLD_FILE))

    def test_the_fixed_hold_clock_never_reaches_the_live_hold_file(self):
        # lens 1301: an agent shell with HEAVY_TESTING=1 HEAVY_HOLD_NOW_MS=<far future> was never held itself, and its
        # write dropped every other question's NOT OK, place in line and turn from the live hold file (and one in the
        # past did the same). The fixed clock is for a test's own folder only, never the default one.
        run = os.path.join(self.tmp, 'run')
        live = os.path.join(run, str(UID))
        os.makedirs(live, mode=0o700)
        other = os.path.join(self.tmp, 'hold')
        os.makedirs(other, mode=0o700)
        now = int(time.time() * 1000)
        for far in (now + 3_600_000, 1_000_000_000_000):                # an hour on, and 2001
            for env, folder in (({}, None), ({}, live), ({'HEAVY_FACTS_CACHE': os.path.join(live, 'x.json')}, None)):
                with self.subTest(far=far, env=env, folder=folder), mock.patch.object(hf, 'RUN_USER', run):
                    hf.hold('k:1', 'busy', now, live, who='a')
                    hf.hold('k:2', 'busy', now, live, who='b')
                    with mock.patch.dict(os.environ, {'HEAVY_TESTING': '1', 'HEAVY_HOLD_NOW_MS': str(far), **env}):
                        verdict, why, note = hf.hold('k:1', 'free', None, folder, who='c')
                    self.assertEqual(verdict, 'busy', f'the live file: the real clock, so held: {note}')
                    self.assertIn('HEAVY_HOLD_NOW_MS', note or '')
                    state = read_json(os.path.join(live, hf.HOLD_FILE))
                    self.assertEqual(set(state['busy']), {'k:1', 'k:2'}, 'every other NOT OK is kept')
                    self.assertEqual(set(state['waiting']['k:2']), {'b'}, 'and every place in line')
                    self.assertTrue(all(abs(v - now) < 60_000 for v in state['busy'].values()), state)
                    os.unlink(os.path.join(live, hf.HOLD_FILE))
        with mock.patch.object(hf, 'RUN_USER', run), \
                mock.patch.dict(os.environ, {'HEAVY_TESTING': '1', 'HEAVY_HOLD_NOW_MS': str(now + 3_600_000)}):
            hf.hold('k:1', 'busy', now, other)
            self.assertEqual(hf.hold('k:1', 'free', None, other)[:2], ('free', None), 'a test\'s folder: fixed')
            with mock.patch.dict(os.environ, {'HEAVY_FACTS_CACHE': os.path.join(other, 'x.json')}):
                hf.hold('k:1', 'busy', now, other)
                self.assertEqual(hf.hold('k:1', 'free')[:2], ('free', None), '$HEAVY_FACTS_CACHE\'s own folder too')

    def test_a_wall_clock_step_neither_drops_nor_shortens_another_question_s_hold(self):
        # lens 1301 (live): the wall clock stepped back 7.5 s under load. Only the asked question's future NOT OK held
        # and started again; another question's was dropped on the next write, so it answered OK 2 s after its NOT OK.
        # A step forward shortened every hold the same way. The hold keeps its times on the boot clock too
        # (CLOCK_BOOTTIME and this boot's id: machine-wide, it never steps): a step since the file was written moves
        # every time kept in it by the same step, so each keeps its real age.
        t, b = 1_000_000_000_000, 5_000_000
        for step in (-7_500, -3_600_000, 30_000, 3_600_000):
            with self.subTest(step=step):
                folder = os.path.join(self.tmp, f'step{step}')
                os.makedirs(folder, mode=0o700)
                path = os.path.join(folder, hf.HOLD_FILE)

                def ask(q, verdict, s, who=None):           # s seconds on the boot clock after the NOT OK
                    return hf.hold(q, verdict, t + s + (step if s >= 1_000 else 0), folder, who=who,
                                   boot=('boot-1', b + s))[0]
                self.assertEqual(ask('job:3072', 'busy', 0, who='j'), 'busy')
                self.assertEqual(ask('agent:1536', 'busy', 1_000, who='a'), 'busy', 'the clock stepped: written')
                state = read_json(path)
                self.assertEqual(state['busy'], {'job:3072': t + step, 'agent:1536': t + step + 1_000},
                                 'its NOT OK is kept, moved by the step')
                self.assertEqual(state['waiting']['job:3072'], {'j': [t + step, t + step]}, 'its place too')
                self.assertEqual(state['clock'], {'boot': 'boot-1', 'wallMs': t + step + 1_000, 'bootMs': b + 1_000})
                self.assertEqual(ask('job:3072', 'free', 2_000), 'busy', '2 s after its NOT OK: held')
                self.assertEqual(ask('job:3072', 'free', 19_999), 'busy', 'all its 20 s')
                self.assertEqual(ask('job:3072', 'free', 20_000), 'free', 'and no longer')
                self.assertEqual(ask('agent:1536', 'free', 20_999), 'busy')
                self.assertEqual(ask('agent:1536', 'free', 21_000), 'free')
                self.assertEqual(read_json(path)['v'], 1, 'an older kit still reads it')
        folder = os.path.join(self.tmp, 'old')
        os.makedirs(folder, mode=0o700)
        path = os.path.join(folder, hf.HOLD_FILE)

        def put(state):
            with open(path, 'w') as f:
                json.dump(state, f)
            os.chmod(path, 0o600)
        # no boot clock to go by (an older kit's or an empty file, one of another boot, a broken one, none here):
        # another question's NOT OK in the future starts again now like the asked one's, never dropped
        for clock, boot in ((None, ('boot-1', b)), ({'boot': 'boot-0', 'wallMs': t - 60_000, 'bootMs': b - 7_500},
                                                    ('boot-1', b)), ('x', ('boot-1', b)), (None, None)):
            with self.subTest(clock=clock, boot=boot):
                put({'v': 1, 'busy': {'job:3072': t + 7_500}, **({'clock': clock} if clock else {})})
                self.assertEqual(hf.hold('agent:1536', 'busy', t, folder, boot=boot)[0], 'busy')
                self.assertEqual(read_json(path)['busy'], {'job:3072': t, 'agent:1536': t}, 'kept, from now')
                self.assertEqual(hf.hold('job:3072', 'free', t + 19_999, folder)[0], 'busy')
                self.assertEqual(hf.hold('job:3072', 'free', t + 20_000, folder)[0], 'free', 'never past 20 s')
        put({})                                                         # empty: holds as broken, then heals
        now = int(time.time() * 1000)
        self.assertEqual(hf.hold('k:1', 'free', now, folder, boot=('boot-1', b))[0], 'busy')
        self.assertEqual(hf.hold('k:1', 'free', now + 20_000, folder, boot=('boot-1', b + 20_000))[0], 'free')
        for name in os.listdir(folder):
            self.assertFalse(name.endswith('.tmp'), name)

    def test_the_real_hold_clock_is_this_boot_s(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        boot = hf.boot_clock()
        if os.path.exists('/proc/sys/kernel/random/boot_id') and hasattr(time, 'CLOCK_BOOTTIME'):
            with open('/proc/sys/kernel/random/boot_id') as f:
                self.assertEqual(boot[0], f.read().strip())
            self.assertLessEqual(abs(boot[1] - time.clock_gettime(time.CLOCK_BOOTTIME) * 1000), 1_000)
        with mock.patch.dict(os.environ, {'HEAVY_TESTING': ''}):
            self.assertEqual(hf.hold('k:1', 'busy', None, folder)[0], 'busy')
            self.assertEqual(read_json(os.path.join(folder, hf.HOLD_FILE)).get('clock', {}).get('boot'),
                             boot and boot[0], 'a real caller keeps the boot clock with its times')
            self.assertEqual(hf.hold('k:1', 'free', None, folder)[0], 'busy')
        with mock.patch.object(time, 'clock_gettime', side_effect=OSError(22, 'Invalid argument')):
            self.assertIsNone(hf.boot_clock(), 'no boot clock: the wall clock alone, as before')
        with mock.patch.object(hf, 'BOOT_ID', os.path.join(self.tmp, 'none')):
            self.assertIsNone(hf.boot_clock())

    def test_a_broken_hold_file_in_a_folder_that_cannot_be_written_holds_only_its_20_s(self):
        # a hold file that cannot be read fails closed, but when it cannot be written again either it must not hold
        # every later OK for good: it holds HOLD_SECONDS from when it last changed (its ctime), then it is ignored
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        path = os.path.join(folder, hf.HOLD_FILE)
        for bad in ('{broken', '{"busy": {"k:1": 5}}', '{"v": 0, "busy": []}'):    # broken, older formats
            with self.subTest(bad=bad):
                with open(path, 'w') as f:
                    f.write(bad)
                changed = int(os.lstat(path).st_ctime * 1000)
                with mock.patch.object(hf, 'write_cache', side_effect=PermissionError(13, 'Permission denied')):
                    verdict, why, note = hf.hold('k:1', 'free', changed + 5_000, folder)
                    self.assertEqual(verdict, 'busy', 'within its 20 s: held (fails closed)')
                    self.assertIn('cannot be read', why)
                    self.assertIn('was not written', note)
                    self.assertEqual(hf.hold('k:1', 'free', changed + hf.HOLD_SECONDS * 1000, folder)[0], 'free')
                    self.assertEqual(hf.hold('k:1', 'free', changed + 3_600_000, folder)[0], 'free', 'an hour on')
                    self.assertEqual(hf.hold('k:1', 'busy', changed + 3_600_000, folder)[0], 'busy')
        lstat = os.lstat

        real_open = os.open

        def blind(p, *a, **k):                      # it cannot even be looked at: ignored, with a note
            if p in (path, hf.HOLD_FILE):           # by its path, or by its name in the open folder (#951)
                raise PermissionError(13, 'Permission denied', p)
            return lstat(p, *a, **k)

        def closed(p, *a, **k):
            if p in (path, hf.HOLD_FILE):
                raise PermissionError(13, 'denied')
            return real_open(p, *a, **k)
        with mock.patch('os.lstat', blind), mock.patch('os.open', closed), \
                mock.patch.object(hf, '_hold_lock', return_value=(None, None)):
            verdict, why, note = hf.hold('k:1', 'free', int(time.time() * 1000), folder)
        self.assertEqual((verdict, why), ('free', None))
        self.assertIn('ignored', note)

    def test_a_future_hold_time_that_cannot_be_written_again_does_not_hold(self):
        # #981 leftover 4: a time in the future (the clock went back) holds and starts again from now; when the folder
        # cannot be written it never starts again, so it held every OK until the clock came back: an hour back, an
        # hour held. Without a write it cannot be bounded to 20 s, so it does not hold (with a note).
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        path = os.path.join(folder, hf.HOLD_FILE)
        t = 1_000_000_000_000
        for content, before in (('{broken', None),                                      # a broken file's ctime
                                (json.dumps({'v': 1, 'busy': {'k:1': t + 3_600_000}}), t)):  # a kept time
            with self.subTest(content=content):
                with open(path, 'w') as f:
                    f.write(content)
                if content == '{broken':
                    before = int(os.lstat(path).st_ctime * 1000) - 3_600_000
                with mock.patch.object(hf, 'write_cache', side_effect=PermissionError(13, 'Permission denied')):
                    for _ in range(2):                                              # runs again: the same
                        verdict, why, note = hf.hold('k:1', 'free', before, folder)
                        self.assertEqual((verdict, why), ('free', None), note)
                        self.assertIn('in the future', note)
                    self.assertEqual(hf.hold('k:1', 'busy', before, folder)[0], 'busy', 'a NOT OK is still one')
                self.assertEqual(hf.hold('k:1', 'free', before, folder)[0], 'busy', 'written: held, started again')
                with open(path) as f:
                    self.assertEqual(json.load(f)['busy'], {'k:1': before}, 'started again on disk too')
                self.assertEqual(hf.hold('k:1', 'free', before + hf.HOLD_SECONDS * 1000, folder)[0], 'free')

    def test_two_not_oks_at_once_are_both_kept(self):
        # the hold is a read, then a write: without a lock the second caller's write would drop the first's NOT OK
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        read = os.path.join(self.tmp, 'read')
        t = 1_000_000_000_000                       # one fixed time for both: a wall clock that steps back between them
        slow = f"""
import importlib.machinery, importlib.util, os, sys, time
loader = importlib.machinery.SourceFileLoader('hf', {FACTS!r})
hf = importlib.util.module_from_spec(importlib.util.spec_from_loader('hf', loader)); loader.exec_module(hf)
real = hf.write_cache
def slow_write(*a):
    open({read!r}, 'w').close()             # it has read the file and decided: the other caller comes now
    time.sleep(1.5)
    real(*a)
hf.write_cache = slow_write
print(hf.hold('a:1', 'busy', {t}, {folder!r}))
"""
        p = subprocess.Popen([sys.executable, '-I', '-B', '-c', slow], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        deadline = time.monotonic() + 20
        while not os.path.exists(read):
            self.assertLess(time.monotonic(), deadline, 'the slow caller never got to its write')
            time.sleep(0.01)
        # #848: the slow caller holds the lock 1.5 s; the default HOLD_LOCK_SECONDS (2) left 0.5 s for a busy machine
        # to wake this one, and one that gave up went on without the lock and dropped a:1. 60 s: the wait still ends
        # when the lock is let go (~1.5 s), and the slow caller can never hold it that long
        with mock.patch.object(hf, 'HOLD_LOCK_SECONDS', 60):
            verdict, _, note = hf.hold('b:1', 'busy', t, folder)
        self.assertEqual(verdict, 'busy')
        self.assertIsNone(note, 'it waited for the lock')
        self.assertEqual(p.wait(timeout=20), 0)
        with open(os.path.join(folder, hf.HOLD_FILE)) as f:
            self.assertEqual(set(json.load(f)['busy']), {'a:1', 'b:1'}, 'both NOT OKs are kept')

    def test_a_hold_lock_that_stays_taken_never_stops_the_answer(self):
        folder = os.path.join(self.tmp, 'hold')
        os.makedirs(folder, mode=0o700)
        fd = os.open(os.path.join(folder, hf.HOLD_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)              # another caller stopped while it held it (a live one, here)
        t = time.monotonic()
        verdict, why, note = hf.hold('k:1', 'busy', None, folder)
        self.assertLess(time.monotonic() - t, hf.HOLD_LOCK_SECONDS + 2)
        self.assertEqual(verdict, 'busy')
        self.assertIn('held without it', note)

    def test_reservations_line_and_available_after_them(self):
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'2000 {other}/\n')
        code, out, _ = self.cli([T3CAP, '--long', '64'])
        self.assertIn('available=10288MB', out.splitlines()[0])
        self.assertRegex(out.splitlines()[1],
                         r'^reservations: game:2000MB\(using 0,holding 2000,until \d{4}-\d\d-\d\dT\d\d:\d\dZ\)$')
        code, out, _ = self.cli([T3CAP, '64'])      # #1151: the one line says what they hold, still one line
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertIn(' available=10288MB held=2000MB swapfree=', out)
        os.makedirs(other)
        code, out, _ = self.cli([T3CAP, '--long', '64'], cwd=other)
        self.assertRegex(out.splitlines()[1], r'^reservations: game:own\(until \S+\)$')
        self.assertIn('available=12288MB', out.splitlines()[0])
        self.assertNotIn('held=', self.cli([T3CAP, '64'], cwd=other)[1])

    def test_the_one_line_names_each_reservation_with_its_end(self):
        # owner 2026-11-28: a reservation stayed 13 days and nobody was reminded: every answer names it and its end
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'2000 {other}/ until=2099-01-31\n')
        code, out, _ = self.cli([T3CAP, '64'])
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertTrue(out.rstrip().endswith(' reservations=game:2000MB/until-2099-01-31'), out)
        os.makedirs(other)
        self.assertTrue(self.cli([T3CAP, '64'], cwd=other)[1].rstrip().endswith(
            ' reservations=game:own/until-2099-01-31'))
        many = os.path.join(self.tmp, 'many.d')         # another folder: another cache key (5 s), read anew
        os.makedirs(many)
        with open(os.path.join(many, 'many.conf'), 'w') as f:
            f.write(''.join(f'1 {self.tmp}/f{i}/\n' for i in range(10)))
        out = self.cli([T3CAP, '64'], T3_CAPACITY_RESERVE_DIR=many)[1]
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertRegex(out.rstrip(), r' reservations=(many:1MB/until-[^ ,]+,){6}\+4\)?$')   # NOT OK: in (...)

    def test_an_expired_reservation_holds_nothing_and_says_so_on_stderr(self):
        other = os.path.join(self.tmp, 'other')
        path = os.path.join(self.m.reserve, 'game.conf')
        with open(path, 'w') as f:
            f.write(f'2000 {other}/\n')                     # the old format: no until=
        old = time.time() - 8 * 86400
        os.utime(path, (old, old))
        with open(os.devnull, 'w') as f:                    # the usual gate: stdout to /dev/null, stderr still seen
            p = subprocess.run([T3CAP, '64'], stdout=f, stderr=subprocess.PIPE, text=True, timeout=30,
                               cwd=self.work, env=self.m.env(PWD=self.work))
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = [line for line in p.stderr.splitlines() if 'expired' in line]
        self.assertEqual(len(lines), 1, p.stderr)
        self.assertRegex(lines[0], r'^t3-capacity: reservation game\.conf:1 expired: .*delete the line')
        code, out, err = self.cli([T3CAP, '--long', '64'])
        self.assertIn('available=12288MB', out.splitlines()[0])
        self.assertFalse(out.splitlines()[1].startswith('reservations:'), out)
        self.assertIn('reservation game.conf:1 expired', out + err)
        self.assertNotIn('held=', self.cli([T3CAP, '64'])[1])

    def test_reservations_lists_them_as_one_json_object(self):
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'2000 {other}/ until=2026-12-01\nnot a line\n')
        code, out, err = self.cli([T3CAP, '--reservations'], T3_CAPACITY_NOW='2026-11-30T12:00:00+00:00')
        self.assertEqual(code, 0, err)
        self.assertEqual(len(out.splitlines()), 1, out)
        d = json.loads(out)
        self.assertEqual((d['v'], d['dir'], d['at']), (1, self.m.reserve, '2026-11-30T12:00:00+00:00'))
        self.assertEqual([(e['line'], e['state']) for e in d['entries']], [(1, 'active'), (2, 'ignored')])
        self.assertEqual(d['entries'][0]['folderMissing'], True)
        d = json.loads(self.cli([T3CAP, '--reservations'], T3_CAPACITY_NOW='2026-12-02T00:00:00+00:00')[1])
        self.assertEqual(d['entries'][0]['state'], 'expired')
        # the test clock is read only under HEAVY_TESTING=1: a leaked one changes nothing a real caller sees
        d = json.loads(self.cli([T3CAP, '--reservations'], HEAVY_TESTING='', T3_CAPACITY_NOW='2000-01-01')[1])
        self.assertNotEqual(d['at'][:4], '2000')
        self.assertEqual(self.cli([T3CAP, '--reservations'], T3_CAPACITY_NOW='not a time')[0], 1)
        self.assertEqual(self.cli([T3CAP, '--reservations', '64'])[0], 2)
        shutil.rmtree(self.m.reserve)                       # no folder at all: nothing listed, still an answer
        code, out, _ = self.cli([T3CAP, '--reservations'])
        self.assertEqual((code, json.loads(out)['entries']), (0, []))

    def test_two_runs_at_once_read_the_same_reservations(self):
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'2000 {other}/\n')
        env = self.m.env(PWD=self.work)
        procs = [subprocess.Popen([T3CAP, '64'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  cwd=self.work, env=env) for _ in range(4)]
        outs = [p.communicate(timeout=60) for p in procs]
        for p, (out, err) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, err)
            self.assertIn(' held=2000MB ', out)
            self.assertRegex(out.rstrip(), r' reservations=game:2000MB/until-\S+$')
        self.assertEqual(os.listdir(self.m.reserve), ['game.conf'], 'reading never writes there')

    def test_reserved_and_available_count_each_once(self):
        # #923: available= already has the reservations' hold taken off; reserved= is only what agents and jobs may
        # still grow into, so available - reserved counts each once. The agent working in the reserved folder owes
        # its debt there, so the reservation holds the rest
        other = os.path.join(self.tmp, 'other')
        with open(os.path.join(self.m.reserve, 'game.conf'), 'w') as f:
            f.write(f'1536 {other}/\n')
        self.m.process(4001, other, 300)
        self.m.agent('a', 300, pids=(4001,))
        owed = self.cost(WRITER) - 300
        code, out, _ = self.cli([T3CAP, '--long', '64'])
        first, second = out.splitlines()[:2]
        self.assertRegex(first, self.FIRST)
        self.assertIn(f' reserved={owed}MB ', first)
        self.assertIn(f'available={12288 - (1536 - 300 - owed)}MB ', first)
        self.assertRegex(second, re.escape(f'reservations: game:1536MB(using 300,holding {1536 - 300 - owed},owed '
                                           f'{owed},until ') + r'\S+\)$')

    def test_available_counts_every_reservation_even_those_trimmed_from_the_answer(self):
        with open(os.path.join(self.m.reserve, 'many.conf'), 'w') as f:
            for i in range(80):
                f.write(f'10 {self.tmp}/{"long-folder-name-" * 4}{i}\n')
        code, out, _ = self.cli([T3CAP, '--long', '64'])
        self.assertIn('available=11488MB', out.splitlines()[0])

    def test_slow_failing_or_garbled_facts_are_never_ok(self):
        for body in ('exec sleep 60', 'exit 1', 'echo "not json"; exit 0', 'echo \'{"v":1,"free":true}\'; exit 0',
                     'exit 75'):
            with self.subTest(body=body):
                t = time.monotonic()
                code, out, err = self.cli([T3CAP, '--long', '64'], T3_CAPACITY_HEAVY=fake_heavy(self.tmp, body))
                self.assertLess(time.monotonic() - t, hf.ANSWER_SECONDS + 3)
                self.assertEqual(code, 1, out)
                self.assertTrue(out.splitlines()[0].startswith('available=0MB swapfree=0MB'), out)
                self.assertTrue(out.splitlines()[-1].startswith('NOT OK: heavy facts'), out)
                if 'sleep' in body:
                    self.assertIn(f'within {hf.ANSWER_SECONDS} s', out)

    def test_the_slow_facts_are_ended(self):
        mark = os.path.join(self.tmp, 'still-running')
        body = f'(sleep 8; touch {mark}) & exec sleep 60'
        self.assertEqual(self.cli([T3CAP, '--long', '64'], T3_CAPACITY_HEAVY=fake_heavy(self.tmp, body))[0], 1)
        time.sleep(4)
        self.assertFalse(os.path.exists(mark), 'a child of the slow heavy facts kept running')



class OneFile(Case):
    """#1711: sbin/t3-capacity-pack makes t3-capacity one file that runs with no kit next to it (a fork-ci sandbox
    binds it at a fixed path; a runner has no kit installed) and answers as the kit's own t3-capacity does."""

    def setUp(self):
        super().setUp()
        self.cache, self.temp = os.path.join(self.tmp, 'xdg'), os.path.join(self.tmp, 'tmpdir')
        self.kits = os.path.join(self.cache, 't3-capacity-kit')
        os.makedirs(self.temp, mode=0o700)
        self.alone = os.path.join(self.tmp, 'alone', 't3-capacity')
        os.makedirs(os.path.dirname(self.alone))
        p = subprocess.run([os.path.join(KIT, 'sbin', 't3-capacity-pack'), self.alone], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual((p.returncode, os.listdir(os.path.dirname(self.alone))), (0, ['t3-capacity']), p.stderr)

    def run_packed(self, *argv, **env):
        return self.cli([self.alone, *argv], **dict({'XDG_CACHE_HOME': self.cache, 'TMPDIR': self.temp}, **env))

    def kit(self):
        """The one unpacked kit below the cache folder, with nothing beside it."""
        names = os.listdir(self.kits)
        self.assertEqual(len(names), 1, names)
        return os.path.join(self.kits, names[0])

    def test_the_packed_file_answers_as_the_kit_wherever_it_unpacks(self):
        locked = os.path.join(self.tmp, 'locked')
        os.makedirs(locked)
        os.chmod(locked, 0o500)
        for where in (self.cache, locked):               # a cache folder of its own; a home it cannot write
            for argv in (['64'], ['--long', '99999']):
                with self.subTest(where=where, argv=argv):
                    self.assertEqual(self.run_packed(*argv, XDG_CACHE_HOME=where), self.cli([T3CAP] + argv))
        made = os.stat(self.kit()).st_ino
        self.run_packed('64')
        self.assertEqual(os.stat(self.kit()).st_ino, made, 'unpacked once, then reused')
        self.assertEqual(os.listdir(self.temp), [], 'a run without a cache folder leaves nothing behind')

    def test_a_damaged_or_changed_unpacked_copy_is_never_run_and_is_made_again(self):
        # an empty bin/t3-capacity printed nothing and exited 0, which a gate reads as OK, on every later run
        def write(rel, text):
            def change(kit):
                with open(os.path.join(kit, rel), 'w') as f:
                    f.write(text)
            return change

        def linked(kit):
            os.rename(kit, os.path.join(self.tmp, 'moved'))
            os.symlink(os.path.join(self.tmp, 'moved'), kit)
        def refused():
            code, out, err = self.run_packed('9999999')
            self.assertEqual((code, out[:7]), (1, 'NOT OK:'), out + err)
            self.assertIn('9999999', out, 'the kit itself answered')
        for name, change in (
                ('emptied', write('bin/t3-capacity', '')), ('swapped', write('bin/t3-capacity', 'print("OK: x")\n')),
                ('a lib emptied', write('lib/heavy_facts.py', '')), ('a file too many', write('lib/json.py', '')),
                ('one missing', lambda kit: os.unlink(kit + '/lib/kit_load.py')),
                ('not executable', lambda kit: os.chmod(kit + '/bin/heavy', 0o600)),
                ('others can write', lambda kit: os.chmod(kit + '/lib', 0o777)), ('a link in its place', linked)):
            with self.subTest(name):
                self.run_packed('64')
                change(self.kit())
                refused()
                made = os.stat(self.kit()).st_ino
                refused()
                self.assertEqual(os.stat(self.kit()).st_ino, made, 'whole again: reused')

    def test_what_a_killed_run_left_is_never_used_and_goes_with_the_next_unpack(self):
        os.makedirs(os.path.join(self.kits, '.unpack-killed', 'new', 'bin'), mode=0o700)
        os.chmod(self.cache, 0o700), os.chmod(self.kits, 0o700)
        self.assertEqual(self.run_packed('64'), self.cli([T3CAP, '64']))
        self.kit()

    def test_callers_that_unpack_at_once_all_answer_and_leave_one_kit(self):
        env = self.m.env(XDG_CACHE_HOME=self.cache, TMPDIR=self.temp)
        want = self.cli([T3CAP, '--help'])[:2]
        runs = [subprocess.Popen([self.alone, '--help'], stdout=subprocess.PIPE, text=True, env=env) for _ in range(8)]
        for p in runs:
            out = p.communicate(timeout=60)[0]
            self.assertEqual((p.returncode, out), want)
        self.kit()
        shutil.rmtree(self.kits)
        os.makedirs(self.kits, mode=0o700)
        lock = os.open(self.kits, os.O_RDONLY)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)                 # another caller is unpacking: no wait, a temporary folder
        self.assertEqual(self.run_packed('--help')[:2], want)
        self.assertEqual((os.listdir(self.kits), os.listdir(self.temp)), ([], []))

    def test_a_cache_folder_someone_else_could_swap_is_not_used(self):
        self.cache = os.path.join(self.tmp, 'open', 'xdg')
        os.makedirs(os.path.join(self.cache, 't3-capacity-kit'), mode=0o700)
        os.chmod(self.cache, 0o700)
        os.chmod(os.path.dirname(self.cache), 0o777)
        want = self.cli([T3CAP, '64'])
        self.assertEqual(self.run_packed('64'), want)
        self.assertEqual(os.listdir(os.path.join(self.cache, 't3-capacity-kit')), [], 'a folder above it is open')
        self.assertEqual(self.run_packed('64', XDG_CACHE_HOME='cc'), want)
        self.assertFalse(os.path.exists(os.path.join(self.work, 'cc')), 'never one in the work folder')

    def test_a_kit_it_cannot_unpack_or_start_is_not_ok(self):
        one = load_module('one_file', self.alone)
        for name, what, how in (('no folder', one.os, {'mkdir': mock.Mock(side_effect=OSError('full'))}),
                                ('damaged', one, {'FILES': 'AAAA'}), ('not started', one, {})):
            out = io.StringIO()
            with self.subTest(name), mock.patch.multiple(what, **how) if how else contextlib.nullcontext(), \
                    mock.patch.object(one.os, 'execv', side_effect=OSError('no')), contextlib.redirect_stdout(out), \
                    mock.patch.object(tempfile, 'tempdir', None), \
                    mock.patch.dict(os.environ, XDG_CACHE_HOME=self.cache, TMPDIR=self.temp):
                self.assertEqual(one.main(['64']), 1)
                self.assertRegex(out.getvalue(), r'\ANOT OK: .*\n\Z')

    def test_a_stopped_run_removes_its_temporary_folder(self):
        slow = os.path.join(self.tmp, 'slow-heavy')      # a `heavy facts` that is still reading when the stop comes
        with open(slow, 'w') as f:
            f.write(f'#!/bin/sh\n: > {self.tmp}/started\nexec sleep 5\n')
        os.chmod(slow, 0o755)
        p = subprocess.Popen([self.alone, '64'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.m.env(
            XDG_CACHE_HOME='/dev/null', TMPDIR=self.temp, T3_CAPACITY_HEAVY=slow))
        until = time.time() + 30
        while not os.path.exists(os.path.join(self.tmp, 'started')) and time.time() < until:
            time.sleep(0.02)
        self.assertEqual(len(os.listdir(self.temp)), 1)
        p.terminate()
        self.assertNotEqual(p.wait(timeout=30), 0)
        self.assertEqual(os.listdir(self.temp), [])

    def test_the_packer_writes_through_no_link_planted_beside_its_output(self):
        pack = load_module('t3_capacity_pack', os.path.join(KIT, 'sbin', 't3-capacity-pack'))
        out, mine = os.path.join(self.tmp, 'alone', 'new'), os.path.join(self.tmp, 'mine')
        with open(mine, 'w') as f:
            f.write('kept')
        os.symlink(mine, f'{out}.tmp-{os.getpid()}')
        self.assertEqual(pack.main([out]), 0)
        with open(mine) as f:
            self.assertEqual(f.read(), 'kept')
        self.assertEqual((os.path.islink(out), stat.S_IMODE(os.stat(out).st_mode)), (False, 0o755))


class CpuBrake(Case):
    """#1047: memory alone said OK for a build while containers outside heavy kept every core busy. The rule's `cpu`
    brakes one more start of any kind (agents too since #882 S7: their tool children share the cores) on CPU pressure
    or load per core, and holds while the slower avg60 is still high (the hysteresis, kept by the kernel); a machine
    with no CPU PSI or load reading is braked by nothing more than before."""
    CPU = RULE['cpu']

    def cpu(self, some, slow=0):
        self.m.write('/proc/pressure/cpu', f'some avg10={some:.2f} avg60={slow:.2f} avg300=0.00 total=0\n')

    def test_calm_or_no_reading_brakes_nothing(self):
        for setup in (lambda: None, lambda: self.cpu(self.CPU['pressureSomeAvg10Pct'] - 1),
                      lambda: self.m.write('/proc/pressure/cpu', 'broken\n')):
            with self.subTest(setup=setup):
                setup()
                code, d = self.facts('--kind', 'job-build', '--fresh')
                self.assertEqual(code, 0, d)
                self.assertGreater(d['fits']['job-build'], 0)

    def test_pressure_brakes_every_start(self):
        self.cpu(self.CPU['pressureSomeAvg10Pct'])
        code, d = self.facts('--kind', 'job-build')
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn('job-build: cpu pressure', d['reason'])
        self.assertEqual(d['cpu']['pressureSome10'], self.CPU['pressureSomeAvg10Pct'])
        self.assertEqual(d['fits'], {k: 0 for k in RULE['kinds']})
        code, d = self.facts('--kind', WRITER, '--fresh')
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn(f'{WRITER}: cpu pressure', d['reason'])

    def test_the_slow_average_holds_the_brake_until_it_falls(self):
        self.cpu(self.CPU['pressureSomeAvg10Pct'] - 1, self.CPU['pressureSomeAvg60Pct'])
        code, d = self.facts('--kind', WRITER)
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn('some avg60', d['reason'])
        self.cpu(self.CPU['pressureSomeAvg10Pct'] - 1, self.CPU['pressureSomeAvg60Pct'] - 1)
        self.assertEqual(self.facts('--kind', WRITER, '--fresh')[0], 0)

    def test_load_per_core_brakes(self):
        cores = 8
        brake = cores * self.CPU['loadPerCorePercent'] / 100
        self.m.write('/proc/loadavg', f'{brake - 0.5:.2f} 1.00 0.50 2/300 4000\n')
        self.assertEqual(self.facts('--kind', 'job-build')[0], 0)
        self.m.write('/proc/loadavg', f'{brake:.2f} 1.00 0.50 2/300 4000\n')
        code, d = self.facts('--kind', 'job-build', '--fresh')
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn(f'cpu load {brake:g} on 8 cores', d['reason'])

    def test_t3_capacity_says_not_ok(self):
        self.cpu(100)
        code, out, _ = self.cli([T3CAP, '--long', '64'])
        self.assertEqual(code, 1, out)
        self.assertRegex(out.splitlines()[-1], r'^NOT OK: cpu pressure 100% ')
        self.assertEqual(self.cli([T3CAP, '--long', '--kind', WRITER])[0], 1, 'an agent is braked too')

    def test_a_rule_without_cpu_brakes_nothing(self):
        rule = {k: v for k, v in RULE.items() if k != 'cpu'}
        self.assertIsNone(hf.cpu_busy(rule, {'pressureSome10': 100.0, 'hostCores': 8}, 99.0))
        self.assertIsNotNone(hf.cpu_busy(RULE, {'pressureSome10': None, 'hostCores': 8}, 99.0))
        self.assertIsNone(hf.cpu_busy(RULE, {'pressureSome10': None, 'hostCores': None}, 99.0))   # nothing to compare
        self.assertIsNone(hf.cpu_busy(RULE, None, 99.0))

    def test_pressure_decides_over_load(self):
        """Load counts tasks waiting for I/O (a slow disk, a hung network mount): where CPU pressure is read, a calm
        one is not braked by a high load."""
        self.cpu(1)
        self.m.write('/proc/loadavg', '64.00 1.00 0.50 2/300 4000\n')
        code, d = self.facts('--kind', 'job-build')
        self.assertEqual(code, 0, d)

    def test_a_container_reads_its_own_cpu(self):
        """In a container with a CPU limit, its own cgroup's pressure decides, not the host's; without one, the
        host's load is compared with the host's CPUs, not the container's share of them."""
        self.m.write('/sys/fs/cgroup/cpu.max', '200000 100000\n')   # 2 of the host's 8 CPUs
        self.cpu(100)                                                 # the host is busy
        self.m.write('/sys/fs/cgroup/cpu.pressure', 'some avg10=3.00 avg60=0.00 avg300=0.00 total=0\n')
        code, d = self.facts('--kind', 'job-build')
        self.assertEqual(code, 0, d)
        self.assertEqual(d['cpu']['pressureSome10'], 3.0)
        self.m.write('/sys/fs/cgroup/cpu.pressure', 'some avg10=95.00 avg60=0.00 avg300=0.00 total=0\n')
        code, d = self.facts('--kind', 'job-build', '--fresh')
        self.assertEqual(code, hf.EXIT_BUSY, d)
        os.unlink(self.m.root + '/sys/fs/cgroup/cpu.pressure')        # no PSI of its own: the host's load
        self.m.write('/proc/loadavg', '6.00 1.00 0.50 2/300 4000\n')  # 6 on 8 host CPUs: under 150%
        self.assertEqual(self.facts('--kind', 'job-build', '--fresh')[0], 0)


class AgentSlots(Case):
    def hook(self, event, alive, heavy=None, active=False, max_alive=10, t3_state=None, more_env=None):
        q, s, conf = (os.path.join(self.tmp, n) for n in ('q.md', 's.txt', 'c.json'))
        with open(q, 'w') as f:
            f.write('# Q\n## Ready\n- #1 a\n- #2 b\n## Waiting\n- #3 c\n')
        with open(s, 'w') as f:
            f.write('# orchestrators\nORCH\n')
        with open(conf, 'w') as f:
            json.dump(dict({'sessions_file': s, 'queue': q, 'max_alive': max_alive},
                           **({'t3_server_state': t3_state} if t3_state else {})), f)
        env = self.m.env(AGENT_SLOTS_CONFIG=conf, AGENT_SLOTS_ALIVE=str(alive), PWD=self.work)
        env.pop('T3CODE_HOME', None)                                # the T3 running these tests is not the hook's
        env.update(more_env or {})
        if heavy:
            env['AGENT_SLOTS_HEAVY'] = heavy
        p = subprocess.run([SLOTS], input=json.dumps({'hook_event_name': event, 'session_id': 'ORCH',
                                                      'stop_hook_active': active}),
                           capture_output=True, text=True, timeout=30, env=env, cwd=self.work)
        self.assertEqual(p.returncode, 0)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def test_free_is_what_both_the_process_limit_and_the_machine_allow(self):
        fits = self.facts('--kind', WRITER)[1]['fits'][WRITER]
        msg = self.hook('UserPromptSubmit', 2)['hookSpecificOutput']['additionalContext']
        self.assertIn(f'2/10 claude processes alive, {min(8, fits)} free (machine fits {fits} more {WRITER})', msg)
        self.assertEqual(self.hook('Stop', 2)['decision'], 'block')
        self.assertIsNone(self.hook('Stop', 2, active=True))
        self.assertIsNone(self.hook('Stop', 10))
        for i in range(40):                         # the machine is full of writers: no slot, even with 8 processes
            self.m.agent(f'w{i}', 0)
        os.unlink(self.m.cache)
        msg = self.hook('UserPromptSubmit', 2)['hookSpecificOutput']['additionalContext']
        self.assertIn('0 free (machine fits 0 more', msg)
        self.assertIsNone(self.hook('Stop', 2))

    def fits(self, n):
        """A heavy whose `facts` answers free/v1 with `n` more agent-writers fitting (no /proc needed)."""
        return fake_heavy(self.tmp, 'printf \'{"v":1,"free":true,"at":"%s","kind":"%s","fits":{"%s":%d}}\' '
                          f'"$(date -u +%Y-%m-%dT%H:%M:%SZ)" {WRITER} {WRITER} {n}')

    def t3(self, slots, pid=4242, file_pid=None, age=0, runtime=True):
        """A T3 home (#849): server-runtime.json for `pid` and the server's agent-slots.json beside it; the path
        a t3_server_state names."""
        home = os.path.join(self.tmp, 't3-home', 'userdata')
        os.makedirs(home, exist_ok=True)
        state, count = os.path.join(home, 'server-runtime.json'), os.path.join(home, 'agent-slots.json')
        for path in (state, count):
            if os.path.lexists(path):
                os.unlink(path)
        if runtime:
            with open(state, 'w') as f:
                json.dump({'version': 1, 'pid': pid, 'host': '127.0.0.1', 'port': 3773}, f)
        written = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)
        with open(count, 'w') as f:
            json.dump({'version': 1, 'pid': pid if file_pid is None else file_pid,
                       'writtenAt': written.strftime('%Y-%m-%dT%H:%M:%S.000Z'), 'slots': slots}, f)
        return state

    def context(self, alive, heavy, **kw):
        return self.hook('UserPromptSubmit', alive, heavy, **kw)['hookSpecificOutput']['additionalContext']

    def test_the_count_is_t3s_slot_gate_when_t3_server_state_names_it(self):
        heavy = self.fits(5)
        state = self.t3({'used': 2, 'max': 4})
        msg = self.context(9, heavy, t3_state=state)                # processes would say 1 free
        self.assertIn(f"Agent slots: 2/4 taken in T3's slot gate, 2 free (machine fits 5 more {WRITER})", msg)
        self.assertEqual(self.hook('Stop', 9, heavy, t3_state=state)['decision'], 'block')
        self.t3({'used': 4, 'max': 4})                              # full in T3: a stop passes, whatever pgrep says
        self.assertIsNone(self.hook('Stop', 0, heavy, t3_state=state))

    def test_without_t3_server_state_the_count_is_this_machines_t3s(self):
        # #849 S3: nothing names the T3 home; the hook reads T3's own ($T3CODE_HOME, else ~/.t3), and with neither
        # it counts processes and says nothing more
        heavy = self.fits(5)
        home = os.path.dirname(os.path.dirname(self.t3({'used': 2, 'max': 4})))
        msg = self.context(9, heavy, more_env={'T3CODE_HOME': home})
        self.assertIn("Agent slots: 2/4 taken in T3's slot gate, 2 free", msg)
        os.rename(home, os.path.join(self.m.home, '.t3'))           # ~/.t3: the server's default home
        self.assertIn("Agent slots: 2/4 taken in T3's slot gate, 2 free", self.context(9, heavy))
        shutil.rmtree(os.path.join(self.m.home, '.t3'))
        self.assertIn('Agent slots: 9/10 claude processes alive, 1 free (machine fits', self.context(9, heavy))

    def test_a_finished_or_crashed_child_frees_its_slot_with_the_servers_next_count(self):
        heavy = self.fits(5)
        state = self.t3({'used': 4, 'max': 4})
        self.assertIsNone(self.hook('Stop', 9, heavy, t3_state=state))
        self.t3({'used': 3, 'max': 4})                              # the gate no longer counts the child
        self.assertIn("3/4 taken in T3's slot gate, 1 free", self.context(9, heavy, t3_state=state))
        self.assertEqual(self.hook('Stop', 9, heavy, t3_state=state)['decision'], 'block')

    def test_the_machine_still_limits_t3s_count_and_no_t3_limit_uses_max_alive(self):
        state = self.t3({'used': 1, 'max': 10})
        self.assertIn("1/10 taken in T3's slot gate, 1 free (machine fits 1 more", self.context(0, self.fits(1),
                                                                                                t3_state=state))
        self.t3({'used': 1, 'max': None})
        self.assertIn("1/4 taken in T3's slot gate (no machine limit there; max_alive here), 3 free",
                      self.context(0, self.fits(5), max_alive=4, t3_state=state))
        # #882 S7: no max_alive (the default) is no count of its own: the machine's fits decide, past the old 10
        self.assertIn("1 taken in T3's slot gate (no machine limit there; the machine decides), 14 free",
                      self.context(0, self.fits(14), max_alive=None, t3_state=state))
        self.assertIn('12 claude processes alive, 3 free', self.context(12, self.fits(3), max_alive=None))

    def test_a_count_it_cannot_trust_falls_back_to_processes_and_says_why(self):
        heavy = self.fits(5)
        for label, kw, why in (('no server', dict(runtime=False), 'T3 is not running (no server-runtime.json)'),
                               ('another process', dict(file_pid=99), 'agent-slots.json is from another T3 process'),
                               ('stale', dict(age=600), 'agent-slots.json is stale (60'),   # 600 or 601 s
                               ('slots off', dict(slots=None), "T3's agent slots are off, or it could not count")):
            with self.subTest(label):
                state = self.t3(**dict({'slots': {'used': 1, 'max': 6}}, **kw))
                msg = self.context(3, heavy, t3_state=state)
                self.assertIn(f"Agent slots: 3/10 claude processes alive (T3's slot count not read: {why}", msg)
                self.assertIn(', 5 free (machine fits 5 more', msg)

    def test_facts_that_do_not_answer_give_no_slot(self):
        for body in ('exit 1', 'exec sleep 60'):
            with self.subTest(body=body):
                heavy = fake_heavy(self.tmp, body)
                msg = self.hook('UserPromptSubmit', 2, heavy)['hookSpecificOutput']['additionalContext']
                self.assertIn('0 free (machine: no answer', msg)
                self.assertIsNone(self.hook('Stop', 2, heavy))

    def test_other_sessions_and_a_broken_config_are_left_alone(self):
        p = subprocess.run([SLOTS], input='not json', capture_output=True, text=True, timeout=30,
                           env=self.m.env(AGENT_SLOTS_CONFIG=os.path.join(self.tmp, 'none.json')))
        self.assertEqual((p.returncode, p.stdout), (0, ''))


class TestOnlySettings(Case):
    """#800: the test-only settings change nothing unless HEAVY_TESTING=1 is set too, so one that leaks into a real
    caller's environment never fakes its machine or its answer."""

    def test_the_fake_machine_needs_the_test_flag(self):
        env = dict(self.m.env())
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_module('heavy_facts_flag', FACTS).ROOT, self.m.root)
        del env['HEAVY_TESTING']
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_module('heavy_facts_noflag', FACTS).ROOT, '')
            self.assertIsNone(hf.test_env('HEAVY_FACTS_ROOT'))
        with mock.patch.dict(os.environ, dict(env, HEAVY_TESTING='yes'), clear=True):
            self.assertIsNone(hf.test_env('HEAVY_FACTS_ROOT'), 'only "1" turns it on')

    def test_heavy_s_own_start_asks_for_a_fresh_reading(self):
        # #866: heavy's start check must count a job admitted a second ago, so it never takes the 5 s cache
        marker = os.path.join(self.tmp, 'argv')
        fake = fake_heavy(self.tmp, f'echo "$@" > {marker}; exit 75')
        self.assertEqual(hf.ask(fake, 'build', 64, fresh=True)[0], 'unavailable')
        with open(marker) as f:
            self.assertEqual(f.read().split(), ['facts', '--kind', 'build', '--mb', '64', '--fresh'])
        hf.ask(fake)
        with open(marker) as f:
            self.assertEqual(f.read().split(), ['facts'])

    def test_the_callers_fake_heavy_and_process_count_need_the_test_flag(self):
        marker = os.path.join(self.tmp, 'fake-ran')
        fake = fake_heavy(self.tmp, f'touch {marker}; echo garbled; exit 0')
        env = {k: v for k, v in self.m.env(T3_CAPACITY_HEAVY=fake, AGENT_SLOTS_HEAVY=fake, AGENT_SLOTS_ALIVE='x',
                                           PWD=self.work).items() if k != 'HEAVY_TESTING'}
        conf = os.path.join(self.tmp, 'c.json')
        sessions = os.path.join(self.tmp, 's.txt')
        with open(sessions, 'w') as f:
            f.write('ORCH\n')
        with open(conf, 'w') as f:
            json.dump({'sessions_file': sessions, 'queue': os.path.join(self.tmp, 'none.md')}, f)
        p = subprocess.run([T3CAP, '--long', '64'], capture_output=True, text=True, timeout=30, env=env, cwd=self.work)
        self.assertNotIn('garbled', p.stdout + p.stderr)
        p = subprocess.run([SLOTS], input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 'ORCH'}),
                           capture_output=True, text=True, timeout=30, env=dict(env, AGENT_SLOTS_CONFIG=conf),
                           cwd=self.work)
        self.assertEqual(p.returncode, 0)
        self.assertIn('Agent slots:', p.stdout, 'AGENT_SLOTS_ALIVE=x is not read, so it cannot break the count')
        self.assertFalse(os.path.exists(marker), 'neither caller ran the fake heavy without HEAVY_TESTING=1')


class Kinds(Case):
    """Every heavy ticket is a job: a kind the rule does not know (tsc, gradle, a project's own) is the rule's
    unknownKinds.job, never an agent."""
    JOB = RULE['unknownKinds']['job']

    def job_fits(self, d):
        return {k: v for k, v in d['fits'].items() if RULE['kinds'][k]['group'] == 'job'}

    def test_unknown_kinds_at_the_job_ceiling_leave_no_job_free(self):
        ceiling = RULE['ceilings']['job']
        for _ in range(ceiling):
            self.m.job('tsc', 64, demand_mb=10)
        code, d = self.facts('--kind', 'build')
        self.assertEqual((code, d['free'], d['kind']), (75, False, 'job-build'))
        self.assertIn('ceiling', d['reason'])
        self.assertEqual(d['queue'], {'running': ceiling, 'waiting': 0, 'agents': 0})
        self.assertEqual(d['memory']['owedMb'], ceiling * (self.cost(self.JOB) - 10), 'the growth they still owe')
        self.assertEqual(set(self.job_fits(d).values()), {0})
        self.assertEqual(self.facts('--kind', 'gradle')[0], 75)

    def test_one_unknown_kind_owes_the_job_default_not_a_writer(self):
        self.assertNotEqual(self.cost(self.JOB), self.cost(WRITER))
        for kind in ('tsc', 'gradle', 'my-project.kind'):
            with self.subTest(kind=kind):
                for name in os.listdir(os.path.join(self.m.queue, 'heavy.slice')):
                    os.unlink(os.path.join(self.m.queue, 'heavy.slice', name))
                self.m.job(kind, 64, demand_mb=10)
                code, d = self.facts('--kind', kind, '--fresh')
                self.assertEqual((code, d['kind'], d['queue']['running']), (0, self.JOB, 1))
                self.assertEqual(d['memory']['owedMb'], self.cost(self.JOB) - 10)

    def test_plain_heavy_jobs_with_no_ticket_are_counted_from_the_slice(self):
        # a plain `heavy <cmd>` takes no ticket: its scope in this user's heavy slice is the only sign of it. Five of
        # them must not read as an idle machine; a scope a live ticket names is counted once, from its ticket
        box = MANAGER + '/heavy.slice'
        for i in range(5):
            self.m.write(f'{box}/heavy-plain{i}-0a1b2c3d.scope/memory.stat', f'anon {10 * MB}\nshmem 0\n')
        self.m.job('test', 64, demand_mb=10)                 # its scope run-j1.scope: named by its ticket
        os.makedirs(self.m.root + box + '/heavy-gone-0a1b2c3d.scope')      # ended: no memory.stat
        code, d = self.facts('--kind', 'build')
        self.assertEqual(code, 75, d)
        self.assertFalse(d['free'])
        self.assertIn('cores', d['reason'], 'their cores are counted')
        self.assertEqual(d['queue'], {'running': 6, 'waiting': 0, 'agents': 0})
        self.assertEqual(d['memory']['owedMb'], 5 * (self.cost(self.JOB) - 10) + self.cost('job-test') - 10)

    def test_an_admitted_plain_job_counts_once_before_during_and_after_its_scope_is_made(self):
        # #3367: until systemd has made its scope, only the note its heavy holds says a plain job runs
        hq = hf.kit_load.load('heavy_queue', 'lib/heavy_queue.py', hf.__file__)
        queue, scope = os.path.join(self.m.queue, 'heavy.slice'), 'heavy-sh-0a1b2c3d.scope'
        folder = f'{MANAGER}/heavy.slice/{scope}'

        def ask():
            d = self.facts('--mb', '64', '--fresh')[1]
            return d['queue']['running'], d['memory']['owedMb']
        whole = (1, self.cost(self.JOB))
        self.assertEqual(ask(), (0, 0))
        note = hq.Starting(queue, scope)
        self.assertEqual(ask(), whole, 'no scope yet')
        os.makedirs(self.m.root + folder)
        self.assertEqual(ask(), whole, 'the scope has no memory.stat yet')
        self.m.write(folder + '/memory.stat', f'anon {10 * MB}\nshmem 0\n')
        self.assertEqual(ask(), (1, self.cost(self.JOB) - 10), 'the scope and the note: one job')
        note.end()
        note.end()
        self.assertEqual(ask(), (1, self.cost(self.JOB) - 10))
        self.assertEqual(os.listdir(queue), [])

    def test_the_note_of_a_killed_heavy_counts_for_nothing_and_the_next_job_deletes_it(self):
        hq = hf.kit_load.load('heavy_queue', 'lib/heavy_queue.py', hf.__file__)
        queue = os.path.join(self.m.queue, 'heavy.slice')
        for name in ('s-heavy-dead-0a1b2c3d.scope', 's-heavy-half-0a1b2c3d.scope.new'):     # killed while starting
            open(os.path.join(queue, name), 'w').close()
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['queue']['running'], 0)
        one, two = (hq.Starting(queue, f'heavy-{n}-0a1b2c3d.scope') for n in ('one', 'two'))
        self.assertEqual(sorted(os.listdir(queue)), ['s-heavy-one-0a1b2c3d.scope', 's-heavy-two-0a1b2c3d.scope'])
        self.assertEqual(self.facts('--mb', '64', '--fresh')[1]['queue']['running'], 2)
        one.end(), two.end()

    def test_with_a_kind_the_rule_alone_decides_even_for_a_declared_size(self):
        # the queue asks `heavy facts --kind K --mb N`: free is exactly the rule's admit, with no stricter check of
        # its own. Free here is 12288 - 1639 = 10649; a build declaring 10700 does not fit it, but it is the first
        # job and leaves 12288 - 10700 = 1588 MB, above the severe line (50 % of the margin): the job floor admits it
        code, d = self.facts('--kind', 'build', '--mb', '10700')
        self.assertEqual((code, d['free'], d['memory']['freeMb'], d['memory']['costMb']), (0, True, 10649, 10700))
        self.m.job('test', 64, demand_mb=64)                # one job runs: no floor left, the budget refuses
        code, d = self.facts('--kind', 'build', '--mb', '10700', '--fresh')
        self.assertEqual((code, d['free']), (75, False))
        self.assertIn('budget', d['reason'])

    def test_a_known_job_kind_keeps_its_own_cost(self):
        self.m.job('test', 64, demand_mb=10)
        self.m.job('job-typecheck', self.cost('job-typecheck'), demand_mb=10)
        d = self.facts('--kind', 'build')[1]
        self.assertEqual(d['memory']['owedMb'], self.cost('job-test') + self.cost('job-typecheck') - 20)

    def test_a_job_owes_heavy_s_reservation_when_that_is_more_than_its_kind_s_cost(self):
        # #800: heavy reserved 5000 MB for this test job (its --mb, or the kind's learned peak): the job owes that,
        # not job-test's start cost; so does a job of a kind the rule does not know
        self.m.job('test', 5000, demand_mb=10)
        self.m.job('tsc', self.cost(self.JOB) + 1000, demand_mb=10)
        d = self.facts('--kind', 'build')[1]
        self.assertEqual(d['memory']['owedMb'], 5000 - 10 + self.cost(self.JOB) + 1000 - 10)
        code, d = self.facts('--kind', 'test', '--mb', '6000', '--fresh')
        self.assertEqual(d['memory']['costMb'], 6000, 'an ask that declares more costs that much')

    def test_dotted_sub_kinds_resolve_to_their_base_job_kind_with_separate_peaks(self):
        # A.B resolves to the job rule kind of A (never unknownKinds.job when A/job-A is known), and each sub-kind
        # keeps its own peak history without inheriting its base kind's or a sibling sub-kind's peak.
        state = os.path.join(self.m.home, '.local', 'state', 'heavy')
        os.makedirs(state)
        with open(os.path.join(state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'test': [1718], 'test.light': [386], 'test.heavy': [1718],
                                         'default': [4600], 'nosuch.big': [6000], 'nosuch.tiny': [3200],
                                         'build': [4100], 'build.small': [1500],
                                         'other.corrupt': [10 ** 400]}}, f)
        light_mb = self.cost('job-test')
        heavy_mb = hq.reservation('test.heavy', light_mb, state, out=lambda m: None)[0]
        default_mb = hq.reservation('default', self.cost(self.JOB), state, out=lambda m: None)[0]
        nosuch_big_mb = hq.reservation('nosuch.big', self.cost(self.JOB), state, out=lambda m: None)[0]
        build_small_mb = self.cost('job-build')
        build_learned_mb = hq.reservation('build', build_small_mb, state, out=lambda m: None)[0]
        self.assertGreater(heavy_mb, light_mb)
        self.assertGreater(default_mb, self.cost(self.JOB))
        self.assertGreater(nosuch_big_mb, default_mb)
        self.assertGreater(build_learned_mb, build_small_mb)

        # Dotted sub-kinds map to job-test (multi-dot and job-prefixed too); unknown/agent/malformed fail safe and
        # keep the learned job-default floor (matching flat unknown kinds); corrupt unused peaks do not break queries.
        for name, want_kind, want_mb in (
                ('test.light', 'job-test', light_mb),
                ('test.unit.fast', 'job-test', light_mb),
                ('job-test.unit', 'job-test', light_mb),
                ('test.heavy', 'job-test', heavy_mb),
                ('test', 'job-test', heavy_mb),
                ('nosuch', self.JOB, default_mb),
                ('nosuch.sub', self.JOB, default_mb),
                ('nosuch.tiny', self.JOB, default_mb),
                ('nosuch.big', self.JOB, nosuch_big_mb),
                ('agent-writer.sub', self.JOB, default_mb)):
            with self.subTest(ask=name):
                code, d = self.facts('--kind', name, '--fresh')
                self.assertEqual((code, d['kind'], d['memory']['costMb']), (0, want_kind, want_mb))

        # Running test.light owes its own cost (not flat test's or test.heavy's), even when test.heavy asks.
        self.m.job('test.light', light_mb, demand_mb=100)
        code, d = self.facts('--kind', 'test.heavy', '--fresh')
        self.assertEqual((code, d['kind'], d['memory']['costMb'], d['memory']['owedMb']),
                         (0, 'job-test', heavy_mb, light_mb - 100))
        code, d = self.facts('--kind', 'test.light', '--mb', str(light_mb), '--fresh')
        self.assertEqual((code, d['kind'], d['memory']['costMb'], d['memory']['owedMb']),
                         (0, 'job-test', light_mb, light_mb - 100))

        # No kind limit (#882 S7): a second sub-kind of job-typecheck waits for memory alone, which owes the first's debt.
        self.m.job('typecheck.a', self.cost('job-typecheck'), demand_mb=10)
        code, d = self.facts('--kind', 'typecheck.b', '--fresh')
        self.assertEqual((d['kind'], d['memory']['owedMb'] - (light_mb - 100)), ('job-typecheck',
                                                                                   self.cost('job-typecheck') - 10))

        # Running build.small keeps its own live debt on agent-writer asks while flat build's peak still caps writers.
        for name in os.listdir(os.path.join(self.m.queue, 'heavy.slice')):
            os.unlink(os.path.join(self.m.queue, 'heavy.slice', name))
        for name in os.listdir(self.m.root + MANAGER + '/heavy.slice'):
            if name.endswith('.scope'):
                shutil.rmtree(os.path.join(self.m.root + MANAGER + '/heavy.slice', name))
        self.m.job('build.small', build_small_mb, demand_mb=100)
        plain_d = self.facts('--mb', '64', '--fresh')[1]
        writer_d = self.facts('--kind', 'agent-writer', '--fresh')[1]
        self.assertEqual(plain_d['memory']['owedMb'], build_small_mb - 100)
        self.assertEqual(writer_d['memory']['owedMb'], build_small_mb - 100)
        # With 16 cores and 10 GB available: no writers cap (#882 S7), memory alone: more writers fit than the old cap
        # of 2 (1 learned flat build of 4736 MB), and build.small keeps its own lower live debt (1948 MB).
        self.m.write('/sys/devices/system/cpu/online', '0-15\n')
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 10000))
        tight_d = self.facts('--kind', 'agent-writer', '--fresh')[1]
        self.assertEqual(tight_d['memory']['owedMb'], build_small_mb - 100)
        self.assertGreater(tight_d['fits']['agent-writer'], 2)
        self.m.write('/sys/devices/system/cpu/online', '0-7\n')
        self.m.write('/proc/meminfo', self.m.meminfo(16384, 12288))

        # Invalid dotted names are refused on the CLI, and a malformed ticket on disk fails closed to unknownKinds.job.
        for bad in ('.test', 'test.', 'test..a', 'test.-a'):
            with self.subTest(bad_cli=bad):
                self.assertEqual(self.facts('--kind', bad)[0], 2)
        for name in os.listdir(os.path.join(self.m.queue, 'heavy.slice')):
            os.unlink(os.path.join(self.m.queue, 'heavy.slice', name))
        for name in os.listdir(self.m.root + MANAGER + '/heavy.slice'):
            if name.endswith('.scope'):
                shutil.rmtree(os.path.join(self.m.root + MANAGER + '/heavy.slice', name))
        self.m.job('test.', 64, demand_mb=10)
        self.m.job('test..a', 64, demand_mb=10)
        d = self.facts('--kind', 'build', '--fresh')[1]
        self.assertEqual(d['memory']['owedMb'], 2 * (default_mb - 10))

        # Exact/longest configured dotted job kind wins over the shorter base prefix.
        custom = dict(RULE, kinds=dict(RULE['kinds'], **{'job-test.gpu': {'group': 'job', 'startMb': 1536, 'startCentiCores': 170}}))
        self.assertEqual(hf.ask_kind(custom, 'test.gpu'), 'job-test.gpu')
        self.assertEqual(hf.ticket_kind(custom, 'test.gpu.fast'), 'job-test.gpu')
        self.assertEqual(hf.ticket_kind(custom, 'test.cpu'), 'job-test')


class OtherUsers(Case):
    """A caller running as another user (a CI runner) sees this user's work, and the other way round."""

    def test_other_users_jobs_and_agents_are_counted(self):
        idle = self.facts('--kind', 'build')[1]
        self.m.write(OTHER + '/heavy.slice/run-x1.scope/memory.stat', f'anon {10 * MB}\nshmem 0\n')
        self.m.write(OTHER + '/heavy.slice/memory.pressure', CALM)
        self.m.write(OTHER + '/app.slice/app-t3code.slice/t3code-z-1.scope/memory.stat', f'anon {10 * MB}\nshmem 0\n')
        # #800: any scope right below an app-t3code slice is an agent, whatever its name
        self.m.write(OTHER + '/app.slice/app-t3code.slice/other.scope/memory.stat', 'anon 0\nshmem 0\n')
        os.makedirs(self.m.root + OTHER + '/heavy.slice/run-gone.scope')          # ended: no memory.stat
        code, d = self.facts('--kind', 'build', '--fresh')
        self.assertEqual(d['queue'], {'running': 1, 'waiting': 0, 'agents': 2})
        self.assertEqual(d['memory']['owedMb'],
                         self.cost(RULE['unknownKinds']['job']) - 10 + self.cost(WRITER) - 10 + self.cost(WRITER))
        self.assertTrue(any(n.startswith('other users: 1 heavy job(s), 2 agent(s)') for n in d['notes']))
        self.assertLess(d['fits']['job-build'], idle['fits']['job-build'])
        for i in range(2, RULE['ceilings']['job'] + 1):
            self.m.write(OTHER + f'/heavy.slice/run-x{i}.scope/memory.stat', 'anon 0\nshmem 0\n')
        code, d = self.facts('--kind', 'build', '--fresh')
        self.assertEqual((code, d['queue']['running']), (75, RULE['ceilings']['job']))
        self.assertIn('ceiling', d['reason'])

    def test_a_user_folder_that_cannot_be_listed_is_never_free(self):
        box = self.m.root + OTHER + '/heavy.slice'
        os.makedirs(box)
        listdir = os.listdir

        def refused(path='.'):                      # as a folder of mode 0 for a user who is not root
            if path == box:
                raise PermissionError(13, 'Permission denied', path)
            return listdir(path)
        with mock.patch('os.listdir', refused):
            code, d = self.facts('--kind', WRITER)
        self.assertEqual((code, d['tier'], set(d['fits'].values())), (75, 'basic', {0}))
        self.assertTrue(any('cannot be listed' in n for n in d['notes']))

    def test_strange_names_under_user_slice_are_skipped(self):
        for name in ('user-x.slice', 'user-1.slice.bak', 'session.slice'):
            self.m.write(f'/sys/fs/cgroup/user.slice/{name}/user@1.service/heavy.slice/run-a.scope/memory.stat',
                         'anon 0\nshmem 0\n')
        self.assertEqual(self.facts('--kind', 'build')[1]['queue']['running'], 0)


class MacOS(Case):
    """macOS (no cgroups, no PSI): the system's own tools answer (vm_stat, the OS pressure level, ps -E for T3's
    agents) in the macos tier; any of them that gives no answer (fails, or hangs past its 2 s) is Basic, never free."""

    VM_STAT = ('Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free:  100000.\n'
               'Pages active:  300000.\nPages inactive:  200000.\nPages speculative:  10000.\n')
    PS = (f'  101 {UID} 204800 01:00:00 /opt/claude --resume HOME=/h T3CODE_THREAD_ID=thread-1 PATH=/bin\n'
          f'  102 {UID} 102400 00:01 node test.js T3CODE_THREAD_ID=thread-1\n'
          f'  103 {UID} 51200 02:00 codex app-server T3CODE_THREAD_ID=thread-2\n'
          f'  104 {UID + 1} 999999 claude T3CODE_THREAD_ID=thread-3\n'          # another user's: not seen
          f'  105 {UID} 400000 /Applications/Browser\n'                          # not an agent
          f"  106 {UID} 3000 grep -o T3CODE_THREAD_ID=[^ ]*\n"                  # names it only: not an agent
          '  garbled line\n')

    def mac(self, load=(1.5, 1.0, 0.5), cores=8, **answers):
        """In-process heavy facts on a fake Mac (no /proc, no /sys) whose tools give `answers` (None: no answer)."""
        tools = dict({'/usr/bin/vm_stat': self.VM_STAT, '/usr/sbin/sysctl': '1\n', hf.PS: self.PS}, **answers)

        class Mac(hf.rd.RealHost):
            def __init__(self, root=''):
                super().__init__(root)
                self.platform = 'darwin'

            def read_file(self, path, limit=1 << 20):
                if path.startswith(('/proc/', '/sys/')):
                    return {'error': 'missing'}
                return super().read_file(path, limit)

            def run(self, file, args):
                return tools[file]

            @staticmethod
            def total_mem_bytes():
                return 16 << 30

            def cpu_count(self):
                return cores

            def load_avg(self):
                return load
        with mock.patch.object(hf.rd, 'RealHost', Mac):
            return self.facts('--kind', WRITER, '--fresh')

    def test_its_own_tools_answer_in_the_macos_tier(self):
        code, d = self.mac()
        self.assertEqual((code, d['free'], d['tier'], d['level']), (0, True, 'macos', 'ok'), d)
        self.assertEqual(d['memory']['availableMb'], 310000 * 16384 // MB)
        self.assertEqual(d['queue']['agents'], 2)                   # one per thread, this user's only
        self.assertEqual(d['memory']['owedMb'], self.owed(300, 50))
        self.assertEqual((d['cpu']['cores'], d['cpu']['load1']), (8, 1.5))
        self.assertIn(hf.MACOS_WHY, d['notes'])
        code, d = self.mac(load=(0.0, 0.0, 0.0))                    # real zero load is calm, not missing
        self.assertEqual((code, d['free'], d['cpu']['load1']), (0, True, 0.0), d)
        brake = 8 * RULE['cpu']['loadPerCorePercent'] / 100
        code, d = self.mac(load=(brake - 0.5, 1.0, 0.5))
        self.assertEqual((code, d['free'], d['cpu']['load1']), (0, True, brake - 0.5), d)
        code, d = self.mac(load=(brake, 1.0, 0.5))                  # CPU brake fires on macOS (#2661)
        self.assertEqual((code, d['free'], d['tier'], set(d['fits'].values())), (75, False, 'macos', {0}), d)
        self.assertEqual(d['cpu']['load1'], brake)
        self.assertIn(f'cpu load {brake:g} on 8 cores', d['reason'])
        code, d = self.mac(**{'/usr/sbin/sysctl': '4\n'})           # the OS says critical
        self.assertEqual((code, d['tier'], d['level']), (75, 'macos', 'severe'))

    def test_a_tool_without_an_answer_is_never_free(self):
        for tool, answer in (('/usr/bin/vm_stat', None), ('/usr/sbin/sysctl', None), ('/usr/sbin/sysctl', 'x\n'),
                             (hf.PS, None), (hf.PS, 'garbled\n')):
            code, d = self.mac(**{tool: answer})
            self.assertEqual((code, d['free'], d['tier'], set(d['fits'].values())), (75, False, 'basic', {0}),
                             f'{tool}: {answer!r}')
        for bad_load in (None, (), (float('nan'), 0.0, 0.0), (float('inf'), 0.0, 0.0), (-1.0, 0.0, 0.0),
                         (True, 0.0, 0.0), ('1.5', 0.0, 0.0)):
            code, d = self.mac(load=bad_load)
            self.assertEqual((code, d['free'], d['tier'], set(d['fits'].values()), d['cpu']['load1']),
                             (75, False, 'basic', {0}, None), f'load: {bad_load!r}')
        for bad_cores in (None, 0, -4, True):
            code, d = self.mac(cores=bad_cores)
            self.assertEqual((code, d['free'], d['tier'], set(d['fits'].values())),
                             (75, False, 'basic', {0}), f'cores: {bad_cores!r}')

    def test_without_proc_loadavg_uses_os_getloadavg_and_host_cores(self):
        # #2661: a machine without /proc/loadavg or /sys/devices/system/cpu/online reads os.getloadavg() and
        # host.cpu_count(); unreadable or broken /proc/loadavg never falls back and failed os.getloadavg() is None.
        host = hf.rd.RealHost('')
        host.read_file = lambda path, limit=1 << 20: {'error': 'missing'}
        host.cpu_count = lambda: 6
        with mock.patch.object(os, 'getloadavg', return_value=(3.25, 2.0, 1.0)) as mocked:
            self.assertEqual(hf.load1(host), 3.25)
            self.assertEqual(hf.cpu_reading(host), {'pressureSome10': None, 'pressureSome60': None, 'hostCores': 6})
            self.assertEqual(mocked.call_count, 1)
        with mock.patch.object(os, 'getloadavg', side_effect=OSError('unavailable')):
            self.assertIsNone(hf.load1(host))
        host.platform = 'linux'
        for bad in ({'error': 'unreadable'}, {'text': 'broken\n'}, {'text': 'nan 1.0 0.5\n'}, {'text': '-1.0 1.0 0.5\n'}):
            host.read_file = lambda path, limit=1 << 20, b=bad: b
            with mock.patch.object(os, 'getloadavg', return_value=(0.5, 0.5, 0.5)) as mocked:
                self.assertIsNone(hf.load1(host), bad)
                self.assertEqual(mocked.call_count, 0, bad)
        # Old kit cache (v-1, macOS with load1=None, hostCores=None) is never reused as fresh and carries elevated.
        code, d = self.mac(load=(2.0, 1.0, 0.5))
        self.assertEqual(code, 0)
        old_cache = os.path.join(os.path.dirname(self.m.cache), f'heavy-facts-v{hf.CACHE_VERSION - 1}-0123456789abcdef.json')
        for f in os.listdir(os.path.dirname(self.m.cache)):
            os.unlink(os.path.join(os.path.dirname(self.m.cache), f))
        with open(old_cache, 'w') as f:
            json.dump({'v': hf.CACHE_VERSION - 1, 'tier': 'macos', 'load1': None,
                       'cpu': {'pressureSome10': None, 'pressureSome60': None, 'hostCores': None},
                       'atMs': int(NOW.timestamp() * 1000)}, f)
        os.chmod(old_cache, 0o600)
        code, d = self.mac(load=(12.0, 1.0, 0.5))
        self.assertEqual((code, d['free'], d['level'], d['cpu']['load1']), (75, False, 'elevated', 12.0), d)

    def test_heavy_facts_starts_on_a_c_library_without_sigtimedwait(self):
        # #2656: heavy_signals bound libc sigtimedwait at load, and macOS has none: every heavy command died there
        shim = ('import ctypes, runpy, sys\n'
                'class NoSigtimedwait(ctypes.CDLL):\n'
                '    def __getattr__(self, name):\n'
                '        if name == "sigtimedwait":\n'
                '            raise AttributeError(name)\n'
                '        return super().__getattr__(name)\n'
                'ctypes.CDLL = NoSigtimedwait\n'
                'sys.argv = sys.argv[1:]\n'
                'runpy.run_path(sys.argv[0], run_name="__main__")\n')
        code, out, err = self.cli([sys.executable, '-I', '-B', '-c', shim, HEAVY, 'facts', '--help'])
        self.assertEqual((code, err), (0, ''))
        self.assertTrue(out.startswith('usage: heavy facts'), out)
        code, out, err = self.cli([sys.executable, '-I', '-B', '-c', shim, HEAVY, 'facts', '--kind', WRITER])
        self.assertIn(code, (0, 75), err)
        self.assertEqual(json.loads(out)['v'], 1)


class Folders(Case):
    """A reservation's folder matches itself and what is below it, written with or without a trailing '/', never a
    sibling that shares its first letters; through a link it matches its real folder."""

    def setUp(self):
        super().setUp()
        self.base = os.path.join(self.tmp, 'app')
        self.sib = self.base + '-x'
        os.makedirs(self.base + '/sub')
        os.makedirs(self.sib)
        self.m.process(4001, self.sib, 300)               # a sibling's process uses nothing of app
        self.m.process(4002, self.base + '/sub', 100)

    def check(self, written):
        with open(os.path.join(self.m.reserve, 'k.conf'), 'w') as f:
            f.write(f'1000 {written}\n')
        d = self.facts('--mb', '64', '--fresh', cwd=self.sib)[1]
        self.assertEqual([(r['useMb'], r['own']) for r in d['reservations']], [(100, False)], written)
        self.assertEqual(d['memory']['holdMb'], 900, f'{written}: a sibling is held back')
        for cwd in (self.base, self.base + '/sub'):
            d = self.facts('--mb', '64', cwd=cwd)[1]
            self.assertEqual(([r['own'] for r in d['reservations']], d['memory']['holdMb']), ([True], 0),
                             f'{written} from {cwd}')

    def test_without_a_trailing_slash(self):
        self.check(self.base)

    def test_with_a_trailing_slash(self):
        self.check(self.base + '/')
        self.check(self.base + '//')

    def test_through_a_link(self):
        link = os.path.join(self.tmp, 'link')
        os.symlink(self.base, link)
        self.check(link)


class Container(Case):
    """Container limits (the cgroup root's memory.max and cpu.max) are read; a limit that cannot be read is busy."""

    def test_limits_are_read(self):
        self.m.write('/sys/fs/cgroup/memory.max', f'{8192 * MB}\n')
        self.m.write('/sys/fs/cgroup/memory.current', f'{3000 * MB}\n')
        self.m.write('/sys/fs/cgroup/memory.stat', f'anon 1\ninactive_file {1000 * MB}\n')
        self.m.write('/sys/fs/cgroup/cpu.max', '200000 100000\n')
        d = self.facts('--fresh')[1]
        self.assertEqual((d['memory']['availableMb'], d['cpu']['cores']), (8192 - 2000, 2))
        self.m.write('/sys/fs/cgroup/memory.max', 'max\n')
        self.m.write('/sys/fs/cgroup/cpu.max', 'max 100000\n')
        d = self.facts('--fresh')[1]
        self.assertEqual((d['memory']['availableMb'], d['cpu']['cores']), (12288, 8))

    def test_a_limit_that_cannot_be_read_is_busy(self):
        for path, text in (('/sys/fs/cgroup/memory.max', 'lots\n'), ('/sys/fs/cgroup/cpu.max', '0 0\n')):
            with self.subTest(path=path):
                self.m.write(path, text)
                code, d = self.facts('--kind', WRITER, '--fresh')
                self.assertEqual((code, d['free'], set(d['fits'].values())), (75, False, {0}))
                os.unlink(self.m.root + path)

    def test_a_cut_short_memory_stat_owes_in_full(self):
        self.m.job('build', BUILD_MB, demand_mb=1000)
        self.assertEqual(self.facts('--kind', 'build')[1]['memory']['owedMb'], self.cost('job-build') - 1000)
        self.m.write(f'{MANAGER}/heavy.slice/run-j1.scope/memory.stat', f'anon {1000 * MB}\nfi')
        self.assertEqual(self.facts('--kind', 'build', '--fresh')[1]['memory']['owedMb'], self.cost('job-build'))


class OneRule(unittest.TestCase):
    """#996 item 2: one rule, "someone else could swap a part of this path", in three copies: bin/heavy and
    lib/heavy_sweep.py others_can_swap (plain heavy loads no lib, the sweep runs alone) and lib/heavy_facts.py
    swappable. Each copy is asked about every owner and mode a folder above a home can have; all three agree."""

    def test_the_three_copies_of_the_swap_rule_agree(self):
        heavy = load_module('heavy_bin', HEAVY)
        sweep = load_module('heavy_sweep', os.path.join(KIT, 'lib', 'heavy_sweep.py'))
        me = os.geteuid()
        safe = os.stat_result((stat.S_IFDIR | 0o755, 2, 1, 1, 0, 0, 0, 0, 0, 0))     # / : root's, 755
        seen = set()
        for owner in (0, me, me + 1):
            for mode in (0o700, 0o750, 0o755, 0o775, 0o757, 0o777, 0o1777, 0o1775, 0o1757, 0o1700, 0o2775, 0o3777):
                st = os.stat_result((stat.S_IFDIR | mode, 3, 1, 1, owner, owner, 0, 0, 0, 0))
                with self.subTest(owner=owner, mode=oct(mode)), mock.patch.object(
                        os, 'lstat', lambda p, *a, **k: st if p == '/parent' else safe):
                    answers = (hf.swappable(st, me), heavy.others_can_swap('/parent/home'),
                               sweep.others_can_swap('/parent/home'))
                    self.assertEqual(len(set(answers)), 1, f'facts, heavy, sweep: {answers}')
                    seen.add((owner == me + 1, bool(mode & 0o022), bool(mode & 0o1000), answers[0]))
        # the rule itself, so the three cannot agree on a wrong one
        self.assertIn((True, False, False, True), seen, 'another user\'s folder')
        self.assertIn((False, True, False, True), seen, 'open to others, not sticky')
        self.assertIn((False, True, True, False), seen, 'open to others, sticky (/tmp)')
        self.assertIn((False, False, False, False), seen, 'root\'s or this user\'s, closed')
        # a folder on the way that cannot be looked at: both path copies say "can be swapped" (facts' walk opens
        # each part, so that one is refused there)
        with mock.patch.object(os, 'lstat', side_effect=PermissionError(13, 'denied')):
            self.assertEqual((heavy.others_can_swap('/parent/home'), sweep.others_can_swap('/parent/home')),
                             (True, True))


class OneLoader(unittest.TestCase):
    """#800 item 5: the kit's files load each other through one loader, lib/kit_load.py."""

    def test_no_kit_file_has_a_loader_of_its_own(self):
        own = []
        for folder in ('bin', 'lib', 'sbin'):
            for name in sorted(os.listdir(os.path.join(KIT, folder))):
                path = os.path.join(KIT, folder, name)
                if not os.path.isfile(path) or (folder, name) == ('lib', 'kit_load.py'):
                    continue
                with open(path, encoding='utf-8') as f:
                    text = f.read()
                own += [f'{folder}/{name}: {w}' for w in ('SourceFileLoader', 'spec_from_file_location',
                                                          'exec_module') if w in text]
        self.assertEqual(own, [])

    def test_the_installer_ships_the_loader(self):
        loader = importlib.machinery.SourceFileLoader('heavy_install', os.path.join(KIT, 'sbin', 'heavy-install'))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader('heavy_install', loader))
        loader.exec_module(m)
        self.assertIn('lib/kit_load.py', m.SOURCE_FILES)

    def test_a_copy_of_the_kit_loads_its_own_files(self):
        # each copy runs its own kit_load (never the one another copy left in sys.modules) and loads its own files
        tmp = tempfile.mkdtemp(prefix='kit-copy-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for part in ('heavy', 'common'):
            shutil.copytree(os.path.join(os.path.dirname(KIT), part), os.path.join(tmp, part),
                            ignore=shutil.ignore_patterns('tests', '__pycache__'))
        copy = load_module('heavy_queue_copy', os.path.join(tmp, 'heavy', 'lib', 'heavy_queue.py'))
        self.assertEqual(os.path.realpath(copy.machine_file.__file__),
                         os.path.realpath(os.path.join(tmp, 'common', 'machine_file.py')))
        self.assertEqual(os.path.realpath(hq.machine_file.__file__),
                         os.path.realpath(os.path.join(os.path.dirname(KIT), 'common', 'machine_file.py')))
        self.assertEqual(os.path.realpath(copy.kit_load.__file__),
                         os.path.realpath(os.path.join(tmp, 'heavy', 'lib', 'kit_load.py')))
        again = load_module('heavy_queue_again', os.path.join(KIT, 'lib', 'heavy_queue.py'))   # and back: its own
        self.assertEqual(os.path.realpath(again.kit_load.__file__), os.path.realpath(os.path.join(KIT, 'lib',
                                                                                                   'kit_load.py')))
        os.unlink(os.path.join(tmp, 'common', 'machine_file.py'))    # gone from the copy: never the other kit's
        with self.assertRaises(ImportError):
            load_module('heavy_queue_copy2', os.path.join(tmp, 'heavy', 'lib', 'heavy_queue.py'))


class OneScopeRule(unittest.TestCase):
    """#1334: one rule, "this cgroup is a scope heavy made", in two copies: bin/heavy heavy_scope_of (a nested run,
    which runs no start check) and lib/heavy_facts.py heavy_scope_of (its own job's credit). They agree on every
    shape a cgroup can have, so a start check is never credited with a job's room."""

    def test_the_two_copies_of_the_scope_rule_agree(self):
        heavy = load_module('heavy_bin', HEAVY)
        box = '/user.slice/user-1000.slice/user@1000.service/heavy.slice'
        seen = set()
        for cgroup in (f'{box}/heavy-sh-0a1b2c3d.scope', f'{box}/heavy-keep-srv-0a1b2c3d.scope',
                       f'{box}/heavy-sh-0a1b2c3d.scope/sub', f'{box}/heavy-sh-0a1b2c3d.scope/sub/x.scope',
                       f'{box}/heavy-sh-0a1b2c3d.scope/heavy-sh-1.scope', f'{box}/run-j2.scope', f'{box}',
                       f'{box}/sub.slice/heavy-sh-0a1b2c3d.scope', f'{box}/heavy-x', '/heavy-sh-0a1b2c3d.scope',
                       '', None):
            for slice_cg in (box, '', None):
                with self.subTest(cgroup=cgroup, slice_cg=slice_cg):
                    answers = (heavy.heavy_scope_of(cgroup, slice_cg), hf.heavy_scope_of(cgroup, slice_cg))
                    self.assertEqual(answers[0], answers[1], 'heavy, facts')
                    seen.add((cgroup, slice_cg, answers[0]))
        self.assertIn((f'{box}/heavy-sh-0a1b2c3d.scope', box, 'heavy-sh-0a1b2c3d.scope'), seen)
        self.assertIn((f'{box}/heavy-sh-0a1b2c3d.scope/sub', box, None), seen, 'below a scope: not it')
        self.assertIn((f'{box}/run-j2.scope', box, None), seen, 'a scope heavy did not make')

    def test_the_two_copies_have_the_same_body(self):
        """The table above holds a dozen shapes; an edit to one copy alone on a shape it lacks would pass it. The two
        bodies, docstrings and comments left out, are the same code."""
        heavy = load_module('heavy_bin', HEAVY)

        def body(fn):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn))).body[0]
            if isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
                tree.body = tree.body[1:]
            return ast.dump(tree)
        self.assertEqual(body(heavy.heavy_scope_of), body(hf.heavy_scope_of))


class RedCheck(Case):
    """Each fix line taken out of a copy of lib/heavy_facts.py makes its test fail."""

    def broken(self, line, instead):
        with open(FACTS) as f:
            src = f.read()
        self.assertEqual(src.count(line), 1, line)
        return load_module('heavy_facts_broken', FACTS, src.replace(line, instead))

    def failing(self, cls, name, mod):
        """How many of one test's checks (or subtests) fail with `heavy facts` from `mod`."""
        result = unittest.TestResult()
        with mock.patch.object(sys.modules[__name__], 'hf', mod):
            cls(name).run(result)
        return len(result.failures) + len(result.errors)

    def test_without_the_agent_scope_count_the_agent_test_fails(self):
        mod = self.broken("                pieces.append(dict({'kind': kind, 'demandMb': demand, 'agentScope': s},\n"
                          "                                   **({'project': project} if project else {})))\n",
                          '                pass\n')
        self.assertGreater(self.failing(Ledger, 'test_agent_scopes_count_as_writers', mod), 0)
        self.assertEqual(self.failing(Ledger, 'test_agent_scopes_count_as_writers', hf), 0)

    def test_without_the_closed_folder_checks_the_hold_tests_fail(self):
        # #949: a closed folder above a hold, or one in it that cannot be listed, is there but unreadable
        for line, instead, names in (
                ("        return False if e.errno in (errno.ENOENT, errno.ENOTDIR) else e\n", "        return False\n",
                 ('test_held_cgroups_holds_a_slice_behind_a_closed_folder',
                  'test_a_user_manager_slice_whose_parent_cannot_be_entered_holds_its_whole_budget',
                  'test_a_hold_outside_user_slice_behind_a_closed_folder_holds_its_whole_budget')),
                ("    if errors:\n        return None, errors[0]\n", "",
                 ('test_a_user_manager_slice_with_a_sub_slice_it_cannot_list_holds_its_whole_budget',))):
            mod = self.broken(line, instead)
            for name in names:
                self.assertGreater(self.failing(Holds, name, mod), 0, name)
                self.assertEqual(self.failing(Holds, name, hf), 0, name)

    def test_without_the_empty_scope_check_or_with_it_failing_open_the_empty_scope_test_fails(self):
        name = 'test_a_scope_with_no_process_left_counts_nothing_and_an_unreadable_one_still_counts'
        for line, instead in (('    if empty_cgroup(folder):\n', '    if False:\n'),    # empty scopes owe an agent
                              ("        return False\n    for line in text.splitlines():",      # unreadable = empty
                               "        return True\n    for line in text.splitlines():"),
                              ('            return age >= EMPTY_MIN_AGE_SECONDS\n',          # any age = empty
                               '            return True\n')):
            with self.subTest(line=line):
                self.assertGreater(self.failing(Ledger, name, self.broken(line, instead)), 0)
        self.assertEqual(self.failing(Ledger, name, hf), 0)

    def test_without_unknown_kinds_as_jobs_the_kinds_tests_fail(self):
        mod = self.broken("    return rule['unknownKinds']['job']\n\n\ndef folder_prefixes",
                          "    return rule['unknownKinds']['other']\n\n\ndef folder_prefixes")
        for name in ('test_unknown_kinds_at_the_job_ceiling_leave_no_job_free',
                     'test_one_unknown_kind_owes_the_job_default_not_a_writer'):
            self.assertGreater(self.failing(Kinds, name, mod), 0, name)
            self.assertEqual(self.failing(Kinds, name, hf), 0, name)

    def test_without_the_end_of_every_reservation_the_vector_tests_fail(self):
        # owner 2026-11-28: a reservation without until= held for 13 days; a bad until= dropped the line at once
        for line, instead, name in (
                ("        ends.append((mtime + RESERVE_DEFAULT_DAYS * 86400, 'default', False))\n",
                 "        ends.append((LAST_END_S, 'default', False))\n", 'test_every_case_through_the_gate'),
                ("            notes.append(f'{key}= not read ({e}): it ends as without it')\n",
                 "            raise\n", 'test_every_case_through_the_gate'),
                ("            if end <= now_s:\n", "            if False:\n", 'test_every_case_through_the_gate'),
                ("        end, date_only = LAST_END_S, False\n", "        pass\n", 'test_every_case_through_the_listing'),
                ("fileTimeFuture=future and how != 'until',", "fileTimeFuture=False,",
                 'test_every_case_through_the_listing'),
                ("folderMissing=listed and not os.path.isdir(words[1]),", "folderMissing=False,",
                 'test_every_case_through_the_listing')):
            mod = self.broken(line, instead)
            self.assertGreater(self.failing(ReservationVectors, name, mod), 0, line)
            self.assertEqual(self.failing(ReservationVectors, name, hf), 0, name)

    def test_without_the_trailing_slash_the_folder_tests_fail(self):
        for line, instead, name in (
                ("        p = f.rstrip('/') + '/'\n", "        p = f\n", 'test_without_a_trailing_slash'),
                ("    c = cwd.rstrip('/') + '/'\n", "    c = cwd\n", 'test_with_a_trailing_slash')):
            mod = self.broken(line, instead)
            self.assertGreater(self.failing(Folders, name, mod), 0, line)
            self.assertEqual(self.failing(Folders, name, hf), 0, name)


    def test_without_the_turn_the_flapping_check_starves_its_askers_again(self):
        # the starvation before the line of waiters: the hold alone lets nobody in
        mod = self.broken("        due = (place == 1 and now_ms - mine[who][0] >= HOLD_SECONDS * 1000 and not future and quiet\n",
                          "        due = (False and now_ms - mine[who][0] >= HOLD_SECONDS * 1000 and not future and quiet\n")
        name = 'test_many_askers_at_a_flapping_check_each_get_a_turn_in_order'
        self.assertGreater(self.failing(T3Capacity, name, mod), 0)
        self.assertEqual(self.failing(T3Capacity, name, hf), 0)
        for line, instead, name in (
                ("        quiet = now_ms - at >= TURN_QUIET_SECONDS * 1000 and (\n", "        quiet = True and (\n",
                 'test_a_turn_keeps_the_hold_s_safety'),
                ("            read_ms is None or min(read_ms, now_ms) - at >= TURN_QUIET_SECONDS * 1000)\n",
                 "            True)\n", 'test_no_turn_on_a_cached_free_reading_made_beside_the_dip'),
                ("               and (last is None or now_ms - last >= TURN_SECONDS * 1000))\n", "               )\n",
                 'test_a_turn_keeps_the_hold_s_safety'),
                ("        if due and not locked:\n", "        if False:\n", 'test_no_turn_without_the_hold_lock')):
            mod = self.broken(line, instead)
            self.assertGreater(self.failing(T3Capacity, name, mod), 0, line)
            self.assertEqual(self.failing(T3Capacity, name, hf), 0, name)

    def test_without_the_in_use_or_own_user_rule_the_hold_tests_fail(self):
        for line, name in (("            continue                                # not in use\n",
                             'test_a_cgroup_in_use_holds_its_budget_less_its_use'),
                           ("            continue                                # the caller's own budget is not "
                            "held back from it\n", 'test_its_own_users_the_missing_cgroup_and_unreadable_files')):
            mod = self.broken(line, '            pass\n')
            self.assertGreater(self.failing(Holds, name, mod), 0, line)
            self.assertEqual(self.failing(Holds, name, hf), 0, name)

    def test_without_the_923_and_844_fixes_their_tests_fail(self):
        for line, instead, cls, name in (
                ("                shares[key] = shares.get(key, 0) + (kb / total if total else 1 / len(pids))\n",
                 "                pass\n", Reservations, 'test_an_agent_or_job_working_in_the_folder_is_counted_once'),
                ("                res[int(index)]['owedMb'] += charge * share",
                 "                pass", Reservations,
                 'test_an_agent_or_job_working_in_the_folder_is_counted_once'),
                ("    return 'machine' if os.path.isdir(ROOT + USERS) else 'basic'\n",
                 "    return 'basic'\n", Ledger,
                 'test_no_user_manager_gets_the_machine_wide_answer'),
                ("    if tier == 'basic':\n        what =", "    if False:\n        what =", Ledger,
                 'test_ready_refuses_a_basic_tier_machine_at_once'),
                ("    basic = readings['tier'] not in GATE_TIERS\n",
                 "    basic = readings['tier'] != 'full'\n", Ledger,
                 'test_no_user_manager_gets_the_machine_wide_answer'),
                # #2656: macOS judged by cgroups (always basic), or a failed macOS reading taken as whole
                ("    if host.platform != 'darwin':\n", "    if True:\n", MacOS,
                 'test_its_own_tools_answer_in_the_macos_tier'),
                ("    return 'macos' if whole else 'basic'\n", "    return 'macos'\n", MacOS,
                 'test_a_tool_without_an_answer_is_never_free'),
                ("    if tier == 'macos' and (load is None or cpu.get('hostCores') is None):\n", "    if False:\n",
                 MacOS, 'test_a_tool_without_an_answer_is_never_free'),
                ("    if private and (st.st_uid != os.getuid() or st.st_mode & 0o077):\n", "    if False:\n", State,
                 'test_without_run_user_the_cache_is_a_private_temporary_folder'),
                ("    else:\n        whys = []\n", "    else:\n        return None, 'no cache'\n", State,
                 'test_without_run_user_the_cache_is_a_private_temporary_folder')):
            with self.subTest(line=line[:60]):
                self.assertGreater(self.failing(cls, name, self.broken(line, instead)), 0, line)
                self.assertEqual(self.failing(cls, name, hf), 0, name)

    def test_without_each_945_fix_its_test_fails(self):
        for line, instead, cls, name in (
                # the whole debt to each reservation one of its processes works in (the PR's first version)
                ("                shares[key] = shares.get(key, 0) + (kb / total if total else 1 / len(pids))\n",
                 "                shares[key] = shares.get(key, 0) + 1\n", Reservations,
                 'test_two_folders_nested_folders_and_work_across_them_count_each_debt_once'),
                # every reservation that holds a process's folder (main), not the deepest one
                ("        r = best(res, uid, cwd) if cwd else None\n        if r:\n            r['useMb'] += kb / 1024\n",
                 "        for r in [r for r in res if cwd and r['uid'] == uid and under(cwd, r['prefixes'])]:\n"
                 "            r['useMb'] += kb / 1024\n", Reservations,
                 'test_two_folders_nested_folders_and_work_across_them_count_each_debt_once'),
                ("        if d > depth:\n", "        if d >= 0 and found is None:\n", Reservations,
                 'test_two_folders_nested_folders_and_work_across_them_count_each_debt_once'),
                ("    if tier in ('full', 'machine'):\n        # #945", "    if False:\n        # #945", Ledger,
                 'test_the_machine_and_full_tiers_see_every_person_s_reservations'),
                ("            blind += cannot\n", "            pass\n", Ledger,
                 'test_the_machine_and_full_tiers_see_every_person_s_reservations'),
                # #800: the full tier read no other person's reservations
                ("    if tier in ('full', 'machine'):\n        # #945", "    if tier == 'machine':\n        # #945", Ledger,
                 'test_the_machine_and_full_tiers_see_every_person_s_reservations'),
                ("        return None, no_carry()\n    age = now_ms", "        return None, None\n    age = now_ms", State,
                 'test_a_cache_of_another_version_never_skips_the_hold_down'),
                # one cache file for every setting and version (the round-2 file): callers keep each other elevated
                ("    return f'heavy-facts-v{CACHE_VERSION}-{hashlib.sha256(key.encode()).hexdigest()[:16]}.json'\n",
                 "    return 'heavy-facts.json'\n", State, 'test_callers_with_other_settings_taking_turns_each_reach_ok'),
                ("    for old in other_caches(folder, base, recent=False):", "    for old in []:", State,
                 'test_callers_with_other_settings_taking_turns_each_reach_ok'),
                ("        return None, (no_carry() if other_caches(folder, name, recent=True) else None)\n",
                 "        return None, None\n", State, 'test_callers_with_other_settings_taking_turns_each_reach_ok'),
                ("    root = TMP_ROOT or temp_root()\n", "    root = TMP_ROOT or __import__('tempfile').gettempdir()\n",
                 State, 'test_without_a_temporary_folder_it_can_write_there_is_no_cache')):
            with self.subTest(line=line[:60]):
                self.assertGreater(self.failing(cls, name, self.broken(line, instead)), 0, line)
                self.assertEqual(self.failing(cls, name, hf), 0, name)

    def test_without_each_998_fix_its_test_fails(self):
        for line, instead, cls, name in (
                ("    if outside:\n        return f'this cgroup", "    if False:\n        return f'this cgroup", Ledger,
                 'test_ready_refuses_a_cgroup_outside_the_namespace_at_once'),
                ("        for more_res, more, cannot in read_homes(dirs, now, size):\n",
                 "        for more_res, more, cannot in [reservation_files(f, now, (n, u), size) for n, u, f in dirs]:\n",
                 Ledger, 'test_a_hung_home_is_given_up_in_time_and_never_counts_as_free'),
                ("        drop_stale_boot_folders(cache, name)\n", "", State,
                 'test_stale_boot_id_cache_folders_of_this_kit_are_removed'),
                ("                continue                            # written lately: a machine with this host name "
                 "may use it\n", "                pass\n", State,
                 'test_stale_boot_id_cache_folders_of_this_kit_are_removed'),
                ("            if any(not stat.S_ISREG(f.st_mode) for _, f in files):\n                continue\n",
                 "", State, 'test_stale_boot_id_cache_folders_of_this_kit_are_removed')):
            with self.subTest(line=line[:60]):
                self.assertGreater(self.failing(cls, name, self.broken(line, instead)), 0, line)
                self.assertEqual(self.failing(cls, name, hf), 0, name)

    def test_without_each_913_fix_its_hold_test_fails(self):
        for line, instead, name in (
                ("        if use.get('gone'):\n", "        if use.get('gone'):\n            continue\n",
                 'test_a_cgroup_without_a_memory_controller_holds_its_whole_budget'),
                ("                continue                            # ended between the two looks: nothing runs "
                 "in it\n", '                pass\n', 'test_a_cgroup_that_ends_between_the_two_looks_holds_nothing'),
                ("        ram = None if use['demandMb'] is None else max(0, use['demandMb'] - swap)\n",
                 "        ram = use['demandMb']\n", 'test_its_swap_is_not_counted_as_ram_it_uses'),
                ("mb = h['budgetMb'] if raw == 'max' else int(raw) // (1 << 20)", "mb = int(raw) // (1 << 20)",
                 'test_memory_max_of_max_is_no_limit_not_an_unreadable_file'),
                ("    if len(cap['holds']) > MAX_HOLDS:\n", '    if False:\n', 'test_at_most_8_holds'),
                ("            if (b + '/').startswith(a + '/'):\n", '            if False:\n',
                 'test_nested_holds_are_refused'),
                ("              for n in sorted({r['name'] for r in res} & {h['label'] for h in where['holds']})]\n",
                 '              for n in []]\n', 'test_a_reservation_file_with_a_holds_name_gets_a_note')):
            with self.subTest(name=name):
                self.assertGreater(self.failing(Holds, name, self.broken(line, instead)), 0, line)
                self.assertEqual(self.failing(Holds, name, hf), 0, name)

    def test_without_each_1301_follow_up_fix_its_hold_test_fails(self):
        # lens 1301: the fixed clock's fence, isdecimal, another question's future NOT OK kept, the boot clock
        for line, instead, name in (
                ("            if fixed and fixed.isdecimal() and is_default_folder(folder):\n",
                 "            if False:\n", 'test_the_fixed_hold_clock_never_reaches_the_live_hold_file'),
                ("            elif fixed and fixed.isdecimal():\n", "            elif fixed and fixed.isdigit():\n",
                 'test_the_hold_clock_is_fixed_only_while_testing'),
                ("    keep = {k: min(v, now_ms) for k, v in busy.items() if now_ms - v < HOLD_SECONDS * 1000}\n",
                 "    keep = {k: v for k, v in busy.items() if 0 <= now_ms - v < HOLD_SECONDS * 1000}\n",
                 'test_a_wall_clock_step_neither_drops_nor_shortens_another_question_s_hold'),
                ("    if abs(step) >= STEP_MS:\n", "    if False:\n",
                 'test_a_wall_clock_step_neither_drops_nor_shortens_another_question_s_hold')):
            with self.subTest(line=line):
                self.assertGreater(self.failing(T3Capacity, name, self.broken(line, instead)), 0, line)
                self.assertEqual(self.failing(T3Capacity, name, hf), 0, name)


class OwnJob(Case):
    """A caller inside its own heavy job's scope (a command heavy admitted, asking t3-capacity for more): that job is
    neither a live piece nor owed in the answer for a job-group ask, so what it still holds counts toward the ask."""

    BOX = MANAGER[len('/sys/fs/cgroup'):] + '/heavy.slice'
    J = 'heavy-sh-0a1b2c3d.scope'                   # a scope heavy made (unit_name)

    def job(self, mb, demand_mb, n=0):
        self.m.job('build', mb, demand_mb=demand_mb, scope=self.J if n == 0 else f'heavy-sh-{n:08x}.scope')

    def inside(self, scope, deeper=''):
        self.m.write('/proc/self/cgroup', f'0::{self.BOX}/{scope}{deeper}\n')

    def outside(self):
        self.m.write('/proc/self/cgroup', '0::/user.slice/user-1.slice/session-1.scope\n')

    def test_its_own_job_is_not_owed_and_what_it_still_holds_counts_toward_the_ask(self):
        self.job(2048, 500)                          # admitted with 2048 MB
        self.outside()
        d0 = self.facts('--mb', '0', '--fresh')[1]
        held = d0['memory']['owedMb']
        self.assertGreater(held, 0, d0)
        self.assertNotIn('ownJob', d0)
        self.inside(self.J)
        d = self.facts('--mb', '0')[1]                                    # the same cached readings: per caller
        self.assertEqual(d['ownJob'], {'scope': self.J, 'heldMb': held}, d)
        self.assertEqual(d['memory']['owedMb'], 0, d)
        self.assertEqual(d['memory']['freeMb'], d0['memory']['freeMb'] + held, d)
        self.assertTrue(any(n.startswith(f'own heavy job {self.J}:') for n in d['notes']), d['notes'])
        # the ask a job of 2048 MB makes for 3072 MB more of its own needs 3072 MB, not 3072 + its 2048
        tight = d0['memory']['freeMb'] + held
        self.assertEqual(self.facts('--mb', str(tight))[0], hf.EXIT_FREE, 'inside: its held MB count toward it')
        self.outside()
        self.assertEqual(self.facts('--mb', str(tight))[0], hf.EXIT_BUSY, 'outside: as before')

    def test_an_ask_up_to_what_it_still_holds_is_ok_while_the_reservation_holds(self):
        self.job(4096, 96)
        self.outside()
        d0 = self.facts('--mb', '0', '--fresh')[1]
        held = d0['memory']['owedMb']
        # the machine has room for the job's reservation and not one MB more for anyone else
        avail = d0['memory']['availableMb'] - d0['memory']['freeMb']
        self.m.write('/proc/meminfo', self.m.meminfo(16384, avail))
        self.assertEqual(self.facts('--mb', '1', '--fresh')[0], hf.EXIT_BUSY)
        self.inside(self.J)
        self.assertEqual(self.facts('--mb', str(held))[0], hf.EXIT_FREE, 'inside: up to what it holds')
        self.assertEqual(self.facts('--mb', str(held + 1))[0], hf.EXIT_BUSY, 'one MB more is new room')

    def test_a_job_that_used_its_whole_reservation_gets_no_credit(self):
        self.job(2048, 3000)                         # past its reservation: owes nothing
        self.outside()
        d0 = self.facts('--mb', '0', '--fresh')[1]
        self.inside(self.J)
        d = self.facts('--mb', '0')[1]
        self.assertEqual(d['ownJob'], {'scope': self.J, 'heldMb': 0})
        self.assertEqual(d['memory']['freeMb'], d0['memory']['freeMb'])

    def test_a_cgroup_below_its_scope_gets_no_credit(self):
        # heavy does not run nested from a cgroup below a scope (in_heavy_scope), so a heavy started there runs its
        # own start check, a `heavy facts --fresh` child in the same cgroup: it must never be given the job's room
        self.job(2048, 500)
        self.outside()
        d0 = self.facts('--mb', '0', '--fresh')[1]
        for deeper in ('/sub', '/sub/deeper', '/x.scope'):
            with self.subTest(deeper=deeper):
                self.inside(self.J, deeper)
                d = self.facts('--mb', '0')[1]
                self.assertNotIn('ownJob', d)
                self.assertEqual(d['memory'], d0['memory'])

    def test_heavy_start_check_is_never_credited(self):
        # one rule decides both: a caller heavy facts credits is exactly one heavy runs nested (no start check)
        heavy = load_module('heavy_bin', HEAVY)
        self.job(2048, 500)
        for deeper in ('', '/sub', '/sub/deeper'):
            with self.subTest(deeper=deeper), mock.patch.object(heavy, 'own_cgroup',
                                                                 lambda: f'{self.BOX}/{self.J}{deeper}'):
                self.inside(self.J, deeper)
                credited = 'ownJob' in self.facts('--mb', '0', '--fresh')[1]
                self.assertEqual(credited, heavy.in_heavy_scope(self.BOX), 'credited exactly when nested')
                self.assertEqual(credited, deeper == '')

    def test_a_job_floor_ask_from_inside_the_only_job_may_pass_the_free_budget(self):
        # README: with --kind job-* the rule's job floor counts live jobs without the caller's own, so from inside
        # the only running job a job-* ask may start above the free budget (never past the severe line), as one from
        # outside may while no job runs; an ask of MB alone gets no floor (_mb_rule)
        self.m.write('/sys/devices/system/cpu/online', '0-63\n')
        self.job(2048, 500)
        self.outside()
        d0 = self.facts('--mb', '0', '--fresh')[1]
        mem = d0['memory']
        over = mem['freeMb'] + mem['owedMb'] + 1                 # past the free budget even with the job's held room
        severe = mem['availableMb'] - math.ceil(mem['marginMb'] * RULE['pressure']['severe'][
            'availableBelowMarginPercent'] / 100)
        self.assertLessEqual(over, severe, d0)                  # the floor still keeps it above the severe line
        self.assertEqual(self.facts('--kind', 'job-build', '--mb', str(over))[0], hf.EXIT_BUSY, 'outside: budget')
        self.inside(self.J)
        self.assertEqual(self.facts('--kind', 'job-build', '--mb', str(over))[0], hf.EXIT_FREE, 'inside: floor')
        self.assertEqual(self.facts('--mb', str(over))[0], hf.EXIT_BUSY, 'MB alone: no floor')
        self.assertEqual(self.facts('--kind', 'job-build', '--mb', str(severe + 1))[0], hf.EXIT_BUSY,
                         'never past the severe line')

    def test_own_job_is_said_even_when_what_it_holds_is_not_known(self):
        # the rule could not read the machine (owedMb None): the piece is still left out, so ownJob says so
        self.job(2048, 500)
        self.inside(self.J)
        real = hf.cr.decision

        def no_owed(rule, facts, *a, **k):
            d = real(rule, facts, *a, **k)
            mine = any(isinstance(p, dict) and p.get('scope') == self.J for p in facts.get('pieces') or ())
            return dict(d, owedMb=None) if mine else d
        with mock.patch.object(hf.cr, 'decision', no_owed):
            d = self.facts('--mb', '0', '--fresh')[1]
        self.assertEqual(d['ownJob'], {'scope': self.J, 'heldMb': None}, d)
        self.assertTrue(any(n.startswith(f'own heavy job {self.J}:') and 'not known' in n for n in d['notes']), d)

    def test_a_plain_or_kept_scope_without_a_ticket_is_its_own_job_too(self):
        self.m.write(f'{MANAGER}/heavy.slice/heavy-keep-srv-0a1b2c3d.scope/memory.stat', f'anon {100 * MB}\nshmem 0\n')
        self.inside('heavy-keep-srv-0a1b2c3d.scope')
        d = self.facts('--mb', '0', '--fresh')[1]
        self.assertEqual(d['ownJob'], {'scope': 'heavy-keep-srv-0a1b2c3d.scope',
                                       'heldMb': self.cost(RULE['unknownKinds']['job']) - 100})
        self.assertEqual(d['memory']['owedMb'], 0)

    def test_an_agent_ask_from_inside_still_counts_the_job(self):
        # a new agent never runs in the job's scope: the job holds its room against it as against anyone
        self.job(2048, 500)
        self.outside()
        d0 = self.facts('--kind', WRITER, '--fresh')[1]
        self.inside(self.J)
        d = self.facts('--kind', WRITER)[1]
        self.assertNotIn('ownJob', d)
        self.assertEqual((d['memory']['owedMb'], d['fits'][WRITER]), (d0['memory']['owedMb'], d0['fits'][WRITER]))

    def test_its_own_job_is_not_a_live_piece_for_the_job_ceiling_either(self):
        ceiling = RULE['ceilings']['job']
        self.m.write('/sys/devices/system/cpu/online', '0-63\n')        # the cores never stop the next job here
        self.m.write('/proc/meminfo', self.m.meminfo(65536, 60000))     # nor memory: only the ceiling
        for n in range(ceiling):
            self.job(64, 64, n)
        self.outside()
        d0 = self.facts('--kind', 'job-build', '--fresh')[1]
        self.assertIn('ceiling', d0.get('reason', ''), d0)
        self.inside(self.J)
        d = self.facts('--kind', 'job-build')[1]
        self.assertNotIn('ceiling', d.get('reason', ''), d)
        self.assertEqual(d['fits']['job-build'], d0['fits']['job-build'] + 1)

    def test_a_scope_that_is_not_counted_gets_nothing_and_changes_nothing(self):
        # ended (the cached reading has no piece for it), the slice itself, a slice below it, another user's slice
        # of the same name, a cgroup that is no scope, a scope heavy did not make (a `heavy` started there is no
        # nested run, so its own start check must not be given that scope's room), or no /proc/self/cgroup: the
        # answer is the outside one
        self.job(2048, 500)
        self.outside()
        d0 = self.facts('--mb', '0', '--fresh')[1]
        self.m.job('build', 2048, demand_mb=500)                          # run-j2.scope: no scope heavy made
        d0 = self.facts('--mb', '0', '--fresh')[1]
        for line in (f'0::{self.BOX}/heavy-sh-99999999.scope', f'0::{self.BOX}', f'0::{self.BOX}/sub.slice/{self.J}',
                     f'0::/user.slice/user-1.slice/user@1.service/heavy.slice/{self.J}', f'0::{self.BOX}/x',
                     f'0::{self.BOX}/run-j2.scope'):
            with self.subTest(line=line):
                self.m.write('/proc/self/cgroup', line + '\n')
                d = self.facts('--mb', '0')[1]
                self.assertNotIn('ownJob', d)
                self.assertEqual(d['memory'], d0['memory'])
        os.unlink(self.m.root + '/proc/self/cgroup')
        self.assertNotIn('ownJob', self.facts('--mb', '0')[1])

    def test_a_cached_reading_from_before_its_job_is_read_again(self):
        self.outside()
        self.facts('--mb', '0', '--fresh')
        self.job(2048, 500)                          # admitted within the cache's 5 s
        self.assertEqual(self.facts('--mb', '0')[1]['memory']['owedMb'], 0, 'outside: the cached reading')
        self.inside(self.J)
        self.assertEqual(self.facts('--kind', 'job-build')[1]['ownJob']['scope'], self.J)

    PLAIN = 'heavy-bash-0a1b2c3d.scope'             # `heavy --wait S bash -c ...`: no --kind, no ticket

    def overdrawn(self, avail=7000):
        """#1683 as seen: eight agents owe most of their writer cost, one plain heavy job uses almost nothing, and
        the debts overdraw the free budget though the machine has GBs available."""
        for i in range(8):
            self.m.agent(f'a{i}', 300, pids=(100 + i,))
        self.m.write(f'{MANAGER}/heavy.slice/{self.PLAIN}/memory.stat', f'anon {1 * MB}\nshmem 0\n')
        self.m.write(f'{MANAGER}/heavy.slice/{self.PLAIN}/cgroup.procs', '200\n')
        self.m.write('/proc/meminfo', self.m.meminfo(16384, avail))
        self.outside()
        return self.facts('--mb', '0', '--fresh')[1]

    def test_an_ask_within_what_its_job_holds_is_free_when_other_debts_overdraw(self):
        d0 = self.overdrawn(avail=6000)
        self.assertLess(d0['memory']['freeMb'], 0, d0)
        self.assertEqual(self.facts('--mb', '2048')[0], hf.EXIT_BUSY, 'outside: as before')
        self.inside(self.PLAIN)
        code, d = self.facts('--mb', '2048')
        held = self.cost(RULE['unknownKinds']['job']) - 1
        self.assertEqual(d['ownJob'], {'scope': self.PLAIN, 'heldMb': held}, d)
        self.assertEqual((code, d['memory']['freeMb']), (hf.EXIT_FREE, held), d)    # #1334 alone: 1617 MB, busy
        self.assertEqual(self.facts('--mb', str(held))[0], hf.EXIT_FREE, 'all it holds')
        self.assertEqual(self.facts('--mb', str(held + 1))[0], hf.EXIT_BUSY, 'the rule has less here')
        self.assertEqual(self.facts('--kind', 'job-test')[0], hf.EXIT_FREE, 'a job-* kind within it too')
        self.assertEqual(self.facts('--kind', WRITER)[0], hf.EXIT_BUSY, 'never an agent')
        self.inside(self.PLAIN, '/sub')              # a cgroup below it (no nested heavy there) gets nothing
        self.assertEqual(self.facts('--mb', '2048')[0], hf.EXIT_BUSY)
        # past what it holds the rule decides: 7500 - the margin - the others' debts (the 8 agents owe their usual
        # use and max(2, ceil(8 / 6)) = two growths, #882 S7) = 4421
        self.overdrawn(avail=7500)
        self.inside(self.PLAIN)
        self.assertEqual(self.facts('--mb', '4421')[0], hf.EXIT_FREE)
        self.assertEqual(self.facts('--mb', '4422')[0], hf.EXIT_BUSY, 'one MB more than the machine has for a job')
        self.assertGreater(self.cost('job-typecheck'), held)
        self.assertEqual(self.facts('--kind', 'job-typecheck')[0], hf.EXIT_FREE, 'a job-* kind past it: the rule')

    def test_its_own_room_skips_only_the_others_debts_never_the_ceiling(self):
        # #1694: inside a build job that holds about 4 GB, a job past the ceiling of the others still waits, however
        # much its own job holds (no kind limit since #882 S7: the ceiling is the one count left)
        self.m.write('/sys/devices/system/cpu/online', '0-63\n')        # the cores never stop the next job here
        self.m.write('/proc/meminfo', self.m.meminfo(65536, 60000))
        self.job(4096, 96)
        self.inside(self.J)
        for n in range(1, RULE['ceilings']['job'] + 1):
            self.job(64, 64, n)
        code, d = self.facts('--kind', 'job-test', '--fresh')
        self.assertLessEqual(d['memory']['costMb'], d['ownJob']['heldMb'], d)
        self.assertEqual(code, hf.EXIT_BUSY, d)
        self.assertIn('ceiling', d.get('reason', ''), d)

    def test_its_own_room_is_only_what_the_machine_really_has_and_only_at_level_ok(self):
        d0 = self.overdrawn(avail=3000)              # 3000 MB less the margin: less than the job's 3071
        real = d0['memory']['availableMb'] - d0['memory']['marginMb'] - d0['memory']['holdMb']
        self.assertLess(real, self.cost(RULE['unknownKinds']['job']) - 1, d0)
        self.inside(self.PLAIN)
        d = self.facts('--mb', '0')[1]
        self.assertEqual(d['memory']['freeMb'], real, d)
        self.assertEqual(self.facts('--mb', str(real))[0], hf.EXIT_FREE)
        code, d = self.facts('--mb', str(real + 1))
        self.assertEqual(code, hf.EXIT_BUSY, 'never past the real memory')
        self.assertIn(f'; own job holds {real} MB', d['reason'], 'a refusal inside its job names the room it holds')
        self.m.write('/proc/pressure/memory', psi(50))
        os.unlink(self.m.cache)
        code, d = self.facts('--mb', '64')
        self.assertNotEqual(d['level'], 'ok', d)
        self.assertEqual(code, hf.EXIT_BUSY, 'under pressure its own room waits too')

    def test_t3_capacity_says_inside_a_job_that_the_command_can_just_run(self):
        self.overdrawn()
        self.inside(self.PLAIN)
        code, out, err = self.cli([T3CAP, '2048'])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertIn(f't3-capacity: already admitted by heavy as {self.PLAIN}: run the command directly', err)
        self.outside()
        code, out, err = self.cli([T3CAP, '2048'])
        self.assertEqual(code, 1, out + err)
        self.assertNotIn('already admitted', err)

    def test_the_hold_key_of_a_caller_inside_its_job_is_its_own(self):
        self.assertEqual(hf.question(None, 3072, own_job=self.J), f':3072:job={self.J}')
        self.assertEqual(hf.question(None, 3072, own_job=None), ':3072')


if __name__ == '__main__':
    unittest.main()
