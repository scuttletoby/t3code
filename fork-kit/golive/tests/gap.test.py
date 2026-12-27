"""The gap: while the kit has T3 stopped, an SSH launch of the T3 desktop app must not start its own server on the
home (lib/golive/handoff.py). On the fake machine (tests/golive_fixture.py), with a model of upstream's launch script
(packages/ssh/src/tunnel.ts) and of the boot service's launcher (apps/server/src/serviceLauncher.ts):

- a FRESH launch (the desktop notices its server is gone) waits while upstream's update marker is valid, then while
  the home is owned; a launch that WAITED through a long stop already spent its marker wait (60 s at most) and only
  waits while the home is owned. Either one that finds the home free starts its own `t3 serve`: here a process that
  takes the home's owner lock and writes the runtime record, and is no child of the service (as in the incidents);
- the boot service's launcher (from SERVING_LOCK_SINCE on) takes runtime/service-serving.lock, then its server
  waits for the owner lock for a moment (upstream's busy timeout); a server that finds it held idles (the launcher
  waits for the home: in the fake, for good).

The Race classes reproduce the incidents (#513, and the 11-19 switch): they fail on a kit without the marker and the
handover. python3 -I -B fork-kit/golive/tests/gap.test.py"""
import importlib.util, json, os, random, shutil, signal, sqlite3, subprocess, sys, threading, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import golive_fixture as fx  # noqa: E402
import back_fixture as bx  # noqa: E402
from golive import back, coldcopy, config, handoff, journal, live, osadapter, switch  # noqa: E402

fx.LAUNCHER_SERVES = False  # the serving lock is modelled here (launcher_serves, Race.launcher), not by the fixture

NODE = shutil.which('node')  # before a test's fake PATH


def _load(name):
    spec = importlib.util.spec_from_file_location(name.replace('.', '_'), os.path.join(HERE, f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


copy_t, switch_t, back_t = _load('copy.test'), _load('switch.test'), _load('back.test')
NEW = '0.1.11-nightly.20261118.4890'  # a build whose launcher takes the serving lock
TTL = 60_000

# The hand server an SSH launch starts: not a child of the service (its parent exits at once), it owns the home.
HAND_SERVER = '''import json, os, sqlite3, subprocess, sys
home = sys.argv[1]
if os.fork():
    os._exit(0)
os.setsid()
c = sqlite3.connect(os.path.join(home, 'userdata', 'server-owner.sqlite'), isolation_level=None)
c.execute('BEGIN EXCLUSIVE')
with open(os.path.join(home, 'userdata', 'server-runtime.json'), 'w') as f:
    json.dump({'version': 1, 'pid': os.getpid(), 'port': 3773, 'origin': 'http://127.0.0.1:3773',
               'startedAt': '2026-01-01T00:00:00Z', 'ownerId': 'hand', 'serverVersion': sys.argv[2]}, f)
with open(sys.argv[3], 'w') as f:
    f.write(str(os.getpid()))
import time
time.sleep(120)
'''


def upstream_wait_ms(home):
    """Upstream's reader (DesktopUpdateMarker.remainingWait; the launch script's node fallback): written here again,
    from upstream's code, not from the kit's."""
    try:
        with open(os.path.join(home, 'runtime', 'desktop-update-in-progress'), encoding='utf-8') as f:
            m = json.load(f)
        started, expires = m['startedAt'], m['expiresAt']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    now = time.time() * 1000
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (started, expires)):
        return None
    if started <= now and expires > now and expires > started:
        return min(expires - now, TTL)
    return None


def held(path):
    """Another connection holds this SQLite lock (upstream's probe: a missing file is not held)."""
    if not os.path.exists(path):
        return False
    c = sqlite3.connect(f'file:{path}?mode=rw', uri=True, timeout=0, isolation_level=None)
    try:
        c.execute('BEGIN EXCLUSIVE')
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        c.close()


# An SSH launch's probe: a process of its own each time, as upstream's (`__ssh-helper home-owned`, or the launch
# script's node). argv: hold, then paths; the first is kept `hold` seconds when the probe got it (BEGIN EXCLUSIVE,
# then close: tunnel.ts held()). Exit 0 when one of them is held by another process.
PROBE = '''import os, sqlite3, sys, time
def held(path, hold):
    if not os.path.exists(path):
        return False
    c = sqlite3.connect(f'file:{path}?mode=rw', uri=True, timeout=0, isolation_level=None)
    try:
        c.execute('BEGIN EXCLUSIVE')
        time.sleep(hold)
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        c.close()
hold, paths = float(sys.argv[1]), sys.argv[2:]
sys.exit(0 if any(held(p, hold if i == 0 else 0.0) for i, p in enumerate(paths)) else 1)
'''


def probe(hold, *paths):
    """An SSH launch's probe of these locks, in a process of its own: True when one is held."""
    code = subprocess.run([sys.executable, '-I', '-c', PROBE, str(hold), *paths], timeout=60).returncode
    if code not in (0, 1):
        raise RuntimeError(f'the probe exited {code}')
    return code == 0


def home_owned(home, hold=0.0):
    """`__ssh-helper home-owned`: a launcher serves, or a server (or the kit) holds the owner lock. hold: how long
    the probe keeps the serving lock (upstream's: microseconds; longer here, so the kit's poll meets it often)."""
    return probe(hold, os.path.join(home, 'runtime', 'service-serving.lock'),
                 os.path.join(home, 'userdata', 'server-owner.sqlite'))


PROBE_HOLD = 0.004  # an SSH probe's hold, made long enough that the kit's 20 ms poll meets one every few polls
PROBES = 40  # how many probes a probing phase lasts: a count, not a time (under load each probe takes longer)
# and how many more it makes after the kit first met one (#550): a kit that took that probe for the launcher let go
# right then, and only a later probe finds the home free (ending at the meeting, the race tests often missed it)
PROBES_AFTER_MET = 10
PROBING_LIMIT = 300  # seconds: a probing phase that has not ended by then fails its test instead of hanging it


def kit_looks_for_the_launcher(test):
    """[(monotonic time a look began, whether it found the launcher)]: each of the kit's handover looks that found
    the serving lock held (handoff.launcher_serving), recorded as it ran."""
    from golive import handoff
    looks, real = [], handoff.launcher_serving

    def spy(home, svc, holders=None):
        began = time.monotonic()
        found = real(home, svc, holders)
        looks.append((began, found))
        return found
    patcher = mock.patch.object(handoff, 'launcher_serving', spy)
    patcher.start()
    test.addCleanup(patcher.stop)
    return looks


def kit_meets_probes(test):
    """An Event set once the kit's handover poll has found the serving lock held by another process than this
    one (an SSH probe: this process is the fake launcher), so a probing phase surely tested what it is about."""
    from golive import handoff
    met, real = threading.Event(), handoff.lock_holders

    def spy(path, *asked):
        pids = real(path, *asked)
        if pids and path.endswith(handoff.SERVING_LOCK) and pids - {os.getpid()}:
            met.set()
        return pids
    patcher = mock.patch.object(handoff, 'lock_holders', spy)
    patcher.start()
    test.addCleanup(patcher.stop)
    return met


class Prober:
    """SSH launches waiting in the launch script's `home_owned` loop (tunnel.ts), probing the serving lock, many
    times faster than upstream's once a second, at random intervals. A launch that finds the home free starts a
    hand server (race.launch). wait() returns after PROBES probes, and PROBES_AFTER_MET after the kit first met one
    (met: kit_meets_probes)."""

    def __init__(self, race, met):
        self.race, self.met, self.stop, self.probes = race, met, threading.Event(), 0
        self.done = threading.Event()  # enough probes, or a launch found the home free
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        home, last = self.race.m.home, None  # last: the probe count this phase ends at (once the kit met one)
        serving = os.path.join(home, 'runtime', 'service-serving.lock')
        if not os.path.exists(serving):  # a launcher of this home ran before (upstream creates it then)
            sqlite3.connect(serving).close()
        try:
            while not self.stop.wait(random.uniform(0.006, 0.03)):
                self.probes += 1
                if not home_owned(home, PROBE_HOLD):
                    self.race.launch('old')  # it looked already: it starts its own server now
                    return
                if last is None and self.met.is_set():
                    last = max(PROBES, self.probes + PROBES_AFTER_MET)
                if last is not None and self.probes >= last:
                    return
        finally:
            self.done.set()

    def wait(self):
        self.done.wait(PROBING_LIMIT)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()


def until(cond, timeout=10.0):
    """Whether cond() came true within timeout seconds. A test of the marker's renewer thread waits for what it waits
    for: a fixed sleep failed on a busy CI runner (the kit shards run test files side by side), where the thread did
    not get to run within 0.3 s although it renews every 0.05 s."""
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() >= end:
            return False
        time.sleep(0.01)
    return True


def reboot_drops_the_holder(home):
    """What a reboot (or an OOM kill) does to the kit's holder (#530): it is gone, and the owner lock with it."""
    pid = handoff.find_holder(home)
    assert pid is not None, 'no holder'
    os.kill(pid, signal.SIGKILL)
    end = time.monotonic() + 10
    while handoff.lock_holders(os.path.join(home, 'userdata', handoff.OWNER_LOCK)) and time.monotonic() < end:
        time.sleep(0.01)


class Race:
    """The SSH launches and the launcher on one fake machine; `log` says what each launch did."""

    def __init__(self, test, machine):
        self.t, self.m, self.log, self.hands, self.serving = test, machine, [], [], None
        test.addCleanup(self.close)

    def launch(self, kind, version=fx.LIVE):
        """kind: 'fresh', 'waited', or 'old' (an SSH client older than 0.1.10: it honours neither)."""
        home = self.m.home
        if kind == 'fresh' and upstream_wait_ms(home) is not None:
            return self.log.append((kind, 'waits: update marker'))
        if kind != 'old' and home_owned(home):
            return self.log.append((kind, 'waits: home owned'))
        pid_file = self.m.path(f'hand-{len(self.hands)}.pid')
        subprocess.run([sys.executable, '-I', '-c', HAND_SERVER, home, version, pid_file], check=True, timeout=10)
        for _ in range(500):
            if os.path.exists(pid_file) and os.path.getsize(pid_file):
                break
            time.sleep(0.01)
        with open(pid_file) as f:
            self.hands.append(int(f.read()))
        self.log.append((kind, f'started a hand server, pid {self.hands[-1]}'))

    def launcher(self, start_server, claims_serving=True):
        """The boot service's launcher: the serving lock first (new builds), then its server meets the owner lock
        (upstream's 250 ms busy timeout, given more room here); returns False when it idles."""
        if claims_serving:
            self.serving = sqlite3.connect(self.m.path('home/runtime/service-serving.lock'), isolation_level=None,
                                           check_same_thread=False)
            self.serving.execute('BEGIN EXCLUSIVE')
            self.launch('waited')  # a launch in the moment the launcher starts its server
        owner = os.path.join(self.m.home, 'userdata', 'server-owner.sqlite')
        end = time.monotonic() + 1.0
        while held(owner):
            if time.monotonic() >= end:
                return False
            time.sleep(0.01)
        start_server()
        return True

    def stopped(self):
        if self.serving is not None:
            self.serving.close()
            self.serving = None

    def close(self):
        self.stopped()
        for pid in self.hands:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


class RaceAdapter(fx.FakeAdapter):
    """FakeAdapter whose stop lets fresh launches look, and whose start lets launches look first (the incidents'
    second), then runs the launcher model."""

    def __init__(self, root, machine, race, claims_serving=True, on=None):
        super().__init__(root, machine, on)
        self.race, self.claims_serving, self.markers = race, claims_serving, []
        self.after_stop, self.before_start = ['fresh'], ['waited', 'fresh']
        self.probing = None  # kit_meets_probes(): the start probes (Prober) before its launcher claims the lock

    def stop(self):
        super().stop()
        self.race.stopped()
        self.markers.append(('after stop', upstream_wait_ms(self.machine.home)))
        for kind in self.after_stop:
            self.race.launch(kind)

    def start(self):
        self._svc(ActiveState='active', MainPID=os.getpid())  # systemd runs the launcher: the unit's main process
        self.markers.append(('before start', upstream_wait_ms(self.machine.home)))
        for kind in self.before_start:
            self.race.launch(kind)
        if self.probing is not None:
            with Prober(self.race, self.probing) as p:
                p.wait()
            self.probes = p.probes
        if not self.race.launcher(super().start, self.claims_serving):
            self._svc(ActiveState='active', MainPID=os.getpid())  # the launcher runs, its server idles
            self._record('start-idle')


def marker_since(test, version):
    """Count `version` as a build whose launcher takes the serving lock (a kit without handoff.py: nothing)."""
    try:
        from golive import handoff
    except ImportError:
        return
    patcher = mock.patch.object(handoff, 'SERVING_LOCK_SINCE', version)
    patcher.start()
    test.addCleanup(patcher.stop)


# Above the kernel's largest pid (PID_MAX_LIMIT): a number that is no process's pid here.
OTHER_NS = 4_194_304


def kit_cannot_see_its_own_lock(test):
    """The kit reads a /proc mounted from a pid namespace that is neither its own nor the service manager's (#550):
    /proc/locks lists the locks, but under that namespace's pids, so neither the kit's own lock nor the launcher's
    serving lock shows under a pid the kit knows. Only these two are modelled; every other lock reads as before.
    (A kit in a child pid namespace with a /proc of its own is another case: kit_in_a_child_pid_namespace.)"""
    real = handoff.lock_holders

    def other_pids(path, *asked):
        got = real(path, *asked)
        if got is not None and (path.startswith('/proc/self/fd/') or os.path.basename(path) == handoff.SERVING_LOCK):
            return {OTHER_NS + pid for pid in got}
        return got
    patcher = mock.patch.object(handoff, 'lock_holders', other_pids)
    patcher.start()
    test.addCleanup(patcher.stop)


def kit_in_a_child_pid_namespace(test, main_unit=None):
    """The kit runs in a child pid namespace with a /proc of its own (a container or sandbox; #580 round 2). Since
    Linux 4.12, /proc/locks leaves out every lock whose holder is not in that namespace (fs/locks.c locks_show), so
    the launcher's serving lock is not listed at all, while the kit's own lock is, under its own pid. The service's
    MainPID, a pid of the host's namespace, is no process in this /proc (main_unit None) or another process, in
    another unit (main_unit: that unit). Every other lock reads as before."""
    real = handoff.lock_holders

    def left_out(path, *asked):
        if os.path.basename(path) == handoff.SERVING_LOCK:
            return set() if real(path) is not None else None
        return real(path, *asked)
    patcher = mock.patch.object(handoff, 'lock_holders', left_out)
    patcher.start()
    test.addCleanup(patcher.stop)
    test.m.in_unit(os.getpid(), main_unit)  # the fakes' MainPID
    test.addCleanup(test.m.in_unit, os.getpid())


def launcher_serves(test):
    """T3 runs a build whose launcher holds runtime/service-serving.lock (serviceLauncher.ts #claimServing), in the
    unit's main process (the fakes' MainPID: this test process), until the service stops. A launcher the kit
    starts later is modelled by the test (Race.launcher)."""
    conn = sqlite3.connect(test.m.path('home/runtime/service-serving.lock'), isolation_level=None,
                           check_same_thread=False)
    conn.execute('BEGIN EXCLUSIVE')
    test.addCleanup(conn.close)
    test.serving = conn  # a test closes it: a launcher whose claim gave up
    stop = test.adapter.stop

    def stop_and_let_go(*args):
        conn.close()
        return stop(*args)
    test.adapter.stop = stop_and_let_go


def serving_lock_held_by_another_process(test):
    """The serving lock is held, but not by the unit's main process: a launcher that is not the service's main
    process (a wrapper script), as /proc/locks shows it. Returns that process's pid."""
    holder = subprocess.Popen(
        [sys.executable, '-I', '-c', 'import sqlite3, sys\nc = sqlite3.connect(sys.argv[1], isolation_level=None)\n'
         'c.execute("BEGIN EXCLUSIVE")\nprint("held", flush=True)\nsys.stdin.read()',
         test.m.path('home/runtime/service-serving.lock')],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    test.addCleanup(holder.wait)
    test.addCleanup(holder.stdout.close)
    test.addCleanup(holder.stdin.close)
    test.assertEqual(holder.stdout.readline(), 'held\n')
    return holder.pid


BLIND = "the kit cannot tell the boot service's launcher by its locks here"


class CopyRace(copy_t.CopyBase):
    def setUp(self):
        super().setUp()
        self.race = Race(self, self.m)
        self.adapter = RaceAdapter(self.m.root, self.m, self.race)
        marker_since(self, fx.LIVE)  # the fake live build's launcher takes the serving lock
        launcher_serves(self)  # and holds it now: the kit sees it before the stop (#580)

    def assert_no_hand_server(self):
        self.assertEqual(self.race.hands, [], self.race.log)

    def test_a_launch_that_waited_through_the_copy_finds_the_home_owned_until_the_new_launcher_serves(self):
        old = self.m.server.pid
        self.copy()
        self.assert_no_hand_server()
        self.assertEqual(self.race.log, [('fresh', 'waits: update marker'), ('waited', 'waits: home owned'),
                                         ('fresh', 'waits: update marker'), ('waited', 'waits: home owned')])
        self.assert_t3_runs_again(old)
        self.assertFalse(held(self.m.path('home/userdata/server-owner.sqlite')), 'the kit let go of the owner lock')
        [verify] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertEqual(verify['handover'], 'launcher')
        self.assertNotIn('renewFailed', verify)

    def test_ssh_launches_probing_the_serving_lock_during_the_start_never_free_the_home(self):
        """Review finding (handover phantom): the kit's poll meeting an SSH launch's own probe of the serving lock
        is not the launcher; before the fix the kit let go at the first one, and the next probe started a server."""
        self.adapter.after_stop, self.adapter.before_start = [], []
        self.adapter.probing = met = kit_meets_probes(self)
        old = self.m.server.pid
        self.copy()
        self.assertGreaterEqual(self.adapter.probes, PROBES)
        self.assertTrue(met.is_set(), 'the kit never met an SSH probe of the serving lock')
        self.assert_no_hand_server()
        self.assert_t3_runs_again(old)
        [verify] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertEqual(verify['handover'], 'launcher')

    def test_the_marker_is_upstream_s_valid_through_the_stop_and_removed_once_t3_is_verified(self):
        self.copy()
        for when, ms in self.adapter.markers:
            self.assertIsNotNone(ms, when)
            self.assertLessEqual(ms, TTL, when)
        self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress')))
        self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress.tmp')))
        [verify] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertEqual(verify['marker'], 'removed')

    def test_an_old_launcher_without_the_serving_lock_still_starts(self):
        marker_since(self, NEW)  # 0.1.9 is older: the kit lets go of the owner lock just before the start
        self.adapter.claims_serving = False
        self.adapter.before_start = ['fresh']  # (a launch in that moment is the backstop's: see CopyBackstop)
        old = self.m.server.pid
        self.copy()
        self.assert_t3_runs_again(old)
        self.assertNotIn('start-idle', self.calls())
        self.assert_no_hand_server()

    def test_a_marker_a_newer_update_wrote_is_left_alone(self):
        newer = json.dumps({'startedAt': int(time.time() * 1000), 'expiresAt': int(time.time() * 1000) + 5000},
                           separators=(',', ':'))

        def upstream_update(*args):
            self.m.write('home/runtime/desktop-update-in-progress', newer)
        self.adapter.on['start'] = upstream_update
        self.copy()
        with open(self.m.path('home/runtime/desktop-update-in-progress')) as f:
            self.assertEqual(f.read(), newer)
        [verify] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertTrue(verify['marker'].startswith('left'), verify)

    def test_a_copy_killed_in_the_gap_leaves_a_marker_that_runs_out_by_itself(self):
        self.killed("on['stop'] = kill")
        with open(self.m.path('home/runtime/desktop-update-in-progress')) as f:
            m = json.load(f)
        self.assertEqual(sorted(m), ['expiresAt', 'startedAt'])
        self.assertEqual(m['expiresAt'] - m['startedAt'], TTL)  # no renewal after the kill: gone within 60 s
        self.assertLessEqual(m['expiresAt'], time.time() * 1000 + TTL)
        self.assertFalse(held(self.m.path('home/userdata/server-owner.sqlite')))  # a dead kit holds no lock

    def test_a_marker_that_cannot_be_written_refuses_before_the_stop(self):
        os.chmod(self.m.path('home/runtime'), 0o500)
        self.addCleanup(os.chmod, self.m.path('home/runtime'), 0o755)
        with self.assertRaisesRegex(journal.Refused, 'update marker .* cannot be written.*T3 was not stopped'):
            self.copy()
        self.assertNotIn('stop', self.calls())

    def assert_refused_before_touching_anything(self, pattern):
        """Refused at plan time (#580): no guard, no pre hook, no stop, no marker; the same again on a rerun."""
        for _ in range(2):
            with self.assertRaisesRegex(journal.Refused, pattern):
                self.copy()
            self.assertEqual([c for c in self.calls() if c in ('run_detached', 'quiet', 'pre', 'post', 'stop')], [])
            self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress')))
            self.assertEqual([n for n in os.listdir(self.m.path('home/runtime')) if 'probe' in n or 'tmp' in n], [])

    def test_a_kit_that_cannot_see_its_own_lock_refuses_before_the_stop(self):
        """#550: it could not tell the launcher after the start, and would keep the owner lock until the new server
        gave up: T3 down for a minute. Refused before the guard and the pre hooks (#580), so nothing is touched and
        no SSH launch waits on a marker; run again, it refuses the same."""
        kit_cannot_see_its_own_lock(self)
        self.assert_refused_before_touching_anything(f"{BLIND} .*T3 would stay down.*; nothing was changed")

    def test_an_old_build_refuses_too_where_the_kit_is_blind(self):
        """#580 (lens A): an update caught at the stop restarts whatever build the service state names then
        (UpdateAtStop), possibly one that takes the serving lock: the copy cannot rule that out before the stop, so
        it refuses on such a host even while an old build runs. A host that sees its own lock still copies (the
        other tests here, and test_an_old_launcher_without_the_serving_lock_still_starts)."""
        marker_since(self, NEW)  # the live build takes no serving lock
        kit_cannot_see_its_own_lock(self)
        self.assert_refused_before_touching_anything(f"{BLIND} \\(/proc/locks does not list this process")

    def test_a_launcher_the_kit_cannot_see_holding_the_serving_lock_refuses_before_the_stop(self):
        """#580 (lens B): the kit sees its own lock, but the running launcher does not show as the serving lock's
        holder: a launcher that is not the service's main process (here: another process holds it), a kit in a
        child pid namespace, a lock of another kind. The handover would never find the new launcher either."""
        self.serving.close()  # the unit's main process does not hold it; another process does
        other = serving_lock_held_by_another_process(self)
        self.assert_refused_before_touching_anything(
            f"{BLIND} \\(/proc/locks lists pid {other} as the holder of runtime/service-serving.lock, not the boot "
            f"service's main process \\(pid {os.getpid()}\\)")

    def test_a_launcher_whose_claim_gave_up_does_not_stop_the_copy(self):
        """#580 (lens B): upstream's launcher waits 250 ms for the serving lock and then serves without it (an SSH probe
        held it then). Nobody holding it says nothing about the launcher the copy starts, which claims it again: the
        kit's own lock decides, and the copy goes on and hands the home to the new launcher. Run again: the same."""
        self.distinct_stamps()  # two copies: each its own second
        self.serving.close()
        old = self.m.server.pid
        self.copy()
        self.assert_t3_runs_again(old)
        self.assert_no_hand_server()
        [verify] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertEqual(verify['handover'], 'launcher')
        self.race.stopped()  # the new launcher's claim gave up too
        self.copy()
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_a_launcher_whose_claim_gave_up_on_a_host_blind_to_its_own_lock_refuses(self):
        """Nobody holding the serving lock falls back to the kit's own lock, and a blind kit still refuses."""
        self.serving.close()
        kit_cannot_see_its_own_lock(self)
        self.assert_refused_before_touching_anything(f"{BLIND} \\(/proc/locks does not list this process")

    def test_a_kit_in_a_child_pid_namespace_refuses_before_the_stop(self):
        """#580 round 2 (both lenses): in a child pid namespace with a /proc of its own, the kit sees its own lock
        but nobody on the serving lock, though the launcher holds it (the kernel leaves that lock out). The kit could
        never see the new launcher either: refused before anything is touched, the same on a rerun. Before, nobody
        holding fell back to the kit's own lock alone, and the copy went on."""
        kit_in_a_child_pid_namespace(self)
        self.assert_refused_before_touching_anything(
            f"{BLIND} \\(the boot service's main process \\(pid {os.getpid()}\\) is not in this /proc: a /proc of "
            "another pid namespace\\?\\).*; nothing was changed")

    def test_a_kit_in_a_child_pid_namespace_where_the_main_pid_is_another_process_refuses(self):
        """The same, where the host's MainPID is a pid in use in the kit's namespace too, by a process of another
        unit."""
        kit_in_a_child_pid_namespace(self, main_unit='some-shell.scope')
        self.assert_refused_before_touching_anything(
            f"{BLIND} \\(pid {os.getpid()}, the boot service's main process, is a process outside t3code.service "
            "in this /proc")

    def test_a_kit_that_goes_blind_during_the_pre_hooks_still_refuses_before_the_stop(self):
        """The last look before the stop checks again (#550): blind only from the pre hooks on, the copy refuses with
        T3 not stopped, runs the post hooks, and leaves no marker."""
        real = coldcopy._hooks

        def hooks(run, name, *args):
            if name == 'pre-hooks':
                kit_cannot_see_its_own_lock(self)
            return real(run, name, *args)
        with mock.patch.object(coldcopy, '_hooks', hooks):
            with self.assertRaisesRegex(journal.Refused, f'{BLIND} .*; T3 was not stopped'):
                self.copy()
        steps = [s['step'] for s in self.last_run()['steps']]
        self.assertIn('post-hooks', steps)
        self.assertNotIn('stop-service', steps)
        self.assertNotIn('stop', self.calls())
        self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress')))


class CopyBackstop(copy_t.CopyBase):
    """An SSH client older than 0.1.10 honours neither the marker nor the locks: the hand server it starts in the
    second after the stop is named at once, and the kit stops no server it did not start."""

    def setUp(self):
        super().setUp()
        from golive import handoff
        patcher = mock.patch.object(handoff, 'FOREIGN_GRACE', 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.race = Race(self, self.m)
        self.adapter = RaceAdapter(self.m.root, self.m, self.race)
        self.adapter.after_stop, self.adapter.before_start = ['old'], []

    def test_a_hand_server_in_the_gap_fails_the_copy_soon_and_says_what_to_do(self):
        with self.assertRaises(Exception) as cm:  # its owner lock first: the stop step cannot take it
            self.copy()
        [pid] = self.race.hands
        said = '\n'.join([str(cm.exception), *getattr(cm.exception, '__notes__', ())])
        # soon: the backstop named it, the start did not wait START_WAIT out (a bound on the wall clock instead failed
        # under load, #546)
        self.assertNotIn(f'within {coldcopy.START_WAIT} s', said)
        self.assertIn(f'T3 did not come back: a T3 server the boot service did not start holds the home: pid {pid}',
                      said)
        self.assertRegex(said, f'first quit or disconnect the T3 desktop app .*, then `kill {pid}`, then '
                               '`systemctl --user restart t3code.service`, then `t3-golive status`')
        os.kill(pid, 0)  # still running: not the kit's to stop
        self.assertIsNotNone(upstream_wait_ms(self.m.home))  # left to run out: T3 was not verified


class SwitchRace(switch_t.SwitchBase):
    """The 11-19 switch: a launch that waited through the switch's copy finds the home free in the second before the
    fork build's launcher takes it."""

    def setUp(self):
        super().setUp()
        self.race = Race(self, self.m)
        self.markers = []
        stop = self.adapter.stop

        def stop_and_look():
            stop()
            self.markers.append(('after stop', upstream_wait_ms(self.m.home)))
            self.race.launch('fresh')
        self.adapter.stop = stop_and_look

    probing = None  # kit_meets_probes(): `t3 update` installs while waiting launches probe, then restarts T3

    def fake_t3(self, binary, args, timeout):
        if args[0] != 'update':
            return super().fake_t3(binary, args, timeout)
        self.markers.append(('before update', upstream_wait_ms(self.m.home)))
        self.race.launch('waited')  # `t3 update` restarts the service: the incidents' second
        self.race.launch('fresh')
        if self.probing is not None:
            with Prober(self.race, self.probing) as p:
                p.wait()
            self.probes = p.probes
        mode, self.mode = self.mode, 'never'
        try:
            code, out = super().fake_t3(binary, args, timeout)
        finally:
            self.mode = mode
        if not self.race.launcher(lambda: self.m.spawn_server(fx.TARGET)):
            self.adapter._record('start-idle')
        return code, out

    def test_a_launch_that_waited_through_the_switch_finds_the_home_owned_and_the_switch_verifies(self):
        marker_since(self, fx.TARGET)
        self.rehearsed()
        self.switch()
        self.assertEqual(self.race.hands, [], self.race.log)
        self.assertEqual([k for k, _ in self.race.log], ['fresh', 'waited', 'fresh', 'waited'])
        for when, ms in self.markers:
            self.assertIsNotNone(ms, when)
        self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress')))
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_a_kit_that_cannot_see_its_own_lock_refuses_before_the_stop(self):
        """#550: the target and the way back (the old build) take the serving lock: the switch refuses before the
        stop where the kit could not tell their launcher."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        kit_cannot_see_its_own_lock(self)
        self.rehearsed()
        self.assert_refused_before_touching_anything(f'{BLIND} .*; nothing was changed')

    def assert_refused_before_touching_anything(self, pattern):
        """Refused at plan time (#580): before keep-runtime, the guard and the pre hooks; the same on a rerun."""
        for _ in range(2):
            with self.assertRaisesRegex(journal.Refused, pattern):
                self.switch()
            self.assertEqual([s['step'] for s in self.last_run()['steps']], [])
            self.assertEqual([c for c in self.calls() if c in ('run_detached', 'quiet', 'pre', 'post', 'stop')], [])
            self.assertEqual(self.server()['version'], fx.LIVE)
            self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress')))

    def test_an_old_build_and_target_refuse_too_where_the_kit_is_blind(self):
        """#580 (lens A): `t3 update` may land on another build than the target (the service state names it then);
        the switch cannot rule out one that takes the serving lock, so a blind host refuses even here."""
        marker_since(self, NEW)
        kit_cannot_see_its_own_lock(self)
        self.rehearsed()
        self.assert_refused_before_touching_anything(f'{BLIND} \\(/proc/locks does not list this process')

    def test_a_target_whose_claim_gave_up_and_that_fails_verify_is_put_back_by_w1(self):
        """#580 (lens B): the target came up, its launcher's claim of the serving lock gave up (upstream serves on
        without it), and verify failed. The automatic W1 looks at the running launcher before its stop: nobody holding
        the lock falls back to the kit's own lock, so W1 puts T3 back (before, it refused, and the unverified target
        kept running)."""
        marker_since(self, fx.LIVE)  # the old build and the target both take the serving lock
        launcher_serves(self)
        self.tamper = True  # verify fails: not the rehearsed build
        real = self.fake_t3

        def update_then_claim_gives_up(binary, args, timeout):
            got = real(binary, args, timeout)
            if args[:2] == ['update', fx.TARGET]:
                self.race.stopped()  # T3 runs the target; nobody holds the serving lock
            return got
        self.rehearsed()
        with mock.patch.object(switch, '_t3', update_then_claim_gives_up), self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('rolled back', str(cm.exception))
        self.assertNotIn('putting T3 back failed', str(cm.exception))
        run = self.last_run()
        self.assertEqual([s['step'] for s in run['steps'] if s['phase'] == 'done'][-4:],
                         ['verify', 'links', 'rolled-back', 'post-hooks'])  # links: the user's t3 moved back
        with open(self.m.path('home/runtime/service-state.json')) as f:
            self.assertEqual(json.load(f)['activeVersion'], fx.LIVE)
        self.assertEqual(self.race.hands, [], self.race.log)

    def test_ssh_launches_probing_through_the_update_never_free_the_home(self):
        marker_since(self, fx.TARGET)
        self.probing = kit_meets_probes(self)
        self.rehearsed()
        self.switch()
        self.assertEqual(self.race.hands, [], self.race.log)
        self.assertGreaterEqual(self.probes, PROBES)
        self.assertTrue(self.probing.is_set(), 'the kit never met an SSH probe of the serving lock')
        [verify] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertEqual(verify['handover'], 'launcher')


class SwitchBackstop(switch_t.SwitchBase):
    """An SSH client older than 0.1.10 starts a hand server while `t3 update` restarts T3 (a target that takes no
    serving lock: the kit let go before the start). Verify stops on it, and W1 refuses to restore under it: the
    switch says so, and what to do."""

    def setUp(self):
        super().setUp()
        from golive import handoff
        patcher = mock.patch.object(handoff, 'FOREIGN_GRACE', 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.race = Race(self, self.m)

    def fake_t3(self, binary, args, timeout):
        if args[0] != 'update':
            return super().fake_t3(binary, args, timeout)
        mode, self.mode = self.mode, 'never'
        try:
            code, out = super().fake_t3(binary, args, timeout)
        finally:
            self.mode = mode
        self.race.launch('old')
        return code, out

    def test_verify_stops_on_it_w1_refuses_and_the_switch_says_where_t3_stands(self):
        self.rehearsed()
        began = time.monotonic()
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertLess(time.monotonic() - began, 60)
        [pid] = self.race.hands
        said = str(cm.exception)
        self.assertIn(f'verify failed: a T3 server the boot service did not start holds the home: pid {pid}', said)
        self.assertIn('the way back W1 was refused too', said)
        self.assertRegex(said, f'first quit or disconnect the T3 desktop app .*, then `kill {pid}`, then '
                               '`t3-golive back --way w1 --lose-work-since ')
        self.assertNotIn('systemctl --user restart', said)
        os.kill(pid, 0)  # still running: not the kit's to stop
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertNotIn('stop-service', [s['step'] for s in run['steps']])  # W1 changed nothing
        self.assertEqual(self.live_version(), fx.TARGET)
        # the remedy works: the server gone, W1 by hand goes back
        os.kill(pid, signal.SIGKILL)
        for _ in range(500):
            if live._proc(pid) is None:
                break
            time.sleep(0.01)
        at = coldcopy.read_manifest(self.started_data('stopping', run)['copy'])['createdAt']
        got = back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at, say=self.said.append)
        self.assertEqual(got['version'], fx.LIVE)

    def live_version(self):
        with open(self.m.path('home/runtime/service-state.json')) as f:
            return json.load(f)['activeVersion']


class W1Gap(back_t.BackBase):
    def setUp(self):
        super().setUp()
        self.take_copy()
        self.switch()

    def test_w1_keeps_the_marker_and_the_owner_lock_from_its_stop_to_its_update(self):
        seen = []

        def look(*args):
            seen.append((upstream_wait_ms(self.m.home), held(self.m.path('home/userdata/server-owner.sqlite'))))
        self.adapter.on['stop'] = look
        restore = coldcopy.restore

        def look_then_restore(*args, **kw):
            look()
            return restore(*args, **kw)
        with mock.patch.object(coldcopy, 'restore', side_effect=look_then_restore):
            self.back('w1', lose_work_since=self.at)
        self.assertIsNotNone(seen[0][0])
        self.assertEqual(seen[1][1], True)  # the kit holds the home from its stop on: no free second
        self.assertFalse(os.path.exists(self.m.path('home/runtime/desktop-update-in-progress')))

    def test_w1_refuses_while_a_server_the_boot_service_did_not_start_serves_the_home(self):
        race = Race(self, self.m)
        self.adapter.stop()
        race.launch('waited')
        before = self.m.snapshot()
        with self.assertRaisesRegex(journal.Refused, f'kill {race.hands[0]}.*nothing was changed'):
            self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.m.snapshot(), before)

    def test_a_w1_rerun_behind_its_own_stop_never_says_to_start_t3(self):
        """Review finding (refusal remedy): a W1 that stopped and disabled T3 and failed half-way holds T3 stopped
        on purpose; a hand server that took the home since must not lead the owner to start the service."""
        with mock.patch.object(coldcopy, 'restore', side_effect=RuntimeError('disk gone')):
            with self.assertRaisesRegex(RuntimeError, 'disk gone'):
                self.back('w1', lose_work_since=self.at)
        self.assertFalse(self.adapter.service()['enabled'])
        race = Race(self, self.m)
        race.launch('waited')
        self.assertEqual(race.log[-1], ('waited', 'waits: home owned'))  # the kit's holder keeps it owned (#530)
        reboot_drops_the_holder(self.m.home)  # ... until the machine reboots: then a hand server may take the home
        race.launch('waited')
        calls = len(self.calls())
        with self.assertRaises(journal.Refused) as cm:
            self.back('w1', lose_work_since=self.at)
        said = str(cm.exception)
        self.assertRegex(said, f'first quit or disconnect the T3 desktop app .*, then `kill {race.hands[0]}`, then '
                               f'run `t3-golive back --way w1 --lose-work-since {self.at}` again; do not start '
                               't3code.service')
        self.assertNotIn('systemctl --user restart', said)
        self.assertEqual(self.calls()[calls:], [])  # nothing started or stopped
        self.assertEqual(self.last_run()['end']['result'], 'failed')  # it follows a stopped back: still unsettled

    def test_a_w1_whose_marker_cannot_be_written_refuses_before_saying_it_stops_t3(self):
        os.chmod(self.m.path('home/runtime'), 0o500)
        self.addCleanup(os.chmod, self.m.path('home/runtime'), 0o755)
        calls = len(self.calls())
        with self.assertRaisesRegex(journal.Refused, 'update marker .* cannot be written.*T3 was not stopped'):
            self.back('w1', lose_work_since=self.at)
        self.assertNotIn('stop', self.calls()[calls:])
        self.assertFalse(any('stopping T3' in s for s in self.said), self.said)
        self.assertTrue(self.adapter.service()['active'])

    def test_a_w1_where_the_kit_cannot_see_its_own_lock_refuses_before_saying_it_stops_t3(self):
        """#550: W1's update starts the old build, which takes the serving lock here. Refused before the runtime is
        put back and the pre hooks run (#580): nothing changed, the same on a rerun."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        kit_cannot_see_its_own_lock(self)
        before = self.m.snapshot()
        calls = len(self.calls())
        for _ in range(2):
            with self.assertRaises(journal.Refused) as cm:
                self.back('w1', lose_work_since=self.at)
            said = str(cm.exception)
            self.assertRegex(said, f'{BLIND} .*; nothing was changed')
            # the remedy (#580, lens A): a restart would start the build W1 leaves again; a stop by hand lets W1 go on
            self.assertIn('to go back anyway, stop T3 (`systemctl --user stop t3code.service`), then at once run '
                          f'`t3-golive back --way w1 --lose-work-since {self.at}`', said)
            self.assertIn('until it runs, T3 is stopped with no update marker and no owner lock', said)
            self.assertNotIn('systemctl --user restart', said)
        self.assertEqual(self.calls()[calls:], [])
        self.assertEqual(self.m.snapshot(), before)
        self.assertFalse(any('stopping T3' in s for s in self.said), self.said)
        self.assertTrue(self.adapter.service()['active'])
        self.assertTrue(self.adapter.service()['enabled'])
        self.adapter.stop()  # the remedy, followed: W1 goes on, says what it may cost, and ends ok
        got = self.back('w1', lose_work_since=self.at)
        self.assertEqual(got['version'], fx.LIVE)
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual(len([s for s in self.said if s.startswith(f'note: {BLIND}')]), 1, self.said)

    def fail_service_from_blind(self, after=0):
        """In W1's pre-stop look (back._blind), `systemctl show` fails, after `after` reads that work (a failure in
        the backstop's read just before it is an error that changed nothing: refuse_foreign)."""
        real_blind, real_service, left = back._blind, self.adapter.service, []

        def service(*args, **kw):
            if left == [] or left[0] > 0:
                if left:
                    left[0] -= 1
                return real_service(*args, **kw)
            raise back.osadapter.AdapterError('systemctl --user show t3code.service exited 1: no user bus')

        def blind(*args, **kw):
            left[:] = [after]
            try:
                return real_blind(*args, **kw)
            finally:
                left[:] = []
        self.adapter.service = service
        return mock.patch.object(back, '_blind', blind)

    def test_a_w1_that_cannot_read_the_service_refuses_and_names_no_stop_by_hand(self):
        """#580 round 2 (lens A minor 2, lens B minor 3): W1 cannot tell whether T3 runs, nor look at its launcher.
        It refuses before anything changes, the same on a rerun, and does not offer the stop by hand (it would fail
        too, and the rerun would count the service as running again: a loop). Before, it read the unreadable
        service as running, then found no live server and checked only its own lock: it went on."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        before = self.m.snapshot()
        calls = len(self.calls())
        with self.fail_service_from_blind():
            for _ in range(2):
                with self.assertRaises(journal.Refused) as cm:
                    self.back('w1', lose_work_since=self.at)
                said = str(cm.exception)
                self.assertRegex(said, 'the boot service cannot be read \\(.*no user bus\\), so the kit cannot tell '
                                       'whether T3 runs.*run the same W1 again once `systemctl --user show '
                                       't3code.service` works; nothing was changed')
                self.assertNotIn('systemctl --user stop', said)
        self.assertEqual(self.calls()[calls:], [])
        self.assertEqual(self.m.snapshot(), before)
        self.assertFalse(any('stopping T3' in s for s in self.said), self.said)

    def test_a_w1_whose_look_at_the_launcher_cannot_read_the_service_names_no_stop_by_hand(self):
        """The same when only the look at the launcher (handoff.launcher_unseen) cannot read the service."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        before = self.m.snapshot()
        with self.fail_service_from_blind(after=2):  # W1's own read and the live server's work
            with self.assertRaises(journal.Refused) as cm:
                self.back('w1', lose_work_since=self.at)
        said = str(cm.exception)
        self.assertRegex(said, f"{BLIND} \\(the boot service cannot be read: .*no user bus\\).*; run the same W1 "
                               "again once `systemctl --user show t3code.service` works; nothing was changed")
        self.assertNotIn('systemctl --user stop', said)
        self.assertEqual(self.m.snapshot(), before)

    def test_a_w1_in_a_child_pid_namespace_refuses_before_saying_it_stops_t3(self):
        """#580 round 2: W1 starts the old build, which takes the serving lock; the kit cannot see the launcher's
        lock (a /proc of its own), so it refuses with nothing changed, twice."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        kit_in_a_child_pid_namespace(self)
        before = self.m.snapshot()
        for _ in range(2):
            with self.assertRaisesRegex(journal.Refused, f"{BLIND} \\(the boot service's main process .* is not in "
                                                         "this /proc.*; nothing was changed"):
                self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.m.snapshot(), before)
        self.assertTrue(self.adapter.service()['active'])

    def test_a_w1_rerun_on_a_host_that_went_blind_after_its_stop_goes_on_and_says_so(self):
        """#580 (lens A): a W1 that stopped T3 and failed half-way; the host became blind since (a /proc of another
        pid namespace). The rerun cannot make the gap any worse (T3 is down already): it goes on, ends ok, and says
        that T3 may take about a minute to come up, never that "T3 was not stopped"."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        with mock.patch.object(coldcopy, 'restore', side_effect=RuntimeError('disk gone')):
            with self.assertRaisesRegex(RuntimeError, 'disk gone'):
                self.back('w1', lose_work_since=self.at)
        self.assertFalse(self.adapter.service()['active'])
        kit_cannot_see_its_own_lock(self)
        got = self.back('w1', lose_work_since=self.at)
        self.assertEqual(got['version'], fx.LIVE)
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        notes = [s for s in self.said if s.startswith(f'note: {BLIND}')]
        self.assertEqual(len(notes), 1, self.said)
        self.assertIn('T3 is stopped already, so this W1 goes on', notes[0])
        self.assertIn("as its update is a pending trial, that trial's database backup may be lost", notes[0])
        self.assertNotIn('T3 was not stopped', ' '.join(self.said))


class Holder(back_t.BackBase):
    """#530: a W1 that stopped T3 keeps the home owned past its own end (a failure, a kill), by the kit's holder
    unit, until a run hands it to T3's launcher, settle stops it, or the machine reboots. Each test fails on a kit
    that held the owner lock only in its own process (gone with the run)."""

    def setUp(self):
        super().setUp()
        self.take_copy()
        self.switch()

    def launches_after_the_run(self):
        """What SSH launches do once the kit run is gone and its marker ran out (60 s later)."""
        marker = self.m.path('home/runtime/desktop-update-in-progress')
        if os.path.exists(marker):
            os.unlink(marker)
        race = Race(self, self.m)
        race.launch('fresh')
        race.launch('waited')
        return race

    def assert_owned_after_the_run(self):
        race = self.launches_after_the_run()
        self.assertEqual(race.log, [('fresh', 'waits: home owned'), ('waited', 'waits: home owned')])

    def status(self):
        with mock.patch.object(live, 'http_answers', return_value=(True, 'answers')):
            code, out, err = self.main('status')
        return code, out + err

    def failed_w1(self):
        with mock.patch.object(coldcopy, 'restore', side_effect=RuntimeError('disk gone')):
            with self.assertRaisesRegex(RuntimeError, 'disk gone'):
                self.back('w1', lose_work_since=self.at)

    def facts(self, step, run=None):
        return [s['data'] for s in (run or self.last_run())['steps'] if (s['step'], s['phase']) == (step, 'done')]

    def holders(self):
        return [c for c in self.m.calls('fake-adapter-calls.jsonl') if c[0] == 'run_detached' and c[2][1:2] == ['hold']]

    def assert_rerun_hands_the_home_to_t3(self, adopted):
        n = len(self.holders())
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual(self.live_version(), fx.LIVE)
        self.assertEqual(len(self.holders()), n + (not adopted))  # an earlier run's holder is taken over: no second
        if adopted:
            self.assertEqual(self.facts('stop-service')[0]['holderFrom'], 'an earlier run that stopped T3')
        self.assertIsNone(handoff.find_holder(self.m.home))  # handed to the launcher: T3 owns its home again

    def test_a_w1_that_fails_after_its_stop_leaves_the_home_owned(self):
        self.failed_w1()
        self.assert_owned_after_the_run()
        holder = handoff.find_holder(self.m.home)
        self.assertEqual(self.facts('stop-service')[0],
                         {'holder': holder, 'holderUnit': handoff.holder_unit(self.m.home)})
        self.assertEqual(self.holders()[0][1:], [handoff.holder_unit(self.m.home),
                                                 [coldcopy.KIT_BIN, 'hold', '--home', os.path.realpath(self.m.home)]])
        self.assert_rerun_hands_the_home_to_t3(adopted=True)

    def test_a_killed_w1_leaves_the_home_owned_and_its_rerun_takes_the_holder_over_with_no_gap(self):
        self.killed('coldcopy.restore = lambda *a, **kw: kill()')  # SIGKILL: no finally or exit handler runs
        self.assert_owned_after_the_run()
        seen = []
        self.adapter.on['stop'] = lambda *a: seen.append(home_owned(self.m.home))
        self.assert_rerun_hands_the_home_to_t3(adopted=True)
        self.assertEqual(seen, [True])  # owned while the rerun stops T3 again, before it takes anything itself

    def test_a_resumed_verify_lets_a_holder_still_there_go_to_the_running_t3(self):
        """The backstop: the update hands the home over before it is journalled done, so a W1 killed after it leaves
        no holder; one that is there anyway when a rerun resumes at the verify (the service runs T3) must go, or T3
        could not open its home."""
        self.killed('coldcopy._wait_started = kill')
        self.assertIsNone(handoff.find_holder(self.m.home))
        self.adapter.run_detached(handoff.holder_unit(self.m.home),
                                  [coldcopy.KIT_BIN, *handoff.holder_args(self.m.home)])
        for _ in range(500):
            holder = handoff.find_holder(self.m.home)
            if holder is not None:
                break
            time.sleep(0.01)
        self.assertIsNotNone(holder)
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.started(), ['follows', 'resume', 'verify', 'post-hooks'])
        self.assertEqual(self.facts('verify')[0]['holderLetGo'], holder)
        self.assertIsNone(handoff.find_holder(self.m.home))
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_a_w1_killed_mid_update_to_a_build_with_no_serving_lock_had_let_the_holder_go(self):
        self.m.write('kill-after-update', '')
        self.killed('')
        os.unlink(self.m.path('kill-after-update'))
        self.assertIsNone(handoff.find_holder(self.m.home))  # such a build's server must take the home itself
        self.assertEqual(self.facts('stop-service')[0]['holderUnit'], handoff.holder_unit(self.m.home))

    def test_status_and_check_name_the_holder(self):
        self.failed_w1()
        unit = handoff.holder_unit(self.m.home)
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn(f"the kit's holder {unit}", out)
        code, out, err = self.main('check')
        self.assertEqual(code, 1)
        self.assertIn(f"the kit's holder {unit}", out + err)
        self.assertIn('`t3-golive settle` stops it', out + err)

    def test_settle_stops_the_holder_and_a_second_settle_finds_none(self):
        self.failed_w1()
        holder = handoff.find_holder(self.m.home)
        code, out, err = self.main('settle', '--reason', 'put the home right by hand')
        self.assertEqual(code, 0, err)
        self.assertIn(f"stopped the kit's holder {handoff.holder_unit(self.m.home)} (pid {holder})", out)
        self.assertIsNone(handoff.find_holder(self.m.home))
        self.assertFalse(home_owned(self.m.home))  # the owner said the home is right: T3 may start on it
        code, out, err = self.main('settle', '--reason', 'again')
        self.assertEqual(code, 0, err)
        self.assertNotIn('holder', out)
        self.assertNotIn('home holder', self.status()[1])

    def test_after_a_reboot_there_is_no_holder_and_a_rerun_takes_a_new_one(self):
        self.failed_w1()
        reboot_drops_the_holder(self.m.home)
        self.assertIsNone(handoff.find_holder(self.m.home))
        out = self.status()[1]
        self.assertNotIn(handoff.holder_unit(self.m.home), out)
        # a known gap, said where the owner looks: the home is free, an SSH launch may take it (lens A)
        self.assertIn(f'home holder: {back.NO_HOLDER}', out)
        self.assert_rerun_hands_the_home_to_t3(adopted=False)
        self.assertNotIn('home holder', self.status()[1])

    def test_a_w1_whose_update_returns_without_t3_up_leaves_the_home_owned(self):
        """Lens review (blocking): to a build that takes the serving lock, `t3 update` exits non-zero (or times out),
        or the build never comes up: the handover's timeout must not let the holder go while T3 is not running."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        self.m.write('update.code', '3')
        with self.assertRaisesRegex(RuntimeError, 'exited 3'):
            self.back('w1', lose_work_since=self.at)
        os.unlink(self.m.path('update.code'))
        self.assertFalse(self.adapter.service()['active'])
        self.assertIsNotNone(handoff.find_holder(self.m.home))
        self.assert_owned_after_the_run()
        self.assert_rerun_hands_the_home_to_t3(adopted=True)  # run again: the same holder, then T3's

    def test_a_w1_whose_build_never_comes_up_keeps_the_home_owned_through_its_reruns(self):
        """The same, when `t3 update` exits 0 but the build never runs (a crash loop): the verify fails, and a rerun
        (it only verifies again) keeps the home owned too."""
        marker_since(self, fx.LIVE)
        launcher_serves(self)
        self.m.write('never-starts', fx.LIVE)
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, 'did not come back'):
                self.back('w1', lose_work_since=self.at)
            self.assertFalse(self.adapter.service()['active'])
            self.assertIsNotNone(handoff.find_holder(self.m.home))
            self.assert_owned_after_the_run()

    def test_with_proc_locks_unreadable_no_holder_starts_and_a_rerun_still_ends_ok(self):
        """Lens review (major): a holder the kit cannot see in /proc/locks could never be adopted or stopped (status,
        settle and a rerun would all miss it), so none is started; the journal says why."""
        with mock.patch.object(handoff, 'lock_holders', return_value=None):
            self.failed_w1()
            facts = self.facts('stop-service')[0]
            self.assertEqual(self.holders(), [])
            self.assertIsNone(facts['holder'])
            self.assertIn('/proc/locks cannot be read', facts['holderError'])
            self.back('w1', lose_work_since=self.at)  # run again, still blind: no unit of that name is in the way
            self.assertEqual(self.last_run()['end']['result'], 'ok')
            self.assertEqual(self.holders(), [])

    def test_a_holder_unit_status_cannot_see_in_proc_locks_is_named_by_its_unit(self):
        """Old state: a holder left by a run that could read /proc/locks, then a status that cannot."""
        self.failed_w1()
        unit = handoff.holder_unit(self.m.home)
        with mock.patch.object(handoff, 'lock_holders', return_value=None):
            code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn(f'holder unit {unit} is active, and /proc/locks cannot be read', out)
        self.assertIn(f'`systemctl --user stop {unit}`', out)

    def test_with_no_transient_unit_the_run_holds_the_home_itself_and_says_so(self):
        self.adapter.holder_up = False
        self.failed_w1()
        facts = self.facts('stop-service')[0]
        self.assertIsNone(facts['holder'])
        self.assertIn('this run holds the home itself: it is free once the run ends', facts['holderError'])
        self.assertFalse(home_owned(self.m.home))  # the old behaviour, named in the journal
        self.back('w1', lose_work_since=self.at)  # and a W1 still runs and ends ok without one
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertIsNone(handoff.find_holder(self.m.home))


    def test_the_units_command_line_holds_the_home_until_stopped(self):
        """`t3-golive hold --home <home>`, as the holder's unit runs it: no machine file needed; SIGTERM ends it."""
        p = subprocess.Popen([sys.executable, '-I', '-B', coldcopy.KIT_BIN, *handoff.holder_args(self.m.home)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={})
        self.addCleanup(lambda: p.poll() is None and (p.kill(), p.wait()))
        for _ in range(1000):
            if handoff.find_holder(self.m.home) is not None or p.poll() is not None:
                break
            time.sleep(0.01)
        self.assertEqual(handoff.find_holder(self.m.home), p.pid)
        p.terminate()
        out, err = p.communicate(timeout=30)
        self.assertEqual((p.returncode, err), (0, ''))
        self.assertIn('until stopped', out)
        self.assertIsNone(handoff.find_holder(self.m.home))


class SwitchHolder(switch_t.SwitchBase):
    """#530 for the switch: killed after its stop, the home stays owned until its guard puts T3 back."""

    def killed_after_the_stop(self):
        self.rehearsed()
        run = self.kill_after('stopping', 'done')  # a BaseException: the run's own cleanup leaves the holder be
        os.unlink(self.m.path('home/runtime/desktop-update-in-progress'))  # the marker ran out
        self.assertTrue(home_owned(self.m.home))  # before #530: free once the killed run was gone
        self.assertIsNotNone(handoff.find_holder(self.m.home))
        return run

    def test_a_killed_switch_keeps_the_home_owned_until_its_guard_hands_it_to_the_old_build(self):
        run = self.killed_after_the_stop()
        self.guard(run['id'], wait=True)
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertIsNone(handoff.find_holder(self.m.home))

    def test_a_switch_whose_target_never_comes_up_keeps_the_home_owned_until_its_guard_puts_t3_back(self):
        """Lens review (blocking): `t3 update` exits 0, but the target build never runs (a crash loop): the
        handover's timeout must leave the holder, so the home is owned through the verify and a kill there."""
        marker_since(self, fx.TARGET)  # a target whose launcher takes the serving lock
        self.mode = 'down'
        self.m.write('never-starts', fx.TARGET)
        self.rehearsed()
        run = self.kill_after('update', 'done')
        os.unlink(self.m.path('home/runtime/desktop-update-in-progress'))  # the marker ran out
        self.assertFalse(self.adapter.service()['active'])
        self.assertIsNotNone(handoff.find_holder(self.m.home))
        self.assertTrue(home_owned(self.m.home))
        self.guard(run['id'], wait=True)  # its W1 adopts the holder and hands it to the old build
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertIsNone(handoff.find_holder(self.m.home))

    def test_a_guard_that_cannot_read_the_journal_leaves_a_disabled_t3_stopped_and_held(self):
        """Lens review (minor): the switch never disables T3, its W1 does on purpose (the home may be
        half-restored): the fail-open start must not start it there, nor free the home."""
        run = self.killed_after_the_stop()
        self.adapter.disable()
        with open(os.path.join(self.m.state, 'journal.jsonl'), 'ab') as f:
            f.write(b'not json\n')
        self.assertIn('is not enabled: left stopped', ' '.join(self.guard(run['id'])))
        self.assertFalse(self.adapter.service()['active'])
        self.assertIsNotNone(handoff.find_holder(self.m.home))
        self.assertNotIn('start', self.calls())

    def test_a_guard_that_cannot_read_the_journal_hands_the_holder_to_the_t3_it_starts(self):
        run = self.killed_after_the_stop()
        with open(os.path.join(self.m.state, 'journal.jsonl'), 'ab') as f:
            f.write(b'not json\n')
        self.assertIn('unreadable', ' '.join(self.guard(run['id'])))
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertIsNone(handoff.find_holder(self.m.home))


class Marker(unittest.TestCase):
    """The marker as upstream writes and reads it (DesktopUpdateMarker.ts; tests/contract.test.py pins the code)."""

    def setUp(self):
        from golive import handoff
        self.h = handoff
        self.m = fx.Machine()
        self.addCleanup(self.m.close)
        os.makedirs(self.m.path('home/runtime'))

    def test_publish_writes_upstream_s_format_through_a_temp_file(self):
        data = self.h.publish(self.m.home)
        m = json.loads(data)
        self.assertEqual(list(m), ['startedAt', 'expiresAt'])
        self.assertEqual(m['expiresAt'] - m['startedAt'], TTL)
        self.assertNotIn(b' ', data)  # JSON.stringify's compact form
        self.assertFalse(os.path.exists(self.h.marker_path(self.m.home) + '.tmp'))
        self.assertAlmostEqual(upstream_wait_ms(self.m.home), TTL, delta=2000)
        self.assertAlmostEqual(self.h.remaining_ms(self.m.home), TTL, delta=2000)

    def test_a_wall_clock_that_steps_back_after_the_write_keeps_the_marker_valid(self):
        """Issue #546: on a WSL2 guest the wall clock stepped back 150 ms; upstream's reader drops a marker that
        started after its now, and an SSH launch right after the stop then started its own server."""
        self.h.publish(self.m.home)
        now = time.time()
        with mock.patch('time.time', return_value=now - 0.5):
            self.assertIsNotNone(upstream_wait_ms(self.m.home))
            self.assertIsNotNone(self.h.remaining_ms(self.m.home))

    def test_upstream_s_launch_script_reads_it(self):
        """The launch script's own node reader (tunnel.ts, between its NODE markers), run on the kit's marker."""
        node = NODE
        if node is None:
            self.skipTest('no node')
        # In the tooling_tests sparse checkout (.github/workflows/fork-tests.yml): a missing file fails, never skips.
        tunnel = os.path.join(fx.KIT, '..', '..', 'packages', 'ssh', 'src', 'tunnel.ts')
        with open(tunnel, encoding='utf-8') as f:
            text = f.read()
        start = text.index("<<'NODE'\n", text.index('update_remaining() {')) + len("<<'NODE'\n")
        script = text[start:text.index('\nNODE\n', start)].replace('@@T3_UPDATE_TTL_MS@@', str(TTL))
        self.h.publish(self.m.home)
        p = subprocess.run([node, '-', self.h.marker_path(self.m.home)], input=script, capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertGreater(int(p.stdout.strip()), 0)  # it waits
        with open(self.h.marker_path(self.m.home), 'w') as f:
            f.write('{"startedAt":1,"expiresAt":2}')
        p = subprocess.run([node, '-', self.h.marker_path(self.m.home)], input=script, capture_output=True, text=True,
                           timeout=30)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, ''), p.stderr)  # an expired one: it does not

    def test_a_gap_renews_the_marker_and_closing_it_leaves_it_to_run_out(self):
        with mock.patch.object(self.h, 'RENEW', 0.05):
            g = self.h.open_gap(self.m.home)
            first = g.written
            self.assertTrue(until(lambda: g.written != first), 'the marker was not written again within 10 s')
            self.h.close(self.m.home)
        self.assertTrue(os.path.exists(self.h.marker_path(self.m.home)))
        self.assertIsNotNone(upstream_wait_ms(self.m.home))
        self.assertEqual(self.h.served(self.m.home), {'marker': None})  # closed: nothing open any more

    def test_starting_lets_go_once_the_launcher_serves_or_after_the_wait(self):
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        lock = coldcopy.hold_owner_lock(userdata, 0)
        g = self.h.Gap(self.m.home)
        g.adopt(lock)
        owner = os.path.join(userdata, 'server-owner.sqlite')
        seen = []

        def launcher():
            seen.append(held(owner))
            serving = sqlite3.connect(self.m.path('home/runtime/service-serving.lock'), isolation_level=None)
            serving.execute('BEGIN EXCLUSIVE')
            for _ in range(200):
                if not held(owner):
                    break
                time.sleep(0.01)
            seen.append(held(owner))
            serving.close()
        g.starting(launcher, NEW, self.service)
        self.assertEqual(seen, [True, False])  # held up to the serving lock, then handed over
        self.assertEqual(g.handover, 'launcher')
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        with mock.patch.object(self.h, 'HANDOVER_WAIT', 0.1):
            began = time.monotonic()
            g.starting(lambda: None, NEW, self.service)  # no launcher comes up
        self.assertEqual(g.handover, 'timeout')
        self.assertFalse(held(owner))
        self.assertLess(time.monotonic() - began, 5)

    def service(self, timeout=None):
        """The boot service as adapter.service() reads it: this process stands in for its launcher."""
        return {'active': True, 'mainPid': os.getpid()}

    def test_a_probe_loop_on_the_serving_lock_is_not_the_launcher(self):
        """Review finding (handover phantom), at the unit: SSH probes flicker the serving lock all through a long
        start; the owner lock stays held until the launcher (the service's main process) takes the serving lock.
        Issue #546: a rule of "held on every poll for 100 ms" took the probes for the launcher under load."""
        userdata, runtime = self.m.path('home/userdata'), self.m.path('home/runtime')
        os.makedirs(userdata)
        serving = os.path.join(runtime, 'service-serving.lock')
        sqlite3.connect(serving).close()
        owner = os.path.join(userdata, 'server-owner.sqlite')
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        met = kit_meets_probes(self)
        looks = kit_looks_for_the_launcher(self)
        stop, probing, probes, free, claimed = threading.Event(), threading.Event(), [], [], []

        def ssh_probes():
            last = None  # the probe count this phase ends at, once the kit met one (Prober)
            try:
                while not stop.wait(random.uniform(0.006, 0.03)):
                    probes.append(probe(PROBE_HOLD, serving))
                    if last is None and met.is_set():
                        last = max(PROBES, len(probes) + PROBES_AFTER_MET)
                    if last is not None and len(probes) >= last:
                        return
            finally:
                probing.set()

        def start():  # `t3 update`: it installs while launches probe, then its launcher claims the serving lock
            while not probing.wait(0.005):
                if not held(owner):
                    free.append(time.monotonic())
                    break
            stop.set()
            t.join()
            launcher = sqlite3.connect(serving, isolation_level=None, timeout=1)
            # stamped before the claim (lens A on #554): a look the watcher makes right after the claim, before this
            # thread runs again, then counts as after it. No look comes before the claim: the probes have stopped
            claimed.append(time.monotonic())
            launcher.execute('BEGIN EXCLUSIVE')
            end = claimed[0] + PROBING_LIMIT
            while held(owner) and time.monotonic() < end:
                time.sleep(0.005)
            free.append(not held(owner))
            launcher.close()
        t = threading.Thread(target=ssh_probes, daemon=True)
        t.start()
        g.starting(start, NEW, self.service)
        self.assertEqual(len(free), 1, 'the kit let go of the owner lock while only SSH probes held the serving lock')
        self.assertTrue(free[0], 'the kit kept the owner lock after the launcher claimed the serving lock')
        self.assertGreaterEqual(len(probes), PROBES)
        self.assertTrue(met.is_set(), 'the kit never met an SSH probe of the serving lock')
        # #534: let go at the kit's first look after the claim, counted in looks, not in wall-clock time (a slow
        # runner stretches both alike): every look that began after the claim found the launcher, and there was one
        self.assertEqual([found for at, found in looks if at >= claimed[0]], [True])
        self.assertEqual(g.handover, 'launcher')
        self.assertIsInstance(g.handover_ms, int)

    def test_the_handover_delay_is_measured_and_journalled(self):
        """#534: the verify step journals how long the kit kept the owner lock after the launcher's claim (an upper
        bound), and names a handover that reached the 250 ms its server waits for the owner lock."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        serving = self.m.path('home/runtime/service-serving.lock')
        owner = os.path.join(userdata, 'server-owner.sqlite')
        claims = []

        def launcher():  # claims the serving lock and keeps it until the kit let go of the owner lock
            c = sqlite3.connect(serving, isolation_level=None, check_same_thread=False)
            c.execute('BEGIN EXCLUSIVE')
            claims.append(c)
        # (seconds a look that found the launcher takes, the server's wait in ms): the lateness is fixed by the wait,
        # never by how fast this runner is: 0.3 s is surely past 250 ms, and no runner reaches a wait of 10**9 ms
        for slow, wait, late in ((0.0, 10**9, False), (0.3, self.h.SERVER_LOCK_WAIT_MS, True)):
            real = self.h.launcher_serving

            def seen(home, svc, holders=None, slow=slow, real=real):  # a look stretched by load, after the claim
                found = real(home, svc, holders)
                if found:
                    time.sleep(slow)
                return found
            g = self.h.open_gap(self.m.home)
            g.adopt(coldcopy.hold_owner_lock(userdata, 0))
            with mock.patch.object(self.h, 'launcher_serving', seen), \
                    mock.patch.object(self.h, 'SERVER_LOCK_WAIT_MS', wait):
                g.starting(launcher, NEW, self.service)
                self.assertFalse(held(owner))
                facts = self.h.served(self.m.home)
            self.assertEqual(facts['handover'], 'launcher')
            self.assertIsInstance(facts['handoverMs'], int)
            self.assertGreaterEqual(facts['handoverMs'], slow * 1000)  # an upper bound: it covers the slow look
            self.assertEqual('handoverLate' in facts, late, facts)
            if late:
                self.assertIn(f'up to {facts["handoverMs"]} ms after the launcher took its serving lock',
                              facts['handoverLate'])
            claims.pop().close()
        g = self.h.open_gap(self.m.home)  # no launcher: nothing to measure
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        with mock.patch.object(self.h, 'HANDOVER_WAIT', 0.05):
            g.starting(lambda: None, NEW, self.service)
        self.assertIsNone(g.handover_ms)  # a run again: the last handover's delay is not carried over
        facts = self.h.served(self.m.home)
        self.assertEqual(facts['handover'], 'timeout')
        self.assertNotIn('handoverMs', facts)
        g = self.h.open_gap(self.m.home)  # a start that failed half-way: nothing to measure
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        g.handover_ms = 7  # left by an earlier start of this gap

        def fails():
            raise OSError('the start failed')
        with self.assertRaises(OSError):
            g.starting(fails, NEW, self.service)
        self.assertFalse(held(owner))
        facts = self.h.served(self.m.home)
        self.assertEqual(facts['handover'], 'start failed')
        self.assertNotIn('handoverMs', facts)
        self.assertEqual(self.h.served(self.m.home), {'marker': None})  # no gap open: nothing measured

    def test_only_the_service_s_main_process_holding_the_serving_lock_is_the_launcher(self):
        """However long another process holds the serving lock, the kit keeps the owner lock; it lets go at once
        when the holder is the boot service's main process."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        serving = self.m.path('home/runtime/service-serving.lock')
        sqlite3.connect(serving).close()
        holder = subprocess.Popen(
            [sys.executable, '-I', '-c', 'import sqlite3, sys\nc = sqlite3.connect(sys.argv[1], isolation_level=None)\n'
             'c.execute("BEGIN EXCLUSIVE")\nprint("held", flush=True)\nsys.stdin.read()', serving],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline(), 'held\n')
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        with mock.patch.object(self.h, 'HANDOVER_WAIT', 0.3):
            g.starting(lambda: None, NEW, self.service)  # held all along, by a process that is not the service's
        self.assertEqual(g.handover, 'timeout')
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        g.starting(lambda: None, NEW, lambda **_: {'active': True, 'mainPid': holder.pid})
        self.assertEqual(g.handover, 'launcher')
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        with mock.patch.object(self.h, 'HANDOVER_WAIT', 0.3):
            g.starting(lambda: None, NEW, lambda **_: {'active': False, 'mainPid': holder.pid})  # a stopped service
        self.assertEqual(g.handover, 'timeout')
        holder.stdout.close()

    def test_the_kit_sees_its_own_lock_and_leaves_nothing_behind(self):
        """#550: the check before the stop. Here (Linux, one pid namespace) it sees its lock; where /proc/locks
        cannot be read or lists it under no pid it knows, it says why; a build that takes no serving lock needs no
        such look. Run again, it says the same: it keeps nothing (the file it locks has no name)."""
        runtime = self.m.path('home/runtime')
        for _ in range(2):
            self.assertIsNone(self.h.sees_own_lock(self.m.home))
            self.assertIsNone(self.h.handover_blind(self.m.home, [NEW]))
            self.assertEqual(os.listdir(runtime), [])
        with mock.patch.object(self.h, 'lock_holders', return_value=None):
            self.assertEqual(self.h.sees_own_lock(self.m.home), '/proc/locks cannot be read')
            why = self.h.handover_blind(self.m.home, ['0.1.9', NEW])
            self.assertIn("cannot tell the boot service's launcher by its locks here (/proc/locks cannot be read)", why)
            self.assertIn(f'keep the home\'s owner lock {self.h.HANDOVER_WAIT:g} s', why)
            self.assertIsNone(self.h.handover_blind(self.m.home, ['0.1.9']))  # it lets go before the start
        with mock.patch.object(self.h, 'lock_holders', return_value={1}):
            self.assertIn(f'does not list this process (pid {os.getpid()})', self.h.sees_own_lock(self.m.home))
        self.assertEqual(os.listdir(runtime), [])
        os.rmdir(runtime)  # a missing runtime folder: the marker's write refuses (open_gap), not this look
        self.assertIsNone(self.h.sees_own_lock(self.m.home))

    def test_the_service_is_read_until_it_runs_then_its_main_pid_is_kept(self):
        """#550: each look that met an SSH probe ran `systemctl show` (timeout 30 s) inside the 250 ms the new
        server waits. Now the service is read with a short timeout, and once it runs its MainPID is kept: probes
        all through the start cost no read, and the look after the claim is a read of /proc/locks alone."""
        userdata, runtime = self.m.path('home/userdata'), self.m.path('home/runtime')
        os.makedirs(userdata)
        serving = os.path.join(runtime, 'service-serving.lock')
        sqlite3.connect(serving).close()
        owner = os.path.join(userdata, 'server-owner.sqlite')
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        met = kit_meets_probes(self)
        reads = []

        def service(timeout=None):
            reads.append(timeout)
            return {'active': True, 'mainPid': os.getpid()}

        def start():  # SSH launches probe until the kit met PROBES_AFTER_MET more, then the launcher claims
            n = 0
            while n < PROBES_AFTER_MET:
                probe(PROBE_HOLD, serving)
                n += met.is_set()
            launcher = sqlite3.connect(serving, isolation_level=None, timeout=1)
            launcher.execute('BEGIN EXCLUSIVE')
            end = time.monotonic() + PROBING_LIMIT
            while held(owner) and time.monotonic() < end:
                time.sleep(0.005)
            launcher.close()
        g.starting(start, NEW, service)
        self.assertEqual(g.handover, 'launcher')
        self.assertEqual(len(reads), 1, f'the service was read {len(reads)} times')
        self.assertEqual(reads, [None])  # the adapter's usual timeout: the reader thread is in no hurry (#580)

    def test_the_service_is_read_about_once_a_second_while_it_does_not_run(self):
        """#580: while `t3 update` installs (T3 down, nobody holding the serving lock), the kit read the service every
        0.2 s: a systemctl process each time, for the whole update. Now about once a second."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        reads = []

        def service(timeout=None):
            reads.append(time.monotonic())
            return {'active': False, 'mainPid': 0}
        g.starting(lambda: time.sleep(2.5), NEW, service)  # an update that installs 2.5 s, then starts nothing
        self.assertEqual(g.handover, 'timeout')
        self.assertLessEqual(len(reads), 5, f'the service was read {len(reads)} times in 2.5 s')

    def test_a_systemctl_slower_than_two_seconds_still_finds_the_launcher(self):
        """#580 (lens B): the look read the service with a 2 s cap, so a systemctl that took 2-3 s (a busy machine)
        never gave a MainPID, and the kit let go only after HANDOVER_WAIT: a new server that gave up meanwhile left T3
        down. The reader thread waits for it: the handover finds the launcher once the answer comes."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        serving = self.m.path('home/runtime/service-serving.lock')
        owner = os.path.join(userdata, 'server-owner.sqlite')
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))

        def service(timeout=None):
            if timeout is not None and timeout <= 2.0:  # what a 2-3 s systemctl gives a 2 s cap
                raise subprocess.TimeoutExpired(['systemctl', 'show'], timeout)
            time.sleep(0.3)
            return {'active': True, 'mainPid': os.getpid()}

        def start():
            launcher = sqlite3.connect(serving, isolation_level=None)
            launcher.execute('BEGIN EXCLUSIVE')
            end = time.monotonic() + 10
            while held(owner) and time.monotonic() < end:
                time.sleep(0.005)
            launcher.close()
        began = time.monotonic()
        g.starting(start, NEW, service)
        self.assertEqual(g.handover, 'launcher')
        self.assertLess(time.monotonic() - began, 5)

    def test_a_lock_the_paged_proc_locks_leaves_out_is_still_found(self):
        """The kernel hands /proc/locks out a page at a time, so a read can leave out a lock held all along when another
        one goes away between two pages. Modelled: no read here lists any lock. The processes the kit asks about are
        found by their own list, one that let go or never held is not, and neither is one nobody asked about."""
        serving = self.m.path('home/runtime/service-serving.lock')
        owner = self.m.path(f'home/userdata/{self.h.OWNER_LOCK}')
        me, main = os.getpid(), lambda **_: {'active': True, 'mainPid': os.getpid()}
        os.makedirs(self.m.path('home/userdata'), exist_ok=True)
        lock = coldcopy.hold_owner_lock(self.m.path('home/userdata'), 0)
        conn = sqlite3.connect(serving, isolation_level=None)
        conn.execute('BEGIN EXCLUSIVE')
        real = open

        def paged(path, *args, **kw):
            return real(os.devnull if path == '/proc/locks' else path, *args, **kw)
        with mock.patch.object(self.h, 'open', paged, create=True):
            self.assertEqual(self.h.lock_holders(serving), set())
            self.assertEqual(self.h.lock_holders(serving, me, os.getppid(), None), {me})
            self.assertIsNone(self.h.launcher_unseen(self.m.home, main))
            self.assertIsNone(self.h.sees_own_lock(self.m.home))
            self.assertTrue(self.h.holds_lock(me, owner))
            with mock.patch.object(self.h, '_is_holder', lambda pid, home: pid == me), \
                    mock.patch.object(self.h.os, 'getpid', return_value=0):
                self.assertEqual(self.h.find_holder(self.m.home), me)
            lock.close()
            conn.close()
            self.assertFalse(self.h.holds_lock(me, owner))
            self.assertEqual(self.h.lock_holders(serving, me), set())

    def test_the_running_launcher_must_show_as_serving_before_the_stop(self):
        """#580 (lens B): the pre-stop look made on the real launcher where the running build takes the serving lock:
        its main process holding it passes; another holder, no holder, a service that cannot be read, or no main
        process refuse, each saying which. An older running build keeps the check on the kit's own lock."""
        serving = self.m.path('home/runtime/service-serving.lock')
        sqlite3.connect(serving).close()
        mine = lambda **_: {'active': True, 'mainPid': os.getpid()}  # noqa: E731
        # nobody holds it (a claim that gave up, lens B): the kit's own lock decides, as for an older build
        for _ in range(2):
            self.assertIsNone(self.h.launcher_unseen(self.m.home, mine))
            self.assertIsNone(self.h.handover_blind(self.m.home, [NEW], NEW, mine))
            self.assertEqual(os.listdir(self.m.path('home/runtime')), ['service-serving.lock'])
        with mock.patch.object(self.h, 'lock_holders', return_value=set()):  # a kit that sees no lock at all
            self.assertIn('does not list this process', self.h.launcher_unseen(self.m.home, mine))
            self.assertIn('does not list this process', self.h.handover_blind(self.m.home, [NEW], NEW, mine))
        conn = sqlite3.connect(serving, isolation_level=None)
        conn.execute('BEGIN EXCLUSIVE')
        for _ in range(2):  # run again: the same, and nothing left behind
            self.assertIsNone(self.h.launcher_unseen(self.m.home, mine))
            self.assertIsNone(self.h.handover_blind(self.m.home, [NEW], NEW, mine))
            self.assertEqual(sorted(os.listdir(self.m.path('home/runtime'))),
                             ['service-serving.lock', 'service-serving.lock-journal'])  # the test's own
        conn.close()
        holder = subprocess.Popen(
            [sys.executable, '-I', '-c', 'import sqlite3, sys\nc = sqlite3.connect(sys.argv[1], isolation_level=None)\n'
             'c.execute("BEGIN EXCLUSIVE")\nprint("held", flush=True)\nsys.stdin.read()', serving],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline(), 'held\n')
        why = self.h.handover_blind(self.m.home, [NEW], NEW, mine)
        self.assertIn(f'(/proc/locks lists pid {holder.pid} as the holder of runtime/service-serving.lock, not the '
                      f'boot service\'s main process (pid {os.getpid()})', why)
        self.assertIn('T3 would stay down for about a minute', why)
        self.assertIsNone(self.h.handover_blind(self.m.home, [NEW], '0.1.9', mine))  # an old build: its own lock
        self.assertIsNone(self.h.handover_blind(self.m.home, ['0.1.9'], NEW, mine))  # nothing that takes it starts
        self.assertIn('(the boot service has no running main process)', self.h.handover_blind(
            self.m.home, [NEW], NEW, lambda **_: {'active': False, 'mainPid': 0}))

        def fails(**_):
            raise OSError('systemctl: no user bus')
        why = self.h.handover_blind(self.m.home, [NEW], NEW, fails)
        self.assertIn('(the boot service cannot be read: systemctl: no user bus)', why)
        self.assertTrue(why.service_unread)  # W1 then names no stop by hand: it would fail too
        self.assertFalse(self.h.handover_blind(self.m.home, [NEW], NEW, lambda **_: {'active': False}).service_unread)
        with mock.patch.object(self.h, 'lock_holders', return_value=None):
            self.assertIn('(/proc/locks cannot be read)', self.h.handover_blind(self.m.home, [NEW], NEW, mine))
        # a build the kit cannot name (an update caught at the stop) counts as one that takes the lock
        self.assertTrue(self.h.takes_serving_lock(self.h.ANY_BUILD))
        with mock.patch.object(self.h, 'lock_holders', return_value={1}):
            self.assertIn('does not list this process', self.h.handover_blind(self.m.home, ['0.1.9', self.h.ANY_BUILD]))

    def test_in_a_child_pid_namespace_nobody_seems_to_hold_the_serving_lock_and_the_look_refuses(self):
        """#580 round 2 (both lenses): /proc/locks of a child pid namespace leaves out the launcher's lock, so nobody
        seems to hold it, while the kit's own lock shows. The service's main process must then be in this /proc, in
        the unit: missing, or another unit's process, refuses; in the unit (a claim that gave up on a real host)
        passes. Each twice, nothing left behind. Before, all three passed."""
        serving = self.m.path('home/runtime/service-serving.lock')
        sqlite3.connect(serving).close()
        launcher = sqlite3.connect(serving, isolation_level=None)
        launcher.execute('BEGIN EXCLUSIVE')  # the launcher holds it (this process: the fakes' MainPID) ...
        self.addCleanup(launcher.close)
        kit_in_a_child_pid_namespace(self)  # ... and the kit's /proc leaves that lock out
        mine = lambda **_: {'active': True, 'mainPid': os.getpid()}  # noqa: E731
        self.assertIsNone(self.h.sees_own_lock(self.m.home))  # the kit's own lock shows
        for _ in range(2):
            self.assertEqual(self.h.launcher_unseen(self.m.home, mine),
                             f"the boot service's main process (pid {os.getpid()}) is not in this /proc: a /proc of "
                             'another pid namespace?')
            self.assertIn(BLIND, self.h.handover_blind(self.m.home, [NEW], NEW, mine))
        self.m.in_unit(os.getpid(), 'some-shell.scope')  # the host's MainPID is a pid in use here too
        for _ in range(2):
            self.assertEqual(self.h.launcher_unseen(self.m.home, mine),
                             f"pid {os.getpid()}, the boot service's main process, is a process outside "
                             't3code.service in this /proc: a /proc of another pid namespace?')
        self.m.in_unit(os.getpid())  # one namespace: the claim gave up, and the kit's own lock decides
        for _ in range(2):
            self.assertIsNone(self.h.launcher_unseen(self.m.home, mine))
        self.assertEqual(sorted(os.listdir(self.m.path('home/runtime'))),
                         ['service-serving.lock', 'service-serving.lock-journal'])  # the test's own

    def test_the_unit_is_read_from_the_main_process_s_cgroup(self):
        """in_unit reads /proc/<pid>/cgroup as osadapter reads the kit's own: cgroup v2's one line, or v1's lines."""
        pid = 4242
        self.assertIn('is not in this /proc', self.h.in_unit(pid))
        self.m.write(f'proc/{pid}/cgroup', '0::/user.slice/user-1000.slice/user@1000.service/app.slice/'
                                           't3code.service\n')
        self.assertIsNone(self.h.in_unit(pid))
        self.m.write(f'proc/{pid}/cgroup', '12:memory:/user.slice\n1:name=systemd:/user.slice/user-1000.slice/'
                                           'user@1000.service/app.slice/t3code.service\n')
        self.assertIsNone(self.h.in_unit(pid))
        self.m.write(f'proc/{pid}/cgroup', '0::/user.slice/user-1000.slice/user@1000.service/app.slice/'
                                           't3code.service.d.scope\n')
        self.assertIn('outside t3code.service', self.h.in_unit(pid))
        self.m.write(f'proc/{pid}/cgroup', '0::/\n')  # a cgroup namespace of its own
        self.assertIn('outside t3code.service', self.h.in_unit(pid))

    def test_an_ssh_probe_on_the_serving_lock_at_the_look_is_looked_at_again(self):
        """#580 round 2 (lens A minor 4): a claim that gave up leaves the serving lock free, so an SSH launch's
        `home-owned` probe can hold it at the very moment of the pre-stop look. The look waits PROBE_RELOOK and looks
        again: the probe is gone, and it passes (before, it refused, and in a switch's automatic W1 that ended the
        way back). A holder that stays still refuses, and says it may be a probe."""
        serving = self.m.path('home/runtime/service-serving.lock')
        sqlite3.connect(serving).close()
        mine = lambda **_: {'active': True, 'mainPid': os.getpid()}  # noqa: E731
        for _ in range(2):
            probe = subprocess.Popen(
                [sys.executable, '-I', '-c', 'import sqlite3, sys\nc = sqlite3.connect(sys.argv[1], '
                 'isolation_level=None)\nc.execute("BEGIN EXCLUSIVE")\nprint("held", flush=True)\nsys.stdin.readline()'
                 '\nc.close()\nprint("let go", flush=True)\nsys.stdin.read()', serving],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.addCleanup(probe.wait)
            self.addCleanup(probe.stdout.close)
            self.addCleanup(probe.stdin.close)
            self.assertEqual(probe.stdout.readline(), 'held\n')
            waits = []

            def pause(seconds):  # the probe ends while the look waits
                waits.append(seconds)
                probe.stdin.write('\n')
                probe.stdin.flush()
                self.assertEqual(probe.stdout.readline(), 'let go\n')
            with mock.patch.object(self.h, '_pause', pause):
                self.assertIsNone(self.h.launcher_unseen(self.m.home, mine))
            self.assertEqual(waits, [self.h.PROBE_RELOOK])
            probe.stdin.close()
        holder = serving_lock_held_by_another_process(self)
        with mock.patch.object(self.h, '_pause', lambda seconds: None):
            why = self.h.launcher_unseen(self.m.home, mine)
        self.assertIn(f'/proc/locks lists pid {holder} as the holder', why)
        self.assertIn("or an SSH launch's probe that held it that long (then the same command again goes on)", why)

    def test_a_holder_that_stays_does_not_have_the_service_read_back_to_back(self):
        """#580 round 2 (lens A nit 5, lens B minor 4): while a process that is not the unit's holds the serving lock
        and the service does not run, every 20 ms look asks for a read. Reads start at least SERVICE_FLOOR apart:
        about 10 in a second, not one per look."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        serving = self.m.path('home/runtime/service-serving.lock')
        sqlite3.connect(serving).close()
        serving_lock_held_by_another_process(self)
        reads = []

        def service(timeout=None):
            reads.append(time.monotonic())
            return {'active': False, 'mainPid': 0}
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        with mock.patch.object(self.h, 'HANDOVER_WAIT', 0.0):
            g.starting(lambda: time.sleep(1.0), NEW, service)
        self.assertEqual(g.handover, 'timeout')
        self.assertLessEqual(len(reads), 13, f'{len(reads)} reads in about a second')
        gaps = [b - a for a, b in zip(reads, reads[1:])]
        self.assertGreaterEqual(min(gaps), self.h.SERVICE_FLOOR * 0.9, gaps)

    def test_the_reader_thread_ends_with_the_handover(self):
        """#580 round 2 (lens A minor 3): the thread that reads the service ends once the handover has (it is not
        joined: a read in flight ends by itself), both after a launcher took the home and after the timeout."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)

        def readers():
            return {t for t in threading.enumerate() if t.name == 'golive-service-read' and t.is_alive()}
        for how in ('launcher', 'timeout', 'launcher'):
            ready = threading.Event()
            ready.set()
            before = readers()
            g = self.h.Gap(self.m.home)
            g.adopt(coldcopy.hold_owner_lock(userdata, 0))
            with mock.patch.object(self.h, 'HANDOVER_WAIT', 0.1):
                g.starting(self.claims_after(ready, hold=3) if how == 'launcher' else lambda: None, NEW, self.service)
            self.assertEqual(g.handover, how)
            end = time.monotonic() + 2
            while readers() - before and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual(readers() - before, set(), how)

    def claims_after(self, ready, hold=10):
        """A start (fn for Gap.starting): once `ready` is set, the launcher claims the serving lock and keeps it until
        the kit let go of the owner lock, or `hold` s (a kit that never does fails fast)."""
        serving = self.m.path('home/runtime/service-serving.lock')
        owner = self.m.path('home/userdata/server-owner.sqlite')

        def start():
            ready.wait(10)
            launcher = sqlite3.connect(serving, isolation_level=None)
            launcher.execute('BEGIN EXCLUSIVE')
            end = time.monotonic() + hold
            while held(owner) and time.monotonic() < end:
                time.sleep(0.005)
            launcher.close()
        return start

    def test_a_look_that_finds_the_serving_lock_held_has_the_service_read_at_once(self):
        """#580 (lens A): `t3 update` starts T3 just after a read found the service inactive. The look that finds the
        serving lock held has the service read at once, not SERVICE_REREAD later (here 5 s, far past the 250 ms the
        new server waits): the handover stays inside that wait."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        up, reads, read_inactive = threading.Event(), [], threading.Event()

        def service(timeout=None):
            reads.append(up.is_set())
            if not up.is_set():
                read_inactive.set()
                return {'active': False, 'mainPid': 0}
            return {'active': True, 'mainPid': os.getpid()}
        start = self.claims_after(read_inactive)

        def update():  # the read before the start saw it inactive; then systemd starts the launcher, which claims
            read_inactive.wait(10)
            up.set()
            start()
        for _ in range(2):  # run again: the same
            g = self.h.Gap(self.m.home)
            g.adopt(coldcopy.hold_owner_lock(userdata, 0))
            reads.clear(), up.clear(), read_inactive.clear()
            with mock.patch.object(self.h, 'SERVICE_REREAD', 5.0):
                began = time.monotonic()
                g.starting(update, NEW, service)
            self.assertEqual(g.handover, 'launcher')
            self.assertLess(g.handover_ms, self.h.SERVER_LOCK_WAIT_MS)
            self.assertLess(time.monotonic() - began, 4)
            self.assertEqual(reads[:1], [False])

    def test_the_service_is_not_read_again_while_it_runs(self):
        """#580 (lens A): once the service runs, its MainPID is kept: no `systemctl show` a second while the launcher
        has not claimed yet (here 2.5 s)."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        reads, later = [], threading.Event()

        def service(timeout=None):
            reads.append(time.monotonic())
            return {'active': True, 'mainPid': os.getpid()}
        threading.Timer(2.5, later.set).start()
        g.starting(self.claims_after(later), NEW, service)
        self.assertEqual(g.handover, 'launcher')
        self.assertEqual(len(reads), 1, f'the service was read {len(reads)} times')

    def test_an_error_in_the_reader_does_not_end_its_reads(self):
        """#580 (lens B): an error outside the guarded systemctl call ended the reader thread, and the kit kept the
        owner lock HANDOVER_WAIT: past the new server's wait. The reader reads again on its next pass."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        real, calls, ready = self.h._read, [], threading.Event()

        def read(service):
            calls.append(1)
            if len(calls) == 1:
                ready.set()
                raise TypeError('an error of the reader itself')
            return real(service)
        with mock.patch.object(self.h, '_read', read):
            began = time.monotonic()
            g.starting(self.claims_after(ready, hold=3), NEW, self.service)
        self.assertEqual(g.handover, 'launcher')
        self.assertGreaterEqual(len(calls), 2)
        self.assertLess(time.monotonic() - began, 5)
        # #580 round 2 (lens B minor 5): not silent: the verify step's journal facts say it
        self.assertEqual(g.read_failed, '1 time(s), last: TypeError: an error of the reader itself')
        self.assertEqual(g.served()['serviceReadFailed'], '1 time(s), last: TypeError: an error of the reader itself')

    def test_a_failed_systemctl_read_during_the_start_is_journalled(self):
        """A `systemctl show` that fails during the start is read again, and the verify step's facts count it; a start
        with no failed read says nothing of it."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        calls, ready = [], threading.Event()

        def service(timeout=None):
            calls.append(1)
            if len(calls) <= 2:
                if len(calls) == 2:
                    ready.set()
                raise osadapter.AdapterError('systemctl --user show t3code.service exited 1: no user bus')
            return {'active': True, 'mainPid': os.getpid()}
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        g.starting(self.claims_after(ready, hold=5), NEW, service)
        self.assertEqual(g.handover, 'launcher')
        self.assertEqual(g.served()['serviceReadFailed'], '2 time(s), last: AdapterError: systemctl --user show '
                                                          't3code.service exited 1: no user bus')
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        g.starting(self.claims_after(threading.Event(), hold=0), NEW, self.service)
        self.assertNotIn('serviceReadFailed', g.served())

    def test_a_main_process_that_is_gone_is_read_again(self):
        """Old state: the service read gave a MainPID that has exited since (Restart=always started a new launcher):
        the kit reads the service again and hands the home to the new one."""
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        serving = self.m.path('home/runtime/service-serving.lock')
        owner = os.path.join(userdata, 'server-owner.sqlite')
        gone = subprocess.Popen([sys.executable, '-I', '-c', 'pass'])
        gone.wait()
        reads = []

        def service(timeout=None):
            reads.append(timeout)
            return {'active': True, 'mainPid': gone.pid if len(reads) == 1 else os.getpid()}

        def start():  # the launcher holds the lock until the kit let go, or 10 s: a kit that never does fails fast
            launcher = sqlite3.connect(serving, isolation_level=None)
            launcher.execute('BEGIN EXCLUSIVE')
            end = time.monotonic() + 10
            while held(owner) and time.monotonic() < end:
                time.sleep(0.005)
            launcher.close()
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        began = time.monotonic()
        g.starting(start, NEW, service)
        self.assertEqual(g.handover, 'launcher')
        self.assertEqual(len(reads), 2)
        self.assertLess(time.monotonic() - began, 5)

    def test_a_slow_service_read_after_a_start_with_no_launcher_still_sees_t3_run(self):
        """After a start that reached no launcher, the holder goes only when the service runs (#530). That read is not
        in a hurry: it uses the adapter's usual timeout, so a systemctl slower than the short read during the start
        (a busy machine) still sees T3 run, and the home is not kept held behind it."""
        reads = []

        def service(timeout=None):
            reads.append(timeout)
            if timeout is not None and timeout <= 2.0:  # the short read the start once made
                raise subprocess.TimeoutExpired(['systemctl', 'show'], timeout)
            return {'active': True, 'mainPid': os.getpid()}
        self.assertTrue(self.h._active(service))
        self.assertEqual(reads, [None])

    def test_a_failed_renewal_is_journalled(self):
        with mock.patch.object(self.h, 'RENEW', 0.05):
            g = self.h.open_gap(self.m.home)
            os.chmod(self.m.path('home/runtime'), 0o500)
            self.addCleanup(os.chmod, self.m.path('home/runtime'), 0o755)
            self.assertTrue(until(lambda: g.failed), 'no renewal was tried within 10 s')
            os.chmod(self.m.path('home/runtime'), 0o755)
            facts = self.h.served(self.m.home)
        self.assertRegex(facts['renewFailed'], r'^\d+ time\(s\), last: .*Permission denied')

    def test_an_old_build_s_start_gets_the_home_free(self):
        userdata = self.m.path('home/userdata')
        os.makedirs(userdata)
        g = self.h.Gap(self.m.home)
        g.adopt(coldcopy.hold_owner_lock(userdata, 0))
        seen = []
        g.starting(lambda: seen.append(held(os.path.join(userdata, 'server-owner.sqlite'))), fx.LIVE, self.service)
        self.assertEqual(seen, [False])
        self.assertTrue(g.handover.startswith('before the start'))
        self.assertTrue(self.h.takes_serving_lock(NEW))
        self.assertTrue(self.h.takes_serving_lock(NEW + '.fork.1'))
        self.assertFalse(self.h.takes_serving_lock('0.1.10-nightly.20261114.4682'))
        self.assertFalse(self.h.takes_serving_lock(fx.LIVE))

    def test_served_removes_only_the_kit_s_own_marker(self):
        self.h.open_gap(self.m.home)
        self.assertEqual(self.h.served(self.m.home), {'marker': 'removed'})
        self.h.open_gap(self.m.home)
        with open(self.h.marker_path(self.m.home), 'w') as f:
            f.write('{"startedAt":1,"expiresAt":99999999999999}')
        self.assertTrue(self.h.served(self.m.home)['marker'].startswith('left'))
        self.assertTrue(os.path.exists(self.h.marker_path(self.m.home)))


class Foreign(unittest.TestCase):
    """The backstop names a server only while that very process holds the home's owner lock."""

    def setUp(self):
        from golive import handoff
        self.h = handoff
        self.m = fx.Machine()
        self.addCleanup(self.m.close)
        os.makedirs(self.m.path('home/userdata'))
        os.makedirs(self.m.path('home/runtime'))
        self.race = Race(self, self.m)
        self.svc = {'active': True, 'enabled': True, 'mainPid': 0}  # no process is the service's

    def record(self, pid):
        self.m.write('home/userdata/server-runtime.json', json.dumps({'version': 1, 'pid': pid}))

    def test_a_stale_record_naming_a_reused_pid_is_not_foreign(self):
        """A server killed with SIGKILL leaves its record; its pid now runs something else, while the new server
        (not yet recorded) holds the owner lock. Before the fix: "kill <that unrelated pid>"."""
        unrelated = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'])
        self.addCleanup(unrelated.wait)
        self.addCleanup(unrelated.kill)
        self.record(unrelated.pid)
        self.assertIsNone(self.h.foreign(self.m.home, self.svc))  # nobody holds the home
        owner = self.m.path('home/userdata/server-owner.sqlite')
        holder = subprocess.Popen([sys.executable, '-I', '-c', HOLDER, owner], stdout=subprocess.PIPE)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), b'held')
        self.assertIsNone(self.h.foreign(self.m.home, self.svc))
        watch = self.h.ForeignWatch(self.m.home)
        with mock.patch.object(self.h, 'FOREIGN_GRACE', 0):
            self.assertIsNone(watch.check(self.svc))

    def test_a_hand_server_holding_the_home_is_foreign_and_the_stopped_server_is_not(self):
        self.race.launch('old')
        [pid] = self.race.hands
        found = self.h.foreign(self.m.home, self.svc)
        self.assertEqual(found['pid'], pid)
        self.assertIsNone(self.h.foreign(self.m.home, self.svc, old_pid=pid))
        self.assertIsNone(self.h.foreign(self.m.home, {**self.svc, 'mainPid': found['ppid']}))  # the service's own
        self.assertTrue(self.h.holds_lock(pid, self.m.path('home/userdata/server-owner.sqlite')))
        self.assertFalse(self.h.holds_lock(os.getpid(), self.m.path('home/userdata/server-owner.sqlite')))

    def test_the_remedy_follows_where_t3_stands(self):
        found = {'pid': 4242, 'ppid': 1, 'what': 't3 serve'}
        up = self.h.said(found, self.svc)
        self.assertIn('then `kill 4242`, then `systemctl --user restart t3code.service`, then `t3-golive status`', up)
        held_back = self.h.said(found, self.svc, '`t3-golive back --way w2`', stopped=True)
        disabled = self.h.said(found, {**self.svc, 'enabled': False}, '`t3-golive back --way w2`')
        for text in (held_back, disabled):
            self.assertIn('then `kill 4242`, then run `t3-golive back --way w2` again; do not start t3code.service',
                          text)
            self.assertNotIn('systemctl --user restart', text)
        for text in (up, held_back, disabled):
            self.assertLess(text.index('quit or disconnect the T3 desktop app'), text.index('kill 4242'))


HOLDER = '''import sqlite3, sys, time
c = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=5)
c.execute('BEGIN EXCLUSIVE')
print('held', flush=True)
time.sleep(60)
'''


if __name__ == '__main__':
    unittest.main()
