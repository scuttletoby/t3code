"""t3-golive copy (the practice stop), its guard and the restore primitive, on a fake machine
(tests/golive_fixture.py): the service manager is faked (stop kills a fake server, start spawns a new one), the T3
home is a temp folder, hooks and the quiet command are stub scripts. Nothing here stops, starts or reads a real T3.
python3 -I -B fork-kit/golive/tests/copy.test.py"""
import contextlib, errno, hashlib, io, itertools, json, os, shutil, signal, sqlite3, struct, subprocess, sys, tempfile
import threading, time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import golive_fixture as fx  # noqa: E402
from golive import barrier, check, coldcopy, config, dbcopy, journal, live, osadapter, pause, strays  # noqa: E402

# A stub command: appends ["<name>", <env facts>] to the shared call log, then exits with the next code from
# <name>.codes (one per line; the last one repeats; none: 0).
STUB = '''#!{python} -I
import json, os, sys
root, name = {root!r}, {name!r}
with open(os.path.join(root, 'fake-adapter-calls.jsonl'), 'a') as f:
    f.write(json.dumps([name, os.environ.get('T3CODE_AUTO_UPDATE_CURRENT_VERSION'),
                        os.environ.get('T3CODE_AUTO_UPDATE_TARGET_VERSION'), os.getcwd()]) + '\\n')
codes = os.path.join(root, name + '.codes')
try:
    with open(codes) as f:
        lines = f.read().split()
except FileNotFoundError:
    lines = []
code = int(lines[0]) if lines else 0
if len(lines) > 1:
    with open(codes, 'w') as f:
        f.write('\\n'.join(lines[1:]))
print(name + ' says ' + str(code))
sys.exit(code)
'''

HOLD_OWNER = '''import sqlite3, sys, time
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute('BEGIN EXCLUSIVE')
print('ready', flush=True)
time.sleep(60)
'''

# A copy run in its own process, SIGKILLed where `setup` says (it sets on[<adapter call>] = kill, or wraps a function).
KILLED = '''import os, sys
sys.path[:0] = {paths!r}
import golive_fixture as fx
from golive import coldcopy, config, osadapter, strays
config.MACHINE_FILE, config.MACHINE_OWNER = {machine!r}, os.getuid()
osadapter.SYSTEMCTL, osadapter.CGROUP_FILE = {systemctl!r}, {cgroup!r}
strays.NET_TCP = {net_tcp!r}  # the fixture's: never this machine's own SSH tunnels
coldcopy.QUIET_GAP, coldcopy.POLL = 0, 0.01


def kill(*args):
    os.kill(os.getpid(), 9)


on = {{}}
{setup}
adapter = fx.FakeAdapter({root!r}, None, on=on)
coldcopy.run_copy(config.load(), adapter, say=lambda line: None)
'''

# Commits rows into a WAL-mode database and exits without closing it: the commits stay in the -wal, not
# checkpointed into the database file, as a server stopped without a checkpoint leaves them.
WAL_WRITER = '''import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute('PRAGMA journal_mode=WAL')
c.execute('PRAGMA wal_autocheckpoint=0')
c.execute('CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, body TEXT)')
for i in range(int(sys.argv[2])):
    c.execute('INSERT INTO t (body) VALUES (?)', ('row %d ' % i * 40,))
if sys.argv[3] == 'checkpoint':
    c.close()
else:
    os._exit(0)
'''
NEWER = '0.1.10'


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


class CopyBase(unittest.TestCase):
    def setUp(self):
        self.m = fx.Machine()
        self.addCleanup(self.m.close)
        self.m.standard()
        for name in ('quiet', 'pre', 'post'):
            self.m.write(f'bin/{name}', STUB.format(python=sys.executable, root=self.m.root, name=name), mode=0o755)
        self.configure()
        # More of a real home: logs, the ownership lock, a stale -shm, folders, a link.
        self.m.write('home/userdata/logs/server.log', 'log line\n')
        self.m.write('home/userdata/statev2.sqlite-shm', b's' * 64)
        self.m.write('home/userdata/attachments/a1/photo.png', b'\x89PNG' + b'p' * 300, mode=0o600)
        os.symlink('a1/photo.png', self.m.path('home/userdata/attachments/latest'))
        self.adapter = fx.FakeAdapter(self.m.root, self.m)
        patcher = mock.patch.multiple(coldcopy, QUIET_GAP=0, POLL=0.01, STOP_WAIT=3, START_WAIT=5, GUARD_WAIT=0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.said = []

    def configure(self, **over):
        values = {'targetVersion': fx.TARGET, 'quietCommand': self.m.path('bin/quiet'),
                  'preHooks': [self.m.path('bin/pre')], 'postHooks': [self.m.path('bin/post')], **over}
        self.m.config(**values)

    def codes(self, name, *codes):
        self.m.write(f'{name}.codes', '\n'.join(str(c) for c in codes))

    def copy(self, owner_says_go=False):
        return coldcopy.run_copy(config.load(), self.adapter, owner_says_go, say=self.said.append)

    def calls(self):
        return [c[0] for c in self.m.calls('fake-adapter-calls.jsonl')]

    def distinct_stamps(self):
        """For the whole test: each _stamp() is a new second, so copies made in the same real second never share a
        folder name (a copy correctly refuses a name that exists)."""
        stamps = (f'20990101T{i // 3600:02d}{i // 60 % 60:02d}{i % 60:02d}Z' for i in itertools.count())
        patcher = mock.patch.object(coldcopy, '_stamp', side_effect=lambda: next(stamps))
        patcher.start()
        self.addCleanup(patcher.stop)

    def last_run(self):
        return journal.read(self.m.state)[0][-1]

    def steps(self, run=None):
        return [(s['step'], s['phase']) for s in (run or self.last_run())['steps']]

    def copies(self):
        return sorted(os.listdir(self.m.backups))

    def updater(self, version=NEWER):
        """What the auto-updater does: installs a newer build, names it in the service state, restarts T3 on it."""
        self.install(version)
        self.m.spawn_server(version)

    def install(self, version=NEWER):
        with open(shutil.which('sleep', path='/usr/bin:/bin'), 'rb') as f:
            self.m.write(f'home/runtime/versions/{version}/t3', f.read(), mode=0o755)
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': version}))

    def killed(self, setup):
        """Run a copy in its own process, SIGKILLed where setup says; returns its run from the journal."""
        code = KILLED.format(paths=[os.path.join(fx.KIT, 'lib'), fx.COMMON, os.path.dirname(os.path.abspath(__file__))],
                             machine=config.MACHINE_FILE, systemctl=osadapter.SYSTEMCTL,
                             cgroup=osadapter.CGROUP_FILE, net_tcp=strays.NET_TCP, root=self.m.root, setup=setup)
        p = subprocess.run([sys.executable, '-I', '-B', '-c', code], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(p.returncode, -signal.SIGKILL, p.stderr)
        run = self.last_run()
        self.assertIsNone(run['end'])
        return run

    def assert_t3_runs_again(self, old_pid):
        svc = self.adapter.service()
        self.assertTrue(svc['active'])
        server = live.live_server(self.m.home, svc['mainPid'])
        self.assertNotEqual(server['pid'], old_pid)
        self.assertEqual(server['version'], fx.LIVE)


class Copy(CopyBase):
    def test_the_practice_stop_copies_reads_back_writes_the_manifest_last_and_starts_t3_again(self):
        userdata = self.m.path('home/userdata')
        before = {n: sha(os.path.join(userdata, n)) for n in ('statev2.sqlite', 'statev2.sqlite-wal',
                                                               'settings.json')}
        old_pid = self.m.server.pid
        result = self.copy()

        [name] = self.copies()
        dest = os.path.join(self.m.backups, name)
        self.assertEqual(result['copy'], dest)
        self.assertTrue(name.startswith('t3-copy-') and name.endswith(f'-{fx.LIVE}'), name)
        self.assertEqual(os.stat(dest).st_mode & 0o777, 0o700)
        m = coldcopy.read_manifest(dest)
        self.assertEqual((m['liveVersion'], m['home'], m['complete']), (fx.LIVE, self.m.home, True))
        files = {e['path']: e for e in m['files']}
        for n, digest in before.items():
            self.assertEqual(files[n]['sha256'], digest, n)
            self.assertEqual(sha(os.path.join(dest, 'userdata', n)), digest, n)
            self.assertEqual(sha(os.path.join(userdata, n)), digest, f'the copy changed the home: {n}')
        # Left out: logs, runtime record, ownership lock, -shm, and non-rollback folders/files (providers, attachments,
        # render tests, caches, legacy V1 database).
        for n in ('logs', 'logs/server.log', 'server-runtime.json', 'server-owner.sqlite', 'statev2.sqlite-shm',
                  'attachments', 'attachments/a1/photo.png', 'attachments/latest'):
            self.assertNotIn(n, files)
            self.assertFalse(os.path.lexists(os.path.join(dest, 'userdata', n)), n)
        self.assertEqual(coldcopy.verify_copy(dest)['liveVersion'], fx.LIVE)
        self.assertFalse(os.path.exists(os.path.join(dest, '.manifest.json.tmp')))

        # Order: quiet twice, guard armed, pre hooks, quiet again, stop, start, post hooks.
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached', 'pre', 'quiet', 'stop', 'start', 'post'])
        [guard] = [c for c in self.m.calls('fake-adapter-calls.jsonl') if c[0] == 'run_detached']
        self.assertEqual(guard[2], [coldcopy.KIT_BIN, 'guard', '--run', self.last_run()['id']])
        self.assertTrue(os.access(coldcopy.KIT_BIN, os.X_OK))
        # The quiet command got the fork setting's contract: both versions, the home as its folder.
        quiet = [c for c in self.m.calls('fake-adapter-calls.jsonl') if c[0] == 'quiet']
        self.assertEqual(quiet[0][1:], [fx.LIVE, fx.TARGET, self.m.home])
        # The journal: every step done, the manifest after the read-back, T3 verified, the run ended ok.
        run = self.last_run()
        self.assertEqual([s for s, p in self.steps(run) if p == 'done'],
                         ['pre-copy', 'guard', 'pause-marker', 'pre-hooks', 'stop-service', 'cold-copy', 'read-back',
                          'manifest', 'start-service', 'verify', 'post-hooks'])
        self.assertEqual(run['end']['result'], 'ok')
        self.assert_t3_runs_again(old_pid)
        self.assertEqual(check.run_check(config.load(), self.adapter)[0], 0)

    def test_providers_render_tests_caches_and_v1_db_are_not_copied(self):
        self.m.write('home/userdata/providers/antigravity/big.bin', b'p' * 2048)
        self.m.write('home/userdata/code-editor-render-tests/img.png', b'r' * 1024)
        self.m.write('home/userdata/usage-scan-cache-v21.json', '{"cache": true}')
        self.m.write('home/userdata/state.sqlite', b'legacy v1 db')
        dest = self.copy(owner_says_go=True)['copy']
        files = {e['path'] for e in coldcopy.read_manifest(dest)['files']}
        self.assertEqual(files, {'statev2.sqlite', 'statev2.sqlite-wal', 'settings.json'})
        self.assertEqual(sorted(os.listdir(os.path.join(dest, 'userdata'))),
                         ['settings.json', 'statev2.sqlite', 'statev2.sqlite-wal'])

    def test_copy_file_uses_reflink_when_supported_and_falls_back_to_plain_copy(self):
        src = self.m.write('reflink-src.bin', b'block-data' * 1000, mode=0o600)
        dst_plain = self.m.path('reflink-dst-plain.bin')
        with mock.patch.object(coldcopy, '_try_reflink_fd', return_value=False), \
                mock.patch.object(coldcopy, '_try_clonefile', return_value=False):
            size, digest = coldcopy._copy_file(src, dst_plain, None, 0o600)
        self.assertEqual((size, digest), (10000, sha(src)))
        self.assertEqual(sha(dst_plain), sha(src))
        # Runtime probe never writes into src_dir.
        before = self.m.snapshot()
        coldcopy.supports_reflink(self.m.path('home/userdata'), self.m.backups)
        self.assertEqual(self.m.snapshot(), before)

    def test_device_groups_btrfs_subvolumes_by_fsid_and_reflink_works_across_subvolumes(self):
        src_dir = self.m.path('home/userdata')
        dst_dir = self.m.backups
        os.makedirs(dst_dir, exist_ok=True)
        real_stat = os.stat

        def diff_dev_stat(path, *a, **kw):
            st = real_stat(path, *a, **kw)
            dev = 101 if os.path.realpath(path).startswith(os.path.realpath(dst_dir)) else 100
            return os.stat_result((st.st_mode, st.st_ino, dev, st.st_nlink, st.st_uid, st.st_gid,
                                   st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))

        same_uuid = b'\x11' * 16
        other_uuid = b'\x22' * 16
        with mock.patch.object(os, 'stat', diff_dev_stat):
            # Same btrfs fsid across different subvolume st_dev -> same filesystem & reflink allowed.
            with mock.patch.object(coldcopy, '_btrfs_fsid', return_value=same_uuid):
                self.assertEqual(coldcopy._device(src_dir), coldcopy._device(dst_dir))
                with mock.patch.object(coldcopy, '_try_reflink_fd', return_value=True), \
                        mock.patch.object(coldcopy, '_try_clonefile', return_value=True):
                    with mock.patch.object(coldcopy, '_nocow', return_value=False):
                        self.assertTrue(coldcopy.supports_reflink(src_dir, dst_dir))
                    # The probe can clone settings even though the database needs a full copy.
                    if sys.platform.startswith('linux'):
                        db = os.stat(os.path.join(src_dir, live.DATABASE)).st_ino
                        with mock.patch.object(coldcopy, '_nocow', side_effect=lambda fd: os.fstat(fd).st_ino == db):
                            self.assertFalse(coldcopy.supports_reflink(src_dir, dst_dir))
            # Different btrfs fsids -> distinct filesystems & reflink refused.
            with mock.patch.object(
                coldcopy,
                '_btrfs_fsid',
                side_effect=lambda p: other_uuid if os.path.realpath(p).startswith(os.path.realpath(dst_dir)) else same_uuid,
            ):
                self.assertNotEqual(coldcopy._device(src_dir), coldcopy._device(dst_dir))
                self.assertFalse(coldcopy.supports_reflink(src_dir, dst_dir))
            # Non-btrfs falls back to st_dev.
            with mock.patch.object(coldcopy, '_btrfs_fsid', return_value=None):
                self.assertNotEqual(coldcopy._device(src_dir), coldcopy._device(dst_dir))
                self.assertFalse(coldcopy.supports_reflink(src_dir, dst_dir))
            # A folder golive cannot open (a root-only database backup folder) is asked through the folder above
            # it on its st_dev; where none opens, a reserve configured for it is counted, never skipped.
            locked = os.path.join(dst_dir, 'db-backups')
            os.makedirs(locked, exist_ok=True)
            reserve = os.path.join(self.m.root, 'db-backup.json')
            with open(reserve, 'w') as f:
                json.dump({'backup_dir': locked, 'min_free_gb': 1}, f)

            def fsid_unless_locked(p):
                if os.path.realpath(p) == os.path.realpath(locked):
                    raise PermissionError(13, 'Permission denied', p)
                return same_uuid
            with mock.patch.object(coldcopy, '_btrfs_fsid', side_effect=fsid_unless_locked):
                self.assertEqual(coldcopy._device(locked), coldcopy._device(src_dir))
                self.assertEqual(coldcopy._reserve_from_config(reserve, 1 << 40, coldcopy._device(src_dir))[0], 1 << 30)
            with mock.patch.object(coldcopy, '_btrfs_fsid', side_effect=PermissionError(13, 'Permission denied')):
                self.assertEqual(coldcopy._reserve_from_config(reserve, 1 << 40, ('btrfs', same_uuid))[0], 1 << 30)

    def test_the_report_runs_only_before_t3_stops_never_during_the_stop(self):
        # Fork #180: the copy's report (inside its check) has ended before the stop step starts, and none runs
        # while T3 is stopped or starting again.
        reports = lambda: len(self.m.calls('stub-t3-calls.jsonl'))
        at = {}
        self.adapter.on = {'stop': lambda: at.setdefault('stop', reports()),
                           'start': lambda: at.setdefault('start', reports())}
        self.copy(owner_says_go=True)
        self.assertEqual((at['stop'], at['start'], reports()), (1, 1, 1))

    def test_a_copy_never_goes_over_another(self):
        with mock.patch.object(coldcopy, '_stamp', return_value='20261115T120000Z'):
            self.copy()
            before = self.calls()
            with self.assertRaises(journal.Refused) as e:
                self.copy()
        self.assertIn('already exists', str(e.exception))
        self.assertEqual(self.calls()[len(before):], ['quiet', 'quiet'], 'T3 was stopped for a copy that cannot be')
        self.assertEqual(self.last_run()['end']['result'], 'refused')

    def test_no_quiet_point_is_refused_and_nothing_is_changed(self):
        self.configure(quietWaitSeconds=0)
        self.codes('quiet', 1)
        with mock.patch.object(config, 'MIN_QUIET_WAIT', 0), self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('no quiet point within 0 s', str(e.exception))
        self.assertIn('quiet says 1', str(e.exception))
        self.assertEqual(self.calls(), ['quiet'])
        self.assertEqual(self.copies(), [])
        run = self.last_run()
        self.assertEqual((run['end']['result'], run['steps']), ('refused', []))
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_quiet_must_hold_twice_a_gap_apart(self):
        coldcopy.QUIET_GAP = 0.3
        self.codes('quiet', 0, 1, 0, 0)
        started = time.monotonic()
        self.copy()
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertEqual([c for c in self.calls() if c == 'quiet'], ['quiet'] * 5)
        self.assertTrue(any('waiting for a quiet point' in line for line in self.said))

    def test_no_quiet_command_needs_the_owner_to_say_go(self):
        self.configure(quietCommand=None)
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('--owner-says-go', str(e.exception))
        self.assertEqual(self.calls(), [])
        self.copy(owner_says_go=True)
        self.assertEqual(self.calls(), ['run_detached', 'pre', 'stop', 'start', 'post'])
        [stop] = [s for s in self.last_run()['steps'] if s['step'] == 'stop-service' and s['phase'] == 'started']
        self.assertTrue(stop['data']['ownerSaysGo'])

    def test_a_failing_pre_hook_runs_the_post_hooks_and_never_stops_t3(self):
        self.codes('pre', 3)
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('pre exited 3', str(e.exception))
        self.assertIn('T3 was not stopped', str(e.exception))
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached', 'pre', 'post'])
        self.assertEqual(self.last_run()['end']['result'], 'refused')
        self.assertIsNone(journal.unfinished(self.m.state), 'a refusal with every step undone needs no settling')
        self.assertEqual(self.copies(), [], 'a run that never stopped T3 removes its own pre-copy')
        self.assertEqual(self.steps()[-2:], [('drop-pre-copy', 'started'), ('drop-pre-copy', 'done')])

    def test_busy_again_after_the_pre_hooks_is_refused_before_the_stop(self):
        self.codes('quiet', 0, 0, 1)
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('not quiet any more', str(e.exception))
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached', 'pre', 'quiet', 'post'])
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_quiet_wait_seconds_is_at_least_the_gap_of_two_samples(self):
        # nit: 0 was accepted, yet two quiet samples 60 s apart can never fit in it, so every copy refused.
        self.configure(quietWaitSeconds=59)
        with self.assertRaises(config.machine_file.MachineFileError) as e:
            config.load()
        self.assertIn('quietWaitSeconds', str(e.exception))
        self.configure(quietWaitSeconds=60)
        self.assertEqual(config.load().quiet_wait_seconds, 60)

    def test_an_update_during_the_quiet_wait_is_refused_before_anything_changes(self):
        # Must fix 1: the auto-updater keeps the same quiet contract and may restart T3 on a newer build (and
        # migrate the database) while the copy waits; a copy labelled with the old version must never be made.
        real = coldcopy.wait_quiet

        def wait_then_update(*args):
            real(*args)
            self.updater()
        with mock.patch.object(coldcopy, 'wait_quiet', wait_then_update):
            with self.assertRaises(journal.Refused) as e:
                self.copy()
        self.assertIn(f'the live server changed (t3 {fx.LIVE}', str(e.exception))
        self.assertIn(f'-> t3 {NEWER}', str(e.exception))
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.calls(), ['quiet', 'quiet'], 'T3 was stopped, or the guard armed, for a stale check')
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_an_update_during_the_pre_hooks_is_refused_before_the_stop(self):
        real = coldcopy._hooks

        def hooks(run, name, *args):
            out = real(run, name, *args)
            if name == 'pre-hooks':
                self.updater()
            return out
        with mock.patch.object(coldcopy, '_hooks', hooks):
            with self.assertRaises(journal.Refused) as e:
                self.copy()
        self.assertIn('the live server changed', str(e.exception))
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached', 'pre', 'quiet', 'post'])
        self.assertEqual(self.copies(), [])
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_an_update_at_the_stop_takes_no_copy_and_says_which_build_runs_again(self):
        # Between the last look and the stop: the service state names another build once T3 is down.
        # r1 correctness nit 2: the restart then waited START_WAIT for the old build and reported "T3 did not come
        # back" while the new build ran.
        self.install()
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': fx.LIVE}))
        self.adapter.on['stop'] = lambda: self.m.write('home/runtime/service-state.json',
                                                       json.dumps({'protocol': 3, 'activeVersion': NEWER}))
        started = time.monotonic()
        with self.assertRaises(RuntimeError) as e:
            self.copy()
        self.assertLess(time.monotonic() - started, coldcopy.START_WAIT, 'it waited for the old build')
        self.assertIn('service state changed at the stop', str(e.exception))
        notes = ' '.join(getattr(e.exception, '__notes__', ()))
        self.assertNotIn('did not come back', notes)
        self.assertIn(f'T3 runs again, on t3 {NEWER}', notes)
        self.assertIn(f't3 {NEWER} runs again', ' '.join(self.said))
        [verify] = [s for s in self.last_run()['steps'] if s['step'] == 'verify' and s['phase'] == 'done']
        self.assertEqual(verify['data']['version'], NEWER)
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.last_run()['end']['result'], 'failed')

    def test_a_runtime_record_of_another_server_of_the_same_build_does_not_stop_the_copy(self):
        # r1 correctness nit 1: a pid check after the stop could only run after a crash (upstream removes the
        # record on a clean stop), and there it refused a copy whose label was right: the state check is the guard.
        self.adapter.on['stop'] = lambda: self.m.runtime_file(pid=os.getpid(), serverVersion=fx.LIVE)
        result = self.copy(owner_says_go=True)
        self.assertEqual(coldcopy.read_manifest(result['copy'])['liveVersion'], fx.LIVE)

    def test_free_space_is_checked_again_after_the_quiet_wait(self):
        with mock.patch.object(coldcopy, '_free_bytes', side_effect=[10 ** 15, 0]):
            with self.assertRaises(journal.Refused) as e:
                self.copy()
        self.assertIn('MB free', str(e.exception))
        self.assertEqual(self.calls(), ['quiet', 'quiet'])
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_the_state_dir_disk_must_keep_the_floor_too(self):
        # The journal and the guard log live in stateDir; a full disk there would stop a restart (see below).
        with mock.patch.object(coldcopy, '_device', lambda path: path), \
                mock.patch.object(coldcopy, '_free_bytes', lambda path: 0 if path == self.m.state else 10 ** 15):
            with self.assertRaises(journal.Refused) as e:
                self.copy(owner_says_go=True)
        self.assertIn(f'{self.m.state}: 0 MB free', str(e.exception))
        self.assertEqual(self.calls(), [])

    def test_t3_starts_first_and_is_journalled_after(self):
        # A full disk under the journal must not keep T3 stopped: start, then write the line.
        real = journal.Run._append

        def append(run, event, **fields):
            if event == 'step' and fields.get('step') == 'start-service':
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(run, event, **fields)
        old_pid = self.m.server.pid
        with mock.patch.object(journal.Run, '_append', append):
            with self.assertRaises(OSError) as e:
                self.copy(owner_says_go=True)
        self.assertEqual(e.exception.errno, errno.ENOSPC)
        self.assertEqual(self.calls()[-3:], ['stop', 'start', 'post'])
        self.assert_t3_runs_again(old_pid)
        self.assertEqual(self.last_run()['end']['result'], 'failed')

    def test_the_guard_must_say_it_waits_before_t3_stops(self):
        self.adapter.guard_up = False
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('did not come up', str(e.exception))
        self.assertIn('look at: journalctl --user -u t3-golive-guard-', str(e.exception))
        self.assertIn(os.path.join(self.m.state, 'guard.log'), str(e.exception))
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached'])
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_a_guard_that_died_stops_the_run_before_the_stop(self):
        self.adapter.guard_alive = False
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('is not running any more', str(e.exception))
        self.assertIn('look at: journalctl --user -u t3-golive-guard-', str(e.exception))
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached', 'pre', 'quiet', 'post'])
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_a_failing_post_hook_on_a_refusal_needs_settling(self):
        # Jobs may stay paused: that is no clean refusal.
        self.codes('pre', 3)
        self.codes('post', 4)
        with self.assertRaises(RuntimeError) as e:
            self.copy()
        self.assertIn('post exited 4', str(e.exception))
        self.assertEqual(self.last_run()['end']['result'], 'failed')
        self.assertIsNotNone(journal.unfinished(self.m.state))

    def test_the_first_error_is_kept_when_the_restart_fails_too(self):
        real = coldcopy._patch_file  # the stop's copy of a pre-copied file

        def disk_full(src, dst, *args):
            if src.endswith('settings.json'):
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(src, dst, *args)

        def start_fails():
            raise osadapter.AdapterError('systemctl --user start exited 1')
        self.adapter.on['start'] = start_fails
        with mock.patch.object(coldcopy, '_patch_file', disk_full):
            with self.assertRaises(OSError) as e:
                self.copy(owner_says_go=True)
        self.assertEqual(e.exception.errno, errno.ENOSPC)
        self.assertIn('then: AdapterError: systemctl --user start exited 1', ' '.join(e.exception.__notes__))
        detail = self.last_run()['end']['detail']
        self.assertIn('No space left', detail)
        self.assertIn('AdapterError', detail)

    def test_a_folder_that_cannot_be_read_is_refused_not_skipped(self):
        if os.geteuid() == 0:
            self.skipTest('root reads every folder')
        folder = self.m.path('home/userdata/attachments/a1')
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, 0o755)
        with self.assertRaises(PermissionError):
            coldcopy.plan(self.m.path('home/userdata'), only=None)
        # An unreadable non-rollback folder does not block copying rollback files, while an unreadable rollback plan
        # refuses before any step.
        with mock.patch.object(coldcopy, '_plan_total', side_effect=journal.Refused('cannot be read in full')):
            with self.assertRaises(journal.Refused) as e:
                self.copy(owner_says_go=True)
        self.assertIn('cannot be read in full', str(e.exception))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.copies(), [])

    def test_a_restore_s_leftover_temp_files_are_never_copied(self):
        self.m.write('home/userdata/.statev2.sqlite.golive-restore-20260101T000000Z', b'half a restore')
        dest = self.copy(owner_says_go=True)['copy']
        self.assertNotIn('.statev2.sqlite.golive-restore-20260101T000000Z',
                         {e['path'] for e in coldcopy.read_manifest(dest)['files']})

    def test_the_files_a_restore_kept_are_never_copied(self):
        # r1 correctness nit 3: each restore's kept old files went into every later copy and its free-space need.
        kept = ('statev2.sqlite.golive-aside-20260101T000000Z', 'statev2.sqlite-wal.golive-aside-20260101T000000Z',
                'statev2.sqlite-shm.golive-aside-20260101T000000Z', 'settings.json.golive-aside-20260101T000000Z-2')
        before = coldcopy.plan(self.m.path('home/userdata'))[1]
        for n in kept:
            self.m.write(f'home/userdata/{n}', b'old data ' * 1000)
        self.assertEqual(coldcopy.plan(self.m.path('home/userdata'))[1], before, 'counted in the free-space need')
        dest = self.copy(owner_says_go=True)['copy']
        paths = {e['path'] for e in coldcopy.read_manifest(dest)['files']}
        self.assertFalse(paths & set(kept), paths & set(kept))

    def test_kept_files_are_named_and_counted(self):
        # r2 nit: kept files (each as big as what it kept) piled up unnamed; a refusal for free disk now names them.
        kept = ('statev2.sqlite.golive-aside-20260101T000000Z', 'settings.json.golive-aside-20260101T000000Z')
        for n in kept:
            self.m.write(f'home/userdata/{n}', b'old data ' * 1000)
        self.m.write('home/userdata/.statev2.sqlite.golive-restore-20260101T000000Z-aside', b'a temp, not kept')
        paths = [self.m.path(f'home/userdata/{n}') for n in sorted(kept)]
        self.assertEqual(coldcopy.kept_files(self.m.home), [(p, 9000) for p in paths])
        with mock.patch.object(coldcopy, '_free_bytes', return_value=0), self.assertRaises(journal.Refused) as e:
            self.copy(owner_says_go=True)
        self.assertIn('2 file(s) earlier restores kept', str(e.exception))
        for path in paths:
            self.assertIn(path, str(e.exception))
        self.assertEqual(self.calls(), [], 'T3 was stopped')
        result = self.copy(owner_says_go=True)
        self.assertEqual(result['keptFiles'], paths)
        self.assertTrue(any(paths[0] in line for line in self.said))

    def test_a_linked_database_is_refused_before_t3_stops(self):
        # r2 correctness nit 2: the copy took the link, stopped T3, then failed with KeyError 'sha256' every time.
        db = self.m.path('home/userdata/statev2.sqlite')
        os.rename(db, self.m.path('home/real.sqlite'))
        os.symlink(self.m.path('home/real.sqlite'), db)
        with self.assertRaises(journal.Refused) as e:
            self.copy(owner_says_go=True)
        self.assertIn('statev2.sqlite in', str(e.exception))
        self.assertIn('is a link', str(e.exception))
        self.assertEqual(self.calls(), [], 'T3 was stopped')
        self.assertEqual(self.copies(), [])
        self.assertIsNone(journal.unfinished(self.m.state))

    def test_a_home_with_a_restore_stopped_half_way_is_never_copied(self):
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'oldHome': []}))
        with self.assertRaises(journal.Refused) as e:
            self.copy(owner_says_go=True)
        self.assertIn('a restore stopped half-way', str(e.exception))
        # r5 correctness 3: lead with removing the record when the kept files are back (a rerun would restore the
        # copy over a home T3 has served since), and only then running the restore again.
        said = str(e.exception)
        self.assertIn('if the kept files it names are back in the home, remove it', said)
        self.assertLess(said.index('remove it'), said.index('otherwise run the restore again'))
        # Fork #300 item 7 in copy's own refusal: the copy's -wal or -journal is moved out, never deleted.
        self.assertIn('first move out of userdata any -wal or -journal of the copy left beside the old database',
                      said)
        self.assertNotIn('first remove any', said)
        self.assertEqual((self.calls(), self.copies()), ([], []))

    def test_the_home_is_looked_at_again_just_before_the_stop(self):
        # A restore (or a link) that appears during the wait or the pre hooks: refused, T3 never stopped.
        real = coldcopy._hooks

        def hooks(run, name, *args):
            if name == 'pre-hooks':
                self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'oldHome': []}))
            return real(run, name, *args)

        with mock.patch.object(coldcopy, '_hooks', hooks), self.assertRaises(journal.Refused) as e:
            self.copy(owner_says_go=True)
        self.assertIn('a restore stopped half-way', str(e.exception))
        self.assertEqual(self.calls(), ['run_detached', 'pre', 'post'])

    def test_incomplete_copy_folders_are_named_and_counted(self):
        # r1 data-safety C: a copy killed or failed half-way left a folder that was never used, named or counted.
        # r2: three copies, so each needs its own second (CI ran two in one second: "already exists").
        self.distinct_stamps()
        real = coldcopy._patch_file  # the stop's copy of a pre-copied file

        def disk_full(src, dst, *args):
            if src.endswith('settings.json'):
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(src, dst, *args)
        with mock.patch.object(coldcopy, '_patch_file', disk_full), self.assertRaises(OSError):
            self.copy(owner_says_go=True)
        journal.settle(self.m.state, 'test: looked at the home')
        [half] = [os.path.join(self.m.backups, n) for n in self.copies()]
        self.assertEqual([f for f, _ in coldcopy.incomplete_copies(self.m.backups)], [half])
        with mock.patch.object(coldcopy, '_free_bytes', return_value=0), self.assertRaises(journal.Refused) as e:
            self.copy(owner_says_go=True)
        self.assertIn(f'1 incomplete copy folder(s), never used', str(e.exception))
        self.assertIn(half, str(e.exception))
        result = self.copy(owner_says_go=True)
        self.assertEqual(result['incompleteCopies'], [half])
        self.assertTrue(any(half in line for line in self.said))
        self.assertEqual(coldcopy.incomplete_copies(self.m.backups)[0][0], half, 'the finished copy is not listed')
        self.assertEqual(len(coldcopy.incomplete_copies(self.m.backups)), 1)

    def test_a_copy_that_fails_half_way_has_no_manifest_and_t3_runs_again(self):
        real = coldcopy._patch_file  # the stop's copy of a pre-copied file

        def disk_full(src, dst, *args):
            if src.endswith('settings.json'):
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(src, dst, *args)
        old_pid = self.m.server.pid
        with mock.patch.object(coldcopy, '_patch_file', disk_full):
            with self.assertRaises(OSError):
                self.copy()
        [name] = self.copies()
        dest = os.path.join(self.m.backups, name)
        self.assertFalse(os.path.exists(os.path.join(dest, 'manifest.json')))
        with self.assertRaises(coldcopy.Incomplete) as e:
            coldcopy.read_manifest(dest)
        self.assertIn('incomplete and is never used', str(e.exception))
        self.assertEqual(self.calls()[-3:], ['stop', 'start', 'post'])
        self.assert_t3_runs_again(old_pid)
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertIn(('verify', 'done'), self.steps(run))
        # A failure after T3 stopped needs the owner to look: the next run is refused until it is settled.
        with self.assertRaises(journal.Unfinished):
            self.copy()

    def test_a_read_back_that_differs_writes_no_manifest(self):
        # #2198: at the stop the home is read once; the read-back reads again what was written into the copy
        real, seen = coldcopy._hash_chunk, []

        def flipped(path, offset, length):
            seen.append(path)
            return b'0' * 32 if path.endswith('statev2.sqlite-wal') else real(path, offset, length)

        def t3_writes():
            with open(self.m.path('home/userdata/statev2.sqlite-wal'), 'ab') as f:
                f.write(b'last frame')
        self.adapter.on['stop'] = t3_writes
        with mock.patch.object(coldcopy, '_hash_chunk', flipped):
            with self.assertRaises(RuntimeError) as e:
                self.copy()
        self.assertIn('read-back', str(e.exception))
        dest = os.path.join(self.m.backups, self.copies()[0])
        self.assertFalse(os.path.exists(os.path.join(dest, 'manifest.json')))
        self.assertTrue(seen and all(p.startswith(dest) for p in seen), seen)
        self.assertTrue(self.adapter.service()['active'])

    def test_too_long_a_stop_gives_up_and_starts_t3_again(self):
        self.configure(stopLimitSeconds=1)
        clock = iter(range(0, 10**6, 100))
        with mock.patch.object(coldcopy, '_clock', lambda: next(clock)):
            with self.assertRaises(TimeoutError) as e:
                self.copy(owner_says_go=True)
        self.assertIn('stopLimitSeconds', str(e.exception))
        self.assertFalse(os.path.exists(os.path.join(self.m.backups, self.copies()[0], 'manifest.json')))

    def test_another_server_owning_the_home_stops_the_copy_before_anything_is_copied(self):
        p = subprocess.Popen([sys.executable, '-I', '-c', HOLD_OWNER, self.m.path('home/userdata/server-owner.sqlite')],
                             stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
        self.addCleanup(fx.kill, p)
        self.assertEqual(p.stdout.readline().strip(), 'ready')
        coldcopy.STOP_WAIT = 0.3
        with self.assertRaises(TimeoutError) as e:
            self.copy()
        self.assertIn('still holds', str(e.exception))
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.calls()[-3:], ['stop', 'start', 'post'])
        self.assertEqual(self.last_run()['end']['result'], 'failed')

    def test_the_ownership_lock_keeps_a_server_out_while_the_copy_runs(self):
        seen = []

        def probe(*args):
            c = __import__('sqlite3').connect(self.m.path('home/userdata/server-owner.sqlite'), timeout=0,
                                              isolation_level=None)
            try:
                c.execute('BEGIN EXCLUSIVE')
                seen.append('free')
            except Exception:
                seen.append('held')
            finally:
                c.close()
            return real(*args)
        real = coldcopy.read_back
        with mock.patch.object(coldcopy, 'read_back', probe):
            self.copy()
        self.assertEqual(seen, ['held'])

    def test_a_second_run_while_one_runs_is_refused(self):
        with journal.run(self.m.state, 'switch'):
            with self.assertRaises(journal.Busy):
                self.copy()
        self.assertEqual(self.calls(), [])

    def test_the_check_refusing_stops_the_copy_before_any_step(self):
        self.m.write('home/runtime/.restart-pending', '')
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('no markers', str(e.exception))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.last_run()['end']['result'], 'refused')

    def test_a_home_with_no_database_is_refused_as_nothing_to_protect(self):
        fx.kill(self.m.server)
        self.m.server = None
        shutil.rmtree(self.m.path('home/runtime'))
        userdata = self.m.path('home/userdata')
        for name in os.listdir(userdata):
            if name.startswith('statev2.sqlite') or name == 'server-runtime.json':
                os.remove(os.path.join(userdata, name))
        self.m.service(LoadState='not-found', ActiveState='inactive', UnitFileState='', FragmentPath='', MainPID=0)
        with self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('use the normal installer', str(e.exception))
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.last_run()['end']['result'], 'refused')


# Every commit sets n in all rows, and the WAL is folded into the database every 20 pages: a torn copy holds two n.
ALL_ROWS = '''import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute('PRAGMA journal_mode=WAL')
c.execute('PRAGMA wal_autocheckpoint=20')
c.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER, body TEXT)')
c.execute('BEGIN')
c.executemany('INSERT INTO t (n, body) VALUES (0, ?)', [('x' * 900,)] * 400)
c.execute('COMMIT')
while True:
    c.execute('UPDATE t SET n = n + 1')
    print('', flush=True)
'''

# Runs each line of SQL it reads, without checkpoints of its own, and answers each; `close` is T3's clean stop.
TOLD = '''import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute('PRAGMA wal_autocheckpoint=0')
for line in sys.stdin:
    c.close() if line == 'close\\n' else c.execute(line).fetchall()
    print('', flush=True)
'''


class CopyDatabase(CopyBase):
    """t3-golive copy-database (#3459): the live database copied while T3 writes it."""

    def setUp(self):
        super().setUp()
        self.db, self.folder = self.m.path('home/userdata/statev2.sqlite'), self.m.path('look')
        for n in (self.db, self.db + '-wal', self.db + '-shm'):
            if os.path.exists(n):
                os.unlink(n)
        os.mkdir(self.folder)
        self.target = os.path.join(self.folder, 'copy.sqlite')
        self.t3 = subprocess.Popen([sys.executable, '-I', '-c', ALL_ROWS, self.db], stdout=subprocess.PIPE)
        self.addCleanup(self.t3.stdout.close)
        self.addCleanup(self.t3.wait)
        self.addCleanup(self.t3.kill)
        self.commits(1)

    def commits(self, n):
        for _ in range(n):
            self.assertEqual(self.t3.stdout.readline(), b'\n')

    def n_of_every_row(self, path):
        with contextlib.closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True)) as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            [(n, rows)] = c.execute('SELECT n, count(*) FROM t GROUP BY n').fetchall()
        self.assertEqual(rows, 400)
        return n

    def half_then_commits(self, src, dst):
        """A clone that stops half-way through the file while T3 commits and checkpoints; the rest is copied after."""
        half = os.fstat(src).st_size // 8192 * 4096
        os.pwrite(dst, os.pread(src, half, 0), 0)
        self.commits(30)
        return half, 0.0

    def test_it_is_one_moment_of_the_database_while_t3_commits_and_checkpoints(self):
        last = 0
        for i in range(3):
            with mock.patch.object(coldcopy, '_clone_live_fd', self.half_then_commits):
                got = dbcopy.copy_database(config.load(), f'{self.target}{i}')
            n = self.n_of_every_row(got['path'])
            self.assertGreater(n, last)
            last = n
        self.assertEqual(sorted(os.listdir(self.folder)), [f'copy.sqlite{i}' for i in range(3)])

    def told(self):
        """T3 doing only what it is told, in place of the one that commits all the time: a function that tells it."""
        self.t3.kill()
        self.t3.wait()
        t3 = subprocess.Popen([sys.executable, '-I', '-c', TOLD, self.db], text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE)
        for clean in (t3.stdout.close, t3.stdin.close, t3.wait, t3.kill):
            self.addCleanup(clean)

        def tell(*lines):
            for line in lines:
                t3.stdin.write(line + '\n')
                t3.stdin.flush()
                self.assertEqual(t3.stdout.readline(), '\n')
        tell('PRAGMA wal_checkpoint(TRUNCATE)', 'UPDATE t SET n = 0')
        return tell

    def test_t3_stopping_before_the_wal_is_copied_does_not_take_the_wal_away(self):
        # the last connection folds the WAL into the database and deletes it, unless this process still has its lock
        tell, real, copies = self.told(), dbcopy._copy, []
        tell('PRAGMA wal_checkpoint(TRUNCATE)', 'UPDATE t SET n = 1')  # n = 1 is in the WAL alone

        def copy(*args):
            done = real(*args)
            copies.append(done)
            if len(copies) == 1:  # the database file is copied, its WAL is not
                tell('close')
            return done
        with mock.patch.object(dbcopy, '_copy', copy):
            dbcopy.copy_database(config.load(), self.target)
        self.assertEqual(self.n_of_every_row(self.target), 1)

    def test_a_wal_that_starts_over_while_it_is_copied_is_copied_again(self):
        # all of it is in the database at the start, so T3 may write it again from its first frame during the copy
        tell, real, calls = self.told(), coldcopy._clone_live_fd, []
        tell('PRAGMA wal_checkpoint(TRUNCATE)', 'UPDATE t SET n = 1 WHERE id <= 200', 'UPDATE t SET n = 2',
             'PRAGMA wal_checkpoint(PASSIVE)')

        def clone(src, dst):
            calls.append(src)
            if len(calls) != 2:
                return real(src, dst)
            half = os.fstat(src).st_size // 8192 * 4096  # the first UPDATE and a part of the second
            os.pwrite(dst, os.pread(src, half, 0), 0)
            tell('UPDATE t SET n = 3')
            return half, 0.0
        with mock.patch.object(coldcopy, '_clone_live_fd', clone):
            dbcopy.copy_database(config.load(), self.target)
        self.assertIn(self.n_of_every_row(self.target), (2, 3))

    def test_what_it_refuses_leaves_nothing_and_a_killed_copy_is_no_obstacle(self):
        cfg = config.load()
        os.mkdir(self.target + '.partial')  # a run killed half-way
        open(os.path.join(self.target + '.partial', 'copy.sqlite'), 'w').close()
        out = io.StringIO()
        self.assertEqual(check.main(['copy-database', self.target], out=out, err=out), 0, out.getvalue())
        self.n_of_every_row(self.target)
        self.assertEqual(os.listdir(self.folder), ['copy.sqlite'])
        self.assertEqual(os.stat(self.target).st_mode & 0o777, 0o600)
        other, floor = os.path.join(self.folder, 'other.sqlite'), coldcopy.floor_bytes(cfg, self.folder)[0]
        with self.assertRaisesRegex(journal.Refused, 'never goes over'):
            dbcopy.copy_database(cfg, self.target)
        with self.assertRaisesRegex(journal.Refused, 'inside the T3 home'):
            dbcopy.copy_database(cfg, self.m.path('home/userdata/x.sqlite'))
        with mock.patch.object(coldcopy, '_free_bytes', return_value=floor), \
                self.assertRaisesRegex(journal.Refused, 'the clone and the WAL'):
            dbcopy.copy_database(cfg, other)
        with mock.patch.object(coldcopy, '_clone_live_fd', return_value=(0, 0.0)), \
                mock.patch.object(coldcopy, '_free_bytes', side_effect=[1 << 50, floor]), \
                self.assertRaisesRegex(journal.Refused, 'cannot clone'):
            dbcopy.copy_database(cfg, other)
        self.assertEqual(os.listdir(self.folder), ['copy.sqlite'])


class PreCopy(CopyBase):
    """The copy taken while T3 runs, and the final pass in the stop window that makes it the stopped home's."""

    def stop_window_copies(self):
        """The userdata paths copied in the stop window, whole or into the pre-copied file (the pre-copy copies with
        _precopy_file)."""
        got, real, real_patch = [], coldcopy._copy_file, coldcopy._patch_file
        def copy_file(src, dst, deadline, mode):
            got.append(os.path.relpath(src, self.m.path('home/userdata')))
            return real(src, dst, deadline, mode)

        def patch_file(src, dst, *args):
            got.append(os.path.relpath(src, self.m.path('home/userdata')))
            return real_patch(src, dst, *args)
        for name, fake in (('_copy_file', copy_file), ('_patch_file', patch_file)):
            patcher = mock.patch.object(coldcopy, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        return got

    def assert_the_copy_is_the_stopped_home(self, dest):
        userdata, out = self.m.path('home/userdata'), os.path.join(dest, 'userdata')
        planned = coldcopy.plan(userdata)[0]
        m = coldcopy.verify_copy(dest)
        self.assertEqual({e['path']: e['kind'] for e in m['files']}, {e['path']: e['kind'] for e in planned})
        held = {os.path.relpath(os.path.join(d, n), out) for d, dirs, names in os.walk(out) for n in dirs + names}
        self.assertEqual(held, {e['path'] for e in planned}, 'nothing more and nothing less than the stopped home')
        for e in planned:
            if e['kind'] == 'file':
                self.assertEqual(sha(os.path.join(out, e['path'])), sha(os.path.join(userdata, e['path'])), e['path'])

    def test_only_what_t3_changed_after_the_pre_copy_is_copied_in_the_stop_window(self):
        copied = self.stop_window_copies()

        def t3_writes():  # T3's last writes, after the pre-copy, up to its stop
            self.m.write('home/userdata/settings.json', '{"changed": true}')
            self.m.write('home/userdata/statev2.sqlite-journal', b'j' * 64)
        self.adapter.on = {'stop': t3_writes}
        with mock.patch.object(coldcopy, 'RACY_NS', 0):  # the fixture's files are only just written
            result = self.copy()
        self.assertEqual(sorted(copied), ['settings.json', 'statev2.sqlite-journal'])
        self.assert_the_copy_is_the_stopped_home(result['copy'])
        run = self.last_run()
        self.assertEqual(self.steps(run)[:2], [('pre-copy', 'started'), ('pre-copy', 'done')])
        [cold] = [s['data'] for s in run['steps'] if s['step'] == 'cold-copy' and s['phase'] == 'done']
        self.assertEqual(cold['copiedAtStop'], 2)
        [pre] = [s['data'] for s in run['steps'] if s['step'] == 'pre-copy' and s['phase'] == 'done']
        self.assertEqual(set(pre['copied']['statev2.sqlite']), {'bytes', 'how', 'seconds', 'longestCallSeconds'})

    def test_at_the_stop_only_the_changed_chunks_of_a_pre_copied_file_are_written_into_it(self):
        # #2198: the stop's checkpoint always changes the database; its size must not decide how long T3 is down
        db, wal = self.m.path('home/userdata/statev2.sqlite'), self.m.path('home/userdata/statev2.sqlite-wal')
        self.m.write('home/userdata/statev2.sqlite', bytes(range(256)) * 64)  # four chunks of 4 KiB
        inode = []

        def t3_checkpoints():  # a page in the third chunk and one more page; the WAL cut short
            with open(db, 'r+b') as f:
                f.seek(2 * 4096 + 100)
                f.write(b'changed')
                f.seek(0, os.SEEK_END)
                f.write(b'n' * 1000)
            os.truncate(wal, 100)
            inode.append(os.stat(os.path.join(self.m.backups, self.copies()[0], 'userdata/statev2.sqlite')).st_ino)
        self.adapter.on = {'stop': t3_checkpoints}
        with mock.patch.object(coldcopy, 'BLOCK', 4096):
            result = self.copy()
        self.assert_the_copy_is_the_stopped_home(result['copy'])
        [cold] = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'cold-copy' and s['phase'] == 'done']
        self.assertEqual(cold['bytesAtStop'], 4096 + 1000 + 100)
        self.assertEqual(os.stat(os.path.join(result['copy'], 'userdata/statev2.sqlite')).st_ino, inode[0])

    @contextlib.contextmanager
    def clone_calls(self, before_call=lambda n: None, held=contextlib.nullcontext()):
        """Linux's two clone calls on any disk, by the kernel's rules for a range; held: what the kernel locks for the
        whole of one call; before_call(n) runs before call n (from 0), outside it. Yields the list of ranges cloned."""
        ranges = []

        def ioctl(dst, request, arg):
            src, at, length, to = (arg, 0, 0, 0) if request == 0x40049409 else struct.unpack('qQQQ', arg)
            before_call(len(ranges))
            with held:
                size = os.fstat(src).st_size
                length = length or size - at
                if at >= size > 0 or at + length > size or (at + length < size and length % 4096):
                    raise OSError(errno.EINVAL, 'test')
                os.pwrite(dst, os.pread(src, length, at), to)
                ranges.append((at, length))
        with mock.patch.object(coldcopy.sys, 'platform', 'linux'), mock.patch.object(coldcopy.fcntl, 'ioctl', ioctl):
            yield ranges

    def assert_the_final_pass_ends_with(self, src, dst, got):
        size, digest = got[:2]
        self.assertEqual((size, digest), (os.path.getsize(dst), sha(dst)), 'the pre-copy answers for what it wrote')
        coldcopy._patch_file(src, dst, None, 0o600, coldcopy._hash_blocks(dst)[1], coldcopy._sig(os.stat(dst)))
        self.assertEqual(sha(dst), sha(src))

    def test_a_reader_and_a_writer_of_the_live_file_get_in_while_it_is_cloned(self):
        # #3459: btrfs before Linux 6.10 locks the file for the whole of one clone call; T3 waited up to 186 s
        src, dst = self.m.write('live.bin', os.urandom((4 << 20) + 5)), self.m.path('live-copy.bin')
        file_lock, stop, done = threading.Lock(), threading.Event(), {'read': 0, 'write': 0}

        def use(kind):
            with open(src, 'r+b', buffering=0) as f:
                while not stop.is_set():
                    with file_lock:
                        os.pread(f.fileno(), 4096, 4096) if kind == 'read' else os.pwrite(f.fileno(), os.urandom(64), 9)
                        done[kind] += 1
                    time.sleep(0.0005)

        def both_get_in(n):  # the lock is free here; give each its turn
            until, was = time.monotonic() + 10, dict(done)
            while n and any(done[k] == was[k] for k in done) and time.monotonic() < until:
                time.sleep(0.0005)
            during.append(dict(done))
        during, users = [], [threading.Thread(target=use, args=(k,)) for k in done]
        for t in users:
            t.start()
        try:
            with self.clone_calls(both_get_in, file_lock):
                got = coldcopy._precopy_file(src, dst)
        finally:
            stop.set()
            for t in users:
                t.join()
        for kind in done:
            self.assertGreater(during[-1][kind], during[0][kind], f'no {kind} got in between the first and last call')
        self.assert_the_final_pass_ends_with(src, dst, got)

    def test_a_live_file_of_any_size_or_one_that_changes_size_is_copied_to_its_end(self):
        part, data = coldcopy.CLONE_RANGE, os.urandom(3 * coldcopy.CLONE_RANGE + 5)

        def refuse(_n):
            raise OSError(errno.EOPNOTSUPP, 'test')

        def append(path, more):
            with open(path, 'ab') as f:
                f.write(more)

        def at_second_call(do):
            return lambda n: do() if n == 1 else None
        src, dst = self.m.path('sized.bin'), self.m.path('sized-copy.bin')
        cases = [(f'{n} bytes', n, None, None) for n in (0, 1, 4096, part, part + 5, 3 * part)]
        cases += [('grows', 2 * part + 5, at_second_call(lambda: append(src, data[:part])), 4),
                  ('shrinks', 3 * part, at_second_call(lambda: os.truncate(src, 100)), 1),
                  ('shrinks to a block', 3 * part, at_second_call(lambda: os.truncate(src, part + 4096)), 1),
                  ('no clone support', 2 * part + 5, refuse, 0),
                  ('clone support ends half-way', 2 * part + 5, at_second_call(lambda: refuse(1)), 1)]
        for name, size, before_call, ranges in cases:
            with self.subTest(name):
                self.m.write('sized.bin', data[:size])
                if before_call is None:  # this disk's own clone call, or its plain copy
                    got = coldcopy._precopy_file(src, dst)
                else:
                    with self.clone_calls(before_call) as cloned:
                        got = coldcopy._precopy_file(src, dst)
                    self.assertEqual(len(cloned), ranges)
                self.assert_the_final_pass_ends_with(src, dst, got)
                os.unlink(dst)

    def test_a_file_changed_less_than_two_seconds_before_the_pre_copy_is_copied_again_at_the_stop(self):
        # Its ctime may not move on a write in the same clock tick as the pre-copy's read: never trusted.
        copied = self.stop_window_copies()
        result = self.copy()
        files = [e['path'] for e in coldcopy.read_manifest(result['copy'])['files'] if e['kind'] == 'file']
        self.assertEqual(sorted(copied), sorted(files))
        self.assert_the_copy_is_the_stopped_home(result['copy'])

    def test_t3_s_write_temp_folders_are_never_copied(self):
        self.m.write('home/userdata/t3-write-Ab12Cd/settings.json', 'half written')
        self.m.write('home/userdata/attachments/t3-write-ZZ99zz/x', 'half written')
        result = self.copy()
        paths = [e['path'] for e in coldcopy.read_manifest(result['copy'])['files']]
        self.assertEqual([p for p in paths if 't3-write-' in p], [])
        self.assertFalse(os.path.lexists(os.path.join(result['copy'], 'userdata', 't3-write-Ab12Cd')))

    def test_an_entry_gone_while_t3_runs_is_left_out_and_any_other_error_still_refuses(self):
        userdata, real_lstat, real_stat = self.m.path('home/userdata'), os.lstat, os.stat
        a1 = os.path.join(userdata, 'attachments', 'a1')

        def where(path, dir_fd=None):
            return path if dir_fd is None else os.path.join(os.readlink(f'/proc/self/fd/{dir_fd}'), path)

        def lstat(path, *, dir_fd=None, error=FileNotFoundError):
            if where(path, dir_fd).endswith('settings.json'):
                raise error(errno.ENOENT if error is FileNotFoundError else errno.EACCES, 'test', path)
            return real_lstat(path, dir_fd=dir_fd)

        def stat_(path, *, dir_fd=None, follow_symlinks=True):  # T3 removes a1 just before the walk enters it
            answer = real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
            if not isinstance(path, int) and where(path, dir_fd) == a1:
                os.rename(a1, a1 + '.old')
            return answer
        with mock.patch.object(os, 'lstat', lstat), mock.patch.object(os, 'stat', stat_):
            planned = {e['path'] for e in coldcopy.plan(userdata, live=True, only=None)[0]}
            self.assertNotIn('settings.json', planned)
            self.assertNotIn('attachments/a1/photo.png', planned)
            self.assertIn('statev2.sqlite', planned)
            os.rename(a1 + '.old', a1)
            with self.assertRaises(FileNotFoundError):  # T3 stopped: nothing may go missing in the walk
                coldcopy.plan(userdata)
        with mock.patch.object(os, 'lstat', lambda p, *, dir_fd=None: lstat(p, dir_fd=dir_fd, error=PermissionError)), \
                self.assertRaises(PermissionError):
            coldcopy.plan(userdata, live=True)

    def test_a_folder_t3_swaps_for_a_link_mid_walk_is_never_walked_into(self):
        # Checked to be a folder (not a link) just before the walk enters it, then swapped by T3 for a link to a tree
        # outside the home: nothing below it is planned, so the pre-copy never reads outside the home and no copy
        # writes through a link. The swap happens right after the walk's own link check (walk: islink by path; fwalk:
        # stat of the name without following).
        userdata, real_islink, real_stat = self.m.path('home/userdata'), os.path.islink, os.stat
        swapped_dir, outside = os.path.join(userdata, 'attachments', 'a1'), self.m.path('outside')
        os.makedirs(outside)
        open(os.path.join(outside, 'secret'), 'w').close()
        swapped = []

        def t3_swaps(path, answer):
            if path == swapped_dir and not swapped:
                os.rename(swapped_dir, swapped_dir + '.old')
                os.symlink(outside, swapped_dir)
                swapped.append(path)
            return answer

        def islink(p):
            return t3_swaps(p, real_islink(p))

        def stat_(p, *, dir_fd=None, follow_symlinks=True):
            full = p if dir_fd is None else os.path.join(os.readlink(f'/proc/self/fd/{dir_fd}'), p)
            return t3_swaps(full, real_stat(p, dir_fd=dir_fd, follow_symlinks=follow_symlinks))
        with mock.patch.object(os.path, 'islink', islink), mock.patch.object(os, 'stat', stat_):
            planned = {e['path'] for e in coldcopy.plan(userdata, live=True, only=None)[0]}
        self.assertTrue(swapped)
        self.assertIn('attachments/a1', planned)
        self.assertEqual([p for p in planned if p.startswith('attachments/a1/')], [])

    def test_a_pre_copied_file_removed_or_changed_in_the_copy_folder_meanwhile_is_copied_again(self):
        # The folder waits for the stop, often long: what someone removed or changed in it is never trusted.
        copied = self.stop_window_copies()

        def someone_edits_the_copy():
            [name] = self.copies()
            out = os.path.join(self.m.backups, name, 'userdata')
            os.remove(os.path.join(out, 'statev2.sqlite-wal'))
            with open(os.path.join(out, 'settings.json'), 'a') as f:
                f.write('x')
        self.adapter.on = {'stop': someone_edits_the_copy}
        with mock.patch.object(coldcopy, 'RACY_NS', 0):
            result = self.copy()
        self.assertEqual(sorted(copied), ['settings.json', 'statev2.sqlite-wal'])
        self.assert_the_copy_is_the_stopped_home(result['copy'])

    def test_a_pre_copy_is_kept_while_t3_may_be_down_and_removed_once_it_runs_again(self):
        # No home-sized delete may hold T3 down: after a failed stop the folder goes only once T3 runs, verified.
        self.distinct_stamps()

        def fails(*a):
            raise RuntimeError('the server did not go')
        with mock.patch.object(coldcopy, '_wait_stopped', fails), \
                mock.patch.object(coldcopy, '_wait_started', side_effect=RuntimeError('no server came up')), \
                self.assertRaises(RuntimeError):
            self.copy()
        self.assertEqual(len(self.copies()), 1)
        self.assertNotIn('drop-pre-copy', [step for step, _ in self.steps()])
        coldcopy.guard(config.load(), self.adapter, self.last_run()['id'])
        journal.settle(self.m.state, 'T3 runs; the kept folder is the owner\'s')

        with mock.patch.object(coldcopy, '_wait_stopped', fails), self.assertRaises(RuntimeError):
            self.copy()
        self.assertEqual(self.copies(), [], "the first run's pre-copy went first, this run's own once T3 ran again")
        drops = [s['data']['dest'] for s in self.last_run()['steps']
                 if s['step'] == 'drop-pre-copy' and s['phase'] == 'started']
        self.assertEqual(len(drops), 2)
        self.assertEqual(self.steps()[:2], [('drop-pre-copy', 'started'), ('drop-pre-copy', 'done')])

    def test_a_failed_removal_keeps_a_refusal_a_refusal_and_the_next_run_removes_the_folder(self):
        self.distinct_stamps()
        self.codes('pre', 3)
        with mock.patch.object(coldcopy.shutil, 'rmtree', side_effect=PermissionError(errno.EACCES, 'no')), \
                self.assertRaises(journal.Refused) as e:
            self.copy()
        self.assertIn('could not be removed', ' '.join(getattr(e.exception, '__notes__', ())))
        self.assertEqual(self.last_run()['end']['result'], 'refused')
        self.assertIsNone(journal.unfinished(self.m.state))
        [left] = self.copies()

        self.codes('pre', 0)
        result = self.copy(owner_says_go=True)
        self.assertEqual(self.copies(), [os.path.basename(result['copy'])])
        self.assertNotEqual(left, os.path.basename(result['copy']))
        self.assertEqual(self.steps()[:2], [('drop-pre-copy', 'started'), ('drop-pre-copy', 'done')])


class Guard(CopyBase):
    def test_a_copy_killed_while_t3_is_stopped_is_put_right_by_the_guard_and_reported(self):
        run = self.killed("on['stop'] = kill")
        self.assertEqual(self.steps(run)[-1], ('stop-service', 'started'))
        self.assertFalse(self.adapter.service()['active'], 'the fake stop ran')

        did = coldcopy.guard(config.load(), self.adapter, run['id'])
        self.assertEqual(did[0], 'started t3code.service')
        self.assertIn('post says 0', did[1])
        self.assertTrue(self.adapter.service()['active'])
        with open(os.path.join(self.m.state, 'guard.log')) as f:
            self.assertEqual(json.loads(f.readline())['run'], run['id'])
        # The killed run stays for the owner: check names it, and the next copy is refused until it is settled.
        code, result = check.run_check(config.load(), self.adapter)
        self.assertEqual(code, 1)
        self.assertIn('stopped half-way', json.dumps(result))
        with self.assertRaises(journal.Unfinished):
            self.copy()

    def test_the_guard_says_it_waits_then_waits_for_the_run_and_leaves_a_finished_one_alone(self):
        done = []
        checking, resume = threading.Event(), threading.Event()
        service = self.adapter.service

        def slow_check():
            checking.set()
            resume.wait(10)
            return service()

        with mock.patch.object(self.adapter, 'service', slow_check):
            with journal.run(self.m.state, 'copy') as r:
                with r.step('stop-service'):
                    pass
                t = threading.Thread(target=lambda: done.append(coldcopy.guard(config.load(), self.adapter, r.id)))
                t.start()
                self.assertTrue(coldcopy._guard_waiting(self.m.state, r.id), 'the run cannot see the guard waiting')
                self.assertFalse(checking.wait(0.3), 'the guard checked the service before the run ended')
                self.assertTrue(t.is_alive(), 'the guard did not wait for the run to end')
            try:
                # The guard woke first and is still checking T3 when rollout starts its rehearsal.
                self.assertTrue(checking.wait(10))
                with journal.run(self.m.state, 'rehearse', scratch=True):
                    with self.assertRaises(journal.Busy):
                        with journal.run(self.m.state, 'switch'):
                            self.fail('a second writer ran alongside rehearsal')
            finally:
                resume.set()
                t.join(10)
        self.assertEqual(done, [[]])
        self.assertEqual(self.calls(), [])

    def test_the_guard_starts_t3_left_stopped_by_a_failed_run(self):
        with self.assertRaises(OSError):
            with journal.run(self.m.state, 'copy') as r:
                with r.step('stop-service'):
                    self.adapter.stop()
                    raise OSError('the start failed too')
        self.assertEqual(coldcopy.guard(config.load(), self.adapter, r.id), ['started t3code.service'])

    def test_the_guard_never_starts_a_disabled_t3(self):
        # A back W1 that failed after its stop disables T3 on purpose (a half-restored home): the guard of a copy
        # run must not start it, whatever the copy run did.
        with self.assertRaises(OSError):
            with journal.run(self.m.state, 'copy') as r:
                with r.step('stop-service'):
                    self.adapter.stop()
                    raise OSError('the start failed too')
        self.adapter._svc(UnitFileState='disabled')
        did = coldcopy.guard(config.load(), self.adapter, r.id)
        self.assertIn('not enabled', did[0])
        self.assertFalse(self.adapter.service()['active'])

    def test_a_journal_the_guard_cannot_read_fails_open(self):
        # Should fix 4: unreadable, the guard cannot tell whether the run stopped T3: it puts T3 back anyway.
        os.makedirs(self.m.state, exist_ok=True)
        with open(os.path.join(self.m.state, 'journal.jsonl'), 'w') as f:
            f.write('not json\nnot json either\n')
        self.adapter.stop()
        did = coldcopy.guard(config.load(), self.adapter, 'some-run')
        self.assertIn('journal unreadable', did[0])
        self.assertEqual(did[1], 'started t3code.service')
        self.assertIn('post says 0', did[2])
        self.assertTrue(self.adapter.service()['active'])

    def test_a_copy_killed_while_waiting_for_a_quiet_point_needs_no_settling(self):
        # Nothing changed before the first step; the next copy runs and check only notes it.
        self.killed('coldcopy.wait_quiet = kill')
        self.assertIsNone(journal.unfinished(self.m.state))
        code, result = check.run_check(config.load(), self.adapter)
        self.assertEqual(code, 0, result)
        self.assertIn('stopped before its first step; it changed nothing', ' '.join(result['info']))
        self.copy(owner_says_go=True)
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_a_copy_killed_during_its_pre_copy_needs_no_settling(self):
        # T3 was never stopped; the folder has no manifest (never used) and is named for the owner.
        self.killed('coldcopy._precopy_file = kill')
        self.assertIsNone(journal.unfinished(self.m.state))
        [name] = self.copies()
        self.assertEqual([f for f, _ in coldcopy.incomplete_copies(self.m.backups)],
                         [os.path.join(self.m.backups, name)])
        code, result = check.run_check(config.load(), self.adapter)
        self.assertEqual(code, 0, result)
        self.assertIn('its own pre-copy folder', ' '.join(result['info']))
        # The next run removes it first: the journal names it as that run's pre-copy, the run never copied at a
        # stop, and the folder's mark names that run; a folder of the same name another run marked stays.
        self.distinct_stamps()
        mark = os.path.join(self.m.backups, name, coldcopy.PRE_COPY_MARK)
        with open(mark) as f:
            own = f.read()
        with open(mark, 'w') as f:
            f.write('another-run')
        first = self.copy(owner_says_go=True)
        self.assertEqual(self.copies(), sorted([name, os.path.basename(first['copy'])]))
        with open(mark, 'w') as f:
            f.write(own)
        second = self.copy(owner_says_go=True)
        self.assertEqual(self.copies(), sorted([os.path.basename(first['copy']), os.path.basename(second['copy'])]))

    def test_a_copy_killed_mid_copy_has_no_manifest_and_the_guard_starts_t3(self):
        run = self.killed('''
real = coldcopy._patch_file
def patch_file(src, dst, *args):
    if src.endswith('settings.json'):
        kill()
    return real(src, dst, *args)
coldcopy._patch_file = patch_file''')
        self.assertEqual(self.steps(run)[-1], ('cold-copy', 'started'))
        [name] = self.copies()
        with self.assertRaises(coldcopy.Incomplete):
            coldcopy.read_manifest(os.path.join(self.m.backups, name))
        did = coldcopy.guard(config.load(), self.adapter, run['id'])
        self.assertEqual(did[0], 'started t3code.service')
        self.assertTrue(self.adapter.service()['active'])
        with self.assertRaises(journal.Unfinished):
            self.copy()

    def test_a_copy_killed_just_before_its_manifest_is_never_used(self):
        run = self.killed('''
real_rename = os.rename
os.rename = lambda src, dst: kill() if dst.endswith('manifest.json') else real_rename(src, dst)''')
        self.assertEqual(self.steps(run)[-1], ('manifest', 'started'))
        dest = os.path.join(self.m.backups, self.copies()[0])
        self.assertTrue(os.path.exists(os.path.join(dest, '.manifest.json.tmp')))
        with self.assertRaises(coldcopy.Incomplete):
            coldcopy.verify_copy(dest)
        self.assertEqual(coldcopy.guard(config.load(), self.adapter, run['id'])[0], 'started t3code.service')

    def test_a_copy_killed_during_the_restart_is_whole_and_the_guard_runs_the_post_hooks(self):
        run = self.killed("on['start'] = kill")
        self.assertEqual(self.steps(run)[-1], ('manifest', 'done'))
        dest = os.path.join(self.m.backups, self.copies()[0])
        self.assertEqual(coldcopy.verify_copy(dest)['liveVersion'], fx.LIVE)
        # The run's pre hooks set the host pause; resume waits for the run (#2627 S3), and its guard ends it.
        marker = pause.marker_path(self.m.state)
        self.assertTrue(os.path.exists(marker))
        cfg, err = config.load(), io.StringIO()
        self.assertEqual(check.main(['resume'], out=io.StringIO(), err=err), 1)
        self.assertIn('its own post hooks (or its guard) come first', err.getvalue())
        did = coldcopy.guard(cfg, self.adapter, run['id'])
        self.assertEqual(len(did), 1)  # the service already runs; only the post hooks
        self.assertIn('post says 0', did[0])
        self.assertFalse(os.path.exists(marker))
        with self.assertRaises(journal.Unfinished):
            self.copy()

    def test_an_unknown_run_or_one_that_never_stopped_t3_is_left_alone(self):
        self.adapter.stop()
        self.assertEqual(coldcopy.guard(config.load(), self.adapter, 'no-such-run'), [])
        self.assertEqual(self.calls(), ['stop'])


class Barrier(fx.PreStopFailures, CopyBase):
    """#886 S10: the practice stop too waits for every run to pause, not for a quiet point."""

    update = CopyBase.copy

    def setUp(self):
        super().setUp()
        self.barrier = fx.FakeBarrier(self.m)
        self.m.spawn_server(fx.LIVE)
        self.configure(quietCommand=None, pauseWaitSeconds=1)
        patcher = mock.patch.multiple(barrier, POLL=0.01, LIFT_WAIT=0.2)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_stop_lies_between_raise_and_lift(self):
        with pause.hooks_lock(self.m.state):
            pause.mark(self.m.state, 't3-golive copy', 'previous', runId='earlier')
        self.copy()
        self.assertIsNone(pause.read(self.m.state))
        self.assertEqual(self.calls().count('post'), 1)
        self.assertEqual([c for c in self.calls() if c in ('raise', 'stop', 'start', 'lift')],
                         ['raise', 'stop', 'start', 'lift'])

    def test_a_dead_guard_and_failed_post_hook_still_release_this_copy(self):
        self.adapter.guard_alive = False
        self.codes('post', 4)
        with self.assertRaisesRegex(RuntimeError, 'guard .*not running.*post hook failed.*exited 4'):
            self.copy()
        self.assertIsNone(self.barrier.barrier)
        self.assertFalse(barrier.needs_lift(self.last_run()))
        self.assertIsNotNone(journal.unfinished(self.m.state))
        self.assertNotIn('stop', self.calls())

    def test_a_marker_sync_error_still_lifts_the_copy_barrier(self):
        self.adapter.guard_alive = False
        with (
            mock.patch.object(pause, '_fsync_dir', side_effect=[None, OSError('cannot sync marker')]),
            self.assertRaisesRegex(RuntimeError, 'guard .*not running.*cannot sync marker'),
        ):
            self.copy()
        self.assertIsNone(self.barrier.barrier)
        self.assertFalse(barrier.needs_lift(self.last_run()))
        self.assertIsNotNone(journal.unfinished(self.m.state))
        self.assertNotIn('stop', self.calls())

    def test_a_copy_that_dies_while_it_waits_leaves_no_barrier_and_nothing_to_settle(self):
        self.barrier.busy = lambda: [{'title': 'Long build', 'why': 'tool call running'}]
        with mock.patch.object(barrier, 'busy', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.copy()
        self.assertIsNotNone(self.barrier.barrier)
        self.assertIsNone(journal.unfinished(self.m.state))
        coldcopy.guard(config.load(), self.adapter, self.last_run()['id'])
        self.assertIsNone(self.barrier.barrier)
        self.assertNotIn('stop', self.calls())


class Restore(CopyBase):
    def setUp(self):
        super().setUp()
        self.dest = self.copy(owner_says_go=True)['copy']
        self.userdata = self.m.path('home/userdata')
        self.copied = sha(os.path.join(self.dest, 'userdata/statev2.sqlite'))
        # Life goes on after the copy; then the service is stopped (rehearse / back do that).
        self.m.write('home/userdata/statev2.sqlite', b'SQLite format 3\0' + b'newer' * 900)
        self.m.write('home/userdata/statev2.sqlite-wal', b'newer wal')
        self.m.write('home/userdata/settings.json', '{"newer": true}')
        self.adapter.stop()
        self.newer = {n: sha(os.path.join(self.userdata, n)) for n in os.listdir(self.userdata)
                      if os.path.isfile(os.path.join(self.userdata, n)) and not n.startswith('server-owner.sqlite')}

    def restore(self, **kw):
        try:
            with journal.run(self.m.state, 'back') as r:
                with r.step('restore') as facts:
                    facts.update(coldcopy.restore(r, kw.pop('dest', self.dest), self.m.home,
                                                  **{'from_home': self.m.home, 'version': fx.LIVE, **kw}))
        except Exception:
            journal.settle(self.m.state, 'test: looked at the home')
            raise
        return facts

    def all_hashes(self):
        """Every file of the home's userdata but the ownership lock (a server holding it may write to it)."""
        return {sha(os.path.join(self.userdata, n)) for n in os.listdir(self.userdata)
                if os.path.isfile(os.path.join(self.userdata, n)) and not n.startswith('server-owner.sqlite')}

    def test_restore_puts_the_copy_back_and_moves_the_old_files_aside(self):
        facts = self.restore()
        self.assertEqual(sha(os.path.join(self.userdata, 'statev2.sqlite')), self.copied)
        self.assertEqual(sha(os.path.join(self.userdata, 'settings.json')),
                         sha(os.path.join(self.dest, 'userdata/settings.json')))
        self.assertEqual(sorted(facts['restored']), ['settings.json', 'statev2.sqlite', 'statev2.sqlite-wal'])
        # Nothing was deleted: every file the home had is still there, under a name with a time in it.
        self.assertLessEqual(set(self.newer.values()), self.all_hashes())
        self.assertEqual(sorted(n.split('.golive-aside-')[0] for n in facts['movedAside']),
                         ['settings.json', 'statev2.sqlite', 'statev2.sqlite-shm', 'statev2.sqlite-wal'])
        self.assertFalse(os.path.exists(os.path.join(self.userdata, 'statev2.sqlite-shm')), 'a stale -shm stayed')
        self.assertFalse([n for n in os.listdir(self.userdata) if '.golive-restore-' in n], 'temps left behind')
        # The copy itself is untouched and can be used again.
        coldcopy.verify_copy(self.dest)
        self.assertEqual(journal.read(self.m.state)[0][-1]['end']['result'], 'ok')

    @mock.patch.object(coldcopy, 'supports_reflink', lambda *_: False)
    def test_a_stopped_restore_s_temp_files_are_removed_and_count_as_free(self):
        # r1 correctness nit 5: they stayed forever and were not counted in the free-space check.
        leftover = ('.statev2.sqlite.golive-restore-20260101T000000Z',
                    '.statev2.sqlite-wal.golive-restore-20260101T000000Z-aside')
        for n in leftover:
            self.m.write(f'home/userdata/{n}', b't' * (3 * coldcopy.MB))
        files, want = coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        need = (sum(files[n]['bytes'] for n in want)
                + sum(os.path.getsize(os.path.join(self.userdata, n)) for n in coldcopy._replaced(self.userdata,
                                                                                               coldcopy.DEFAULT_RESTORE)))

        def free(_path, room=need - 5 * coldcopy.MB):  # they count once they are gone, never before
            return room + sum(3 * coldcopy.MB for n in leftover if not os.path.exists(os.path.join(self.userdata, n)))
        with mock.patch.object(coldcopy, '_free_bytes', free):
            with self.assertRaises(OSError):
                coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
            facts = self.restore()
        self.assertEqual(facts['removedTemps'], sorted(leftover))
        self.assertFalse([n for n in os.listdir(self.userdata) if coldcopy.RESTORE_TEMP in n])
        # Life goes on after the restore (a home that is exactly the copy's would keep nothing: alreadyRestored).
        self.m.write('home/userdata/settings.json', '{"after the restore": true}')
        need = (sum(files[n]['bytes'] for n in want)
                + sum(os.path.getsize(os.path.join(self.userdata, n)) for n in coldcopy._replaced(self.userdata,
                                                                                               coldcopy.DEFAULT_RESTORE)))
        with mock.patch.object(coldcopy, '_free_bytes', return_value=need):
            coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        with mock.patch.object(coldcopy, '_free_bytes', return_value=need - 1), self.assertRaises(OSError) as e:
            coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        self.assertIn('kept copy of each file it replaces', str(e.exception))

    def test_a_restore_with_reflinks_needs_their_overhead_not_two_databases(self):
        # The way back after a failed switch: the switch no longer keeps room for whole databases.
        files, want = coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        put = sum(files[n]['bytes'] for n in want)
        with mock.patch.object(coldcopy, '_free_bytes', return_value=10 * coldcopy.MB + put), \
                mock.patch.object(coldcopy, 'supports_reflink', return_value=True):
            coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE,
                                  floor_bytes=10 * coldcopy.MB)
            with self.assertRaises(OSError):
                coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE,
                                      floor_bytes=11 * coldcopy.MB)

    def test_a_restore_reads_its_temp_files_back_from_disk(self):
        # r2 nit: the temps were hashed only as written, not read back from disk like the kept files.
        real = coldcopy._hash
        with mock.patch.object(coldcopy, '_hash', lambda path, *a, **kw: 'torn' if coldcopy.RESTORE_TEMP in path
                               and not path.endswith('-aside') else real(path, *a, **kw)):
            with self.assertRaises(coldcopy.Incomplete) as e:
                self.restore()
        self.assertIn('does not read back', str(e.exception))
        self.assertEqual(self.all_hashes() - {sha(os.path.join(self.dest, 'userdata', n)) for n in
                                              ('statev2.sqlite', 'statev2.sqlite-wal', 'settings.json')},
                         set(self.newer.values()), 'the home was changed')
        self.assertFalse([n for n in os.listdir(self.userdata) if coldcopy.ASIDE in n], 'kept before checked')

    def test_a_finished_restore_leaves_no_record(self):
        facts = self.restore()
        self.assertFalse(os.path.lexists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))
        self.assertEqual(facts['alsoKept'], [])
        self.assertIsNone(coldcopy.stopped_restore(self.m.home))

    def test_an_unreadable_record_of_a_stopped_restore_is_refused_before_any_change(self):
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'oldHome': [], 'names': ['../x']}))
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home)
        self.assertIn('which kept files are the old home is unknown', str(e.exception))
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', '{"oldHome": ')
        for call in (lambda: coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE),
                     self.restore):
            with self.assertRaises(RuntimeError) as e:
                call()
            self.assertIn('which kept files are the old home is unknown', str(e.exception))
        self.assertEqual(self.all_hashes() - {sha(os.path.join(self.userdata, coldcopy.RESTORE_MARK))},
                         set(self.newer.values()))

    def test_a_record_whose_kept_files_were_put_back_by_hand_keeps_the_home_as_the_old_home(self):
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'copy': self.dest, 'oldHome': [
            f'{n}.golive-aside-20260101T000000Z' for n in ('statev2.sqlite', 'statev2.sqlite-wal', 'statev2.sqlite-shm')]}))
        facts = self.restore()
        self.assertIn('staleRecord', facts)
        self.assertEqual(facts['staleKept'], [])
        self.assertEqual(sorted(n.split(coldcopy.ASIDE)[0] for n in facts['movedAside']),
                         ['settings.json', 'statev2.sqlite', 'statev2.sqlite-shm', 'statev2.sqlite-wal'])
        self.assertLessEqual(set(self.newer.values()), self.all_hashes())
        self.assertFalse(os.path.lexists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))

    def test_a_stale_record_names_the_kept_files_it_named_that_are_still_there(self):
        # r4 data nit 2: when a record went stale, what earlier reruns kept (alsoKept) was named nowhere.
        stamp = '20260101T000000Z'
        old = [f'{n}{coldcopy.ASIDE}{stamp}' for n in ('statev2.sqlite', 'statev2.sqlite-wal', 'statev2.sqlite-shm')]
        copied_back = f'settings.json{coldcopy.ASIDE}{stamp}'
        shutil.copy2(os.path.join(self.userdata, 'settings.json'), os.path.join(self.userdata, copied_back))
        also = f'statev2.sqlite{coldcopy.ASIDE}20260101T000001Z'
        self.m.write(f'home/userdata/{also}', b'what a T3 wrote on the half-way home')
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}',
                     json.dumps({'copy': self.dest, 'oldHome': old + [copied_back], 'alsoKept': [also]}))
        facts = self.restore()
        self.assertEqual(facts['staleKept'], [copied_back, also])
        self.assertIn(also, facts['staleRecord'])
        self.assertIn(copied_back, facts['staleRecord'])
        self.assertTrue(os.path.exists(os.path.join(self.userdata, also)))

    def test_a_kept_file_gone_from_both_its_kept_name_and_the_home_is_not_moved_back(self):
        # r4 data nit 3: a kept file deleted by mistake counted as moved back, and the record went stale.
        stamp = '20260101T000000Z'
        old = [f'{n}{coldcopy.ASIDE}{stamp}' for n in ('statev2.sqlite', 'statev2.sqlite-wal', 'statev2.sqlite-shm',
                                                       'settings.json')]
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'oldHome': old}))
        os.unlink(os.path.join(self.userdata, 'settings.json'))
        os.unlink(os.path.join(self.userdata, 'statev2.sqlite-shm'))  # a -shm need not be anywhere
        before = self.all_hashes()
        for call in (lambda: coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE),
                     self.restore):
            with self.assertRaises(RuntimeError) as e:
                call()
            self.assertIn(f'settings.json{coldcopy.ASIDE}{stamp} gone from the home too', str(e.exception))
            self.assertNotIn('statev2.sqlite-shm' + coldcopy.ASIDE, str(e.exception).split('gone from the home')[1])
        self.assertEqual(self.all_hashes(), before)

    def test_restore_checks_the_disk_again_under_the_ownership_lock(self):
        # r4 correctness nit 2: the disk was checked only before the lock was taken.
        locked, real = [], coldcopy.hold_owner_lock

        def hold(*a, **kw):
            locked.append(True)
            return real(*a, **kw)
        with mock.patch.object(coldcopy, 'hold_owner_lock', hold), \
                mock.patch.object(coldcopy, '_free_bytes', lambda path: 0 if locked else 1 << 50), \
                self.assertRaises(OSError) as e:
            self.restore()
        self.assertIn('not enough free disk', str(e.exception))
        self.assertEqual(self.all_hashes(), set(self.newer.values()))

    def test_a_refusal_for_restore_disk_names_kept_files_and_apart_the_ones_a_stopped_restore_needs(self):
        # r3 data 1: the refusal named nothing of the old home, so the owner could not see where the disk went.
        old = 'statev2.sqlite.golive-aside-20260101T000000Z'
        also = 'statev2.sqlite.golive-aside-20260101T000001Z'
        other = 'settings.json.golive-aside-20250101T000000Z'
        for n in (old, also, other):
            self.m.write(f'home/userdata/{n}', b'old')
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'oldHome': [old], 'alsoKept': [also]}))
        with mock.patch.object(coldcopy, '_free_bytes', return_value=0), self.assertRaises(OSError) as e:
            coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        may_go, must_stay = str(e.exception).split('they must stay until it is done')
        self.assertIn(os.path.join(self.userdata, other), may_go)
        self.assertNotIn(old, may_go)
        self.assertNotIn(also, may_go)
        self.assertIn(os.path.join(self.userdata, old), must_stay)
        self.assertIn(os.path.join(self.userdata, also), must_stay)

    def test_a_rerun_after_a_finished_restore_never_names_the_restored_data_as_the_old_home(self):
        # r3 correctness nit 2: killed right after the record was removed, before the step ended. The rerun found
        # no record and kept the restored (copy's) data as the "old home".
        first = self.restore()
        before = sorted(os.listdir(self.userdata))
        again = self.restore()
        self.assertEqual(again['movedAside'], [])
        self.assertIn('alreadyRestored', again)
        self.assertEqual(sorted(os.listdir(self.userdata)), before, 'the restored data was kept again')
        self.assertLessEqual(set(self.newer.values()), self.all_hashes())
        self.assertTrue(all(os.path.exists(os.path.join(self.userdata, n)) for n in first['movedAside']))
        # A home that differs in one file is kept whole as before.
        self.m.write('home/userdata/settings.json', '{"changed": true}')
        third = self.restore()
        self.assertNotIn('alreadyRestored', third)
        self.assertEqual(sorted(n.split(coldcopy.ASIDE)[0] for n in third['movedAside']),
                         ['settings.json', 'statev2.sqlite', 'statev2.sqlite-wal'])

    def test_a_record_put_back_in_full_by_moving_or_copying_is_stale(self):
        stamp = '20260101T000000Z'
        names = {n: f'{n}{coldcopy.ASIDE}{stamp}' for n in ('statev2.sqlite', 'statev2.sqlite-wal',
                                                           'statev2.sqlite-shm', 'settings.json')}
        for n, k in names.items():  # the home is the old home; its kept files are copies of it
            shutil.copy2(os.path.join(self.userdata, n), os.path.join(self.userdata, k))
        os.unlink(os.path.join(self.userdata, names['statev2.sqlite']))  # moved back
        os.unlink(os.path.join(self.userdata, 'statev2.sqlite-shm'))      # the kept -shm need not go back
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'copy': self.dest,
                                                                         'oldHome': sorted(names.values())}))
        self.assertIsNone(coldcopy.stopped_restore(self.m.home))
        self.assertIn('staleRecord', self.restore())

    def test_a_moved_back_record_with_no_copy_and_no_sums_is_refused_not_stale(self):
        # Fork #244 item 3: a record that names no readable copy and holds no SHA256 of its kept files cannot tell
        # a kept file moved back from one deleted with the half-way home's file left in its place: it refuses.
        stamp = '20260101T000000Z'
        names = {n: f'{n}{coldcopy.ASIDE}{stamp}' for n in ('statev2.sqlite', 'statev2.sqlite-wal',
                                                           'statev2.sqlite-shm', 'settings.json')}
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', json.dumps({'oldHome': sorted(names.values())}))
        before = self.all_hashes()
        for call in (lambda: coldcopy.stopped_restore(self.m.home),
                     lambda: coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE),
                     self.restore):
            with self.assertRaises(RuntimeError) as e:
                call()
            self.assertIn('the record names no copy', str(e.exception))
            self.assertIn('remove the record once the home is right', str(e.exception))
        self.assertEqual(self.all_hashes(), before)

    def test_a_restore_stopped_at_any_point_loses_nothing_and_never_pairs_a_wal_wrongly(self):
        # Should fix 2: was "moved aside one by one", which could leave a -wal without its database.
        stops = kill_at_each_change(self, self.restore, self.assert_whole_home)
        self.assertGreaterEqual(stops, 8)

    def assert_whole_home(self):
        """After a stop anywhere: no -wal without its database, the database paired only with its own WAL (or
        none), and every file the home had still there under some name."""
        def h(n):
            p = os.path.join(self.userdata, n)
            return sha(p) if os.path.exists(p) else None
        db, wal = h('statev2.sqlite'), h('statev2.sqlite-wal')
        new_db, new_wal = (sha(os.path.join(self.dest, 'userdata', n)) for n in ('statev2.sqlite', 'statev2.sqlite-wal'))
        self.assertIsNotNone(db, 'the home has no database')
        self.assertIn((db, wal), {(self.newer['statev2.sqlite'], self.newer['statev2.sqlite-wal']),
                                  (self.newer['statev2.sqlite'], None), (new_db, None), (new_db, new_wal)})
        if h('statev2.sqlite-shm') is not None:
            self.assertEqual((db, wal), (self.newer['statev2.sqlite'], self.newer['statev2.sqlite-wal']))
        self.assertLessEqual(set(self.newer.values()), self.all_hashes(), 'a file of the home was lost')

    def test_restore_takes_only_a_copy_of_that_home_under_that_build(self):
        for kw in ({'version': '0.1.8'}, {'from_home': self.m.path('another-home')}):
            with self.subTest(**kw):
                with self.assertRaises(coldcopy.WrongCopy):
                    self.restore(**kw)
                with self.assertRaises(coldcopy.WrongCopy):
                    coldcopy.read_manifest(self.dest, kw.get('from_home', self.m.home), kw.get('version', fx.LIVE))
        self.assertEqual(self.all_hashes(), set(self.newer.values()))

    def test_a_copy_without_a_finished_manifest_is_never_used(self):
        os.rename(os.path.join(self.dest, 'manifest.json'), os.path.join(self.dest, 'manifest.json.x'))
        with self.assertRaises(coldcopy.Incomplete):
            self.restore()
        self.m.write(os.path.relpath(os.path.join(self.dest, 'manifest.json'), self.m.root),
                     json.dumps({'manifestVersion': 1, 'complete': False, 'files': []}))
        with self.assertRaises(coldcopy.Incomplete):
            self.restore()
        self.assertEqual(self.all_hashes(), set(self.newer.values()), 'the home was changed')

    def test_a_copy_that_does_not_match_its_manifest_is_never_used(self):
        with open(os.path.join(self.dest, 'userdata/statev2.sqlite'), 'r+b') as f:
            f.write(b'X')
        with self.assertRaises(coldcopy.Incomplete) as e:
            self.restore()
        self.assertIn('does not match its manifest', str(e.exception))
        self.assertEqual(self.all_hashes(), set(self.newer.values()))
        with self.assertRaises(coldcopy.Incomplete):
            coldcopy.verify_copy(self.dest)

    def test_restore_is_refused_while_a_server_owns_the_home(self):
        p = subprocess.Popen([sys.executable, '-I', '-c', HOLD_OWNER, os.path.join(self.userdata, 'server-owner.sqlite')],
                             stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
        self.addCleanup(fx.kill, p)
        self.assertEqual(p.stdout.readline().strip(), 'ready')
        with self.assertRaises(TimeoutError):
            self.restore()
        self.assertEqual(self.all_hashes(), set(self.newer.values()))

    def test_restore_is_a_change_and_runs_only_inside_a_step(self):
        with journal.run(self.m.state, 'back') as r:
            with self.assertRaises(RuntimeError) as e:
                coldcopy.restore(r, self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        self.assertIn('outside a journalled step', str(e.exception))
        self.assertEqual(self.all_hashes(), set(self.newer.values()))

    def test_plan_restore_is_the_read_only_pre_check(self):
        files, want = coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        self.assertEqual(sorted(want), ['settings.json', 'statev2.sqlite', 'statev2.sqlite-wal'])
        self.assertEqual(self.all_hashes(), set(self.newer.values()))
        with open(os.path.join(self.dest, 'userdata/settings.json'), 'a') as f:
            f.write(' ')
        with self.assertRaises(journal.Refused):
            with journal.run(self.m.state, 'back') as r:
                try:
                    coldcopy.plan_restore(self.dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
                except coldcopy.Incomplete as e:
                    raise journal.Refused(str(e)) from None
        self.assertIsNone(journal.unfinished(self.m.state), 'a refused pre-check needs no settling')

    def test_restore_takes_top_level_names_only(self):
        for bad in ('../settings.json', 'attachments/a1/photo.png', '..', ''):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.restore(names=(bad,))

    def test_a_copy_with_no_database_is_refused(self):
        os.rename(os.path.join(self.dest, 'manifest.json'), os.path.join(self.dest, 'm'))
        with open(os.path.join(self.dest, 'm')) as f:
            m = json.load(f)
        m['files'] = [e for e in m['files'] if not e['path'].startswith('statev2')]
        self.m.write(os.path.relpath(os.path.join(self.dest, 'manifest.json'), self.m.root), json.dumps(m))
        with self.assertRaises(coldcopy.Incomplete):
            self.restore()


def kill_at_each_change(test, restore, check, after_stop=None):
    """Stop a restore at each change it makes to the home (a file copy, a link, an unlink or a rename: the restore
    has no clean-up, so stopping on an error there is a kill), call after_stop() (if given: what may happen before
    anyone looks, such as T3 starting at boot) and check() on what is left, then run the restore again (it must
    finish) and check() again; the home is put back between tries. Returns how many stops were tried."""
    userdata = test.userdata
    saved = tempfile.mkdtemp(prefix='golive-home-', dir=test.m.root)
    names = [n for n in os.listdir(userdata) if os.path.isfile(os.path.join(userdata, n))]
    for n in names:
        shutil.copy2(os.path.join(userdata, n), saved)
    real = {f: getattr(os, f) for f in ('link', 'unlink', 'rename')}
    real_copy = coldcopy._copy_file
    stop = 0
    while True:
        count = [0]

        def counted(f):
            def call(*args, **kw):
                count[0] += 1
                if count[0] > stop:
                    raise OSError(errno.EIO, f'stopped before change {count[0]}')
                return (real_copy if f == 'copy' else real[f])(*args, **kw)
            return call
        with mock.patch.multiple(coldcopy.os, **{f: counted(f) for f in real}), \
                mock.patch.object(coldcopy, '_copy_file', counted('copy')):
            try:
                restore()
                finished = True
            except OSError:
                finished = False
        with test.subTest(stop=stop):
            if not finished and after_stop is not None:
                after_stop()
            check()
            if not finished:
                with mock.patch.object(coldcopy, '_stamp', return_value=f'20990101T0000{stop:02d}Z'):
                    restore()
                check()
        if finished:
            return stop
        for n in os.listdir(userdata):  # put the home back for the next try (test files only)
            if os.path.isfile(os.path.join(userdata, n)) and not n.startswith('server-owner.sqlite'):
                os.unlink(os.path.join(userdata, n))
        for n in names:
            shutil.copy2(os.path.join(saved, n), userdata)
        stop += 1


class RealSqlite(CopyBase):
    """A real WAL-mode SQLite database with commits only in its -wal (and a -shm that is not copied)."""

    def setUp(self):
        super().setUp()
        self.userdata = self.m.path('home/userdata')
        self.db = os.path.join(self.userdata, 'statev2.sqlite')
        for n in ('statev2.sqlite', 'statev2.sqlite-wal', 'statev2.sqlite-shm'):
            os.remove(os.path.join(self.userdata, n))
        self.write_rows(50, 'checkpoint')
        self.write_rows(30, 'leave-in-wal')

    def write_rows(self, n, how, db=None):
        subprocess.run([sys.executable, '-I', '-c', WAL_WRITER, db or self.db, str(n), how], check=True, timeout=60,
                       stdin=subprocess.DEVNULL)

    def open_rows(self, folder, with_wal=True):
        """(integrity_check, rows) of the database in folder, opened from a scratch copy of the database and its
        -wal only (no -shm: SQLite rebuilds it), so opening it changes nothing here."""
        scratch = tempfile.mkdtemp(prefix='golive-open-', dir=self.m.root)
        for n in ('statev2.sqlite',) + (('statev2.sqlite-wal',) if with_wal else ()):
            if os.path.exists(os.path.join(folder, n)):
                shutil.copy2(os.path.join(folder, n), scratch)
        c = sqlite3.connect(os.path.join(scratch, 'statev2.sqlite'))
        try:
            return c.execute('PRAGMA integrity_check').fetchone()[0], c.execute('SELECT count(*) FROM t').fetchone()[0]
        finally:
            c.close()

    def test_a_cold_copy_of_a_wal_mode_database_opens_whole_with_every_commit(self):
        self.assertTrue(os.path.exists(self.db + '-shm'))
        self.assertGreater(os.path.getsize(self.db + '-wal'), 0)
        self.assertEqual(self.open_rows(self.userdata, with_wal=False), ('ok', 50), '30 commits are only in the WAL')
        dest = self.copy(owner_says_go=True)['copy']
        copied = os.path.join(dest, 'userdata')
        self.assertFalse(os.path.exists(os.path.join(copied, 'statev2.sqlite-shm')))
        self.assertEqual(self.open_rows(copied), ('ok', 80))

    def test_a_restore_of_a_wal_mode_database_stopped_anywhere_opens_whole(self):
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')    # life goes on: the database file changes,
        self.write_rows(20, 'leave-in-wal')  # and a new WAL holds more
        self.assertEqual(self.open_rows(self.userdata), ('ok', 120))
        self.adapter.stop()
        old = {n: sha(os.path.join(self.userdata, n)) for n in ('statev2.sqlite', 'statev2.sqlite-wal',
                                                                 'statev2.sqlite-shm', 'settings.json')}

        def restore():
            with journal.run(self.m.state, 'back') as r:
                with r.step('restore'):
                    coldcopy.restore(r, dest, self.m.home, from_home=self.m.home, version=fx.LIVE)

        def check_home():
            integrity, rows = self.open_rows(self.userdata)
            self.assertEqual(integrity, 'ok')
            self.assertIn(rows, (120, 100, 50, 80), 'neither the old nor the copied database')
            have = {sha(os.path.join(self.userdata, n)) for n in os.listdir(self.userdata)
                    if os.path.isfile(os.path.join(self.userdata, n)) and not n.startswith('server-owner')}
            self.assertLessEqual(set(old.values()), have, 'a file of the home was lost')
            if os.path.exists(self.db + '-wal'):
                self.assertTrue(os.path.exists(self.db))

        def settled_restore():
            try:
                restore()
            except Exception:
                journal.settle(self.m.state, 'test: looked at the home')
                raise
        kill_at_each_change(self, settled_restore, check_home)
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def test_t3_started_after_a_restore_stopped_anywhere_never_changes_the_kept_old_files(self):
        # r1 data-safety A: the kept database was a hard link to the live one. Stopped between the companion
        # unlinks and the database rename, then T3 started at boot: its writes went into the kept database too,
        # and the kept pair mixed old and new pages (and passed integrity_check).
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()

        mark = os.path.join(self.userdata, coldcopy.RESTORE_MARK)
        seen = {}

        def restore():
            seen.clear()
            seen['record'] = os.path.exists(mark)  # a restore before this one stopped after it named the old home
            try:
                with journal.run(self.m.state, 'back') as r, r.step('restore'):
                    seen['result'] = coldcopy.restore(r, dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
            except Exception:
                journal.settle(self.m.state, 'test: looked at the home')
                raise

        def t3_starts():  # the enabled service starts T3 at boot; it opens what the home holds and writes
            if os.path.exists(self.db):
                c = sqlite3.connect(self.db)
                c.execute("UPDATE t SET body='NEW SERVER' WHERE id <= 3")
                c.commit()
                c.close()

        def kept_files_are_the_old_home():
            # The old home is what the record names after a stop, and the result's movedAside after a rerun (r2
            # data N1: a rerun's newest kept set was the half-way home, and nothing said which set was the old one).
            if 'result' not in seen:
                if not os.path.exists(mark):  # stopped before anything left the home: the home is the old home
                    self.assertEqual(self.open_rows(self.userdata)[1], 120)
                    return
                with open(mark) as f:
                    old_home = json.load(f)['oldHome']
                new_server_writes = 0
            else:
                old_home = seen['result']['movedAside']
                # A rerun with no record found the home whole (the old home), so T3's writes there belong to it.
                new_server_writes = None if not seen['record'] else 0
            kept = {n.split(coldcopy.ASIDE)[0]: n for n in old_home}
            # The home before the first restore had all four; a T3 that started on a whole home and closed cleanly
            # checkpointed its WAL away, so then the home (the old home) has no WAL and no -shm.
            whole = {'statev2.sqlite', 'settings.json'} | ({'statev2.sqlite-wal', 'statev2.sqlite-shm'}
                                                           if new_server_writes is not None else set())
            self.assertLessEqual(whole, set(kept), 'the old home is not named whole')
            scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
            for n in ('statev2.sqlite', 'statev2.sqlite-wal'):
                if n in kept:
                    shutil.copy2(os.path.join(self.userdata, kept[n]), os.path.join(scratch, n))
            c = sqlite3.connect(os.path.join(scratch, 'statev2.sqlite'))
            try:
                self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(c.execute('SELECT count(*) FROM t').fetchone()[0], 120)
                if new_server_writes is not None:
                    self.assertEqual(c.execute("SELECT count(*) FROM t WHERE body='NEW SERVER'").fetchone()[0], 0,
                                     'a T3 started after the stop changed the kept old files')
            finally:
                c.close()
            if 'result' in seen and seen['record']:
                # What a T3 started on the half-way home wrote is kept too (alsoKept), never lost.
                also = {n.split(coldcopy.ASIDE)[0] for n in seen['result']['alsoKept']}
                self.assertNotIn('settings.json', also, 'an unchanged file was kept again')
                self.assertIn('statev2.sqlite', also, 'what T3 wrote on the half-way home was not kept')
        stops = kill_at_each_change(self, restore, kept_files_are_the_old_home, after_stop=t3_starts)
        self.assertGreaterEqual(stops, 12)

    def test_newest_kept_set_after_a_rerun_is_the_old_home(self):
        # r2 data N1 (the lens probe RerunAsideProbe, as written): stopped between the WAL unlink and the database
        # rename, the rerun kept the half-way home (database and settings, no WAL) as the newest "old" set.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()

        def restore(stamp):
            with mock.patch.object(coldcopy, '_stamp', return_value=stamp), \
                    journal.run(self.m.state, 'back') as r, r.step('restore'):
                return coldcopy.restore(r, dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        real = os.rename

        def rn(a, b, *k, **kw):
            if b.endswith('statev2.sqlite'):
                raise OSError(5, 'killed before the db rename')
            return real(a, b, *k, **kw)
        with mock.patch.object(coldcopy.os, 'rename', rn), self.assertRaises(OSError):
            restore('20990101T000001Z')
        journal.settle(self.m.state, 'probe')
        self.assertFalse(os.path.exists(self.db + '-wal'), 'not stopped where the probe means')
        result = restore('20990101T000002Z')
        newest = {n.split(coldcopy.ASIDE)[0] for n in result['movedAside']}
        self.assertIn('statev2.sqlite-wal', newest)
        # Nothing new was in the half-way home, so nothing was kept again; the named set opens with every commit.
        self.assertEqual(result['alsoKept'], [])
        self.assertTrue(all('20990101T000001Z' in n for n in result['movedAside']), result['movedAside'])
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        for n in result['movedAside']:
            if n.startswith('statev2.sqlite.') or n.startswith('statev2.sqlite-wal.'):
                shutil.copy2(os.path.join(self.userdata, n), os.path.join(scratch, n.split(coldcopy.ASIDE)[0]))
        self.assertEqual(self.open_rows(scratch), ('ok', 120))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))


    def stop_before_the_db_rename(self, dest, stamp):
        """A restore stopped between the WAL removal and the database rename (the r2 probe's stop)."""
        real = os.rename

        def rn(a, b, *k, **kw):
            if b.endswith('statev2.sqlite'):
                raise OSError(5, 'killed before the db rename')
            return real(a, b, *k, **kw)
        with mock.patch.object(coldcopy.os, 'rename', rn), self.assertRaises(OSError):
            self.restore_at(dest, stamp)
        journal.settle(self.m.state, 'probe')
        self.assertFalse(os.path.exists(self.db + '-wal'), 'not stopped where the probe means')

    def restore_at(self, dest, stamp):
        with mock.patch.object(coldcopy, '_stamp', return_value=stamp), \
                journal.run(self.m.state, 'back') as r, r.step('restore'):
            return coldcopy.restore(r, dest, self.m.home, from_home=self.m.home, version=fx.LIVE)

    def home_hashes(self):
        return {n: sha(os.path.join(self.userdata, n)) for n in os.listdir(self.userdata)
                if os.path.isfile(os.path.join(self.userdata, n)) and not n.startswith('server-owner')}

    def test_a_partly_put_back_record_still_names_the_old_wal(self):
        # r3 correctness 1 / data 2 (PartPutBackProbe): the owner moved back only the kept database, not its WAL;
        # the rerun called the record stale and kept the half-way home (no WAL) as the old home.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.stop_before_the_db_rename(dest, '20990101T000001Z')
        os.rename(os.path.join(self.userdata, 'statev2.sqlite' + coldcopy.ASIDE + '20990101T000001Z'), self.db)
        before = self.home_hashes()
        for call in (lambda: coldcopy.plan_restore(dest, self.m.home, from_home=self.m.home, version=fx.LIVE),
                     lambda: self.restore_at(dest, '20990101T000002Z')):
            with self.assertRaises(RuntimeError) as e:
                call()
            self.assertIn('only partly put back', str(e.exception))
            self.assertIn('statev2.sqlite-wal' + coldcopy.ASIDE, str(e.exception))
        self.assertEqual(self.home_hashes(), before, 'a refused restore changed the home')
        journal.settle(self.m.state, 'probe: looked')
        # Finishing the put-back makes the home the old home again: the rerun keeps it whole, every commit in it.
        os.rename(os.path.join(self.userdata, 'statev2.sqlite-wal' + coldcopy.ASIDE + '20990101T000001Z'),
                  self.db + '-wal')
        result = self.restore_at(dest, '20990101T000003Z')
        self.assertIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        self.assertLessEqual({'statev2.sqlite', 'statev2.sqlite-wal', 'settings.json'}, set(kept))
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        for n in ('statev2.sqlite', 'statev2.sqlite-wal'):
            shutil.copy2(os.path.join(self.userdata, kept[n]), os.path.join(scratch, n))
        self.assertEqual(self.open_rows(scratch), ('ok', 120))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def put_back_by_hand(self):
        """The owner puts back every kept file the record names (moved back over the half-way home's files)."""
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            record = json.load(f)
        for n in record['oldHome']:
            os.replace(os.path.join(self.userdata, n), os.path.join(self.userdata, n.split(coldcopy.ASIDE)[0]))
        return record

    def assert_foreign_wal_refused_then_stale_whole(self, dest):
        before = self.home_hashes()
        for call in (lambda: coldcopy.plan_restore(dest, self.m.home, from_home=self.m.home, version=fx.LIVE),
                     lambda: self.restore_at(dest, '20990101T000002Z')):
            with self.assertRaises(RuntimeError) as e:
                call()
            said = str(e.exception)
            self.assertIn("statev2.sqlite-wal is the copy's", said)
            self.assertIn('do NOT remove the record', said)
            self.assertNotIn('remove the record instead', said)
            # Fork #300 item 7: the copy's own bytes too are moved out, never deleted (only the copy's manifest
            # is checked, not that the copy folder still holds the file).
            self.assertIn('move it out of userdata, and do NOT remove the record', said)
            self.assertNotIn('remove it,', said)
            # Fork #300 item 6: moved back, so the rerun finds every kept file gone and the record stale.
            self.assertIn('the record is then stale', said)
        journal.settle(self.m.state, 'probe: looked')
        self.assertEqual(self.home_hashes(), before, 'a refused restore changed the home')
        for n in ('-wal', '-shm', '-journal'):  # what the refusal says: move the half-way home's -wal out
            if os.path.exists(self.db + n):
                os.rename(self.db + n, self.m.path('moved-out' + n))
        result = self.restore_at(dest, '20990101T000003Z')
        self.assertIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        self.assertNotIn('statev2.sqlite-wal', kept)
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, kept['statev2.sqlite']), os.path.join(scratch, 'statev2.sqlite'))
        self.assertEqual(self.open_rows(scratch), ('ok', 100))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def test_a_put_back_with_the_copys_wal_left_is_refused_stopped_before_the_record_removal(self):
        # r4 data 1 (StaleForeignWalProbe): the old home had no -wal; a stop before the record's removal, then a
        # full put-back left the copy's WAL beside the old database, and the rerun kept that mix as the old home.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.assertFalse(os.path.exists(self.db + '-wal'), 'the old home must have no -wal for this probe')
        real = os.unlink

        def ul(p, *k, **kw):
            if p.endswith(coldcopy.RESTORE_MARK):
                raise OSError(5, 'killed before the record removal')
            return real(p, *k, **kw)
        with mock.patch.object(coldcopy.os, 'unlink', ul), self.assertRaises(OSError):
            self.restore_at(dest, '20990101T000001Z')
        journal.settle(self.m.state, 'probe')
        self.put_back_by_hand()
        self.assert_foreign_wal_refused_then_stale_whole(dest)

    def test_a_put_back_with_the_copys_wal_left_is_refused_stopped_after_the_wal_rename(self):
        # r4 correctness 1 (ForeignWalProbe): stopped after the copy's WAL went in, before settings.json.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        real = os.rename

        def rn(a, b, *k, **kw):
            if b.endswith('settings.json'):
                raise OSError(5, 'killed after the WAL rename')
            return real(a, b, *k, **kw)
        with mock.patch.object(coldcopy.os, 'rename', rn), self.assertRaises(OSError):
            self.restore_at(dest, '20990101T000001Z')
        journal.settle(self.m.state, 'probe')
        self.put_back_by_hand()
        self.assert_foreign_wal_refused_then_stale_whole(dest)

    def stop_after_the_wal_rename(self, dest, stamp):
        """A restore stopped after the copy's WAL went in, before settings.json (the r4 ForeignWalProbe's stop)."""
        real = os.rename

        def rn(a, b, *k, **kw):
            if b.endswith('settings.json'):
                raise OSError(5, 'killed after the WAL rename')
            return real(a, b, *k, **kw)
        with mock.patch.object(coldcopy.os, 'rename', rn), self.assertRaises(OSError):
            self.restore_at(dest, stamp)
        journal.settle(self.m.state, 'probe')

    def refusals(self, dest):
        """The messages of plan_restore and restore, both refused, the home unchanged by either."""
        before, said = self.home_hashes(), []
        for call in (lambda: coldcopy.plan_restore(dest, self.m.home, from_home=self.m.home, version=fx.LIVE),
                     lambda: self.restore_at(dest, '20990101T000009Z')):
            with self.assertRaises(RuntimeError) as e:
                call()
            said.append(str(e.exception))
        journal.settle(self.m.state, 'probe: looked')
        self.assertEqual(self.home_hashes(), before, 'a refused restore changed the home')
        return said

    def test_a_wal_t3_wrote_after_the_put_back_cannot_be_told_and_the_refusal_says_how_to_tell(self):
        # r5 finding 1 (both lenses): the refusal led with "Remove them" and called T3's own WAL "a WAL of another
        # database"; following it dropped the home from 107 to 100 rows. Fork #244: a WAL that is not the copy's
        # may still be a T3's on the copy's database (its WAL started again after a checkpoint), so the kit no
        # longer claims it is the put-back home's: it names both and how to tell them apart on scratch copies.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        self.put_back_by_hand()
        os.unlink(self.db + '-wal')  # the copy's WAL removed as the README says, but the record forgotten
        self.write_rows(7, 'leave-in-wal')  # T3 runs on the put-back home, killed with 7 commits only in its WAL
        self.assertEqual(self.open_rows(self.userdata), ('ok', 107))
        for said in self.refusals(dest):
            self.assertIn("whose statev2.sqlite-wal, statev2.sqlite-shm are cannot be told", said)
            self.assertIn('not its SHA256, not its WAL header', said)
            self.assertNotIn('remove the record instead', said)
            self.assertNotIn("is the copy's", said)
            self.assertNotIn('another database', said)
            self.assert_both_ways_and_how_to_tell(said)
        # The owner compares on scratch copies, as the refusal says: with the WAL the database holds what it holds
        # alone plus newer rows, so it is the put-back home's WAL: keep it, remove the record.
        self.assertEqual(self.open_rows(self.userdata, with_wal=False), ('ok', 100))
        os.unlink(os.path.join(self.userdata, coldcopy.RESTORE_MARK))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 107))
        result = self.restore_at(dest, '20990101T000002Z')  # the next restore keeps the whole home
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        for n in ('statev2.sqlite', 'statev2.sqlite-wal'):
            shutil.copy2(os.path.join(self.userdata, kept[n]), os.path.join(scratch, n))
        self.assertEqual(self.open_rows(scratch), ('ok', 107))

    def test_a_stray_shm_with_no_wal_is_named_always_safe_to_remove(self):
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        self.put_back_by_hand()
        os.unlink(self.db + '-wal')
        with open(self.db + '-shm', 'wb') as f:
            f.write(b's' * 64)
        for said in self.refusals(dest):
            self.assertIn('statev2.sqlite-shm is a -shm with no -wal', said)
            self.assertIn('always safe to remove (then run the restore again)', said)
            self.assertNotIn('record', said.split('did not have:')[1])
        os.unlink(self.db + '-shm')
        self.assertIn('staleRecord', self.restore_at(dest, '20990101T000002Z'))

    def test_the_copys_wal_from_a_rerun_with_another_copy_is_named_the_copys(self):
        # The record names every copy its reruns restored from, so a WAL the second copy put in is the copy's too.
        self.distinct_stamps()
        first = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        second = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.stop_after_the_wal_rename(first, '20990101T000001Z')
        real = os.rename

        def rn(a, b, *k, **kw):
            if b.endswith('settings.json'):
                raise OSError(5, 'killed after the WAL rename')
            return real(a, b, *k, **kw)
        with mock.patch.object(coldcopy.os, 'rename', rn), self.assertRaises(OSError), \
                mock.patch.object(coldcopy, '_stamp', return_value='20990101T000002Z'), \
                journal.run(self.m.state, 'back') as r, r.step('restore'):
            coldcopy.restore(r, second, self.m.home, from_home=self.m.home, version=fx.LIVE)
        journal.settle(self.m.state, 'probe')
        self.assertEqual(sha(self.db + '-wal'), sha(os.path.join(second, 'userdata', 'statev2.sqlite-wal')))
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            self.assertEqual(json.load(f)['alsoCopies'], [second])
        self.put_back_by_hand()
        for said in self.refusals(first):
            self.assertIn("statev2.sqlite-wal is the copy's", said)
            self.assertIn('do NOT remove the record', said)

    def assert_both_ways_and_how_to_tell(self, said):
        """Fork #244 items 1 and 4: a WAL whose owner cannot be told is named with both readings, how to tell them
        apart without the copy folder, and a way out that loses nothing."""
        self.assertIn('keep it and remove the record', said)  # the put-back home's
        self.assertIn('keep the record and run the restore again', said)  # the half-way home's
        self.assertIn('scratch copies', said)
        self.assertIn('row counts', said)
        self.assertIn('move it out of userdata (do not delete it)', said)

    def test_a_wal_beside_a_record_whose_copy_cannot_be_read_is_named_unknown(self):
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        self.put_back_by_hand()
        os.rename(os.path.join(dest, coldcopy.MANIFEST), os.path.join(dest, 'moved-away.json'))
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home)
        self.assertIn('whose statev2.sqlite-wal is cannot be told', str(e.exception))
        self.assertIn(f'no readable manifest in {dest}', str(e.exception))
        self.assertNotIn('remove the record instead', str(e.exception))
        self.assert_both_ways_and_how_to_tell(str(e.exception))

    def test_a_wal_with_the_copys_frames_and_t3_s_after_them_is_the_copy_s(self):
        # Fork #244 item 1 (lens228cr6 finding 1, its probe): the old home had no -wal; a restore stopped after
        # the copy's WAL went in; a T3 ran on that half-way home and was killed with 7 commits in the copy's WAL;
        # the owner moved the kept files back. The WAL is no longer the copy's byte for byte, and the refusal said
        # "keep it, remove the record": the home then opened with 87 rows (the copy's 80 + 7), not the old 100.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.assertFalse(os.path.exists(self.db + '-wal'))
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        copys_wal = sha(self.db + '-wal')
        self.write_rows(7, 'leave-in-wal')  # T3 on the half-way home, killed
        self.assertNotEqual(sha(self.db + '-wal'), copys_wal)
        self.put_back_by_hand()
        self.assertEqual(self.open_rows(self.userdata, with_wal=False), ('ok', 100))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 87), 'the mixed WAL serves the copy\'s rows')
        for said in self.refusals(dest):
            self.assertNotIn('remove the record instead', said)
            self.assertIn("statev2.sqlite-wal, statev2.sqlite-shm are the copy's WAL with more commits after", said)
            self.assertIn('do NOT remove the record', said)
            self.assertIn('move them out of userdata', said)
        # Following the advice: the WAL goes (moved out, kept by the owner), the record stays, the restore runs
        # again and keeps the whole old home.
        for n in ('-wal', '-shm'):
            os.rename(self.db + n, self.m.path('moved-out' + n))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, kept['statev2.sqlite']), os.path.join(scratch, 'statev2.sqlite'))
        self.assertEqual(self.open_rows(scratch), ('ok', 100))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def test_a_copied_back_put_back_names_the_copys_wal(self):
        # Fork #244 item 2 (lens228dr6 finding 1, its probe): the owner copied the kept files back (not moved), so
        # no kept file was gone and the record was taken as live: nothing named the copy's WAL beside the old
        # database, and removing the record (as the copy's refusal says) left the old database with the copy's WAL.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        for n in rec['oldHome']:
            shutil.copy2(os.path.join(self.userdata, n), os.path.join(self.userdata, n.split(coldcopy.ASIDE)[0]))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80), 'old database + the copy\'s WAL: no error')
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home, dest)
        self.assertIn("statev2.sqlite-wal is the copy's", str(e.exception))
        self.assertIn('do NOT remove the record', str(e.exception))
        for said in self.refusals(dest):
            self.assertIn("statev2.sqlite-wal is the copy's", said)
        # The copy's own refusal (a copy while the record is there) names it too, not only "a restore run would".
        problem = coldcopy._home_problem(config.load())
        self.assertIn("statev2.sqlite-wal is the copy's", problem)
        # Fork #300 item 6: copied back, no kept file is gone, so the record is not stale after the WAL is moved
        # out: it stays live and the rerun names its kept files as the old home (asserted below).
        for said in (str(e.exception), problem):
            self.assertNotIn('the record is then stale', said)
            self.assertIn('the record stays live', said)
        # Following the advice: move the copy's WAL out, keep the record, run the restore again.
        os.rename(self.db + '-wal', self.m.path('moved-out-wal'))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertNotIn('staleRecord', result)
        self.assertEqual(result['movedAside'], rec['oldHome'], 'the copied-back record still names the old home')
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, rec['oldHome'][0]), os.path.join(scratch, 'statev2.sqlite'))
        self.assertEqual(self.open_rows(scratch), ('ok', 100))

    def test_a_copied_back_put_back_with_a_t3_s_commits_in_the_copys_wal_says_the_record_stays_live(self):
        # Fork #300 item 6 for the "copy's WAL with more commits" group (state lens nit 3 on #471): a T3 ran on
        # the half-way home, then the kept files were copied back. No kept file is gone, so after the WAL is
        # moved out the record is live, not stale: the refusal must say so, and the rerun does so.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        self.write_rows(7, 'leave-in-wal')  # T3 on the half-way home, killed
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        for n in rec['oldHome']:
            shutil.copy2(os.path.join(self.userdata, n), os.path.join(self.userdata, n.split(coldcopy.ASIDE)[0]))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 87), 'old database + the mixed WAL: no error')
        for said in self.refusals(dest) + [coldcopy._home_problem(config.load())]:
            self.assertIn("statev2.sqlite-wal, statev2.sqlite-shm are the copy's WAL with more commits after",
                          said)
            self.assertIn('do NOT remove the record, then run the restore again (the record stays live: the rerun '
                          'names its kept files as the old home)', said)
            self.assertNotIn('the record is then stale', said)
        for n in ('-wal', '-shm'):
            os.rename(self.db + n, self.m.path('moved-out' + n))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertNotIn('staleRecord', result)
        self.assertEqual((result['movedAside'], result['alsoKept']), (rec['oldHome'], []))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, rec['oldHome'][0]), os.path.join(scratch, 'statev2.sqlite'))
        self.assertEqual(self.open_rows(scratch), ('ok', 100))

    def test_a_copied_back_put_back_that_leaves_the_kept_shm_out_still_names_the_copys_wal(self):
        # Fork #300 item 3 (data minor 3 on #288): the README says a kept -shm need not go back. The old home had
        # a (stale) -shm and no -wal; the owner copies back the database and settings only. The kept -shm then has
        # no twin in the home, and were it compared too, the copy-back would not be seen and nothing would name
        # the copy's WAL beside the old database (fork #244 item 2 again).
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        with open(self.db + '-shm', 'wb') as f:
            f.write(b's' * 64)  # a stale -shm, as a T3 stopped without tidying leaves
        self.adapter.stop()
        self.assertFalse(os.path.exists(self.db + '-wal'), 'the old home must have no -wal for this probe')
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in rec['oldHome']}
        self.assertEqual(set(kept), {'statev2.sqlite', 'statev2.sqlite-shm', 'settings.json'})
        for b in ('statev2.sqlite', 'settings.json'):
            shutil.copy2(os.path.join(self.userdata, kept[b]), os.path.join(self.userdata, b))
        self.assertFalse(os.path.exists(self.db + '-shm'), 'the kept -shm did not go back')
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80), 'old database + the copy\'s WAL: no error')
        for said in self.refusals(dest):
            self.assertIn("statev2.sqlite-wal is the copy's", said)
            self.assertIn('do NOT remove the record', said)
            self.assertIn('the record stays live', said)
        # Following the advice: move the copy's WAL out, keep the record, run the restore again.
        os.rename(self.db + '-wal', self.m.path('moved-out-wal'))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertEqual((result['movedAside'], result['alsoKept']), (rec['oldHome'], []))
        self.assertNotIn('staleRecord', result)
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, kept['statev2.sqlite']), os.path.join(scratch, 'statev2.sqlite'))
        self.assertEqual(self.open_rows(scratch), ('ok', 100))

    def test_a_record_that_names_only_a_shm_is_never_taken_as_copied_back(self):
        # Fork #300 item 3 (state 3 on #288, the `kept and` guard): the old home held only a -shm (no database, no
        # settings), so the record names only that. With no kept file to compare, "every kept file equals the
        # home's" says nothing: the home is the half-way home, not a copied-back old home, and the copy's WAL in
        # it belongs there. The record stays live and the rerun finishes.
        dest = self.copy(owner_says_go=True)['copy']
        self.adapter.stop()
        for n in ('statev2.sqlite', 'statev2.sqlite-wal', 'settings.json'):
            os.remove(os.path.join(self.userdata, n))
        self.assertTrue(os.path.exists(self.db + '-shm'))
        self.stop_after_the_wal_rename(dest, '20990101T000001Z')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        self.assertEqual(rec['oldHome'], ['statev2.sqlite-shm' + coldcopy.ASIDE + '20990101T000001Z'])
        self.assertEqual(sha(self.db + '-wal'), sha(os.path.join(dest, 'userdata', 'statev2.sqlite-wal')))
        self.assertEqual(coldcopy.stopped_restore(self.m.home, dest), rec)
        coldcopy.plan_restore(dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertEqual((result['movedAside'], result['alsoKept']), (rec['oldHome'], []))
        self.assertNotIn('staleRecord', result)
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))

    def test_a_copys_wal_that_changed_after_its_manifest_proves_nothing_about_a_wal_in_the_home(self):
        # Fork #300 item 2 (data minor 2 / state 2 on #288): a copy's -wal header counts only while that file
        # still matches its manifest SHA256. Here someone opened the copy folder's database in place, so its -wal
        # changed after the manifest was written. The home's -wal (the copy's frames and a T3's after them) is
        # then not proven "the copy's with more commits": it cannot be told.
        self.distinct_stamps()
        dest = self.copy(owner_says_go=True)['copy']
        other = self.copy(owner_says_go=True)['copy']  # a second, untouched copy of the same home
        self.write_rows(20, 'checkpoint')
        self.adapter.stop()
        self.assertFalse(os.path.exists(self.db + '-wal'))
        self.stop_after_the_wal_rename(dest, '20990101T100001Z')
        self.write_rows(7, 'leave-in-wal')  # T3 on the half-way home, killed
        self.put_back_by_hand()
        copys_wal = os.path.join(dest, 'userdata', 'statev2.sqlite-wal')
        manifest_sum = sha(copys_wal)
        self.write_rows(3, 'leave-in-wal', db=os.path.join(dest, 'userdata', 'statev2.sqlite'))
        self.assertNotEqual(sha(copys_wal), manifest_sum, 'the copy\'s -wal must differ from its manifest')
        with open(copys_wal, 'rb') as a, open(self.db + '-wal', 'rb') as b:
            self.assertEqual(a.read(coldcopy.WAL_HEADER), b.read(coldcopy.WAL_HEADER), 'the probe needs one header')
        before = self.home_hashes()
        for call in (lambda: coldcopy.stopped_restore(self.m.home),
                     lambda: coldcopy.stopped_restore(self.m.home, dest)):
            with self.assertRaises(RuntimeError) as e:
                call()
            said = str(e.exception)
            self.assertIn('whose statev2.sqlite-wal, statev2.sqlite-shm are cannot be told', said)
            self.assertIn(f'{copys_wal} no longer matches its manifest, so its WAL header proves nothing', said)
            self.assertNotIn('with more commits after', said)
            self.assertNotIn("is the copy's", said)
            self.assert_both_ways_and_how_to_tell(said)
        self.assertIn('cannot be told', coldcopy._home_problem(config.load()))
        self.assertEqual(self.home_hashes(), before, 'a refusal changed the home')
        # The changed copy is itself refused for a restore; the untouched one still proves the header.
        with self.assertRaises(coldcopy.Incomplete):
            coldcopy.verify_copy(dest)
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home, other)
        self.assertIn("the copy's WAL with more commits after", str(e.exception))
        # Following either refusal: the WAL is moved out, the record kept, and the restore run again (from the
        # copy that is whole): the record is stale and the old home is kept whole.
        for n in ('-wal', '-shm'):
            os.rename(self.db + n, self.m.path('moved-out' + n))
        result = self.restore_at(other, '20990101T100002Z')
        self.assertIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, kept['statev2.sqlite']), os.path.join(scratch, 'statev2.sqlite'))
        self.assertEqual(self.open_rows(scratch), ('ok', 100))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def move_back_but_delete_the_kept_wal_and_shm(self):
        """The owner moves the kept database and settings back but deletes the kept -wal and -shm."""
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        for n in rec['oldHome']:
            b = n.split(coldcopy.ASIDE)[0]
            (os.unlink(os.path.join(self.userdata, n)) if b.endswith(('-wal', '-shm'))
             else os.replace(os.path.join(self.userdata, n), os.path.join(self.userdata, b)))
        return rec

    def assert_gone_wal_cannot_be_told(self, dest):
        kept_wal = 'statev2.sqlite-wal' + coldcopy.ASIDE + '20990101T000001Z'
        said_all = self.refusals(dest) + [coldcopy._home_problem(config.load())]
        for said in said_all:
            self.assertIn('only partly put back', said)
            self.assertIn(f"{kept_wal}: the home's statev2.sqlite-wal does not hold the kept bytes", said)
            self.assertIn("begins with the header (salts included) of a copy's -wal", said)
            self.assertIn('cannot be told', said)
            self.assertIn('keep it and remove the record', said)  # moved back, a T3 appended since
            self.assertIn('move it out of userdata (do not delete it), then remove the record', said)  # deleted
            self.assertIn('scratch copies', said)
            self.assertNotIn("holds the bytes of the copy's file", said)
            # Fix round, both lenses' minor 1: both readings give more rows than the database alone, so the
            # refusal no longer tells them apart by that, and it ends in a default that loses nothing.
            self.assertIn("more rows than the database alone does not make it the old home's", said)
            self.assertIn('what the old home wrote after the copy was taken is then missing', said)
            self.assertIn('If you still cannot tell: move it out of userdata (do not delete it), then remove the '
                          'record', said)
            self.assertIn('the moved file keeps what it holds', said)

    def kept_wal_before_it_goes(self):
        """(kept name, bytes) of the kept -wal the record names, read while it is still there."""
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            name = [n for n in json.load(f)['oldHome'] if n.split(coldcopy.ASIDE)[0].endswith('-wal')][0]
        with open(os.path.join(self.userdata, name), 'rb') as f:
            return name, f.read()

    def test_a_deleted_kept_wal_with_the_copys_wal_and_a_t3_s_frames_in_the_home_cannot_be_told(self):
        # Fork #300 item 1 (data minor 1 on #288, its probe): the old home had a -wal (100 rows); a restore
        # stopped after the copy's WAL went in; a T3 ran on that half-way home and was killed with 7 commits in
        # the copy's WAL; the owner moved the kept database back and deleted the kept -wal and -shm. The home's
        # -wal is then neither the copy's bytes nor the kept ones: the record was called stale and the rerun
        # named the old database with the copy's WAL and T3's frames (87 rows) "the old home", without a word.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.assertEqual(self.open_rows(self.userdata), ('ok', 100))
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        _, kept_bytes = self.kept_wal_before_it_goes()
        self.write_rows(7, 'leave-in-wal')  # T3 on the half-way home, killed
        self.move_back_but_delete_the_kept_wal_and_shm()
        self.assertEqual(self.open_rows(self.userdata), ('ok', 87), 'the copy\'s 80 rows + 7, not the old 100')
        # Fix round, both lenses' minor 1: the row counts do not tell this from "moved back and appended to"
        # (more rows than the database alone here too), but the kept bytes do: the home's -wal does not begin
        # with them, so nothing proves it was moved back and the refusal stays.
        self.assertEqual(self.open_rows(self.userdata, with_wal=False), ('ok', 50))
        with open(self.db + '-wal', 'rb') as f:
            self.assertNotEqual(f.read(len(kept_bytes)), kept_bytes)
        self.assert_gone_wal_cannot_be_told(dest)
        # Following the advice for a deleted kept -wal, which is also the default for an owner who cannot tell:
        # this -wal goes out of userdata (kept by the owner), the record is removed, and the next restore
        # finishes: it keeps the home as it now is and names no old home from the record.
        os.rename(self.db + '-wal', self.m.path('moved-out-wal'))
        os.unlink(os.path.join(self.userdata, coldcopy.RESTORE_MARK))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertNotIn('staleRecord', result)
        self.assertTrue(all('20990101T000002Z' in n for n in result['movedAside']), result['movedAside'])
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))

    def test_a_moved_back_wal_a_t3_appended_to_since_begins_with_the_kept_bytes_and_is_the_old_home(self):
        # Fork #300 item 1, the other reading, decided in code since the fix round (both lenses' minor 1): every
        # kept file was moved back, then a T3 ran on the put-back home with the record forgotten and appended 7
        # commits to the old WAL. A WAL the copy was taken with keeps its header while T3 appends, so the header
        # cannot tell this from the deleted case above, and neither can row counts. The kept bytes can: SQLite
        # only appends to a WAL until it starts it over, so the home's -wal begins with exactly the kept -wal's
        # bytes (the record's SHA256), which the half-way home's WAL does not. The home is the old home: the
        # record is stale, nothing is refused, and the rerun keeps all 107 rows.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        kept_wal, kept_bytes = self.kept_wal_before_it_goes()
        rec = self.put_back_by_hand()
        self.write_rows(7, 'leave-in-wal')
        self.assertEqual(self.open_rows(self.userdata), ('ok', 107))
        with open(self.db + '-wal', 'rb') as f:
            home_wal = f.read()
        self.assertGreater(len(home_wal), len(kept_bytes))
        self.assertEqual(home_wal[:len(kept_bytes)], kept_bytes, 'the probe needs an appended-to WAL')
        self.assertEqual(hashlib.sha256(kept_bytes).hexdigest(), rec['sums'][kept_wal])
        self.assertNotEqual(rec['sums'][kept_wal], sha(os.path.join(dest, 'userdata', 'statev2.sqlite-wal')))
        with open(os.path.join(dest, 'userdata', 'statev2.sqlite-wal'), 'rb') as f:
            self.assertEqual(f.read(coldcopy.WAL_HEADER), home_wal[:coldcopy.WAL_HEADER], 'one header: item 1')
        before = self.home_hashes()
        self.assertIsNone(coldcopy.stopped_restore(self.m.home, dest))
        self.assertIsNone(coldcopy.stopped_restore(self.m.home))
        coldcopy.plan_restore(dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        self.assertNotIn('cannot be told', coldcopy._home_problem(config.load()))
        self.assertEqual(self.home_hashes(), before)
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        for n in ('statev2.sqlite', 'statev2.sqlite-wal'):
            shutil.copy2(os.path.join(self.userdata, kept[n]), os.path.join(scratch, n))
        self.assertEqual(self.open_rows(scratch), ('ok', 107))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))
        # The state question: the restore run again has no record and the home is exactly the copy's: it keeps
        # nothing a second time.
        again = self.restore_at(dest, '20990101T000003Z')
        self.assertIn('alreadyRestored', again)
        self.assertEqual(again['movedAside'], [])

    def test_a_moved_back_wal_whose_kept_bytes_are_the_copys_too_cannot_be_told_and_the_default_loses_nothing(self):
        # What code still cannot tell (fix round, minor 1): the old home wrote nothing after the copy was taken,
        # so the kept -wal holds the copy's bytes. "Moved back, then a T3 appended" and "deleted, with the
        # half-way home's WAL (the copy's frames and a T3's) left" then both begin with the kept bytes: refused,
        # with both readings. The owner here cannot tell and follows the default: the -wal goes out of userdata,
        # the record is removed, the restore runs again and finishes. Nothing is lost: the database the rerun
        # keeps and the moved-out -wal together open with every row (the 80 and T3's 7).
        dest = self.copy(owner_says_go=True)['copy']
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        kept_wal, kept_bytes = self.kept_wal_before_it_goes()
        rec = self.put_back_by_hand()
        self.assertEqual(rec['sums'][kept_wal], sha(os.path.join(dest, 'userdata', 'statev2.sqlite-wal')))
        self.write_rows(7, 'leave-in-wal')
        self.assertEqual(self.open_rows(self.userdata), ('ok', 87))
        with open(self.db + '-wal', 'rb') as f:
            self.assertEqual(f.read(len(kept_bytes)), kept_bytes, 'the probe needs an appended-to WAL')
        self.assert_gone_wal_cannot_be_told(dest)
        os.rename(self.db + '-wal', self.m.path('moved-out-wal'))
        # The -wal out but the record still there: refused once more (one more step, no loop).
        for said in self.refusals(dest):
            self.assertIn('gone from the home too', said)
            self.assertIn('remove the record once the home is right', said)
        os.unlink(os.path.join(self.userdata, coldcopy.RESTORE_MARK))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertNotIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        self.assertNotIn('statev2.sqlite-wal', kept)
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        shutil.copy2(os.path.join(self.userdata, kept['statev2.sqlite']), os.path.join(scratch, 'statev2.sqlite'))
        shutil.copy2(self.m.path('moved-out-wal'), os.path.join(scratch, 'statev2.sqlite-wal'))
        self.assertEqual(self.open_rows(scratch), ('ok', 87))
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))

    def test_a_record_with_no_sum_for_its_kept_wal_still_refuses_an_appended_to_wal(self):
        # The state question, an old or hand-edited record: with no SHA256 for the kept -wal nothing proves the
        # home's -wal begins with it, so the moved-back-and-appended home is refused (the safe side), as before.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        kept_wal, _ = self.kept_wal_before_it_goes()
        rec = self.put_back_by_hand()
        self.write_rows(7, 'leave-in-wal')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK), 'w') as f:
            json.dump({**rec, 'sums': {k: v for k, v in rec['sums'].items() if k != kept_wal}}, f)
        self.assert_gone_wal_cannot_be_told(dest)

    def test_a_copys_wal_that_changed_after_its_manifest_makes_a_gone_kept_wal_one_that_cannot_be_told(self):
        # Fix round, both lenses' minor 2 (the limit the first round named): the record's copy holds a -wal that
        # no longer matches its manifest (someone opened the copy folder's database in place), so its header
        # proves nothing. The kept -wal was deleted and the half-way home's WAL (the copy's frames and a T3's)
        # is in the home. With no header to compare, the record was called stale and that mix "the old home",
        # without a word. The kit knows it cannot read that copy's -wal, so it now refuses: it cannot be told.
        self.distinct_stamps()
        dest = self.copy(owner_says_go=True)['copy']
        other = self.copy(owner_says_go=True)['copy']  # a second, untouched copy of the same home
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        self.write_rows(7, 'leave-in-wal')  # T3 on the half-way home, killed
        copys_wal = os.path.join(dest, 'userdata', 'statev2.sqlite-wal')
        with open(copys_wal, 'rb') as f:
            copys_bytes = f.read()
        kept_wal = 'statev2.sqlite-wal' + coldcopy.ASIDE + '20990101T000001Z'
        self.move_back_but_delete_the_kept_wal_and_shm()
        self.assertEqual(self.open_rows(self.userdata), ('ok', 87))
        changes = {'written to': lambda: self.write_rows(3, 'leave-in-wal',
                                                         db=os.path.join(dest, 'userdata', 'statev2.sqlite')),
                   'gone': lambda: os.unlink(copys_wal)}
        before = self.home_hashes()
        for how, change in changes.items():
            with self.subTest(the_copys_wal=how):
                change()
                for call in (lambda: coldcopy.stopped_restore(self.m.home),
                             lambda: coldcopy.plan_restore(other, self.m.home, from_home=self.m.home,
                                                           version=fx.LIVE),
                             lambda: coldcopy._home_problem(config.load())):
                    try:
                        said = call()
                    except RuntimeError as e:
                        said = str(e)
                    self.assertIsInstance(said, str, 'the mix was taken as the old home')
                    self.assertIn('only partly put back', said)
                    self.assertIn(f"{kept_wal}: the home's statev2.sqlite-wal does not hold the kept bytes", said)
                    self.assertIn(f'{copys_wal} no longer matches its manifest, so its WAL header proves nothing',
                                  said)
                    self.assertIn('cannot be told', said)
                    self.assertNotIn('no readable manifest', said)
                    self.assertIn('scratch copies', said)
                    self.assertIn('for a -wal you still cannot tell: move it out of userdata (do not delete it)',
                                  said)
                    self.assertIn('remove the record once the home is right', said)
                self.assertEqual(self.home_hashes(), before, 'a refusal changed the home')
                # Put the copy's -wal right again for the next subtest.
                with open(copys_wal, 'wb') as f:
                    f.write(copys_bytes)
                for n in ('-shm',):
                    if os.path.exists(os.path.join(dest, 'userdata', 'statev2.sqlite' + n)):
                        os.unlink(os.path.join(dest, 'userdata', 'statev2.sqlite' + n))
        # With the copy's -wal as its manifest says, the header is proven again: item 1's refusal.
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home)
        self.assertIn("begins with the header (salts included) of a copy's -wal", str(e.exception))
        # Changed once more, and the advice followed: the -wal goes out of userdata, the record is removed, and
        # the restore run again from the copy that is whole finishes.
        changes['written to']()
        with self.assertRaises(coldcopy.Incomplete):
            coldcopy.verify_copy(dest)
        os.rename(self.db + '-wal', self.m.path('moved-out-wal'))
        with self.assertRaises(RuntimeError) as e:  # the record kept: one more step, no loop
            coldcopy.stopped_restore(self.m.home)
        self.assertIn('gone from the home too', str(e.exception))
        os.unlink(os.path.join(self.userdata, coldcopy.RESTORE_MARK))
        result = self.restore_at(other, '20990101T000002Z')
        self.assertNotIn('staleRecord', result)
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))
        self.assertFalse(os.path.exists(os.path.join(self.userdata, coldcopy.RESTORE_MARK)))

    def test_a_moved_back_wal_beside_a_copys_wal_that_changed_is_still_stale(self):
        # The other side of minor 2: every kept file moved back holds the kept bytes (the record's SHA256), so
        # it is moved back for sure, whatever the copy's -wal holds now.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        self.put_back_by_hand()
        self.write_rows(3, 'leave-in-wal', db=os.path.join(dest, 'userdata', 'statev2.sqlite'))
        self.assertIsNone(coldcopy.stopped_restore(self.m.home))

    def test_a_copys_wal_too_short_for_a_header_that_matches_its_manifest_is_not_a_changed_one(self):
        # The state question for minor 2, an empty -wal: SQLite leaves a 0-byte -wal after a truncating
        # checkpoint. A copy that holds one, as its manifest says, has no header to give and did not change: it
        # must not turn every gone kept -wal into one that cannot be told. Gone or of other bytes, it did change.
        dest = self.copy(owner_says_go=True)['copy']
        copys_wal = os.path.join(dest, 'userdata', 'statev2.sqlite-wal')
        _, _, heads, changed = coldcopy._copy_sums({'copy': dest})
        self.assertEqual((set(heads), changed), ({'statev2.sqlite-wal'}, {}))
        manifest = os.path.join(dest, coldcopy.MANIFEST)
        with open(manifest) as f:
            m = json.load(f)
        for e in m['files']:
            if e['path'] == 'statev2.sqlite-wal':
                e['sha256'], e['bytes'] = hashlib.sha256(b'').hexdigest(), 0
        with open(manifest, 'w') as f:
            json.dump(m, f)
        self.assertEqual(coldcopy._copy_sums({'copy': dest})[2:], ({}, {'statev2.sqlite-wal': [copys_wal]}))
        with open(copys_wal, 'wb'):
            pass
        self.assertEqual(coldcopy._copy_sums({'copy': dest})[2:], ({}, {}))
        os.unlink(copys_wal)
        self.assertEqual(coldcopy._copy_sums({'copy': dest})[2:], ({}, {'statev2.sqlite-wal': [copys_wal]}))

    def test_a_moved_back_wal_that_started_over_since_is_still_stale(self):
        # The other side of item 1: the moved-back WAL was checkpointed and started over by a T3 on the put-back
        # home, so it no longer begins with the copy's header (new salts). Nothing says it holds the copy's
        # frames: the record is stale, as before.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        self.put_back_by_hand()
        self.write_rows(1, 'checkpoint')  # T3 on the put-back home closes cleanly: the WAL is gone,
        self.write_rows(6, 'leave-in-wal')  # and a new one starts with new salts
        with open(os.path.join(dest, 'userdata', 'statev2.sqlite-wal'), 'rb') as a, open(self.db + '-wal', 'rb') as b:
            self.assertNotEqual(a.read(coldcopy.WAL_HEADER), b.read(coldcopy.WAL_HEADER))
        self.assertIsNone(coldcopy.stopped_restore(self.m.home, dest))
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertIn('staleRecord', result)
        kept = {n.split(coldcopy.ASIDE)[0]: n for n in result['movedAside']}
        scratch = tempfile.mkdtemp(prefix='golive-kept-', dir=self.m.root)
        for n in ('statev2.sqlite', 'statev2.sqlite-wal'):
            shutil.copy2(os.path.join(self.userdata, kept[n]), os.path.join(scratch, n))
        self.assertEqual(self.open_rows(scratch), ('ok', 107))

    def test_a_restore_stopped_once_the_old_files_are_kept_is_rerun_with_no_second_kept_set(self):
        # The state question for item 2: right after the kept files are written, every kept file equals its home
        # file, as after a copy-back. Nothing of the half-way home is there, so it is not refused, and the rerun
        # keeps nothing again (the disk the first run fit is enough).
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        real = os.unlink

        def ul(p, *k, **kw):
            if os.path.basename(p).startswith('statev2.sqlite') and coldcopy.ASIDE not in p:
                raise OSError(5, 'killed before the first removal')
            return real(p, *k, **kw)
        with mock.patch.object(coldcopy.os, 'unlink', ul), self.assertRaises(OSError):
            self.restore_at(dest, '20990101T000001Z')
        journal.settle(self.m.state, 'probe')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        self.assertIn('statev2.sqlite-wal' + coldcopy.ASIDE + '20990101T000001Z', rec['oldHome'])
        self.assertEqual(coldcopy.stopped_restore(self.m.home, dest), rec)
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertEqual((result['movedAside'], result['alsoKept']), (rec['oldHome'], []))
        self.assertFalse([n for n in os.listdir(self.userdata) if '20990101T000002Z' in n], 'kept again')
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def test_a_deleted_kept_wal_beside_a_record_whose_copy_cannot_be_read_is_refused(self):
        # Fork #244 item 3 (lens228cr6 nit 2): the record's copy cannot be read (pruned), the owner moved the
        # database back but deleted the kept -wal, so the home's -wal is the copy's. Without the copy's SHA256 the
        # deleted kept file looked moved back, and the record was called stale (the old database + the copy's WAL).
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        for n in rec['oldHome']:
            b = n.split(coldcopy.ASIDE)[0]
            (os.unlink(os.path.join(self.userdata, n)) if b.endswith(('-wal', '-shm'))
             else os.replace(os.path.join(self.userdata, n), os.path.join(self.userdata, b)))
        os.rename(os.path.join(dest, coldcopy.MANIFEST), os.path.join(dest, 'moved-away.json'))
        before = self.home_hashes()
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home)
        said = str(e.exception)
        self.assertIn('only partly put back', said)
        self.assertIn('statev2.sqlite-wal' + coldcopy.ASIDE + '20990101T000001Z', said)
        self.assertIn(f'no readable manifest in {dest}', said)
        self.assertIn('scratch copies', said)
        self.assertEqual(self.home_hashes(), before)

    def test_a_full_move_back_beside_a_record_whose_copy_cannot_be_read_is_still_stale(self):
        # The other side of item 3: every kept file moved back holds the kept file's bytes (the record's 'sums'),
        # so it is moved back for sure, readable copy or not.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        self.put_back_by_hand()
        os.rename(os.path.join(dest, coldcopy.MANIFEST), os.path.join(dest, 'moved-away.json'))
        self.assertIsNone(coldcopy.stopped_restore(self.m.home))

    def kill_before_the_record_removal(self, dest, stamp):
        real = os.unlink

        def ul(p, *k, **kw):
            if p.endswith(coldcopy.RESTORE_MARK):
                raise OSError(5, 'killed before the record removal')
            return real(p, *k, **kw)
        with mock.patch.object(coldcopy.os, 'unlink', ul), self.assertRaises(OSError):
            self.restore_at(dest, stamp)
        journal.settle(self.m.state, 'probe')

    def test_deleted_kept_wal_with_the_copys_wal_in_the_home_is_lost(self):
        # r5 finding 2 (the data lens's failing test): the old home had a -wal; the owner moved the database back
        # but deleted the kept -wal and -shm, so the home's -wal is the copy's. It was taken as the old home.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            rec = json.load(f)
        for n in rec['oldHome']:
            b = n.split(coldcopy.ASIDE)[0]
            (os.unlink(os.path.join(self.userdata, n)) if b.endswith(('-wal', '-shm'))
             else os.replace(os.path.join(self.userdata, n), os.path.join(self.userdata, b)))
        for said in self.refusals(dest):
            self.assertIn('only partly put back', said)
            self.assertIn("the home's statev2.sqlite-wal holds the bytes of the copy's file", said)

    def test_a_put_back_of_files_the_copy_holds_byte_for_byte_is_stale_not_lost(self):
        # The old home's files equal the copy's (no change since the copy): moved back, they are the kept bytes,
        # so the home is the old home. A record without 'sums' (none was ever written) cannot tell: it refuses.
        dest = self.copy(owner_says_go=True)['copy']
        self.adapter.stop()
        self.kill_before_the_record_removal(dest, '20990101T000001Z')
        record = self.put_back_by_hand()
        self.assertEqual(sha(self.db + '-wal'), sha(os.path.join(dest, 'userdata', 'statev2.sqlite-wal')))
        mark = os.path.join(self.userdata, coldcopy.RESTORE_MARK)
        with open(mark, 'w') as f:
            json.dump({k: v for k, v in record.items() if k != 'sums'}, f)
        with self.assertRaises(RuntimeError) as e:
            coldcopy.stopped_restore(self.m.home, dest)
        self.assertIn('not moved back', str(e.exception))
        with open(mark, 'w') as f:
            json.dump(record, f)
        result = self.restore_at(dest, '20990101T000002Z')
        self.assertIn('staleRecord', result)
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    @mock.patch.object(coldcopy, 'supports_reflink', lambda *_: False)
    def test_a_rerun_after_a_stop_fits_on_the_disk_the_first_run_fit(self):
        # r3 data 1: the rerun counted a kept copy of every home file again, though the record holds the old home.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(3000, 'checkpoint')
        self.write_rows(5, 'leave-in-wal')
        self.adapter.stop()

        def used():  # the ownership lock's files hold no data (restore holds the lock while it checks the disk)
            return sum(os.lstat(os.path.join(self.userdata, n)).st_size for n in os.listdir(self.userdata)
                       if os.path.isfile(os.path.join(self.userdata, n)) and not n.startswith(coldcopy.OWNER_LOCK))
        files, want = coldcopy.plan_restore(dest, self.m.home, from_home=self.m.home, version=fx.LIVE)
        budget = (used() + sum(files[n]['bytes'] for n in want)
                  + sum(os.lstat(os.path.join(self.userdata, n)).st_size
                        for n in coldcopy._replaced(self.userdata, coldcopy.DEFAULT_RESTORE)))
        with mock.patch.object(coldcopy, '_free_bytes', lambda path: budget - used()):
            self.stop_before_the_db_rename(dest, '20990101T000001Z')
            result = self.restore_at(dest, '20990101T000002Z')
        self.assertIn('statev2.sqlite-wal', {n.split(coldcopy.ASIDE)[0] for n in result['movedAside']})
        self.assertEqual(result['alsoKept'], [])
        self.assertEqual(self.open_rows(self.userdata), ('ok', 80))

    def test_a_third_run_still_names_what_a_stopped_rerun_kept(self):
        # r3 nit (data 3, correctness 3): a rerun's alsoKept was not added to the record.
        dest = self.copy(owner_says_go=True)['copy']
        self.write_rows(20, 'checkpoint')
        self.write_rows(20, 'leave-in-wal')
        self.adapter.stop()
        self.stop_before_the_db_rename(dest, '20990101T000001Z')
        c = sqlite3.connect(self.db)  # a T3 started at boot on the half-way home writes
        c.execute("UPDATE t SET body='NEW SERVER' WHERE id <= 3")
        c.commit()
        c.close()
        wrote = sha(self.db)
        self.stop_before_the_db_rename(dest, '20990101T000002Z')
        with open(os.path.join(self.userdata, coldcopy.RESTORE_MARK)) as f:
            record = json.load(f)
        self.assertTrue(record['alsoKept'] and all('20990101T000002Z' in n for n in record['alsoKept']), record)
        self.assertTrue(all('20990101T000001Z' in n for n in record['oldHome']), record)
        result = self.restore_at(dest, '20990101T000003Z')
        self.assertEqual(result['alsoKept'], record['alsoKept'])
        self.assertEqual(result['movedAside'], record['oldHome'])
        self.assertIn(wrote, {sha(os.path.join(self.userdata, n)) for n in result['alsoKept']})
        self.assertFalse([n for n in os.listdir(self.userdata) if '20990101T000003Z' in n], 'kept again')


class CommandLine(CopyBase):
    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        return check.main(list(args), out=out, err=err), out.getvalue(), err.getvalue()

    def test_copy_runs_detached_by_default(self):
        code, out, err = self.main('copy', '--owner-says-go')
        self.assertEqual(code, 0, err)
        [call] = self.m.calls('systemd-run-calls.jsonl')
        unit = [a for a in call if a.startswith('--unit=')][0][len('--unit='):]
        self.assertTrue(unit.startswith('t3-golive-copy-'), unit)
        self.assertEqual(call[call.index('--') + 1:], [coldcopy.KIT_BIN, 'copy', '--here', '--owner-says-go'])
        self.assertIn(unit, out)
        self.assertEqual(self.main('copy', '--target', NEWER)[0], 0)  # the unit judges the build that was asked
        call = self.m.calls('systemd-run-calls.jsonl')[-1]
        self.assertEqual(call[call.index('--') + 1:], [coldcopy.KIT_BIN, 'copy', '--here', '--target', NEWER])
        self.assertEqual(self.calls(), [], 'nothing ran in this process')
        self.assertFalse(os.path.exists(os.path.join(self.m.state, 'journal.jsonl')))

    def test_a_copy_where_releases_are_followed_does_not_need_a_fresh_pin(self):
        # #2622: a copy moves nothing, so a pin behind the live build (and not staged any more) does not refuse it.
        self.distinct_stamps()
        self.configure(targetVersion='0.1.8', releaseBaseUrl='https://releases.example.test/download')
        with self.assertRaises(journal.Refused) as cm:  # a live build no golive run verified: the same rule as ever
            self.copy(owner_says_go=True)
        self.assertIn('is not recorded as verified', str(cm.exception))
        self.assertNotIn('stop', self.calls())
        with journal.run(self.m.state, 'switch') as r, r.step('verify') as facts:
            facts['version'] = fx.LIVE
        old_pid = self.m.server.pid
        self.assertEqual(coldcopy.read_manifest(self.copy()['copy'])['liveVersion'], fx.LIVE)
        self.assert_t3_runs_again(old_pid)
        with self.assertRaises(journal.Refused) as cm:  # a build that is asked for is judged as ever
            coldcopy.run_copy(config.load().with_target('0.1.8'), self.adapter, True, say=self.said.append)
        self.assertIn('target is newer', str(cm.exception))
        coldcopy.run_copy(config.load().with_target(fx.TARGET), self.adapter, True, say=self.said.append)

    def test_copy_here_is_refused_inside_the_boot_service(self):
        self.m.write('cgroup', '0::/user.slice/user-1000.slice/user@1000.service/app.slice/t3code.service\n')
        code, _, err = self.main('copy', '--here')
        self.assertEqual(code, 1)
        self.assertIn('without --here', err)
        self.assertFalse(os.path.exists(os.path.join(self.m.state, 'journal.jsonl')))
        self.assertEqual(self.m.calls('systemctl-calls.jsonl'), [])

    def test_inside_the_service_is_read_from_the_cgroup_and_fails_closed(self):
        a = osadapter.SystemdUser()
        for text, inside in (('0::/user.slice/user@1000.service/app.slice/t3code.service\n', True),
                             ('1:name=systemd:/user.slice/user@1000.service/app.slice/t3code.service/x\n', True),
                             ('0::/user.slice/user@1000.service/app.slice/t3code.service.d\n', False),
                             ('0::/user.slice/user@1000.service/app.slice/other.service\n', False)):
            with self.subTest(text=text):
                self.m.write('cgroup', text)
                self.assertIs(a.inside_service(), inside)
        os.remove(self.m.path('cgroup'))
        self.assertTrue(a.inside_service())

    def test_a_refused_copy_says_so_and_exits_1(self):
        self.configure(quietCommand=None)
        out, err = io.StringIO(), io.StringIO()
        code = coldcopy.main_copy(config.load(), self.adapter, True, False, out, err)
        self.assertEqual(code, 1)
        self.assertIn('Refused: ', err.getvalue())
        code = coldcopy.main_copy(config.load(), self.adapter, True, True, out, err)
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn('copy done', out.getvalue())



class Units:
    """The user units a pause asks about and the watch it starts, faked (never this machine's)."""

    def __init__(self, **runs):
        self.runs, self.limits, self.kept, self.forgot = runs, {}, [], []

    def unit_run(self, unit):
        if isinstance(self.runs.get(unit), Exception):
            raise self.runs[unit]
        return self.runs.get(unit)

    def unit_limit(self, unit):
        return self.limits[unit]

    def keep_running(self, path):
        with open(path, encoding='utf-8') as f:
            self.kept.append(f.read())

    def forget(self, unit):
        self.forgot.append(unit)


class HostPause(CopyBase):
    def setUp(self):
        super().setUp()
        self.units = Units(**{'window.service': 'run-1'})
        self.marker = pause.marker_path(self.m.state)
        self.clock = 1_800_000_000
        for target, name, value in ((osadapter, 'for_this_os', lambda: self.units), (pause, 'WAIT_POLL', 0),
                                    (pause, '_now', lambda: self.clock)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        return check.main(list(args), out=out, err=err), out.getvalue(), err.getvalue()

    def pause(self, *args, code=0):
        got, out, err = self.main('pause', '--reason', 'a planned switch', *args)
        self.assertEqual(got, code, (out, err))
        return out + err

    def facts(self):
        with open(self.marker) as f:
            return json.load(f)

    def watch(self, looks=1):
        """The watch for so many looks; True when it ended by itself."""
        class Enough(Exception):
            pass
        seen = []

        def sleep(_):
            seen.append(1)
            if len(seen) >= looks:
                raise Enough
        try:
            self.assertEqual(pause.watch(config.load(), self.units, lambda p: coldcopy._run_command(p, self.m.home, 60),
                                         self.said.append, sleep), 0)
            return True
        except Enough:
            return False

    def log(self):
        with open(os.path.join(self.m.state, pause.LOG)) as f:
            return [json.loads(line) for line in f]

    def test_a_held_pause_lasts_until_resume_and_a_t3_file_wait_reads_its_end(self):
        # #2627 S3: whoever waits for the end of a pause registers this T3 wait instead of a shell loop, which
        # counts as background work and so holds the switch it waits for.
        wait = json.dumps({'kind': 'file', 'file': {'path': self.marker, 'until': 'gone'}})
        self.assertIn(wait, self.pause())
        first = self.facts()
        self.assertEqual(first['reason'], 'a planned switch')
        self.pause()  # set twice: the first pause stays
        self.assertEqual(self.facts(), first)
        # A run inside it pauses with the same hooks around its stop, and neither ends the pause nor resumes the jobs.
        self.copy(owner_says_go=True)
        self.assertEqual(self.facts(), first)
        done = {s['step']: s['data'] for s in self.last_run()['steps'] if s['phase'] == 'done'}
        started = {s['step']: s['data'] for s in self.last_run()['steps'] if s['phase'] == 'started'}
        self.assertEqual(started['pre-hooks'], {'heldBefore': True})
        self.assertIn('stays on', done['post-hooks']['kept'])
        # A post hook that fails leaves the pause on (jobs may still be paused); resume again ends it.
        self.codes('post', 1, 0)
        code, _, err = self.main('resume')
        self.assertEqual(code, 1)
        self.assertIn('the pause stays on', err)
        self.assertTrue(os.path.exists(self.marker))
        self.assertEqual(self.main('resume')[0], 0)
        self.assertFalse(os.path.exists(self.marker))
        self.assertEqual(self.main('resume')[0], 0)  # nothing paused: the hooks are safe to run again
        self.assertEqual(self.calls(), ['pre', 'pre', 'run_detached', 'pre', 'stop', 'start', 'post', 'post', 'post'])
        self.assertEqual(self.units.kept, [])  # no owner, no longest time: nothing watches it

    def test_a_copy_killed_inside_a_held_pause_leaves_it_on_and_resume_then_ends_it(self):
        self.pause()
        run = self.killed("on['start'] = kill")
        self.assertEqual(self.main('resume')[0], 1)  # between its pre and post hooks: its guard comes first
        for journal_whole in (True, False):  # the marker says whose pause it is, also when the journal cannot be read
            with self.subTest(journal_whole=journal_whole):
                path = os.path.join(self.m.state, 'journal.jsonl')
                with open(path, 'rb') as f:
                    whole = f.read()
                if not journal_whole:
                    self.m.write('kit-state/journal.jsonl', b'{}\n' + whole)
                did = coldcopy.guard(config.load(), self.adapter, run['id'])
                self.m.write('kit-state/journal.jsonl', whole)
                self.assertIn('stays on', did[-1])
                self.assertTrue(os.path.exists(self.marker))
        self.assertNotIn('post', self.calls())
        code, _, err = self.main('resume')  # the run still needs settling, but its guard is done with the jobs
        self.assertEqual((code, os.path.exists(self.marker)), (0, False), err)

    def test_a_marker_a_killed_run_left_is_not_a_held_pause(self):
        self.killed("on['stop'] = kill")
        journal.settle(self.m.state, 'looked at it')
        self.assertFalse(pause.held(pause.read(self.m.state)))
        self.adapter.start()
        self.distinct_stamps()
        self.copy(owner_says_go=True)  # it takes the marker over, and its post hooks end it
        self.assertFalse(os.path.exists(self.marker))
        self.m.write('kit-state/paused.json', '')  # one that cannot be read may be anyone's: kept until `resume`
        self.copy(owner_says_go=True)
        self.assertTrue(os.path.exists(self.marker))
        self.assertEqual(self.main('resume')[0], 0)
        self.assertFalse(os.path.exists(self.marker))

    def test_an_owned_pause_ends_by_itself_when_its_owner_is_gone_or_its_time_is_up(self):
        self.assertIn('no such user unit', self.pause('--owner', 'never-was', code=1))
        self.assertFalse(os.path.exists(self.marker))
        self.assertEqual(self.calls(), [])  # an owner that never existed: nothing paused
        ends = {'gone': lambda: self.units.runs.clear(),
                'restarted (a reboot too)': lambda: self.units.runs.update({'window.service': 'run-2'}),
                'time up': lambda: setattr(self, 'clock', self.clock + 600)}
        for name, end in ends.items():
            with self.subTest(name):
                self.units.runs['window.service'] = 'run-1'
                for _ in range(2):  # paused again by the same owner: the same pause
                    self.pause('--owner', 'window', '--max-seconds', '600')
                self.assertIn('pause-watch', self.units.kept[-1])
                self.assertFalse(self.watch(looks=2))
                self.units.runs['window.service'], real = osadapter.AdapterError('no answer'), 'run-1'
                self.assertFalse(self.watch())  # cannot tell: not gone
                self.units.runs['window.service'] = real
                end()
                self.codes('post', 1, 0)
                before = len(self.calls())
                self.assertTrue(self.watch(looks=5))  # a post hook that fails is run again
                self.assertEqual(self.calls()[before:], ['post', 'post'])
                self.assertFalse(os.path.exists(self.marker))
                last = self.log()[-1]
                self.assertEqual((last['what'], last['owner'], last['reason']),
                                 ('resumed', 'window.service', 'a planned switch'))
                self.assertIn('time is up' if name == 'time up' else 'is gone', last['why'])
                self.assertEqual(self.units.forgot[-1], pause.WATCH_UNIT)
                self.assertTrue(self.watch())  # started again (a kill after the marker went, a boot): nothing to do
                self.assertEqual(len(self.calls()), before + 2)

    def test_the_watch_leaves_a_pause_alone_that_is_not_its_to_end(self):
        self.pause('--owner', 'window')
        run = self.killed("on['stop'] = kill")  # the owner's copy dies with it, T3 stopped
        self.units.runs.clear()
        self.assertFalse(self.watch(looks=3))
        self.assertEqual([r['what'] for r in self.log()], ['not resumed yet'])  # said once
        coldcopy.guard(config.load(), self.adapter, run['id'])
        self.assertTrue(self.watch())
        self.assertEqual(self.calls().count('post'), 1)
        # A way back that stopped T3 holds the jobs on purpose, although that run ended.
        journal.settle(self.m.state, 'looked at it')
        self.units.runs['window.service'] = 'run-1'
        self.pause('--owner', 'window')
        self.units.runs.clear()
        with self.assertRaises(RuntimeError), journal.run(self.m.state, 'back') as r, r.step('stop-service'):
            raise RuntimeError('half-restored')
        self.assertFalse(self.watch())
        self.assertTrue(os.path.exists(self.marker))
        self.pause()  # someone wants it on whatever became of the owner: as a pause without one
        journal.settle(self.m.state, 'looked at it')
        self.assertTrue(self.watch())
        self.assertTrue(os.path.exists(self.marker))
        self.units.runs['window.service'] = 'run-1'
        self.assertIn('only `t3-golive resume` ends it', self.pause('--owner', 'window'))  # and an owner cannot take it
        self.assertNotIn('owner', self.facts())

    def test_a_pause_handed_on_outlives_its_owner_but_not_the_next_step(self):
        self.assertEqual(self.main('pause-hand-over', '--next', 'x', '--max-seconds', '60')[0], 1)  # none is on
        self.pause('--owner', 'window', '--max-seconds', '600')
        self.units.runs['other.service'] = 'run-7'
        self.assertIn('which still runs', self.pause('--owner', 'other', code=1))
        self.assertEqual(self.main('pause-hand-over', '--to', 'never-was')[0], 1)
        self.assertEqual(self.main('pause-hand-over', '--next', 'the switch')[0], 1)  # it could outlive everything
        self.assertEqual(self.facts()['owner']['unit'], 'window.service')
        self.assertEqual(self.main('pause-hand-over', '--next', 'the switch', '--max-seconds', '900')[0], 0)
        del self.units.runs['window.service']
        self.assertFalse(self.watch())
        self.pause('--owner', 'other')  # the next step takes it
        self.assertEqual(self.main('pause-hand-over', '--to', 'other', '--max-seconds', '60')[0], 0)
        self.assertFalse(self.watch())
        self.clock += 60
        self.assertEqual(self.main('pause-hand-over', '--to', 'other')[0], 1)  # its time is up already
        self.assertTrue(self.watch())
        self.assertEqual([r['what'] for r in self.log()], ['handed on', 'handed on', 'resumed'])

    def test_pause_waits_for_a_job_that_still_runs_as_long_as_systemd_lets_it(self):
        self.m.write('bin/busy', f'''#!{sys.executable} -I
import os
with open({self.m.path("busy.left")!r}, 'r+') as f:
    left = int(f.read()) - 1
    f.seek(0); f.truncate(); f.write(str(left))
if left >= 0:
    print('still-running: job.service')
    raise SystemExit(75)
''', mode=0o755)
        self.configure(preHooks=[self.m.path('bin/busy')])
        now = [0.0]
        self.units.limits['job.service'] = ('activating', 900)
        with mock.patch.object(pause.time, 'monotonic', side_effect=lambda: now.__setitem__(0, now[0] + 100) or now[0]):
            self.m.write('busy.left', '3')
            self.assertIn('waiting for a job that still runs: job.service', self.pause())
            self.assertEqual(self.main('resume')[0], 0)
            self.m.write('busy.left', '999')
            self.assertIn('job.service still runs after 960 s', self.pause(code=1))
        self.assertTrue(os.path.exists(self.marker))  # some jobs may be paused: `resume` ends it
        self.assertEqual(self.main('resume')[0], 0)
        self.m.write('busy.left', '1')  # inside a run the wait is one hook's: it refuses, T3 is not stopped
        with self.assertRaises(journal.Refused):
            self.copy(owner_says_go=True)
        self.assertNotIn('stop', self.calls())
        self.assertFalse(os.path.exists(self.marker))

    def test_what_systemd_says_of_a_unit(self):
        a = osadapter.SystemdUser()
        said = {'TimeoutStartUSec': '1h 15min', 'RuntimeMaxUSec': 'infinity', 'TimeoutStopUSec': '1min 30s',
                'InvocationID': 'abc'}
        for state, run, limit in (('activating', 'abc', 4500), ('active', 'abc', None), ('deactivating', 'abc', 90),
                                  ('inactive', None, 0), ('failed', None, 0)):
            with self.subTest(state):
                self.m.write('service.json', json.dumps({**said, 'ActiveState': state}))
                self.assertEqual((a.unit_run('job'), a.unit_limit('job')), (run, (state, limit)))
        self.assertIn('job.service', self.m.calls('systemctl-calls.jsonl')[-1])
        with self.assertRaises(osadapter.AdapterError):
            a.unit_run('--now')


class WalBeginsWith(unittest.TestCase):
    """_wal_begins_with: does a WAL begin, up to a whole frame, with the bytes of a SHA256 (fork #300 fix round)."""
    PAGE = 512

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='golive-walprefix-')
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, 'x.sqlite-wal')
        header = b'\x37\x7f\x06\x82' + (3007000).to_bytes(4, 'big') + self.PAGE.to_bytes(4, 'big') + os.urandom(20)
        self.frame = 24 + self.PAGE
        self.wal = header + os.urandom(4 * self.frame)
        self.write(self.wal)

    def write(self, data):
        with open(self.path, 'wb') as f:
            f.write(data)

    def begins(self, data):
        return coldcopy._wal_begins_with(self.path, hashlib.sha256(data).hexdigest())

    def test_the_header_and_whole_frames_are_found_and_nothing_else_is(self):
        for k in range(5):
            with self.subTest(frames=k):
                self.assertTrue(self.begins(self.wal[:32 + k * self.frame]))
        for cut in (0, 31, 33, 32 + self.frame - 1, 32 + self.frame + 1, len(self.wal) - 1):
            with self.subTest(cut=cut):
                self.assertFalse(self.begins(self.wal[:cut]), 'not a whole frame: cannot be a kept -wal appended to')
        self.assertFalse(self.begins(self.wal + b'x'), 'longer than the file')
        torn = self.wal + os.urandom(100)
        self.write(torn)
        self.assertFalse(self.begins(torn), 'a last frame cut short is not a whole frame, even as the whole file')
        self.assertTrue(self.begins(self.wal), 'the whole frames before it still are')
        self.write(self.wal)
        other = bytearray(self.wal[:32 + 2 * self.frame])
        other[40] ^= 1
        self.assertFalse(self.begins(bytes(other)), 'a frame of other bytes')

    def test_a_tail_that_was_written_over_is_not_begun_with(self):
        # A WAL that started over keeps its length: old frames stay after the new ones until they are written
        # over. A kept -wal with such a tail, moved back and written to, no longer begins with the kept bytes.
        kept = self.wal
        home = bytearray(kept)
        home[32 + 2 * self.frame:32 + 3 * self.frame] = os.urandom(self.frame)
        self.write(bytes(home) + os.urandom(self.frame))
        self.assertFalse(self.begins(kept))
        self.assertTrue(self.begins(kept[:32 + 2 * self.frame]))

    def test_what_is_not_a_wal_or_has_no_sum_begins_with_nothing(self):
        self.assertFalse(coldcopy._wal_begins_with(self.path, None))
        self.assertFalse(coldcopy._wal_begins_with(self.path, ''))
        self.assertFalse(coldcopy._wal_begins_with(os.path.join(self.dir, 'none'), hashlib.sha256(b'').hexdigest()))
        os.symlink(self.path, os.path.join(self.dir, 'link'))
        self.assertFalse(coldcopy._wal_begins_with(os.path.join(self.dir, 'link'),
                                                   hashlib.sha256(self.wal[:32]).hexdigest()))
        for page in (0, 1, 500, 513, 131072):
            with self.subTest(page_size=page):
                self.write(self.wal[:8] + page.to_bytes(4, 'big') + self.wal[12:])
                with open(self.path, 'rb') as f:
                    self.assertFalse(self.begins(f.read(32)), 'no page size, no frame to count by')
        self.write(self.wal[:20])
        self.assertFalse(self.begins(self.wal[:20]), 'shorter than a header')
        self.write(b'')
        self.assertFalse(self.begins(b''))

    def test_a_page_size_of_65536_is_read(self):
        big = self.wal[:8] + (65536).to_bytes(4, 'big') + self.wal[12:32] + os.urandom(2 * (24 + 65536))
        self.write(big)
        self.assertTrue(self.begins(big[:32 + 24 + 65536]))
        self.assertFalse(self.begins(big[:32 + self.frame]))


class Manifest(unittest.TestCase):
    def test_a_manifest_this_kit_cannot_read_is_incomplete(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        d = m.path('c')
        os.makedirs(d)
        for text in (None, '{', '[]', json.dumps({'manifestVersion': 2, 'complete': True, 'files': []}),
                     json.dumps({'manifestVersion': 1, 'complete': 'yes', 'files': []})):
            with self.subTest(text=text):
                if text is not None:
                    m.write('c/manifest.json', text)
                with self.assertRaises(coldcopy.Incomplete):
                    coldcopy.read_manifest(d)


if __name__ == '__main__':
    unittest.main()
