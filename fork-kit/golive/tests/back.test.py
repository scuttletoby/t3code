"""t3-golive back (W1, W2, W3) and status on a fake machine (golive_fixture.py, back_fixture.py): the service
manager is faked, the T3 home is a temp folder, a stub t3 acts as the fork build, the old build and an upstream
nightly. Nothing here stops, starts, reads or calls a real T3 or its port.
python3 -I -B fork-kit/golive/tests/back.test.py
"""
import errno, hashlib, io, json, os, re, shlex, shutil, socket, subprocess, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import golive_fixture as fx  # noqa: E402
import back_fixture as bx  # noqa: E402
from golive import back, check, coldcopy, config, journal, keptruntime, launchers, live, space  # noqa: E402

# A back run in its own process, SIGKILLed where `setup` says.
KILLED = '''import os, sys
sys.path[:0] = {paths!r}
import back_fixture as bx
from golive import back, coldcopy, config, keptruntime, osadapter, strays
config.MACHINE_FILE, config.MACHINE_OWNER = {machine!r}, os.getuid()
osadapter.SYSTEMCTL, osadapter.CGROUP_FILE = {systemctl!r}, {cgroup!r}
strays.NET_TCP = {net_tcp!r}  # the fixture's: never this machine's own SSH tunnels
coldcopy.POLL, coldcopy.STOP_WAIT, coldcopy.START_WAIT = 0.01, 3, 3
back.T3_STUB = {stub!r}


def kill(*args):
    os.kill(os.getpid(), 9)


on = {{}}
{setup}
back.run_back(config.load(), bx.Adapter({root!r}, None, on=on), 'w1', lose_work_since={since!r}, say=lambda l: None)
'''


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


class BackBase(unittest.TestCase):
    def setUp(self):
        self.m = bx.Machine()
        self.addCleanup(self.m.close)
        self.m.standard()
        self.adapter = bx.Adapter(self.m.root, self.m)
        patcher = mock.patch.multiple(coldcopy, QUIET_GAP=0, POLL=0.01, STOP_WAIT=3, START_WAIT=3, GUARD_WAIT=0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(back, 'T3_STUB', self.m.path('bin/t3-stub'))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(os.environ, {'T3CODE_INSTALL_BIN_DIR': self.m.path('user-bin')})  # never the real ~
        patcher.start()
        self.addCleanup(patcher.stop)
        self.said = []

    def take_copy(self):
        result = coldcopy.run_copy(config.load(), self.adapter, owner_says_go=True, say=self.said.append)
        self.copy, self.at = result['copy'], coldcopy.read_manifest(result['copy'])['createdAt']
        self.copied = sha(os.path.join(self.copy, 'userdata/statev2.sqlite'))
        return self.copy

    def switch(self, keep=True, old=fx.LIVE):
        """A switch to the fork build, journalled as PR 6 will: the counts before it, the old build's runtime kept
        (keptruntime.keep, before the update), the fork build's update (it prunes the old runtime, as upstream's
        does), its verify."""
        with journal.run(self.m.state, 'switch') as r:
            with r.step('check') as facts:
                facts['reportCounts'] = {'projects': 3, 'projectsArchived': 0, 'threads': 40, 'threadsArchived': 2}
            if keep:
                with r.step('keep-runtime', version=old) as facts:
                    facts.update(keptruntime.keep(r, config.load(), old))
            with r.step('update', version=fx.TARGET):
                self.m.switched()
                self.m.upstream_update(fx.TARGET)
            with r.step('verify') as facts:
                facts.update(version=fx.TARGET, pid=self.m.server.pid)
        self.migrated = sha(self.m.path('home/userdata/statev2.sqlite'))
        os.unlink(self.m.path('back-t3-calls.jsonl'))  # the switch's own update is not one of back's

    def back(self, way, **kw):
        return back.run_back(config.load(), self.adapter, way, say=self.said.append, **kw)

    def calls(self):
        return [c[0] for c in self.m.calls('fake-adapter-calls.jsonl')]

    def updates(self):
        return [c for c in self.m.calls('back-t3-calls.jsonl') if c[0] == 'update']

    def live_version(self):
        with open(self.m.path('home/runtime/service-state.json')) as f:
            return json.load(f)['activeVersion']

    def db(self):
        return sha(self.m.path('home/userdata/statev2.sqlite'))

    def kept(self):
        return {sha(p) for p, _ in coldcopy.kept_files(self.m.home)}

    def last_run(self):
        return journal.read(self.m.state)[0][-1]

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(back.osadapter, 'for_this_os', return_value=self.adapter):
            code = check.main(list(args), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def started(self):
        return [s['step'] for s in self.last_run()['steps'] if s['phase'] == 'started']

    def stuck_w1(self, version=fx.LIVE, reruns=1):
        """A W1 whose update ran but whose build never comes up: its verify finishes and fails, and so does each
        rerun's (a rerun only verifies: no second stop or restore). reruns=1: two failed verifies, what W2 and W3
        need to follow it; called again, it is one more failing rerun. Returns what the last one printed on stderr."""
        self.m.write('never-starts', version)
        with mock.patch.object(coldcopy, 'START_WAIT', 0.2):
            for n in range(1 + reruns):
                code, out, err = self.main('back', '--way', 'w1', '--here', '--lose-work-since', self.at)
                self.assertEqual(code, 1, out + err)
                self.assertIn('did not come back', err)
                self.assertEqual(self.started()[-2:], ['verify', 'verify-failed'])
        if reruns:
            self.assertEqual(self.started(), ['follows', 'resume', 'verify', 'verify-failed'])
        return err

    def killed(self, setup):
        """A W1 in its own process, SIGKILLed where `setup` says: no end line, as a kill or a power loss leaves."""
        script = KILLED.format(paths=[os.path.dirname(os.path.abspath(__file__)), os.path.join(fx.KIT, 'lib'),
                                      fx.COMMON], machine=config.MACHINE_FILE, systemctl=back.osadapter.SYSTEMCTL,
                               cgroup=back.osadapter.CGROUP_FILE, net_tcp=back.strays.NET_TCP, root=self.m.root,
                               setup=setup, since=self.at,
                               stub=self.m.path('bin/t3-stub'))
        p = subprocess.run([sys.executable, '-I', '-B', '-c', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, -9, p.stderr)
        self.assertIsNone(self.last_run()['end'])

    def without_failed_marks(self):
        """The journal as a kit from before the "verify-failed" mark wrote it: the same runs, without those steps."""
        path = os.path.join(self.m.state, 'journal.jsonl')
        with open(path, 'rb') as f:
            rows = [json.loads(line) for line in f]
        rewrite(path, [row for row in rows if row.get('step') != 'verify-failed'])


class Ways(BackBase):
    def test_no_copy_names_w1_impossible_and_why(self):
        self.switch()
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w1']['ok'])
        self.assertIn('no finished copy of this home', ways['w1']['why'])

    def test_an_incomplete_copy_is_never_used_and_is_named(self):
        self.take_copy()
        os.unlink(os.path.join(self.copy, coldcopy.MANIFEST))
        self.switch()
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w1']['ok'])
        self.assertIn('incomplete', ways['w1']['why'])
        self.assertIn(self.copy, ways['w1']['why'])

    def test_a_copy_of_another_build_whose_t3_is_not_kept_is_refused(self):
        self.take_copy()
        self.switch(keep=False)
        self.assertFalse(os.path.exists(self.m.path(f'home/runtime/versions/{fx.LIVE}')))  # pruned, as upstream does
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w1']['ok'])
        self.assertIn(f'the t3 {fx.LIVE} it was taken under is not kept', ways['w1']['why'])
        self.assertIn('prunes', ways['w1']['why'])
        with self.assertRaisesRegex(journal.Refused, 'w1 is not possible now: .* not kept'):
            self.back('w1', lose_work_since=self.at)

    def test_a_copy_of_another_home_is_never_listed(self):
        self.take_copy()
        path = os.path.join(self.copy, coldcopy.MANIFEST)
        with open(path) as f:
            manifest = json.load(f)
        with open(path, 'w') as f:
            json.dump({**manifest, 'home': self.m.path('another-home')}, f)
        self.assertEqual(back.copies(config.load()), [])
        self.assertIn('no finished copy of this home', back.ways(config.load(), self.adapter)['w1']['why'])

    def test_copies_of_the_same_second_go_by_their_runs_in_the_journal_never_by_the_folder_listing(self):
        # #479: a copy's time is a whole second. Two copies of one second were ordered by os.listdir alone, so W1
        # restored whichever the folder listed first (the older copy, under an older build, in half the runs of
        # the FollowStuckW1 test that takes two copies quickly). Here the clock even steps back between them, so
        # the folder names sort the wrong way round: only the journal says which copy is the newer one.
        with mock.patch.object(coldcopy, '_stamp', return_value='20261101T000001Z'):
            first = self.take_copy()
        with mock.patch.object(coldcopy, '_stamp', return_value='20261101T000000Z'):
            second = self.take_copy()
        path = os.path.join(second, coldcopy.MANIFEST)
        with open(path) as f:
            manifest = json.load(f)
        with open(path, 'w') as f:
            json.dump({**manifest, 'createdAt': '20261101T000001Z'}, f)
        real = os.listdir

        def listed(order):
            """os.listdir with the backups folder in `order`, as one file system or another may list it."""
            return mock.patch.object(os, 'listdir', lambda p='.': order(real(p)) if p == self.m.backups else real(p))

        for order in (sorted, lambda names: sorted(names, reverse=True)):
            with listed(order):
                self.assertEqual(sorted(os.listdir(self.m.backups)), sorted(map(os.path.basename, (first, second))))
                self.assertEqual([f for f, _ in back.copies(config.load())], [second, first])
                self.assertEqual(back.ways(config.load(), self.adapter)['w1']['copy'], second)
        # A manifest whose run the journal does not hold (here not even a run id) counts as before every run it holds.
        with open(path, 'w') as f:
            json.dump({**manifest, 'createdAt': '20261101T000001Z', 'runId': ['not', 'an', 'id']}, f)
        self.assertEqual([f for f, _ in back.copies(config.load())], [first, second])
        # Runs the journal does not hold (it was moved aside, or it cannot be read): one fixed order, by name.
        journal_file = os.path.join(self.m.state, 'journal.jsonl')
        for damage in (lambda: self.m.write('kit-state/journal.jsonl', 'not a journal line\n{}\n'),
                       lambda: os.unlink(journal_file)):
            damage()
            for order in (sorted, lambda names: sorted(names, reverse=True)):
                with listed(order):
                    self.assertEqual([f for f, _ in back.copies(config.load())], [first, second])

    def two_copies(self):
        """Two copies, `first` taken in an earlier run than `second`; first's folder name sorts above second's."""
        with mock.patch.object(coldcopy, '_stamp', return_value='20261101T000001Z'):
            first = self.take_copy()
        with mock.patch.object(coldcopy, '_stamp', return_value='20261101T000000Z'):
            second = self.take_copy()
        return first, second

    def manifest(self, copy, **fields):
        """Change a copy's manifest fields (None drops one), as an older kit or a hand edit leaves it."""
        path = os.path.join(copy, coldcopy.MANIFEST)
        with open(path) as f:
            manifest = json.load(f)
        with open(path, 'w') as f:
            json.dump({k: v for k, v in {**manifest, **fields}.items() if v is not None}, f)

    def order(self):
        return [f for f, _ in back.copies(config.load())]

    def test_copies_of_different_seconds_go_by_their_time_first_whatever_the_journal_says(self):
        # createdAt decides first; the journal only orders copies of one second.
        first, second = self.two_copies()
        self.manifest(first, createdAt='20261101T000002Z')
        self.manifest(second, createdAt='20261101T000001Z')
        self.assertEqual(self.order(), [first, second])  # the later run took the copy with the older time
        self.assertEqual(back.ways(config.load(), self.adapter)['w1']['copy'], first)
        self.manifest(first, runId=None)  # a run the journal does not hold: still first, as its time is newer
        self.assertEqual(self.order(), [first, second])

    def test_an_unknown_run_counts_as_before_the_journals_first_run(self):
        self.m.config(keepCopies=3)
        first, second = self.two_copies()
        runs = journal.read(self.m.state)[0]
        self.manifest(first, runId=runs[0]['id'])  # the journal's first run, place 0
        self.manifest(second, createdAt='20261101T000001Z', runId=None)
        self.assertEqual(self.order(), [first, second])
        with mock.patch.object(coldcopy, '_stamp', return_value='20261101T000009Z'):
            third = self.take_copy()  # a third copy named above both: the unknown run must not tie with place 0
        self.manifest(third, createdAt='20261101T000001Z', runId=None)
        self.assertEqual(self.order(), [first, third, second])

    def test_a_run_id_that_is_not_text_is_never_matched_by_its_text(self):
        first, second = self.two_copies()
        self.manifest(second, createdAt='20261101T000001Z')
        with open(os.path.join(first, coldcopy.MANIFEST)) as f:
            first_run = json.load(f)['runId']
        # A hand-edited journal whose later runs have the ids "None" and "7".
        rewrite(os.path.join(self.m.state, 'journal.jsonl'),
                [{'v': journal.JOURNAL_VERSION, 'run': rid, 'at': '20261101T000000Z', 'event': 'begin'}
                 for rid in (first_run, 'None', '7')])
        for rid in (None, 7):  # no run id, or a number: neither is the run "None" or "7"
            self.manifest(second, runId=rid)
            self.assertEqual(self.order(), [first, second])
        self.manifest(second, runId='7')  # the same id as text is that run
        self.assertEqual(self.order(), [second, first])

    def test_an_unreadable_journal_counts_as_a_damaged_one(self):
        # The journal says second is newer, the folder names say first: an unreadable journal leaves the names.
        first, second = self.two_copies()
        self.manifest(second, createdAt='20261101T000001Z')
        self.assertEqual(self.order(), [second, first])
        path = os.path.join(self.m.state, 'journal.jsonl')
        kept = path + '.kept'
        os.rename(path, kept)
        line = '{"v": %d, "prev": "", "event": "begin", "run": %s}\n'
        damages = {'a directory': lambda: os.mkdir(path),
                   'a run id that is a list': lambda: self.m.write('kit-state/journal.jsonl',
                                                                   line % (journal.JOURNAL_VERSION, '[1]')),
                   'nested too deep': lambda: self.m.write('kit-state/journal.jsonl', '[' * 100000 + '\n{}\n')}
        if os.getuid() != 0:  # root reads a file of mode 000
            damages['not readable'] = lambda: (shutil.copy(kept, path), os.chmod(path, 0))
        for name, damage in damages.items():
            with self.subTest(name):
                damage()
                with self.assertRaises((OSError, TypeError, RecursionError)):
                    journal.read(self.m.state)  # every other reader of the journal stops on it
                self.assertEqual(self.order(), [first, second])
                if os.path.isdir(path):
                    os.rmdir(path)
                else:
                    os.unlink(path)

    def test_an_install_complete_naming_another_version_is_not_a_whole_runtime(self):
        self.assertIsNotNone(back.installed_t3(self.m.home, fx.LIVE))
        self.m.write(f'home/runtime/versions/{fx.LIVE}/.install-complete', fx.TARGET)
        self.assertIsNone(back.installed_t3(self.m.home, fx.LIVE))
        os.rename(self.m.path(f'home/runtime/versions/{fx.LIVE}'), self.m.path('elsewhere'))
        self.m.write('elsewhere/.install-complete', fx.LIVE)
        os.symlink(self.m.path('elsewhere'), self.m.path(f'home/runtime/versions/{fx.LIVE}'))
        self.assertIsNone(back.installed_t3(self.m.home, fx.LIVE))  # upstream passes a linked version folder by

    def test_no_report_runs_beside_a_pending_update(self):
        self.switch()
        pending = {'status': 'pending', 'fromVersion': fx.TARGET, 'targetVersion': bx.BASE}
        self.m.write('home/runtime/service-state.json',
                     json.dumps({'protocol': 3, 'activeVersion': fx.TARGET, 'update': pending}))
        report, why = back.live_report(config.load(), self.adapter)
        self.assertIsNone(report)
        self.assertIn('not running steadily', why)
        self.assertEqual([c for c in self.m.calls('back-t3-calls.jsonl') if c[0] == '__fork-report'], [])

    def test_here_is_refused_inside_the_boot_service(self):
        self.take_copy()
        self.switch()
        runs = len(journal.read(self.m.state)[0])
        with mock.patch.object(self.adapter, 'inside_service', return_value=True):
            code, out, err = self.main('back', '--way', 'w1', '--here', '--lose-work-since', self.at)
        self.assertEqual(code, 1)
        self.assertIn('runs inside', err)
        self.assertEqual(len(journal.read(self.m.state)[0]), runs)
        self.assertEqual(self.updates(), [])

    def test_a_copy_taken_under_the_build_running_now_is_no_way_back(self):
        self.take_copy()
        self.switch()
        path = os.path.join(self.copy, coldcopy.MANIFEST)  # as if taken under the fork build
        with open(path) as f:
            manifest = json.load(f)
        with open(path, 'w') as f:
            json.dump({**manifest, 'liveVersion': fx.TARGET}, f)
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w1']['ok'])
        self.assertIn('not older than', ways['w1']['why'])

    def test_w2_needs_a_fork_build_live_and_its_base_nightly_staged_or_installed(self):
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w2']['ok'])
        self.assertIn('not a fork build', ways['w2']['why'])
        self.switch()
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w2']['ok'])
        self.assertIn(f'{bx.BASE} is not available', ways['w2']['why'])
        self.m.stage_release(bx.BASE)
        ways = back.ways(config.load(), self.adapter)
        self.assertTrue(ways['w2']['ok'], ways['w2'])
        self.assertEqual(ways['w2']['version'], bx.BASE)

    def test_w3_needs_an_upstream_stable_newer_than_the_base(self):
        self.switch()
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w3']['ok'])
        self.assertIn(f'no upstream stable newer than {bx.BASE}', ways['w3']['why'])
        self.m.stage_release('0.1.9')  # stable, but older than the base: not W3
        self.assertFalse(back.ways(config.load(), self.adapter)['w3']['ok'])
        self.m.stage_release(bx.STABLE)
        ways = back.ways(config.load(), self.adapter)
        self.assertTrue(ways['w3']['ok'], ways['w3'])
        self.assertEqual(ways['w3']['version'], bx.STABLE)

    def test_back_with_no_way_lists_the_three_and_changes_nothing(self):
        self.take_copy()
        self.switch()
        before = self.m.snapshot()
        code, out, err = self.main('back')
        self.assertEqual(code, 0, out + err)
        for way in ('W1', 'W2', 'W3'):
            self.assertIn(way, out)
        self.assertIn(f'--lose-work-since {self.at}', out)
        self.assertEqual(self.m.snapshot(), before)
        self.assertNotIn('stop', self.calls()[-1:])


class KeptRuntime(BackBase):
    """keptruntime: the old build's runtime kept outside the home (the switch calls keep() before its update)."""

    def keep(self):
        with journal.run(self.m.state, 'switch') as r:
            with r.step('keep-runtime') as facts:
                facts.update(keptruntime.keep(r, config.load(), fx.LIVE))
        return facts

    def test_keep_copies_the_runtime_out_of_the_home_and_reads_it_back(self):
        before = self.m.snapshot()
        facts = self.keep()
        self.assertEqual(facts['kept'], os.path.join(self.m.state, 'kept-runtimes', fx.LIVE))
        self.assertEqual(keptruntime.check(config.load(), fx.LIVE), (facts['kept'], None))
        self.assertEqual(sha(os.path.join(facts['kept'], 'runtime', 't3')),
                         sha(self.m.path(f'home/runtime/versions/{fx.LIVE}/t3')))
        self.assertEqual(self.m.snapshot(), before)  # nothing in the home changed

    def test_keep_twice_keeps_once(self):
        self.keep()
        record = os.path.join(self.m.state, 'kept-runtimes', fx.LIVE, keptruntime.RECORD)
        mtime = os.stat(record).st_mtime_ns
        self.assertTrue(self.keep()['already'])
        self.assertEqual(os.stat(record).st_mtime_ns, mtime)

    def test_keep_over_a_damaged_one_sets_it_aside_and_keeps_anew(self):
        kept = self.keep()['kept']
        with open(os.path.join(kept, 'runtime', 't3'), 'ab') as f:
            f.write(b'x')
        facts = self.keep()
        self.assertFalse(facts['already'])
        self.assertTrue(os.path.isdir(facts['setAside']))  # never deleted
        self.assertEqual(keptruntime.check(config.load(), fx.LIVE)[0], kept)

    def test_a_keep_stopped_half_way_is_never_used_and_keep_again_finishes(self):
        def stop(*args):
            raise KeyboardInterrupt
        with mock.patch.object(keptruntime, '_copy_file', side_effect=stop):
            with self.assertRaises(KeyboardInterrupt):
                self.keep()
        self.assertIsNone(keptruntime.check(config.load(), fx.LIVE)[0])
        self.assertEqual(os.listdir(os.path.join(self.m.state, 'kept-runtimes')), [f'.partial-{fx.LIVE}'])
        journal.settle(self.m.state, 'a test stopped the keep')
        self.keep()
        self.assertIsNotNone(keptruntime.check(config.load(), fx.LIVE)[0])
        self.assertEqual(os.listdir(os.path.join(self.m.state, 'kept-runtimes')), [fx.LIVE])

    def test_a_keep_is_synced_once_before_its_final_name_and_a_failed_sync_fails_it(self):
        kept, seen = os.path.join(self.m.state, 'kept-runtimes', fx.LIVE), []
        files = sum(len(f) for _, _, f in os.walk(self.m.path(f'home/runtime/versions/{fx.LIVE}')))

        def sync(path):  # what is on disk when the one sync runs: every file, no final name yet
            seen.append((os.path.exists(kept), sum(len(f) for _, _, f in os.walk(path))))
            raise OSError(errno.EIO, 'Input/output error', path)
        with mock.patch.object(keptruntime, '_syncfs', sync):
            with self.assertRaises(OSError):
                self.keep()
        self.assertEqual(seen, [(False, files)])  # once for the whole copy, not once per file
        self.assertIsNone(keptruntime.check(config.load(), fx.LIVE)[0])  # never used
        journal.settle(self.m.state, 'a test failed the sync')
        self.keep()  # the next keep removes the unfinished copy and keeps anew
        self.assertEqual(os.listdir(os.path.join(self.m.state, 'kept-runtimes')), [fx.LIVE])

    def test_plan_keep_refuses_before_any_step(self):
        cfg = config.load()
        self.assertGreater(keptruntime.plan_keep(cfg, fx.LIVE), 0)
        with self.assertRaisesRegex(ValueError, 'must stay free'):
            keptruntime.plan_keep(cfg, fx.LIVE, floor_bytes=1 << 62)
        with self.assertRaisesRegex(ValueError, 'nothing to keep'):
            keptruntime.plan_keep(cfg, '0.1.8')
        self.keep()
        self.assertEqual(keptruntime.plan_keep(cfg, fx.LIVE, floor_bytes=1 << 62), 0)  # kept already


    def kept_t3(self):
        return os.path.join(self.m.state, 'kept-runtimes', fx.LIVE, 'runtime', 't3')

    def test_check_finds_a_changed_byte_of_the_same_size(self):
        self.keep()
        with open(self.kept_t3(), 'r+b') as f:
            first = f.read(1)
            f.seek(0)
            f.write(bytes([first[0] ^ 1]))
        self.assertIn('does not match', keptruntime.check(config.load(), fx.LIVE)[1])

    def test_check_refuses_entries_the_record_does_not_name(self):
        self.keep()
        with open(os.path.join(self.m.state, 'kept-runtimes', fx.LIVE, 'runtime', 'extra.so'), 'w') as f:
            f.write('planted')
        self.assertIn('does not name (extra.so)', keptruntime.check(config.load(), fx.LIVE)[1])

    def test_check_refuses_a_record_of_another_version(self):
        self.keep()
        path = os.path.join(self.m.state, 'kept-runtimes', fx.LIVE, keptruntime.RECORD)
        with open(path) as f:
            record = json.load(f)
        with open(path, 'w') as f:
            json.dump({**record, 'version': '0.1.8'}, f)
        self.assertIn(f'is not a record of t3 {fx.LIVE}', keptruntime.check(config.load(), fx.LIVE)[1])

    def test_a_linked_kept_folder_is_never_used(self):
        kept = self.keep()['kept']
        os.rename(kept, self.m.path('elsewhere'))
        os.symlink(self.m.path('elsewhere'), kept)
        self.assertIn('is a link', keptruntime.check(config.load(), fx.LIVE)[1])

    def test_plan_keep_with_no_state_folder_nor_its_parent_is_a_refusal(self):
        cfg = config.load()
        cfg.state_dir = self.m.path('no/such/state')
        with self.assertRaisesRegex(ValueError, 'free disk'):
            keptruntime.plan_keep(cfg, fx.LIVE)
        self.assertFalse(os.path.exists(self.m.path('no')))

    def put_back(self):
        with journal.run(self.m.state, 'back') as r:
            with r.step('runtime') as facts:
                facts.update(keptruntime.put_back(r, config.load(), fx.LIVE))
        return facts

    def test_put_back_sets_an_incomplete_version_folder_aside_and_puts_the_kept_one_back(self):
        self.keep()
        os.unlink(self.m.path(f'home/runtime/versions/{fx.LIVE}/.install-complete'))
        facts = self.put_back()
        self.assertTrue(facts['putBack'])
        self.assertTrue(os.path.isdir(facts['setAside']))  # never deleted
        self.assertIsNotNone(back.installed_t3(self.m.home, fx.LIVE))

    def test_put_back_fails_when_the_runtime_is_not_whole_after_it(self):
        self.keep()
        shutil.rmtree(self.m.path(f'home/runtime/versions/{fx.LIVE}'))
        real, versions = keptruntime._fsync_dir, self.m.path('home/runtime/versions')

        def fsync(path):
            real(path)
            if path == versions:  # something takes the sentinel away right after the rename
                os.unlink(os.path.join(versions, fx.LIVE, keptruntime.SENTINEL))
        with mock.patch.object(keptruntime, '_fsync_dir', fsync):
            with self.assertRaisesRegex(RuntimeError, 'not a whole runtime after the put-back'):
                self.put_back()

class W1(BackBase):
    def setUp(self):
        super().setUp()
        self.take_copy()
        self.switch()

    def test_by_hand_it_needs_the_copy_s_time_typed(self):
        before, calls = self.m.snapshot(), self.calls()
        with self.assertRaisesRegex(journal.Refused, f'--lose-work-since {self.at}'):
            self.back('w1')
        with self.assertRaisesRegex(journal.Refused, 'does not match the copy'):
            self.back('w1', lose_work_since='20200101T000000Z')
        self.assertEqual(self.m.snapshot(), before)
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.last_run()['end']['result'], 'refused')

    def test_restores_the_copy_keeps_the_migrated_data_and_goes_back_to_the_old_build(self):
        self.m.set_report(fx.report(version=fx.TARGET, database={'counts': {
            'projects': 3, 'projectsArchived': 0, 'threads': 43, 'threadsArchived': 2}}))
        result = self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.db(), self.copied)
        self.assertIn(self.migrated, self.kept())  # moved aside, never deleted
        self.assertEqual(self.live_version(), fx.LIVE)
        self.assertEqual(result['version'], fx.LIVE)
        update = self.updates()[-1]
        self.assertEqual(update[:4], ['update', fx.LIVE, '--allow-downgrade', '--yes'])
        steps = [(s['step'], s['data']) for s in self.last_run()['steps'] if s['phase'] == 'started']
        self.assertEqual([s for s, _ in steps], ['plan', 'runtime', 'pre-hooks', 'stop-service', 'restore', 'update',
                                                 'verify', 'post-hooks'])
        self.assertEqual(steps[5][1]['t3'], self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))
        # off at boot before the data moves; the kit's holder keeps the home owned from the stop on (#530)
        self.assertEqual(self.calls()[-4:], ['disable', 'stop', 'run_detached', 'start'])
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertTrue(any('threads: 40 at the copy, 43 now' in line for line in self.said), self.said)
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_a_reserve_config_of_another_job_that_cannot_be_read_is_not_asked(self):
        self.m.config(diskReserveConfigs=[self.m.path('etc/backup-reserve.json')])  # not there, or half-written
        self.assertEqual(self.back('w1', lose_work_since=self.at)['version'], fx.LIVE)
        self.assertEqual(self.db(), self.copied)

    def test_room_for_all_it_can_write_is_asked_before_the_stop_and_only_the_margin_after_it(self):
        data = self.m.path('home/userdata')
        kept = space.tree_bytes(os.path.join(keptruntime.kept_dir(config.load(), fx.LIVE), 'runtime'))
        self.assertGreater(kept, 0)
        files, want = coldcopy.plan_restore(self.copy, self.m.home, from_home=self.m.home, version=fx.LIVE)
        plain = (sum(files[n]['bytes'] for n in want) + space.RUNNING_MARGIN
                 + sum(os.path.getsize(os.path.join(data, n)) for n in coldcopy._replaced(data, coldcopy.DEFAULT_RESTORE)))
        room = {}
        left = [self.m.write(f'home/userdata/{n}', b'left') for n in (
            f'settings.json{coldcopy.ASIDE}20250101T000000Z', f'.settings.json{coldcopy.RESTORE_TEMP}20250101T000000Z')]

        def free(_path):
            calls = self.calls()[before:]
            return room['stopped' if 'disable' in calls else 'paused' if 'pre' in calls else 'first']
        self.m.write('bin/pre', f'#!/bin/sh\necho \'["pre"]\' >> {self.m.path("fake-adapter-calls.jsonl")}\n', mode=0o755)
        self.m.config(preHooks=[self.m.path('bin/pre')])
        with mock.patch.object(coldcopy, '_free_bytes', free), \
                mock.patch.object(coldcopy, 'supports_reflink', return_value=False):
            for name, short, steps in (('the runtime is still to come', 'first', []),
                                       ('it is back, and the pre hooks took the room', 'paused',
                                        ['plan', 'runtime', 'pre-hooks', 'post-hooks'])):
                with self.subTest(name):
                    before = len(self.calls())
                    room = {'first': plain + kept, 'paused': plain, 'stopped': 0}
                    room[short] -= 1
                    with self.assertRaisesRegex(journal.Refused, 'way back') as e:
                        self.back('w1', lose_work_since=self.at)
                    self.assertIn(f'mv -n -- {shlex.join(left)} <', str(e.exception))
                    self.assertIn(f'at once run `t3-golive back --way w1 --lose-work-since {self.at}`',
                                  str(e.exception))
                    self.assertEqual(self.started(), steps)
                    self.assertFalse({'stop', 'disable'} & set(self.calls()[before:]))
                    self.assertEqual(self.live_version(), fx.TARGET)
                    shutil.rmtree(self.m.path(f'home/runtime/versions/{fx.LIVE}'), ignore_errors=True)
            before = len(self.calls())
            # what is written between the last look and the restore does not keep T3 down
            step = space.RUNNING_MARGIN - space.STOPPED_MARGIN
            room = {'first': plain + kept, 'paused': plain, 'stopped': plain - step}
            with self.assertRaisesRegex(Exception, 'full'), \
                    mock.patch.object(coldcopy, '_write_mark', side_effect=OSError('full')):
                self.back('w1', lose_work_since=self.at)
            # T3 is down now. The leftovers are no reason to refuse: restore() removes them, then looks.
            self.assertTrue(coldcopy._leftover_temps(data))
            room = dict.fromkeys(room, plain - step)
            self.assertEqual(self.back('w1', lose_work_since=self.at)['version'], fx.LIVE)
        self.assertEqual(self.db(), self.copied)

    def test_with_t3_down_a_missing_runtime_is_counted_before_it_is_put_back(self):
        data, versions = self.m.path('home/userdata'), self.m.path('home/runtime/versions')
        files, want = coldcopy.plan_restore(self.copy, self.m.home, from_home=self.m.home, version=fx.LIVE)
        self.adapter.stop()
        os.unlink(self.m.path('home/userdata/server-runtime.json'))

        def used():
            return space.tree_bytes(versions) + sum(p.stat().st_size for p in Path(data).iterdir()
                                                    if p.is_file() and not p.name.startswith(coldcopy.OWNER_LOCK))
        size = (used() + space.tree_bytes(os.path.join(keptruntime.kept_dir(config.load(), fx.LIVE), 'runtime'))
                + space.STOPPED_MARGIN + sum(files[n]['bytes'] for n in want)
                + sum(os.path.getsize(os.path.join(data, n))
                      for n in coldcopy._replaced(data, coldcopy.DEFAULT_RESTORE)))
        # what a restore stopped earlier left: here the last good copy of the database, should the copy be damaged
        source, mark = Path(self.copy, 'userdata', live.DATABASE), Path(data, coldcopy.RESTORE_MARK)
        good, temp = source.read_bytes(), Path(data, f'.{live.DATABASE}{coldcopy.RESTORE_TEMP}20250101T000000Z')
        temp.write_bytes(good)
        size += len(good)

        def shorter():
            nonlocal size
            size -= 1
        with mock.patch.object(coldcopy, '_free_bytes', lambda _: size - used()), \
                mock.patch.object(coldcopy, 'supports_reflink', return_value=False):
            for name, spoil, why in (
                    ('a damaged copy', lambda: source.write_bytes(good[:-1] + b'?'), 'does not match its manifest'),
                    ('a record that cannot be read', lambda: mark.write_text('{'), coldcopy.RESTORE_MARK),
                    ('a server the kit cannot stop', lambda: server.start(), 'a foreign server'),
                    ('one byte short', shorter, 'not enough free disk')):
                server = mock.patch.multiple(back.handoff, foreign=lambda *_: {'pid': 1}, said=lambda *_: 'a foreign server')
                temp.write_bytes(good)
                room = size
                spoil()
                with self.subTest(name):
                    with self.assertRaisesRegex(journal.Refused, why) as e:
                        self.back('w1', lose_work_since=self.at)
                    self.assertEqual(self.started(), [])
                    self.assertFalse(os.path.exists(os.path.join(versions, fx.LIVE)))
                    self.assertEqual(temp.read_bytes(), good)
                    self.assertEqual(f'mv -n -- {temp} <' in str(e.exception), name == 'one byte short')
                size = room
                source.write_bytes(good)
                mark.unlink(missing_ok=True)
                server.stop()
            temp.write_bytes(good)
            # a put-back stopped after its copy: what it left goes before the next one, so it is no reason to refuse
            copy_tree = keptruntime._copy_tree

            def stop(*args, **kw):
                copy_tree(*args, **kw)
                raise OSError('stopped here')
            with mock.patch.object(keptruntime, '_copy_tree', stop), self.assertRaisesRegex(OSError, 'stopped here'):
                self.back('w1', lose_work_since=self.at)
            self.assertTrue(os.path.isdir(os.path.join(versions, f'{keptruntime._PUT_BACK}{fx.LIVE}')))
            self.assertTrue(temp.exists())
            self.assertEqual(self.back('w1', lose_work_since=self.at)['version'], fx.LIVE)
        self.assertEqual(self.db(), self.copied)
        self.assertEqual(coldcopy._leftover_temps(data), [])

    def test_the_user_s_script_launcher_goes_back_to_the_old_build(self):
        """Upstream's script launcher, moved to the fork build by the switch: W1 points it at the build it verified."""
        script = self.m.path('user-bin/t3')
        os.makedirs(os.path.dirname(script))
        launchers.write_script(script, self.m.path(f'home/runtime/versions/{fx.TARGET}/t3'))
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(launchers.script_target(script), self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))
        links = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'links' and s['phase'] == 'done']
        self.assertEqual(links, [{'links': [script]}])

    def test_run_twice_the_second_sees_the_old_build_verified_and_does_nothing(self):
        self.back('w1', lose_work_since=self.at)
        snap, calls, updates = self.m.snapshot(), self.calls(), self.updates()
        result = self.back('w1', lose_work_since=self.at)
        self.assertTrue(result['nothing'])
        self.assertEqual(self.updates(), updates)
        self.assertNotIn('stop', self.calls()[len(calls):])
        self.assertEqual(self.m.snapshot(), snap)

    def test_automatic_inside_a_run_needs_no_time_typed(self):
        with journal.run(self.m.state, 'switch') as r:
            back.restore_and_downgrade(r, config.load(), self.adapter, self.copy, automatic=True,
                                       say=self.said.append)
        self.assertEqual(self.db(), self.copied)
        self.assertEqual(self.live_version(), fx.LIVE)

    def test_a_failed_downgrade_needs_settling_but_a_rerun_of_back_finishes_it(self):
        self.m.write('update.code', '3')
        with self.assertRaisesRegex(RuntimeError, 'exited 3'):
            self.back('w1', lose_work_since=self.at)
        self.assertTrue(journal.needs_settling(self.last_run()))
        with self.assertRaises(journal.Unfinished):  # anything else waits for settle
            coldcopy.run_copy(config.load(), self.adapter, owner_says_go=True, say=self.said.append)
        os.unlink(self.m.path('update.code'))
        with self.assertRaisesRegex(journal.Refused, 'stopped half-way: run `t3-golive back --way w1'):
            self.back('w2')
        self.assertTrue(journal.needs_settling(self.last_run()))  # a refused follow-up does not hide it
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.db(), self.copied)
        self.assertEqual(self.live_version(), fx.LIVE)
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_the_guard_timer_firing_during_a_manual_back_is_refused_by_the_lock(self):
        seen = []

        def guard_fires(*args):
            try:
                back.run_back(config.load(), self.adapter, 'w1', automatic=True, say=self.said.append)
            except journal.Busy as e:
                seen.append(str(e))
        self.adapter.on['stop'] = guard_fires
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(len(seen), 1)
        self.assertIn('back', seen[0])
        self.assertEqual(len(self.updates()), 1)

    def test_after_the_switch_pruned_the_old_runtime_w1_puts_the_kept_one_back(self):
        old = self.m.path(f'home/runtime/versions/{fx.LIVE}')
        self.assertFalse(os.path.exists(old))  # the switch's update pruned it, as upstream's does
        kept = os.path.join(self.m.state, 'kept-runtimes', fx.LIVE)
        self.assertTrue(back.ways(config.load(), self.adapter)['w1']['ok'])
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(sha(os.path.join(old, 't3')), sha(os.path.join(kept, 'runtime', 't3')))
        self.assertEqual(self.updates()[-1][:2], ['update', fx.LIVE])
        self.assertEqual(self.live_version(), fx.LIVE)
        done = [s['data'] for s in self.last_run()['steps'] if s['step'] == 'runtime' and s['phase'] == 'done']
        self.assertTrue(done[0]['putBack'])
        self.assertEqual(keptruntime.check(config.load(), fx.LIVE)[0], kept)  # still kept, never deleted

    def test_w1_after_w2_is_taken_not_called_already_back(self):
        self.m.stage_release(bx.BASE)
        self.back('w2')
        self.assertEqual(self.live_version(), bx.BASE)
        self.assertIsNotNone(keptruntime.check(config.load(), fx.LIVE)[0])  # W2's update left the kept one alone
        result = self.back('w1', lose_work_since=self.at)
        self.assertFalse(result.get('nothing'))
        self.assertEqual(self.live_version(), fx.LIVE)
        self.assertEqual(self.db(), self.copied)
        self.assertTrue(self.back('w1', lose_work_since=self.at)['nothing'])  # and now W1 twice is nothing to do

    def test_w1_after_w2_with_no_kept_runtime_is_refused_naming_why(self):
        self.m.stage_release(bx.BASE)
        self.back('w2')
        shutil.rmtree(os.path.join(self.m.state, 'kept-runtimes'))
        snap, calls = self.m.snapshot(), self.calls()
        with self.assertRaisesRegex(journal.Refused, f'w1 is not possible now: .*t3 {fx.LIVE} .* not kept'):
            self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.m.snapshot(), snap)
        self.assertEqual(self.calls(), calls)

    def test_a_corrupt_or_unfinished_kept_runtime_is_never_used(self):
        kept = os.path.join(self.m.state, 'kept-runtimes', fx.LIVE)
        with open(os.path.join(kept, 'runtime', 't3'), 'ab') as f:
            f.write(b'x')
        ways = back.ways(config.load(), self.adapter)
        self.assertFalse(ways['w1']['ok'])
        self.assertIn('does not match', ways['w1']['why'])
        snap, calls = self.m.snapshot(), self.calls()
        with self.assertRaisesRegex(journal.Refused, 'does not match'):
            self.back('w1', lose_work_since=self.at)
        os.unlink(os.path.join(kept, keptruntime.RECORD))
        self.assertIn('unfinished', back.ways(config.load(), self.adapter)['w1']['why'])
        self.assertEqual(self.m.snapshot(), snap)
        self.assertEqual(self.calls(), calls)

    def test_a_back_after_a_half_done_switch_is_never_already_back(self):
        self.back('w1', lose_work_since=self.at)
        with self.assertRaises(RuntimeError):
            with journal.run(self.m.state, 'switch') as r:
                with r.step('check'):
                    pass
                raise RuntimeError('the switch failed half-way')
        with self.assertRaises(journal.Refused):
            self.back('w1', lose_work_since=self.at)
        self.assertTrue(journal.needs_settling(self.last_run()))  # nothing looked at what the switch left: not ok

    def test_back_never_follows_a_stopped_copy(self):
        with self.assertRaises(RuntimeError):
            with journal.run(self.m.state, 'copy') as r:
                with r.step('stop-service'):
                    raise RuntimeError('killed')
        with self.assertRaises(journal.Unfinished):
            self.back('w1', lose_work_since=self.at)

    def test_an_older_stopped_back_s_plan_is_not_taken_up_again(self):
        with self.assertRaises(RuntimeError):  # a W2 stopped half-way, finished by a later back (ok)
            with journal.run(self.m.state, 'back') as r:
                with r.step('plan', way='w2', version=bx.BASE, t3=None, copy=None):
                    pass
                raise RuntimeError('stopped')
        with journal.run(self.m.state, 'back', may_follow=back.FOLLOWS) as r:
            pass
        with self.assertRaises(RuntimeError):  # then a switch stopped half-way, with no way back journalled
            with journal.run(self.m.state, 'switch') as r:
                with r.step('check'):
                    pass
                raise RuntimeError('stopped')
        self.back('w1', lose_work_since=self.at)  # not "the last back (w2) stopped half-way"
        self.assertEqual(self.live_version(), fx.LIVE)

    def test_the_hooks_run_before_the_stop_and_after_the_verify(self):
        self.m.hooks('pre-a', 'post-a')
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])
        steps = [s['step'] for s in self.last_run()['steps'] if s['phase'] == 'done']
        self.assertLess(steps.index('pre-hooks'), steps.index('stop-service'))
        self.assertGreater(steps.index('post-hooks'), steps.index('verify'))

    def test_a_failing_pre_hook_runs_the_post_hooks_and_never_stops_t3(self):
        self.m.hooks('pre-a', 'post-a')
        self.m.write('hooks.log.pre-a.code', '1')
        calls = self.calls()
        with self.assertRaisesRegex(journal.Refused, 'pre hook failed.*T3 was not stopped'):
            self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.db(), self.migrated)

    def status(self):
        with mock.patch.object(live, 'http_answers', return_value=(True, 'answers')):
            code, out, err = self.main('status')
        return code, out + err

    def test_a_failed_w1_after_the_stop_leaves_the_jobs_paused_until_a_back_ends_ok(self):
        self.m.hooks('pre-a', 'post-a')
        self.m.write('update.code', '3')
        code, out, err = self.main('back', '--way', 'w1', '--here', '--lose-work-since', self.at)
        self.assertEqual(code, 1)
        self.assertEqual(self.m.hook_log(), ['pre-a'])  # T3 was stopped: no post hook while it stays down
        self.assertIn('T3 stays stopped and is not started at boot', err)
        self.assertIn('background jobs stay paused', err)
        self.assertFalse(self.adapter.service()['enabled'])
        code, out = self.status()
        self.assertIn('background jobs stay paused', out)
        os.unlink(self.m.path('update.code'))
        self.assert_rerun_finishes()
        self.assertEqual(self.m.hook_log(), ['pre-a', 'pre-a', 'post-a'])

    def test_a_post_hook_failing_after_the_verify_is_finished_by_a_rerun_that_runs_only_the_post_hooks(self):
        self.m.hooks('pre-a', 'post-a')
        self.m.write('hooks.log.post-a.code', '1')
        code, out, err = self.main('back', '--way', 'w1', '--here', '--lose-work-since', self.at)
        self.assertEqual(code, 1)
        self.assertIn('a post hook failed', err)
        self.assertIn('runs only the post hooks', err)
        self.assertNotIn('stays stopped', err)
        self.assertTrue(self.adapter.service()['enabled'])
        code, out = self.status()
        self.assertEqual(code, 1, out)
        self.assertIn('only its post hooks are left', out)
        self.assertNotIn('stays stopped', out)
        self.assert_rerun_runs_only_what_is_left(['follows', 'resume', 'post-hooks'])
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a', 'post-a'])

    def assert_rerun_runs_only_what_is_left(self, steps):
        """T3 serves new work after the stopped back; the rerun must neither stop T3 nor restore the copy again."""
        self.m.write('home/userdata/statev2.sqlite', b'SQLite format 3\0' + b'new work' * 700)
        work, calls, updates = self.db(), self.calls(), self.updates()
        if os.path.exists(self.m.path('hooks.log.post-a.code')):
            os.unlink(self.m.path('hooks.log.post-a.code'))
        self.assertEqual(self.back('w1', lose_work_since=self.at)['version'], fx.LIVE)
        self.assertEqual(self.db(), work)
        self.assertNotIn('stop', self.calls()[len(calls):])
        self.assertNotIn('disable', self.calls()[len(calls):])
        self.assertEqual(self.updates(), updates)
        self.assertEqual([s['step'] for s in self.last_run()['steps'] if s['phase'] == 'started'], steps)
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertTrue(self.back('w1', lose_work_since=self.at)['nothing'])  # and then nothing is left

    def assert_rerun_finishes(self):
        self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.db(), self.copied)
        self.assertIn(self.migrated, self.kept())
        self.assertEqual(self.live_version(), fx.LIVE)
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_stopped_after_the_stop_then_run_again(self):
        self.killed("on['stop'] = kill")
        self.assertFalse(self.adapter.service()['enabled'])  # T3 does not start at boot on a half-way home
        self.assert_rerun_finishes()
        self.assertTrue(any('counts since the copy: cannot tell (T3 is not running steadily' in s for s in self.said))

    def test_stopped_after_the_move_aside_then_run_again(self):
        self.killed('real = coldcopy._write_mark\n'
                    'def mark(*a):\n    real(*a)\n    kill()\ncoldcopy._write_mark = mark')
        self.assert_rerun_finishes()

    def test_stopped_mid_copy_then_run_again(self):
        self.killed('real = coldcopy._copy_file\n'
                    'def copy(src, dst, *a):\n    open(dst, "wb").write(b"half")\n    kill()\n'
                    'coldcopy._copy_file = copy')
        self.assert_rerun_finishes()

    def test_stopped_mid_put_back_of_the_kept_runtime_then_run_again(self):
        self.killed('real = keptruntime._copy_file\n'
                    'def copy(src, dst, mode):\n    real(src, dst, mode)\n    kill()\n'
                    'keptruntime._copy_file = copy')
        self.assertFalse(os.path.exists(self.m.path(f'home/runtime/versions/{fx.LIVE}')))
        self.assert_rerun_finishes()

    def test_stopped_mid_downgrade_then_run_again(self):
        self.m.write('kill-after-update', '')
        self.killed('')
        os.unlink(self.m.path('kill-after-update'))
        self.assert_rerun_finishes()


    def test_killed_between_the_verify_and_the_post_hooks_then_run_again_runs_only_the_post_hooks(self):
        # In this process (the subprocess's fake service cannot start a server for the verify): stopped by a
        # BaseException at the post hooks, then the run's end line is cut, as a kill leaves it.
        self.m.hooks('pre-a', 'post-a')
        real = coldcopy._hooks

        def hooks(run, name, *a):
            if name == 'post-hooks':
                raise SystemExit('killed')
            return real(run, name, *a)
        with mock.patch.object(coldcopy, '_hooks', hooks), self.assertRaises(SystemExit):
            self.back('w1', lose_work_since=self.at)
        path = os.path.join(self.m.state, 'journal.jsonl')
        with open(path, 'rb') as f:
            lines = f.read().splitlines(keepends=True)
        self.assertEqual(json.loads(lines[-1])['event'], 'end')
        with open(path, 'wb') as f:
            f.writelines(lines[:-1])
        self.assertIsNone(self.last_run()['end'])
        self.assertEqual(self.m.hook_log(), ['pre-a'])
        self.assert_rerun_runs_only_what_is_left(['follows', 'resume', 'post-hooks'])
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])

    def test_killed_between_the_update_and_the_verify_then_run_again_verifies_without_a_second_restore(self):
        self.m.hooks('pre-a', 'post-a')
        self.killed('coldcopy._wait_started = kill')
        self.assertEqual(self.m.hook_log(), ['pre-a'])
        self.assert_rerun_runs_only_what_is_left(['follows', 'resume', 'verify', 'post-hooks'])
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])

    def test_killed_after_the_update_with_another_build_named_since_redoes_the_whole_w1(self):
        self.killed('coldcopy._wait_started = kill')
        os.unlink(self.m.path('start-requested'))
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': fx.TARGET}))
        calls = self.calls()
        self.assert_rerun_finishes()
        self.assertIn('stop', self.calls()[len(calls):])  # not resumed: the state no longer names t3 LIVE

    def test_a_resumed_w1_whose_verify_fails_runs_no_post_hook(self):
        self.m.hooks('pre-a', 'post-a')
        self.killed('coldcopy._wait_started = kill')
        os.unlink(self.m.path('start-requested'))  # T3 does not come back
        code, out, err = self.main('back', '--way', 'w1', '--here', '--lose-work-since', self.at)
        self.assertEqual(code, 1)
        self.assertIn('did not come back', err)
        self.assertIn('background jobs stay paused', err)
        self.assertEqual(self.m.hook_log(), ['pre-a'])
        self.assertEqual([s['step'] for s in self.last_run()['steps'] if s['phase'] == 'started'],
                         ['follows', 'resume', 'verify', 'verify-failed'])

    def test_a_kept_file_changed_after_the_check_is_refused_by_the_put_back(self):
        real, kept_t3 = keptruntime._copy_tree, os.path.join(self.m.state, 'kept-runtimes', fx.LIVE, 'runtime', 't3')

        def changed_first(src, dst, entries, *a, **kw):
            with open(kept_t3, 'r+b') as f:  # same size: only the hash tells
                first = f.read(1)
                f.seek(0)
                f.write(bytes([first[0] ^ 1]))
            return real(src, dst, entries, *a, **kw)
        calls = self.calls()
        with mock.patch.object(keptruntime, '_copy_tree', changed_first):
            with self.assertRaisesRegex(RuntimeError, 'changed since it was checked'):
                self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.calls(), calls)  # T3 never stopped
        self.assertIsNone(back.installed_t3(self.m.home, fx.LIVE))
        self.assertEqual(self.db(), self.migrated)

class W2W3(BackBase):
    def setUp(self):
        super().setUp()
        self.switch()

    def test_w2_runs_the_base_nightly_on_the_data_as_it_is(self):
        self.m.stage_release(bx.BASE)
        link = self.m.path('home/runtime/web-live')
        os.symlink('versions/0.1.99/client', link)  # web files live beside the build gone back from (#3042)
        self.back('w2')
        self.assertFalse(os.path.lexists(link))
        self.assertEqual(self.db(), self.migrated)  # loses nothing
        self.assertEqual(self.kept(), set())
        self.assertEqual(self.live_version(), bx.BASE)
        self.assertEqual(self.updates()[-1][:4], ['update', bx.BASE, '--allow-downgrade', '--yes'])
        t3 = [s['data']['t3'] for s in self.last_run()['steps'] if s['step'] == 'update' and s['phase'] == 'started'][0]
        self.assertEqual(t3, self.m.path(f'stage/{bx.BASE}/t3'))
        self.assertTrue(self.back('w2')['nothing'])  # twice

    def test_verify_needs_the_service_enabled_again(self):
        self.m.stage_release(bx.BASE)
        self.adapter.disable()
        self.m.write('update-leaves-disabled', '')
        with self.assertRaisesRegex(RuntimeError, 'not enabled'):
            self.back('w2')

    def test_w2_with_no_base_nightly_is_refused_and_changes_nothing(self):
        before = self.m.snapshot()
        with self.assertRaisesRegex(journal.Refused, f'w2 is not possible now: t3 {bx.BASE} is not available'):
            self.back('w2')
        self.assertEqual(self.m.snapshot(), before)
        self.assertEqual(self.updates(), [])

    def test_w2_runs_the_hooks_around_the_update(self):
        self.m.hooks('pre-a', 'post-a')
        self.m.stage_release(bx.BASE)
        self.back('w2')
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])
        steps = [s['step'] for s in self.last_run()['steps'] if s['phase'] == 'done']
        self.assertEqual(steps, ['plan', 'pre-hooks', 'update', 'verify', 'post-hooks'])

    def test_a_failed_w2_still_runs_the_post_hooks(self):
        self.m.hooks('pre-a', 'post-a')
        self.m.stage_release(bx.BASE)
        self.m.write('update.code', '3')
        with self.assertRaisesRegex(RuntimeError, 'exited 3'):
            self.back('w2')
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])

    def test_a_rerun_of_a_stopped_w2_whose_t3_is_gone_is_refused_naming_it(self):
        self.m.stage_release(bx.BASE)
        self.m.write('update.code', '3')
        with self.assertRaises(RuntimeError):
            self.back('w2')
        os.unlink(self.m.path('update.code'))
        shutil.rmtree(self.m.path(f'stage/{bx.BASE}'))
        with self.assertRaisesRegex(journal.Refused, f'stopped back.s t3 {bx.BASE} is not available any more'):
            self.back('w2')
        self.assertEqual(len(self.updates()), 1)
        self.assertTrue(journal.needs_settling(self.last_run()))

    def test_w3_goes_to_the_newer_stable(self):
        self.m.stage_release(bx.STABLE)
        self.back('w3')
        self.assertEqual(self.live_version(), bx.STABLE)
        self.assertEqual(self.db(), self.migrated)


class FollowBase(BackBase):
    """A switch from OLD to the fork build with a copy to go back to, hooks, and the fork's base nightly staged."""
    OLD = fx.LIVE

    def setUp(self):
        super().setUp()
        if self.OLD != fx.LIVE:
            self.m.t3_home(self.OLD)
        self.take_copy()
        self.switch(old=self.OLD)
        self.m.hooks('pre-a', 'post-a')
        self.m.stage_release(bx.BASE)

    def status(self):
        with mock.patch.object(live, 'http_answers', return_value=(True, 'answers')):
            code, out, err = self.main('status')
        return code, out + err

    def assert_followed(self, way, version, steps=('follows', 'plan', 'update', 'verify', 'post-hooks')):
        """`way` follows the stuck W1: no stop, no second restore, the data W1 restored stays, the journal settles."""
        db, kept, calls = self.db(), self.kept(), self.calls()
        self.assertEqual(db, self.copied)
        self.assertEqual(self.back(way)['version'], version)
        self.assertEqual(self.live_version(), version)
        self.assertEqual(self.started(), list(steps))
        self.assertEqual(self.db(), db)  # W1's restore stays as it is: nothing is restored again
        self.assertEqual(self.kept(), kept)
        for call in ('stop', 'disable'):
            self.assertNotIn(call, self.calls()[len(calls):])
        self.assertEqual(self.updates()[-1][:4], ['update', version, '--allow-downgrade', '--yes'])
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertIsNone(journal.unfinished(self.m.state))  # settled: any golive run may start again
        self.assertIn('ok    journal: no golive run was left half-way', self.status()[1])
        self.assertTrue(self.back(way)['nothing'])  # and the same way again does nothing


class FollowStuckW1(FollowBase):
    """#440: a W1 that got past its update but whose build never verifies may be followed by W2 or W3 (they do not
    restore), so the owner is not left with only `settle`."""

    def test_w2_follows_a_w1_whose_verify_failed_twice_and_the_journal_settles(self):
        err = self.stuck_w1()
        self.assertIn('`t3-golive back --way w2` or `--way w3` may follow it', err)  # the failure names the way out
        self.assertFalse(self.adapter.service()['active'])
        self.assertEqual(self.m.hook_log(), ['pre-a'])  # W1 stopped T3: the jobs stay paused
        with self.assertRaises(journal.Unfinished):
            coldcopy.run_copy(config.load(), self.adapter, owner_says_go=True, say=self.said.append)
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('its last verify did not pass', out)
        self.assertIn('`t3-golive back --way w2` or `--way w3` may follow it', out)
        self.assert_followed('w2', bx.BASE)
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])  # no second pre hook; the post hooks at the end
        self.assertEqual(len([c for c in self.updates() if c[1] == fx.LIVE]), 1)  # W1's downgrade ran once

    def test_w3_follows_a_stuck_w1(self):
        self.m.stage_release(bx.STABLE)
        self.stuck_w1()
        self.assert_followed('w3', bx.STABLE)

    def test_one_failed_verify_is_not_enough_w2_and_w3_follow_once_the_rerun_fails_too(self):
        # docs/fork/go-live.md: the check after the update "fails, and fails again on the rerun". The W1 rerun only
        # verifies (no restore), so it is the safer first try: a late start or a service manager that did not
        # answer once must not send the home to another build.
        self.m.stage_release(bx.STABLE)
        err = self.stuck_w1(reruns=0)
        self.assertIn('if its verify then fails again, `t3-golive back --way w2` or `--way w3` may follow it', err)
        self.assertIsNone(back._stuck_w1(journal.read(self.m.state)[0]))
        self.assert_w2_refused('if its verify then fails again, `t3-golive back --way w2` or `--way w3` may follow')
        code, out = self.status()
        self.assertIn('its last verify did not pass', out)
        self.assertIn('if its verify then fails again, `t3-golive back --way w2` or `--way w3` may follow it', out)
        code, out, err = self.main('back')
        self.assertIn('W2 not possible: the last back (w1) stopped half-way', out)
        self.assertIn('W3 not possible: the last back (w1) stopped half-way', out)
        err = self.stuck_w1(reruns=0)  # the rerun's verify fails too
        self.assertNotIn('if its verify then fails', err)
        self.assertIn('`t3-golive back --way w2` or `--way w3` may follow it', err)
        self.assert_followed('w3', bx.STABLE)

    def test_a_verify_that_was_cut_off_is_not_a_failed_verify_and_the_newest_verify_decides(self):
        # Killed in its verify (a kill, a reboot): no verify finished, and the old build may just be coming up.
        self.killed('coldcopy._wait_started = kill')
        self.m.write('never-starts', fx.LIVE)  # and the old build does not come up after it either
        self.assertEqual(self.started()[-1], 'verify')
        self.assert_w2_refused('its last verify was cut off', 'which does not count as failed',
                               'if its verify then fails, and again on the rerun after that, `t3-golive back')
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('its last verify was cut off', out)
        self.assertNotIn('did not pass', out)
        self.assertIn('if its verify then fails, and again on the rerun after that, `t3-golive back', out)
        code, out, err = self.main('back')
        self.assertIn('W2 not possible: the last back (w1) stopped half-way', out)
        self.assertIn('its last verify was cut off', out)
        self.stuck_w1(reruns=0)  # one verify that finished and failed
        self.assert_w2_refused('if its verify then fails again')
        # Stopped in its next verify (an interrupt: the run ends "failed" in the journal, but no verify finished).
        with mock.patch.object(coldcopy, '_wait_started', side_effect=SystemExit('stopped')):
            with self.assertRaises(SystemExit):
                self.back('w1', lose_work_since=self.at)
        self.assertEqual(self.last_run()['end']['result'], 'failed')
        self.assertEqual(self.started(), ['follows', 'resume', 'verify'])
        self.assertEqual(back._w1_scan(back._chain(journal.read(self.m.state)[0]), fx.LIVE), ('updated', 'cut', 1))
        self.assert_w2_refused('its last verify was cut off', 'if its verify then fails again')
        self.assertIn('its last verify was cut off', self.status()[1])
        self.stuck_w1(reruns=0)  # the second verify that finished and failed, and the newest one
        self.assertIn('its last verify did not pass', self.status()[1])
        self.assertIsNotNone(back._stuck_w1(journal.read(self.m.state)[0]))
        with mock.patch.object(coldcopy, '_wait_started', side_effect=SystemExit('stopped')):
            with self.assertRaises(SystemExit):
                self.back('w1', lose_work_since=self.at)
        # Two failed verifies, but the newest verify was cut off: the old build may be coming up now.
        self.assertEqual(back._w1_scan(back._chain(journal.read(self.m.state)[0]), fx.LIVE), ('updated', 'cut', 2))
        self.assert_w2_refused('its last verify was cut off', 'if its verify then fails again')
        self.assertIn('its last verify was cut off', self.status()[1])
        self.stuck_w1(reruns=0)
        self.assert_followed('w2', bx.BASE)
        self.assertEqual(len([c for c in self.updates() if c[1] == fx.LIVE]), 1)  # W1's downgrade ran once

    def test_a_journal_without_the_failed_marks_reads_as_cut_off_until_two_verifies_fail_under_this_kit(self):
        # Old state: a kit from before the "verify-failed" mark journalled a failed verify like a cut-off one.
        self.stuck_w1()
        self.assertIsNotNone(back._stuck_w1(journal.read(self.m.state)[0]))
        self.without_failed_marks()
        self.assertIsNone(back._stuck_w1(journal.read(self.m.state)[0]))
        self.assert_w2_refused('its last verify was cut off')
        self.assertIn('its last verify was cut off', self.status()[1])
        self.stuck_w1(reruns=0)
        self.assert_w2_refused('if its verify then fails again')
        self.stuck_w1(reruns=0)
        self.assert_followed('w2', bx.BASE)
        self.assertEqual(len([c for c in self.updates() if c[1] == fx.LIVE]), 1)

    def test_a_w1_killed_between_its_update_and_its_verify_refuses_w2_and_says_when_it_may_follow(self):
        self.killed('back._verify = kill')
        self.assertEqual([(s['step'], s['phase']) for s in self.last_run()['steps']][-1], ('update', 'done'))
        self.assert_w2_refused('if its verify then fails, and again on the rerun after that, `t3-golive back --way '
                               'w2` or `--way w3` may follow it')
        out = self.status()[1]
        self.assertIn(f'W1 got past its update to t3 {fx.LIVE}', out)
        self.assertNotIn('cut off', out)
        self.assertNotIn('did not pass', out)

    def test_a_follower_to_a_build_older_than_the_one_the_stuck_w1_put_back_is_refused(self):
        # A path the kit's own flow never takes (the data lens on #472): after the switch, W3 to a stable; a copy
        # under it; then a newer fork build put in by hand, so no switch in the journal names it. W1 restores that
        # stable's copy. The only fork build a switch names is the first one, whose base nightly is older than
        # that stable: W2 would run `--allow-downgrade` to it under data the stable wrote.
        ran, newer, later = '0.1.11', '0.1.12-nightly.20261201.7.fork.1', '0.1.12'
        # 0.1.11 takes the serving lock: the fake launcher holds it while it runs (golive_fixture.LAUNCHER_SERVES), and
        # the copy's look at the running launcher before its stop passes (#580)
        self.m.stage_release(ran)
        self.assertEqual(self.back('w3')['version'], ran)
        self.m.stage_release(newer)  # a copy is taken before a switch to a staged, newer target
        self.m.set_report(fx.report(version=newer))
        self.m.config(targetVersion=newer, preHooks=[self.m.path('bin/pre-a')], postHooks=[self.m.path('bin/post-a')])
        self.take_copy()
        self.m.switched(newer)
        self.stuck_w1(version=ran)
        stuck = back._stuck_w1(journal.read(self.m.state)[0])
        self.assertEqual(stuck, {'version': ran, 'left': fx.TARGET})
        self.m.stage_release(bx.STABLE)  # a stable newer than the fork's base, older than the restored data's build
        snap, calls, updates = self.m.snapshot(), self.calls(), self.updates()
        with self.assertRaisesRegex(journal.Refused, f'w2 is not possible now: t3 {bx.BASE} is older than t3 {ran}, '
                                                     'the build whose data the stuck W1 put back'):
            self.back('w2')
        with self.assertRaises(journal.Refused) as cm:
            self.back('w3')
        self.assertIn(f't3 {ran}: the build the stuck W1 could not verify', str(cm.exception))
        self.assertIn(f't3 {bx.STABLE}: older than t3 {ran}, the build whose data the stuck W1 put back',
                      str(cm.exception))
        self.assertEqual((self.m.snapshot(), self.calls(), self.updates()), (snap, calls, updates))
        code, out, err = self.main('back')
        self.assertIn(f'W2 not possible: t3 {bx.BASE} is older than t3 {ran}', out)
        self.assertIn(f'W3 not possible: no upstream stable newer than {bx.BASE} is installed or staged; t3 {ran}: '
                      'the build the stuck W1 could not verify', out)
        self.m.stage_release(later)  # a stable not older than the restored data's build still follows
        self.assert_followed('w3', later)

    def test_a_fork_builds_data_counts_as_its_base_nightlys_for_the_followers_floor(self):
        # The stuck W1 went back to a fork build while the service state cannot be read: its data is no newer than
        # its base nightly, so W2 to the base of a later fork build of that same nightly is not a downgrade.
        self.assertTrue(back._older(bx.BASE, fx.TARGET))
        stuck = {'version': fx.TARGET, 'left': bx.BASE + '.fork.2'}
        with mock.patch.object(back.live, 'service_state', side_effect=back.live.NotLive('unreadable')):
            found = back.ways(config.load(), self.adapter, stuck)
        self.assertTrue(found['w2']['ok'], found['w2']['why'])
        self.assertEqual(found['w2']['version'], bx.BASE)

    def test_the_list_of_ways_names_w2_after_a_stuck_w1_and_what_was_left_half_way(self):
        self.stuck_w1()
        before = self.m.snapshot()
        code, out, err = self.main('back')
        self.assertEqual(code, 0, out + err)
        self.assertRegex(out, f'W2 possible: .*t3 {bx.BASE}.*follows the W1 stuck on its verify')
        self.assertIn(f'W1 possible: run it again: it only verifies t3 {fx.LIVE}', out)  # as `--way w1` then does
        self.assertNotIn('W1 not possible', out)
        self.assertIn('Left half-way: the last run (back', out)
        self.assertIn('`t3-golive back --way w2` or `--way w3` may follow it', out)
        self.assertEqual(self.m.snapshot(), before)

    def ways_listed(self):
        code, out, err = self.main('back')
        self.assertEqual(code, 0, out + err)
        return {line[:2].lower(): line for line in out.splitlines() if line[:3] in ('W1 ', 'W2 ', 'W3 ')}, out

    def test_the_list_of_ways_after_a_follower_that_is_itself_stuck_is_what_back_then_does(self):
        self.stuck_w1()
        self.m.write('never-starts', f'{fx.LIVE} {bx.BASE}')
        with mock.patch.object(coldcopy, 'START_WAIT', 0.2), self.assertRaisesRegex(RuntimeError, 'did not come'):
            self.back('w2')  # the follower's own verify fails: the service state names its build now
        before = self.m.snapshot()
        listed, out = self.ways_listed()
        self.assertRegex(listed['w2'], f'^W2 possible: run it again: it runs the update to t3 {bx.BASE} again')
        for way in ('w1', 'w3'):
            self.assertIn(f'{way.upper()} not possible: the last back (w2) stopped half-way: run `t3-golive back '
                          '--way w2` again', listed[way])
            with self.assertRaisesRegex(journal.Refused, r'the last back \(w2\) stopped half-way'):
                self.back(way, **({'lose_work_since': self.at} if way == 'w1' else {}))
        self.assertIn('run `t3-golive back --way w2` again', out.split('Left half-way: ')[1])
        self.assertEqual(self.m.snapshot(), before)
        shutil.rmtree(self.m.path(f'stage/{bx.BASE}'))  # its t3 gone since: the list and the rerun say the same
        shutil.rmtree(self.m.path(f'home/runtime/versions/{bx.BASE}'))
        listed, out = self.ways_listed()
        self.assertIn(f'W2 not possible: the stopped back\'s t3 {bx.BASE} is not available any more', listed['w2'])
        with self.assertRaisesRegex(journal.Refused, f'the stopped back\'s t3 {bx.BASE} is not available any more'):
            self.back('w2')
        self.m.stage_release(bx.BASE)
        os.unlink(self.m.path('never-starts'))
        self.assert_followed('w2', bx.BASE)

    def test_the_list_of_ways_after_a_w1_stopped_before_its_update_is_what_back_then_does(self):
        self.m.write('update.code', '3')
        with self.assertRaisesRegex(RuntimeError, 'exited 3'):
            self.back('w1', lose_work_since=self.at)
        os.unlink(self.m.path('update.code'))
        listed, out = self.ways_listed()
        self.assertRegex(listed['w1'], '^W1 possible: run it again: it finishes the W1 left half-way: it restores '
                                       f'{re.escape(self.copy)} .*--lose-work-since {re.escape(self.at)}')
        self.assertIn('W2 not possible: the last back (w1) stopped half-way: run `t3-golive back --way w1` again',
                      listed['w2'])
        self.assertNotIn('may follow', out)
        self.assert_w2_refused()
        os.rename(self.copy, self.copy + '.away')  # the copy its plan names is gone: the list and the rerun agree
        listed, out = self.ways_listed()
        self.assertIn('W1 not possible: ', listed['w1'])
        with self.assertRaisesRegex(journal.Refused, 'nothing was changed'):
            self.back('w1', lose_work_since=self.at)
        os.rename(self.copy + '.away', self.copy)
        self.back('w1', lose_work_since=self.at)
        self.assertEqual((self.db(), self.live_version()), (self.copied, fx.LIVE))

    def assert_w2_refused(self, *words):
        snap, calls, updates, runs = self.m.snapshot(), self.calls(), self.updates(), journal.read(self.m.state)[0]
        for way in ('w2', 'w3'):
            with self.assertRaises(journal.Refused) as cm:
                self.back(way)
            for w in ('the last back (w1) stopped half-way: run `t3-golive back --way w1` again', *words):
                self.assertIn(w, str(cm.exception))
        self.assertEqual((self.m.snapshot(), self.calls(), self.updates()), (snap, calls, updates))
        self.assertTrue(journal.needs_settling(self.last_run()))  # a refused follow-up does not hide the W1
        return str(cm.exception)

    def test_a_w1_stopped_before_its_update_still_refuses_w2_and_w3(self):
        self.m.stage_release(bx.STABLE)
        self.m.write('update.code', '3')  # W1 stopped T3 and restored; its downgrade failed
        with self.assertRaisesRegex(RuntimeError, 'exited 3'):
            self.back('w1', lose_work_since=self.at)
        os.unlink(self.m.path('update.code'))
        said = self.assert_w2_refused()
        self.assertNotIn('may follow', said)  # the home may be half-restored: only W1 finishes it
        self.assertNotIn('may follow', self.status()[1])
        self.back('w1', lose_work_since=self.at)  # and the same W1 again still finishes it
        self.assertEqual((self.db(), self.live_version()), (self.copied, fx.LIVE))

    def test_a_stuck_w1_that_was_then_begun_over_and_stopped_before_its_update_refuses_w2_again(self):
        self.stuck_w1()
        self.m.write('update.code', '3')  # the service state names another build by now: the rerun is a whole W1
        with mock.patch.object(back, '_names', return_value=False), self.assertRaisesRegex(RuntimeError, 'exited 3'):
            self.back('w1', lose_work_since=self.at)
        os.unlink(self.m.path('update.code'))
        self.assertNotIn('may follow', self.assert_w2_refused())  # stopped again, before its update
        self.assertNotIn('may follow', self.status()[1])

    def test_only_a_w1_counts_as_stuck_never_a_w2_behind_it(self):
        # A journal no kit of today writes (a W2 to the stuck W1's own build is refused): the W2 behind the stuck
        # W1 is what was left half-way, so W1 is refused and nothing is restored a second time.
        self.stuck_w1()
        with self.assertRaisesRegex(RuntimeError, 'stopped'):
            with journal.run(self.m.state, 'back', may_follow=back.FOLLOWS) as r:
                with r.step('plan', way='w2', version=fx.LIVE, t3=None, copy=None):
                    pass
                raise RuntimeError('stopped')
        self.assertIsNone(back._stuck_w1(journal.read(self.m.state)[0]))
        db, kept, calls = self.db(), self.kept(), self.calls()
        with self.assertRaisesRegex(journal.Refused, r'the last back \(w2\) stopped half-way'):
            self.back('w1', lose_work_since=self.at)
        self.assertEqual((self.db(), self.kept(), self.calls()), (db, kept, calls))

    def test_a_w1_killed_mid_restore_still_refuses_w2(self):
        real = coldcopy.restore

        def killed(*a, **kw):
            raise SystemExit('killed')
        with mock.patch.object(coldcopy, 'restore', killed), self.assertRaises(SystemExit):
            self.back('w1', lose_work_since=self.at)
        self.assertNotIn('may follow', self.assert_w2_refused())
        self.assertEqual(real, coldcopy.restore)

    def test_a_w1_past_its_update_with_no_failed_verify_refuses_w2_and_says_when_it_may_follow(self):
        self.m.write('hooks.log.post-a.code', '1')  # W1 verified; only a post hook failed: T3 runs the old build
        with self.assertRaisesRegex(RuntimeError, 'a post hook failed'):
            self.back('w1', lose_work_since=self.at)
        self.assertNotIn('may follow', self.status()[1])  # nothing is stuck: status names only the W1 rerun
        self.assert_w2_refused('if its verify then fails', '`t3-golive back --way w2` or `--way w3` may follow it')
        self.assertEqual(self.live_version(), fx.LIVE)
        self.assertTrue(self.adapter.service()['active'])

    def test_a_verified_w1_whose_build_later_stops_coming_up_may_be_followed(self):
        self.m.write('hooks.log.post-a.code', '1')
        with self.assertRaisesRegex(RuntimeError, 'a post hook failed'):
            self.back('w1', lose_work_since=self.at)
        os.unlink(self.m.path('hooks.log.post-a.code'))
        self.adapter.stop()  # the old build went down after its verify and does not come up again
        self.stuck_w1(reruns=0)
        self.assertEqual(self.started(), ['follows', 'resume', 'verify', 'verify-failed'])
        self.assert_w2_refused('if its verify then fails again')  # the good verify before it does not count
        self.stuck_w1(reruns=0)
        self.assertIn('its last verify did not pass', self.status()[1])
        self.assert_followed('w2', bx.BASE)

    def test_a_w2_stopped_half_way_after_following_is_finished_by_its_rerun_and_w1_is_not_run_again(self):
        self.m.stage_release(bx.BASE)
        self.stuck_w1()
        self.m.write('update.code', '3')
        code, out, err = self.main('back', '--way', 'w2', '--here')
        self.assertEqual(code, 1)
        self.assertIn('exited 3', err)
        self.assertIn('no post hook ran: background jobs stay paused', err)  # that W1 stopped T3: none until ok
        self.assertEqual(self.m.hook_log(), ['pre-a'])
        os.unlink(self.m.path('update.code'))
        self.assertIn('run `t3-golive back --way w2` again', self.status()[1])
        db, kept, calls, updates = self.db(), self.kept(), self.calls(), self.updates()
        with self.assertRaisesRegex(journal.Refused, r'the last back \(w2\) stopped half-way'):
            self.back('w1', lose_work_since=self.at)  # W1 never twice: no second restore behind a follower
        with self.assertRaisesRegex(journal.Refused, r'the last back \(w2\) stopped half-way'):
            self.back('w3')
        self.assertEqual((self.db(), self.kept(), self.calls(), self.updates()), (db, kept, calls, updates))
        self.assert_followed('w2', bx.BASE, steps=('follows', 'plan', 'update', 'verify', 'post-hooks'))
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])

    def test_a_w2_whose_own_verify_fails_after_following_runs_no_post_hook_and_its_rerun_finishes(self):
        self.stuck_w1()
        self.m.write('never-starts', f'{fx.LIVE} {bx.BASE}')
        with mock.patch.object(coldcopy, 'START_WAIT', 0.2), self.assertRaisesRegex(RuntimeError, 'did not come'):
            self.back('w2')
        self.assertEqual(self.m.hook_log(), ['pre-a'])
        self.assertEqual(self.started(), ['follows', 'plan', 'update', 'verify', 'verify-failed'])
        os.unlink(self.m.path('never-starts'))
        self.assert_followed('w2', bx.BASE)
        self.assertEqual(self.m.hook_log(), ['pre-a', 'post-a'])

    def test_a_follower_refused_before_its_plan_leaves_the_stuck_w1_to_follow(self):
        shutil.rmtree(self.m.path(f'stage/{bx.BASE}'))
        self.stuck_w1()
        with self.assertRaisesRegex(journal.Refused, f'w2 is not possible now: t3 {bx.BASE} is not available'):
            self.back('w2')
        self.assertEqual(self.started(), ['follows'])
        self.assertTrue(journal.needs_settling(self.last_run()))
        self.m.stage_release(bx.BASE)
        self.assert_followed('w2', bx.BASE)

    def test_a_journal_from_before_the_resume_step_is_followed_once_this_kits_reruns_fail_too(self):
        # The kit before #397's last round redid a whole W1 on every rerun (no `resume` step, no "verify-failed"
        # mark): two whole W1s, each past its update with a verify that began and did not pass. They read as cut
        # off (the safe side); this kit's reruns only verify, and after two that fail W2 follows the newest W1.
        # Nothing is restored a third time.
        self.m.write('never-starts', fx.LIVE)
        with mock.patch.object(coldcopy, 'START_WAIT', 0.2), mock.patch.object(back, '_names', return_value=False):
            for n in range(2):
                with self.assertRaisesRegex(RuntimeError, 'did not come back'):
                    self.back('w1', lose_work_since=self.at)
        self.without_failed_marks()
        steps = [s['step'] for r in journal.read(self.m.state)[0] for s in r['steps']]
        self.assertEqual((steps.count('restore'), steps.count('resume')), (4, 0))  # started and done, twice
        self.assert_w2_refused('its last verify was cut off')
        self.stuck_w1()
        steps = [s['step'] for r in journal.read(self.m.state)[0] for s in r['steps']]
        self.assertEqual((steps.count('restore'), steps.count('resume')), (4, 4))
        self.assert_followed('w2', bx.BASE)

    def test_no_switch_in_the_journal_naming_the_fork_build_refuses_the_follower_and_says_why(self):
        path = os.path.join(self.m.state, 'journal.jsonl')
        with journal.run(self.m.state, 'rehearse', scratch=True) as r:  # a rehearsal of a build is not a switch
            with r.step('result', version=fx.TARGET):
                pass
        self.stuck_w1()
        runs = journal.read(self.m.state)[0]
        with open(path, 'rb') as f:
            rows = [json.loads(line) for line in f]
        keep = {r['id'] for r in runs if r['command'] != 'switch'}  # as if the fork build was installed by hand
        rewrite(path, [row for row in rows if row['run'] in keep])
        with self.assertRaisesRegex(journal.Refused, 'w2 is not possible now: .*no switch in the journal names the '
                                                     'fork build'):
            self.back('w2')
        self.assertEqual(len(self.updates()), 1)


class FollowStuckW1ToTheForksOwnBase(FollowBase):
    """The build before the switch was the very nightly the fork is cut from: W2 would run the stuck build again."""
    OLD = bx.BASE

    def test_w2_to_the_very_build_the_w1_could_not_verify_is_refused_and_w3_still_follows(self):
        self.m.stage_release(bx.STABLE)
        self.stuck_w1(version=bx.BASE)
        updates = self.updates()
        with self.assertRaisesRegex(journal.Refused, f'w2 is not possible now: t3 {bx.BASE} is the build the stuck '
                                                     'W1 could not verify'):
            self.back('w2')
        self.assertEqual(self.updates(), updates)
        self.assert_followed('w3', bx.STABLE)


class W1Scan(unittest.TestCase):
    """back._w1_scan on journal steps written out by hand (states no run of today's kit leaves)."""

    def step(self, name, phase='started', **data):
        return {'step': name, 'phase': phase, 'data': data}

    def scan(self, *steps):
        return back._w1_scan([{'steps': list(steps)}], '1')

    def test_a_stop_after_a_failed_verify_starts_over_nothing_is_stuck_any_more(self):
        step = self.step
        failed = [step('verify-failed', version='1'), step('verify-failed', 'done')]
        steps = [step('plan', way='w1', version='1'), step('stop-service'), step('update', version='1'),
                 step('update', 'done'), step('verify')] + failed + [step('verify')] + failed
        self.assertEqual(self.scan(*steps), ('updated', 'failed', 2))
        self.assertEqual(self.scan(*steps, step('stop-service')), ('stopped', None, 0))
        self.assertEqual(self.scan(*steps, step('verify'), step('verify', 'done', version='1')),
                         ('verified', None, 0))  # a good verify: the failed ones before it do not count any more
        self.assertEqual(self.scan(*steps, step('verify'), step('verify', 'done', version='2')),
                         ('updated', 'cut', 2))  # another build's verify does not verify this W1
        self.assertEqual(self.scan(*steps[:2], step('verify'), *failed), ('stopped', None, 0))

    def test_a_version_that_cannot_be_compared_counts_as_older_the_refusing_side(self):
        self.assertTrue(back._older('0.1.9', '0.1.10'))
        self.assertFalse(back._older('0.1.10', '0.1.10'))
        self.assertFalse(back._older('0.1.11', '0.1.10'))
        self.assertTrue(back._older('not.a.version', '0.1.10'))

    def test_only_a_verify_that_finished_and_failed_counts_and_the_newest_verify_decides(self):
        step = self.step
        past = [step('plan', way='w1', version='1'), step('stop-service'), step('update', version='1'),
                step('update', 'done')]
        failed = step('verify-failed', version='1')
        self.assertEqual(self.scan(*past), ('updated', None, 0))
        self.assertEqual(self.scan(*past, step('verify')), ('updated', 'cut', 0))  # began; no end either way
        self.assertEqual(self.scan(*past, step('verify'), failed), ('updated', 'failed', 1))
        self.assertEqual(self.scan(*past, step('verify'), failed, step('verify-failed', 'done')),
                         ('updated', 'failed', 1))  # the mark is two lines: it counts once
        self.assertEqual(self.scan(*past, step('verify'), failed, step('verify')), ('updated', 'cut', 1))
        self.assertEqual(self.scan(*past, step('verify'), failed, step('verify'), failed), ('updated', 'failed', 2))
        self.assertEqual(self.scan(*past, failed), ('updated', None, 0))  # a mark with no verify begun before it
        self.assertEqual(self.scan(*past, step('verify'), failed, failed), ('updated', 'failed', 1))
        self.assertEqual(self.scan(*past, step('verify'), step('verify-failed', version='2')),
                         ('updated', 'cut', 0))  # another build's failed verify


def rewrite(path, rows):
    """Write journal rows again with their hash chain (journal.py's format)."""
    out, prev = [], ''
    for row in rows:
        raw = json.dumps({**row, 'prev': prev}, sort_keys=True).encode()
        out.append(raw + b'\n')
        prev = hashlib.sha256(raw).hexdigest()
    with open(path, 'wb') as f:
        f.write(b''.join(out))


class Status(BackBase):
    def setUp(self):
        super().setUp()
        self.take_copy()
        self.switch()

    def live_report(self, counts=None, **over):
        """The live fork build's report: every migration applied."""
        database = {'pendingMigrations': [], **({'counts': counts} if counts else {})}
        self.m.set_report(fx.report(version=fx.TARGET, database=database, **over))

    def status(self):
        code, out, err = self.main('status')
        return code, out + err

    def test_up_names_version_features_providers_and_copies_and_writes_nothing(self):
        self.live_report(fork={'featuresOn': ['agentSlots'], 'featuresWhere': {'agentSlots': ['server']}}, settings={
            'providerInstances': [{'id': 'codex', 'driver': 'codex', 'enabled': True}]})
        before = self.m.snapshot()
        code, out = self.status()
        self.assertEqual(code, 0, out)
        self.assertIn(f'T3 is up: t3 {fx.TARGET}', out)
        self.assertNotIn('FAIL', out)
        self.assertIn('fork features on: agentSlots (server)', out)
        self.assertIn('codex (codex, on)', out)
        self.assertIn(self.copy, out)
        self.assertEqual(self.m.snapshot(), before)

    def test_a_build_that_knows_update_command_fails_until_it_names_the_kit(self):
        # #1656: the button of a build with updateCommand installs past the kit until updateCommand is the kit's
        self.live_report(fork={'settings': {'automaticUpdates': False, 'updateCommandSet': False}})
        code, out = self.status()
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  updates through the kit: updateCommand is not set: the Update button installs past', out)
        self.m.write('home/userdata/settings.json', json.dumps({'updateCommand': check.UPDATE_COMMAND}))
        code, out = self.status()
        self.assertEqual(code, 0, out)
        self.assertIn(f'ok    updates through the kit: updateCommand runs {check.UPDATE_COMMAND}', out)

    def test_down_is_a_clear_answer_and_no_report_runs(self):
        self.adapter.stop()
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('T3 is DOWN', out)
        self.assertEqual([c for c in self.m.calls('back-t3-calls.jsonl') if c[0] == '__fork-report'], [])

    def test_mid_restart_is_a_clear_answer_never_ok(self):
        self.m.service(**{**json.load(open(self.m.path('service.json'))), 'ActiveState': 'activating'})
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('T3 is restarting', out)
        self.m.service(**{**json.load(open(self.m.path('service.json'))), 'ActiveState': 'active'})
        self.m.write('home/runtime/.restart-pending', '')
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('T3 is restarting', out)

    def test_a_golive_run_holding_the_lock_reads_as_restarting(self):
        with journal.lock(self.m.state, 'back', exclusive=True):
            code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('T3 is restarting', out)

    def test_no_http_answer_fails(self):
        self.m.runtime_file(pid=self.m.server.pid, serverVersion=fx.TARGET, port=bx.closed_port())
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  http', out)

    def test_counts_below_the_pre_switch_lists_fail(self):
        self.live_report({'projects': 3, 'projectsArchived': 0, 'threads': 39, 'threadsArchived': 2})
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  counts: threads: 39 now, 40 before', out)

    def test_pending_migrations_fail(self):
        self.m.set_report(fx.report(version=fx.TARGET))  # the fixture's report has 82 and 83 pending
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  migrations: 0 applied; pending: [82, 83]', out)

    def test_another_version_than_the_last_verified_fails(self):
        self.m.install('0.1.11')
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': '0.1.11'}))
        self.m.spawn_server('0.1.11')
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn(f'FAIL  live server: t3 0.1.11, pid {self.m.server.pid}, port {self.m.port}; '
                      f'expected t3 {fx.TARGET}', out)
        self.assertIn(f'FAIL  service state: names t3 0.1.11, expected t3 {fx.TARGET}', out)

    def test_a_settled_switch_that_went_forward_is_recorded_by_the_next_settle_and_status_expects_it(self):
        # An older kit's settle: a switch to a newer build failed its verify, T3 was put right by hand on that
        # build, and the settle line records no verified build. status expected the older build; the next settle
        # checks the newer one runs cleanly and records it.
        newer = fx.TARGET.replace('fork.1', 'fork.2')
        with self.assertRaises(RuntimeError):
            with journal.run(self.m.state, 'switch') as r:
                with r.step('update', version=newer):
                    pass
                raise RuntimeError('verify failed: a stray server held the home')
        journal.settle(self.m.state, 'fixed by hand')  # no forward: as the older kit wrote it
        with journal.run(self.m.state, 'switch'):  # a later run that updated nothing (refused, nothing to do)
            pass
        self.m.install(newer)
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': newer}))
        self.m.spawn_server(newer)
        self.m.set_report(fx.report(version=newer, database={'pendingMigrations': []}))
        code, out = self.status()
        self.assertIn(f'expected t3 {fx.TARGET}', out)
        code, out, err = self.main('settle', '--reason', 'went forward by hand')
        self.assertEqual(code, 0, out + err)
        self.assertIn(f'went forward: t3 {newer} runs', out)
        code, out = self.status()
        self.assertNotIn('expected t3', out)
        code, out, err = self.main('settle', '--reason', 'again')
        self.assertIn('nothing to settle', out)  # recorded once

    def test_a_launcher_pointing_at_another_build_fails(self):
        link = self.m.path('bin-user/t3')
        os.makedirs(os.path.dirname(link))
        os.symlink(self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'), link)
        self.m.write('home/runtime/launchers', f'\n{link}\n')
        code, out = self.status()
        self.assertIn(f'FAIL  t3 link: {link} -> t3 {fx.LIVE}', out)
        os.remove(link)  # upstream's script launcher, as its install and `t3 update` write it, stale the same way
        launchers.write_script(link, self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))
        code, out = self.status()
        self.assertIn(f'FAIL  t3 link: {link} -> t3 {fx.LIVE} (script)', out)

    def test_a_half_removed_copy_is_never_a_way_back_and_status_names_it(self):
        """#1628: a prune renames a copy to .removing-<name> before it removes it; stopped half-way, the folder may
        still hold a whole (and newer) manifest, but no way back takes it."""
        half = os.path.join(self.m.backups, f'{coldcopy.REMOVING}t3-copy-20990101T000000Z-{fx.LIVE}')
        shutil.copytree(self.copy, half)
        with open(os.path.join(half, coldcopy.MANIFEST)) as f:
            m = json.load(f)
        with open(os.path.join(half, coldcopy.MANIFEST), 'w') as f:
            json.dump({**m, 'createdAt': '20990101T000000Z'}, f)
        cfg = config.load()
        self.assertEqual([f for f, _ in back.copies(cfg)], [self.copy])
        self.assertEqual(back.ways(cfg, self.adapter)['w1']['copy'], self.copy)
        code, out = self.status()
        self.assertIn(f'removal stopped half-way (never used; the next verified switch finishes it) {half}', out)
        self.assertIn('a verified switch keeps the newest 1 known-good copies (keepCopies)', out)

    def test_a_failed_back_is_named_by_status_never_up(self):
        self.live_report()
        self.m.stage_release(bx.BASE)
        self.m.write('update.code', '3')  # upstream fails before it touches the service: the fork build still runs
        with self.assertRaises(RuntimeError):
            self.back('w2')
        with mock.patch.object(live, 'http_answers', return_value=(True, 'answers')):
            code, out = self.status()
        self.assertEqual(code, 1, out)
        self.assertIn('FAIL  journal: the last run (back', out)
        self.assertIn('run `t3-golive back --way w2` again: it runs the update', out)
        self.assertTrue(out.startswith(f'T3 is up but not right (journal): t3 {fx.TARGET}'), out)

    def test_an_unreadable_journal_keeps_the_copy_notes(self):
        path = os.path.join(self.m.state, 'journal.jsonl')
        os.unlink(path)
        os.mkdir(path)
        code, out = self.status()
        self.assertEqual(code, 1, out)
        self.assertIn(f'note  copy {self.copy}: taken {self.at} under t3 {fx.LIVE}', out)
        self.assertIn(f'kept runtime of t3 {fx.LIVE}', out)
        self.assertNotIn('the copies cannot be listed', out)

    def test_status_writes_no_lock_file(self):
        os.unlink(os.path.join(self.m.state, 'lock'))
        self.status()
        self.assertFalse(os.path.exists(os.path.join(self.m.state, 'lock')))

    def test_status_with_no_state_folder_makes_none(self):
        shutil.rmtree(self.m.state)
        self.status()
        self.assertFalse(os.path.exists(self.m.state))

    def test_a_damaged_kept_runtime_is_up_but_w1_not_available_never_ok(self):
        self.live_report()
        with open(os.path.join(self.m.state, 'kept-runtimes', fx.LIVE, 'runtime', 't3'), 'ab') as f:
            f.write(b'x')
        before = self.m.snapshot()
        with mock.patch.object(live, 'http_answers', return_value=(True, 'answers')):
            code, out = self.status()
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith(f'T3 is up but not right (way back W1): t3 {fx.TARGET}'), out)
        self.assertIn('FAIL  way back W1: not available', out)
        self.assertEqual(self.m.snapshot(), before)

    def test_after_a_half_done_switch_the_hint_is_to_take_a_way_back(self):
        with self.assertRaises(RuntimeError):
            with journal.run(self.m.state, 'switch') as r:
                with r.step('check'):
                    pass
                raise RuntimeError('the switch failed half-way')
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  journal: the last run (switch', out)
        self.assertNotIn('run the same', out)
        self.assertIn('take a way back', out)

    def listens_on(self, host, record_host, says=None):
        """The live server listens on `host` and its record names `record_host`; returns status's http line."""
        self.m.listen(host, says)
        self.m.spawn_server(fx.TARGET)
        self.m.runtime_file(pid=self.m.server.pid, serverVersion=fx.TARGET, host=record_host)
        return next(line for line in self.status()[1].splitlines() if ' http: ' in line)

    def test_http_asks_the_recorded_address_and_compares_the_version(self):
        line = self.listens_on('127.0.0.2', '127.0.0.2', {'serverVersion': fx.TARGET})
        self.assertEqual(line, f'ok    http: http://127.0.0.2:{self.m.port} answers (HTTP 200)')
        line = self.listens_on('127.0.0.2', '127.0.0.2', {'serverVersion': fx.LIVE})
        self.assertIn(f'FAIL  http: http://127.0.0.2:{self.m.port} answers as t3 {fx.LIVE}, not t3 {fx.TARGET}', line)

    def test_http_falls_back_to_loopback_for_a_missing_or_stale_address(self):
        # 192.0.2.1 (a documentation address) is no address of this machine: it is never asked.
        for recorded in (None, '', 7, '192.0.2.1', 'no such host'):
            with self.subTest(recorded):
                line = self.listens_on('127.0.0.1', recorded)
                self.assertEqual(line, f'ok    http: http://127.0.0.1:{self.m.port} answers (HTTP 401)')

    def test_http_never_accepts_the_answer_of_another_t3(self):
        # The live server's address is gone; a T3 of the same version answers on loopback at the same port.
        self.m.listen('127.0.0.2')
        self.m.spawn_server(fx.TARGET)
        self.m.runtime_file(pid=self.m.server.pid, serverVersion=fx.TARGET, host='192.0.2.1')
        other = fx.listener('127.0.0.1', {'serverVersion': fx.TARGET}, self.m.port)
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn(f'FAIL  http: http://127.0.0.1:{self.m.port} is not the live server: pid {self.m.server.pid} '
                      'does not listen there; the host the server recorded (192.0.2.1) is not an address of this', out)

    def test_the_port_on_another_address_is_held_on_loopback_too(self):
        # #2513: the kernel picks a port free on 127.0.0.2 only; the first pick here is taken on 127.0.0.1.
        taken = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(taken.close)
        picks, pick = iter([taken.getsockname()[1]]), fx.listener
        with mock.patch.object(fx, 'listener', lambda host, says=None, port=0, **k: pick(host, says, next(picks, port), **k)):
            self.m.listen('127.0.0.2')
        self.assertNotEqual(self.m.port, taken.getsockname()[1])
        with socket.socket() as other, self.assertRaises(OSError):
            other.bind(('127.0.0.1', self.m.port))   # held there: nothing else takes it
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(('127.0.0.1', self.m.port), timeout=5).close()   # and nothing answers there

    def test_http_reaches_a_server_on_all_addresses_over_loopback(self):
        for host in ('0.0.0.0', '::') if socket.has_dualstack_ipv6() else ('0.0.0.0',):
            with self.subTest(host):
                line = self.listens_on(host, host, {'serverVersion': fx.TARGET})
                self.assertEqual(line, f'ok    http: http://127.0.0.1:{self.m.port} answers (HTTP 200)')

    def test_http_reaches_one_ipv6_address(self):
        if not socket.has_dualstack_ipv6():
            self.skipTest('no IPv6 here')
        try:
            line = self.listens_on('::1', '::1')
        except OSError as e:
            self.skipTest(f'no ::1 here: {e}')
        self.assertEqual(line, f'ok    http: http://[::1]:{self.m.port} answers (HTTP 401)')

    def test_kept_runtimes_are_listed(self):
        code, out = self.status()
        self.assertIn(f'kept runtime of t3 {fx.LIVE}', out)

    def test_a_crash_inside_status_is_a_failure_not_a_crash(self):
        with mock.patch.object(back.live, 'live_server', side_effect=ValueError('boom')):
            code, out = self.status()
        self.assertEqual(code, 1)
        self.assertIn('boom', out)



class Ready(BackBase):
    """#1047: a port that answers is not a T3 that is ready (a request between "Listening" and "T3 Code server is
    ready." can wait minutes). A wait after a start is over only when T3's own runtime record names a new server."""

    def test_a_port_that_answers_is_not_a_started_t3(self):
        old = self.m.server.pid
        self.adapter.stop()
        os.unlink(self.m.path('home/userdata/server-runtime.json'))
        self.adapter._svc(ActiveState='active', MainPID=os.getpid())   # the unit runs, its server not ready yet
        socket.create_connection(('127.0.0.1', self.m.port), timeout=5).close()  # the port is open
        with mock.patch.object(coldcopy, 'START_WAIT', 0.2), \
                self.assertRaisesRegex(RuntimeError, r'did not come back within .*server-runtime\.json is missing'):
            coldcopy._wait_started(config.load(), self.adapter, None, old)
        self.adapter.start()   # the server wrote its record: started
        self.assertNotEqual(coldcopy._wait_started(config.load(), self.adapter, None, old)['pid'], old)

if __name__ == '__main__':
    unittest.main()
