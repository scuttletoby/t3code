"""heavy's measured history and the capacity front (lib/heavy_measure.py, `heavy --measure`, `heavy capacity`).

  python3 -I -B fork-kit/heavy/tests/measure.test.py

No systemd, no root, nothing real: every test has its own temporary folder for the history (HEAVY_STATE_DIR), a
fake cgroup folder for the scope, and a fake capacity check (a small script that writes down how it was called).
The real history (~/.local/state/heavy), the machine's capacity check and heavy.slice are never touched; the
recording by a real heavy with real systemd is in heavy.test.py.

The state question, one test each: the first run with no history, a history that is missing, unreadable or
corrupt, two writers at once (separate processes), a writer killed half-way through a line, a job killed before
it records, the rotation bound, and a kinds file that is missing or wrong. Against an older kit
(HEAVY_TEST_KIT=<folder of an older fork-kit/heavy>) every test fails: that is the red check.
"""
import importlib.machinery, importlib.util, json, os, shutil, signal, stat, subprocess, sys, tempfile, time
import unittest
from unittest import mock

KIT = os.environ.get('HEAVY_TEST_KIT') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEASURE = os.path.join(KIT, 'lib', 'heavy_measure.py')
HEAVY = os.path.join(KIT, 'bin', 'heavy')
MB = 1 << 20


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def hm():
    return load('heavy_measure', MEASURE)


KINDS = {
    'version': 1, 'marginPercent': 25, 'minRuns': 3, 'recentRuns': 10, 'roundMb': 128,
    'kinds': {'node-tests': {'fallbackMb': 1536, 'agent': True},
              'gradle-build': {'fallbackMb': 3072, 'minMb': 256, 'maxMb': 8192},
              'review': {'fallbackMb': 1024, 'agent': True, 'measured': False}},
}


def rec(kind, used=None, peak=None, end='exited', need=None, code=0):
    return {'v': 1, 'at': '2026-11-21T00:00:00Z', 'kind': kind, 'end': end, 'seconds': 1.0, 'usedMb': used,
            'peakMb': peak, 'needMb': need, 'code': code}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix='heavy-measure-test-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = os.path.join(self.dir, 'state')
        self.history = os.path.join(self.state, 'measured.jsonl')
        self.m = hm()
        self.kinds = self.write_kinds(KINDS)
        self.calls = os.path.join(self.dir, 'calls')
        self.check = os.path.join(self.dir, 'check')
        with open(self.check, 'w') as f:      # the fake capacity check: writes its arguments and env, exits $CHECK_EXIT
            f.write(f'#!/bin/sh\nprintf "%s|" "$@" >> "{self.calls}"; '
                    f'printf "front=%s kind=%s\\n" "$HEAVY_CAPACITY_FRONT" "$HEAVY_CAPACITY_KIND" >> "{self.calls}"\n'
                    f'echo "available=9999MB need=$1MB"\nexit "${{CHECK_EXIT:-0}}"\n')
        os.chmod(self.check, 0o755)

    def write_kinds(self, data, name='kinds.json'):
        path = os.path.join(self.dir, name)
        with open(path, 'w') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def piece(self, size, days=60, most=256 * MB):
        """Pieces of `size` bytes for this test (heavy_history.KEEP)."""
        p = mock.patch.dict(self.m.hist.KEEP, {'measured.jsonl': (days, size, most)})
        p.start()
        self.addCleanup(p.stop)

    def dated(self):
        return [p for p, _ in self.m.hist.dated(self.history)]

    def rows(self):
        return [r['usedMb'] for r in self.m.hist.rows(self.history)]

    def add(self, *records):
        for r in records:
            self.m.append(self.state, r)

    def capacity(self, *args, env=None, kinds=None):
        e = dict(os.environ, HEAVY_STATE_DIR=self.state)
        e.pop('HEAVY_CAPACITY_FRONT', None)
        e.update(env or {})
        return subprocess.run([sys.executable, '-I', '-B', HEAVY, 'capacity', '--kinds', kinds or self.kinds,
                               '--check', self.check, '--state-dir', self.state, *args], capture_output=True,
                              text=True, env=e, timeout=60)

    def read_bytes(self):
        with open(self.history, 'rb') as f:
            return f.read()

    def calls_made(self):
        try:
            with open(self.calls) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []


class History(Base):
    def test_first_run_has_no_history_and_every_kind_gets_its_fallback(self):
        self.assertFalse(os.path.exists(self.state))
        records, note = self.m.read_history(self.state)
        self.assertEqual((records, note), ([], None))
        found, _ = self.m.amounts(self.m.load_kinds(self.kinds), self.state)
        self.assertEqual({k: v['mb'] for k, v in found.items()},
                         {'node-tests': 1536, 'gradle-build': 3072, 'review': 1024})

    def test_append_makes_a_private_folder_and_file_and_reads_back(self):
        self.add(rec('node-tests', 700, 900))
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.history).st_mode), 0o600)
        records, note = self.m.read_history(self.state)
        self.assertIsNone(note)
        self.assertEqual([(r['kind'], r['usedMb'], r['peakMb']) for r in records], [('node-tests', 700, 900)])

    def test_an_unreadable_history_fails_closed_to_the_fallback_never_to_0(self):
        os.makedirs(self.history)             # a folder where the file should be: cannot be read, even as root
        records, note = self.m.read_history(self.state)
        self.assertIsNone(records)
        self.assertIn('cannot be read', note)
        mb, how = self.m.amount('node-tests', self.m.load_kinds(self.kinds), records, note)
        self.assertEqual(mb, 1536)
        self.assertIn('fallback', how)

    def test_a_history_that_is_a_link_is_not_followed(self):
        target = os.path.join(self.dir, 'elsewhere.jsonl')
        with open(target, 'w') as f:
            f.write('\n'.join(json.dumps(rec('node-tests', 100)) for _ in range(5)) + '\n')
        os.makedirs(self.state)
        os.symlink(target, self.history)
        records, note = self.m.read_history(self.state)
        self.assertIsNone(records)
        with self.assertRaises(OSError):
            self.add(rec('node-tests', 100))

    def test_a_corrupt_history_is_not_trusted(self):
        os.makedirs(self.state)
        with open(self.history, 'wb') as f:
            f.write(b'\x00\xffgarbage\n' * 5 + (json.dumps(rec('node-tests', 100)) + '\n').encode() * 5)
        records, note = self.m.read_history(self.state)
        self.assertIsNone(records)
        self.assertIn('not trusted', note)
        r = self.capacity('node-tests')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls_made()[0], '1536|front=1 kind=node-tests')

    def test_records_of_another_version_or_shape_are_not_counted(self):
        self.add(*[rec('node-tests', 500)] * 30)
        with open(self.history, 'a') as f:
            f.write(json.dumps(dict(rec('node-tests', 50000), v=2)) + '\n')       # a newer heavy: not counted
        records, note = self.m.read_history(self.state)
        self.assertEqual(len(records), 30)
        self.assertIn('1 line(s)', note)

    def test_a_writer_killed_half_way_costs_only_its_own_line(self):
        self.add(*[rec('node-tests', 500)] * 3)
        # a writer that dies in the middle of its line (kill -9 between two writes of a broken writer)
        code = (f'import os, signal\nfd = os.open({self.history!r}, os.O_WRONLY | os.O_APPEND)\n'
                f'os.write(fd, b\'{{"v":1,"kind":"node-tests","usedMb":9\')\nos.kill(os.getpid(), signal.SIGKILL)\n')
        p = subprocess.run([sys.executable, '-I', '-c', code], timeout=30)
        self.assertEqual(p.returncode, -signal.SIGKILL)
        self.add(rec('node-tests', 600))
        records, note = self.m.read_history(self.state)
        self.assertEqual([r['usedMb'] for r in records], [500, 500, 500, 600])
        self.assertIn('1 line(s)', note)

    def test_two_writers_at_once_lose_no_record(self):
        n, each = 8, 150
        code = (f'import importlib.machinery, importlib.util, sys\n'
                f'l = importlib.machinery.SourceFileLoader("hm", {MEASURE!r})\n'
                f's = importlib.util.spec_from_loader("hm", l); m = importlib.util.module_from_spec(s); l.exec_module(m)\n'
                f'm.hist.KEEP["measured.jsonl"] = (60, 8192, 1 << 28)\n'     # new pieces all the time
                f'sys.stdin.read()\n'
                f'for i in range({each}):\n'
                f'    m.append({self.state!r}, {{"v": 1, "at": "x", "kind": "w" + sys.argv[1], "end": "exited", '
                f'"seconds": 1, "usedMb": i + 1, "peakMb": None}})\n')
        procs = [subprocess.Popen([sys.executable, '-I', '-c', code, str(k)], stdin=subprocess.PIPE)
                 for k in range(n)]
        for p in procs:                         # all start writing at the same moment
            p.stdin.close()
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        self.assertGreater(len(self.dated()), 3)
        records, note = self.m.read_history(self.state)
        self.assertIsNone(note)
        for k in range(n):
            self.assertEqual([r['usedMb'] for r in records if r['kind'] == f'w{k}'], list(range(1, each + 1)))

    def test_every_row_stays_and_a_reader_takes_only_the_newest_pieces(self):
        self.piece(4096)
        for i in range(400):
            self.add(rec('node-tests', i + 1))
        self.assertEqual(self.rows(), list(range(1, 401)))         # nothing dropped by size, oldest first, each once
        self.assertGreater(len(self.dated()), 3)
        self.assertTrue(os.path.samefile(self.history + '.1', self.dated()[-1]))    # what an older kit's reader opens
        self.assertLessEqual(os.path.getsize(self.history), 4096 + 200)
        with mock.patch.object(self.m, 'READ_LINES', 50):
            records, note = self.m.read_history(self.state)
        self.assertIsNone(note)
        used = [x['usedMb'] for x in records]
        self.assertEqual(used, list(range(401 - len(used), 401)))
        self.assertTrue(50 <= len(used) < 100, len(used))

    def test_a_piece_goes_by_the_age_of_its_last_row(self):
        self.piece(4096)
        for i in range(100):
            self.add(rec('node-tests', i + 1))
        first, second = self.dated()[:2]
        now = time.time()
        os.utime(first, (now - 60 * 86400 - 60,) * 2)
        os.utime(second, (now - 60 * 86400 + 3600,) * 2)
        for i in range(100, 150):
            self.add(rec('node-tests', i + 1))
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.assertFalse(os.path.exists(os.path.join(self.state, 'history-dropped.jsonl')))    # its time was over

    def test_the_disk_guard_says_what_it_drops_before_it_drops_it(self):
        self.piece(1024, most=4096)
        for i in range(100):
            self.add(rec('node-tests', i + 1))
        report = self.m.hist.report(self.state)
        self.assertEqual(report['logs']['measured.jsonl']['keepDays'], 60)
        gone = {e['file'] for e in report['dropped']}
        self.assertTrue(gone)
        self.assertFalse(gone & set(os.listdir(self.state)))
        self.assertEqual({e['keepDays'] for e in report['dropped']}, {60})
        kept = self.rows()
        self.assertEqual(kept, list(range(101 - len(kept), 101)))
        # nowhere to write it down: nothing is dropped
        os.unlink(os.path.join(self.state, 'history-dropped.jsonl'))
        os.mkdir(os.path.join(self.state, 'history-dropped.jsonl'))
        for i in range(100, 150):
            self.add(rec('node-tests', i + 1))
        self.assertEqual(self.rows(), list(range(kept[0], 151)))

    def test_an_older_kits_rotated_file_and_a_rotation_cut_off_half_way_keep_every_row(self):
        os.makedirs(self.state)
        with open(self.history + '.1', 'w') as f:               # an older kit's: no dated name
            f.write(json.dumps(rec('node-tests', 1)) + '\n')
        self.piece(1024)
        with mock.patch.object(os, 'replace', side_effect=OSError(5, 'killed here')):       # after the first name
            for i in range(2, 20):
                self.add(rec('node-tests', i))
        self.assertEqual(self.rows(), list(range(1, 20)))
        for i in range(20, 60):
            self.add(rec('node-tests', i))
        self.assertEqual(self.rows(), list(range(1, 60)))

    def test_a_rotation_rechecks_the_size_under_its_lock(self):
        # two writers both saw a big file; the first rotated it. The second must not rotate the new small file over
        # the full .1 (that would drop the whole older history)
        self.piece(4096)
        for i in range(200):
            self.add(rec('node-tests', i + 1))
        before = os.path.getsize(self.history + '.1')
        self.assertLess(os.path.getsize(self.history), 4096)
        self.m.hist.rotate(self.history)
        self.assertEqual(os.path.getsize(self.history + '.1'), before)
        self.assertEqual(self.m.read_history(self.state)[0][-1]['usedMb'], 200)

    def test_a_lock_that_cannot_be_opened_still_rotates_and_records(self):
        self.piece(4096)
        os.makedirs(os.path.join(self.state, 'measured.lock'))      # a folder where the lock should be
        notes = [self.m.append(self.state, rec('node-tests', i + 1)) for i in range(400)]
        self.assertEqual([n for n in notes if n], [])               # every line written, no "could not" note
        self.assertLessEqual(os.path.getsize(self.history), 4096 + 200)
        self.assertLessEqual(os.path.getsize(self.history + '.1'), 4096 + 200)
        self.assertEqual(self.m.read_history(self.state)[0][-1]['usedMb'], 400)

    def test_a_rotation_that_fails_is_a_note_not_a_lost_record(self):
        self.piece(1024)
        with mock.patch.object(self.m.hist, 'rotate', side_effect=PermissionError(13, 'Permission denied')):
            notes = [self.m.append(self.state, rec('node-tests', i + 1)) for i in range(30)]
        self.assertIn('could not be rotated', notes[-1])
        self.assertEqual(len(self.m.read_history(self.state)[0]), 30)

    def test_a_read_during_a_rotation_never_sees_a_file_twice(self):
        self.piece(4096)
        for i in range(200):
            self.add(rec('node-tests', i + 1))
        real, calls = self.m.hist.open_ro, []

        def open_then_rotate(path):         # a writer rotates right after the reader opened the current file
            fd = real(path)
            calls.append(path)
            if len(calls) == 1:
                self.piece(0)
                self.m.hist.rotate(self.history)
            return fd
        with mock.patch.object(self.m.hist, 'open_ro', open_then_rotate):
            records, note = self.m.read_history(self.state)
        used = [r['usedMb'] for r in records]
        self.assertEqual(used, sorted(set(used)))           # no file read twice
        self.assertEqual(used, [r['usedMb'] for r in self.m.read_history(self.state)[0]])
        self.assertEqual(used[-1], 200)
        self.assertGreater(len(calls), 2)                   # it started again

    def test_a_rotation_held_by_another_writer_is_skipped_not_waited_for(self):
        import fcntl
        self.piece(1024)
        os.makedirs(self.state)
        fd = os.open(os.path.join(self.state, 'measured.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        start = time.monotonic()
        for i in range(30):
            self.add(rec('node-tests', i + 1))
        self.assertLess(time.monotonic() - start, 5)
        self.assertFalse(os.path.exists(self.history + '.1'))
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.add(rec('node-tests', 31))
        self.assertTrue(os.path.exists(self.history + '.1'))


class Amount(Base):
    def cfg(self, **over):
        return dict(self.m.load_kinds(self.kinds), **over)

    def test_the_highest_run_plus_margin_rounded_up(self):
        runs = [rec('gradle-build', u) for u in (400, 420, 450, 500, 520, 530, 560, 600, 610, 900)]
        mb, how = self.m.amount('gradle-build', self.cfg(), runs)
        self.assertEqual(mb, 1152)                 # highest 900; x 1.25 = 1125; up to 128 -> 1152
        self.assertIn('highest need 900 MB of 10 runs (0 stopped) + 25%', how)

    def test_the_floor_is_the_fallback_unless_the_kinds_file_lowers_it(self):
        self.assertEqual(self.m.amount('node-tests', self.cfg(), [rec('node-tests', 300)] * 5)[0], 1536)
        mb, how = self.m.amount('gradle-build', self.cfg(), [rec('gradle-build', 1100)] * 5)
        self.assertEqual(mb, 1408)                 # minMb 256 in the kinds file: below its fallback 3072
        self.assertIn('floor 256 MB', how)
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), [rec('gradle-build', 1)] * 5)[0], 256)

    def test_a_few_tiny_or_mis_tagged_runs_never_pull_a_kind_below_its_floor(self):
        cfg = self.write_kinds(dict(KINDS, kinds={'gradle-build': {'fallbackMb': 3072, 'minMb': 2048},
                                                  'test-run': {'fallbackMb': 2048}}), 'f.json')
        cfg = self.m.load_kinds(cfg)
        self.assertEqual(self.m.amount('gradle-build', cfg, [rec('gradle-build', 1)] * 10)[0], 2048)
        mb, how = self.m.amount('test-run', cfg, [rec('test-run', 1)] * 10)     # no minMb: the floor is the fallback
        self.assertEqual(mb, 2048)
        self.assertIn('floor 2048 MB', how)

    def test_stopped_runs_count_and_are_often_the_biggest(self):
        runs = [rec('gradle-build', 5000, end='stopped')] * 4 + [rec('gradle-build', 100)] * 5
        for order in (runs, runs[::-1]):
            mb, how = self.m.amount('gradle-build', self.cfg(), order)
            self.assertGreaterEqual(mb, 5000 * 1.25)
            self.assertEqual(mb, 6272)
            self.assertIn('(4 stopped)', how)

    def test_fifty_runs_with_two_big_ones_never_drop_the_big_ones(self):
        runs = [rec('gradle-build', 300)] * 48 + [rec('gradle-build', 4000)] * 2
        for order in (runs, runs[::-1], runs[:20] + runs[-2:] + runs[20:48]):
            self.assertEqual(self.m.amount('gradle-build', self.cfg(recentRuns=50), order)[0], 5120)

    def test_too_few_runs_never_ask_below_the_fallback_but_a_big_run_raises_it(self):
        mb, how = self.m.amount('gradle-build', self.cfg(), [rec('gradle-build', 300)] * 2)
        self.assertEqual(mb, 3072)
        self.assertIn('fallback 3072 MB until 3 runs', how)
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), [rec('gradle-build', 5000, end='stopped')])[0],
                         6272)
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), [])[0], 3072)

    def test_other_kinds_do_not_count(self):
        runs = [rec('node-tests', 300)] * 2 + [rec('gradle-build', 9000)] * 5
        self.assertEqual(self.m.amount('node-tests', self.cfg(), runs)[0], 1536)

    def test_only_the_recent_runs_count(self):
        runs = [rec('gradle-build', 5000)] * 20 + [rec('gradle-build', 400)] * 10
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), runs)[0], 512)

    def test_capped_at_max_mb(self):
        mb, how = self.m.amount('node-tests', self.cfg(), [rec('node-tests', 99999)] * 5)
        self.assertEqual(mb, 3072)                 # default cap: 2 x fallbackMb
        self.assertIn('capped', how)
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), [rec('gradle-build', 99999)] * 5)[0], 8192)

    def test_an_agent_kind_never_asks_below_its_fallback(self):
        mb, how = self.m.amount('node-tests', self.cfg(), [rec('node-tests', 10)] * 10)
        self.assertEqual(mb, 1536)
        self.assertIn('an agent start', how)
        self.assertEqual(self.m.amount('node-tests', self.cfg(), [rec('node-tests', 2000)] * 10)[0], 2560)
        bad = self.write_kinds(dict(KINDS, kinds={'x': {'fallbackMb': 1536, 'agent': True, 'minMb': 512}}), 'a.json')
        with self.assertRaisesRegex(self.m.Refused, 'agent kind'):
            self.m.load_kinds(bad)

    def test_a_kind_that_is_never_measured_says_so(self):
        mb, how = self.m.amount('review', self.cfg(), [rec('review', 9000)] * 10)
        self.assertEqual(mb, 1024)
        self.assertIn('not measured', how)

    def test_the_default_figure_is_the_need_that_counts_spikes(self):
        runs = [rec('gradle-build', used=300, peak=2500, need=1800)] * 5
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), runs)[0], 2304)      # need 1800 x 1.25
        self.assertEqual(self.m.amount('gradle-build', self.cfg(measure='used'), runs)[0], 384)
        self.assertEqual(self.m.amount('gradle-build', self.cfg(measure='peak'), runs)[0], 3200)
        old = [rec('gradle-build', used=300, peak=2500, need=None)] * 5       # no needMb: the higher of the two
        self.assertEqual(self.m.amount('gradle-build', self.cfg(), old)[0], 3200)

    def test_kinds_file_rules(self):
        bad = [
            ('missing', None),
            ('not json', '{'),
            ('unknown top key', dict(KINDS, persentile=90)),
            ('percentile is gone', dict(KINDS, percentile=95)),
            ('unknown kind key', dict(KINDS, kinds={'x': {'fallbackMb': 512, 'fallback': 1}})),
            ('no fallback', dict(KINDS, kinds={'x': {}})),
            ('fallback 0', dict(KINDS, kinds={'x': {'fallbackMb': 0}})),
            ('kind of digits', dict(KINDS, kinds={'1536': {'fallbackMb': 512}})),
            ('max below fallback', dict(KINDS, kinds={'x': {'fallbackMb': 512, 'maxMb': 256}})),
            ('floor above fallback', dict(KINDS, kinds={'x': {'fallbackMb': 512, 'minMb': 1024}})),
            ('floor too low', dict(KINDS, kinds={'x': {'fallbackMb': 512, 'minMb': 1}})),
            ('agent not a bool', dict(KINDS, kinds={'x': {'fallbackMb': 512, 'agent': 1}})),
            ('window too big', dict(KINDS, recentRuns=100000)),
            ('newer version', dict(KINDS, version=2)),
            ('bool for int', dict(KINDS, minRuns=True)),
            ('measure', dict(KINDS, measure='rss')),
            ('no kinds', dict(KINDS, kinds={})),
        ]
        for name, data in bad:
            with self.subTest(name):
                path = os.path.join(self.dir, 'nope.json') if data is None else self.write_kinds(data, 'bad.json')
                with self.assertRaises(self.m.Refused):
                    self.m.load_kinds(path)

    def test_kinds_inside_a_project_config(self):
        path = self.write_kinds({'repository': 'x/y', 'capacity': KINDS}, 'project.json')
        self.assertEqual(sorted(self.m.load_kinds(path)['kinds']), ['gradle-build', 'node-tests', 'review'])

    def test_the_example_kinds_file_loads(self):
        cfg = self.m.load_kinds(os.path.join(KIT, 'capacity-kinds.example.json'))
        for name, k in cfg['kinds'].items():
            with self.subTest(name):
                self.assertEqual(k['minMb'] if k['agent'] else k['fallbackMb'], k['fallbackMb'])


class Capacity(Base):
    def test_a_plain_number_no_argument_or_an_empty_one_are_passed_on_unchanged(self):
        self.write_kinds('{ broken')            # a whole number never needs the kinds file
        for args in (['1536'], [], ['3072', 'extra'], ['0'], ['']):
            r = self.capacity(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls_made(), ['1536|front=1 kind=', '|front=1 kind=', '3072|extra|front=1 kind=',
                                             '0|front=1 kind=', '|front=1 kind='])
        # '' reaches the check as one empty argument, so a check's own default (`${1:-3072}`) still applies
        with open(self.check, 'w') as f:
            f.write('#!/bin/sh\necho "args=$# need=${1:-3072}"\n')
        self.assertEqual([self.capacity(*a).stdout for a in ([''], [])], ['args=1 need=3072\n', 'args=0 need=3072\n'])

    def test_heavy_state_dir_in_the_callers_environment_never_picks_the_history(self):
        fake_home = os.path.join(self.dir, 'home')
        real_dir = os.path.join(fake_home, '.local', 'state', 'heavy')
        for _ in range(5):
            self.m.append(real_dir, rec('gradle-build', 5000))
            self.m.append(self.state, rec('gradle-build', 10))          # a test history that leaked
        real_home = self.m.home
        self.m.home = lambda: fake_home
        self.addCleanup(setattr, self.m, 'home', real_home)
        got = []
        os.environ['HEAVY_STATE_DIR'] = self.state          # in heavy's own environment too, as a leak would be
        self.addCleanup(os.environ.pop, 'HEAVY_STATE_DIR', None)
        rc = self.m.capacity_main(['--kinds', self.kinds, '--check', self.check, '--', 'gradle-build'],
                                  environ={'HEAVY_STATE_DIR': self.state},
                                  execv=lambda path, argv, env: got.append(argv[1:]))
        self.assertEqual((rc, got), (0, [['6272']]))
        self.assertEqual(self.m.front_dir({}), real_dir)

    def test_a_kind_becomes_its_measured_amount(self):
        self.add(*[rec('gradle-build', 700)] * 5)
        r = self.capacity('gradle-build')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, 'available=9999MB need=896MB\n')      # stdout is the check's alone
        self.assertEqual(self.calls_made(), ['896|front=1 kind=gradle-build'])

    def test_a_kind_without_history_gets_its_fallback(self):
        r = self.capacity('--', 'gradle-build')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls_made(), ['3072|front=1 kind=gradle-build'])

    def test_the_checks_exit_code_is_heavys(self):
        r = self.capacity('review', env={'CHECK_EXIT': '1'})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.calls_made(), ['1024|front=1 kind=review'])

    def test_refusals_never_run_the_check(self):
        cases = [
            (['node-test'], {}, None),                       # a typo of a kind
            (['Node-Tests'], {}, None),                      # neither a number nor a kind
            (['node-tests'], {}, self.write_kinds('{', 'broken.json')),
            (['node-tests'], {'HEAVY_CAPACITY_FRONT': '1'}, None),     # the check calls the front again
            (['--state-dir', 'relative', '--', 'node-tests'], {}, None),
        ]
        for args, env, kinds in cases:
            with self.subTest(args=args, env=env, kinds=kinds):
                r = self.capacity(*args, env=env, kinds=kinds)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn('heavy: capacity:', r.stderr)
                self.assertEqual(r.stdout, '')
        self.assertEqual(self.calls_made(), [])

    def test_a_check_that_is_not_an_absolute_program_is_refused(self):
        for check in ('check', os.path.join(self.dir, 'missing'), self.kinds):
            with self.subTest(check=check):
                r = subprocess.run([sys.executable, '-I', '-B', HEAVY, 'capacity', '--kinds', self.kinds, '--check',
                                    check, '1536'], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 2)

    def test_show_lists_each_kind_and_how(self):
        self.add(*[rec('gradle-build', 700)] * 5)
        base = [sys.executable, '-I', '-B', HEAVY, 'capacity', '--kinds', self.kinds, '--state-dir', self.state, '--show']
        r = subprocess.run(base + ['--json'], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        kinds = json.loads(r.stdout)['kinds']
        self.assertEqual({k: v['mb'] for k, v in kinds.items()},
                         {'node-tests': 1536, 'gradle-build': 896, 'review': 1024})
        r = subprocess.run(base + ['gradle-build'], capture_output=True, text=True, timeout=60)
        self.assertRegex(r.stdout, r'^gradle-build +896 MB  highest need 700 MB of 5 runs')
        self.assertEqual(self.calls_made(), [])

    def test_help(self):
        r = subprocess.run([sys.executable, '-I', '-B', HEAVY, 'capacity', '--help'], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn('usage: heavy capacity', r.stdout)


class FakeBox:
    def __init__(self, root):
        self.root, self.refreshed = root, 0

    def folder(self, scope=None):
        return os.path.join(self.root, scope) if scope else self.root

    def refresh(self):
        self.refreshed += 1


class FakeInner:
    interval = 3
    peak = 0

    def __init__(self):
        self.calls = []

    def sample(self):
        self.calls.append('sample')

    def record(self, wait=None):
        self.calls.append('record')

    def record_soon(self):
        self.calls.append('record_soon')


class Recording(Base):
    """The Measurer heavy runs while a job runs, on a fake scope folder."""

    def scope(self, used_mb, peak_mb, current_mb=None):
        folder = os.path.join(self.dir, 'cg', 'heavy-job-1.scope')
        os.makedirs(folder, exist_ok=True)
        for name, value in (('memory.peak', peak_mb), ('memory.current', used_mb if current_mb is None else
                                                                          current_mb), ('used', used_mb)):
            with open(os.path.join(folder, name), 'w') as f:
                f.write(f'{value * MB}\n')
        return folder

    def measurer(self, inner=None, kind='node-tests'):
        def used_of(folder):
            try:
                with open(os.path.join(folder, 'used')) as f:
                    return int(f.read())
            except OSError:
                return None
        return self.m.Measurer(FakeBox(os.path.join(self.dir, 'cg')), 'heavy-job-1.scope', kind, self.state,
                               used_of, inner=inner, out=lambda msg: self.notes.append(msg))

    def setUp(self):
        super().setUp()
        self.notes = []

    def test_a_run_records_its_highest_used_and_the_kernels_peak(self):
        m = self.measurer()
        self.assertEqual(m.interval, self.m.FIRST_LOOK)       # looks often until the scope is seen
        m.sample()                                             # no scope yet
        self.scope(100, 150)
        m.sample()
        self.assertEqual(m.interval, self.m.SAMPLE_SECONDS)
        self.scope(400, 450)
        m.sample()
        self.scope(200, 450)
        m.sample()
        m.record()
        m.record()                                             # once only
        records, _ = self.m.read_history(self.state)
        self.assertEqual([(r['kind'], r['usedMb'], r['peakMb'], r['end']) for r in records],
                         [('node-tests', 400, 450, 'exited')])
        self.assertEqual(records[0]['needMb'], 450)  # when the peak rose: used 400 + (450 - 400)

    def test_dropping_cache_does_not_turn_an_old_peak_into_a_spike(self):
        inner = FakeInner()
        m = self.measurer(inner)
        self.scope(300, 5000, current_mb=5000)
        m.sample()
        self.scope(390, 5000, current_mb=390)  # cache gone, more held, same high-water mark
        m.sample()
        self.scope(200, 5000)
        m.record()
        records, _ = self.m.read_history(self.state)
        self.assertEqual([(r['usedMb'], r['peakMb'], r['needMb']) for r in records], [(390, 5000, 390)])
        self.assertEqual(inner.peak, 390 * MB)

    def test_cache_alone_does_not_fall_back_to_the_raw_peak(self):
        m = self.measurer()
        self.scope(0, 5000, current_mb=5000)
        m.sample()
        m.record()
        records, _ = self.m.read_history(self.state)
        self.assertEqual(records[0]['needMb'], 1)  # smallest positive amount in the history

    def test_a_new_high_without_a_matching_sample_keeps_the_whole_spike(self):
        m = self.measurer()
        folder = self.scope(100, 100)
        m.sample()
        self.scope(100, 900)
        os.unlink(os.path.join(folder, 'used'))
        m.record()
        records, _ = self.m.read_history(self.state)
        self.assertEqual(records[0]['needMb'], 900)

    def test_the_peak_seen_while_the_scope_lived_is_kept_after_it_is_gone(self):
        m = self.measurer()
        folder = self.scope(100, 300)
        m.sample()
        self.scope(150, 900, current_mb=250)    # a spike between two looks: the kernel's high-water mark keeps it
        m.sample()
        self.scope(120, 900)                    # dropping the cache cannot change the spike we already counted
        m.sample()
        shutil.rmtree(folder)                   # the scope is gone when heavy records: its files fail (ENODEV)
        real = self.m._read_int
        self.m._read_int = lambda fd: None
        self.addCleanup(setattr, self.m, '_read_int', real)
        m.sample()
        m.record()
        records, _ = self.m.read_history(self.state)
        self.assertEqual([(r['usedMb'], r['peakMb']) for r in records], [(150, 900)])
        # the need counts the spike, less only the file cache it holds now: used 150 + (peak 900 - current 250)
        self.assertEqual(records[0]['needMb'], 800)
        self.assertEqual(self.m.amount('gradle-build', self.m.load_kinds(self.kinds),
                                       [dict(r, kind='gradle-build') for r in records] * 5)[0], 1024)

    def test_a_stopped_run_is_recorded_as_stopped_and_counts(self):
        m = self.measurer(kind='gradle-build')
        self.scope(5000, 5000)
        m.sample()
        m.status = signal.SIGTERM               # the wait status of a command that died of TERM
        m.record_soon()
        self.add(*[rec('gradle-build', 100)] * 5)
        records, _ = self.m.read_history(self.state)
        self.assertEqual([(r['end'], r['code']) for r in records[:1]], [('stopped', -signal.SIGTERM)])
        self.assertEqual(self.m.amount('gradle-build', self.m.load_kinds(self.kinds), records)[0], 6272)

    def test_the_exit_code_is_recorded(self):
        for status, code in ((0, 0), (3 << 8, 3), (signal.SIGKILL, -signal.SIGKILL), (None, None)):
            with self.subTest(code=code):
                shutil.rmtree(self.state, True)
                m = self.measurer()
                self.scope(100, 100)
                m.sample()
                m.status = status
                m.record()
                self.assertEqual([r['code'] for r in self.m.read_history(self.state)[0]], [code])

    def test_a_record_says_whose_it_is_and_when_the_job_was_near_its_peak(self):
        clock, holds = [0.0], [0]
        folder = self.scope(100, 120)
        m = self.measurer()
        m.start, m.monotonic, m.containers = 0.0, lambda: clock[0], lambda: holds[0] * MB
        m.row = {'id': 'abc', 'step': 'unit', 'kind': 'never replaces the kind'}
        for at, used, outside in ((1, 100, 0), (20, 940, 0), (30, 600, 380), (40, 1000, 0), (50, 300, 0)):
            clock[0], holds[0] = at, outside
            self.scope(used, 1000)
            with open(os.path.join(folder, 'cpu.stat'), 'w') as f:
                f.write(f'usage_usec {at * 100000}\nuser_usec 1\n')
            m.sample()
        m.ended(5.5, True)                                      # the kernel's figure is the higher one
        self.scope(7, 1000)                                     # what a leftover holds is not the job's end
        m.sample()
        m.record_soon()
        with open(self.history) as f:
            row = json.loads(f.read())
        self.assertEqual({k: row.get(k) for k in ('id', 'step', 'kind', 'gaveWay', 'peakAtS', 'endMb', 'cpuS',
                                                  'containersMb', 'mostMb', 'usedMb', 'end')},
                         {'id': 'abc', 'step': 'unit', 'kind': 'node-tests', 'gaveWay': True, 'peakAtS': 30,
                          'endMb': 300, 'cpuS': 5.5, 'containersMb': 380, 'mostMb': 1000, 'usedMb': 1000,
                          'end': 'stopped'})
        self.assertEqual(len(self.m.read_history(self.state)[0]), 1)

    def test_limit_uses_successful_peaks_from_before_this_start_and_separates_checkouts(self):
        def run(checkout, need, status=0):
            with mock.patch.object(self.m, 'checkout_id', return_value=checkout):
                m = self.measurer()
                self.assertEqual(m.plan_limit(), [])
                self.scope(need, need + 600, need + 600)
                m.sample()
                m.status = status
                m.record()
                return self.m.read_history(self.state)[0][-1]['softLimit']

        for _ in range(5):   # old need can include dropped file cache
            self.m.append(self.state, rec('node-tests', 90, 9000, need=9000))
        for status in (None, 9, 256):
            self.assertIsNone(run('tree', 3000, status)['limitMb'])
        for i in range(5):
            first = run(str(i), 500 + i)
            self.assertEqual((first['group'], first['runs'], first['limitMb']), ('first', i, None))
        self.assertEqual(run('tree', 690), {'mode': 'shadow', 'checkout': 'tree', 'group': 'first', 'runs': 5,
                                           'limitMb': 654, 'over': True, 'overMb': 36})
        for i in range(20):
            self.assertEqual(run('tree', 100 if i else 900)['runs'], i)
        repeat = run('tree', 250)
        self.assertEqual((repeat['group'], repeat['limitMb'], repeat['over'], repeat['overMb']),
                         ('repeat', 250, False, 0))

    def test_each_stalled_scope_lifts_its_own_limit_and_retries_a_failed_lift(self):
        for _ in range(5):
            self.m.append(self.state, dict(rec('node-tests', 200, 200, need=200), softLimit={'group': 'untracked'}))
        a, b, shadow = self.measurer(), self.measurer(), self.measurer()
        b.scope = 'heavy-job-2.scope'
        with mock.patch.object(self.m, 'checkout_id', return_value=None):
            for m in (a, b):
                self.assertEqual(m.plan_limit('/bin/systemctl'), ['-p', f'MemoryHigh={350 * MB}'])
            self.assertEqual(shadow.plan_limit(), [])
        folder = self.scope(200, 350, 350)
        shutil.copytree(folder, b.box.folder(b.scope))

        def pressure(m, high, full):
            for name, line in [('events', f'high {high}'), ('pressure', f'full avg10=0.00 total={full}')]:
                with open(os.path.join(m.box.folder(m.scope), 'memory.' + name), 'w') as f:
                    f.write(line + '\n')

        with mock.patch.object(subprocess, 'run', side_effect=[OSError('busy'), None, None]) as ctl:
            pressure(a, 0, 90000)   # unrelated pressure
            pressure(b, 5, 1000)    # a high event alone
            a.sample()
            b.sample()
            ctl.assert_not_called()
            for m in (a, b, shadow):
                pressure(m, 10, 61000)
                m.sample()
            self.assertEqual(ctl.call_count, 2)
            for m in (a, b, shadow):
                m.sample()
                m.sample()
                m.record()
            self.assertEqual([c.args[0] for c in ctl.call_args_list],
                             [['/bin/systemctl', '--user', 'set-property', '--runtime', scope, 'MemoryHigh=infinity']
                              for scope in (a.scope, b.scope, a.scope)])
        events = [r['softLimit'] for r in self.m.read_history(self.state)[0][-3:]]
        self.assertEqual(events[0]['liftFailures'], 1)
        self.assertEqual([e.get('liftReason') for e in events], ['stall', 'stall', None])
        self.assertTrue(all('liftedAtS' in e for e in events[:2]))

    def test_the_names_in_a_row_are_never_a_path_or_an_address(self):
        hist, top = self.m.hist, os.path.join(self.dir, 'checkout')
        git = os.path.join(top, '.git')
        os.makedirs(os.path.join(git, 'refs', 'heads', 'fix'))
        self.assertEqual(hist.repository(self.dir), (None, None))

        def put(name, text):
            with open(os.path.join(top, name), 'w') as f:
                f.write(text)
        put('.git/HEAD', 'ref: refs/heads/fix/one\n')
        self.assertEqual(hist.repository(top), ('checkout', None))          # no remote, no commit yet
        put('.git/config', '[remote "origin"]\n\turl = https://user:secret@host.example/owner/project.git\n')
        put('.git/packed-refs', f'# pack-refs\n{"b" * 40} refs/heads/fix/one\n')
        self.assertEqual(hist.repository(top), ('project', 'b' * 40))
        put('.git/refs/heads/fix/one', 'c' * 40 + '\n')
        self.assertEqual(hist.repository(top), ('project', 'c' * 40))
        tree = os.path.join(self.dir, 'tree')                                # a linked worktree
        os.makedirs(os.path.join(git, 'worktrees', 'tree'))
        os.makedirs(os.path.join(tree, 'src'))
        put('.git/worktrees/tree/HEAD', 'd' * 40 + '\n')
        put('.git/worktrees/tree/commondir', '../..\n')
        with open(os.path.join(tree, '.git'), 'w') as f:
            f.write(f'gitdir: {git}/worktrees/tree\n')
        self.assertEqual(hist.repository(os.path.join(tree, 'src')), ('project', 'd' * 40))
        self.assertNotEqual(self.m.checkout_id(top), self.m.checkout_id(tree))
        self.assertEqual(self.m.checkout_id(tree), self.m.checkout_id(os.path.join(tree, 'src')))
        put('.git/config', '[remote "origin"]\n\turl = https://token@host.example\n')
        self.assertIsNone(hist.repository(top)[0])

    def test_a_job_never_seen_records_nothing(self):
        m = self.measurer()
        m.sample()
        m.record()
        self.assertFalse(os.path.exists(self.history))

    def test_a_job_killed_before_it_records_leaves_the_history_as_it_was(self):
        self.add(*[rec('node-tests', 500)] * 5)
        before = self.read_bytes()
        folder = self.scope(800, 900)
        code = (f'import importlib.machinery, importlib.util, os, signal\n'
                f'l = importlib.machinery.SourceFileLoader("hm", {MEASURE!r})\n'
                f's = importlib.util.spec_from_loader("hm", l); m = importlib.util.module_from_spec(s); l.exec_module(m)\n'
                f'class B:\n    def folder(self, s=None): return {folder!r}\n    def refresh(self): pass\n'
                f'x = m.Measurer(B(), "s", "node-tests", {self.state!r}, lambda f: 5 << 30)\n'
                f'x.sample()\nos.kill(os.getpid(), signal.SIGKILL)\n')
        p = subprocess.run([sys.executable, '-I', '-c', code], timeout=30)
        self.assertEqual(p.returncode, -signal.SIGKILL)
        self.assertEqual(self.read_bytes(), before)
        self.assertEqual(len(self.m.read_history(self.state)[0]), 5)

    def test_a_failed_write_is_a_note_not_a_failed_job(self):
        os.makedirs(self.history)               # cannot append
        m = self.measurer()
        self.scope(100, 100)
        m.sample()
        m.record()
        self.assertEqual(len(self.notes), 1)
        self.assertIn('could not record the memory of node-tests', self.notes[0])

    def test_a_queued_job_still_feeds_the_queue(self):
        inner = FakeInner()
        m = self.measurer(inner)
        self.scope(100, 100)
        m.sample()
        self.assertEqual(m.interval, self.m.SAMPLE_SECONDS)
        m.record()
        self.assertEqual(inner.calls, ['sample', 'record'])
        inner2 = FakeInner()
        m2 = self.measurer(inner2)
        m2.record_soon()
        self.assertEqual(inner2.calls, ['record_soon'])

    def test_the_queue_gets_the_commands_exit_status(self):
        # heavy sets the status on the outer sampler; the queue's own one learns a step only from a run that exited 0
        for how in ('record', 'record_soon'):
            with self.subTest(how=how):
                inner = FakeInner()
                inner.status = None
                m = self.measurer(inner)
                m.status = 1 << 8
                getattr(m, how)()
                self.assertEqual(inner.status, 1 << 8)

    def test_heavy_takes_measure_alone_or_with_kind(self):
        heavy = load('heavy_bin', HEAVY)
        self.assertEqual(heavy.job_options(['--measure', 'node-tests', 'npm', 'test']),
                         ({'kind': None, 'mb': None, 'wait': float('inf'), 'measure': 'node-tests'}, ['npm', 'test']))
        self.assertEqual(heavy.job_options(['--kind', 'gradle-build', '--measure=gb', '--', 'x'])[0]['measure'], 'gb')
        self.assertEqual(heavy.job_options(['--measure', 'k', '--mb', '512', 'x'])[0], 'usage')    # --mb needs --kind
        self.assertEqual(heavy.job_options(['--measure', 'k'])[0], 'usage')
        self.assertEqual(heavy.job_options(['npm', 'test']), (None, ['npm', 'test']))

    def test_legacy_stored_kind_names_keep_history_and_kinds_valid(self):
        # Stored history and kinds files with legacy trailing-dot names (e.g. "build.") must stay readable
        # so an upgrade never discards history for valid kinds.
        with tempfile.TemporaryDirectory() as d:
            hist = os.path.join(d, self.m.HISTORY)
            lines = ([json.dumps({'v': 1, 'kind': 'build.', 'usedMb': 500, 'peakMb': 500, 'needMb': 500,
                                  'end': 'exited', 'code': 0})] * 2
                     + [json.dumps({'v': 1, 'kind': 'test', 'usedMb': 800, 'peakMb': 800, 'needMb': 800,
                                    'end': 'exited', 'code': 0})] * 8)
            with open(hist, 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines) + '\n')
            records, note = self.m.read_history(d)
            self.assertIsNotNone(records, note)
            self.assertIsNone(note)
            self.assertEqual(len(records), 10)
            kinds_path = os.path.join(d, 'kinds.json')
            with open(kinds_path, 'w', encoding='utf-8') as f:
                json.dump({'version': 1, 'kinds': {'build.': {'fallbackMb': 1024}, 'test': {'fallbackMb': 1024}}}, f)
            cfg = self.m.load_kinds(kinds_path)
            self.assertIn('build.', cfg['kinds'])
            self.assertIn('test', cfg['kinds'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
