"""heavy's memory queue (lib/heavy_queue.py) on a fake cgroup tree and a fake /proc/meminfo, with a fake clock. No
systemd and no root; the queue folder and the state folder are temporary. Real processes hold and drop tickets
where the kernel's part matters (a waiter killed with -9, two callers at the same instant).

  python3 -I -B fork-kit/heavy/tests/queue.test.py

The state question, one test each: a waiter that dies, a job that crashes holding its reservation, a rerun, a
reboot (empty folders), old-format or garbled tickets, two callers at the same instant. RedCheck breaks each
admission and clean-up rule in a copy of lib/heavy_queue.py and shows the test for that rule fails.
"""
import contextlib, ctypes, errno, fcntl, importlib.machinery, importlib.util, io, json, math, os, shutil, signal
import shlex, subprocess, sys, tempfile, threading, time, types, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(KIT, 'lib', 'heavy_queue.py')
SWEEP = os.path.join(KIT, 'lib', 'heavy_sweep.py')
HEAVY = os.path.join(KIT, 'bin', 'heavy')
INSTALLER = os.path.join(KIT, 'sbin', 'heavy-install')
MEASURE = os.path.join(KIT, 'lib', 'heavy_measure.py')
MB = 1 << 20
SLICE_CG = '/user.slice/user-1.slice/user@1.service/heavy.slice'
DAY = 1_763_424_000          # 2025-11-18T00:00:00Z


def load_module(name, path, source=None):
    if source is None:
        loader = importlib.machinery.SourceFileLoader(name, path)
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    mod = types.ModuleType(name)
    mod.__file__ = path
    exec(compile(source, path, 'exec'), mod.__dict__)
    return mod


def hm():
    """The Measurer heavy wraps around the queue's sampler (loaded once)."""
    if not hasattr(hm, 'mod'):
        hm.mod = load_module('heavy_measure', MEASURE)
    return hm.mod


def read_line(p, timeout=60.0):
    """The next line of p's stdout, or a failure after the timeout (p is killed then): a caller that hangs fails the
    test instead of hanging it (as tests/heavy.test.py read_line)."""
    got = []
    reader = threading.Thread(target=lambda: got.append(p.stdout.readline()), daemon=True)
    reader.start()
    reader.join(timeout)
    if reader.is_alive():
        p.kill()
        raise AssertionError(f'no line from pid {p.pid} in {timeout:g} s')
    return got[0]


class FakeHost:
    """A temporary cgroup tree for the slice and its scopes, a meminfo file, the machine's pressure level by the
    capacity rule (as `heavy facts` answers it), a queue root and a state folder."""

    def __init__(self, hq, budget_mb=5120):
        self.dir = tempfile.mkdtemp(prefix='heavy-queue-test-')
        self.cg_root = os.path.join(self.dir, 'cg')
        self.meminfo = os.path.join(self.dir, 'meminfo')
        os.makedirs(os.path.join(self.dir, 'run'))
        self.queue_root = os.path.join(self.dir, 'run', 'heavy-queue')
        self.state = os.path.join(self.dir, 'state')
        self.set_slice(used_mb=0)
        self.set_avail(16000)
        self.set_level('ok')
        self.box = hq.Box('heavy.slice', SLICE_CG, budget_mb * MB, cg_root=self.cg_root, meminfo=self.meminfo,
                          queue_root=self.queue_root, state_dir=self.state, level=lambda: self.level)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _cg(self, folder, used_mb, cache_mb=0, swap_mb=0, full10=0.0, some60=0.0):
        os.makedirs(folder, exist_ok=True)
        files = {
            'memory.current': str((used_mb + cache_mb) * MB),
            'memory.stat': f'anon {used_mb * MB}\nfile {cache_mb * MB}\nactive_file 0\n'
                           f'inactive_file {cache_mb * MB}\nfile_mapped 0\nfile_dirty 0\nfile_writeback 0\n',
            'memory.swap.current': str(swap_mb * MB),
            'memory.pressure': f'some avg10=0.00 avg60={some60:.2f} avg300=0.00 total=1\n'
                               f'full avg10={full10:.2f} avg60=0.00 avg300=0.00 total=1\n',
        }
        for name, text in files.items():
            with open(os.path.join(folder, name), 'w') as f:
                f.write(text)

    def set_slice(self, used_mb, **kw):
        self._cg(self.cg_root + SLICE_CG, used_mb, **kw)

    def set_scope(self, scope, used_mb, peak_mb=None):
        self._cg(self.cg_root + SLICE_CG + '/' + scope, used_mb)
        if peak_mb is not None:             # the kernel's high-water mark (memory.peak)
            with open(self.cg_root + SLICE_CG + '/' + scope + '/memory.peak', 'w') as f:
                f.write(str(peak_mb * MB))

    def drop_scope(self, scope):
        shutil.rmtree(self.cg_root + SLICE_CG + '/' + scope, ignore_errors=True)

    def set_avail(self, mb, swap_total_mb=0, swap_free_mb=0):
        """mb or swap_free_mb None: that meminfo line is left out (swap_total_mb 0: a machine without swap)."""
        with open(self.meminfo, 'w') as f:
            f.write('MemTotal: 32000000 kB\nMemFree: 1000 kB\n'
                    + ('' if mb is None else f'MemAvailable: {mb * 1024} kB\n')
                    + f'SwapTotal: {swap_total_mb * 1024} kB\n'
                    + ('' if swap_free_mb is None else f'SwapFree: {swap_free_mb * 1024} kB\n'))

    def set_level(self, level, why=None):
        """The machine's level as the capacity rule's reader answers it (bin/heavy machine_level); None: no answer."""
        self.level = (level, why)

    def log(self):
        try:
            with open(os.path.join(self.state, 'waits.log')) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def files(self):
        d = self.box.queue_dir
        return sorted(n for n in os.listdir(d) if n != 'lock') if os.path.isdir(d) else []


class Clock:
    def __init__(self, start=DAY + 3600):
        self.t = self.start = start
        self.hooks = []

    def now(self):
        return self.t

    def monotonic(self):
        return self.t

    def sleep(self, s):
        if self.t - self.start > 1200:      # a broken wait limit (RedCheck) must fail, not hang
            raise RuntimeError('waited 20 minutes on the fake clock')
        self.t += max(s, 0.01)
        for h in list(self.hooks):
            h(self)


# A real process that joins the queue (the module path, the fake host's paths and the job as JSON in argv). It
# prints 'admitted <seq>' when admitted, then holds its ticket until its stdin closes; 'gave-up' after its wait.
CALLER = r'''
import importlib.machinery, importlib.util, json, sys, time
a = json.loads(sys.argv[1])
loader = importlib.machinery.SourceFileLoader('heavy_queue', a['module'])
spec = importlib.util.spec_from_loader('heavy_queue', loader)
hq = importlib.util.module_from_spec(spec); loader.exec_module(hq)
box = hq.Box('heavy.slice', a['slice_cg'], a['budget'] * hq.MB, cg_root=a['cg_root'], meminfo=a['meminfo'],
             queue_root=a['queue_root'], state_dir=a['state'])
cfg = hq.machine_file.fields({'pollSeconds': 0.2}, hq.SETTINGS, 'test')
q = hq.Queue(box, cfg, out=lambda m: None)
while time.time() < a['start']:
    time.sleep(0.001)
try:
    t = q.enter(a['kind'], a['mb'], a['scope'], 'x', a['wait'], origin=a['origin'])
except hq.GaveUp:
    print('gave-up', flush=True); sys.exit(3)
print('admitted', t.seq, flush=True)
sys.stdin.read()
hq.release(q, t)
'''

# A real process that holds the queue lock (argv[1]) until its stdin closes; prints 'held' once it has it.
HOLDER = r'''
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR)
fcntl.flock(fd, fcntl.LOCK_EX)
print('held', flush=True)
sys.stdin.read()
'''


class QueueTests(unittest.TestCase):
    mod = None

    @classmethod
    def hq(cls):
        if cls.mod is None:
            cls.mod = load_module('heavy_queue', QUEUE)
        return cls.mod

    def setUp(self):
        hq = self.hq()
        self.host = FakeHost(hq)
        self.addCleanup(self.host.close)
        self.clock = Clock()
        self.lines = []
        self.cfg = hq.machine_file.fields({}, hq.SETTINGS, 'test')
        self.q = self.queue()

    def queue(self, **cfg):
        hq = self.hq()
        settings = dict(self.cfg, **cfg)
        return hq.Queue(self.host.box, settings, now=self.clock.now, sleep=self.clock.sleep,
                        monotonic=self.clock.monotonic, out=self.lines.append)

    def other(self, kind='other', mb=1000, state='waiting', since=None, scope=None, origin=None):
        """A ticket held by this test (a second open file: to the queue it is another live job)."""
        with self.q:
            t = self.q.create(kind, mb, scope or f'heavy-{kind}-0.scope', kind, origin=origin)
            t.data['state'] = state
            if since is not None:
                t.data['since'] = t.data['sinceMono'] = since
            self.q.write(t)
        self.addCleanup(self.hq().close, t)
        return t

    def live(self):
        """The live tickets, read under the queue lock. The lock wait runs on the real clock: a real caller process
        holds the lock for real milliseconds, and self.q's fake clock would spend its whole lock wait in none."""
        q = self.hq().Queue(self.host.box, self.cfg, out=self.lines.append)
        with q:
            return q.tickets()

    def decide(self, mb, keep=True, look=False, origin=None, **cfg):
        """The queue's rule for a new waiter of mb; look: one whole look (with low swap, the machine's level too)."""
        q = self.queue(**cfg) if cfg else self.q
        me = self.other('me', mb, origin=origin)
        with q:
            answer = q.look(me) if look else q.decide(me, q.tickets(), self.host.box.facts(q.cfg))
        if not keep:
            self.hq().close(me)                     # gone before the next look
        return answer

    # ---------- what a job's scope holds (heavy reservation) ----------

    def held(self, scope='heavy-build-1.scope'):
        t, why = self.hq().held_for(self.host.box.queue_dir, scope)
        self.assertEqual(t is None, bool(why), why)
        return t and (t.kind, t.mb)

    def test_only_the_admitted_ticket_of_the_scope_is_its_reservation(self):
        self.other('build', 2048, state='admitted', scope='heavy-build-1.scope')
        self.other('test', 512, scope='heavy-test-1.scope')
        self.assertEqual(self.held(), ('build', 2048))
        self.assertIsNone(self.held('heavy-test-1.scope'), 'it still waits')
        self.assertIsNone(self.held('heavy-make-1.scope'), 'another scope')

    def test_an_ended_job_or_a_removed_ticket_is_no_reservation(self):
        ended = self.other('build', 2048, state='admitted', scope='heavy-build-1.scope')
        self.hq().close(ended)                      # killed: its file stays until the next look at the queue
        self.assertEqual(self.host.files(), [ended.name])
        self.assertIsNone(self.held())
        gone = self.other('build', 2048, state='admitted', scope='heavy-build-1.scope')
        self.assertEqual(self.held(), ('build', 2048))
        os.unlink(os.path.join(self.host.box.queue_dir, gone.name))
        self.assertIsNone(self.held())

    def test_a_missing_empty_or_unreadable_queue_folder_is_no_reservation_and_is_not_made(self):
        self.assertIsNone(self.held())
        self.assertFalse(os.path.exists(self.host.queue_root), 'a look made the queue folder')
        self.live()
        self.assertIsNone(self.held(), 'empty')
        self.other('build', 2048, state='admitted', scope='heavy-build-1.scope')
        with mock.patch.object(self.hq().os, 'listdir', side_effect=PermissionError(13, 'Permission denied')):
            self.assertIsNone(self.held())

    def test_a_ticket_of_another_version_is_no_reservation(self):
        t = self.other('build', 2048, state='admitted', scope='heavy-build-1.scope')
        t.data['v'] = 0
        self.q.write(t)
        self.assertIsNone(self.held())
        self.assertIn(t.name, self.hq().held_for(self.host.box.queue_dir, 'heavy-build-1.scope')[1])

    def test_a_queue_another_user_owns_or_can_change_is_no_reservation(self):
        self.other('build', 2048, state='admitted', scope='heavy-build-1.scope')
        with mock.patch.object(self.hq().os, 'getuid', return_value=os.getuid() + 1):
            self.assertIsNone(self.held())
        os.chmod(self.host.box.queue_dir, 0o777)
        self.assertIsNone(self.held())

    # ---------- admission ----------

    def test_a_job_that_fits_is_admitted_at_once_and_logged(self):
        t = self.q.enter('gradle', 2048, 'heavy-gradle-1.scope', 'gradlew', 60)
        self.assertEqual(t.state, 'admitted')
        self.assertEqual([e['outcome'] for e in self.host.log()], ['admitted'])
        self.assertEqual(self.host.log()[0]['waitedS'], 0)
        self.assertEqual(self.lines, [])            # nothing printed when nothing was waited for
        self.hq().release(self.q, t)
        self.assertEqual(self.host.files(), [])

    def test_used_counts_anon_and_swap_but_not_clean_cache(self):
        self.host.set_slice(used_mb=1000, cache_mb=3000, swap_mb=500)
        facts = self.host.box.facts(self.cfg)
        self.assertEqual(facts['used'], 1500 * MB)
        self.assertEqual(facts['budget'], (5120 - 512) * MB)
        # #2732, #2773: the one reading of every reader (capacity_readings.cgroup_held): the clean active cache and
        # the reclaimable slab are free too, all of them as MemAvailable counts them (8325 MB current less clean
        # file 4688 and slab 2394: 1243 held, not the 2634 of half of them), plus the swap
        stat = (f'anon {1094 * MB}\ninactive_file {4196 * MB}\nactive_file {596 * MB}\nfile_mapped {100 * MB}\n'
                f'file_dirty {4 * MB}\nfile_writeback 0\nslab_reclaimable {2394 * MB}\n')
        folder = self.host.cg_root + SLICE_CG
        for name, text in (('memory.current', str(8325 * MB)), ('memory.stat', stat)):
            with open(os.path.join(folder, name), 'w') as f:
                f.write(text)
        self.assertEqual(self.host.box.facts(self.cfg)['used'], (1243 + 500) * MB)
        # a memory.stat cut short (no inactive_file line): all of memory.current is held, never room not known
        with open(os.path.join(folder, 'memory.stat'), 'w') as f:
            f.write(f'anon {1094 * MB}\n')
        self.assertEqual(self.host.box.facts(self.cfg)['used'], (8325 + 500) * MB)

    def test_waits_with_reason_and_position_until_memory_frees(self):
        self.host.set_slice(used_mb=3500)
        polls = []

        def free_later(clock):
            polls.append(clock.t)
            if len(polls) == 5:
                self.host.set_slice(used_mb=500)
        self.clock.hooks.append(free_later)
        t = self.q.enter('typecheck', 3072, 's.scope', 'tsc', 600)
        self.assertEqual(t.state, 'admitted')
        self.assertEqual(len(polls), 5)
        self.assertEqual(len([m for m in self.lines if m.startswith('waiting')]), 1)   # printed on change only
        self.assertIn('needs 3072 MB, room 1108 MB (held by heavy.slice budget)', self.lines[0])
        self.assertIn('position 1 of 1', self.lines[0])
        self.assertIn('admitted typecheck (3072 MB) after waiting 10s', self.lines[-1])
        self.assertEqual(self.host.log()[-1]['waitedS'], 10)

    def test_every_user_sees_a_waiting_job_and_which_limit_holds_it(self):
        """#2732: one user's `heavy queue` said "no queued jobs" while another user's jobs had waited half an hour. A
        waiting job is on the board every user reads (kind, MB, age, why: never its command line) until admitted; an
        entry of a process that is gone is dropped; no board (an older install) is said, never a crash."""
        hq = self.hq()
        board = self.host.box.board
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(hq.queue_main(self.q, []), 0)
        self.assertIn("other users' waiting jobs: cannot be seen", out.getvalue())
        os.makedirs(board)
        os.chmod(board, 0o1777)
        self.addCleanup(setattr, hq, 'BOARD_OWNER', hq.BOARD_OWNER)
        hq.BOARD_OWNER = os.getuid()
        gone = os.path.join(board, f'{os.getuid()}-9999999999.json')
        with open(gone, 'w') as f:
            f.write(json.dumps({'v': 1, 'kind': 'old', 'mb': 1, 'since': 0}))
        self.host.set_slice(used_mb=3500)
        seen = []

        def look(clock):
            seen.append(hq.board_read(board, self.clock.now()))
            if len(seen) == 3:
                self.host.set_slice(used_mb=500)
        self.clock.hooks.append(look)
        self.assertEqual(self.q.enter('typecheck', 3072, 's.scope', 'tsc --token=hush', 600).state, 'admitted')
        self.assertEqual([(r['kind'], r['mb'], r['waitedS']) for r in seen[1]], [('typecheck', 3072, 4)])
        self.assertIn('held by heavy.slice budget', seen[1][0]['why'])
        self.assertNotIn('hush', json.dumps(seen))
        self.assertFalse(os.path.exists(gone))
        self.assertEqual(hq.board_read(board, self.clock.now()), [])            # admitted: off the board
        self.assertEqual(hq.status(self.q)['others'], [])
        # A waiter killed with -9 leaves its entry, and only its own user may remove it: that user's `heavy queue`
        # does, also when the pid runs again in a process that started after the entry was written (#2773 laptop).
        reused = os.path.join(board, f'{os.getuid()}-{os.getppid()}.json')
        with open(reused, 'w') as f:
            f.write(json.dumps({'v': 1, 'kind': 'old', 'mb': 1, 'since': 0}))
        os.utime(reused, (1, 1))
        self.assertEqual(hq.status(self.q)['others'], [])
        self.assertFalse(os.path.exists(reused))

    def test_a_waiting_line_is_printed_again_once_a_minute(self):
        self.host.set_slice(used_mb=4000)
        with self.assertRaises(self.hq().GaveUp):
            self.q.enter('big', 3072, 's.scope', 'x', 150)
        self.assertEqual(len([m for m in self.lines if m.startswith('waiting')]), 3)    # at 0, 60 and 120 s

    def test_admitted_jobs_hold_what_they_have_not_used_yet(self):
        a = self.other('gradle', 2048, 'admitted', scope='heavy-a.scope')
        ok, why, fig = self.decide(3000)
        self.assertFalse(ok)                        # 4608 - 0 used - 2048 owed = 2560 < 3000
        self.assertEqual(fig['owedMb'], 2048)
        self.host.set_scope('heavy-a.scope', 1500)
        self.host.set_slice(used_mb=1500)
        ok, why, fig = self.decide(3000)            # 4608 - 1500 used - 548 owed = 2560: the same room
        self.assertFalse(ok)
        self.assertEqual(fig['owedMb'], 548)
        self.host.set_scope('heavy-a.scope', 2500)  # grown past its reservation: owes nothing, counted once in used
        self.host.set_slice(used_mb=2500)
        self.assertEqual(self.decide(2000)[2]['owedMb'], 0)
        self.assertTrue(a)

    def test_a_jobs_labelled_containers_count_as_its_use(self):
        """#2698: Docker runs a job's container outside its scope, so its memory left MemAvailable while the job's
        whole reservation still counted as not used: counted twice (measured: 3072 MB reserved, 11 MB in use, its
        container 1.67 GiB). The cgroups its heavy noted count; never the scope, a part of it or a folder above it,
        nor a broken note (then counted as before, the safe side). A note of a heavy that is gone goes."""
        hq = self.hq()
        self.other('viewer', 3072, 'admitted', scope='heavy-v.scope')
        self.host.set_scope('heavy-v.scope', 11)
        container = '/user.slice/user-1.slice/user@1.service/user.slice/docker-' + 'a' * 64 + '.scope'
        self.host._cg(self.host.cg_root + container, 1700)
        self.assertEqual(self.decide(100)[2]['owedMb'], 3061, 'no note: as before')
        p = subprocess.Popen(['true'])
        p.wait(timeout=60)                          # a pid that is gone
        os.makedirs(self.host.box.queue_dir, exist_ok=True)
        stale = hq.note_path(self.host.box.queue_dir, 'heavy-gone.scope')
        with open(stale, 'w') as f:
            json.dump({'v': 1, 'scope': 'heavy-gone.scope', 'pid': p.pid, 'cgroups': [container]}, f)
        own = SLICE_CG + '/heavy-v.scope'
        hq.note_containers(self.host.box, 'heavy-v.scope', [container, container + '/init.scope', own, own + '/x',
                                                             SLICE_CG, '/../etc'])
        self.assertFalse(os.path.exists(stale))
        self.assertEqual(self.decide(100)[2]['owedMb'], 3072 - 11 - 1700)
        row = [r for r in hq.status(self.q)['jobs'] if r['kind'] == 'viewer'][0]
        self.assertEqual((row['usedMb'], row['containersMb']), (1711, 1700))
        with open(hq.note_path(self.host.box.queue_dir, 'heavy-v.scope'), 'w') as f:
            f.write('{"v": 1, "scope": "heavy-v.sc')                 # half a note (never written so: rename)
        self.assertEqual(self.decide(100)[2]['owedMb'], 3061)
        hq.note_containers(self.host.box, 'heavy-v.scope', [container])
        hq.forget_containers(self.host.box, 'heavy-v.scope')        # the job ended
        self.assertFalse([n for n in self.host.files() if n.startswith('c-')])

    def test_the_machines_free_memory_limits_too(self):
        self.host.set_avail(3000)                   # 3000 - 1024 reserve = 1976
        ok, why, fig = self.decide(2048)
        self.assertFalse(ok)
        self.assertEqual(fig['roomMb'], 1976)
        self.assertTrue(self.decide(1900)[0])

    def test_memory_pressure_admits_nobody(self):
        self.host.set_slice(used_mb=0, full10=6.0)
        ok, why, _ = self.decide(100)
        self.assertFalse(ok)
        self.assertIn('pressure', why)
        self.host.set_slice(used_mb=0, some60=11.0)
        self.assertFalse(self.decide(100)[0])
        self.host.set_slice(used_mb=0, full10=4.0, some60=9.0)
        self.assertTrue(self.decide(100)[0])

    def test_first_come_first_served(self):
        self.other('a', 3000)                       # waiting, ahead, fits: its share is kept for it
        ok, why, fig = self.decide(3000)
        self.assertFalse(ok)
        self.assertEqual(fig['position'], 2)
        self.assertEqual(fig['roomMb'], 4608 - 3000)

    def tiny_queue(self, mode='on', **cfg):
        self.q = self.queue(tinyPass=mode, **cfg)
        self.other('running', 2048, 'admitted')
        return self.other('big', 3072, since=self.clock.now() - 601)

    def test_tiny_pass_is_spent_once_even_after_restart_and_a_long_overrun(self):
        big = self.tiny_queue(capacityCheck=False)
        os.makedirs(self.host.state, exist_ok=True)
        with open(os.path.join(self.host.state, 'peaks.json'), 'w') as f:
            f.write('{')
        self.assertFalse(self.decide(257, keep=False, look=True)[0])
        small = self.q.enter('small', 128, 'heavy-small.scope', 'job', 0)
        self.clock.sleep(1000)
        self.q = self.queue(tinyPass='on', capacityCheck=False)
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        self.hq().release(self.q, small)
        self.assertFalse(self.decide(128, keep=False, look=True)[0], 'no new pass after the first one ends')
        self.hq().release(self.q, big)
        self.assertTrue(self.decide(128, look=True)[0])

    def test_tiny_pass_requires_a_known_ticket_and_intact_credit(self):
        old = self.other('old', 64, 'admitted')
        big = self.tiny_queue(capacityCheck=False)
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        self.hq().release(self.q, old)
        with open(self.q.credit(big.name), 'w') as f:
            f.write('{')
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        os.unlink(self.q.credit(big.name))
        self.assertFalse(self.decide(128, keep=False, look=True)[0])

    def test_tiny_pass_never_takes_the_first_or_run_alone_place(self):
        self.q = self.queue(tinyPass='on', capacityCheck=False)
        self.other('running', 2048, 'admitted')
        for origin, size in (('first', 3072), ('next', 3072), (None, 4609), (None, 3600)):
            big = self.other('big', size, since=self.clock.now() - 601, origin=origin)
            self.assertFalse(self.decide(128, keep=False, look=True)[0], (origin, size))
            self.hq().release(self.q, big)

    def test_tiny_pass_keeps_shares_class_places_and_pressure_checks(self):
        self.tiny_queue(capacityCheck=False)
        earlier = self.other('earlier', 2500)
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        self.hq().release(self.q, earlier)
        for kind in ('running', 'big'):
            self.q.cfg['classes'] = {'one': {'kinds': [kind, 'me'], 'maxJobs': 1}}
            self.assertFalse(self.decide(128, keep=False, look=True)[0])
        self.q.cfg['classes'] = {}
        self.host.set_slice(used_mb=0, some60=11)
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        self.host.set_slice(used_mb=0)
        self.q.cfg['admitCommand'] = ['/bin/true']
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        self.q.cfg['admitCommand'] = []
        self.assertTrue(self.decide(128, look=True)[0])

    def test_tiny_pass_pays_the_capacity_price_and_never_credits_other_shares(self):
        self.q = self.queue(tinyPass='on')
        self.other('running', 2048, 'admitted')
        big = self.other('big', 2048, since=self.clock.now() - 601)
        self.other('ahead', 512)
        short, cost = 1025, 768

        def check(kind, mb, step):
            if kind == 'big':
                return False, 'budget', 'ok', short, False, True, {'freeMb': 1536, 'costMb': 1536 + short}
            return True, 'free', 'ok', None, False, False, {'freeMb': 1536, 'costMb': cost}

        self.q.capacity = check
        with self.q:
            self.q.look(big)
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        short, cost = 1024, 1025
        with self.q:
            self.q.look(big)
        self.assertFalse(self.decide(128, keep=False, look=True)[0])
        cost = 768
        self.assertTrue(self.decide(128, look=True)[0])

    def test_tiny_pass_proves_each_waiters_price_before_spending_credit(self):
        big = self.tiny_queue()
        self.assertFalse(self.decide(128, keep=False, look=True)[0], 'default capacity check is unavailable')
        free = 40000

        def check(kind, mb, step):
            if kind == 'firstjob':
                return False, 'budget', 'ok', 512, False, True, {'freeMb': 1024, 'costMb': 1536}
            self.assertEqual(kind, 'me')
            return True, 'free', 'ok', None, False, False, {'freeMb': free, 'costMb': 768}

        check.price = mock.Mock(return_value=3072)
        self.q.capacity = check
        with self.subTest(queue='slice only'):
            self.assertTrue(self.decide(128, keep=False, look=True)[0])
        self.hq().release(self.q, big)
        first = self.other('firstjob', 1536, since=self.clock.now() - 602)
        with self.q:
            self.q.look(first)
        later = self.other('later', 3072, since=self.clock.now() - 601)
        later.data['step'] = 'lint'
        with self.q:
            self.q.write(later)
        for free, price, allowed in ((1024, 3072, False), (2048, None, False), (2048, 3200, False), (2048, 3072, True)):
            with self.subTest(free=free, price=price):
                check.price.return_value = price
                self.assertEqual(self.decide(128, keep=False, look=True)[0], allowed)
        check.price.assert_called_with('later', 3072, 'lint', timeout=mock.ANY)

    def test_tiny_log_never_probes_an_unpriced_waiter(self):
        self.tiny_queue('log')
        self.q.capacity = mock.Mock()
        self.assertFalse(self.decide(128, look=True)[0])
        self.assertEqual(self.q.capacity.mock_calls, [])

    def test_tiny_log_leaves_decisions_alone_and_joins_real_ends_by_ticket(self):
        self.q = self.queue(tinyPass='log')
        running = self.other('running', 2048, 'admitted')
        big = self.other('big', 2048, since=self.clock.now() - 601)
        small = self.other('small', 128)
        self.q.capacity = mock.Mock(return_value=(False, 'budget', 'ok', 512, False, True,
                                                  {'costMb': 2048, 'freeMb': 1536}))
        with self.q:
            self.q.look(big)
            self.assertFalse(self.q.look(small)[0])
            self.assertFalse(self.q.look(small)[0])
        self.q.capacity.assert_called_once()
        self.assertEqual(self.hq().tiny_report(self.host.state, 1, self.clock.now())['unknown'], 1)
        self.hq().release(self.q, running)
        self.clock.sleep(10)
        self.q.trace(big, 'start', spareMb=2000, costMb=2048, freeMb=2200)
        self.clock.sleep(20)
        self.q.trace(small, 'start', spareMb=2048, costMb=768, freeMb=1536)
        small.data['state'] = 'admitted'
        self.clock.sleep(15)
        self.hq().release(self.q, small)
        report = self.hq().tiny_report(self.host.state, 1, self.clock.now())
        self.assertEqual((report['proposed'], report['earlierSeconds'], report['possibleDelays']), (1, 30, 1))

    def test_a_small_job_passes_a_big_one_until_the_pass_limit(self):
        self.other('running', 2000, 'admitted', scope='heavy-run.scope')    # its end makes room for big
        self.host.set_scope('heavy-run.scope', 2000)
        self.host.set_slice(used_mb=2000)
        self.other('big', 4000, since=self.clock.now() - 599)
        self.assertTrue(self.decide(1000)[0])       # big does not fit now; small passes
        self.other('big2', 4000, since=self.clock.now() - 600)
        ok, why, _ = self.decide(1000)
        self.assertFalse(ok)                        # big2 has waited 10 min: nothing passes it any more
        self.assertIn('pass limit', why)

    def test_a_ci_job_passes_waiting_agent_jobs_that_fit_or_are_past_their_pass_limit(self):
        # #2673: a CI job goes before agents' own jobs: it takes no room after one that fits and waits (the agent's
        # share is not kept for it), and an agent job past its pass limit (600 s) no longer holds it while it fits
        self.other('agent', 3000)                                   # waiting, ahead, fits
        self.assertFalse(self.decide(3000)[0], 'an agent behind it: arrival order, as before')
        ok, why, fig = self.decide(3000, origin='ci')
        self.assertTrue(ok, why)
        self.assertEqual(fig['position'], 1)
        self.assertFalse(self.decide(3000, origin='ci', ciFirstSeconds=0)[0], 'ciFirstSeconds 0: arrival only')

    def test_a_ci_job_is_not_held_by_an_agent_job_past_its_pass_limit_until_the_bound(self):
        self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        self.host.set_scope('heavy-run.scope', 1000)
        self.host.set_slice(used_mb=1000)
        self.host.set_avail(4000)                   # once running ends: 4000 + 1000 - 1024 = 3976 >= 3500
        big = self.other('big', 3500, since=self.clock.now() - 601)
        ok, why, _ = self.decide(512)
        self.assertFalse(ok)                        # an agent behind it: held, as before
        self.assertIn('pass limit', why)
        self.assertTrue(self.decide(512, origin='ci')[0], 'a CI job passes it')
        # an agent job always gets in under steady CI load: once it has waited ciFirstSeconds it goes in the first
        # rank by its arrival, and its pass limit holds CI jobs too until the running job's end makes its room
        big.data['since'] = big.data['sinceMono'] = self.clock.now() - self.cfg['ciFirstSeconds']
        with self.q:
            self.q.write(big)
        ok, why, _ = self.decide(512, origin='ci')
        self.assertFalse(ok)
        self.assertIn('big (3500 MB) has waited past the pass limit', why)

    def rig(self, kind, used, reserved=64):
        self.q.cfg['restartableKinds'] = [*self.q.cfg['restartableKinds'], kind]
        with self.q:
            t = self.q.create(kind, reserved, f'heavy-{kind}.scope', 'cmd')
            t.data.update(state='admitted', restartable=True)
            self.q.write(t)
        self.addCleanup(self.hq().close, t)
        self.host.set_scope(t.scope, used)
        return t

    def request(self, mb):
        wake = self.other('wake', mb, origin='first')
        with self.q:
            ok, _, _ = self.q.look(wake, stop_until=math.inf)
        self.hq().release(self.q, wake)
        self.assertFalse(ok, 'a stop request must never itself admit the job')

    def test_first_chooses_fewest_real_scopes_and_proven_containers_for_both_limits(self):
        # Slice short 500, machine short 1500. Neither the largest scope nor the largest total works alone.
        big = self.rig('big', 800)
        docker = self.rig('docker', 100)
        both = self.rig('both', 600)
        for t, size in ((docker, 1600), (both, 900)):
            path = '/docker/' + t.kind
            self.host._cg(self.host.cg_root + path, size)
            self.hq().note_containers(self.host.box, t.scope, [path])
        self.host.set_slice(1500)
        self.host.set_avail(1024 + 3608 - 1500)
        self.request(3608)
        self.assertEqual([self.q.requested(t) for t in (big, docker, both)], [False, False, True])
        # A later waiter sees the same pending room even after the first disappears.
        self.request(3608)
        self.assertEqual([self.q.requested(t) for t in (big, docker, both)], [False, False, True])
        both.data['sinceMono'] += 1
        self.assertFalse(self.q.requested(both), 'even a reused ticket name and scope have a new start')

    def test_first_never_stops_for_promises_old_tickets_or_insufficient_room(self):
        old = self.other('old', 64, 'admitted')
        self.host.set_scope(old.scope, 900)
        self.q.cfg['restartableKinds'] = ['old']
        job = self.rig('small', 100, reserved=1000)
        self.host.set_slice(1000)
        self.request(3000)      # 900 + 100 used, 900 owed: 292 short, only 100 would come back
        self.assertFalse(any(self.q.requested(t) for t in (old, job)))

    def test_first_only_requests_for_a_memory_shortfall_and_obeys_capacity_afterwards(self):
        job = self.rig('rig', 600)
        self.host.set_slice(600, full10=99)
        self.request(4200)
        self.host.set_slice(600)
        for answer in ((False, 'cpu', 'ok', None), (False, 'pressure', 'high', 500),
                       (False, 'budget', 'ok', 601), (False, 'busy', 'ok', 500, False, False)):
            self.q.capacity = lambda *a: answer
            self.request(4200)
            self.assertFalse(self.q.requested(job))
        self.q.capacity = lambda *a: (False, 'budget', 'ok', 500, False, True)
        self.request(2000)      # room in the slice, only the machine's capacity rule is short
        self.assertTrue(self.q.requested(job))
        self.hq().release(self.q, job)
        self.host.set_slice(0)
        self.request(2000)      # still refused until a fresh capacity answer actually says yes

    def test_first_credits_cleanup_and_only_adds_the_missing_room(self):
        ending = self.rig('ending', 1000)
        a = self.rig('a', 500)
        b = self.rig('b', 500)
        self.host.set_slice(2000)
        self.q.ending(ending)
        self.request(3608)
        self.assertFalse(any(self.q.requested(t) for t in (ending, a, b)))
        # Cleanup sheds pages before the owner can release its ticket. No extra stop for the rising debt.
        self.host.set_scope(ending.scope, 0)
        self.host.set_slice(1000)
        self.request(3608)
        self.assertFalse(any(self.q.requested(t) for t in (ending, a, b)))
        self.request(4108)
        self.assertFalse(self.q.requested(ending))
        self.assertEqual(sum(self.q.requested(t) for t in (a, b)), 1)

    def test_mode_real_small_jobs_pass_a_reserved_job_but_never_its_room(self):
        # A job admitted before the big one arrived runs (1000 MB used); the budget is 4608: the big one (4000) fits
        # once it ends, and until then 608 MB of that room is not its own
        running = self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        running.data['admittedAt'] = self.clock.now() - 700
        with self.q:
            self.q.write(running)
        self.host.set_scope('heavy-run.scope', 1000)
        self.host.set_slice(used_mb=1000)
        big = self.other('big', 4000, since=self.clock.now() - 601)
        ok, why, _ = self.decide(512, keep=False)
        self.assertFalse(ok)
        self.assertIn('pass limit', why, 'mode reserve: held, as before')
        real = self.queue(modeReal=True)
        capped = self.queue(modeReal=True, classes={'build': {'kinds': ['big', 'me'], 'maxJobs': 1}})
        me = self.other('me', 512)
        with self.subTest('the reserved job keeps its class place'), capped:
            ok, _, _ = capped.decide(me, capped.tickets(), self.host.box.facts(capped.cfg))
            self.assertFalse(ok)
        with real:
            ok, why, _ = real.decide(me, real.tickets(), self.host.box.facts(real.cfg))
        self.assertTrue(ok, why)
        me.data.update(state='admitted', admittedAt=self.clock.now())
        with real:
            real.write(me)
        self.host.set_scope(me.scope, 512)
        self.host.set_slice(used_mb=1512)
        later = self.other('later', 512)
        with real:
            ok, why, _ = real.decide(later, real.tickets(), self.host.box.facts(real.cfg))
        self.assertFalse(ok, 'a second pass would take the big job\'s room')
        self.assertIn('pass limit', why)
        # not starved: once the job that ran before it ends, the big one fits beside its passer
        self.hq().close(later)
        self.hq().close(running)
        self.host.drop_scope('heavy-run.scope')
        self.host.set_slice(used_mb=512)
        with real:
            ok, why, _ = real.decide(big, real.tickets(), self.host.box.facts(real.cfg))
        self.assertTrue(ok, why)
        with capped:
            me.data.update(state='waiting', admittedAt=None)
            capped.write(me)
            self.host.drop_scope(me.scope)
            self.host.set_slice(used_mb=0)
            self.assertTrue(capped.decide(big, capped.tickets(), self.host.box.facts(capped.cfg))[0])
        # the capacity rule's shortfall must come back from the jobs before it alone, beside the passer's charge
        self.host.set_scope(running.scope, 1000)
        big.data.update(hookNo=True, capShortMb=300)
        self.assertTrue(real.passes(big, [running], 512 * MB))
        self.assertFalse(real.passes(big, [running], 800 * MB))
        late = self.other('late', 300, 'admitted')
        late.data['admittedAt'] = self.clock.now()
        big.data['shortAt'] = self.clock.now() - 1
        self.assertFalse(real.passes(big, [running, late], 512 * MB), 'a passer since its last figure counts too')
        big.data['shortAt'] = self.clock.now() + 1
        self.assertTrue(real.passes(big, [running, late], 512 * MB))
        # Now let the older ticket start after the big job joined the queue.
        # If the shortfall includes that job, its exit also frees room.
        running.data['admittedAt'] = self.clock.now() - 10
        big.data['shortAt'] = self.clock.now() - 5
        self.assertTrue(real.passes(big, [running], 512 * MB, 608 * MB))
        self.assertFalse(real.passes(big, [running], 609 * MB, 608 * MB))
        big.data['shortAt'] = self.clock.now() - 15
        self.assertFalse(real.passes(big, [running], 512 * MB), 'a stale quote cannot credit a later start')
        self.measured('running', [(60, 400)])
        running.data['admittedAt'] = self.clock.now() - 1998
        self.host.set_scope(running.scope, 400)
        self.assertTrue(real.passes(big, [running], 100 * MB))
        self.assertFalse(real.passes(big, [running], 512 * MB), '600 MB was already returned to the budget')
        big.data.update(capShortMb=None)
        self.assertFalse(real.passes(big, [running], 0), 'refused with no figure: held')
        big.data['origin'] = 'first'
        self.assertFalse(real.passes(big, [], 0, 10 ** 12), 'never past --first')
        big.data.update(origin='ci', next=True)
        self.assertFalse(real.passes(big, [], 0, 10 ** 12), 'nor past --next')

    # ---------- giving back (#2850, mode real) ----------

    def measured(self, kind, runs, end='exited', **more):
        """Runs (seconds, needMb) of kind in the measured history, as heavy_measure writes them."""
        os.makedirs(self.host.state, exist_ok=True)
        with open(os.path.join(self.host.state, 'measured.jsonl'), 'a') as f:
            for seconds, need in runs:
                f.write(json.dumps(dict({'v': 1, 'at': '2025-11-18T00:00:00Z', 'kind': kind, 'end': end, 'code': 0,
                                         'needMb': need, 'peakMb': need, 'usedMb': need, 'seconds': seconds},
                                        **more)) + '\n')

    def running(self, kind, mb, used, age):
        t = self.other(kind, mb, 'admitted', scope=f'heavy-{kind}-run.scope')
        t.data['admittedAt'] = self.clock.now() - age
        with self.q:
            self.q.write(t)
        self.host.set_scope(t.scope, used)
        return t

    def test_a_job_keeps_its_booking_until_its_scope_can_be_measured(self):
        self.measured('test', [(300, 100)] * 5)
        t = self.other('test', 3072, 'admitted')
        t.data['admittedAt'] = self.clock.now()
        me = self.other('build', 2048)
        real = self.queue(modeReal=True)
        facts = dict(self.host.box.facts(real.cfg), budget=4096 * MB)
        self.assertFalse(real.decide(me, [t, me], facts)[0])
        self.assertEqual(real.owed([t]), 3072 * MB)
        self.assertEqual(real.release_of([t]), 0)
        self.host.set_scope(t.scope, 0)
        self.assertEqual(real.owed([t]), 128 * MB)
        self.assertTrue(real.decide(me, [t, me], facts)[0])
        self.assertEqual(self.q.owed([t]), 3072 * MB)
        self.host.drop_scope(t.scope)
        self.host._cg(self.host.cg_root + '/docker/box', 100)
        self.hq().note_containers(self.host.box, t.scope, ['/docker/box'])
        t.data['admittedAt'] -= 1200
        for queue in (self.q, real):
            self.assertEqual(queue.owed([t]), 2972 * MB)
        self.assertEqual(real.release_of([t]), 0)

    def test_mode_real_gives_back_what_a_running_job_no_longer_grows(self):
        # Four runs peaked by 60 s at 1000 MB, one at 300 s at 2000: at 100 s the job can still reach 2000 x 1.15,
        # 2304; less the 500 it uses, it owes 1804 of its 4492 unused
        self.measured('gradle', [(60, 1000)] * 4 + [(300, 2000)])
        self.measured('gradle', [(900, 9000)], end='stopped')        # a stopped run never counts
        t = self.running('gradle', 4992, 500, 100)
        self.assertEqual(self.q.owed([t]), 4492 * MB, 'mode reserve: the whole unused charge')
        real = self.queue(modeReal=True)
        self.assertEqual(real.owed([t]), 1804 * MB)
        mode = {'version': 1, 'heavy': {'capacity': {'mode': 'real'}}}
        self.assertIs(self.hq().settings(self.machine(mode), os.getuid()).get('modeReal'), True, 'mode real')
        for age, owed in ((299, 1804), (300, 4492), (1199, 4492), (1200, 0)):
            # older than every run that peaked: no longer like them, so its whole charge until 20 minutes
            t.data['admittedAt'] = self.clock.now() - age
            self.assertEqual(real.owed([t]), owed * MB, age)
        # fewer than 5 runs, a server charged by its declared size, labelled containers: unknown, 20 minutes
        self.measured('few', [(600, 100)] * 4)
        self.measured('server.x', [(600, 100)] * 5)
        self.measured('boxed', [(600, 100)] * 5)
        for kind in ('few', 'server.x', 'boxed'):
            job = self.running(kind, 3000, 200, 100)
            if kind == 'boxed':
                path = '/docker/boxed'
                self.host._cg(self.host.cg_root + path, 300)
                self.hq().note_containers(self.host.box, job.scope, [path])
            self.assertEqual(real.owed([job]), (2800 if kind != 'boxed' else 2500) * MB, kind)
            job.data['admittedAt'] = self.clock.now() - 1200
            self.assertEqual(real.owed([job]), 0, kind)
        # a ticket without an admission time (an older kit's) is age 0; never above the unused charge
        t.data['admittedAt'] = None
        self.assertEqual(real.owed([t]), 1804 * MB)
        t.data['mb'] = 1000
        self.assertEqual(real.owed([t]), 500 * MB)

    def test_mode_real_keeps_a_place_until_its_holder_exits(self):
        # The work runs outside the holder's scope. Four old rows have no peak time, the fifth does.
        self.measured('build.holder', [(300, 1)] * 4, code=3)
        self.measured('build.holder', [(300, 1)], code=3, peakAtS=0.4)
        real = self.queue(modeReal=True)
        job = self.running('build.holder', 3072, 1, 1)
        for age in (1, 1200, None):
            with self.subTest(age=age):
                job.data['admittedAt'] = None if age is None else self.clock.now() - age
                self.assertEqual(real.owed([job]), 3071 * MB)

        # A booking can exit successfully too. Even five small successes from before --hold must not
        # give the room to someone else while the actual work runs in another slice.
        self.measured('build.holder', [(900, 20)] * 5)
        hq = self.hq()
        hq.release(real, job)
        held = real.enter('build.holder', 3072, 'heavy-book.scope', 'book', 0, hold=True)
        self.addCleanup(hq.release, real, held)
        self.host.set_scope(held.scope, 1)
        for age in (10, 1200):
            self.clock.t = held.data['admittedAt'] + age
            self.assertEqual(real.owed(self.live()), 3071 * MB)
        self.assertIn('names no containers', hq.status(real)['jobs'][0]['note'])

    def test_a_holds_named_containers_come_off_it_and_are_not_expected_back(self):
        # #2467: a server start held 9100 MB in full while its servers already used 4600 MB of it. The rest stays held
        # while it is half up; a server that stops gives the hold its room back; the hold's end gives back only the
        # rest, as the servers run on.
        hq = self.hq()
        for real in (self.queue(), self.queue(modeReal=True)):
            held = real.enter('server.wake', 9100, 'heavy-wake.scope', 'sh', 0, hold=True, containers='net=a')
            self.host.set_scope(held.scope, 0)
            self.assertIsNone(hq.status(real)['jobs'][0]['note'])
            self.assertEqual(real.owed(self.live()), 9100 * MB, 'nothing started yet')
            self.host._cg(self.host.cg_root + '/docker/a', 4600)
            hq.note_containers(self.host.box, held.scope, ['/docker/a'], hold=True)
            self.assertEqual(real.owed(self.live()), 4500 * MB)
            self.assertEqual(real.release_of(self.live()), 4500 * MB)
            self.assertEqual(real.use_of(self.live())[2], 0)
            self.host._cg(self.host.cg_root + '/docker/a', 9500)
            self.assertEqual(real.owed(self.live()), 0)
            shutil.rmtree(self.host.cg_root + '/docker/a')
            self.assertEqual(real.owed(self.live()), 9100 * MB, 'it crashed: the start still needs its room')
            hq.release(real, held)
            self.assertEqual(real.owed(self.live()), 0)

    def test_a_container_counts_for_one_job_only(self):
        # #2467: two holds can name the same label, and a job's own labelled container can carry it too
        hq = self.hq()
        os.makedirs(os.path.dirname(self.host.queue_root), exist_ok=True)
        read = lambda scope: hq.container_cgroups(self.host.box.queue_dir, scope)
        hq.note_containers(self.host.box, 'heavy-b.scope', ['/docker/x', '/docker/y'], hold=True)
        hq.note_containers(self.host.box, 'heavy-a.scope', ['/docker/x'], hold=True)
        self.assertEqual((read('heavy-a.scope'), read('heavy-b.scope')), (['/docker/x'], ['/docker/y']))
        hq.note_containers(self.host.box, 'heavy-z.scope', ['/docker/x'])
        self.assertEqual((read('heavy-a.scope'), read('heavy-z.scope')), ([], ['/docker/x']))
        for scope in ('heavy-z.scope', 'heavy-a.scope'):
            hq.forget_containers(self.host.box, scope)
        self.assertEqual(read('heavy-b.scope'), ['/docker/x', '/docker/y'])

    def test_mode_real_only_successful_runs_count_toward_five(self):
        self.measured('test', [(300, 100)] * 4, step='unit')
        self.measured('test', [(300, 100)], step='unit', code=1)
        self.measured('test', [(300, 100)], step='unit', code=None)
        real = self.queue(modeReal=True)
        job = self.running('test', 3072, 100, 1)
        job.data['step'] = 'unit'
        self.assertEqual(real.owed([job]), 2972 * MB)
        self.measured('test', [(300, 1000)], step='other')
        self.assertEqual(real.owed([job]), 1052 * MB, 'the kind has five successes, the step still has four')

    def test_mode_real_newest_restartable_job_gives_way_when_memory_stays_tight(self):
        old = self.rig('test.old', 500)
        new = self.rig('test.new', 500)
        plain = self.running('test.plain', 600, 500, 10)
        old.data['admittedAt'], new.data['admittedAt'] = self.clock.now() - 60, self.clock.now() - 30
        with self.q:
            self.q.write(old)
            self.q.write(new)
        hq = self.hq()
        tight = hq.tight_mb(hq.meminfo_figures(self.host.meminfo))
        self.assertEqual(tight, 4688, 'the rule\'s margin of 32000000 kB without swap')
        q = self.queue(modeReal=True, restartableKinds=['test.old', 'test.new', 'test.plain'])
        self.host.set_avail(tight)
        self.assertFalse(q.gives_way(new), 'at the margin is not under it')
        self.host.set_avail(tight - 1)
        self.assertFalse(q.gives_way(new), 'one look is a dip')
        self.clock.t += 4.9
        self.assertFalse(q.gives_way(new))
        self.host.set_avail(tight)
        self.assertFalse(q.gives_way(new))
        self.host.set_avail(tight - 1)
        self.assertFalse(q.gives_way(new), 'a break starts the time again')
        self.clock.t += 5
        self.assertEqual([q.gives_way(t) for t in (new, old, plain)], [True, False, False])
        self.assertFalse(self.queue(restartableKinds=['test.old', 'test.new']).gives_way(new), 'mode reserve')

    def test_first_precedes_ci_and_aged_jobs_and_keeps_arrival_order(self):
        self.other('old', 3000, since=self.clock.now() - 1801)  # v1 without an origin
        self.other('build', 3000, origin='ci')
        wake = self.other('server.wake', 3000, origin='first')
        with self.q:
            ok, why, fig = self.q.look(wake)
        self.assertTrue(ok, why)
        self.assertEqual(fig['position'], 1)
        ok, _, fig = self.decide(3000, origin='first', ciFirstSeconds=0)
        self.assertFalse(ok)
        self.assertEqual(fig['position'], 2)
        jobs = self.hq().status(self.q)['jobs']
        self.assertEqual([j['origin'] for j in jobs], ['first', 'first', 'other', 'ci'])
        self.assertEqual([j['state'] for j in jobs], ['waiting'] * 4)

    def test_next_ranks_after_every_first_job_and_before_ci_and_aged_jobs(self):
        # #3132: a deploy's job. The v1 tickets of an older kit (no origin, no next) keep their places behind it.
        self.other('old', 1000, since=self.clock.now() - 1801)
        self.other('build', 1000, origin='ci')
        a, b = self.other('deploy', 1000, origin='next'), self.other('deploy', 1000, origin='next')
        first = self.other('server.wake', 1000, origin='first')     # comes later, still goes first
        with self.q:
            places = [self.q.look(t)[2]['position'] for t in (first, a, b)]
        self.assertEqual(places, [1, 2, 3], 'two --next jobs go by arrival')
        with self.queue(ciFirstSeconds=0) as q:
            self.assertEqual([q.look(t)[2]['position'] for t in (first, a, b)], [1, 2, 3])
        jobs = self.hq().status(self.q)['jobs']
        self.assertEqual([j['origin'] for j in jobs], ['first', 'next', 'next', 'other', 'ci'])
        # an older heavy beside it does not know `next`: it reads the ticket as a CI job's, never as a --first one
        self.assertEqual((a.data['v'], a.data['origin'], a.data['next']), (1, 'ci', True))

    def test_next_is_reserved_at_once_in_every_capacity_mode_and_stops_nothing(self):
        # 1000 MB run, 4000 wait: the 608 MB beside it are free in mode real for a job that passes an ordinary
        # reservation (test_mode_real_small_jobs_pass...), never past --next. Only --first passes it.
        for mode in ({}, {'modeReal': True}):
            with self.subTest(mode=mode):
                self.q = self.queue(**mode)
                rig = self.rig('test.rig', 1000)
                rig.data['admittedAt'] = self.clock.now() - 700
                with self.q:
                    self.q.write(rig)
                self.host.set_slice(used_mb=1000)
                deploy = self.other('deploy', 4000, origin='next')
                with self.q:
                    ok, why, fig = self.q.look(deploy, stop_until=math.inf)
                self.assertFalse(ok, why)
                self.assertIn('--next', fig['reserved'])
                self.assertFalse(self.q.requested(rig), 'only --first may ask a running job to stop')
                for origin in (None, 'ci', 'next'):
                    self.assertFalse(self.decide(512, origin=origin, keep=False)[0], origin)
                self.assertTrue(self.decide(512, origin='first', keep=False)[0])
                self.host.set_avail(2500)    # 2500 + 1000 - 1024 is short: holding the others would not help it
                self.assertTrue(self.decide(512, keep=False)[0])
                self.host.set_avail(16000)
                self.hq().release(self.q, deploy)
                self.hq().release(self.q, rig)

    def test_first_reserves_at_once_only_while_running_jobs_can_make_room(self):
        running = self.other('running', 2000, 'admitted')
        self.host.set_scope(running.scope, 2000)
        self.host.set_slice(used_mb=2000)
        wake = self.other('server.wake', 4000, origin='first')
        with self.q:
            ok, why, fig = self.q.look(wake)
        self.assertFalse(ok, why)
        self.assertIn('--first', fig['reserved'])
        for origin in ('ci', 'first'):
            self.assertFalse(self.decide(512, origin=origin, keep=False)[0])
        self.host.set_avail(2500)    # even 2500 + 2000 - 1024 is short
        self.assertTrue(self.decide(512, origin='ci', keep=False)[0])
        self.assertEqual(self.live()[0].state, 'admitted')

    def test_first_gets_its_share_before_older_waiters_and_leaves_the_rest_free(self):
        self.other('build', 3000, origin='ci')
        self.other('wake', 4000, origin='first')
        ok, why, fig = self.decide(512)
        self.assertTrue(ok, why)
        self.assertEqual(fig['roomMb'], 608)   # 4608 - 4000, the build cannot fit beside the wake

    def test_first_and_next_still_need_pressure_class_and_capacity_clearance(self):
        self.other('server', 1000, 'admitted')
        for origin in ('first', 'next'):
            self.q.capacity = None
            self.host.set_slice(used_mb=0, full10=99)
            self.assertFalse(self.decide(500, origin=origin, keep=False)[0])
            self.host.set_slice(used_mb=0)
            classes = {'servers': {'kinds': ['server', 'me'], 'maxJobs': 1}}
            self.assertFalse(self.decide(500, origin=origin, keep=False, classes=classes)[0])
            self.q.capacity = lambda *a: (False, 'busy', 'ok', 2000)
            ok, why, _ = self.decide(500, origin=origin, look=True)
            self.assertFalse(ok)
            self.assertIn('capacity check', why)
        self.assertTrue(self.decide(500, origin='ci')[0], '1000 MB back cannot cover the capacity shortfall')

    def test_only_a_ci_ticket_says_so(self):
        # #2673: the mark is a ticket's origin 'ci'; any other origin, or none (an older kit's ticket), is not CI.
        # The wait log names each job's origin, so CI jobs' waits can be counted apart.
        for origin, want in (('ci', 'ci'), ('agent', None), (None, None)):
            t = self.other(f'o{origin}', 100, origin=origin)
            self.assertEqual(t.data.get('origin'), want)
            self.assertEqual(self.q.priority(t), 2 if want == 'ci' else 3)
        for origin, logged in (('ci', 'ci'), (None, 'other'), ('first', 'first'), ('next', 'next')):
            t = self.q.enter('gradle', 100, 'heavy-gradle-1.scope', 'gradlew', 60, origin=origin)
            self.hq().release(self.q, t)
            self.assertEqual(self.host.log()[-1]['origin'], logged)

    def test_a_job_larger_than_the_budget_runs_alone(self):
        ok, why, _ = self.decide(6000)
        self.assertTrue(ok)
        self.assertIn('alone', why)

    def test_a_job_larger_than_the_budget_waits_for_the_others(self):
        self.other('small', 500, 'admitted')
        ok, why, _ = self.decide(6000)
        self.assertFalse(ok)
        self.assertIn('larger than the budget', why)

    def test_a_first_job_larger_than_the_budget_goes_before_later_ones(self):
        self.other('huge', 9000)
        ok, why, _ = self.decide(100)
        self.assertFalse(ok)
        self.assertIn('runs alone', why)

    def test_a_job_that_cannot_fit_even_when_the_queue_empties_does_not_hold_it(self):
        self.other('small', 512, 'admitted', scope='heavy-small.scope')
        self.host.set_scope('heavy-small.scope', 512)
        self.host.set_slice(used_mb=512)
        self.host.set_avail(4000)                   # once small ends: 4000 + 512 - 1024 = 3488 < 3500
        self.other('big', 3500, since=self.clock.now() - 601)
        ok, why, _ = self.decide(512)
        self.assertTrue(ok, why)                    # holding the queue for big would help nobody

    def test_past_the_pass_limit_nothing_passes_while_a_running_job_would_make_room(self):
        self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        self.host.set_scope('heavy-run.scope', 1000)
        self.host.set_slice(used_mb=1000)
        self.host.set_avail(4000)                   # once running ends: 4000 + 1000 - 1024 = 3976 >= 3500
        self.other('big', 3500, since=self.clock.now() - 601)
        ok, why, _ = self.decide(512)
        self.assertFalse(ok)
        self.assertIn('pass limit', why)

    def test_a_job_larger_than_the_budget_still_needs_the_machines_free_memory(self):
        self.host.set_avail(1200)
        ok, why, _ = self.decide(6000, keep=False)
        self.assertFalse(ok)                        # alone, but the machine does not have the budget free
        self.assertIn('larger than the budget', why)
        self.host.set_avail(16000)
        self.host.set_slice(used_mb=1000)           # plain heavy jobs use more than the headroom
        self.assertFalse(self.decide(6000, keep=False)[0])
        self.host.set_slice(used_mb=0)
        self.assertTrue(self.decide(6000, keep=False)[0])

    def test_low_swap_counts_only_with_memory_pressure(self):
        # 12-13: 214 MB of swap free (cold pages) beside 22 GB available held CI for an hour; 12-18: full swap asked
        # each job for 1 GB of available memory on top, beside ~1 % pressure. Low swap asks nothing more of memory:
        # the job and vmReserveMb fit in available memory, so it starts while the machine is calm
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=0)
        self.assertTrue(self.decide(3072, keep=False, look=True)[0])
        self.host.set_avail(1124, swap_total_mb=4096, swap_free_mb=0)     # 100 + vmReserveMb 1024: just covered
        self.assertTrue(self.decide(100, keep=False, look=True)[0])
        self.host.set_avail(1123, swap_total_mb=4096, swap_free_mb=0)     # the box check still holds it
        self.assertFalse(self.decide(100, keep=False, look=True)[0])
        self.host.set_level('severe')
        self.host.set_avail(2124, swap_total_mb=0, swap_free_mb=0)        # no swap at all: no swap check
        self.assertTrue(self.decide(100, keep=False, look=True)[0])
        self.host.set_avail(2124, swap_total_mb=4096, swap_free_mb=0)     # swapFreeMinMb 0: the swap check is off
        self.assertFalse(self.decide(100, keep=False, look=True)[0])
        self.assertTrue(self.decide(100, keep=False, look=True, swapFreeMinMb=0)[0])

    def test_low_swap_waits_while_the_machine_is_under_memory_pressure(self):
        # swap is a machine-wide state: a quiet slice says nothing about other slices swapping hard (skyrpg#2514).
        # The level is the capacity rule's (t3-capacity's), never limits of the queue's own: elevated holds a start
        # at full avg10 2 %, below the slice brake's pressureFull10 5, and with capacityCheck false too
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=214)
        for level, admit in (('ok', True), ('elevated', False), ('severe', False)):
            with self.subTest(level=level):
                self.host.set_level(level)
                ok, why, _ = self.decide(100, keep=False, look=True, capacityCheck=False)
                self.assertEqual(ok, admit, why)
                if not admit:
                    self.assertIn(f'swap free 214 MB is under swapFreeMinMb 1024 MB and the machine memory pressure '
                                  f'is {level}', why)
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=2000)    # enough swap: no machine check
        self.assertTrue(self.decide(100, keep=False, look=True)[0])

    def test_low_swap_asks_the_level_only_for_a_job_that_would_start(self):
        # each ask is a `heavy facts` run under the queue lock: a waiter that does not fit never asks, however long
        # swap stays low
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=214)
        asked = []
        self.host.box.level = lambda: asked.append(1) or ('ok', None)
        self.host.set_slice(used_mb=4000)
        self.assertFalse(self.decide(2048, keep=False, look=True)[0])
        self.assertEqual(asked, [])
        self.host.set_slice(used_mb=0)
        self.assertTrue(self.decide(2048, keep=False, look=True)[0])
        self.assertEqual(asked, [1])

    def test_low_swap_with_unknown_machine_pressure_waits(self):
        # no answer from the rule's reader, a reader that fails, or none at all: never an admit on free memory alone
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=214)

        def broken():
            raise OSError('heavy facts cannot run')
        for name, reader in (('no answer', lambda: (None, 'heavy facts gave no answer within 5 s')),
                             ('not a level', lambda: ('calm', None)), ('broken', broken), ('no reader', None)):
            with self.subTest(name):
                self.host.box.level = reader
                ok, why, _ = self.decide(100, keep=False, look=True)
                self.assertFalse(ok)
                self.assertIn('and the machine memory pressure is unknown', why)
        # a busy answer (exit 75) without a level: its busy reason alone would read as the level's
        self.host.box.level = lambda: (None, 'job-default: ceiling')
        self.assertIn('memory pressure is unknown (no level: job-default: ceiling)',
                      self.decide(100, keep=False, look=True)[1])

    def test_low_swap_with_a_capacity_check_takes_the_level_from_its_answer(self):
        # #2335: the capacity check is a `heavy facts` run under the queue lock whose answer carries the level: a
        # start asks it once, not a second time for the level (the lock waits for one answer, not two)
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=214)
        asked = []
        self.host.box.level = lambda: asked.append(1) or ('ok', None)
        for level, admit, why in (('ok', True, 'fits'), ('elevated', False, 'memory pressure is elevated'),
                                  (None, False, 'memory pressure is unknown (no level: free)')):
            with self.subTest(level=level):
                q, calls = self.checked([(True, 'free')], level=level)
                me = self.other('me', 100)
                with q:
                    ok, got, _ = q.look(me)
                self.hq().close(me)
                self.assertEqual((ok, len(calls)), (admit, 1), got)
                self.assertIn(why, got)
                self.assertIs(me.data.get('hookNo', False), False, 'the level is the queue\'s rule, not a refusal')
        self.assertEqual(asked, [], 'the box reader is not asked beside the capacity check')
        self.assertEqual(q.lock_wait(), self.hq().LOCK_TIMEOUT + self.hq().CAPACITY_SECONDS)

    def test_a_missing_meminfo_figure_is_never_a_silent_admit(self):
        self.host.set_avail(22000, swap_total_mb=8192, swap_free_mb=None)
        ok, why, _ = self.decide(100, keep=False)
        self.assertFalse(ok)
        self.assertIn('swap free unknown (no SwapFree figure in meminfo)', why)
        self.host.set_avail(None, swap_total_mb=8192, swap_free_mb=214)
        ok, why, _ = self.decide(100, keep=False)
        self.assertFalse(ok)
        self.assertIn('swap free 214 MB is under swapFreeMinMb 1024 MB and available memory is unknown', why)

    def hooked(self, answers, **cfg):
        """A queue whose admit command is a fake: it answers from the list (the last answer repeats)."""
        calls = []

        def hook(argv, timeout):
            calls.append((argv, timeout))
            return answers[min(len(calls), len(answers)) - 1]
        settings = dict(self.cfg, admitCommand=['/bin/true', '--mb', '{mb}'], **cfg)
        q = self.hq().Queue(self.host.box, settings, now=self.clock.now, sleep=self.clock.sleep,
                            monotonic=self.clock.monotonic, out=self.lines.append, hook=hook)
        return q, calls

    def test_the_admit_command_is_asked_with_the_reservation(self):
        q, calls = self.hooked([(0, '')])
        t = q.enter('gradle', 2048, 's.scope', 'x', 60)
        self.assertEqual(t.state, 'admitted')
        self.assertEqual(calls, [(['/bin/true', '--mb', '2048'], 20)])
        self.hq().release(q, t)

    def test_the_admit_command_saying_no_keeps_the_job_waiting_in_its_place(self):
        q, calls = self.hooked([(1, 'available 900MB: NOT OK'), (None, 'no answer in 20 s'), (0, '')])
        self.other('later', 100)                    # joins after: must not get ahead
        t = q.enter('gradle', 2048, 's.scope', 'x', 600)
        self.assertEqual(t.state, 'admitted')
        self.assertEqual(len(calls), 3)
        self.assertIn('the admit command says not now (exit 1: available 900MB: NOT OK)', self.lines[0])
        self.hq().release(q, t)

    def test_the_admit_command_is_not_asked_when_the_queue_says_no(self):
        self.host.set_slice(used_mb=4500)
        q, calls = self.hooked([(0, '')])
        with self.assertRaises(self.hq().GaveUp):
            q.enter('gradle', 2048, 's.scope', 'x', 30)
        self.assertEqual(calls, [])

    # ---------- #866: the machine's capacity rule, asked by heavy itself ----------

    def checked(self, answers, level='ok', **cfg):
        """A queue whose capacity check is a fake: it answers from the list (the last answer repeats), each answer
        at the pressure level `level`."""
        calls = []

        def capacity(kind, mb, step=None):
            calls.append((kind, mb) if step is None else (kind, mb, step))
            answer = answers[min(len(calls), len(answers)) - 1]
            if isinstance(answer, Exception):
                raise answer
            return (*answer, level)
        q = self.hq().Queue(self.host.box, dict(self.cfg, **cfg), now=self.clock.now, sleep=self.clock.sleep,
                            monotonic=self.clock.monotonic, out=self.lines.append, capacity=capacity)
        return q, calls

    def test_a_queued_job_waits_while_the_capacity_check_says_not_free(self):
        q, calls = self.checked([(False, 'job-build: budget (900 MB free, 3072 MB needed, level ok)'),
                                 (False, 'heavy facts gave no answer within 5 s'), (True, 'free')])
        self.other('ahead', 100)                    # another waiter: its share is kept, this one still fits
        t = q.enter('build', 3072, 's.scope', 'x', 600, step='app:jar')
        self.assertEqual(t.state, 'admitted')
        self.assertEqual(calls, [('build', 3072, 'app:jar')] * 3,
                         'asked with the kind, the reservation and the step (#2650: its charge), on each look')
        self.assertIn('the capacity check says not now (job-build: budget (900 MB free', self.lines[0])
        self.hq().release(q, t)

    def test_a_check_that_fails_or_answers_oddly_is_never_a_yes(self):
        for answer in (OSError('no heavy'), (1, 'free'), ('yes', 'free'), (None, 'x')):
            with self.subTest(answer=answer):
                q, calls = self.checked([answer])
                with self.assertRaises(self.hq().GaveUp) as e:
                    q.enter('build', 1024, 's.scope', 'x', 10)
                self.assertIn('the capacity check says not now', str(e.exception))
                self.assertEqual(self.host.files(), [], 'no ticket left behind')

    def test_the_capacity_check_is_asked_after_the_queue_rule_and_before_the_admit_command(self):
        self.host.set_slice(used_mb=4500)
        q, calls = self.checked([(True, 'free')])
        with self.assertRaises(self.hq().GaveUp):
            q.enter('gradle', 2048, 's.scope', 'x', 30)
        self.assertEqual(calls, [], 'the queue said no: not asked')
        self.host.set_slice(used_mb=0)
        hooks = []
        q, calls = self.checked([(False, 'busy')], admitCommand=['/bin/true'])
        q.hook = lambda argv, timeout: hooks.append(argv) or (0, '')
        with self.assertRaises(self.hq().GaveUp):
            q.enter('gradle', 2048, 's.scope', 'x', 30)
        self.assertGreater(len(calls), 0)
        self.assertEqual(hooks, [], 'the capacity rule said no: the admit command is not asked')

    def test_a_waiter_the_capacity_check_refuses_keeps_no_room_for_itself(self):
        q, _calls = self.checked([(False, 'busy')])
        me = self.other('me', 2048)
        with q:
            ok, _why, _fig = q.look(me)
        self.assertFalse(ok)
        self.assertIs(me.data['hookNo'], True, 'the jobs behind it do not keep its room (as for the admit command)')

    def test_capacity_check_off_in_the_machine_file_is_not_asked(self):
        q, calls = self.checked([(False, 'busy')], capacityCheck=False)
        t = q.enter('build', 1024, 's.scope', 'x', 10)
        self.assertEqual((t.state, calls), ('admitted', []))
        self.hq().release(q, t)
        hq = self.hq()
        self.assertIs(hq.machine_file.fields({}, hq.SETTINGS, 'test')['capacityCheck'], True, 'on by default')
        for bad in (0, 1, 'false', None):
            with self.subTest(bad=bad), self.assertRaises(hq.machine_file.MachineFileError):
                hq.machine_file.fields({'capacityCheck': bad}, hq.SETTINGS, 'test')

    def test_a_job_without_kind_waits_for_capacity_then_runs(self):
        hq = self.hq()
        answers = iter([(False, 'level elevated'), (False, 'level elevated'), (True, 'free')])
        waited = hq.capacity_wait(lambda: next(answers), 600, 2, out=self.lines.append,
                                  monotonic=self.clock.monotonic, sleep=self.clock.sleep)
        self.assertEqual(waited, 4)
        self.assertEqual(len([x for x in self.lines if x.startswith('waiting for capacity: level elevated')]), 1,
                         'said once while the reason stays the same')

    def test_a_slow_first_answer_that_is_free_says_nothing(self):
        """#981 leftover 1: the "free after waiting" line is said only after at least one answer that was not free.
        A first ask that itself takes a second or more (a loaded machine) is no wait, and a heavy that says nothing
        else must still say nothing (heavy.test.py counts its `heavy:` lines)."""
        hq = self.hq()

        def slow_free():
            self.clock.t += 1.5                     # the ask itself takes 1.5 s
            return True, 'free'
        self.lines.clear()
        waited = hq.capacity_wait(slow_free, 600, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                                  sleep=self.clock.sleep)
        self.assertEqual((waited, self.lines), (1.5, []))
        answers = iter([(False, 'busy'), (True, 'free')])
        hq.capacity_wait(lambda: next(answers), 600, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                         sleep=self.clock.sleep)
        self.assertEqual(self.lines[-1], 'the capacity check says free after waiting 2s', 'a real wait is said')

    def test_a_queued_job_admitted_at_its_first_slow_look_says_nothing(self):
        """The same rule for the queue's "admitted after waiting" line: only after a look that said not now."""
        hq = self.hq()

        def slow_capacity(kind, mb, step=None):
            self.clock.t += 1.5
            return True, 'free', 'ok'
        q = hq.Queue(self.host.box, self.cfg, now=self.clock.now, sleep=self.clock.sleep,
                     monotonic=self.clock.monotonic, out=self.lines.append, capacity=slow_capacity)
        self.lines.clear()
        t = q.enter('gradle', 2048, 'heavy-gradle-1.scope', 'gradlew', 60)
        self.assertEqual((t.state, self.lines), ('admitted', []))
        hq.release(q, t)

    def test_a_job_without_kind_gives_up_and_a_broken_check_is_not_free(self):
        hq = self.hq()

        def broken():
            raise ValueError('garbled')
        for check, why in ((lambda: (False, 'busy'), 'busy'), (broken, 'ValueError: garbled'),
                           (lambda: ('free', 'free'), 'free')):
            with self.subTest(why=why), self.assertRaises(hq.GaveUp) as e:
                hq.capacity_wait(check, 10, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                                 sleep=self.clock.sleep)
            self.assertIn('gave up after waiting', str(e.exception))
            self.assertIn(why, str(e.exception))

    def test_a_stop_signal_while_waiting_for_capacity_ends_the_wait(self):
        hq = self.hq()

        def check():
            os.kill(os.getpid(), signal.SIGTERM)    # blocked meanwhile: taken only between asks
            return False, 'busy'
        with self.assertRaises(hq.Stopped) as e:
            hq.capacity_wait(check, 600, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                             sleep=self.clock.sleep)
        self.assertEqual(e.exception.sig, signal.SIGTERM)
        self.assertNotIn(signal.SIGTERM, signal.pthread_sigmask(signal.SIG_BLOCK, []), 'the mask is given back')

    def lock_taken(self):
        """Whether someone holds the queue lock: tried from another open file, as another process would."""
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    def test_a_job_without_kind_asks_under_the_queue_lock_and_keeps_it_once_free(self):
        """Two plain waiters are admitted one at a time (#866): each ask is made under the lock, the lock is let go
        between asks, and a "free" returns with it held, for the caller to drop once its scope can be counted."""
        hq = self.hq()
        answers = iter([(False, 'busy'), (True, 'free')])
        held = []

        def check():
            held.append(self.lock_taken())
            return next(answers)
        self.lines.clear()
        orig_sleep = self.clock.sleep
        between = []
        self.clock.sleep = lambda s: (between.append(self.lock_taken()), orig_sleep(s))
        try:
            hq.capacity_wait(check, 600, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                             sleep=self.clock.sleep, lock=self.q)
        finally:
            self.clock.sleep = orig_sleep
        self.assertEqual((held, between), ([True, True], [False]))
        self.assertTrue(self.lock_taken(), 'still held once free')
        self.assertIsNone(self.q.sigs, 'the lock no longer ends a wait with Stopped')
        self.q.drop()
        self.assertFalse(self.lock_taken())

    def test_a_queue_lock_that_stays_taken_gives_up_on_time_without_asking(self):
        hq = self.hq()
        with self.q:
            pass                                    # makes the folder and the lock file
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)              # another open file: to the queue, another process
        asked = []
        for limit in (0, 30):
            with self.subTest(limit=limit), self.assertRaises(hq.GaveUp) as cm:
                start = self.clock.t
                hq.capacity_wait(lambda: asked.append(1) or (True, 'free'), limit, 2, out=self.lines.append,
                                 monotonic=self.clock.monotonic, sleep=self.clock.sleep, lock=self.q)
            self.assertIn('queue lock', str(cm.exception))
            self.assertGreaterEqual(self.clock.t - start, max(limit, hq.LOCK_MIN))   # --wait 0 still tries LOCK_MIN
            self.assertLessEqual(self.clock.t - start, max(limit, hq.LOCK_MIN) + 1)
        self.assertEqual(asked, [])
        self.assertIsNone(self.q.lock_fd)

    def test_without_a_limit_a_wait_ends_only_by_a_free_answer_or_a_stuck_lock(self):
        hq, start = self.hq(), self.clock.t                     # #1891: two hours of "busy" refused the job before
        self.clock.start = math.inf                             # this wait is longer than the clock's own stop
        sent = []                                               # #1892: but it is never unseen: one alert at 2 h
        hq.capacity_wait(lambda: (self.clock.t - start > 5 * 3600, 'busy'), math.inf, 60, out=self.lines.append,
                         monotonic=self.clock.monotonic, sleep=self.clock.sleep, lock=self.q,
                         alert=lambda text: (sent.append((self.clock.t - start, text)), (True, ''))[1])
        self.q.drop()
        self.assertGreater(self.clock.t - start, 5 * 3600)
        self.assertFalse([x for x in self.lines if 'then exit' in x], self.lines[:2])
        self.assertEqual(len(sent), 1, sent)
        self.assertTrue(hq.STUCK_ALERT <= sent[0][0] < hq.STUCK_ALERT + 120 and 'busy' in sent[0][1], sent)
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with mock.patch.object(hq, 'LOCK_STUCK', 20), self.assertRaises(hq.GaveUp) as cm:
            hq.capacity_wait(lambda: (True, 'free'), math.inf, 2, out=self.lines.append,
                             monotonic=self.clock.monotonic, sleep=self.clock.sleep, lock=self.q)
        self.assertIn('queue lock', str(cm.exception))

    def test_a_busy_check_a_stop_or_a_give_up_lets_the_queue_lock_go(self):
        hq = self.hq()

        def stop():
            os.kill(os.getpid(), signal.SIGTERM)
            return False, 'busy'
        for check, error in ((lambda: (False, 'busy'), hq.GaveUp), (stop, hq.Stopped)):
            with self.subTest(error=error.__name__), self.assertRaises(error):
                hq.capacity_wait(check, 10, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                                 sleep=self.clock.sleep, lock=self.q)
            self.assertIsNone(self.q.lock_fd)
            self.assertFalse(self.lock_taken())

    def test_a_plain_waiter_killed_while_it_holds_the_queue_lock_frees_it(self):
        """Stops half-way: the lock is an flock, so a waiter killed with -9 while it holds it loses it with its file
        (no lock file to clean up), and the next waiter goes on at once."""
        hq = self.hq()
        with self.q:
            pass
        path = os.path.join(self.host.box.queue_dir, 'lock')
        code = ('import fcntl, os, sys, time; fd = os.open(sys.argv[1], os.O_RDWR); fcntl.flock(fd, fcntl.LOCK_EX); '
                'print("held", flush=True); time.sleep(300)')
        p = subprocess.Popen([sys.executable, '-I', '-c', code, path], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(timeout=60), p.stdout.close()))
        self.assertEqual(read_line(p), 'held\n')
        self.assertTrue(self.lock_taken())
        p.kill()
        p.wait(timeout=60)
        q = hq.Queue(self.host.box, self.cfg, out=self.lines.append)    # the real clock: a real lock wait
        start = time.monotonic()
        hq.capacity_wait(lambda: (True, 'free'), 30, 2, out=self.lines.append, lock=q)
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(self.lock_taken())
        q.drop()

    def test_a_real_admit_command_that_hangs_is_cut_off(self):
        hq = self.hq()
        start = time.monotonic()
        code, line = hq.run_hook(['/bin/sh', '-c', 'sleep 60 & sleep 60'], 1)
        self.assertIsNone(code)
        self.assertIn('no answer in 1 s', line)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(hq.run_hook(['/bin/sh', '-c', 'echo checking; echo NOT OK; exit 3'], 5), (3, 'NOT OK'))
        self.assertEqual(hq.run_hook(['/bin/sh', '-c', 'exit 0'], 5)[0], 0)
        self.assertIsNone(hq.run_hook([os.path.join(self.host.dir, 'missing')], 5)[0])

    def refusing(self, refused_mb):
        """A queue whose admit command refuses only jobs of refused_mb (another tool's reservation leaves too little
        for them, as a t3-capacity-style check says)."""
        def hook(argv, timeout):
            return (1, 'NOT OK') if argv[-1] == str(refused_mb) else (0, '')
        settings = dict(self.cfg, admitCommand=['/bin/true', '{mb}'])
        return self.hq().Queue(self.host.box, settings, now=self.clock.now, sleep=self.clock.sleep,
                               monotonic=self.clock.monotonic, out=self.lines.append, hook=hook)

    def test_a_waiter_the_admit_command_refuses_keeps_no_room_for_itself(self):
        q = self.refusing(3072)                     # budget 4608 MB; nothing runs
        x = self.other('x', 3072, since=self.clock.now() - 7000)    # first, and long past the pass limit
        with q:
            ok, why, _ = q.look(x)
        self.assertFalse(ok)
        self.assertIn('admit command says not now', why)
        self.assertIs(self.live()[0].data['hookNo'], True)          # written into its ticket
        y = q.enter('y', 2048, 'y.scope', 'x', 0)   # fits the queue and the admit command: starts on this look
        self.assertEqual(y.state, 'admitted')
        self.hq().release(q, y)

    def test_a_refused_waiter_past_the_pass_limit_still_holds_while_a_running_job_would_make_room(self):
        self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        self.host.set_scope('heavy-run.scope', 1000)
        self.host.set_slice(used_mb=1000)
        q = self.refusing(3072)
        x = self.other('x', 3072, since=self.clock.now() - 601)
        with q:
            self.assertFalse(q.look(x)[0])
        ok, why, _ = self.decide(2048)              # y fits, but x gets its turn once the running job ends
        self.assertFalse(ok)
        self.assertIn('pass limit', why)

    def test_a_job_passes_a_refused_big_one_until_it_is_reserved_and_holding_helps(self):
        """#2742: a later job that fits passes a first job that does not, and the first one counts the pass. Once it
        is reserved (here: passed passLimitJobs times; passLimitSeconds alike) nothing passes it, but only while the
        end of the running queued jobs covers what the capacity rule found short for it: memory held outside the queue
        (agents) is not given back by holding the queue, and seven jobs that fitted waited half an hour for nothing."""
        hq, short = self.hq(), [7000]
        self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        self.host.set_scope('heavy-run.scope', 1000)
        self.host.set_slice(used_mb=1000)
        q = hq.Queue(self.host.box, dict(self.cfg, passLimitJobs=1), now=self.clock.now, sleep=self.clock.sleep,
                     monotonic=self.clock.monotonic, out=self.lines.append,
                     capacity=lambda kind, mb, step=None: (False, 'busy', 'ok', short[0]))
        big = self.other('big', 3072)               # fits the slice (room 3608 MB); the capacity rule says no
        with q:
            self.assertEqual(q.look(big)[2]['passed'], 0)
        self.assertTrue(self.decide(512, keep=False, passLimitJobs=1)[0], 'big does not fit now: a small job passes')
        self.other('small', 512, 'admitted', scope='heavy-small.scope')    # it started
        with q:
            _, _, fig = q.look(big)
        self.assertEqual((fig['passed'], fig['reserved']), (1, 'was passed 1 time (passLimitJobs 1)'))
        self.assertEqual(self.live()[1].data['passed'], 1, 'in its ticket, for the jobs behind it')
        self.assertTrue(self.decide(512, keep=False, passLimitJobs=1)[0],
                        'reserved, but 1512 MB given back by the running jobs cannot cover 7000 MB short')
        short[0] = 1500
        with q:
            q.look(big)
        ok, why, _ = self.decide(512, keep=False, passLimitJobs=1)
        self.assertFalse(ok, 'their end covers what it is short: nothing passes it')
        self.assertIn('big (3072 MB) was passed 1 time (passLimitJobs 1); nothing passes it', why)
        status = hq.status(q)['jobs'][1]
        self.assertEqual((status['passed'], status['reserved']), (1, 'was passed 1 time (passLimitJobs 1)'))

    def installed_kits(self):
        """#2886: an install's folders in the test's folder: versions/old, a copy of this kit by heavy-install's own
        copy, its bin/heavy loaded as a module, and kit(name, free) for versions/<name>, whose `heavy facts` answers
        free (or busy, exit 75) and notes each call. Returns (base, old module, kit, calls)."""
        base = os.path.join(self.host.dir, 'libexec')
        versions = os.path.join(base, 'versions')
        os.makedirs(versions)
        load_module('heavy_install_kits', INSTALLER).copy_tool(KIT, 'old', versions=versions)
        old = load_module('heavy_old_kit', os.path.join(versions, 'old', 'bin', 'heavy'))
        calls = os.path.join(self.host.dir, 'calls')
        body = ('import datetime, json, sys; at = datetime.datetime.now(datetime.timezone.utc).isoformat(); '
                'free = sys.argv[1] == "free"; print(json.dumps({"v": 1, "free": free, "at": at, "notes": [], '
                '"reason": "test", "level": "ok"})); sys.exit(0 if free else 75)')

        def kit(name, free):
            os.makedirs(os.path.join(versions, name, 'bin'))
            path = os.path.join(versions, name, 'bin', 'heavy')
            with open(path, 'w') as f:
                f.write(f'#!/bin/sh\necho {name} >> {shlex.quote(calls)}\nexec "{sys.executable}" -I -c '
                        f'{shlex.quote(body)} {"free" if free else "busy"}\n')
            os.chmod(path, 0o755)

        return base, old, kit, calls

    def test_a_waiter_asks_the_kit_installed_now_and_keeps_its_place(self):
        """#2886: a waiter keeps the code of the kit it started with while each look reads the machine file again, so
        a key a newer kit added (heavy.capacity.mode) made an older waiter's check fail at every look, for good. Its
        check now asks the kit installed at that look: through two replacements both waiters keep their tickets and
        their order, and none asks the kit it started with."""
        hq = self.hq()
        base, old, kit, calls = self.installed_kits()
        current = os.path.join(base, 'current')
        kit('new', False)                               # installed while they wait: the machine is busy
        kit('newer', True)
        kit('newest', True)
        os.symlink('versions/new', current)
        hold = os.path.join(self.host.dir, 'facts')
        os.mkdir(hold, 0o700)
        env = {k: v for k, v in os.environ.items() if k != 'HEAVY_CHECK_HEAVY'}
        env.update(HEAVY_TESTING='1', HOME=self.host.dir, HEAVY_FACTS_CACHE=os.path.join(hold, 'facts.json'),
                   HEAVY_HOLD_NOW_MS=str(DAY * 1000))
        own = os.path.join(base, 'versions', 'old', 'bin', 'heavy')

        def switch(name):
            os.environ['HEAVY_HOLD_NOW_MS'] = str(int(os.environ['HEAVY_HOLD_NOW_MS']) + 60_000)  # past the NOT OK
            os.symlink(f'versions/{name}', current + '.new')
            os.replace(current + '.new', current)       # as heavy-install switches it: one rename

        def asked():
            with open(calls) as f:
                return f.read().split()

        with mock.patch.dict(os.environ, env, clear=True):
            q = hq.Queue(self.host.box, self.cfg, now=self.clock.now, sleep=self.clock.sleep,
                         monotonic=self.clock.monotonic, out=self.lines.append, capacity=old.capacity_check())
            a, b = self.other('a', 3072), self.other('b', 3072)     # one fits the 4608 MB budget at a time
            for t in (a, b):
                with q:
                    ok, why, fig = q.look(t)
                self.assertFalse(ok)
                self.assertIn('not now (test)', why)
            self.assertEqual(asked(), ['new', 'new'])
            switch('newer')
            with q:
                ok, why, fig = q.look(a)
            self.assertTrue(ok, why)
            self.assertEqual((fig['position'], asked()[-1]), (1, 'newer'))
            a.data['state'] = 'admitted'
            q.write(a)
            with q:
                ok, why, fig = q.look(b)
            self.assertFalse(ok, 'a runs: no room for b yet')
            self.assertEqual(fig['position'], 1)
            switch('newest')
            hq.close(a)                                 # a ended
            with q:
                ok, why, fig = q.look(b)
            self.assertTrue(ok, why)
            self.assertEqual(asked()[-1], 'newest')
            self.assertEqual([t.name for t in self.live()], [b.name], 'b keeps the ticket it started with')
            # current gone, or naming no kit: the waiter's own kit is the one there is
            hf = old.facts_module()
            self.assertNotEqual(hf.installed_heavy(), os.path.realpath(own))
            os.makedirs(os.path.join(base, 'versions', 'empty'))
            switch('empty')
            self.assertEqual(hf.installed_heavy(), os.path.realpath(own))
            os.unlink(current)
            self.assertEqual(hf.installed_heavy(), os.path.realpath(own))

    def test_a_waiter_whose_check_gives_an_error_never_starts_and_holds_nobody(self):
        """#2886: an older kit's waiter whose check refused a newer machine-file key said "not now" at every look and,
        past the pass limit, held every job behind it for half an hour. An error is no answer: it never starts on one
        (a broken safety setting still refuses), and nobody waits for it. A real "no" still holds the queue (#2742)."""
        hq = self.hq()
        error = (False, "heavy facts: exit 1 (MachineFileError: heavy.capacity: unknown key 'mode')", None, None,
                 None, False, {}, 'error')
        answer = [error]
        self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        self.host.set_scope('heavy-run.scope', 1000)
        self.host.set_slice(used_mb=1000)
        q = hq.Queue(self.host.box, self.cfg, now=self.clock.now, sleep=self.clock.sleep,
                     monotonic=self.clock.monotonic, out=self.lines.append,
                     capacity=lambda kind, mb, step=None: answer[0])
        old = self.other('old', 3072, since=self.clock.now() - 601)    # past passLimitSeconds (600), and it fits
        with q:
            ok, why, fig = q.look(old)
        self.assertFalse(ok, 'an error is never a yes')
        self.assertIsNone(fig['reserved'])
        self.assertIn("unknown key 'mode'", self.live()[1].data['checkError'])
        self.assertTrue(self.decide(512, keep=False)[0], 'a job that fits does not wait for it')
        answer[0] = (False, 'busy', 'ok', None)
        with q:
            q.look(old)
        self.assertIsNone(self.live()[1].data['checkError'])
        ok, why, _ = self.decide(512, keep=False)
        self.assertFalse(ok)
        self.assertIn('old (3072 MB) has waited past the pass limit; nothing passes it', why)

        def broken(kind, mb, step=None):
            raise OSError('no such kit')
        q.capacity = broken
        with q:
            self.assertFalse(q.look(old)[0])
        self.assertEqual(self.live()[1].data['checkError'], 'OSError: no such kit')
        self.assertTrue(self.decide(512, keep=False)[0])

    def test_heavy_queue_and_the_self_check_name_older_kits_and_check_errors(self):
        """#2886: the self-check and `heavy facts` were clean while the queue stood still: only the waiters' own output
        showed the error. `heavy queue` and the self-check name each waiter of another kit (a ticket of a kit before
        #2886 names none) and each whose check gives an error, which never starts while it does."""
        hq = self.hq()
        self.other('mine', 1000)
        for name, data in (('before', {'kit': None}), ('other', {'kit': '/x/versions/0a1b2c3d',
                                                                  'checkError': 'heavy facts: exit 1 (broken)'})):
            t = self.other(name, 1000)
            t.data.update(data)
            if t.data['kit'] is None:
                del t.data['kit']
            self.q.write(t)
        rows = {r['kind']: r for r in hq.status(self.q)['jobs']}
        self.assertEqual({k: (r['olderKit'], r['checkError']) for k, r in rows.items()},
                         {'mine': (None, None), 'before': ('an older kit', None),
                          'other': ('kit 0a1b2c3d', 'heavy facts: exit 1 (broken)')})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hq.queue_main(self.q, [])
        self.assertIn('    runs kit 0a1b2c3d, not the one installed now', out.getvalue())
        self.assertIn('    its capacity check gives an error, not an answer: heavy facts: exit 1 (broken)',
                      out.getvalue())
        lines, problems = hq.waiter_notes(self.host.queue_root)
        self.assertEqual(lines, ['heavy.slice: waiting before (1000 MB, pid %d) runs an older kit, not the one '
                                 'installed now' % os.getpid(),
                                 'heavy.slice: waiting other (1000 MB, pid %d) runs kit 0a1b2c3d, not the one '
                                 'installed now' % os.getpid()])
        self.assertEqual(problems, ['heavy.slice: waiting other (1000 MB, pid %d): its capacity check gives an '
                                    'error, not an answer: heavy facts: exit 1 (broken)' % os.getpid()])

    def test_past_the_pass_limit_no_job_of_another_slice_passes_while_a_job_runs(self):
        """#2624: the pass limit was kept per slice, but every slice's jobs share the machine's memory: jobs of one
        slice passed for ever a job the capacity rule refused in another. Now neither a queued job nor a job without
        --kind of another slice passes it while a queued job runs; with none running it holds nobody."""
        hq = self.hq()
        ci_cg = os.path.dirname(SLICE_CG) + '/ci.slice'
        box = hq.Box('ci.slice', ci_cg, 5120 * MB, cg_root=self.host.cg_root, meminfo=self.host.meminfo,
                     queue_root=self.host.queue_root, state_dir=self.host.state)
        ci = hq.Queue(box, self.cfg, now=self.clock.now, sleep=self.clock.sleep, monotonic=self.clock.monotonic,
                      out=self.lines.append)
        with ci:
            first = ci.create('first', 1000, 'heavy-first-0.scope', 'first')
            self.addCleanup(hq.close, first)
            x = ci.create('test', 1920, 'heavy-x-0.scope', 'x')
            x.data.update(since=self.clock.now() - 601, sinceMono=self.clock.now() - 601, hookNo=True)
            ci.write(x)
        self.addCleanup(hq.close, x)
        self.assertTrue(self.decide(1000, keep=False)[0], 'nothing runs: holding helps nobody')
        running = self.other('running', 1000, 'admitted', scope='heavy-run.scope')
        ok, why, _ = self.decide(1000, keep=False)
        self.assertFalse(ok)
        self.assertIn('test (1920 MB) in ci.slice has waited past the pass limit', why)
        real = self.queue(modeReal=True)
        self.host.set_scope(running.scope, 1000)
        running.data['admittedAt'] = self.clock.now() - 400
        with ci:
            x.data.update(capShortMb=300, shortAt=self.clock.now() - 100)
            ci.write(x)
            first.data.update(state='admitted', admittedAt=self.clock.now() - 400)
            first.data.pop('sinceMono')   # an older ticket in the waiter's own queue still has a sequence
            ci.write(first)
        me = self.other('small', 512)
        self.host.set_scope(first.scope, 1000)
        self.assertIsNotNone(real.held_across(0, me=me), 'a namesake in the wrong slice cannot supply credit')
        self.host._cg(self.host.cg_root + ci_cg + '/' + first.scope, 100)
        self.assertIsNone(real.held_across(0, me=me))
        hq.close(first)
        for seq in (1, 21):
            running.seq = seq
            for arrival in (None, x.sinceMono, x.sinceMono + 100, x.sinceMono - 100):
                with self.subTest(seq=seq, arrival=arrival):
                    running.data['sinceMono'] = arrival
                    held = real.held_across(0, [running], me=me)
                    self.assertEqual(held is None, arrival is not None and arrival < x.sinceMono)
        self.host.set_scope(running.scope, 100)
        self.assertIsNotNone(real.held_across(0, [running], me=me), 'the sibling never charged the unused 900 MB')
        self.host._cg(self.host.cg_root + '/docker/pass', 712)
        hq.note_containers(self.host.box, running.scope, ['/docker/pass'])
        self.assertIsNone(real.held_across(0, [running], me=me), 'the measured container also ends')
        self.hq().close(me)
        with self.assertRaises(hq.GaveUp) as e:     # a job without --kind: the capacity rule is not even asked
            hq.capacity_wait(lambda: self.fail('asked'), 3, 2, out=self.lines.append, monotonic=self.clock.monotonic,
                             sleep=self.clock.sleep, lock=self.q)
        self.assertIn('in ci.slice has waited past the pass limit', str(e.exception))
        self.assertTrue(self.decide(1000, origin='first', keep=False)[0])
        x.data['hookNo'] = False                   # its own slice's room holds it: no other slice's job does
        with ci:
            ci.write(x)
        self.assertTrue(self.decide(1000, keep=False)[0])
        older = self.other('build', 1000, origin='ci')
        self.clock.sleep(1)
        with ci:
            x.data.update(origin='first', since=self.clock.now(), sinceMono=self.clock.now(), hookNo=True)
            ci.write(x)
        with self.q:
            self.assertFalse(self.q.look(older)[0], 'a new --first holds even older CI in another slice')
        self.clock.sleep(1)
        self.assertFalse(self.decide(1000, origin='first', keep=False)[0], 'two --first jobs go by arrival')
        with ci:                                    # #3132: --next in another slice, reserved from its first look
            x.data.update(origin='ci', next=True, sinceMono=self.clock.now())
            ci.write(x)
        with self.q:
            self.assertFalse(self.q.look(older)[0], 'a new --next holds even older CI in another slice')
        self.clock.sleep(1)
        self.assertFalse(self.decide(1000, origin='next', keep=False)[0], 'two --next jobs go by arrival')
        self.assertTrue(self.decide(1000, origin='first', keep=False)[0], 'a later --first job is not held')

    def test_a_real_admit_command_whose_leftover_holds_its_output_is_not_now(self):
        hq = self.hq()
        pid_file = os.path.join(self.host.dir, 'leftover.pid')
        start = time.monotonic()
        code, line = hq.run_hook(['/bin/sh', '-c', f'sleep 60 & echo $! > {pid_file}; echo OK; exit 0'], 20)
        self.assertLess(time.monotonic() - start, 5)    # not the 20 s timeout
        self.assertIsNone(code)
        self.assertIn('exit 0, but a process it started still holds its output open', line)
        with open(pid_file) as f:
            pid = int(f.read())
        end = time.monotonic() + 5
        while os.path.exists(f'/proc/{pid}') and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(os.path.exists(f'/proc/{pid}'), 'the leftover of the admit command was not killed')
        # a leftover that lets go of the output does not change the answer
        self.assertEqual(hq.run_hook(['/bin/sh', '-c', 'sleep 1 >/dev/null 2>&1 & echo fine; exit 0'], 5), (0, 'fine'))

    def test_a_missing_admit_command_stops_the_job_that_needs_it_not_the_queue(self):
        hq = self.hq()
        missing = os.path.join(self.host.dir, 'gone')
        q = self.queue(admitCommand=[missing, '{mb}'])
        with self.assertRaises(hq.Refused) as cm:
            q.enter('gradle', 2048, 's.scope', 'x', 60)
        self.assertIn(f'{missing} is not a program this user can run', str(cm.exception))
        self.assertEqual(self.host.files(), [])     # its ticket is gone
        self.assertEqual(hq.status(q)['settings']['admitCommand'], [missing, '{mb}'])    # heavy queue still works
        self.host.set_slice(used_mb=4500)
        with self.assertRaises(hq.GaveUp):          # a job the queue's own rule holds still just waits
            q.enter('gradle', 2048, 's.scope', 'x', 5)

    def hold_lock(self):
        """The queue lock, taken through another open file (to the queue: another process holds it)."""
        with self.q:
            pass
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        return fd

    def test_status_and_unknown_commands_answer_while_the_queue_lock_is_taken(self):
        self.hold_lock()
        heavy = load_module('heavy_bin', HEAVY)
        heavy.load_config = lambda: heavy.DEFAULTS
        heavy.tool = lambda name: '/bin/false'
        heavy.check_slice = lambda *a: SLICE_CG
        heavy.in_heavy_scope = lambda *a: False
        hq = heavy.queue_module()
        hq.settings = lambda: self.cfg
        heavy.queue_module = lambda: hq
        heavy.checker = lambda *a: lambda *args: (False, 'busy')
        heavy.queue_for = lambda *a, **kw: self.q
        self.q.monotonic = time.monotonic
        self.q.pause = lambda seconds: self.fail('waited for the queue lock')
        os.symlink(sys.executable, os.path.join(self.host.dir, 'status'))
        with mock.patch.dict(os.environ, {'PATH': self.host.dir}):
            for args in (['status'], ['--status'], ['qeue', '--json'], ['--kind', 'test', '--typo']):
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertNotEqual(heavy.main(args), 0)
                    self.assertIn('heavy queue', err.getvalue())

    def test_a_finished_job_deletes_its_ticket_while_the_lock_is_taken(self):
        t = self.q.enter('gradle', 2048, 's.scope', 'x', 60)
        self.hold_lock()                            # a slow admit command, or a stuck process
        start = self.clock.now()
        self.hq().release(self.q, t)
        self.assertEqual(self.host.files(), [])
        self.assertIsNone(t.fd)
        self.assertEqual(self.clock.now(), start)   # and it did not wait for the lock

    def test_peaks_and_verbs_wait_longer_than_one_admit_command(self):
        hq = self.hq()
        fd = self.hold_lock()
        give_back = self.clock.now() + hq.LOCK_TIMEOUT + 10     # an admit command that took 40 s of its 50 s
        self.clock.hooks.append(lambda c: c.t >= give_back and fcntl.flock(fd, fcntl.LOCK_UN))
        q = self.queue(admitCommand=['/bin/true'], admitTimeoutSeconds=50)
        self.assertEqual(q.lock_wait(), hq.LOCK_TIMEOUT + 50 + hq.LEVEL_SECONDS)   # and one level ask (low swap)
        self.assertEqual(self.q.lock_wait(), hq.LOCK_TIMEOUT + hq.LEVEL_SECONDS)   # no admit command: the plain wait
        hq.record_peak(q, 'gradle', 1000)
        self.assertEqual(hq.read_peaks(self.host.state)[0], {'gradle': [1000]})
        self.assertEqual(hq.status(q)['queue'], {'running': 0, 'waiting': 0})
        # peaks.json is one file per user, the queue lock one per slice: a writer of another slice holds its lock
        fd = os.open(os.path.join(self.host.state, 'peaks.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        give_back = self.clock.now() + 10
        self.clock.hooks.append(lambda c: c.t >= give_back and fcntl.flock(fd, fcntl.LOCK_UN))
        hq.record_peak(q, 'gradle', 1100)
        self.assertGreaterEqual(self.clock.now(), give_back, 'waited for the other slice\'s writer')
        self.assertEqual(hq.read_peaks(self.host.state)[0], {'gradle': [1000, 1100]})

    def test_a_stop_signal_saves_the_peak_with_a_short_try_only(self):
        hq = self.hq()
        t = self.other('gradle', 2048, 'admitted', scope='heavy-g.scope')
        self.hold_lock()
        self.host.set_scope('heavy-g.scope', 1400)
        s = hq.Sampler(self.queue(admitCommand=['/bin/true']), t)
        s.sample()
        start = self.clock.now()
        s.record_soon()
        self.assertLessEqual(self.clock.now() - start, hq.STOP_LOCK_WAIT + 0.5)
        self.assertIn('could not record the peak of gradle', self.lines[-1])

    def test_a_stop_just_after_the_admission_stays_pending_for_heavy(self):
        hq = self.hq()
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, before)
        t = self.q.enter('gradle', 2048, 's.scope', 'x', 60, keep_blocked=True)
        self.addCleanup(hq.release, self.q, t)
        self.assertIn(signal.SIGINT, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        os.kill(os.getpid(), signal.SIGINT)         # Ctrl-C right after the admission: no KeyboardInterrupt here
        with self.assertRaises(hq.Stopped) as cm:
            hq.stopped_already()                    # heavy takes it before it starts the command
        self.assertEqual(cm.exception.sig, signal.SIGINT)
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
        t2 = self.q.enter('gradle', 100, 's2.scope', 'x', 60)   # without keep_blocked the mask comes back
        hq.release(self.q, t2)
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, []), before)

    def test_gives_up_after_the_wait_and_leaves_no_ticket(self):
        self.host.set_slice(used_mb=4500)
        with self.assertRaises(self.hq().GaveUp) as cm:
            self.q.enter('gradle', 2048, 's.scope', 'x', 30)
        self.assertIn('needs 2048 MB', str(cm.exception))
        self.assertEqual(self.host.log()[-1]['outcome'], 'gave-up')
        self.assertGreaterEqual(self.host.log()[-1]['waitedS'], 30)
        self.assertEqual(self.host.files(), [])

    def test_a_signal_while_waiting_stops_cleanly(self):
        self.host.set_slice(used_mb=4500)
        self.clock.hooks.append(lambda c: os.kill(os.getpid(), signal.SIGTERM))
        old = signal.signal(signal.SIGTERM, signal.SIG_DFL)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        with self.assertRaises(self.hq().Stopped) as cm:
            self.q.enter('gradle', 2048, 's.scope', 'x', 600)
        self.assertEqual(cm.exception.sig, signal.SIGTERM)
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)      # put back
        self.assertEqual(self.host.log()[-1]['outcome'], 'stopped')
        self.assertEqual(self.host.files(), [])

    def test_a_signal_while_the_lock_is_held_is_taken_after_it_is_given_back(self):
        hq = self.hq()
        seen = []

        def handler(sig, frame):                    # a stop must never arrive as an exception inside the lock
            seen.append(sig)
            raise RuntimeError('a signal handler ran while heavy held the queue lock')
        old = signal.signal(signal.SIGTERM, handler)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        decide = self.q.decide

        def decide_then_signal(*a):
            os.kill(os.getpid(), signal.SIGTERM)
            return decide(*a)
        self.q.decide = decide_then_signal
        with self.assertRaises(hq.Stopped) as cm:
            self.q.enter('gradle', 2048, 's.scope', 'x', 600)
        self.assertEqual(cm.exception.sig, signal.SIGTERM)
        self.assertEqual(seen, [])
        self.assertEqual(self.host.log()[-1]['outcome'], 'stopped')     # a stop that came while deciding wins
        self.assertEqual(self.host.files(), [])
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, []), set())
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)                  # the lock is free

    def test_a_lock_held_by_a_stuck_process_ends_the_wait_on_time(self):
        hq = self.hq()
        with self.q:
            pass                                    # makes the folder and the lock file
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)              # another open file: to the queue, another process
        start = self.clock.t
        with self.assertRaises(hq.GaveUp) as cm:
            self.q.enter('gradle', 2048, 's.scope', 'x', 30)
        self.assertIn('queue lock', str(cm.exception))
        self.assertLessEqual(self.clock.t - start, 31)
        self.assertEqual(self.host.files(), [])

    def test_a_lock_taken_at_the_end_of_the_wait_does_not_hide_the_last_refusal(self):
        # #3132: a job refused for an hour gave up as "the queue lock stayed taken", the reason of its last try only
        hq = self.hq()
        self.host.set_slice(used_mb=4500)
        taken = []

        def take_the_lock(clock):
            if clock.t >= start + 20 and not taken:
                taken.append(os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR))
                self.addCleanup(os.close, taken[0])
                fcntl.flock(taken[0], fcntl.LOCK_EX)
        self.clock.hooks.append(take_the_lock)
        for stall in (None, 25):
            start = self.clock.t
            with self.subTest(stall=stall), self.assertRaises(hq.GaveUp) as cm:
                self.q.enter('gradle', 2048, 's.scope', 'x', 30 if stall is None else 600, stall_s=stall)
            self.assertRegex(str(cm.exception), r'^gave up after waiting .*: gradle needs 2048 MB, room 108 MB .*'
                                                r'\(on its last look; since then the queue lock .* stayed taken\)$')
            self.assertEqual(self.host.log()[-1]['lastRefusal'], 'lock')
            self.assertIn('memory', self.host.log()[-1]['refused'])
            fcntl.flock(taken.pop(), fcntl.LOCK_UN)
        start = self.clock.t
        with self.assertRaises(hq.GaveUp) as cm:    # and a job without --kind
            hq.capacity_wait(lambda: (False, 'budget full'), 30, 2, out=self.lines.append,
                             monotonic=self.clock.monotonic, sleep=self.clock.sleep, lock=self.q)
        self.assertRegex(str(cm.exception), r'for capacity: budget full \(on its last look; .*queue lock')

    # ---------- the state question ----------

    def test_first_and_next_give_up_and_kill_release_the_place_on_each_run(self):
        self.other('running', 2000, 'admitted')
        for origin in ('first', 'next'):
            with self.subTest(origin=origin):
                with self.assertRaises(self.hq().GaveUp):
                    self.q.enter('wake', 4000, 'heavy-wake-0.scope', 'x', 2, origin=origin)
                self.assertEqual(self.host.log()[-1]['origin'], origin)
                self.assertTrue(self.decide(512, keep=False)[0])
                p = self.caller('wake', 4000, origin=origin)
                self.wait_for(lambda: len(self.live()) == 2)
                self.assertFalse(self.decide(512, keep=False)[0])
                p.kill()
                p.wait(timeout=60)
                self.assertTrue(self.decide(512, keep=False)[0])

    def test_a_waiter_killed_with_9_frees_its_place(self):
        self.host.set_slice(used_mb=4500)
        p = self.caller('dies', 1000, wait=60)
        self.wait_for(lambda: len(self.live()) == 1)
        p.kill()
        p.wait(timeout=60)
        self.assertEqual(self.live(), [])
        self.assertEqual(self.host.files(), [])

    def test_a_look_waits_in_real_time_for_a_process_holding_the_lock(self):
        """Fork #551: a real process holding the queue lock for a moment (a caller deciding) must not make the
        test's own look give up. The holder takes the lock, then lets go 0.3 s later."""
        p = self.lock_holder()
        threading.Timer(0.3, p.stdin.close).start()
        start = time.monotonic()
        self.assertEqual(self.live(), [])
        self.assertGreaterEqual(time.monotonic() - start, 0.2)  # it really waited for the holder
        p.wait(timeout=60)

    def test_a_lock_holder_killed_with_9_frees_the_lock_at_once(self):
        """The state question for the lock itself: a process stopped half-way, killed while it holds the queue lock,
        never keeps it (the kernel drops the flock with the process); the next look and a rerun take it at once."""
        hq = self.hq()
        p = self.lock_holder()
        p.kill()
        p.wait(timeout=60)
        fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free: no wait at all
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(self.live(), [])
        t = self.q.enter('gradle', 1000, 's.scope', 'x', 60)          # a rerun is admitted on its first look
        self.assertEqual(t.state, 'admitted')
        hq.release(self.q, t)
        self.assertEqual(self.host.files(), [])

    def test_a_crashed_job_frees_its_reservation(self):
        p = self.caller('crash', 4000, wait=60)
        self.assertTrue(read_line(p).startswith('admitted'))
        self.assertFalse(self.decide(1000)[0])      # the crashed job's 4000 MB is still held
        p.kill()
        p.wait(timeout=60)
        self.assertTrue(self.decide(1000)[0])       # gone with its process; nothing to clean by hand
        self.assertNotIn('crash', [t.kind for t in self.live()])

    def test_a_ticket_whose_holder_closed_it_is_deleted_on_the_next_look(self):
        t = self.other('gone', 1000, 'admitted')
        self.hq().close(t)
        self.assertEqual(self.live(), [])

    def test_a_rerun_starts_clean_and_keeps_order(self):
        for _ in range(3):
            t = self.q.enter('gradle', 1000, 's.scope', 'x', 60)
            self.assertEqual(t.seq, 1)              # the last run's ticket is gone
            self.hq().release(self.q, t)
        a = self.other('a', 100)
        b = self.other('b', 100)
        self.assertLess(a.seq, b.seq)

    def test_after_a_reboot_the_folders_are_made_again(self):
        shutil.rmtree(os.path.join(self.host.dir, 'run', 'heavy-queue'), ignore_errors=True)
        shutil.rmtree(self.host.state, ignore_errors=True)
        t = self.q.enter('gradle', 1000, 's.scope', 'x', 60)
        self.assertEqual(oct(os.stat(self.host.box.queue_dir).st_mode & 0o777), '0o700')
        self.assertEqual(len(self.host.log()), 1)
        self.hq().release(self.q, t)

    def test_no_runtime_folder_is_refused(self):
        shutil.rmtree(os.path.join(self.host.dir, 'run'))
        with self.assertRaises(self.hq().Refused):
            self.q.enter('gradle', 1000, 's.scope', 'x', 60)

    def test_a_queue_folder_others_can_change_is_refused(self):
        self.live()
        os.chmod(self.host.box.queue_dir, 0o777)
        with self.assertRaises(self.hq().Refused):
            self.live()

    def test_a_garbled_or_old_live_ticket_counts_as_admitted_at_3072(self):
        for raw in (b'{"v": 0, "kind": "old", "mb": 10}', b'\x00garbage', b''):
            with self.subTest(raw=raw):
                t = self.other('x', 10)
                os.ftruncate(t.fd, 0)
                os.pwrite(t.fd, raw, 0)
                live = self.live()
                self.assertEqual([(x.state, x.mb) for x in live], [('admitted', 3072)])
                self.assertIn('cannot be read', live[0].note)
                self.hq().close(t)
                self.assertEqual(self.live(), [])  # and deleted once nobody holds it

    def test_other_files_and_links_in_the_folder_are_ignored_or_removed(self):
        self.live()
        d = self.host.box.queue_dir
        with open(os.path.join(d, 'notes.txt'), 'w') as f:
            f.write('x')
        os.symlink('/etc/passwd', os.path.join(d, 't-7-1.json'))
        self.assertEqual(self.live(), [])
        self.assertEqual(self.host.files(), ['notes.txt'])

    def test_two_callers_at_the_same_instant(self):
        self.host.set_slice(used_mb=1000)           # room 3608: one 3000 MB job at a time
        start = time.time() + 0.5
        p1 = self.caller('one', 3000, start=start)
        p2 = self.caller('two', 3000, start=start)
        first = self.first_line(p1, p2)
        self.assertIsNotNone(first)
        winner, loser = first
        self.assertTrue(read_line(winner).startswith('admitted'))
        seqs = sorted(t.seq for t in self.live())
        self.assertEqual(seqs, [1, 2])              # one lock: two different places, never the same one
        self.assertEqual(sorted(t.state for t in self.live()), ['admitted', 'waiting'])
        winner.stdin.close()
        winner.wait(timeout=60)
        self.assertTrue(read_line(loser).startswith('admitted'))
        loser.stdin.close()
        loser.wait(timeout=60)
        self.assertEqual(self.live(), [])

    # helpers for real processes

    def caller(self, kind, mb, wait=60, start=0, origin=None):
        args = {'module': QUEUE, 'slice_cg': SLICE_CG, 'budget': 5120, 'cg_root': self.host.cg_root,
                'meminfo': self.host.meminfo, 'queue_root': self.host.queue_root, 'state': self.host.state,
                'kind': kind, 'mb': mb, 'scope': f'heavy-{kind}-0.scope', 'wait': wait, 'start': start,
                'origin': origin}
        p = subprocess.Popen([sys.executable, '-I', '-B', '-c', CALLER, json.dumps(args)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, p)
        return p

    def lock_holder(self):
        """A real process holding the queue lock until its stdin closes; returns once it holds it."""
        with self.q:
            pass                                    # makes the folder and the lock file
        p = subprocess.Popen([sys.executable, '-I', '-B', '-c', HOLDER, os.path.join(self.host.box.queue_dir, 'lock')],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, p)
        self.assertEqual(read_line(p), 'held\n')
        return p

    @staticmethod
    def stop(p):
        if p.poll() is None:
            p.kill()
        p.wait(timeout=60)
        for f in (p.stdin, p.stdout):
            if f:
                f.close()

    @staticmethod
    def wait_for(cond, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return
            time.sleep(0.02)
        raise AssertionError('timed out')

    def first_line(self, p1, p2):
        """(the caller that was admitted, the other one) once one ticket is admitted."""
        self.wait_for(lambda: any(t.state == 'admitted' for t in self.live()) and len(self.live()) == 2)
        admitted = [t for t in self.live() if t.state == 'admitted'][0]
        return (p1, p2) if admitted.kind == 'one' else (p2, p1)

    # ---------- wait log and summary ----------

    def test_minutes_waited_per_day(self):
        os.makedirs(self.host.state)
        rows = [('2025-11-17T10:00:00Z', 'gradle', 120, 'admitted'), ('2025-11-18T01:00:00Z', 'gradle', 300, 'admitted'),
                ('2025-11-18T02:00:00Z', 'typecheck', 600, 'gave-up'), ('2025-11-01T00:00:00Z', 'gradle', 9999, 'admitted')]
        with open(os.path.join(self.host.state, 'waits.log'), 'w') as f:
            for at, kind, w, out in rows:
                f.write(json.dumps({'at': at, 'kind': kind, 'mb': 1, 'waitedS': w, 'outcome': out}) + '\n')
            f.write('{"half a line\n')
        days = self.hq().waits(self.host.state, 7, DAY + 3600)
        self.assertEqual([d['day'] for d in days], ['2025-11-18', '2025-11-17'])
        self.assertEqual(days[0]['waitedMinutes'], 15.0)
        self.assertEqual(days[0]['longestMinutes'], 10.0)
        self.assertEqual(days[0]['gaveUp'], 1)
        self.assertEqual(days[0]['kinds']['gradle'], {'jobs': 1, 'waitedMinutes': 5.0})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.hq().waits_main(self.host.state, ['--days', '1'], now=DAY + 3600), 0)
        self.assertIn('2025-11-18', out.getvalue())
        self.assertNotIn('2025-11-17', out.getvalue())

    def test_growth_report_counts_only_real_starts_and_observed_pressure(self):
        hq = self.hq()
        answers = iter([(False, 'busy', 'ok', 1, False), (True, 'fits', 'ok', None, True)])
        self.q.capacity = lambda *args: next(answers)
        t = self.q.enter('test', 1024, 'heavy-test-1.scope', 'test', 60)
        hq.release(self.q, t)
        self.assertIs(self.host.log()[0]['trialOnly'], True)
        now = int(self.clock.now())
        self.q.log('test', 768, 60, 'admitted')  # old kit, no comparison
        with open(os.path.join(self.host.state, 'agent-growth.jsonl'), 'w') as f:
            for age, level in ((150, 'ok'), (120, 'elevated'), (104, 'severe'), (16, 'severe'), (0, 'ok')):
                f.write(json.dumps({'atS': now - age, 'level': level, 'waiting': 2}) + '\n')
            f.write('{"atS":')
        journal = subprocess.CompletedProcess([], 0, stdout=b'sending SIGTERM to process 7\nprocess exited after 1s\n')
        with mock.patch.object(hq.subprocess, 'run', return_value=journal):
            report = hq.growth_report(self.host.state, 2, now)
        self.assertEqual((report['starts'], report['comparedStarts'], report['trialOnlyStarts']), (2, 1, 1))
        self.assertEqual((report['waitMedianS'], report['waitP95S'], report['waitMaxS']),
                         ((60 + self.cfg['pollSeconds']) / 2, 60, 60))
        self.assertEqual((report['observedS'], report['elevatedS'], report['severeS']), (62, 16, 16))
        self.assertEqual((report['peakWaiting'], report['earlyoomKills']), (2, 1))

    def test_the_shadow_report_counts_jobs_and_the_memory_left_beside_all_starts_it_holds(self):
        hq, now = self.hq(), DAY + 7200
        empty = hq.shadow_report(self.host.state, 1, now)                       # no log yet
        self.assertEqual((empty['refused'], empty['wouldStartPercent'], empty['mostHeldMb']), (0, None, 0))
        os.makedirs(self.host.state, exist_ok=True)

        def line(at, job, event, until=0, reserve=False, real=True, mode='shadow'):
            return {'atS': at, 'mode': mode, 'mb': 2700, 'id': job, 'event': event, 'kind': 'test', 'chargeMb': 1000,
                    'reserveAdmit': reserve, 'realAdmit': real, 'untilS': until, 'marginMb': 3000, 'severeMb': 1500}
        rows = [line(DAY - 60, 'z', 'start', DAY + 100),                        # yesterday's, still held at first
                line(DAY, 'a', 'start', DAY + 600), line(DAY, 'c', None, real=False),
                line(DAY + 30, 'b', 'start', DAY + 5000), line(DAY + 200, 'b', 'started', reserve=True),
                line(DAY + 640, 'c', None, real=False), line(DAY + 700, 'd', None, reserve=True, real=False),
                line(DAY + 3600, 'e', 'start', DAY + 3600, mode='real'), line(now - 60, 'f', 'start', now + 60)]
        with open(os.path.join(self.host.state, 'capacity-shadow.jsonl'), 'w') as f:
            f.writelines(json.dumps(r) + '\n' for r in rows)
            f.write('{"atS":')
        with open(os.path.join(self.host.state, 'agent-growth.jsonl'), 'w') as f:
            for at, mb in ((DAY - 15, 10), (DAY + 50, 5000), (DAY + 150, 4400), (DAY + 300, 4000), (DAY + 800, 3500),
                           (DAY + 3700, 2900)):
                f.write(json.dumps({'atS': at, 'availableMb': mb}) + '\n')
        report = hq.shadow_report(self.host.state, 1, now)
        # a, b: 5000 less z, a and b; 4400 less a and b; 4000 less a (b runs for real); 3500 (all over)
        self.assertEqual([(e['lowestMb'], e['lessHeldMb'], e['underMargin'], e['underSevere'])
                          for e in report.pop('each')],
                         [(3500, 2000, True, False)] * 2 + [(2900, 2900, True, False), (None, None, None, None)])
        self.assertEqual({k: v for k, v in report.items() if k not in ('from', 'to')}, {
            'amountMb': 2700, 'refused': 5, 'wouldStart': 4, 'wouldStartPercent': 80.0, 'onlyRealRefuses': 1,
            'reallyStartedLater': 1, 'mostHeldMb': 3000, 'lowestMb': 2900, 'lowestLessHeldMb': 2000,
            'underMargin': 3, 'underSevere': 0, 'notKnown': 1})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(hq.waits_main(self.host.state, ['--shadow', '--days', '1'], now=now), 0)
        self.assertIn('test 1000MB lowest after 3500MB less held 2000MB', out.getvalue())
        self.assertIn('wouldStart 4', out.getvalue())

    def test_no_wait_log_yet(self):
        self.assertEqual(self.hq().waits(self.host.state, 7, DAY), [])

    def test_the_wait_log_keeps_old_rows_and_a_report_reads_all_its_pieces(self):
        """A log an older kit left over the piece size: the first row starts the next piece, every old row stays, and
        a held lock costs that rename only, never a row or a wait."""
        hq = self.hq()
        os.makedirs(self.host.state)
        path = os.path.join(self.host.state, 'waits.log')
        old = {'at': '2025-11-18T00:00:00Z', 'kind': 'gradle', 'mb': 1, 'waitedS': 60, 'outcome': 'admitted'}
        with open(path, 'w') as f:
            f.write((json.dumps(old) + '\n') * 20)
        p = mock.patch.dict(hq.hist.KEEP, {'waits.log': (60, 1000, 1 << 28)})
        p.start()
        self.addCleanup(p.stop)
        fd = os.open(os.path.join(self.host.state, 'waits.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.q.log('gradle', 1, 0, 'admitted')
        self.assertFalse(os.path.exists(path + '.1'))
        os.close(fd)
        self.q.log('gradle', 1, 0, 'admitted')
        self.q.log('gradle', 1, 0, 'admitted')
        self.assertEqual(len(self.host.log()), 1)
        self.assertEqual(sum(d['jobs'] for d in hq.waits(self.host.state, 7, self.clock.now())), 23)
        self.assertEqual(self.lines, [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hq.waits_main(self.host.state, ['--json'], now=self.clock.now())
        self.assertEqual(json.loads(out.getvalue())['history']['logs']['waits.log']['keepDays'], 60)

    def test_a_wait_row_has_the_calls_id_and_what_refused_it(self):
        hq = self.hq()
        self.q.row = {'id': 'abc', 'attempt': 1}
        answers = iter([(False, 'x: cpu pressure 90%', 'ok', None, None, False, {}, 'cpu')] * 2
                       + [(True, 'fits', 'ok', None, None, False, {}, None)])
        self.q.capacity = lambda *args: next(answers)
        self.host.set_slice(0, full10=50)
        looks, real = [], self.q.look

        def look(*args):
            looks.append(1)
            if len(looks) == 2:
                self.host.set_slice(0)
            return real(*args)
        self.q.look = look
        hq.release(self.q, self.q.enter('test', 1024, 'heavy-test-1.scope', 'test', 60))
        poll = float(self.cfg['pollSeconds'])
        row = self.host.log()[-1]
        self.assertEqual((row['id'], row['attempt'], row['outcome']), ('abc', 1, 'admitted'))
        self.assertEqual(row['refused'], {'pressure': {'looks': 1, 's': poll}, 'cpu': {'looks': 2, 's': 2 * poll}})
        self.assertNotIn('lastRefusal', row)
        self.q.capacity = None
        self.other('big', 5000, 'admitted')
        with self.assertRaises(hq.GaveUp):
            self.q.enter('test', 4000, 'heavy-test-2.scope', 'test', 10)
        row = self.host.log()[-1]
        self.assertEqual((row['outcome'], row['lastRefusal'], list(row['refused'])), ('gave-up', 'memory', ['memory']))
        self.assertAlmostEqual(row['refused']['memory']['s'], row['waitedS'], delta=0.1)

    def test_queue_status_has_the_free_v1_memory_and_queue_fields(self):
        self.other('a', 1000, 'admitted')
        self.other('b', 4000)
        st = self.hq().status(self.q)
        self.assertEqual(st['queue'], {'running': 1, 'waiting': 1})
        self.assertEqual(st['memory']['reservedMb'], 1000)
        self.assertEqual(st['memory']['freeMb'], 4608 - 1000)
        for key in ('budgetMb', 'reservedMb', 'freeMb', 'pressureFull10'):
            self.assertIn(key, st['memory'])
        # #2335: room in the queue's own budget is not admission: the capacity rule must say free too, so its answer
        # for a new job shows beside it (asked outside the queue lock), and a check that is off says so
        asked = []

        def rule():
            asked.append(self.q.lock_fd)
            return 'busy', 'job-default: ceiling', {'kind': 'job-default', 'memory': {'freeMb': 0}}
        st = self.hq().status(self.q, rule)
        self.assertEqual(st['capacity'], {'asked': True, 'free': False, 'kind': 'job-default',
                                          'reason': 'job-default: ceiling', 'freeMb': 0})
        self.assertEqual(asked, [None])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.hq().queue_main(self.q, [], rule), 0)
        self.assertIn('free in its budget 3608', out.getvalue())
        self.assertIn('capacity rule for a new job (job-default): not now: job-default: ceiling', out.getvalue())
        off = self.queue(capacityCheck=False)
        self.assertEqual(self.hq().status(off, rule)['capacity'],
                         {'asked': False, 'free': None, 'kind': None, 'reason': 'heavy.queue.capacityCheck is false',
                          'freeMb': None})
        self.assertEqual(len(asked), 2)

    # ---------- peaks ----------

    def test_the_highest_recent_peak_is_learned_from_the_first_run(self):
        hq = self.hq()
        self.assertEqual(hq.reservation('gradle', 2048, self.host.state)[0], 2048)
        hq.record_peak(self.q, 'gradle', 2300)
        mb, how = hq.reservation('gradle', 2048, self.host.state)
        self.assertEqual(mb, 2688)                  # 2300 x 1.15 = 2645, rounded up to 128 MB
        self.assertIn('learned', how)

    def test_one_outlier_leaves_the_booking_after_five_runs_and_a_repeated_size_stays(self):
        """#2850: one 7592 MB run kept a check that uses about 1 GB at 8 GB for 20 runs. Queue.reservation uses the
        machine's heavy.queue.booking; highest is the old rule."""
        old = self.queue(booking='highest')
        def booked(runs, step=None):
            hq.record_peak(self.q, 'seed', 1)                       # makes the folder
            with open(os.path.join(self.host.state, 'peaks.json'), 'w') as f:
                json.dump({'v': 1, 'kinds': {'gradle': runs},
                           'steps': {'gradle': {'s': {'runs': [[mb, 1] for mb in runs], 'at': 1}}}}, f)
            return [q.reservation('gradle', 2048, step=step)[0] for q in (self.q, old)]
        hq = self.hq()
        small, big = [1000] * 20, 3000
        for step, low in ((None, 2048), ('s', 1152)):               # the kind's floor is its start value, a step has none
            for name, runs, want in (
                    ('the newest run counts at once: a need that grows is booked from the next run', small[:19] + [big], 3456),
                    ('it is one of the last 5', small[:15] + [big] + small[:4], 3456),
                    ('5 runs later it is gone', small[:14] + [big] + small[:5], low),
                    ('2 of 20 runs are outliers too', [big, big] + small[:18], low),
                    ('3 of 20 stay booked', [big] * 3 + small[:17], 3456),
                    ('fewer than 10 runs: the highest, as before', [big] + small[:8], 3456),
                    ('10 runs', [big] + small[:9], low)):
                with self.subTest(name, step=step):
                    self.assertEqual(booked(runs, step), [want, 3456])
        self.assertIn('highest of the last 5 runs: 1000 MB', hq.reservation('gradle', 64, self.host.state, step='s')[1])

    def test_learning_never_goes_below_the_start_value(self):
        hq = self.hq()
        for peak in (450, 500, 480):
            hq.record_peak(self.q, 'gradle', peak)
        mb, how = hq.reservation('gradle', 2048, self.host.state)
        self.assertEqual(mb, 2048)
        self.assertIn('start value', how)

    def test_learned_values_stay_at_most_the_rules_max_percent_of_the_start_and_say_so(self):
        hq = self.hq()
        hq.record_peak(self.q, 'huge', 100000)
        self.assertEqual(hq.reservation('huge', 768, self.host.state)[0], 3072)
        rule = load_module('capacity_rule_q', os.path.join(KIT, 'lib', 'capacity_rule.py')).shipped_rule()
        self.assertEqual(hq.learned_max_percent(), rule['learnedBounds']['maxPercent'])
        with mock.patch.object(hq, 'learned_max_percent', return_value=250):
            mb, how = self.q.reservation('huge', 768)
        self.assertEqual(mb, 1920)
        self.assertIn('capped at 250 % of the start value (1920 MB; pass --mb', how)
        with mock.patch.object(hq.kit_load, 'load', side_effect=SyntaxError('half-copied kit')):
            self.assertEqual(hq.learned_max_percent(), 400)

    def test_one_leaky_run_does_not_lock_its_kind_out(self):
        hq = self.hq()
        for peak in [1400] * 19 + [4200]:          # one build leaked up to the slice's memory.high
            hq.record_peak(self.q, 'gradle', peak)
        self.assertEqual(hq.reservation('gradle', 2048, self.host.state)[0], 4864)     # uncapped: > budget 4608
        self.host.set_slice(used_mb=900)            # a plain heavy job (a test server) in the slice
        mb, how = self.q.reservation('gradle', 2048)
        self.assertEqual(mb, 4608 - 1024)           # the budget minus vmReserveMb
        self.assertIn('capped', how)
        t = self.q.enter('gradle', mb, 'g.scope', 'gradlew', 0)
        self.assertEqual(t.state, 'admitted')       # the kind still runs; the slice's limits catch a real overrun
        self.hq().release(self.q, t)

    def test_the_cap_never_goes_below_the_start_value_or_lowers_a_normal_peak(self):
        hq = self.hq()
        hq.record_peak(self.q, 'big', 9000)
        self.assertEqual(self.q.reservation('big', 5000)[0], 5000)    # a start value above the budget stays
        hq.record_peak(self.q, 'gradle', 2300)
        self.assertEqual(self.q.reservation('gradle', 2048)[0], 2688)  # under the cap: the learned value

    def test_a_give_up_of_a_job_as_large_as_the_budget_says_so(self):
        self.host.set_slice(used_mb=900)
        with self.assertRaises(self.hq().GaveUp) as cm:
            self.q.enter('gradle', 4608, 'g.scope', 'gradlew', 0)
        self.assertIn('is not below the whole budget of 4608 MB', str(cm.exception))

    def test_only_the_last_20_runs_count(self):
        hq = self.hq()
        for peak in [9000] * 5 + [2500] * 20:
            hq.record_peak(self.q, 'gradle', peak)
        self.assertEqual(hq.reservation('gradle', 2048, self.host.state)[0], 2944)

    def test_a_broken_peak_file_starts_a_new_history(self):
        hq = self.hq()
        os.makedirs(self.host.state)
        with open(os.path.join(self.host.state, 'peaks.json'), 'w') as f:
            f.write('{broken')
        self.assertEqual(hq.reservation('gradle', 2048, self.host.state, out=self.lines.append)[0], 2048)
        hq.record_peak(self.q, 'gradle', 1000)
        self.assertEqual(hq.read_peaks(self.host.state)[0], {'gradle': [1000]})

    def test_a_peak_file_of_a_newer_version_is_left_alone(self):
        hq = self.hq()
        os.makedirs(self.host.state)
        path = os.path.join(self.host.state, 'peaks.json')
        with open(path, 'w') as f:
            json.dump({'v': 99, 'kinds': {'gradle': [1, 2, 3]}}, f)
        hq.record_peak(self.q, 'gradle', 1000)
        with open(path) as f:
            self.assertEqual(json.load(f)['v'], 99)

    def test_the_sampler_records_the_highest_use_of_the_scope(self):
        hq = self.hq()
        t = self.other('gradle', 2048, 'admitted', scope='heavy-g.scope')
        s = hq.Sampler(self.q, t)
        s.sample()                                  # the scope is not there yet
        for used in (300, 1400, 900):
            self.host.set_scope('heavy-g.scope', used)
            s.sample()
        self.host.drop_scope('heavy-g.scope')
        s.sample()
        s.record()
        self.assertEqual(hq.read_peaks(self.host.state)[0], {'gradle': [1400]})

    def test_temporary_files_of_killed_writers_are_removed(self):
        hq = self.hq()
        os.makedirs(self.host.state)
        p = subprocess.Popen(['true'])
        p.wait(timeout=60)                          # a pid that is gone
        dead = os.path.join(self.host.state, f'peaks.json.{p.pid}.tmp')
        alive = os.path.join(self.host.state, f'waits.log.{os.getppid()}.tmp')
        for path in (dead, alive):
            with open(path, 'w') as f:
                f.write('half')
        hq.record_peak(self.q, 'gradle', 1000)
        self.assertFalse(os.path.exists(dead))
        self.assertTrue(os.path.exists(alive))

    def test_a_run_that_was_never_seen_records_nothing(self):
        hq = self.hq()
        t = self.other('quick', 100, 'admitted')
        hq.Sampler(self.q, t).record()
        self.assertFalse(os.path.exists(os.path.join(self.host.state, 'peaks.json')))

    # ---------- per-step peaks (one light kind, many small steps) ----------

    def step_run(self, kind, step, used_mb, code=0, stopped=False, peak_mb=None, high_water=True):
        """One finished run of `step` under `kind` as heavy records it: its Measurer (around the queue's sampler)
        looks at a scope that uses used_mb and whose memory.peak is peak_mb (high_water=False: a kernel without
        memory.peak), then the command's wait status (code; None: heavy stopped it before it ended) and record(), or
        record_soon() for a run heavy stopped."""
        hq = self.hq()
        with self.q:
            t = self.q.create(kind, 1536, f'heavy-{step}.scope', step, step=step)
        self.addCleanup(hq.close, t)
        scope = f'heavy-{step}.scope'
        s = hm().Measurer(self.host.box, scope, kind, os.path.join(self.host.dir, 'history'), hq.cgroup_used,
                          inner=hq.Sampler(self.q, t), now=self.clock.now, monotonic=self.clock.monotonic)
        self.host.set_scope(scope, used_mb, (peak_mb or used_mb) if high_water else None)
        s.sample()
        s.status = code << 8 if code is not None else None
        s.record_soon() if stopped else s.record()
        self.host.drop_scope(scope)

    def test_a_run_with_containers_peaks_with_them_and_never_lowers_its_step(self):
        """#2698: the step of a job whose memory is in its container learned the scope's few MB and would have
        reserved 128 MB next time. Its peak includes the containers; no high-water mark covers them, so it never
        lowers its step."""
        hq = self.hq()
        container = '/user.slice/user-1.slice/user@1.service/user.slice/docker-' + 'b' * 64 + '.scope'
        self.host._cg(self.host.cg_root + container, 1700)
        hq.note_containers(self.host.box, 'heavy-viewer.scope', [container])
        self.step_run('viewer', 'viewer', 11)
        self.assertEqual(hq.read_peaks(self.host.state)[0], {'viewer': [1711]})
        self.assertEqual(self.q.reservation('viewer', 3072, step='viewer')[0], 3072)

    def test_a_hold_books_what_its_containers_used_in_earlier_starts(self):
        """#3427: 8588 MB booked each time for a start whose servers never used more than 5790. After five good starts
        the most any of them needed decides, x 1.15: a spike between two looks counts, so does a start that failed, one
        that stopped half-way takes nothing away and five of those stop at half of --mb. Another size, label or a
        history of other runs of the kind (an older kit's too) changes nothing."""
        hq, label = self.hq(), 'net=a'
        self.q = self.queue()
        folder = self.host.cg_root + '/docker/a'

        def start(used, code=0, stopped=False, peak=None, mb=8588, label=label):
            t = self.q.enter('server.wake', mb, 'heavy-wake.scope', 'sh', 0, hold=True, containers=label)
            s = hq.HoldSampler(self.q, t, self.q.hold_reservation('server.wake', mb, label)[2])
            self.host.set_scope(t.scope, 3)
            if used:
                self.host._cg(folder, used, cache_mb=100)
                with open(folder + '/memory.peak', 'w') as f:
                    f.write(str(((peak or used) + 100) * MB))
                hq.note_containers(self.host.box, t.scope, ['/docker/a'], hold=True)
            s.sample()
            s.status = code << 8
            s.record_soon() if stopped else s.record()
            hq.forget_containers(self.host.box, t.scope)
            hq.release(self.q, t)

        def books(mb=8588, label=label):
            return self.q.hold_reservation('server.wake', mb, label)[0]
        for _ in range(20):
            hq.record_peak(self.q, 'server.wake', 48, ok=True)      # the holder's own memory, from before --hold
        for used in (5664, 5500, 5100, 5000):
            start(used)
            self.assertEqual(books(), 8588, 'not learned yet')
        start(0)                                                    # no container seen: no start to learn from
        start(900, stopped=True)
        self.assertEqual(books(), 8588)
        start(5200, peak=5790)
        self.assertEqual(books(), 6784)
        start(700)                                                  # it stopped half-way, and its holder exited 0
        self.assertEqual(books(), 6784)
        self.assertEqual([books(mb=9000), books(label='net=b')], [9000, 8588])
        start(8000, code=1)
        self.assertEqual(books(), 8588, 'more than asked, but this budget has no room for it: the size asked for')
        self.assertEqual(hq.hold_reservation(8588, [[8000, 1]] * 5, 12000, 50)[0], 9216, 'more than asked')
        self.assertEqual(hq.read_peaks(self.host.state)[0], {'server.wake': [48] * 20}, 'its jobs learn nothing from it')
        for _ in range(5):
            start(700, label='net=c')
        self.assertEqual(books(label='net=c'), 4294)
        with open(os.path.join(self.host.state, 'peaks.json'), 'w') as f:
            f.write('{"v": 1, "kinds"')
        self.assertEqual(books(), 8588, 'a broken history')

    def test_a_restartable_docker_run_counts_its_container_while_it_runs_and_in_what_it_teaches(self):
        """The same `docker run --rm` with and without --restartable, and restartable without a notes folder: a real
        run of heavy's run_scope with a fake systemd-run and docker. Its 2000 MB container is the job's use (what it
        still owes, what stopping it for --first brings back), and a good run never teaches the client's 30 MB."""
        hq, kind = self.hq(), 'test.measure'
        self.q = self.queue(modeReal=True, restartableKinds=[kind])
        h = load_module('heavy_bin_run', HEAVY)
        tools = os.path.join(self.host.dir, 'tools')
        marks = os.path.join(self.host.dir, 'marks')
        proc = h.PROC = os.path.join(self.host.dir, 'proc')
        for folder in (tools, marks, proc):
            os.mkdir(folder)
        state, release = os.path.join(tools, 'docker.json'), os.path.join(tools, 'release')
        docker, launcher = os.path.join(tools, 'docker'), os.path.join(tools, 'systemd-run')
        fake = f'"{sys.executable}" -I -B "{os.path.join(KIT, "tests", "fake_tools.py")}" "{state}" docker "$@"'
        for path, text in (
            (
                docker,
                f'[ "$1" = run ] || exec {fake}\n{fake} >/dev/null || exit 9\n'
                f'for i in $(seq 600); do [ -e "{release}" ] && exit 0; sleep 0.05; done\nexit 8\n',
            ),
            (launcher, 'while [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n'),
        ):
            with open(path, 'w') as f:
                f.write('#!/bin/sh\n' + text)
            os.chmod(path, 0o755)

        def read():
            with open(state) as f:
                return json.load(f)

        def run(name, restartable, folders):
            unit, seen, looks = f'heavy-{name}.scope', {}, []
            with open(state, 'w') as f:
                json.dump({}, f)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(release)
            with self.q:
                ticket = self.q.create(kind, 3072, unit, 'docker', step=name)
                ticket.data.update(state='admitted', restartable=restartable)
                self.q.write(ticket)
            self.addCleanup(hq.close, ticket)
            self.host.set_scope(unit, 30, 30)
            wait_signal = h.wait_signal

            def wait(wanted, timeout=None):
                looks.append(timeout)
                if len(looks) == 1:  # the container is up before heavy's first look
                    end = time.monotonic() + 30
                    while not (os.path.exists(state) and read().get('containers')) and time.monotonic() < end:
                        time.sleep(0.02)
                    d = read()
                    (c,) = d['containers']
                    c['State']['Pid'] = 4242
                    with open(state, 'w') as f:
                        json.dump(d, f)
                    os.makedirs(os.path.join(proc, '4242'), exist_ok=True)
                    with open(os.path.join(proc, '4242', 'cgroup'), 'w') as f:
                        f.write(f'0::/docker/{c["Id"]}\n')
                    self.host._cg(f'{self.host.cg_root}/docker/{c["Id"]}', 2000)
                    return None
                if len(looks) == 2:  # heavy has looked once
                    seen['containers'] = self.host.box.containers_used(unit) // MB
                    seen['owed'] = self.q.owed([ticket]) // MB
                    ticket.data['restartable'] = True  # only for the plan: would it bring enough back?
                    with self.q:
                        self.q.write(ticket)
                    self.host.set_avail(1024 + 1600)
                    self.request(2048)
                    self.host.set_avail(16000)
                    seen['stopped'] = self.q.requested(ticket)
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(os.path.join(self.host.box.queue_dir, 'stops.json'))
                    ticket.data['restartable'] = restartable
                    open(release, 'w').close()
                return wait_signal(wanted, timeout)

            sampler = hm().Measurer(
                self.host.box,
                unit,
                kind,
                os.path.join(self.host.dir, 'history'),
                hq.cgroup_used,
                inner=hq.Sampler(self.q, ticket),
                containers=lambda: self.host.box.containers_used(unit),
            )
            guard = mock.Mock(own_unit=False, **{'pin_launcher.return_value': False})
            mask, chld = signal.pthread_sigmask(signal.SIG_BLOCK, []), signal.getsignal(signal.SIGCHLD)
            try:
                with (
                    mock.patch.object(h, 'docker_tool', return_value=docker),
                    mock.patch.object(h, 'marks_dirs', return_value=folders),
                    mock.patch.object(h, 'ScopeGuard', return_value=guard),
                    mock.patch.object(h, 'scope_state', return_value=('', [])),
                    mock.patch.object(h, 'wait_signal', side_effect=wait),
                    mock.patch.object(h, 'say'),
                ):
                    code = h.run_scope(
                        [docker, 'run', '--rm', 'image'],
                        {'slice': 'heavy.slice'},
                        dict(os.environb),
                        'fake',
                        launcher,
                        False,
                        unit,
                        5,
                        sampler,
                        watch_box=self.host.box,
                        hq=hq,
                        queued=(self.q, ticket),
                    )
            finally:
                signal.signal(signal.SIGCHLD, chld)
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            hq.release(self.q, ticket)
            self.host.drop_scope(unit)
            self.assertEqual((code, read()['containers']), (0, []), 'the cleanup still asks Docker')
            self.assertEqual(hq.container_cgroups(self.host.box.queue_dir, unit), [], 'the job ended')
            self.assertEqual(os.listdir(marks), [])
            seen['peak'] = hq.read_peaks(self.host.state)[0][kind][-1]
            seen['next'] = self.q.reservation(kind, 3072, step=name)[0]
            return seen

        want = {'containers': 2000, 'owed': 1042, 'stopped': True, 'peak': 2030, 'next': 3072}
        for name, restartable, folders in (('plain', False, (marks,)), ('again', True, (marks,)), ('bare', True, ())):
            with self.subTest(name):
                self.assertEqual(run(name, restartable, folders), want)
        # a heavy without a notes folder that labelled nothing itself: no Docker call at every look
        with open(state, 'w') as f:
            json.dump({}, f)
        h.ContainerWatch(hq, self.host.box, docker, 'heavy-none.scope', ()).look()
        self.assertEqual(read(), {})

    def test_a_light_step_with_a_small_peak_starts_while_the_shared_default_waits(self):
        """The consumer's case: every light CI step shared one kind (start value 1536 MB), so a 25 s step that peaks
        at ~300 MB waited 10 min for 1536 MB of room. A step that ran before uses its own peak; a new step still gets
        the shared value (its first-run default)."""
        hq = self.hq()
        self.step_run('ci-light', 'engine', 300)
        self.host.set_slice(used_mb=4608 - 970)        # room 970 MB, as in the consumer's log
        mb, how = self.q.reservation('ci-light', 1536, step='engine')
        self.assertEqual(mb, 384)                      # 300 x 1.15 = 345, rounded up to 128 MB
        self.assertIn('this step', how)
        t = self.q.enter('ci-light', mb, 'heavy-engine-2.scope', 'engine', 0, step='engine')
        self.assertEqual(t.state, 'admitted')
        hq.release(self.q, t)
        mb, how = self.q.reservation('ci-light', 1536, step='lint')
        self.assertEqual(mb, 1536)                     # never ran: the kind's shared value
        with self.assertRaises(hq.GaveUp) as cm:
            self.q.enter('ci-light', mb, 'heavy-lint.scope', 'lint', 0, step='lint')
        self.assertIn('needs 1536 MB, room 970 MB', str(cm.exception))
        self.assertEqual(self.q.reservation('ci-light', 1536)[0], 1536, 'without a step: the shared value')

    def test_a_step_lowers_its_reservation_only_after_a_run_that_ended_by_itself(self):
        """Stops half-way: a run heavy stopped, or one that failed, may have ended before its real peak; it only ever
        raises the step. The first run that exits 0 lets the step's own peak decide; runs again: the highest counts."""
        res = lambda: self.q.reservation('ci-light', 1536, step='engine')[0]
        self.step_run('ci-light', 'engine', 80, stopped=True)
        self.assertEqual(res(), 1536)
        self.step_run('ci-light', 'engine', 90, code=1)
        self.assertEqual(res(), 1536)
        self.step_run('ci-light', 'engine', 300)
        self.assertEqual(res(), 384)
        self.step_run('ci-light', 'engine', 50, stopped=True)
        self.assertEqual(res(), 384)                   # the highest of the step's runs, failed and stopped ones too
        self.step_run('ci-light', 'engine', 1000, code=None, stopped=True)
        self.assertEqual(res(), 1152)                  # recorded before the scope stop, with no status yet: it raises
        self.step_run('ci-light', 'engine', 2000, code=137)
        self.assertEqual(res(), 2304)                  # a big failed run raises it at once
        # a run that the sampler sees at 300 MB but that spiked to 1400 MB between two looks: memory.peak decides
        self.step_run('ci-light', 'spiky', 300, peak_mb=1400)
        self.assertEqual(self.q.reservation('ci-light', 1536, step='spiky')[0], 1664)
        self.step_run('ci-light', 'unseen', 300, high_water=False)     # no memory.peak: a spike may be missed
        self.assertEqual(self.q.reservation('ci-light', 1536, step='unseen'), self.q.reservation('ci-light', 1536),
                         'it only raises its step: the kind\'s value')
        self.step_run('ci-light', 'big', 100000)
        self.assertEqual(self.q.reservation('ci-light', 1536, step='big')[0], 4608 - 1024,
                         'a step learns at most the budget minus vmReserveMb, as a kind does')

    def test_an_old_or_broken_step_history_falls_back_to_the_shared_value(self):
        hq = self.hq()
        os.makedirs(self.host.state)
        path = os.path.join(self.host.state, 'peaks.json')
        for steps in (None, [], {'ci-light': []}, {'ci-light': {'engine': {'runs': 'x'}}},
                      {'ci-light': {'engine': {'runs': [[0, 1], ['300', 1], [300]]}}}, {'Bad Kind': {}}):
            with self.subTest(steps=steps):
                data = {'v': 1, 'kinds': {'ci-light': [300]}}
                if steps is not None:
                    data['steps'] = steps
                with open(path, 'w') as f:
                    json.dump(data, f)       # an older heavy's file (no steps), or a garbled steps part
                self.assertEqual(self.q.reservation('ci-light', 1536, step='engine')[0], 1536)
                self.assertEqual(hq.read_peaks(self.host.state)[0], {'ci-light': [300]}, 'the kinds still count')
        self.step_run('ci-light', 'engine', 300)    # the next run writes a good history over it
        self.assertEqual(self.q.reservation('ci-light', 1536, step='engine')[0], 384)
        # an older heavy rewrites the file with its kinds only: the steps start over from the shared value
        with open(path, 'w') as f:
            json.dump({'v': 1, 'kinds': hq.read_peaks(self.host.state)[0]}, f)
        self.assertEqual(self.q.reservation('ci-light', 1536, step='engine')[0], 1536)
        os.unlink(path)                             # no file at all
        self.assertEqual(self.q.reservation('ci-light', 1536, step='engine')[0], 1536)

    def test_the_step_history_stays_small(self):
        hq = self.hq()
        for i in range(hq.STEPS_KEEP + 3):
            self.clock.t += 1
            hq.record_peak(self.q, 'ci-light', 100 + i, step=f's{i}', ok=True)
        for _ in range(hq.LEARN_KEEP + 5):
            hq.record_peak(self.q, 'ci-light', 200, step='s5', ok=False)
        steps = hq.read_steps(self.host.state)['ci-light']
        self.assertEqual(len(steps), hq.STEPS_KEEP)
        self.assertNotIn('s0', steps)               # the least recently run steps go first
        self.assertIn('s5', steps)                  # run again just now: kept
        self.assertEqual(len(steps['s5']['runs']), hq.LEARN_KEEP)
        self.assertEqual(self.q.reservation('ci-light', 1536, step='s5')[0], 1536,
                         'its one finished run fell out of the last 20: the shared value again')

    def test_a_job_without_a_step_gets_its_scripts_name_never_its_command_line(self):
        hq = self.hq()
        step = hq.hist.script_step
        folder = tempfile.mkdtemp(prefix='heavy-step-test-')
        self.addCleanup(shutil.rmtree, folder, True)
        top = os.path.join(folder, 'project')
        os.makedirs(os.path.join(top, '.git'))
        script, scratch = os.path.join(top, 'engine.test.js'), os.path.join(folder, 'run.sh')
        for path in (script, scratch):
            with open(path, 'w'):
                pass
        name = 'file:project:engine.test.js'
        for argv in (['/usr/bin/node', script], ['node', '--quick', script, '--token=x', 'secret'],
                     ['timeout', '60', 'node', script], [script, 'all']):
            with self.subTest(argv=argv):
                self.assertEqual(step(argv), name)
        self.assertEqual(hq.check_step(name), name)
        for argv in (['sh', '-c', f'node {script}'], ['bash', '-lc', script], ['docker', 'run', 'image'],
                     ['bash', scratch], ['node', 'gone.js'], ['ünï']):
            with self.subTest(argv=argv):
                self.assertIsNone(step(argv))
        for bad in ('', 'a b', 'x' * 81, '-x', 'a/b'):
            with self.subTest(bad=bad), self.assertRaises(hq.Refused):
                hq.check_step(bad)

    def test_runs_of_one_script_share_a_history_and_an_older_kits_runs_move_to_it(self):
        hq = self.hq()
        step, old = 'file:project:x.py', hq.old_step_key(['python3', 'x.py', '-k', 'one'])

        def steps():
            return {k: [mb for mb, _ in v['runs']] for k, v in hq.read_steps(self.host.state)['ci-light'].items()}
        hq.record_peak(self.q, 'ci-light', 900, step=old, ok=True)                   # an older kit's run
        self.assertEqual(self.q.reservation('ci-light', 1536, step=old)[0], 1152)    # still readable
        hq.record_peak(self.q, 'ci-light', 100, step=step, ok=True, old_step=old)
        self.assertEqual(steps(), {step: [900, 100]})
        hq.record_peak(self.q, 'ci-light', 100, step=step, ok=True)
        self.assertEqual(self.q.reservation('ci-light', 1536, step=step)[0], 1536, 'too few runs to go below')
        hq.record_peak(self.q, 'ci-light', 100, step=step, ok=True, old_step=old)
        self.assertEqual(self.q.reservation('ci-light', 1536, step=step)[0], 1152)

    # ---------- classes: at most N jobs of a class at once (heavy.queue.classes) ----------

    BUILD = {'build': {'kinds': ['gradle', 'npm-build'], 'maxJobs': 2}}

    def decide_kind(self, kind, mb, **cfg):
        q = self.queue(**cfg)
        me = self.other(kind, mb)
        with q:
            answer = q.decide(me, q.tickets(), self.host.box.facts(q.cfg))
        self.hq().close(me)                         # gone before the next look
        return answer

    def test_without_classes_the_queue_is_as_before(self):
        hq = self.hq()
        self.assertEqual(hq.machine_file.fields({}, hq.SETTINGS, 'test')['classes'], {})
        self.assertEqual(hq.settings(self.machine({'version': 1, 'heavy': {'queue': {}}}), os.getuid())['classes'], {})
        for _ in range(3):
            self.other('gradle', 500, 'admitted')
        ok, why, _ = self.decide_kind('gradle', 500)
        self.assertTrue(ok, why)                    # no class: memory alone decides, as before

    def test_a_class_runs_at_most_max_jobs_at_once(self):
        hq = self.hq()
        self.other('gradle', 500, 'admitted')
        second = self.other('npm-build', 500, 'admitted')
        ok, why, _ = self.decide_kind('gradle', 500, classes=self.BUILD)
        self.assertFalse(ok)
        self.assertIn('class build', why)
        self.assertIn('2 of maxJobs 2', why)
        ok, why, _ = self.decide_kind('lint', 500, classes=self.BUILD)
        self.assertTrue(ok, why)                    # a kind outside the class does not count against it
        st = hq.status(self.queue(classes=self.BUILD))['classes']
        self.assertEqual(st['build']['running'], 2)
        self.assertEqual(st['build']['maxJobs'], 2)
        hq.close(second)                            # one build ends: the next one may start
        ok, why, _ = self.decide_kind('gradle', 500, classes=self.BUILD)
        self.assertTrue(ok, why)

    def test_a_class_waiter_ahead_takes_the_last_place(self):
        self.other('gradle', 500, 'admitted')
        self.other('npm-build', 500)                # waiting, ahead, fits: it takes the class's last place
        ok, why, fig = self.decide_kind('gradle', 500, classes=self.BUILD)
        self.assertFalse(ok)
        self.assertIn('class build', why)
        ok, why, _ = self.decide_kind('lint', 500, classes=self.BUILD)
        self.assertTrue(ok, why)

    def test_a_waiter_whose_class_is_full_keeps_no_room_and_holds_nobody(self):
        one = {'build': {'kinds': ['gradle'], 'maxJobs': 1}}
        self.other('gradle', 500, 'admitted')
        self.other('gradle', 3500, since=self.clock.now() - 3600)   # fits, past the pass limit, but its class is full
        ok, why, _ = self.decide_kind('lint', 3000, classes=one)
        self.assertTrue(ok, why)

    def test_a_class_mb_is_the_start_value_of_its_kinds(self):
        classes = {'build': {'kinds': ['gradle'], 'mb': 2048}}
        q = self.queue(classes=classes)
        self.assertEqual(q.reservation('gradle', 3072)[0], 2048)      # the machine's figure, not the project's
        self.assertEqual(q.reservation('lint', 3072)[0], 3072)
        ok, why, _ = self.decide_kind('gradle', 500, classes=classes)
        self.assertTrue(ok, why)                    # no maxJobs: no count cap
        self.hq().record_peak(q, 'gradle', 3000)
        self.assertGreater(q.reservation('gradle', 3072)[0], 3000)    # a measured run still raises it

    def test_a_dotted_sub_kind_counts_in_its_base_kinds_class(self):
        hq = self.hq()
        cfg = {'classes': {'build': {'kinds': ['gradle'], 'maxJobs': 1}, 'unit': {'kinds': ['gradle.unit']}}}
        self.assertEqual(hq.class_of(cfg, 'gradle.app')[0], 'build')
        self.assertEqual(hq.class_of(cfg, 'gradle.app.x')[0], 'build')
        self.assertEqual(hq.class_of(cfg, 'gradle.unit')[0], 'unit')       # listed itself: its own class
        self.assertEqual(hq.class_of(cfg, 'gradlew'), (None, None))
        self.other('gradle', 500, 'admitted')
        ok, why, _ = self.decide_kind('gradle.app', 500, classes=cfg['classes'])
        self.assertFalse(ok)
        self.assertIn('class build', why)

    def test_a_class_mb_replaces_its_sub_kinds_mb_and_a_class_without_mb_keeps_each_kinds_own(self):
        """#834: a class that lists a kind also holds its dotted sub-kinds (gradle.fork-a below gradle,
        build.gradle.deploy below build.gradle), and the class's mb replaces their own --mb (a holder's tiny learned
        peaks never lower it). A sub-kind in a class of its own, or a class with no mb, keeps each job's --mb."""
        hq = self.hq()
        with_mb = {'gradle': {'kinds': ['gradle'], 'maxJobs': 1, 'mb': 2048}}
        q = self.queue(classes=with_mb)
        hq.record_peak(q, 'gradle.fork-a', 2)          # a job that only holds a place
        self.assertEqual(q.reservation('gradle.fork-a', 3072)[0], 2048)    # the class's mb, not its --mb
        self.other('gradle.fork-a', 500, 'admitted')
        ok, why, _ = self.decide_kind('gradle', 500, classes=with_mb)
        self.assertFalse(ok)                        # and it takes the class's one place
        self.assertIn('class gradle', why)
        own = {**with_mb, 'holders': {'kinds': ['gradle.fork-a', 'gradle.fork-b']}}
        q = self.queue(classes=own)
        self.assertEqual(q.reservation('gradle.fork-a', 3072)[0], 3072)    # listed itself: its own --mb again
        self.assertEqual(q.reservation('gradle', 3072)[0], 2048)
        ok, why, _ = self.decide_kind('gradle', 500, classes=own)
        self.assertTrue(ok, why)
        # no mb: the class only counts, every kind of it keeps its own --mb (a sub-kind too)
        count = {'builds': {'kinds': ['build.gradle', 'build.gradle.deploy'], 'maxJobs': 1}}
        cfg = hq.settings(self.machine({'version': 1, 'heavy': {'queue': {'classes': count}}}), os.getuid())
        self.assertEqual(cfg['classes'], count)     # valid as the machine file writes it
        q = self.queue(classes=count)
        self.assertEqual([q.reservation(k, mb)[0] for k, mb in (('build.gradle', 2560), ('build.gradle.deploy', 1024),
                                                                ('gradle', 2048), ('gradle.fork-a', 3072))],
                         [2560, 1024, 2048, 3072])
        self.assertEqual(hq.class_of(q.cfg, 'gradle.fork-a'), (None, None))      # in no class: not counted
        self.other('build.gradle.deploy', 500, 'admitted')
        ok, why, _ = self.decide_kind('build.gradle', 500, classes=count)
        self.assertFalse(ok)                        # the two share the one place
        self.assertIn('class builds', why)
        ok, why, _ = self.decide_kind('gradle.fork-b', 500, classes=count)
        self.assertTrue(ok, why)

    def test_a_missing_old_or_empty_machine_file(self):
        hq = self.hq()
        none = os.path.join(tempfile.mkdtemp(prefix='heavy-queue-machine-'), 'machine.json')
        os.chmod(os.path.dirname(none), 0o755)
        self.addCleanup(shutil.rmtree, os.path.dirname(none), True)
        for data in (None, {'version': 1}, {'version': 1, 'heavy': {'sweep': {'stop': True}}}):  # missing, old ones
            with self.subTest(data=data):
                path = none if data is None else self.machine(data)
                self.assertEqual(hq.settings(path, os.getuid()), hq.default_settings())
        empty = self.machine({})
        with open(empty, 'w'):
            pass                                    # cut short to nothing: refused, named, one line (no guess)
        with self.assertRaises(hq.Refused) as e:
            hq.settings(empty, os.getuid())
        self.assertIn(empty, str(e.exception))
        self.assertNotIn('\n', str(e.exception))

    def test_bad_classes_are_refused_in_one_line(self):
        hq = self.hq()
        ok = {'build': {'kinds': ['gradle', 'npm-build'], 'maxJobs': 2, 'mb': 6144}, 'test': {'kinds': ['e2e']}}
        cfg = hq.settings(self.machine({'version': 1, 'heavy': {'queue': {'classes': ok}}}), os.getuid())
        self.assertEqual(cfg['classes'], ok)
        for bad in ([], {'build': []}, {'build': {'maxJobs': 1}}, {'build': {'kinds': [], 'maxJobs': 1}},
                    {'build': {'kinds': ['gradle'], 'maxJobs': -1}}, {'build': {'kinds': ['gradle'], 'maxJobs': True}},
                    {'build': {'kinds': ['gradle'], 'maxJobs': 1.5}}, {'build': {'kinds': ['gradle'], 'slots': 1}},
                    {'build': {'kinds': ['Gradle']}}, {'build': {'kinds': ['gradle', 'gradle']}},
                    {'build': {'kinds': ['gradle']}, 'test': {'kinds': ['gradle']}},
                    {'build': {'kinds': ['gradle'], 'mb': 10}}, {'Build!': {'kinds': ['gradle']}}):
            with self.subTest(bad=bad):
                with self.assertRaises(hq.Refused) as e:
                    hq.settings(self.machine({'version': 1, 'heavy': {'queue': {'classes': bad}}}), os.getuid())
                self.assertIn('heavy.queue.classes', str(e.exception))
                self.assertNotIn('\n', str(e.exception))

    # ---------- settings and the command line ----------

    def machine(self, data):
        d = tempfile.mkdtemp(prefix='heavy-queue-machine-')
        self.addCleanup(shutil.rmtree, d, True)
        os.chmod(d, 0o755)
        path = os.path.join(d, 'machine.json')
        with open(path, 'w') as f:
            json.dump(data, f)
        os.chmod(path, 0o644)
        return path

    def test_settings_default_without_the_file_the_section_or_the_key(self):
        hq = self.hq()
        missing = os.path.join(tempfile.gettempdir(), 'heavy-queue-no-such-folder', 'machine.json')
        for path in (missing, self.machine({'version': 1, 'cleaner': {}}),
                     self.machine({'version': 1, 'heavy': {'sweep': {}}})):
            with self.subTest(path=path):
                self.assertEqual(hq.settings(path, os.getuid())['headroomMb'], 512)

    def test_settings_from_the_machine_file_and_bad_ones_are_refused(self):
        hq = self.hq()
        path = self.machine({'version': 1, 'heavy': {'queue': {'headroomMb': 256, 'passLimitSeconds': 300}}})
        cfg = hq.settings(path, os.getuid())
        self.assertEqual((cfg['headroomMb'], cfg['passLimitSeconds'], cfg['vmReserveMb']), (256, 300, 1024))
        for bad in ({'headroom': 1}, {'headroomMb': -1}, {'pollSeconds': 0}, {'headroomMb': True},
                    {'firstKinds': 'wake'}, {'firstKinds': ['server.*']}, {'firstKinds': [1]},
                    {'booking': 'median'}):
            with self.subTest(bad=bad), self.assertRaises(hq.Refused):
                hq.settings(self.machine({'version': 1, 'heavy': {'queue': bad}}), os.getuid())

    def test_the_admit_command_must_be_a_program_with_an_absolute_path(self):
        hq = self.hq()
        ok = {'admitCommand': ['/bin/sh', '-c', 'exit 0', '{mb}'], 'admitTimeoutSeconds': 5, 'swapFreeMinMb': 0}
        cfg = hq.settings(self.machine({'version': 1, 'heavy': {'queue': ok}}), os.getuid())
        self.assertEqual(cfg['admitCommand'][0], '/bin/sh')
        plain = os.path.join(self.host.dir, 'not-a-program')
        with open(plain, 'w') as f:
            f.write('')
        for bad in (['sh', '-c', 'true'], [''], '/bin/true', [1], {'admitTimeoutSeconds': 0}):
            data = bad if isinstance(bad, dict) else {'admitCommand': bad}
            with self.subTest(bad=bad), self.assertRaises(hq.Refused):
                hq.settings(self.machine({'version': 1, 'heavy': {'queue': data}}), os.getuid())
        # a path that is not a program (yet, or any more) is not refused here: it stops the job that needs it
        cfg = hq.settings(self.machine({'version': 1, 'heavy': {'queue': {'admitCommand': [plain]}}}), os.getuid())
        self.assertEqual(cfg['admitCommand'], [plain])

    def test_the_sweep_accepts_the_queue_key(self):
        sweep = load_module('heavy_sweep', SWEEP)
        sweep.machine_file.fields({'sweep': {}, 'queue': {'headroomMb': 1}}, sweep.SECTION_SPEC, 'test')

    def test_kind_names(self):
        hq = self.hq()
        for good in ('gradle-build.2', 'test.unit', 'test.unit.fast'):
            self.assertEqual(hq.check_kind(good), good)
        for bad in ('', 'Gradle', 'a/b', 'x' * 41, '-x', '.test', 'test.', 'test..a', 'test.-a', 'test._a'):
            with self.subTest(bad=bad), self.assertRaises(hq.Refused):
                hq.check_kind(bad)

    def test_dotted_sub_kinds_keep_separate_peak_histories(self):
        hq = self.hq()
        # Existing flat peak history continues working for the flat kind without bleeding into dotted sub-kinds.
        hq.record_peak(self.q, 'test', 1718)
        self.assertEqual(self.q.reservation('test', 768)[0], 2048)
        self.assertEqual(self.q.reservation('test.light', 768)[0], 768)

        # Sub-kinds learn and persist independently across runs.
        hq.record_peak(self.q, 'test.light', 386)
        hq.record_peak(self.q, 'test.heavy', 1718)
        self.assertEqual(self.q.reservation('test.light', 768)[0], 768)
        self.assertEqual(self.q.reservation('test.heavy', 1920)[0], 2048)
        self.assertEqual(self.q.reservation('test', 768)[0], 2048)
        with open(os.path.join(self.host.state, 'peaks.json')) as f:
            kinds = json.load(f)['kinds']
        self.assertEqual(kinds, {'test': [1718], 'test.heavy': [1718], 'test.light': [386]})

        # With 1200 MB free in the slice, test.light starts while test.heavy waits.
        self.host.set_slice(used_mb=3400)
        light_mb = self.q.reservation('test.light', 768)[0]
        heavy_mb = self.q.reservation('test.heavy', 1920)[0]
        t = self.q.enter('test.light', light_mb, 'light.scope', 'x', 0)
        hq.release(self.q, t)
        with self.assertRaises(hq.GaveUp):
            self.q.enter('test.heavy', heavy_mb, 'heavy.scope', 'x', 0)

        # Out-of-range corrupt peak samples are ignored cleanly rather than overflowing float conversion.
        with open(os.path.join(self.host.state, 'peaks.json'), 'w') as f:
            json.dump({'v': 1, 'kinds': {'test.corrupt': [10 ** 400], 'test.mixed': [10 ** 400, 1718]}}, f)
        self.assertEqual(self.q.reservation('test.corrupt', 768)[0], 768)
        self.assertEqual(self.q.reservation('test.mixed', 768)[0], 2048)

    def test_stall_gives_up_when_position_and_room_stop_improving(self):
        hq = self.hq()
        self.host.set_slice(used_mb=4000)                   # room 608 MB; small noise (< 64 MB) is not progress
        jitter = [4000, 3980, 4010, 3970, 3990]
        self.clock.hooks.append(lambda c: self.host.set_slice(used_mb=jitter[int(c.t) % len(jitter)]))
        t0 = self.clock.t
        with self.assertRaises(hq.GaveUp) as cm:
            self.q.enter('test.heavy', 2048, 's.scope', 'x', 600, stall_s=20)
        self.assertIn('gave up after waiting', str(cm.exception))
        self.assertIn('stalled', str(cm.exception))
        self.assertLess(self.clock.t - t0, 60)
        self.assertEqual(self.host.log()[-1]['outcome'], 'stalled')
        self.assertEqual(hq.waits(self.host.state, 1, self.clock.now())[0]['gaveUp'], 1)
        self.assertEqual(self.host.files(), [])

        # Position improvement and meaningful room improvement (>= 64 MB) each reset the stall timer.
        self.clock.hooks.clear()
        self.host.set_slice(used_mb=4000)
        ahead = self.other('build', 2048)
        start = self.clock.t

        def progress(c):
            dt = c.t - start
            if dt >= 14 and ahead.fd is not None:
                hq.release(self.q, ahead)                   # position 2 -> 1 at +14s (resets stall)
            if dt >= 28:
                self.host.set_slice(used_mb=3800)           # room +200 MB at +28s (resets stall)
            if dt >= 42:
                self.host.set_slice(used_mb=2000)           # fits at +42s (past original 20s stall window)

        self.clock.hooks.append(progress)
        t = self.q.enter('test.heavy', 2048, 's2.scope', 'x', 600, stall_s=20)
        hq.release(self.q, t)
        self.assertGreaterEqual(self.clock.t - start, 42)

        # Stalling while waiting on a contended queue lock still records a 'stalled' give-up in heavy waits.
        self.clock.hooks.clear()
        self.host.set_slice(used_mb=4000)
        held_fd = [None]
        lock_start = self.clock.t

        def hold_lock(c):
            if held_fd[0] is None and c.t - lock_start >= 1:
                fd = os.open(os.path.join(self.host.box.queue_dir, 'lock'), os.O_RDWR)
                fcntl.flock(fd, fcntl.LOCK_EX)
                held_fd[0] = fd

        self.clock.hooks.append(hold_lock)
        try:
            with self.assertRaises(hq.GaveUp) as cm:
                self.q.enter('test.heavy', 2048, 's3.scope', 'x', 600, stall_s=20)
            self.assertIn('queue lock', str(cm.exception))
            self.assertIn('stalled', str(cm.exception))
        finally:
            self.clock.hooks.clear()
            if held_fd[0] is not None:
                os.close(held_fd[0])
        self.assertEqual(self.host.files(), [])
        self.assertEqual(self.host.log()[-1]['outcome'], 'stalled')
        self.assertEqual(hq.waits(self.host.state, 1, self.clock.now())[0]['gaveUp'], 2)


class WaitSignal(unittest.TestCase):
    """skyrpg #2647: a heavy stopped past the end of a signal wait (a cgroup freeze and thaw, SIGSTOP and SIGCONT)
    got a siginfo of uninitialised memory from CPython 3.12 sigtimedwait (si_signo 2088548239), and its next wait
    for that "signal" died with "signal number out of range". heavy's one wait_signal (lib/heavy_signals.py), as
    bin/heavy and the queue call it, is stopped past its deadline in a real child: a timeout (None), while a real
    signal still comes through with its own siginfo."""

    @staticmethod
    def reap(pid, timeout):
        """True once the child is reaped, False after `timeout` seconds (never blocks)."""
        end = time.monotonic() + timeout
        while not os.waitpid(pid, os.WNOHANG)[0]:
            if time.monotonic() >= end:
                return False
            time.sleep(0.01)
        return True

    def wait_in_child(self, fn, timeout, act):
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(r)
                signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR1])
                os.write(w, b'r')
                info = fn([signal.SIGUSR1], timeout)
                os.write(w, repr(None if info is None else (info.si_signo, info.si_code, info.si_pid)).encode())
            finally:
                os._exit(0)
        os.close(w)
        reaped = False
        try:
            self.assertEqual(os.read(r, 1), b'r')
            time.sleep(0.2)
            act(pid)
            reaped = self.reap(pid, 30.0)
            self.assertTrue(reaped, 'the waiting child did not end within 30 s')
            return os.read(r, 100).decode()
        finally:
            os.close(r)
            if not reaped:              # a failed step: never leave the child stopped or running
                for sig in (signal.SIGCONT, signal.SIGKILL):
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, sig)
                self.reap(pid, 10.0)

    def test_a_stop_past_the_deadline_is_a_timeout_and_a_signal_still_comes(self):
        def freeze(pid):
            os.kill(pid, signal.SIGSTOP)
            time.sleep(1.5)
            os.kill(pid, signal.SIGCONT)
        copies = (('heavy', load_module('heavy_bin_wait', HEAVY)), ('queue', load_module('heavy_q_wait', QUEUE)))
        for name, mod in copies:
            with self.subTest(copy=name):
                self.assertEqual(self.wait_in_child(mod.wait_signal, 1.0, freeze), 'None')
                # kill(2) from this process: SI_USER (0) and this pid, so heavy's pass-on rule reads the real siginfo
                self.assertEqual(self.wait_in_child(mod.wait_signal, 10.0, lambda pid: os.kill(pid, signal.SIGUSR1)),
                                 repr((int(signal.SIGUSR1), 0, os.getpid())))

    def test_a_c_library_without_sigtimedwait_loads_and_only_a_wait_fails(self):
        """#2656: macOS's C library has no sigtimedwait. Binding it at load killed every heavy command there (`heavy
        facts --help` too); the kit loads, and a wait fails with ENOSYS, never a weaker wait in its place."""
        with mock.patch.object(ctypes, 'CDLL', NoSigtimedwait):
            for name, path in (('heavy', HEAVY), ('queue', QUEUE)):
                with self.subTest(copy=name):
                    mod = load_module(f'heavy_{name}_nowait', path)
                    with self.assertRaises(OSError) as cm:
                        mod.wait_signal([signal.SIGUSR1], 0)
                    self.assertEqual(cm.exception.errno, errno.ENOSYS)
                    self.assertIn('sigtimedwait', str(cm.exception))


class NoSigtimedwait(ctypes.CDLL):
    """A C library without sigtimedwait, as macOS's."""

    def __getattr__(self, name):
        if name == 'sigtimedwait':
            raise AttributeError(name)
        return super().__getattr__(name)


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.heavy = load_module('heavy_bin', HEAVY)

    def test_job_options(self):
        jo = self.heavy.job_options
        self.assertEqual(jo(['ls']), (None, ['ls']))
        hold = ['--hold', '--kind=build.holder']
        self.assertTrue(jo([*hold, '--mb=3072', 'cmd'])[0]['hold'])
        for args in ([], ['--mb=3072', '--step=one'], ['--mb=3072', '--measure=test'], ['--mb=3072', '--restartable']):
            self.assertEqual(jo([*hold, *args, 'cmd'])[0], 'usage')
        named = '--containers=com.docker.compose.project=dev'
        self.assertEqual(jo([*hold, '--mb=64', named, 'cmd'])[0]['containers'], 'com.docker.compose.project=dev')
        for args in ([*hold, '--mb=64', '--containers=project'], [*hold, '--mb=64', '--containers=project='],
                     ['--kind=build', named]):
            self.assertEqual(jo([*args, 'cmd'])[0], 'usage')
        self.assertEqual(jo(['--kind', 'gradle', '--mb', '2048', '--', 'gw']),
                         ({'kind': 'gradle', 'mb': 2048, 'wait': math.inf}, ['--', 'gw']))
        self.assertEqual(jo(['--kind=tsc', '--wait=60', 'tsc'])[0], {'kind': 'tsc', 'mb': None, 'wait': 60.0})
        # #866: --wait alone is how long a job without --kind waits for capacity
        self.assertEqual(jo(['--wait', '30', 'ls'])[0], {'kind': None, 'mb': None, 'wait': 30.0})
        self.assertEqual(jo(['--kind', 'ci-light', '--step', 'engine', 'node'])[0],
                         {'kind': 'ci-light', 'mb': None, 'wait': math.inf, 'step': 'engine'})
        self.assertEqual(jo(['--kind', 'test.light', '--stall', '300', 'pytest'])[0],
                         {'kind': 'test.light', 'mb': None, 'wait': math.inf, 'stall': 300.0})
        # no --mb: the kind's start cost in the capacity rule (a light test job no longer holds a flat 3072 MB);
        # --mb as given; an unknown kind, a kind that adds a declared size or a broken rule: 3072, as before
        hq, hf = load_module('heavy_queue_start', QUEUE), self.heavy.kit_module('heavy_facts')
        for kind, mb, want in (('test', None, 768), ('test.unit', None, 768), ('build', None, 2048),
                               ('typecheck', None, 3072), ('nosuch', None, 3072), ('server', None, 3072),
                               ('test', 512, 512), ('nosuch', 1024, 1024)):
            with self.subTest(kind=kind, mb=mb):
                self.assertEqual(self.heavy.start_mb({'kind': kind, 'mb': mb}, hq), want)
        # a rule whose kind has no usable start cost (none, too small): the default, for that reason
        for spec in ({'group': 'job'}, {'group': 'job', 'startMb': 32}):
            rule = {'kinds': {'job-x': spec}, 'unknownKinds': {'job': 'job-x'}}
            self.assertEqual(hf.job_start_mb('test', 3072, rule=rule),
                             (3072, 'default (job-x has no start cost of its own)'))
        with mock.patch.object(hf.cr, 'shipped_rule', side_effect=ValueError('capacity-rule.json: broken')), \
                mock.patch.object(self.heavy, 'facts_module', lambda: hf):
            self.assertEqual(self.heavy.start_mb({'kind': 'test', 'mb': None}, hq), 3072)
        # any load error or a partial kit (no job_start_mb) falls back too, never a traceback
        for broken in ({'side_effect': ImportError('no heavy_facts')}, {'side_effect': SyntaxError('half a file')},
                       {'return_value': types.SimpleNamespace()}):
            with self.subTest(broken=broken), mock.patch.object(self.heavy, 'facts_module', **broken):
                self.assertEqual(self.heavy.start_mb({'kind': 'test', 'mb': None}, hq), 3072)
        self.assertIs(self.heavy.facts_module(), self.heavy.facts_module(), 'heavy_facts loads once per job')
        for bad in (['--kind', 'x'], ['--mb', '10', 'ls'], ['--kind', 'x', '--kind', 'y', 'ls'],
                    ['--kind', 'x', '--mb', 'lots', 'ls'], ['--kind', 'x', '--mb', '1', 'ls'], ['--kind'],
                    ['--step', 'engine', 'ls'], ['--measure', 'k', '--step', 'e', 'ls'],     # --step needs --kind
                    ['--stall', '30', 'ls'], ['--kind', 'x', '--stall', '0', 'ls'],
                    ['--kind', 'x', '--stall', '-5', 'ls'], ['--kind', 'x', '--stall', 'nope', 'ls']):
            with self.subTest(bad=bad):
                self.assertEqual(jo(bad)[0], 'usage')

    def started(self, argv, job=None, nested=False, check_on=True, answers=((True, 'free'),), broken=None,
                first_kinds=None, restartable=None, next_kinds=None):
        """bin/heavy's run() up to the scope, with fakes for systemd and the capacity check: (exit code, the checks
        asked, whether the command was started, what heavy said). broken: why the machine file's heavy.queue is
        refused (hq.settings raises Refused). The queue (the plain wait's lock) is a private one."""
        heavy, hq = self.heavy, load_module('heavy_queue_wired', QUEUE)
        hq.Refused = heavy.Refused          # one Refused, as heavy's queue_module() wires it
        root = tempfile.mkdtemp(prefix='heavy-queue-root-')
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        patch = mock.patch.dict(os.environ, {'HEAVY_QUEUE_ROOT': root})
        patch.start()
        self.addCleanup(patch.stop)
        asked, ran, said = [], [], []
        answers = list(answers)

        def check(kind, mb):
            asked.append((kind, mb))
            return answers[min(len(asked), len(answers)) - 1]

        def settings(*a):
            if broken:
                raise heavy.Refused(broken)
            cfg = {'capacityCheck': check_on, 'pollSeconds': 0.2}
            if first_kinds is not None:
                cfg['firstKinds'] = first_kinds
            if next_kinds is not None:
                cfg['nextKinds'] = next_kinds
            if restartable is not None:
                cfg['restartableKinds'] = restartable
            return hq.machine_file.fields(cfg, hq.SETTINGS, 'test')
        hq.settings = settings
        heavy.queue_module = lambda: hq
        heavy.capacity_check = lambda *a: check
        heavy.tool = lambda name: '/bin/false'
        heavy.check_slice = lambda *a: '/user.slice/heavy.slice'
        heavy.in_heavy_scope = lambda *a: nested
        heavy.say = said.append
        heavy.run_scope = lambda *a, **k: ran.append(a[0]) or 0
        code = heavy.run(argv, {'slice': 'heavy.slice', 'grace_seconds': 30}, job)
        return code, asked, ran, said

    def test_the_new_scope_is_found_under_the_queue_lock_without_asking_systemd(self):
        """#981 leftover 3: scope_counted runs under the queue lock, which a hung user manager must never hold (its
        `systemctl show` waits up to 30 s, the queue verbs only 30 s for the lock). A slice that was not active
        before is read from the child's own cgroup: the scope's parent. Runs again: a known slice is kept."""
        hq = load_module('heavy_queue_scope', QUEUE)
        asked = []
        p = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (p.kill(), p.wait(timeout=60)))
        with open(f'/proc/{p.pid}/cgroup') as f:
            parent, _, unit = next(x[3:].strip() for x in f if x.startswith('0::')).rpartition('/')
        root = tempfile.mkdtemp(prefix='heavy-scope-root-')
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        os.makedirs(root + parent + '/' + unit)
        with open(root + parent + '/' + unit + '/memory.stat', 'w') as f:
            f.write('anon 0\n')
        box = hq.Box('heavy.slice', '', None, cg_root=root, queue_root=root,
                     resolve=lambda: asked.append(1) or time.sleep(2) or '')
        start = time.monotonic()
        self.assertTrue(self.heavy.scope_counted(box, unit, p, limit=5))
        self.assertEqual((asked, box.slice_cg), ([], parent))
        self.assertLess(time.monotonic() - start, 2)
        self.assertTrue(self.heavy.scope_counted(box, unit, p, limit=5), 'runs again: the slice is kept')
        self.assertFalse(self.heavy.scope_counted(hq.Box('heavy.slice', '', None, cg_root=root, queue_root=root),
                                                  'heavy-other-0.scope', p, limit=0.3), 'another scope: not it')

    def test_heavy_without_kind_asks_the_capacity_rule_before_it_starts(self):
        # #866: a test started right after a NOT OK (`check ; test`) still waits: heavy asks the rule itself
        code, asked, ran, _ = self.started(['make', 'test'], answers=[(False, 'busy'), (True, 'free')])
        self.assertEqual((code, asked, ran), (0, [(None, None)] * 2, [['make', 'test']]))
        code, asked, ran, said = self.started(['make', 'test'], job={'kind': None, 'mb': 3072, 'wait': 0.5},
                                              answers=[(False, 'job-default: budget')])
        self.assertEqual((code, ran), (76, []))
        self.assertTrue(any('gave up after waiting' in x and 'not running make' in x for x in said), said)

    def test_a_broken_queue_section_warns_and_a_job_without_kind_still_waits_by_the_defaults(self):
        why = '/etc/fork-kit/machine.json: heavy.queue.pollSeconds: must be a number'
        code, asked, ran, said = self.started(['make'], answers=[(False, 'busy'), (True, 'free')], broken=why)
        self.assertEqual((code, asked, ran), (0, [(None, None)] * 2, [['make']]), said)
        self.assertEqual(said[0], f'{why}; a job without --kind goes on with the default queue settings')
        hq = load_module('heavy_queue_defaults', QUEUE)
        self.assertEqual(hq.default_settings(), hq.machine_file.fields({}, hq.SETTINGS, 'x'))
        # a queued job's admission depends on them: it is refused (exit 1 in main)
        with self.assertRaises(self.heavy.Refused):
            self.started(['gradle'], job={'kind': 'build', 'mb': 2048, 'wait': 10}, broken=why)

    def test_restart_requires_both_opt_ins_and_refuses_protected_jobs(self):
        jo = self.heavy.job_options
        for args in ([], ['--kind=x', '--first'], ['--kind=x', '--restartable']):
            self.assertEqual(jo(['--restartable', *args, 'cmd'])[0], 'usage')
        with mock.patch.dict(os.environ, {'CI': '', 'GITHUB_ACTIONS': '', 'HEAVY_KEEP': ''}):
            for kind, allowed in [('test.rig', None), ('test.rig', ['test'])] + [
                    (k, [k]) for k in ('ci', 'ci.light', 'build', 'build.app', 'gradle-build', 'deploy.prod')]:
                job, argv = jo(['--restartable', '--kind', kind, 'cmd'])
                with self.assertRaisesRegex(self.heavy.Refused, '--restartable'):
                    self.started(argv, job=job, restartable=allowed)
            job, argv = jo(['--restartable', '--kind=test.rig', 'cmd'])
            with self.assertRaisesRegex(self.heavy.Refused, 'builds'):
                self.started(['./gradlew', 'build'], job=job, restartable=['test.rig'])
            with mock.patch.dict(os.environ, {'CI': 'true'}), self.assertRaisesRegex(self.heavy.Refused, 'CI'):
                self.started(argv, job=job, restartable=['test.rig'])
            with self.assertRaisesRegex(self.heavy.Refused, 'own queue ticket'):
                self.started(argv, job=job, restartable=['test.rig'], nested=True)

    def test_first_needs_an_exact_allowed_kind_and_is_explicit_even_for_that_kind(self):
        jo = self.heavy.job_options
        for args in (['--first'], ['--first', '--kind='], ['--first=yes', '--kind=x'],
                     ['--kind=x', '--first', '--first']):
            self.assertEqual(jo(args + ['cmd'])[0], 'usage')
        job, argv = jo(['--first', '--kind', 'server.wake', '--mb', '8000', 'cmd'])
        for kinds in (None, ['server'], ['build']):
            with self.assertRaisesRegex(self.heavy.Refused, '--first.*server.wake.*firstKinds'):
                self.started(argv, job=job, first_kinds=kinds)
        queue = mock.Mock()
        queue.reservation.return_value = (8000, 'start')
        queue.enter.side_effect = TimeoutError('stop here')
        self.heavy.queue_for = lambda *a, **kw: queue
        self.heavy.ci_origin = lambda: 'ci'
        for args, origin in ((['--first'], 'first'), ([], 'ci')):
            job, argv = jo(args + ['--kind=server.wake', '--mb=8000', 'cmd'])
            self.started(argv, job=job, first_kinds=['server.wake'])
            self.assertEqual(queue.enter.call_args.kwargs['origin'], origin)

    def test_next_on_a_kind_the_machine_does_not_list_runs_as_an_ordinary_job(self):
        # #3132: a deploy must not fail because a machine's setting is missing or older; it only gets no rank
        jo = self.heavy.job_options
        for args in (['--next'], ['--next=yes', '--kind=x'], ['--kind=x', '--next', '--next'],
                     ['--kind=x', '--next', '--first'], ['--kind=x', '--next', '--restartable']):
            self.assertEqual(jo(args + ['cmd'])[0], 'usage')
        self.assertIn('--next', self.heavy.__doc__.split('\n\n')[1], 'heavy --help: how a caller tells this kit has it')
        queue = mock.Mock()
        queue.reservation.return_value = (8000, 'start')
        queue.enter.side_effect = TimeoutError('stop here')
        self.heavy.queue_for = lambda *a, **kw: queue
        self.heavy.ci_origin = lambda: 'ci'
        for kinds, origin in ((['server.wake'], 'next'), (None, 'ci'), ([], 'ci'), (['server'], 'ci')):
            with self.subTest(kinds=kinds):
                job, argv = jo(['--next', '--kind=server.wake', '--mb=8000', 'cmd'])
                said = self.started(argv, job=job, next_kinds=kinds)[3]
                self.assertEqual(queue.enter.call_args.kwargs['origin'], origin)
                self.assertEqual(any('nextKinds' in line for line in said), origin != 'next', said)

    def test_a_queued_job_gets_the_capacity_check_in_its_queue(self):
        got = []

        class Stop(Exception):
            pass

        def queue_for(*a, capacity=None, settings=None):
            got.append(capacity)
            raise Stop()
        self.heavy.queue_for = queue_for
        with self.assertRaises(Stop):
            self.started(['gradle'], job={'kind': 'build', 'mb': 2048, 'wait': 10}, answers=[(False, 'busy')])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]('build', 2048), (False, 'busy'), 'the queue asks the rule through it')

    def test_a_queued_job_is_sized_and_queued_by_its_step(self):
        got = []

        class Stop(Exception):
            pass

        class FakeQueue:
            def reservation(self, kind, mb, step=None):
                got.append(('reservation', kind, mb, step))
                return 384, 'learned for this step'

            def enter(self, kind, mb, scope, cmd, wait_s, keep_blocked=False, step=None, stall_s=None, origin=None,
                      restart=False, hold=False, containers=None):
                got.append(('hold' if hold else 'enter', kind, mb, step))
                raise Stop()
        self.heavy.queue_for = lambda *a, capacity=None, settings=None: FakeQueue()
        hq = load_module('heavy_queue_steps', QUEUE)
        folder = tempfile.mkdtemp(prefix='heavy-step-test-')
        self.addCleanup(shutil.rmtree, folder, True)
        script = os.path.join(folder, 'engine.js')
        os.makedirs(os.path.join(folder, '.git'))
        with open(script, 'w'):
            pass
        derived = hq.hist.script_step(['node', script])
        self.assertTrue(derived.endswith(':engine.js'), derived)
        with self.assertRaises(Stop):
            self.started(['node', script], job={'kind': 'ci-light', 'mb': 1536, 'wait': 10})
        self.assertEqual(got, [('reservation', 'ci-light', 1536, derived), ('enter', 'ci-light', 384, derived)],
                         'no --step: the key is the script it runs')
        got.clear()
        with self.assertRaises(Stop):
            self.started(['node', script], job={'kind': 'ci-light', 'mb': 1536, 'wait': 10, 'hold': True})
        self.assertEqual(got, [('hold', 'ci-light', 1536, None)])
        got.clear()
        with self.assertRaises(Stop):
            self.started(['node', 'engine.js'], job={'kind': 'ci-light', 'mb': 1536, 'wait': 10, 'step': 'engine'})
        self.assertEqual([g[3] for g in got], ['engine', 'engine'])
        got.clear()
        with self.assertRaises(Stop):
            self.started(['pytest'], job={'kind': 'test.unit', 'mb': None, 'wait': 10, 'step': 'unit'})
        self.assertEqual(got[0], ('reservation', 'test.unit', 768, 'unit'), 'no --mb: the kind start cost')
        with self.assertRaises(self.heavy.Refused):
            self.started(['node'], job={'kind': 'ci-light', 'mb': 1536, 'wait': 10, 'step': 'a b'})

    def test_a_nested_heavy_or_the_check_turned_off_does_not_ask(self):
        code, asked, ran, _ = self.started(['make'], answers=[(False, 'busy')], check_on=False)
        self.assertEqual((code, asked, ran), (0, [], [['make']]))
        execs = []
        with mock.patch.object(self.heavy.os, 'execvpe', lambda *a: execs.append(a[1]) or 0):
            code, asked, ran, _ = self.started(['make'], answers=[(False, 'busy')], nested=True)
        self.assertEqual((asked, execs), ([], [['make']]), 'the outer heavy holds the capacity for it')

    def test_usage_errors_exit_2_before_anything_runs(self):
        r = subprocess.run([sys.executable, '-I', '-B', HEAVY, '--kind', 'x'], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn('usage: heavy --kind', r.stderr)

    def test_explicit_commands_and_program_arguments_are_not_heavy_options(self):
        with mock.patch.object(self.heavy, 'load_config', return_value=self.heavy.DEFAULTS), \
                mock.patch.object(self.heavy, 'run', return_value=42) as run:
            for args in (['--', 'status'], ['--', '--status'], ['--', '--help'], ['sh', '--status']):
                self.assertEqual(self.heavy.main(args), 42)
                self.assertEqual(run.call_args.args[0], args[1:] if args[0] == '--' else args)

    def test_queue_help(self):
        r = subprocess.run([sys.executable, '-I', '-B', HEAVY, 'queue', '--help'], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn('heavy waits', r.stdout)


MUTATIONS = {
    'tiny jobs keep the reserved charge': ('need(t) + TINY_CHARGE_MB * MB > room_after',
                                          'need(t) > room_after',
                                          'test_tiny_pass_never_takes_the_first_or_run_alone_place'),
    'a class runs at most maxJobs': ('        if class_full(me):\n', '        if False:\n',
                                     'test_a_class_runs_at_most_max_jobs_at_once'),
    'a class waiter ahead counts': ("            taken[c] = taken.get(c, 0) + 1  # ahead: it takes a place of its class",
                                    '            pass', 'test_a_class_waiter_ahead_takes_the_last_place'),
    'a full class keeps no room': ('            if class_full(t):\n', '            if False:\n',
                                   'test_a_waiter_whose_class_is_full_keeps_no_room_and_holds_nobody'),
    'a ticket nobody holds is deleted': ('            else:                # nobody holds it: its process is gone\n'
                                         '                if prune:\n                    _unlink(path)\n'
                                         '                continue\n',
                                         '            else:\n                pass\n',
                                         'test_a_crashed_job_frees_its_reservation'),
    'owed counts unused reservations': ('debt = max(0, t.mb * MB - used - outside)', 'debt = 0',
                                        'test_admitted_jobs_hold_what_they_have_not_used_yet'),
    'a job\'s containers are its use (#2698)': ('debt = max(0, t.mb * MB - used - outside)',
                                                'debt = max(0, t.mb * MB - used)',
                                                'test_a_jobs_labelled_containers_count_as_its_use'),
    'a running job holds what it can still grow (#2850)': (
        'return max(0, _learned(max(later)) - max(0, used_mb or 0))', 'return 0',
        'test_mode_real_gives_back_what_a_running_job_no_longer_grows'),
    'passers never take a reserved job\'s room (#2850)': (
        'if spare is not None and self.given_back(passers) + mine > spare:', 'if False:',
        'test_mode_real_small_jobs_pass_a_reserved_job_but_never_its_room'),
    'one look under the margin is a dip (#2850)': (
        'if now - self.tight_since < TIGHT_SECONDS:', 'if False:',
        'test_mode_real_newest_restartable_job_gives_way_when_memory_stays_tight'),
    'the VM check': ('box_room = None if avail is None else avail - reserve - owed', 'box_room = None',
                     'test_the_machines_free_memory_limits_too'),
    'the pressure brake': ("if facts['full10'] > cfg['pressureFull10'] or facts['some60'] > cfg['pressureSome60']:",
                           'if False:', 'test_memory_pressure_admits_nobody'),
    'the swap floor': ('            if swap_free < floor:\n', '            if False:\n',
                       'test_low_swap_waits_while_the_machine_is_under_memory_pressure'),
    'machine pressure holds low swap': ("        if level != 'ok':\n", '        if False:\n',
                                        'test_low_swap_waits_while_the_machine_is_under_memory_pressure'),
    'unknown machine pressure holds low swap': (
        '        level, why = self.box.machine_level() if answer is None else self.box.known_level(*answer)\n',
        '        level, why = self.box.machine_level() if answer is None else self.box.known_level(*answer)\n'
        "        level = level or 'ok'\n",
        'test_low_swap_with_unknown_machine_pressure_waits'),
    'a capacity check\'s own answer carries the level': (
        '        level, why = self.box.machine_level() if answer is None else self.box.known_level(*answer)\n',
        '        level, why = self.box.machine_level()\n',
        'test_low_swap_with_a_capacity_check_takes_the_level_from_its_answer'),
    'a machine without swap skips the swap check': ('        if floor and swap_total != 0:', '        if floor:',
                                                    'test_low_swap_counts_only_with_memory_pressure'),
    'no SwapFree figure is no admit': ('            if swap_free is None:\n',
                                       '            if swap_free is None:\n                swap_free = floor\n'
                                       '            if False:\n',
                                       'test_a_missing_meminfo_figure_is_never_a_silent_admit'),
    'earlier jobs keep their share': ('shares += need(t)       # its share', 'shares += 0  #',
                                      'test_first_come_first_served'),
    'CI first': ('ahead = [t for t in waiting if self.rank(t) < self.rank(me)]',
                 'ahead = [t for t in waiting if t.seq < me.seq]',
                 'test_a_ci_job_passes_waiting_agent_jobs_that_fit_or_are_past_their_pass_limit'),
    '--first outranks CI': ("if t.origin == 'first':\n            return 0", "if False:\n            return 0",
                            'test_first_precedes_ci_and_aged_jobs_and_keeps_arrival_order'),
    '--first reserves immediately': ("return 'is reserved by --first'", 'return None',
                                     'test_first_reserves_at_once_only_while_running_jobs_can_make_room'),
    '--next outranks CI': ("if t.origin == 'next':\n            return 1", "if False:\n            return 1",
                           'test_next_ranks_after_every_first_job_and_before_ci_and_aged_jobs'),
    '--next reserves immediately': ("return 'is reserved by --next'", 'return None',
                                    'test_next_is_reserved_at_once_in_every_capacity_mode_and_stops_nothing'),
    'only --first asks a running job to stop': (
        "plan = (stop_until is not None and t.origin == 'first' and", 'plan = (stop_until is not None and',
        'test_next_is_reserved_at_once_in_every_capacity_mode_and_stops_nothing'),
    'shares follow priority': ('ahead.sort(key=self.rank)', 'pass',
                               'test_first_gets_its_share_before_older_waiters_and_leaves_the_rest_free'),
    'an agent job gets in under steady CI load': ("or self.waited(t) >= limit", "or False",
                                                  'test_a_ci_job_is_not_held_by_an_agent_job_past_its_pass_limit_until_the_bound'),
    'the pass limit': ('if aged and holding_helps(t, shares):', 'if False:',
                       'test_a_small_job_passes_a_big_one_until_the_pass_limit'),
    'the pass count': ("'passed': len(passers),", "'passed': 0,",
                       'test_a_job_passes_a_refused_big_one_until_it_is_reserved_and_holding_helps'),
    'a check error holds nobody': ("        if t.data.get('checkError'):\n            return None\n", '',
                                   'test_a_waiter_whose_check_gives_an_error_never_starts_and_holds_nobody'),
    'holding helps only when the end covers the capacity shortfall': (
        'return type(short) is not int or short <= 0 or back >= short * MB', 'return True',
        'test_a_job_passes_a_refused_big_one_until_it_is_reserved_and_holding_helps'),
    'holding only while it helps': ('            return need(t) <= room_after\n', '            return True\n',
                                    'test_a_job_that_cannot_fit_even_when_the_queue_empties_does_not_hold_it'),
    'oversized runs alone': ('return (not admitted and not shares and used <= headroom',
                             'return (used <= headroom',
                             'test_a_job_larger_than_the_budget_waits_for_the_others'),
    'oversized still needs free memory': ('and (box_room is None or need(t) <= box_room))', 'and True)',
                                          'test_a_job_larger_than_the_budget_still_needs_the_machines_free_memory'),
    'the admit command': ('ok, why = self.ask_hook(t.mb)', 'pass',
                          'test_the_admit_command_saying_no_keeps_the_job_waiting_in_its_place'),
    'a refused waiter holds no share': ("refused = t.data.get('hookNo') is True", 'refused = False',
                                        'test_a_waiter_the_admit_command_refuses_keeps_no_room_for_itself'),
    'a learned value can be admitted': ('if cap_mb is not None and mb > cap_mb:', 'if False:',
                                        'test_one_leaky_run_does_not_lock_its_kind_out'),
    'a step learns only from a run that exited 0': ('if any(ok for _mb, ok in own) else None', 'if own else None',
                                                     'test_a_step_lowers_its_reservation_only_after_a_run_that_ended_by_itself'),
    'a stopped run never lowers its step': ('ok = not stopped and ', 'ok = ',
                                            'test_a_step_lowers_its_reservation_only_after_a_run_that_ended_by_itself'),
    'a light step uses its own peak': ("step=self.ticket.data.get('step')", 'step=None',
                                       'test_a_light_step_with_a_small_peak_starts_while_the_shared_default_waits'),
    'the step history stays small': ('if len(mine) > STEPS_KEEP:', 'if False:', 'test_the_step_history_stays_small'),
    'a missing admit command stops its job': ('        if not runnable(argv[0]):\n', '        if False:\n',
                                              'test_a_missing_admit_command_stops_the_job_that_needs_it_not_the_queue'),
    'the release needs no lock': ("    _unlink(os.path.join(queue.box.queue_dir, t.name))\n    close(t)\n",
                                  "    try:\n        with queue:\n            _unlink(os.path.join(queue.box.queue_dir, "
                                  "t.name))\n    except Exception:\n        pass\n    close(t)\n",
                                  'test_a_finished_job_deletes_its_ticket_while_the_lock_is_taken'),
    'the lock waits outlast the admit command': ("return LOCK_TIMEOUT + (self.cfg['admitTimeoutSeconds'] if",
                                                 "return LOCK_TIMEOUT + (0 if",
                                                 'test_peaks_and_verbs_wait_longer_than_one_admit_command'),
    'stop signals stay blocked once admitted': ('if not (admitted and keep_blocked):', 'if True:',
                                                'test_a_stop_just_after_the_admission_stays_pending_for_heavy'),
    'stop signals blocked in the lock': ('old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, sigs)',
                                         'old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])',
                                         'test_a_signal_while_the_lock_is_held_is_taken_after_it_is_given_back'),
    'the lock wait has an end': ('if self.monotonic() >= deadline:', 'if False:',
                                 'test_a_lock_held_by_a_stuck_process_ends_the_wait_on_time'),
    'learning never lowers the start value': ('if mb <= start_mb:', 'if mb == start_mb:',
                                              'test_learning_never_goes_below_the_start_value'),
    'the last runs count at once': ('recent = max(runs[-BOOK_RECENT:])', 'recent = 0',
                                    'test_one_outlier_leaves_the_booking_after_five_runs_and_a_repeated_size_stays'),
    'a size that comes back stays booked': ('usual = sorted(runs)[(BOOK_PERCENT * len(runs) + 99) // 100 - 1]', 'usual = 0',
                                            'test_one_outlier_leaves_the_booking_after_five_runs_and_a_repeated_size_stays'),
    'the old booking is one setting away': ("max_percent=learned_max_percent(), booking=self.cfg.get('booking', BOOKINGS[0]))",
                                            'max_percent=learned_max_percent())',
                                            'test_one_outlier_leaves_the_booking_after_five_runs_and_a_repeated_size_stays'),
    'stale temporary files': ('        _unlink(os.path.join(folder, name))\n', '        pass\n',
                              'test_temporary_files_of_killed_writers_are_removed'),
    'cache is not used memory': ('return (total if held is None else held) + swap', 'return total + swap',
                                 'test_used_counts_anon_and_swap_but_not_clean_cache'),
    'the wait limit': ('if waited >= wait_s:', 'if False:', 'test_gives_up_after_the_wait_and_leaves_no_ticket'),
    'garbled tickets count': ("return Ticket(name, {'v': None, 'kind': '?', 'mb': DEFAULT_MB, 'state': 'admitted',",
                              "return Ticket(name, {'v': None, 'kind': '?', 'mb': 1, 'state': 'waiting',",
                              'test_a_garbled_or_old_live_ticket_counts_as_admitted_at_3072'),
    'the queue folder is checked': (' and not st.st_mode & 0o022', '',
                                    'test_a_queue_folder_others_can_change_is_refused'),
    'only the ticket of the scope is its reservation': (" and t.data.get('scope') == scope:", ':',
                                                       'test_only_the_admitted_ticket_of_the_scope_is_its_reservation'),
    # #866: two plain waiters are admitted one at a time
    'a plain ask is made under the queue lock': ('                    lock.take(max(min(start + limit, monotonic() + LOCK_STUCK), start + LOCK_MIN))\n',
                                                 '                    pass\n',
                                                 'test_a_job_without_kind_asks_under_the_queue_lock_and_keeps_it_once_free'),
    'a free plain ask keeps the queue lock': ('                held = True\n', '                pass\n',
                                              'test_a_job_without_kind_asks_under_the_queue_lock_and_keeps_it_once_free'),
    'the queue lock is let go between asks': ('            if lock is not None:\n                lock.drop()\n'
                                              '            if waited >= limit:',
                                              '            if waited >= limit:',
                                              'test_a_job_without_kind_asks_under_the_queue_lock_and_keeps_it_once_free'),
    'heavy queue shows the capacity rule\'s answer beside its own room': (
        "'capacity': capacity_answer(queue, rule), 'jobs': rows,", "'jobs': rows,",
        'test_queue_status_has_the_free_v1_memory_and_queue_fields'),
    'a plain waiter tries the lock LOCK_MIN even with --wait 0': (
        'max(min(start + limit, monotonic() + LOCK_STUCK), start + LOCK_MIN)', 'start + limit',
        'test_a_queue_lock_that_stays_taken_gives_up_on_time_without_asking'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        with open(QUEUE) as f:
            source = f.read()
        for rule, (text, broken, test) in MUTATIONS.items():
            with self.subTest(rule=rule):
                self.assertEqual(source.count(text), 1, f'the red check for {rule!r} no longer matches the code')
                cls = type('Broken', (QueueTests,), {'mod': load_module('heavy_queue', QUEUE,
                                                                        source.replace(text, broken))})
                result = unittest.TestResult()
                cls(test).run(result)
                self.assertFalse(result.wasSuccessful(), f'{test} still passes with the rule {rule!r} broken')
                ok = unittest.TestResult()
                QueueTests(test).run(ok)
                self.assertTrue(ok.wasSuccessful(), f'{test} fails on the real code: {ok.failures or ok.errors}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
