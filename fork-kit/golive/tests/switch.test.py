"""t3-golive switch, verify, the automatic way back (#397's W1) and the switch's guard, on a fake machine
(tests/golive_fixture.py, tests/back_fixture.py): the service manager is faked, the T3 home is a temp folder, the
staged target is a real binary (a copy of `sleep`, so /proc shows the server it runs), reports and W1's downgrade
go through the stub t3 (back.T3_STUB), and the forward `t3 update` is faked here (it records a download if the
target is not installed, migrates the database and prunes the other runtimes, as upstream does). A kill is a
BaseException raised right after a journal line, with the run's end line then cut off, as a SIGKILL leaves it.
Nothing here stops, starts or reads a real T3.
python3 -I -B fork-kit/golive/tests/switch.test.py"""
import contextlib
import datetime, errno, hashlib, io, json, os, shlex, shutil, signal, subprocess, sys, tarfile, tempfile, threading, time, \
    unittest, urllib.error, urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import back_fixture as bx  # noqa: E402
import golive_fixture as fx  # noqa: E402
from golive import back, barrier, check, coldcopy, config, handoff, journal, keptruntime, launchers, live, pause, rehearse, \
    space, stage, strays, switch, webfiles  # noqa: E402

HOOK = '''#!{python} -I
import json, sys
with open({log!r}, 'a') as f:
    f.write(json.dumps([{name!r}]) + '\\n')
sys.exit(int(open({codes!r}).read()) if __import__('os').path.exists({codes!r}) else 0)
'''
PROVIDERS = [{'id': 'claude-a', 'driver': 'claudeAgent'}, {'id': 'codex', 'driver': 'codex'}]
SLEEP = shutil.which('sleep', path='/usr/bin:/bin')
REAL_T3 = switch._t3  # SwitchBase replaces it


def journal_rewrite(path, rows):
    """Write journal rows again with their hash chain (journal.py's format), as an older kit left them."""
    out, prev = [], ''
    for row in rows:
        raw = json.dumps({**row, 'prev': prev}, sort_keys=True).encode()
        out.append(raw + b'\n')
        prev = hashlib.sha256(raw).hexdigest()
    with open(path, 'wb') as f:
        f.write(b''.join(out))


def ours(pid):
    """True while pid is the test's own `sleep 297` (alive, not a zombie)."""
    try:
        with open(f'/proc/{pid}/cmdline', 'rb') as f:
            cmd = f.read()
        with open(f'/proc/{pid}/stat', encoding='utf-8') as f:
            state = f.read().rsplit(')', 1)[1].split()[0]
    except OSError:
        return False
    return cmd == b'sleep\x00297\x00' and state != 'Z'


def kill_if_ours(pid):
    if ours(pid):
        os.kill(pid, signal.SIGKILL)


class Killed(BaseException):
    """A kill: no code of the run runs after it (it is not an Exception)."""


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def counts(threads):
    return {'projects': 3, 'projectsArchived': 0, 'threads': threads, 'threadsArchived': 2}


class DiskSpace(unittest.TestCase):
    """The room for a rollout and its way back, and what a restore does without it: real copies and restores of small
    files on synthetic disks (a disk's free space is its size less what the files on it hold)."""
    reader = staticmethod(coldcopy.restore)  # what finishes a stopped restore (run once with an older kit's too)

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=fx._memory_folder())))
        self.home, self.backups, self.runtime = root / 'home', root / 'backups', root / 'home' / 'runtime'
        self.data, self.db = self.home / 'userdata', self.home / 'userdata' / live.DATABASE
        self.cfg = SimpleNamespace(home=str(self.home), backup_dir=str(self.backups), state_dir=str(root / 'state'),
                                   stage_dir=str(root / 'stage'), target_version=fx.TARGET)
        for folder in (self.data, self.backups, root / 'state', root / 'stage' / fx.TARGET,
                       self.home / 'runtime' / 'versions' / fx.LIVE):
            folder.mkdir(parents=True)
        (root / 'stage' / fx.TARGET / 't3').write_bytes(b't' * 300)
        (self.home / 'runtime' / 'versions' / fx.LIVE / 't3').write_bytes(b'o' * 700)
        self.db.write_bytes(b'A' * 20000)
        (self.data / 'settings.json').write_bytes(b'a' * 100)
        self.run = mock.Mock(id='test')
        self.floor, self.room, self.split, self.reflink = 5000, None, False, False
        for name, value in (('floor_bytes', lambda *_: (self.floor, 'floor')), ('_free_bytes', self.free),
                            ('_device', self.disk),
                            ('supports_reflink', lambda *_: self.reflink), ('_syncfs', mock.Mock()),
                            ('_try_clonefile', lambda *_: False), ('_try_reflink_fd', lambda *_: False)):
            self.enterContext(mock.patch.object(coldcopy, name, value))
        self.enterContext(mock.patch.object(keptruntime, 'plan_keep', return_value=700))

    def disk(self, path):
        """The synthetic disk of a path: 'home', or that of a folder named in self.split."""
        return next((d for d in self.split or () if Path(path).is_relative_to(getattr(self, d))), 'home')

    def free(self, path):
        if callable(self.room):
            return self.room(path)
        # the ownership lock's files and the record are in no sum (the margin covers them)
        return self.room - sum(p.lstat().st_size for p in self.data.iterdir()
                               if not p.name.startswith(coldcopy.OWNER_LOCK) and coldcopy.RESTORE_MARK not in p.name)

    def source(self):
        folder = self.backups / 't3-copy-source'
        files, _, _ = coldcopy.copy_userdata(self.run, str(self.home), str(folder), None)
        coldcopy.write_manifest(self.run, str(folder), {
            'manifestVersion': coldcopy.MANIFEST_VERSION, 'complete': True, 'files': files, 'home': str(self.home),
            'liveVersion': fx.LIVE})
        return str(folder)

    def restore(self, source, restore=None):
        return (restore or coldcopy.restore)(self.run, source, str(self.home), from_home=str(self.home),
                                             version=fx.LIVE, floor_bytes=self.floor)

    def fits_exactly(self, need, check):
        """check() passes with exactly need[disk] free on each disk, and refuses with one byte less on any."""
        def room(path, short=None):
            return need[self.disk(path)] - (self.disk(path) == short)
        self.room = room
        check()
        for disk in need:
            self.room = lambda path, disk=disk: room(path, disk)
            with self.assertRaises(journal.Refused):
                check()

    def test_the_switch_and_the_rollout_keep_the_way_back_possible_to_the_byte(self):
        (self.data / f'{live.DATABASE}-wal').write_bytes(b'w' * 400)
        (self.data / f'{live.DATABASE}-shm').write_bytes(b's' * 50)  # a restore keeps it, a copy never takes it
        copy, writes = 20500, 20400  # an unmeasured migration: the full database
        back = copy + (copy + 50 + writes) + space.ROLLBACK_MARGIN
        over = coldcopy.reflink_overhead(copy)
        grow = min(space.START, writes)
        # nocow: a tiny clone works, but new files in the home and beside the copies get different CoW flags (btrfs)
        both, runtime = ('backups',), ('runtime',)
        for split, reflink, floor, nocow in (((), False, 5000, False), (both, False, 5000, False),
                                             ((), True, 5000, False), ((), True, 1 << 40, False),
                                             (runtime, False, 0, False), (runtime, True, 0, False),
                                             ((), False, 5000, True)):
            with self.subTest(split=split, reflink=reflink, floor=floor, nocow=nocow):
                self.split, self.reflink, self.floor = split, reflink or nocow, floor
                if nocow:
                    self.enterContext(mock.patch.object(coldcopy, '_device', lambda _: ('btrfs', 1)))
                    self.enterContext(mock.patch.object(
                        coldcopy, '_nocow', lambda fd: os.path.samestat(os.fstat(fd), self.data.stat())))
                # the kept runtime, the target, the migration; then the restore and the old runtime the update pruned
                work, old = 700 + 300 + writes, 700
                if split == runtime:  # both on that disk, with the margin there too
                    work, old = work - 300, 0
                # where a write in place takes new blocks (any btrfs), the final pass can write the whole copy again
                left = (max(floor + 2 * coldcopy.reflink_overhead(back), back + old + copy) if reflink
                        else floor + back + old + copy * nocow)
                cost = over if reflink else copy
                need = {'home': work + left + (0 if split == both else cost)}
                if split == both:
                    need['backups'] = floor + cost
                if split == runtime:
                    need['runtime'] = floor + 300 + 700 + space.ROLLBACK_MARGIN
                    self.room = lambda path: 1 << 50 if self.disk(path) == 'home' else 0
                    with self.assertRaisesRegex(journal.Refused, r'old runtime 1024 MB with margin 1024 MB, floor'):
                        switch._disk(self.cfg, copy, 700, 300, runtime_bytes=700)
                self.fits_exactly(need, lambda: switch._disk(self.cfg, copy, 700, 300, runtime_bytes=700))
                self.fits_exactly(need, lambda: switch._rollout_space_check(
                    self.cfg, fx.LIVE, False, has_migrations=True))
                if split == runtime:  # once it began, its way back asks for the same less one step of the margin
                    # (the migration grew the database by all it may write)
                    self.db.write_bytes(b'M' * (20000 + writes))
                    step = space.ROLLBACK_MARGIN - space.RUNNING_MARGIN
                    self.fits_exactly({'home': back - step, 'runtime': 700 + space.RUNNING_MARGIN},
                                      lambda: self.way_back(copy))
                    self.db.write_bytes(b'A' * 20000)
                if split == both:  # the rehearsal and its restore, all on the backup disk
                    need['backups'] = floor + 2 * copy + grow + copy + copy + grow + space.ROLLBACK_MARGIN
                    self.fits_exactly(need, lambda: switch._rollout_space_check(
                        self.cfg, fx.LIVE, True, has_migrations=True))

    def way_back(self, copy):
        if why := space.way_back(self.cfg, 'copy', copy, 700):
            raise journal.Refused(why)

    def test_a_switch_or_rollout_without_room_for_the_way_back_names_what_restores_left(self):
        kept = [self.data / f'{live.DATABASE}{coldcopy.ASIDE}2025010{n}T000000Z' for n in (1, 2)]
        temp, mark = self.data / f'.{live.DATABASE}{coldcopy.RESTORE_TEMP}20250101T000000Z', \
            self.data / coldcopy.RESTORE_MARK
        for p in (*kept, temp):
            p.write_bytes(b'K' * 2 * coldcopy.MB)
        looks = {
            'switch': lambda: switch._disk(self.cfg, 20100, 700, 300, runtime_bytes=700),
            'last look': lambda: self.fail_with(switch._room_gone(self.cfg, {'room': lambda *_, **kw: switch._disk(
                self.cfg, 20100, 0, 300, runtime_bytes=700, **kw)})),
            'rollout': lambda: switch._rollout_space_check(self.cfg, fx.LIVE, False, has_migrations=True)}
        for name, look in looks.items():
            for record, full in ((None, 'home'), ('whole', 'home'), ('{', 'home'), (None, 'runtime')):
                with self.subTest(name, record=record, full=full):
                    self.split = ('runtime',)
                    self.room = lambda path, full=full: 0 if self.disk(path) == full else 1 << 50
                    mark.unlink(missing_ok=True)
                    if record:
                        mark.write_text(record if record == '{' else json.dumps(
                            {'oldHome': [kept[0].name], 'copy': str(self.backups / 'x')}))
                    with self.assertRaises(journal.Refused) as e:
                        look()
                    said, free = str(e.exception), kept[1:] if record == 'whole' else kept
                    self.assertNotIn('T3 is stopped', said)  # a planner asks for no less then
                    if full == 'runtime':
                        self.assertNotIn(str(self.data), said)
                    elif record == '{':
                        self.assertIn(str(mark), said)
                        self.assertNotIn('mv -n', said)
                    else:
                        self.assertIn(f'mv -n -- {shlex.join(map(str, [*free, temp]))} <', said)
                        for p in (*kept, temp):
                            self.assertIn(f'{p} (2.0 MB)', said)
                        self.assertEqual('must stay until it is done: 2.0 MB: ' + str(kept[0]) in said, bool(record))

    def fail_with(self, why):
        raise journal.Refused(why)

    def test_a_rollout_on_an_existing_copy_asks_for_what_its_restore_will_write(self):
        source = self.source()
        self.room = lambda _: 2 * space.ROLLBACK_MARGIN  # enough for clones, not for a rehearsal's plain restore too
        for flag, fits in ((False, True), (True, False)):  # that copy's files have another no-copy-on-write flag
            with self.subTest(flag=flag), mock.patch.object(
                    coldcopy, 'supports_reflink', lambda src, _dst, flag=flag: not (flag and source in str(src))), \
                    contextlib.nullcontext() if fits else self.assertRaisesRegex(journal.Refused, 'its restore|way back'):
                self.floor = space.ROLLBACK_MARGIN
                switch._rollout_space_check(self.cfg, fx.LIVE, True, existing_copy=source, has_migrations=True)

    def test_a_migration_counts_as_the_full_database_where_no_writes_are_counted(self):
        size = 50 * space.START
        self.assertEqual(space.start(size)[0], space.START)
        with mock.patch.object(space, 'written', return_value=None):
            self.assertEqual(space.start(size)[0], size)

    def test_a_restore_stopped_anywhere_is_finished_by_the_next_with_every_version_kept(self):
        source, events = self.source(), []
        old = self.data / f'{live.DATABASE}{coldcopy.ASIDE}20250101T000000Z'
        mark, settings = self.data / coldcopy.RESTORE_MARK, self.data / 'settings.json'

        def stopping(real, after):
            def call(*args, **kw):
                events.append(1)
                if len(events) == at and not after:
                    raise Killed
                got = real(*args, **kw)
                if len(events) == at and after:
                    raise Killed
                return got
            return call

        def versions():
            return {p.read_bytes()[:1] for p in self.data.glob(f'{live.DATABASE}{coldcopy.ASIDE}*')}
        for prior in (False, True):
            for self.reflink in (False, True):  # a probe that says yes: every clone fails after all
                for after in (False, True):
                    for writes in (False, True):  # a T3 that ran in between wrote the database
                        at, stopped = 0, True
                        while stopped:
                            at += 1
                            with self.subTest(prior=prior, probe=self.reflink, at=at, after=after, writes=writes):
                                for p in self.data.iterdir():
                                    p.unlink()
                                self.db.write_bytes(b'B' * 20000)
                                settings.write_bytes(b'b' * 100)
                                old.write_bytes(b'O' * 10)
                                if prior:
                                    mark.write_text(json.dumps({'oldHome': [old.name], 'copy': source}))
                                # one kept set more than one run needs: a stop before the record leaves it unnamed
                                self.room = 5 * 20100 + 10 + self.floor
                                events.clear()
                                with mock.patch.multiple(
                                        coldcopy, _copy_file=stopping(coldcopy._copy_file, after),
                                        _fsync_dir=stopping(coldcopy._fsync_dir, after)), \
                                        mock.patch.object(os, 'rename', stopping(os.rename, after)), \
                                        mock.patch.object(os, 'unlink', stopping(os.unlink, after)):
                                    try:
                                        self.restore(source)
                                        stopped = False
                                    except Killed:
                                        pass
                                want = versions()
                                if writes:
                                    self.db.write_bytes(b'C' * 20000)
                                    want.add(b'C')
                                self.restore(source, self.reader)
                                self.assertLessEqual(want | (set() if writes else {b'B'}), versions())
                                self.assertEqual((self.db.read_bytes(), settings.read_bytes()),
                                                 (b'A' * 20000, b'a' * 100))
                                self.assertFalse(mark.exists())
                                self.assertEqual(coldcopy._leftover_temps(str(self.data)), [])
                        self.assertGreater(at, 10)

    def test_a_stopped_restore_whose_temps_fill_the_disk_runs_again(self):
        source = self.source()
        for self.reflink in (False, True):
            with self.subTest(probe=self.reflink):
                self.db.write_bytes(b'B' * 20000)
                self.room = 3 * 20100 + self.floor  # the home, the copy's files, the kept ones: no byte to spare
                for p in self.data.glob(f'*{coldcopy.ASIDE}*'):
                    p.unlink()
                rename, unlink, freed = os.rename, os.unlink, []

                def stop(src, dst):
                    if coldcopy.ASIDE in os.path.basename(dst):
                        raise Killed
                    rename(src, dst)

                def remove(path):  # as btrfs: the space is free again only after a sync of the filesystem
                    freed.append(os.path.getsize(path) * (coldcopy.RESTORE_TEMP in path))
                    unlink(path)
                with mock.patch.object(os, 'unlink', remove), \
                        mock.patch.object(coldcopy, '_syncfs', lambda _: freed.clear()), \
                        mock.patch.object(coldcopy, '_free_bytes', lambda path: self.free(path) - sum(freed)):
                    with mock.patch.object(os, 'rename', stop):
                        for _ in range(2):
                            with self.assertRaises(Killed):
                                self.restore(source)
                    self.assertEqual(self.free(None), self.floor)
                    self.assertEqual(len(self.restore(source)['removedTemps']), 4)
                self.assertEqual(self.db.read_bytes(), b'A' * 20000)

    def test_a_refusal_for_room_names_what_stopped_restores_left_its_size_and_how_to_clear_it(self):
        source, aside = self.source(), f'*{coldcopy.ASIDE}*'
        for self.reflink in (False, True):
            for stops in (1, 3):
                with self.subTest(probe=self.reflink, stops=stops):
                    for p in self.data.glob(aside):
                        p.unlink()
                    self.room = 1 << 40
                    with mock.patch.object(coldcopy, '_write_mark', side_effect=Killed):
                        for n in range(stops):  # a T3 wrote in between: each kept set is the only copy of its data
                            self.db.write_bytes(b'BCD'[n:n + 1] * 2 * coldcopy.MB)
                            with self.assertRaises(Killed), mock.patch.object(coldcopy, '_stamp', lambda: f'stop{n}'):
                                self.restore(source)
                    kept = sorted(self.data.glob(aside))
                    self.assertEqual(len(kept), 2 * stops)
                    temps = coldcopy._leftover_temps(str(self.data))
                    self.assertTrue(temps)
                    with self.assertRaises(OSError) as e:  # a pre-check removes nothing, so it names them too
                        coldcopy.plan_restore(source, str(self.home), from_home=str(self.home), version=fx.LIVE,
                                              floor_bytes=1 << 41)
                    said = str(e.exception)
                    # a temp file can be the last good one of another copy: to be moved as well, never removed
                    self.assertIn(f'mv -n -- {shlex.join(map(str, [*kept, *(self.data / n for n in temps)]))} <', said)
                    # both probe answers get past the clones' overhead, and not past plain copies
                    self.room = sum(p.stat().st_size for p in self.data.iterdir()
                                                          if p.name not in temps) + self.floor + coldcopy.MB
                    with self.assertRaisesRegex(OSError, 'plain copies' if self.reflink else 'not enough free') as e:
                        self.restore(source)
                    for p in kept:
                        for refusal in (str(e.exception), said):
                            self.assertIn(f'{p} ({p.stat().st_size / coldcopy.MB:.1f} MB)', refusal)
                    said = str(e.exception)  # restore() had removed the temp files
                    self.assertIn(f'{len(kept)} file(s) earlier restores kept hold {2 * stops}.0 MB', said)
                    self.assertIn('can be the only copy of older data', said)
                    self.assertIn(f'mv -n -- {shlex.join(map(str, kept))} <', said)
                    self.assertEqual(sorted(self.data.glob(aside)), kept)  # nothing is deleted
                    self.assertEqual(coldcopy._leftover_temps(str(self.data)), [])

    def test_a_second_kept_file_that_cannot_be_written_leaves_no_aside(self):
        source, real = self.source(), coldcopy._copy_file
        self.db.write_bytes(b'B' * 20000)
        (self.data / 'settings.json').write_bytes(b'b' * 100)
        self.room = 1 << 40

        def full(src, dst, *args):
            if dst.endswith('-aside') and 'settings' in dst:
                raise OSError(errno.ENOSPC, 'full')
            return real(src, dst, *args)
        for _ in range(2):
            with mock.patch.object(coldcopy, '_copy_file', full), self.assertRaises(OSError):
                self.restore(source)
            self.assertEqual(list(self.data.glob(f'*{coldcopy.ASIDE}*')), [])
            self.assertEqual(self.db.read_bytes(), b'B' * 20000)
        self.assertEqual(len(self.restore(source)['movedAside']), 2)

    def test_a_clone_that_fails_is_never_a_plain_copy_without_room(self):
        source, self.reflink = self.source(), True
        self.db.write_bytes(b'B' * 20000)
        before = {p.name: p.read_bytes() for p in self.data.iterdir()}
        need = 2 * coldcopy.reflink_overhead(20100) + self.floor
        self.room = lambda _: need - 1  # clones that work, one byte short: only the check under the lock can refuse
        with mock.patch.object(coldcopy, '_try_reflink_fd',
                               lambda src, dst: os.write(dst, os.pread(src, 1 << 20, 0))), \
                self.assertRaisesRegex(OSError, 'not enough free disk'):
            self.restore(source)
        self.assertEqual({p.name: p.read_bytes() for p in self.data.iterdir()
                          if not p.name.startswith(coldcopy.OWNER_LOCK)}, before)
        self.room = 3 * 20100 + self.floor - 1  # room for the clones, one byte short of plain copies
        with self.assertRaisesRegex(OSError, 'as plain copies.*the home is unchanged'):
            self.restore(source)
        self.assertEqual({p.name: p.read_bytes() for p in self.data.iterdir()
                          if not p.name.startswith(coldcopy.OWNER_LOCK)}, before)
        self.room += 1
        self.restore(source)
        self.assertEqual(self.db.read_bytes(), b'A' * 20000)


class SwitchBase(unittest.TestCase):
    mode = 'ok'  # what the fork build does after `update`: ok, never (its server never gets ready), down (not started)

    def setUp(self):
        self.m = bx.Machine()
        self.addCleanup(self.m.close)
        self.m.standard()
        with open(SLEEP, 'rb') as f:
            self.m.stage_release(fx.TARGET, files={'t3': f.read(), 'lib/runtime.txt': 'runtime data'})
        self.before = fx.report(version=fx.TARGET, settings={'providerInstances': PROVIDERS})
        self.after = fx.report(version=fx.TARGET, settings={'providerInstances': PROVIDERS},
                               database={'pendingMigrations': [], 'counts': counts(41)})
        self.m.set_report(self.before)
        for name in ('quiet', 'pre', 'post'):
            self.m.write(f'bin/{name}', HOOK.format(python=sys.executable, log=self.m.path('fake-adapter-calls.jsonl'),
                                                     name=name, codes=self.m.path(f'{name}.code')), mode=0o755)
        self.configure()
        env = mock.patch.dict(os.environ, {'HOME': self.m.root})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('T3CODE_INSTALL_BIN_DIR', None)
        os.makedirs(self.m.path('.local/bin'))
        self.link = self.m.path('.local/bin/t3')
        os.symlink(self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'), self.link)
        self.adapter = bx.Adapter(self.m.root, self.m)
        stub, real_report = self.m.path('bin/t3-stub'), live.fork_report
        for target, values in ((coldcopy, dict(QUIET_GAP=0, POLL=0.01, STOP_WAIT=3, START_WAIT=5, GUARD_WAIT=0.3)),
                               (switch, dict(MIN_LIMIT=1, _t3=self.fake_t3)),
                               (back, dict(T3_STUB=stub)),
                               (live, dict(fork_report=lambda binary, home: real_report(stub, home)))):
            patcher = mock.patch.multiple(target, **values)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.preflight, self.t3_calls, self.said, self.downloads, self.tamper = 'ready', [], [], [], False
        boot = mock.patch.object(switch, 'BOOT_ID', self.m.write('boot_id', 'boot-one\n'), create=True)
        boot.start()
        self.addCleanup(boot.stop)
        self.db_before = sha(self.m.path('home/userdata/statev2.sqlite'))
        self.old_t3 = sha(self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))

    def configure(self, **over):
        self.m.config(**{'quietCommand': self.m.path('bin/quiet'), 'preHooks': [self.m.path('bin/pre')],
                         'postHooks': [self.m.path('bin/post')], **over})

    def rehearsed(self, result='ok', **over):
        """A rehearsal's journal record, as rehearse writes it and switch.passed_rehearsal reads it."""
        target_sha = over['targetSha256'] if 'targetSha256' in over else live.staged_build(self.m.stage, fx.TARGET)[1]
        data = {'fromVersion': fx.LIVE, 'targetVersion': fx.TARGET, 'targetSha256': target_sha, 'migrations': [82, 83],
                'migrateSeconds': 0.0, 'readySeconds': 0, **over}
        data = {k: v for k, v in data.items() if v is not None}
        try:
            with journal.run(self.m.state, 'rehearse', scratch=True) as r:
                with r.step('result') as facts:
                    facts.update(data)
                if result != 'ok':
                    raise journal.Refused('the rehearsal failed')
        except journal.Refused:
            pass

    # --- the forward `t3 update` of the installed target (upstream's, as far as the switch sees it) ---
    def fake_t3(self, binary, args, timeout):
        self.t3_calls.append([binary, *args])
        if args[0] == '__service-preflight':
            return 0, json.dumps({'status': self.preflight, 'version': fx.LIVE})
        assert args[:2] == ['update', fx.TARGET] and '--yes' in args, args
        assert args[args.index('--base-dir') + 1] == self.m.home, args
        versions = self.m.path('home/runtime/versions')
        if not os.path.exists(os.path.join(versions, fx.TARGET, '.install-complete')):
            self.downloads.append(fx.TARGET)  # upstream would fetch it: the switch must never let it
            self.m.install(fx.TARGET)
        if self.tamper:  # a target that is not the rehearsed build any more
            with open(os.path.join(versions, fx.TARGET, 'lib', 'runtime.txt'), 'a') as f:
                f.write('changed')
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 4, 'activeVersion': fx.TARGET}))
        self.m.write('home/userdata/statev2.sqlite', b'SQLite format 3\0' + b'migrated' * 600)
        self.m.set_report(self.after)
        for v in os.listdir(versions):  # upstream prunes every other whole runtime at the end of an update
            d = os.path.join(versions, v)
            if not v.startswith('.') and v != fx.TARGET and keptruntime.installed_t3(self.m.home, v):
                shutil.rmtree(d)
        if self.mode == 'down':  # the update does not start it (with a never-starts file, no start does)
            return 0, ''
        if self.mode != 'never':
            self.m.spawn_server(fx.TARGET)
        self.adapter._svc(ActiveState='active', MainPID=os.getpid())
        return 0, ''

    # --- running ---
    def switch(self, owner_says_go=False):
        return switch.run_switch(config.load(), self.adapter, owner_says_go, say=self.said.append)

    def refused(self, *words):
        with self.assertRaises(journal.Refused) as cm:
            self.switch()
        for w in words:
            self.assertIn(w, str(cm.exception))
        self.assertNotIn('stop', self.calls())
        self.assertEqual(self.last_run()['end']['result'], 'refused')
        return str(cm.exception)

    def calls(self):
        return [c[0] for c in self.m.calls('fake-adapter-calls.jsonl')]

    def started_data(self, name, run=None):
        return [s['data'] for s in (run or self.last_run())['steps'] if (s['step'], s['phase']) == (name, 'started')][0]

    def relink(self, version):
        os.remove(self.link)
        os.symlink(self.m.path(f'home/runtime/versions/{version}/t3'), self.link)

    def last_run(self):
        return journal.read(self.m.state)[0][-1]

    def steps(self, run=None):
        return [(s['step'], s['phase']) for s in (run or self.last_run())['steps']]

    def names(self, phase='done', run=None):
        return [s for s, p in self.steps(run) if p == phase]

    def done(self, name, run=None):
        return [s['data'] for s in (run or self.last_run())['steps'] if (s['step'], s['phase']) == (name, 'done')]

    def server(self):
        return live.live_server(self.m.home, self.adapter.service()['mainPid'])

    def kill_after(self, step, phase, nth=1, run=None):
        """The run is killed right after it journals `step phase` the nth time; its end line is cut off afterwards."""
        real, seen = journal.Run._append, []

        def append(run, event, **fields):
            real(run, event, **fields)
            if event == 'step' and (fields.get('step'), fields.get('phase')) == (step, phase):
                seen.append(1)
                if len(seen) == nth:
                    raise Killed(step)
        with mock.patch.object(journal.Run, '_append', append):
            with self.assertRaises(Killed):
                (run or self.switch)()
        path = os.path.join(self.m.state, 'journal.jsonl')
        with open(path, 'rb') as f:
            lines = f.read().splitlines(keepends=True)
        if json.loads(lines[-1])['event'] == 'end':  # from the guard step on, a kill leaves no end line by itself
            with open(path, 'wb') as f:
                f.write(b''.join(lines[:-1]))
        run = self.last_run()
        self.assertIsNone(run['end'])
        return run

    def guard(self, run_id, wait=False):
        return switch.guard(config.load(), self.adapter, run_id, wait, say=self.said.append)

    def copy_at(self, run=None):
        copy = self.started_data('stopping', run)['copy']
        return copy, coldcopy.read_manifest(copy, self.m.home)['createdAt']

    def downgrades(self):
        return [c for c in self.m.calls('back-t3-calls.jsonl') if c[0] == 'update']

    def assert_rolled_back(self, run=None, post=True):
        run = run or self.last_run()
        self.assertEqual(self.done('rolled-back', run)[-1]['result'], 'rolled back')
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)
        self.assertEqual(sha(self.m.path(f'home/runtime/versions/{fx.LIVE}/t3')), self.old_t3)
        self.assertEqual(self.downgrades()[-1], ['update', fx.LIVE, '--allow-downgrade', '--yes', '--base-dir',
                                                 self.m.home])
        self.assertEqual(self.started_data('plan', run)['automatic'], True)
        self.assertIn('disable', self.calls())
        if post:
            self.assertEqual(self.calls()[-1], 'post')
        self.assertEqual(self.downloads, [])
        self.assertTrue(switch.final(run))
        self.assertFalse(switch.w1_holds(run['steps']))
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'])))
        return run

    def assert_w2_follows_the_stuck_w1(self, run):
        """#440: the switch's automatic W1 got past its update and one verify of it finished and failed (its own,
        or the guard's). W2 is refused until the rerun of W1 by hand (it only verifies) fails too; then `back --way
        w2` follows it with no stop and no second restore, runs the post hooks at the end, and the journal
        settles."""
        self.assertTrue(switch.w1_holds(run['steps']))
        self.assertFalse(self.adapter.service()['active'])
        self.assertNotIn('post', self.calls())
        calls, downgrades = len(self.calls()), self.downgrades()
        with self.assertRaisesRegex(journal.Refused, 'if its verify then fails again, `t3-golive back --way w2`'):
            back.run_back(config.load(), self.adapter, 'w2', say=self.said.append)
        self.assertIn('if its verify then fails again, `t3-golive back --way w2`',
                      '\n'.join(back.status(config.load(), self.adapter)[1]))
        with mock.patch.object(coldcopy, 'START_WAIT', 0.3), self.assertRaisesRegex(RuntimeError, 'did not come'):
            back.run_back(config.load(), self.adapter, 'w1', say=self.said.append)
        self.assertEqual(self.names('started', self.last_run()), ['follows', 'resume', 'verify', 'verify-failed'])
        self.assertEqual(self.downgrades(), downgrades)  # no second restore or downgrade, and no stop
        self.assertEqual([c for c in self.calls()[calls:] if c in ('stop', 'disable', 'pre', 'post')], [])
        code, lines = back.status(config.load(), self.adapter)
        self.assertEqual(code, 1)
        self.assertIn('its last verify did not pass', '\n'.join(lines))
        self.assertIn('`t3-golive back --way w2` or `--way w3` may follow it', '\n'.join(lines))
        with self.assertRaisesRegex(journal.Refused, f'w2 is not possible now: t3 {bx.BASE} is not available'):
            back.run_back(config.load(), self.adapter, 'w2', say=self.said.append)  # the base is not staged yet
        self.m.stage_release(bx.BASE)
        n, db = len(self.calls()), sha(self.m.path('home/userdata/statev2.sqlite'))
        self.assertEqual(db, self.db_before)  # the automatic W1 restored the copy
        got = back.run_back(config.load(), self.adapter, 'w2', say=self.said.append)
        self.assertEqual(got['version'], bx.BASE)
        self.assertEqual(self.server()['version'], bx.BASE)
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), db)  # nothing restored again
        self.assertEqual([c[1] for c in self.downgrades()], [fx.LIVE, bx.BASE])  # W1's downgrade ran once
        after = self.calls()[n:]
        self.assertEqual(after[-1], 'post')  # the jobs the switch paused go on only now
        for call in ('stop', 'disable', 'pre'):
            self.assertNotIn(call, after)
        # the user's t3, still on the fork build the switch moved it to, goes to the build W2 verified
        self.assertEqual(self.names('started'), ['follows', 'plan', 'update', 'verify', 'links', 'post-hooks'])
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertIsNone(journal.unfinished(self.m.state))
        calls = len(self.calls())
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'])))  # the guard leaves a followed run alone
        self.assertEqual(len(self.calls()), calls)


class Switch(SwitchBase):
    def test_switch_keeps_copies_installs_the_rehearsed_build_updates_verifies_and_runs_the_post_hooks(self):
        self.rehearsed()
        old = self.server()
        result = self.switch()
        self.assertEqual(result['verified'], fx.TARGET)
        self.assertEqual(self.names(), ['pre-copy', 'keep-runtime', 'guard', 'pause-marker', 'pre-hooks', 'stopping',
                                        'cold-copy', 'read-back', 'manifest', 'old-preflight', 'install-target',
                                        'before', 'update', 'verify', 'post-hooks'])
        self.assertEqual(self.done('verify')[0]['result'], 'verified')
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual(self.server()['version'], fx.TARGET)
        self.assertEqual(os.path.realpath(self.link), self.m.path(f'home/runtime/versions/{fx.TARGET}/t3'))
        # the guard, then the kit's holder from the stop on (#530), handed to the launcher by the update
        self.assertEqual(self.calls(), ['quiet', 'quiet', 'run_detached', 'pre', 'quiet', 'stop', 'run_detached',
                                        'post'])
        # The copy: a new folder with the database, the unit and the service state, read back.
        copy = result['copy']
        self.assertTrue(os.path.basename(copy).startswith('t3-switch-'))
        m = coldcopy.verify_copy(copy)
        self.assertEqual(m['liveVersion'], fx.LIVE)
        self.assertEqual(sha(os.path.join(copy, 'userdata/statev2.sqlite')), self.db_before)
        self.assertEqual({e['path'] for e in m['extras']}, {'runtime/service-state.json', 'unit/t3code.service'})
        # The rehearsed build was installed by the kit (no download), and verify checked it byte for byte.
        target_sha = live.staged_build(self.m.stage, fx.TARGET)[1]
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.done('install-target')[0]['installed'], True)
        self.assertEqual(self.started_data('install-target')['sha256'], target_sha)
        self.assertEqual(self.done('verify')[0]['sha256'], target_sha)
        archive = live.staged_archive(self.m.stage, fx.TARGET)[0]
        self.assertEqual(switch._identity(config.load(), archive, target_sha), [])
        # The old build's preflight ran on the copy; then the installed target updated the live home.
        self.assertEqual(self.t3_calls, [
            [old['binary'], '__service-preflight', '--database-path', os.path.join(copy, 'userdata/statev2.sqlite'),
             '--launcher-protocol', '3'],
            [self.m.path(f'home/runtime/versions/{fx.TARGET}/t3'), 'update', fx.TARGET, '--base-dir', self.m.home,
             '--yes']])
        # The guard: a waiter now and a timer for the deadline, both `switch-guard` for this run.
        call, hold = [c for c in self.m.calls('fake-adapter-calls.jsonl') if c[0] == 'run_detached']
        self.assertEqual(hold[1:], [handoff.holder_unit(self.m.home),
                                    [coldcopy.KIT_BIN, *handoff.holder_args(self.m.home)]])  # the holder (#530)
        self.assertIsNone(handoff.find_holder(self.m.home))  # handed to the launcher: the home is T3's again
        rid = self.last_run()['id']
        self.assertEqual(call[2], [coldcopy.KIT_BIN, 'switch-guard', '--run', rid, '--wait'])
        self.assertEqual(call[4], [coldcopy.KIT_BIN, 'switch-guard', '--run', rid])
        self.assertEqual(call[3], switch.guard_after(config.load(), switch.MIN_LIMIT))
        # The guard finds the run final and does nothing; a second switch says it is already on the target.
        # Neither the waiter nor its later timer can take the kit lock from an immediate back.
        with mock.patch.object(journal, 'lock', side_effect=AssertionError('finished switch blocked back')):
            self.assertIn('nothing to do', ' '.join(self.guard(rid, wait=True)))
            self.assertIn('nothing to do', ' '.join(self.guard(rid)))
        n = len(self.calls())
        again = self.switch()
        self.assertEqual(again['nothing'], 'already-on-target')
        self.assertEqual(len(self.calls()), n)
        self.assertEqual(self.steps(), [])

    def test_upstream_s_script_launcher_is_repointed_like_a_link(self):
        """Upstream's install and `t3 update` write a script launcher, not a link: the switch rewrites it too, by a
        staging file renamed over it, and verify reads it."""
        os.remove(self.link)
        launchers.write_script(self.link, self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))
        self.rehearsed()
        self.switch()
        self.assertEqual(self.done('verify')[0]['result'], 'verified')
        self.assertFalse(os.path.islink(self.link))
        with open(self.link, encoding='utf-8') as f:
            self.assertEqual(f.read(), launchers.script_text(self.m.path(f'home/runtime/versions/{fx.TARGET}/t3')))
        self.assertEqual(os.stat(self.link).st_mode & 0o777, 0o755)
        self.assertEqual(self.done('update')[0]['links'], [self.link])
        self.assertEqual(os.listdir(os.path.dirname(self.link)), ['t3'])  # no staging file left

    def test_the_old_runtime_is_kept_outside_the_home_before_the_stop(self):
        self.rehearsed()
        self.switch()
        order = self.names()
        self.assertLess(order.index('keep-runtime'), order.index('stopping'))
        kept = self.done('keep-runtime')[0]['kept']
        self.assertEqual(kept, keptruntime.kept_dir(config.load(), fx.LIVE))
        self.assertFalse(os.path.realpath(kept).startswith(self.m.home + os.sep))
        self.assertEqual(keptruntime.check(config.load(), fx.LIVE)[0], kept)
        self.assertEqual(sha(os.path.join(kept, 'runtime', 't3')), self.old_t3)
        self.assertFalse(os.path.exists(self.m.path(f'home/runtime/versions/{fx.LIVE}')))  # the update pruned it

    def test_a_copy_never_goes_over_an_old_folder(self):
        self.rehearsed()
        with mock.patch.object(coldcopy, '_stamp', return_value='20990101T000000Z'):
            os.makedirs(os.path.join(self.m.backups, f't3-switch-20990101T000000Z-{fx.LIVE}'))
            self.refused('already exists')

    def test_the_time_limit_is_three_rehearsals_and_at_least_the_floor(self):
        self.rehearsed()
        self.switch()
        self.assertEqual(self.started_data('stopping')['limit'], switch.MIN_LIMIT)

    def test_the_time_limit_is_three_times_migrate_plus_ready_rounded_up(self):
        self.rehearsed(migrateSeconds=250.2, readySeconds=50)
        self.switch()
        self.assertEqual(self.started_data('stopping')['limit'], 3 * 301)

    def test_the_guard_timer_fires_after_the_latest_the_run_can_end(self):
        cfg = config.load()
        a, b = switch.guard_after(cfg, 100), switch.guard_after(cfg, 1100)
        self.assertEqual(b - a, 2 * 1000)  # the update's wait and verify's each take up to the limit
        hooks = (len(cfg.pre_hooks) + len(cfg.post_hooks)) * coldcopy.HOOK_TIMEOUT
        self.assertGreaterEqual(a, hooks + 2 * 100 + cfg.stop_limit_seconds + back.UPDATE_TIMEOUT
                                + live.REPORT_TIMEOUT + switch.GUARD_MARGIN)

    def test_a_verified_switch_with_a_thread_added_during_the_quiet_wait(self):
        # The counts verify keeps are read from the stopped home, not from check's look before the quiet wait.
        self.rehearsed()
        more = fx.report(version=fx.TARGET, settings={'providerInstances': PROVIDERS},
                         database={'counts': counts(41)})
        with mock.patch.object(coldcopy, 'wait_quiet', side_effect=lambda *a: self.m.set_report(more)):
            self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertEqual(self.done('before')[0]['reportCounts']['threads'], 41)

    def stray_at_the_stop(self, times=1):
        """At the switch's stop a desktop app's SSH launch starts a stray server, `times` times, each one after the
        switch stopped the last. The strays started, for the test to look at."""
        started = []

        def comes_up():
            if started:
                return  # the way back's stop
            for _ in range(times):
                started.append(self.m.spawn_stray())
                started[-1].wait(timeout=20)  # the switch's watch stops it
        self.adapter.on['stop'] = comes_up
        self.enterContext(mock.patch.object(strays, 'POLL', 0.05))
        return started

    def test_a_stray_that_comes_up_while_t3_is_stopped_is_stopped_journalled_and_the_switch_goes_on(self):
        self.rehearsed()
        started = self.stray_at_the_stop()
        self.assertEqual(self.switch()['verified'], fx.TARGET)
        [record] = self.done('stray-stopped')[0]['straysStopped']
        self.assertEqual((record['pid'], record['signal']), (started[0].pid, 'TERM'))
        self.assertIn('serve --base-dir', record['what'])
        self.assertLess(self.names().index('stray-stopped'), self.names().index('verify'))
        self.assertTrue(any(f'pid {started[0].pid}' in line for line in self.said))

    def test_a_stray_that_ran_on_the_home_after_the_copy_began_ends_the_switch(self):
        # Its writes may be missing from the copy W1 restores: the switch goes back before the update.
        self.rehearsed()
        self.enterContext(mock.patch.object(strays, 'POLL', 0.05))
        copy = coldcopy.finish_copy

        def copying(*a):
            self.m.spawn_stray().wait(timeout=20)  # the switch's watch stops it
            return copy(*a)
        with mock.patch.object(coldcopy, 'finish_copy', side_effect=copying):
            with self.assertRaises(RuntimeError) as cm:
                self.switch()
        self.assertIn('ran on this home after the copy began', str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.server()['version'], fx.LIVE)

    def test_a_stray_that_keeps_coming_back_ends_the_switch_the_normal_way_back_and_says_why(self):
        self.rehearsed()
        self.stray_at_the_stop(times=strays.COMEBACK_LIMIT)
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn(f'came up on this home {strays.COMEBACK_LIMIT} times', str(cm.exception))
        self.assertIn(f'started t3 {fx.LIVE} again; nothing it reads was changed', str(cm.exception))  # (way back)
        self.assertEqual(self.server()['version'], fx.LIVE)
        stopped = [r for d in self.done('stray-stopped') for r in d['straysStopped']]
        self.assertEqual(len(stopped), strays.COMEBACK_LIMIT)

    def test_verify_counts_from_after_the_stop_may_grow_but_never_shrink(self):
        # check saw 40 threads; one more was written before the stop; the target shows 41 of the 42.
        self.rehearsed()
        more = fx.report(version=fx.TARGET, settings={'providerInstances': PROVIDERS},
                         database={'counts': counts(42)})
        self.adapter.on['stop'] = lambda: self.m.set_report(more) if 'before' not in self.names('started') else None
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('threads: 42 before, 41 now', str(cm.exception))
        self.assertIn('rolled back', str(cm.exception))
        self.assert_rolled_back()

    def test_a_t3_on_one_other_address_is_verified_there(self):
        # #1763: verify asked 127.0.0.1 only, so this good build was rolled back.
        self.m.listen('127.0.0.2')
        self.m.spawn_server(fx.LIVE)
        self.rehearsed()
        self.switch()
        self.assertEqual(self.m.server.args[0], self.m.path(f'home/runtime/versions/{fx.TARGET}/t3'))

    def test_a_t3_that_stops_answering_before_the_stop_is_not_stopped(self):
        self.rehearsed()  # check gets its answer; the last ask before the stop (after a long wait, say) gets none
        with mock.patch.object(live, 'http_answers', side_effect=[(True, 'answers'), (False, 'the VPN is down')]), \
                self.assertRaisesRegex(journal.Refused, 'no HTTP answer.*the VPN is down; T3 was not stopped'):
            self.switch()
        self.assertNotIn(['stop'], self.m.calls('fake-adapter-calls.jsonl'))

    def test_verify_names_every_problem(self):
        self.rehearsed()
        self.switch()
        cfg, before = config.load(), self.done('before')[0]
        before = {'counts': before['reportCounts'], 'providers': before['providers'],
                  'features': before['features']}
        binary = keptruntime.home_t3(cfg.home, fx.TARGET)
        build = self.done('install-target')[0]  # its record: the runtime as checked against the rehearsed archive

        def look(version=fx.TARGET):
            return ' | '.join(switch._look(cfg, self.adapter, version, before, binary, build))
        self.assertEqual(look(), '')
        svc = self.adapter.service()
        with mock.patch.object(self.adapter, 'service', return_value={**svc, 'active': False}):
            self.assertEqual(look(), f'{switch.osadapter.UNIT} is not active')  # at once, not via server_changed
        self.assertIn('the server runs t3', look(fx.LIVE))
        with mock.patch.object(live, 'http_answers', return_value=(False, 'nobody there')):
            self.assertIn('no HTTP answer: nobody there', look())
        os.makedirs(self.m.path(f'home/runtime/versions/{fx.LIVE}'))
        self.relink(fx.LIVE)
        self.assertIn('the t3 link', look())
        self.relink(fx.TARGET)
        state = self.m.path('home/runtime/service-state.json')
        with open(state, encoding='utf-8') as f:
            saved = f.read()
        self.m.write('home/runtime/service-state.json', json.dumps(
            {'protocol': 4, 'activeVersion': fx.TARGET, 'update': {'status': 'pending'}}))
        self.assertIn('with an update pending', look())
        self.m.write('home/runtime/service-state.json', saved)
        self.m.write('home/runtime/.restart-pending', '')
        marker = self.m.path('home/runtime/.restart-pending')
        self.assertIn(f'marker {marker}', look())  # at once, not via server_changed
        os.unlink(self.m.path('home/runtime/.restart-pending'))
        for change, words in (({'database': {**self.after['database'], 'pendingMigrations': [83]}}, 'pending'),
                              ({'database': {**self.after['database'], 'pendingMigrations': None}}, 'pending'),
                              ({'database': {**self.after['database'], 'counts': {}}}, 'threads: 40 before'),
                              ({'fork': {**self.after['fork'], 'featuresOn': ['waitFor']}},
                               'fork features: waitFor: off before the switch, on now'),
                              ({'fork': {k: v for k, v in self.after['fork'].items() if k != 'featuresOn'}},
                               'fork features: no fork feature list now'),
                              ({'fork': {**self.after['fork'], 'features': {**self.after['fork']['features'],
                                                                            'usagePacingGate': 'advise'}}},
                               'usagePacingGate: "off" before the switch, "advise" now'),
                              ({'settings': {**self.after['settings'], 'providerInstances': PROVIDERS[:1]}},
                               'provider instances'),
                              ({'ok': False}, 'not ok')):
            with self.subTest(words):
                self.m.set_report({**self.after, **change})
                self.assertIn(words, look())
        self.m.set_report(self.after)
        self.assertEqual(look(), '')
        # Fork #529: verify wants the features that were on before the switch, not all off: the same list passes,
        # another (fewer, or all off) is a problem.
        # The order the report lists them in does not count.
        two = {**self.after['fork'], 'featuresOn': ['waitFor', 'agentSlots']}
        before['features'] = live.features_state({**two, 'featuresOn': ['agentSlots', 'waitFor']})
        self.m.set_report({**self.after, 'fork': two})
        self.assertEqual(look(), '')
        self.m.set_report({**self.after, 'fork': {**self.after['fork'], 'featuresOn': ['agentSlots']}})
        self.assertIn('fork features: waitFor: on before the switch, off now', look())
        self.m.set_report(self.after)
        self.assertIn('agentSlots: on before the switch, off now', look())
        before['features'] = live.features_state(self.after['fork'])
        self.assertEqual(look(), '')
        with open(self.m.path(f'home/runtime/versions/{fx.TARGET}/lib/runtime.txt'), 'a') as f:
            f.write('x')
        self.assertIn('not the rehearsed build', look())
        with open(self.m.path(f'home/runtime/versions/{fx.TARGET}/lib/runtime.txt'), 'w') as f:
            f.write('runtime data')
        self.assertEqual(look(), '')
        os.unlink(self.m.path(f'home/runtime/versions/{fx.TARGET}/.install-complete'))
        self.assertIn('not a whole runtime', look())
        self.assertEqual(switch._look(cfg, self.adapter, fx.TARGET, before, binary), [])  # without build=: no check

    def verify_after_a_switch(self, look, spoil_first=False):
        """switch.verify run again on a switched home, with install-target's record and `look` in place of _look:
        (ok, found, seconds it took on the real clock), with a 60 s limit."""
        self.switch()
        cfg, before = config.load(), self.done('before')[0]
        before = {'counts': before['reportCounts'], 'providers': before['providers']}
        if spoil_first:
            self.spoil_runtime()
        began = time.monotonic()
        with mock.patch.object(switch, '_look', look):
            ok, found = switch.verify(cfg, self.adapter, fx.TARGET, before, 60, self.done('install-target')[0])
        return ok, found, time.monotonic() - began

    def spoil_runtime(self):
        with open(self.m.path(f'home/runtime/versions/{fx.TARGET}/lib/runtime.txt'), 'a') as f:
            f.write('x')

    def test_verify_checks_the_record_first_even_while_the_server_is_not_up(self):
        self.rehearsed()
        ok, found, took = self.verify_after_a_switch(lambda *a: ['nothing answers HTTP yet'], spoil_first=True)
        self.assertLess(took, 30)  # the real clock
        self.assertFalse(ok)
        self.assertIn('not the rehearsed build', ' '.join(found['problems']))

    def test_verify_checks_the_record_again_when_all_else_holds(self):
        self.rehearsed()
        calls = []

        def look(*args):  # the runtime changes after verify's first check, while the server comes up
            calls.append(1)
            if len(calls) == 1:
                self.spoil_runtime()
                return ['nothing answers HTTP yet']
            return []
        ok, found, took = self.verify_after_a_switch(look)
        self.assertFalse(ok)
        self.assertIn('not the rehearsed build', ' '.join(found['problems']))
        self.assertLess(took, 30)


class Refusals(SwitchBase):
    def test_no_rehearsal(self):
        self.refused('no rehearsal')

    def test_the_last_rehearsal_did_not_pass(self):
        self.rehearsed()
        self.rehearsed(result='failed')
        self.refused('did not pass')

    def test_a_rehearsal_for_another_target(self):
        self.rehearsed(targetVersion='0.1.10-nightly.20261101.1.fork.1')
        self.refused('another target')

    def test_a_target_not_newer_than_the_live_build_where_releases_are_followed(self):
        # #2622: check and copy pass a pin behind the live build; a move needs a build, and never an older one.
        self.rehearsed()
        self.configure(targetVersion='0.1.8', releaseBaseUrl='https://releases.example.test/download')
        self.refused('0.1.8 is behind', '--target <version>')
        out = io.StringIO()
        for target in (None, '0.1.8'):
            with self.subTest(target=target):
                self.assertEqual(switch.main_rollout(config.load(), self.adapter, False, False, out, out,
                                                     target=target), 0)
                argv = self.m.calls('fake-adapter-calls.jsonl')[-1][2]
                self.assertEqual(argv[3:], ['--target', target] if target else [])
        with mock.patch.object(switch.prune, 'run_prune') as prune, \
                mock.patch.object(stage, 'ensure_staged', return_value=('t3', '0' * 64, False)) as stage_build:
            with self.assertRaisesRegex(journal.Refused, '0.1.8 is behind.*--target'):
                switch.run_rollout(config.load(), self.adapter, say=self.said.append)
            prune.assert_not_called()
            stage_build.assert_not_called()
        old = config.load().with_target('0.1.8')
        staged = mock.patch.object(stage, 'ensure_staged', return_value=('t3', '0' * 64, False))
        for move in (switch.run_switch, switch.run_rollout):
            with staged, self.assertRaises(journal.Refused) as cm:
                move(old, self.adapter, True, say=self.said.append)
            self.assertIn('target is newer', str(cm.exception))
        self.assertNotIn('stop', self.calls())
        cfg = config.load().with_target(fx.TARGET)  # the rehearsed newer build is still a target
        self.assertEqual(switch.run_switch(cfg, self.adapter, True, say=self.said.append)['verified'], fx.TARGET)

    def test_a_rehearsal_from_another_version(self):
        self.rehearsed(fromVersion='0.1.8')
        self.refused('t3 0.1.8')

    def test_a_rehearsal_journalled_before_the_build_was_tied_to_it(self):
        self.rehearsed(targetSha256=None)  # as rehearse wrote it before this change
        self.refused('another build', 'rehearse again')

    def test_a_staged_build_changed_after_the_rehearsal(self):
        self.rehearsed()
        self.m.stage_release(fx.TARGET, files={'t3': b'#!/bin/sh\nexit 0\n', 'lib/runtime.txt': 'runtime data'})
        self.refused('another build')

    def test_a_staged_folder_changed_after_the_rehearsal(self):
        self.rehearsed()
        self.m.write(f'stage/{fx.TARGET}/lib/runtime.txt', 'changed')
        self.refused()

    def test_a_rehearsal_too_old(self):
        self.configure(rehearsalMaxAgeHours=1)
        self.rehearsed()
        later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)
        with mock.patch.object(switch, '_utcnow', return_value=later):
            self.refused('too old')

    def test_a_rehearsal_from_the_future(self):
        self.rehearsed()
        earlier = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)
        with mock.patch.object(switch, '_utcnow', return_value=earlier):
            self.refused('after the clock')

    def test_a_rehearsal_record_without_a_migration_list_or_time(self):
        for broken in ({'migrations': None}, {'migrateSeconds': None}, {'readySeconds': '5'},
                       {'migrateSeconds': True}, {'readySeconds': -1}, {'migrateSeconds': float('nan')}):
            with self.subTest(broken=broken):
                self.rehearsed(**broken)
                self.refused('no migration list or time')

    def test_migrations_differ_from_the_rehearsal(self):
        self.rehearsed(migrations=[82])
        self.refused('migrations')

    def test_identical_build_migrations_do_not_skip_a_failed_rehearsal_of_the_staged_build(self):
        self.m.set_report({**self.before, 'database': {**self.before['database'], 'pendingMigrations': []}})
        sha = live.staged_build(self.m.stage, fx.TARGET)[1]
        with contextlib.suppress(RuntimeError), journal.run(self.m.state, 'rehearse', scratch=True) as r:
            with r.step('clone', targetVersion=fx.TARGET, targetSha256=sha):
                raise RuntimeError('R3: the rehearsal server never got ready')
        with mock.patch.object(live, 'build_migrations', return_value={'head': 83, 'ids': list(range(1, 84))}):
            self.refused('rehearsal of this build', 'did not pass')
            self.rehearsed(migrations=[], fromVersion='0.1.8')  # a later pass of it, from another live version
            self.assertTrue(self.switch())

    def test_unknown_counts_refuse(self):
        self.rehearsed()
        for bad in ({}, {**counts(40), 'threads': None}, {**counts(40), 'projects': True}):
            with self.subTest(bad=bad):
                self.m.set_report({**self.before, 'database': {**self.before['database'], 'counts': bad}})
                self.refused()
        self.assertEqual([r for r in journal.read(self.m.state)[0] if r['command'] == 'switch' and r['steps']], [])

    def test_a_fork_feature_on_in_the_live_settings(self):
        self.rehearsed()
        self.before['fork']['featuresOn'] = ['waitFor']
        self.m.set_report(self.before)
        self.refused('waitFor')

    def test_no_quiet_command_and_no_owner_go(self):
        self.rehearsed()
        self.configure(quietCommand=None)
        self.refused('quietCommand')

    def test_not_quiet_any_more_after_the_pre_hooks(self):
        self.rehearsed()
        answers = iter([(True, 'q'), (True, 'q'), (False, 'a turn runs')])
        with mock.patch.object(coldcopy, 'quiet_now', side_effect=lambda *a: next(answers)):
            self.refused('not quiet')
        self.assertEqual(self.calls()[-2:], ['pre', 'post'])

    def test_a_failing_pre_hook_runs_the_post_hooks_and_refuses(self):
        self.rehearsed()
        self.m.write('pre.code', '3')
        self.refused('exited 3')
        self.assertEqual(self.calls()[-2:], ['pre', 'post'])

    def test_a_guard_that_dies_before_the_stop(self):
        self.rehearsed()
        with mock.patch.object(coldcopy, '_guard_alive', return_value=False):
            self.refused('not running any more')
        self.assertEqual(self.calls()[-1], 'post')

    def test_a_home_with_a_restore_stopped_half_way(self):
        self.rehearsed()
        with mock.patch.object(coldcopy, '_home_problem', return_value='a restore stopped half-way'):
            self.refused('a restore stopped half-way')
        self.assertNotIn('pre', self.calls())

    def test_free_disk_counts_the_copy_the_kept_runtime_and_the_install_before_the_quiet_wait(self):
        self.rehearsed()
        cfg = config.load()
        with mock.patch.object(switch, '_disk', side_effect=journal.Refused('no room')) as disk:
            self.refused('no room')
        copy, keep, install = disk.call_args_list[0].args[1:]
        self.assertEqual(copy, coldcopy._plan_total(cfg))
        self.assertEqual(keep, keptruntime.size(cfg, fx.LIVE))
        self.assertEqual(install, space.tree_bytes(self.m.path(f'stage/{fx.TARGET}')))
        self.assertGreater(keep * install, 0)
        self.assertNotIn('quiet', self.calls())

    def test_disk_adds_up_what_lands_on_one_device(self):
        cfg = config.load()
        free = coldcopy._free_bytes(self.m.root)
        switch._disk(cfg, 0, 0, 0, reflink=False)
        with self.assertRaises(journal.Refused) as cm:
            switch._disk(cfg, free // 2, free // 2, 2 * coldcopy.MB, reflink=False)  # each fits alone, not all three
        self.assertIn('nothing was changed', str(cm.exception))
        # With reflink and no migrations the copy shares its blocks: what counts is its overhead, the floor and the way
        # back, with the final pass that may write the whole copy again.
        switch._disk(cfg, free // 4, 0, 0, has_migrations=False, reflink=True)
        with self.assertRaisesRegex(journal.Refused, 'final pass'):
            switch._disk(cfg, free // 2, 0, 0, has_migrations=False, reflink=True)

    def test_migrations_reserve_what_their_rehearsal_wrote_or_the_full_database(self):
        # Catch-up 6872 with its real sizes: 16 migrations that write 0.12 GB on a 20.3 GB copy, 23.6 GB by now, on a
        # disk of which 12% stay free. The kit asked for the whole database twice and refused it.
        with open(self.m.path('etc/machine.json')) as f:
            doc = json.load(f)
        doc['disk'] = {'minFreePct': 12, 'minFreeGb': 5}
        self.m.write('etc/machine.json', json.dumps(doc))
        size, copied, wrote, disk = 23_599_225_248, 20_273_692_672, 120_000_000, 999_128_301_568
        room, real = [disk * 12 // 100 + 3 * 1024 ** 3], os.statvfs

        def statvfs(path):
            return os.statvfs_result((1, 1, disk, room[0], room[0]) + tuple(real(path))[5:])
        with mock.patch.object(os, 'statvfs', statvfs), \
                mock.patch.object(coldcopy, 'supports_reflink', return_value=True), \
                mock.patch.object(live, 'database_bytes', return_value=size), \
                mock.patch.object(coldcopy, '_plan_total', return_value=size):
            # Before the rehearsal: the starting reserve, once, for the rehearsal and the switch after it.
            switch._rollout_space_check(config.load(), fx.LIVE, True, has_migrations=True)
            self.rehearsed()  # an older kit's record: no figure
            self.refused('full database size', 'no measured figure')
            self.rehearsed(bytesWritten=wrote, databaseBytes=size // 2)
            self.refused('full database size', 'grew')
            self.rehearsed(bytesWritten=2 * copied, databaseBytes=copied)  # it rewrites the database
            self.refused('measured: the rehearsal wrote 38669 MB')
            self.rehearsed(bytesWritten=wrote, databaseBytes=copied)
            room[0] = disk * 12 // 100 + 512 * coldcopy.MB  # the machine's own reserve still counts on top
            self.refused('machine disk reserve 12%', 'measured: the rehearsal wrote 114 MB')
            room[0] = disk * 12 // 100 + 3 * 1024 ** 3
            self.switch(owner_says_go=True)
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_room_that_went_during_the_copy_refuses_before_the_last_guard_and_server_looks(self):
        self.rehearsed()
        real, free, looks = coldcopy._free_bytes, [None], []
        changed, alive, gap = check.server_changed, coldcopy._guard_alive, coldcopy.open_gap

        def look(name, got):
            looks.append(name)
            return got
        with mock.patch.object(coldcopy, '_free_bytes', lambda p: look('room', real(p) if free[0] is None or not (
                    'pre' in self.calls()) else free[0])), \
                mock.patch.object(check, 'server_changed', lambda *a: look('server', changed(*a))), \
                mock.patch.object(coldcopy, '_guard_alive', lambda *a: look('guard', alive(*a))), \
                mock.patch.object(coldcopy, 'open_gap', lambda *a: look('gap', gap(*a))):
            free[0] = space.ROLLBACK_MARGIN  # the floor is there, not the room a rollback needs
            self.refused('way back', 'T3 was not stopped')
            self.assertEqual([c for c in self.calls() if c in ('pre', 'post')], ['pre', 'post'])
            self.assertFalse(os.listdir(self.m.backups))
            free[0] = None
            self.switch()
        at = looks.index('gap')  # the first thing of the stop itself
        last = looks[at - looks[:at][::-1].index('room'):at]
        self.assertLessEqual({'server', 'guard'}, set(last))

    def test_no_whole_old_runtime_to_keep_refuses_before_any_step(self):
        self.rehearsed()
        with mock.patch.object(keptruntime, 'plan_keep', side_effect=ValueError('nothing to keep')):
            self.refused('nothing to keep')
        self.assertEqual(self.steps(), [])

    def test_a_failing_keep_refuses_before_any_stop(self):
        self.rehearsed()
        with mock.patch.object(keptruntime, 'keep', side_effect=OSError('disk full')):
            self.refused('keeping the old build', 'disk full', 'not stopped')
        self.assertEqual(self.done('keep-runtime')[0]['error'], 'OSError: disk full')
        self.assertNotIn('run_detached', self.calls())

    def test_a_server_that_changed_before_the_stop(self):
        self.rehearsed()
        real = check.server_changed

        for where, hooks in (('_prechecks', []), ('_last_check', ['pre', 'post'])):
            with self.subTest(where):  # check's own look passes; the switch's own look (there) sees the change
                n = len(self.calls())

                def changed(*args):
                    return 'the server changed' if sys._getframe(1).f_code.co_name == where else real(*args)
                with mock.patch.object(check, 'server_changed', changed):
                    self.refused('the server changed')
                self.assertEqual([c for c in self.calls()[n:] if c in ('pre', 'post')], hooks)

    def test_a_guard_that_does_not_come_up(self):
        self.rehearsed()
        self.adapter.guard_up = False
        self.refused('did not come up')

    def test_a_second_run_while_one_is_active(self):
        self.rehearsed()
        with journal.lock(self.m.state, 'switch', exclusive=True):
            with self.assertRaises(journal.Busy):
                self.switch()
        self.assertEqual(self.calls(), [])

    def test_a_stale_lock_file_from_a_dead_run_is_no_lock(self):
        self.rehearsed()
        self.m.write('kit-state/lock', json.dumps({'pid': 999999999, 'command': 'switch', 'at': 'then'}))
        self.assertEqual(self.switch()['verified'], fx.TARGET)

    def test_an_older_run_that_needs_settling(self):
        self.rehearsed()
        self.kill_after('stopping', 'started')
        with self.assertRaises(journal.Unfinished):
            self.switch()

    def test_an_unreadable_boot_id_refuses_before_the_stop(self):
        self.rehearsed()
        os.unlink(switch.BOOT_ID)
        self.refused('boot')


class AlreadyLive(SwitchBase):
    """#1656: T3 was moved to the target outside the kit (an in-app update of a build that did not hand it over)."""

    def moved_outside(self):
        """What upstream's in-app update leaves: the release's runtime, the service state naming it, its server."""
        shutil.copytree(os.path.join(self.m.stage, fx.TARGET), self.m.path(f'home/runtime/versions/{fx.TARGET}'))
        self.m.write(f'home/runtime/versions/{fx.TARGET}/.install-complete', fx.TARGET)
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 4, 'activeVersion': fx.TARGET}))
        self.m.set_report(self.after)
        self.m.spawn_server(fx.TARGET)
        self.relink(fx.TARGET)

    def test_a_target_already_live_is_verified_and_recorded_once(self):
        self.moved_outside()
        killed = self.kill_after('verify', 'started')  # stopped half-way: it only read, nothing to settle
        self.assertFalse(journal.needs_settling(killed))
        self.assertEqual(self.switch(), {'adopted': fx.TARGET})
        self.assertEqual(self.names(), ['verify'])
        self.assertEqual(self.done('verify')[0]['version'], fx.TARGET)
        self.assertTrue(self.done('verify')[0]['adopted'])
        self.assertFalse(journal.needs_settling(self.last_run()))
        self.assertEqual(self.calls(), [])  # nothing stopped, started, hooked or copied
        code, lines = back.status(config.load(), self.adapter)
        self.assertEqual([line for line in lines if line.startswith('FAIL')], [])
        self.assertEqual(self.switch(), {'nothing': 'already-on-target'})  # run again: nothing to do
        self.assertEqual(self.steps(), [])

    def test_a_live_target_the_switch_s_checks_do_not_pass_is_refused_and_not_recorded(self):
        self.moved_outside()
        with mock.patch.object(live, 'service_build', return_value=fx.LIVE):  # the old launcher is the main process
            self.refused('not recorded as verified', f'main process (pid {os.getpid()}) still runs t3 {fx.LIVE}')
        with open(self.m.path(f'home/runtime/versions/{fx.TARGET}/lib/runtime.txt'), 'a') as f:
            f.write('changed')  # not the staged release byte for byte
        self.refused('not recorded as verified', 'not the rehearsed build')
        self.assertIsNone(next(filter(None, map(back._verified, journal.read(self.m.state)[0])), None))
        # the main process's build is read from its binary: a runtime of this home, or nothing is claimed
        launcher = subprocess.Popen([self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'), '60'])
        self.addCleanup(fx.kill, launcher)
        until = time.monotonic() + 10  # just after Popen, /proc can still name this Python as the child's binary
        while live.service_build(self.m.home, launcher.pid) is None and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(live.service_build(self.m.home, launcher.pid), fx.LIVE)
        self.assertIsNone(live.service_build(self.m.home, os.getpid()))

    def test_an_old_main_process_is_put_right_by_the_copy_the_refusal_names(self):
        self.moved_outside()
        copy = lambda: coldcopy.run_copy(config.load(), self.adapter, True, say=self.said.append)  # noqa: E731
        with open(self.m.path(f'home/runtime/versions/{fx.TARGET}/lib/runtime.txt'), 'a') as f:
            f.write('changed')
        with self.assertRaises(journal.Refused) as cm:  # the copy records what it restarts: adopt's checks first
            copy()
        self.assertIn('not the rehearsed build', str(cm.exception))
        shutil.rmtree(self.m.path(f'home/runtime/versions/{fx.TARGET}'))
        self.moved_outside()
        with mock.patch.object(live, 'service_build', return_value=fx.LIVE):
            self.refused('main process', '`t3-golive copy`')
        copy()  # a live target is no refusal for a copy
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual(self.calls()[-3:], ['stop', 'start', 'post'])
        code, lines = back.status(config.load(), self.adapter)
        self.assertEqual([line for line in lines if line.startswith('FAIL')], [])
        self.assertEqual(self.switch(), {'nothing': 'already-on-target'})


class Published:
    """golive.releaseBaseUrl's SHA256SUMS, read by update-request before it starts a rollout: lists this machine's
    archive of every version but those in self.unpublished."""
    unpublished = ()

    def setUp(self):
        super().setUp()
        self.sums_read = []

        def sums(url, max_bytes):
            self.sums_read.append(url)
            version = url.rsplit('/', 2)[-2][1:]
            if version in self.unpublished:
                return b''
            return f'{"0" * 64}  t3-{version}-{live.platform_key()}.tar.gz\n'.encode()
        patcher = mock.patch.object(stage, '_download_bytes', side_effect=sums)
        patcher.start()
        self.addCleanup(patcher.stop)


class UpdateRequest(Published, SwitchBase):
    """#1656: T3 hands an in-app update to updateCommand (bin/t3-golive-update): it starts the switch or says why."""

    def request(self, target=fx.TARGET, origin='manual'):
        out = io.StringIO()
        env = {'T3CODE_UPDATE_TARGET_VERSION': target, 'T3CODE_UPDATE_ORIGIN': origin}
        return switch.update_request(config.load(), self.adapter, env, out, out), out.getvalue()

    def detached(self):
        return [c[2] for c in self.m.calls('fake-adapter-calls.jsonl')
                if c[0] == 'run_detached' and c[2][1:2] in (['switch'], ['rollout'])]

    def test_a_request_for_the_rehearsed_target_starts_the_switch_detached(self):
        self.rehearsed()
        self.assertEqual(self.request()[0], 0)
        self.assertEqual(self.request(origin='automatic')[0], 0)
        self.assertEqual(self.detached(), [[coldcopy.KIT_BIN, 'switch', '--here', '--manual-update', '--ssh-clients-ok'],
                                           [coldcopy.KIT_BIN, 'switch', '--here', '--automatic']])

    def worker(self, argv):
        out = io.StringIO()
        unit = f't3-golive-{argv[1]}-20261228t000000z.service'
        with (
            mock.patch.object(check.osadapter, 'for_this_os', return_value=self.adapter),
            mock.patch.object(self.adapter, 'own_unit', return_value=unit),
            mock.patch.object(barrier, 'LIFT_WAIT', 0),
        ):
            code = check.main(argv[1:], out=out, err=out)
        self.assertEqual(code, 1, out.getvalue())
        self.assertNotIn('stop', self.calls())
        return out.getvalue()

    def test_manual_workers_respect_the_replacement_servers_barrier(self):
        target = '0.1.19-nightly.20261222.6600.fork.1'
        self.configure(
            targetVersion=target,
            releaseBaseUrl='https://releases.example.test/download',
            quietCommand=None,
            pauseWaitSeconds=1,
        )
        self.m.stage_release(target)
        self.m.set_report(dict(self.before, version=target))
        sha = live.staged_build(self.m.stage, target)[1]
        self.assertEqual(self.request(target)[0], 0)
        self.rehearsed(targetVersion=target, targetSha256=sha)
        self.assertEqual(self.request(target)[0], 0)
        rollout, staged = self.detached()
        self.assertEqual([rollout[1], staged[1]], ['rollout', 'switch'])

        # Another update finished before either detached command took its lock.
        replacement = fx.FakeBarrier(self.m)
        self.m.switched(barrier.FIRST_BARRIER)
        self.relink(barrier.FIRST_BARRIER)
        self.adapter.guard_alive = False  # even a broken worker must not reach a stop
        for worker, command in ((rollout, 'copy'), (staged, 'switch'), (rollout, 'switch')):
            if worker == staged:
                self.rehearsed(fromVersion=barrier.FIRST_BARRIER, targetVersion=target, targetSha256=sha)
            with (
                self.subTest(worker=worker[1], command=command, status='unreadable'),
                mock.patch.object(replacement, 'answer', return_value=(503, None)),
            ):
                self.assertIn('HTTP 503', self.worker(worker))
                self.assertEqual(self.last_run()['command'], command)
                self.assertNotIn('pre', self.calls())
            with self.subTest(worker=worker[1], command=command, status='busy'):
                busy = [{'title': 'Long build', 'why': 'running'}]
                replacement.busy = lambda: busy
                self.assertIn('not every run paused', self.worker(worker))
                self.assertIsNone(replacement.barrier)
        looks = iter([[]])
        replacement.busy = lambda: next(looks, busy)
        self.assertIn('not paused any more', self.worker(staged))
        self.assertIsNone(replacement.barrier)

    def test_an_old_build_serves_the_app_page_for_unknown_routes(self):
        def page(handler):
            if handler.path != barrier.ROUTE:
                return get(handler)
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/html; charset=utf-8')
            handler.end_headers()
            handler.wfile.write(b'<!doctype html><html></html>')

        get = fx.Answers.do_GET
        target = '0.1.19-nightly.20261222.6600.fork.1'
        self.configure(targetVersion=target, quietCommand=None)
        self.m.stage_release(target)
        self.m.set_report(dict(self.before, version=target))
        cfg, sha = config.load(), live.staged_build(self.m.stage, target)[1]
        self.adapter.guard_alive = False
        with mock.patch.object(fx.Answers, 'do_GET', page), mock.patch.object(barrier, 'LIFT_WAIT', 0):
            for version in (fx.LIVE, '0.1.18-nightly.20261219.6478.fork.12', '0.1.18-nightly.20261222.6600', '0.1.18'):
                with self.subTest(version=version):
                    if version != fx.LIVE:
                        self.m.switched(version)
                        self.relink(version)
                    self.rehearsed(fromVersion=version, targetVersion=target, targetSha256=sha)
                    self.assertEqual(barrier.release(cfg, self.adapter), {'state': 'none'})
                    code, said = self.request(target)
                    self.assertEqual(code, 0, said)
                    self.assertIn('not running any more', self.worker(self.detached()[-1]))
            server = self.server()
            for version in (
                barrier.FIRST_BARRIER,
                '0.1.19-nightly.20261222.6600.fork.1',
                '0.1.18-dev',
                '0.1.18-nightly.20261222.6600.fork',
                '0.01.18',
                '0.1.18-nightly.20261332.6600',
            ):
                with self.subTest(version=version), self.assertRaisesRegex(journal.Refused, 'HTTP 200'):
                    barrier.there(cfg, dict(server, version=version))

    def test_the_first_barrier_build_is_not_legacy_on_a_missing_route(self):
        server = dict(self.server(), version='0.1.18-nightly.20261219.6478.fork.13')
        with self.assertRaisesRegex(journal.Refused, '404'):
            barrier.there(config.load(), server)

    def test_a_request_is_refused_with_why_on_its_first_line(self):
        self.rehearsed()
        code, out = self.request(target='0.2.0')
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith(f'golive: this machine moves to t3 {fx.TARGET} (golive.targetVersion), not '
                                       't3 0.2.0'), out)
        with journal.lock(self.m.state, 'switch', exclusive=True):  # a switch is running
            code, out = self.request()
        self.assertEqual(code, 1)
        self.assertIn('another golive run is active: switch', out.splitlines()[0])
        os.remove(os.path.join(self.m.state, 'journal.jsonl'))  # no rehearsal
        code, out = self.request()
        self.assertEqual((code, out.splitlines()[0]), (1, 'golive: no rehearsal in the journal: run `t3-golive '
                                                          'rehearse` first'))
        self.assertEqual(self.detached(), [])

    def test_with_release_base_url_follows_newer_release_via_rollout_or_fast_path_switch(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        newer = '0.2.0-nightly.20261221.9999.fork.1'
        # Newer release not yet staged or rehearsed: starts detached rollout (manual vs automatic flags preserved).
        code, out = self.request(target=newer, origin='automatic')
        self.assertEqual(code, 0, out)
        code, out = self.request(target=newer, origin='manual')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.detached(), [
            [coldcopy.KIT_BIN, 'rollout', '--here', '--target', newer, '--automatic'],
            [coldcopy.KIT_BIN, 'rollout', '--here', '--target', newer, '--manual-update', '--ssh-clients-ok'],
        ])
        # Already live or downgrade or malformed: refused without launching anything.
        before = len(self.detached())
        code, out = self.request(target=fx.LIVE, origin='automatic')
        self.assertEqual(code, 1)
        self.assertIn(f't3 {fx.LIVE} already runs here', out.splitlines()[0])
        code, out = self.request(target='0.0.1', origin='automatic')
        self.assertEqual(code, 1)
        self.assertIn('older than the live', out.splitlines()[0])
        code, out = self.request(target='../evil', origin='automatic')
        self.assertEqual(code, 1)
        self.assertIn('not an exact version', out.splitlines()[0])
        # Concurrent rollout lock held: refuses immediately.
        with switch.rollout_lock(self.m.state, owner_label=f'rollout {newer}'):
            code, out = self.request(target=newer, origin='automatic')
        self.assertEqual(code, 1)
        self.assertIn('another golive rollout is active', out.splitlines()[0])
        self.assertEqual(len(self.detached()), before)
        # Fast path: once staged and rehearsed for `newer`, update_request launches `switch` directly with --target.
        self.m.stage_release(newer)
        self.m.set_report({**self.before, 'version': newer})
        sha_newer = live.staged_build(self.m.stage, newer)[1]
        self.rehearsed(targetVersion=newer, targetSha256=sha_newer)
        code, out = self.request(target=newer, origin='automatic')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.detached()[-1], [coldcopy.KIT_BIN, 'switch', '--here', '--target', newer, '--automatic'])

    def test_with_release_base_url_a_version_it_does_not_publish_for_this_machine_is_refused_now(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        newer = self.unpublished = '0.2.0-nightly.20261221.9999.fork.1'
        code, out = self.request(target=newer, origin='automatic')
        self.assertEqual(code, 1)
        self.assertIn(f't3-{newer}-{live.platform_key()}.tar.gz is not listed in '
                      f'https://releases.example.test/download/v{newer}/SHA256SUMS', out.splitlines()[0])
        self.assertIn(f'does not publish t3 {newer} for this machine', out.splitlines()[0])
        self.assertEqual(self.detached(), [])


class ManualTakeover(Published, SwitchBase):
    """#2652: a manual update-request takes over an automatic run that is only waiting for a quiet point,
    while never disturbing a run that has moved past the wait."""

    def request(self, target=fx.TARGET, origin='manual'):
        out = io.StringIO()
        env = {'T3CODE_UPDATE_TARGET_VERSION': target, 'T3CODE_UPDATE_ORIGIN': origin}
        return switch.update_request(config.load(), self.adapter, env, out, out), out.getvalue()

    def detached(self):
        return [c[2] for c in self.m.calls('fake-adapter-calls.jsonl')
                if c[0] == 'run_detached' and c[2][1:2] in (['switch'], ['rollout'])]

    def wait_until(self, predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            val = predicate()
            if val:
                return val
            time.sleep(0.01)
        self.fail(f'condition not met within {timeout} s')

    def start_bg(self, fn):
        box = {'done': threading.Event(), 'result': None, 'exc': None}

        def runner():
            try:
                box['result'] = fn()
            except BaseException as e:
                box['exc'] = e
            finally:
                box['done'].set()

        t = threading.Thread(target=runner, daemon=True)
        t.start()
        self.addCleanup(lambda: t.join(timeout=5))
        return box, t

    def test_manual_request_takes_over_automatic_switch_waiting_for_quiet_same_and_newer_version(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        self.rehearsed()
        self.m.write('quiet.code', '1')  # busy: automatic switch stays in wait_quiet
        box, t = self.start_bg(lambda: switch.run_switch(config.load(), self.adapter, owner_says_go=False,
                                                         say=lambda *_: None))
        self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        # Same version manual click takes over cleanly.
        code, out = self.request(target=fx.TARGET, origin='manual')
        t.join(timeout=5)
        self.assertEqual(code, 0, out)
        self.assertIsInstance(box['exc'], coldcopy.QuietSuperseded)
        self.assertIsNone(journal.unfinished(self.m.state))
        self.assertEqual(self.last_run()['end']['result'], 'refused')
        self.assertNotIn('stop', self.calls())
        self.assertEqual(self.detached(), [[coldcopy.KIT_BIN, 'switch', '--here', '--manual-update', '--ssh-clients-ok']])

        # Newer version manual click also takes over a waiting automatic switch targeting an older version.
        newer = '0.2.0-nightly.20261221.9999.fork.2'
        box2, t2 = self.start_bg(lambda: switch.run_switch(config.load(), self.adapter, owner_says_go=False,
                                                           say=lambda *_: None))
        self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        code, out = self.request(target=newer, origin='manual')
        t2.join(timeout=5)
        self.assertEqual(code, 0, out)
        self.assertIsInstance(box2['exc'], coldcopy.QuietSuperseded)
        self.assertIsNone(journal.unfinished(self.m.state))
        self.assertEqual(self.detached()[-1],
                         [coldcopy.KIT_BIN, 'rollout', '--here', '--target', newer, '--manual-update', '--ssh-clients-ok'])

    def test_manual_request_takes_over_automatic_rollout_waiting_in_copy_or_switch(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        self.m.write('quiet.code', '1')
        cfg = config.load()
        newer = '0.2.0-nightly.20261221.9999.fork.3'

        # Case 1: automatic rollout waiting for quiet inside coldcopy.run_copy (holds rollout.lock + lock).
        box, t = self.start_bg(lambda: switch.run_rollout(cfg, self.adapter, owner_says_go=False, say=lambda *_: None))
        self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        self.assertIsNotNone(switch._rollout_busy(self.m.state))
        code, out = self.request(target=newer, origin='manual')
        t.join(timeout=5)
        self.assertEqual(code, 0, out)
        self.assertIsInstance(box['exc'], coldcopy.QuietSuperseded)
        self.assertIsNone(switch._active_locks(self.m.state))
        self.assertIsNone(journal.unfinished(self.m.state))
        self.assertEqual(self.detached()[-1],
                         [coldcopy.KIT_BIN, 'rollout', '--here', '--target', newer, '--manual-update', '--ssh-clients-ok'])

        # Case 2: automatic rollout waiting for quiet inside switch.run_switch (rehearsal already passed).
        self.rehearsed()
        box2, t2 = self.start_bg(lambda: switch.run_rollout(cfg, self.adapter, owner_says_go=False, say=lambda *_: None))
        self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        self.assertIsNotNone(switch._rollout_busy(self.m.state))
        code, out = self.request(target=fx.TARGET, origin='manual')
        t2.join(timeout=5)
        self.assertEqual(code, 0, out)
        self.assertIsInstance(box2['exc'], coldcopy.QuietSuperseded)
        self.assertIsNone(switch._active_locks(self.m.state))
        self.assertEqual(self.detached()[-1],
                         [coldcopy.KIT_BIN, 'switch', '--here', '--manual-update', '--ssh-clients-ok'])

    def test_cross_process_sigusr1_interrupts_slow_quiet_command_promptly(self):
        self.rehearsed()
        # A slow quiet probe (30 s): SIGUSR1 + interruptible subprocess must stop it within a second.
        self.m.write('bin/quiet', f'#!{sys.executable} -I\nimport time\ntime.sleep(30)\n', mode=0o755)
        child_script = self.m.write('wait-child.py', (
            f'import sys\nsys.path[:0] = {[os.path.join(fx.KIT, "lib"), fx.COMMON]!r}\n'
            'from golive import coldcopy, config, journal\n'
            f'config.MACHINE_FILE = {config.MACHINE_FILE!r}\n'
            f'config.MACHINE_OWNER = {os.getuid()!r}\n'
            'cfg = config.load()\n'
            'try:\n'
            '    with journal.run(cfg.state_dir, "switch"):\n'
            f'        coldcopy.wait_quiet(cfg, {fx.LIVE!r}, lambda *_: None)\n'
            'except coldcopy.QuietSuperseded:\n'
            '    sys.exit(42)\n'
        ))
        proc = subprocess.Popen([sys.executable, '-I', child_script], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def _cleanup_proc():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
        self.addCleanup(_cleanup_proc)
        rec = self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        self.assertEqual(rec['pid'], proc.pid)

        started = time.monotonic()
        code, out = self.request(target=fx.TARGET, origin='manual')
        elapsed = time.monotonic() - started
        rc = proc.wait(timeout=5)
        self.assertEqual(code, 0, out)
        self.assertEqual(rc, 42, f'child stderr: {proc.stderr.read().decode(errors="replace")}')
        self.assertLess(elapsed, 5.0, f'takeover should interrupt slow quiet command immediately, took {elapsed:.2f}s')
        self.assertIsNone(journal.unfinished(self.m.state))
        self.assertEqual(self.last_run()['end']['result'], 'refused')

    def test_manual_request_refuses_without_disturbing_run_past_quiet_wait(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        self.rehearsed()
        entered_precopy, release_precopy = threading.Event(), threading.Event()
        real_precopy = coldcopy.precopy

        def gated_precopy(*a, **kw):
            entered_precopy.set()
            release_precopy.wait(timeout=5)
            return real_precopy(*a, **kw)

        with mock.patch.object(coldcopy, 'precopy', side_effect=gated_precopy):
            box, t = self.start_bg(lambda: self.switch(owner_says_go=False))
            self.assertTrue(entered_precopy.wait(timeout=5))
            # Switch is past quiet wait (in pre-copy): manual click refuses clearly without disturbing it.
            code, out = self.request(target=fx.TARGET, origin='manual')
            release_precopy.set()
            t.join(timeout=5)
        self.assertEqual(code, 1)
        self.assertIn('an update is already happening', out.splitlines()[0])
        self.assertIn('another golive run is active: switch', out.splitlines()[0])
        self.assertEqual(self.detached(), [])
        self.assertIsNone(box['exc'])
        self.assertEqual(box['result']['verified'], fx.TARGET)

        # Active rollout past wait (e.g. staging/rehearsing or manual rollout): refuses clearly.
        newer = '0.2.0-nightly.20261221.9999.fork.4'
        with switch.rollout_lock(self.m.state, owner_label=f'rollout {newer}'):
            code, out = self.request(target=newer, origin='manual')
        self.assertEqual(code, 1)
        self.assertIn('an update is already happening', out.splitlines()[0])
        self.assertIn('another golive rollout is active', out.splitlines()[0])
        self.assertEqual(self.detached(), [])

        # Non-update command (rollback) keeps its plain busy text without calling it an update.
        with journal.lock(self.m.state, 'back', exclusive=True):
            code, out = self.request(target=newer, origin='manual')
        self.assertEqual(code, 1)
        self.assertIn('another golive run is active: back', out.splitlines()[0])
        self.assertNotIn('an update is already happening', out.splitlines()[0])

    def test_race_click_at_exact_moment_quiet_wait_ends(self):
        self.rehearsed()

        # Side A: automatic switch commits past quiet wait first; click arrives immediately after commit.
        committed, release = threading.Event(), threading.Event()
        real_commit = coldcopy._QuietWait.commit_or_abort

        def commit_then_pause(qw):
            superseded = real_commit(qw)
            committed.set()
            release.wait(timeout=5)
            return superseded

        with mock.patch.object(coldcopy._QuietWait, 'commit_or_abort', commit_then_pause):
            box, t = self.start_bg(lambda: self.switch(owner_says_go=False))
            self.assertTrue(committed.wait(timeout=5))
            code, out = self.request(target=fx.TARGET, origin='manual')
            release.set()
            t.join(timeout=5)
        self.assertEqual(code, 1)
        self.assertIn('an update is already happening', out.splitlines()[0])
        self.assertEqual(self.detached(), [])
        self.assertIsNone(box['exc'])
        self.assertEqual(box['result']['verified'], fx.TARGET)

        # Side B: manual click claims takeover right after quiet samples succeed, just before commit_or_abort.
        self.m.t3_home(fx.LIVE)
        self.m.unit()
        self.m.set_report(self.before)
        self.rehearsed()
        before_commit, allow_commit = threading.Event(), threading.Event()
        commit_called = False

        def pause_then_commit(qw):
            nonlocal commit_called
            if not commit_called:
                commit_called = True
                before_commit.set()
                allow_commit.wait(timeout=5)
            return real_commit(qw)

        with mock.patch.object(coldcopy._QuietWait, 'commit_or_abort', pause_then_commit):
            box2, t2 = self.start_bg(lambda: self.switch(owner_says_go=False))
            self.assertTrue(before_commit.wait(timeout=5))
            # Start manual request in parallel: it claims takeover while auto run is paused before commit.
            req_box, req_t = self.start_bg(lambda: self.request(target=fx.TARGET, origin='manual'))
            self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state) is None)
            allow_commit.set()
            t2.join(timeout=5)
            req_t.join(timeout=5)
        self.assertIsInstance(box2['exc'], coldcopy.QuietSuperseded)
        self.assertEqual(req_box['result'][0], 0, req_box['result'][1])
        self.assertIsNone(journal.unfinished(self.m.state))
        self.assertEqual(self.detached(),
                         [[coldcopy.KIT_BIN, 'switch', '--here', '--manual-update', '--ssh-clients-ok']])

    def test_automatic_request_and_follow_do_not_disturb_waiting_automatic_run(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        self.rehearsed()
        self.m.write('quiet.code', '1')
        box, t = self.start_bg(lambda: self.switch(owner_says_go=False))
        self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        # Automatic update-request is refused without disturbing the waiting run.
        code, out = self.request(target=fx.TARGET, origin='automatic')
        self.assertEqual(code, 1)
        self.assertIn('another golive run is active: switch', out.splitlines()[0])
        # follow also gets FOLLOW_LATER without disturbing the waiting run.
        fout = io.StringIO()
        fcode = switch.follow(config.load(), self.adapter, f'v{fx.TARGET}', fout, fout)
        self.assertEqual(fcode, switch.FOLLOW_LATER)
        self.assertIsNotNone(coldcopy.quiet_wait_holder(self.m.state))
        self.assertEqual(self.detached(), [])
        # Now let the quiet wait succeed: the original automatic run finishes ok.
        self.m.write('quiet.code', '0')
        t.join(timeout=5)
        self.assertIsNone(box['exc'])
        self.assertEqual(box['result']['verified'], fx.TARGET)

    def test_invalid_manual_request_does_not_cancel_waiting_automatic_run(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        self.rehearsed()
        self.unpublished = ('0.2.0-nightly.20261221.9999.fork.9',)
        requests = iter(
            (
                (self.unpublished[0], 'does not publish'),
                (fx.LIVE, 'already runs here'),
                ('0.0.1', 'older than the live'),
            )
        )

        # Send each request while the automatic switch holds its quiet wait. Let it finish in this thread.
        def quiet_now(cfg, version):
            request = next(requests, None)
            if request is None:
                return True, 'quiet'
            bad, snippet = request
            code, out = self.request(target=bad, origin='manual')
            self.assertEqual(code, 1, (bad, out))
            self.assertIn(snippet, out.splitlines()[0])
            self.assertIsNotNone(coldcopy.quiet_wait_holder(self.m.state))
            return False, 'busy'

        with mock.patch.object(coldcopy, 'quiet_now', quiet_now):
            self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertIsNone(next(requests, None))

    def test_killed_waiting_run_needs_no_settling_and_stale_marker_cannot_mislead(self):
        self.rehearsed()
        self.m.write('quiet.code', '1')
        child_script = self.m.write('kill-child.py', (
            f'import sys\nsys.path[:0] = {[os.path.join(fx.KIT, "lib"), fx.COMMON]!r}\n'
            'from golive import coldcopy, config, journal\n'
            f'config.MACHINE_FILE = {config.MACHINE_FILE!r}\n'
            f'config.MACHINE_OWNER = {os.getuid()!r}\n'
            'cfg = config.load()\n'
            'with journal.run(cfg.state_dir, "switch"):\n'
            f'    coldcopy.wait_quiet(cfg, {fx.LIVE!r}, lambda *_: None)\n'
        ))
        proc = subprocess.Popen([sys.executable, '-I', child_script], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        self.wait_until(lambda: coldcopy.quiet_wait_holder(self.m.state))
        proc.terminate()  # SIGTERM while waiting for quiet (no end line written)
        proc.wait(timeout=5)
        self.assertIsNone(journal.unfinished(self.m.state))
        self.assertIsNone(coldcopy.quiet_wait_holder(self.m.state))
        # Even if stale quiet-wait.lock matches a later non-waiting run's PID, quiet-wait.active is NOT held,
        # so a manual click refuses safely instead of mistaking the non-waiting run for a quiet wait.
        with open(os.path.join(self.m.state, coldcopy.QUIET_WAIT_LOCK), 'w', encoding='utf-8') as f:
            json.dump({'state': 'waiting', 'pid': os.getpid(), 'token': 'stale', 'target': fx.TARGET, 'at': 't'}, f)
        with journal.lock(self.m.state, 'switch', exclusive=True):
            code, out = self.request(target=fx.TARGET, origin='manual')
        self.assertEqual(code, 1)
        self.assertIn('an update is already happening', out.splitlines()[0])
        # Once idle, immediate manual request succeeds despite the SIGTERM'd waiting run in journal.jsonl.
        code, out = self.request(target=fx.TARGET, origin='manual')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.detached(),
                         [[coldcopy.KIT_BIN, 'switch', '--here', '--manual-update', '--ssh-clients-ok']])

    def test_manual_request_fails_closed_when_waiting_run_does_not_release_lock_in_time(self):
        self.rehearsed()
        with mock.patch.object(switch, 'TAKEOVER_WAIT', 0.05), mock.patch.object(switch, 'TAKEOVER_POLL', 0.01):
            with journal.lock(self.m.state, 'switch', exclusive=True), \
                 coldcopy._QuietWait(self.m.state, fx.TARGET):
                code, out = self.request(target=fx.TARGET, origin='manual')
        self.assertEqual(code, 1)
        self.assertIn('an update is already happening', out.splitlines()[0])
        self.assertIn('waited 0.05 s for the quiet wait to stop', out.splitlines()[0])
        self.assertEqual(self.detached(), [])


class Follow(Published, SwitchBase):
    """`t3-golive follow --target <tag>`: a wake on "release published" asks again until the release (or newer) is live."""
    newer = '0.2.0-nightly.20261221.9999.fork.1'

    def follow(self, tag):
        out = io.StringIO()
        return switch.follow(config.load(), self.adapter, tag, out, out), out.getvalue().splitlines()[-1]

    def detached(self):
        return [c[2] for c in self.m.calls('fake-adapter-calls.jsonl')
                if c[0] == 'run_detached' and c[2][1:2] in (['switch'], ['rollout'])]

    def test_a_newer_release_starts_an_automatic_rollout_and_asks_again_later(self):
        self.assertEqual(self.follow(f'v{self.newer}')[0], 1)  # no releaseBaseUrl: this machine follows no releases
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        code, line = self.follow(f'v{self.newer}')
        self.assertEqual((code, line), (switch.FOLLOW_LATER, f'golive: started the move to t3 {self.newer}; ask again '
                                                             'later'))
        self.assertEqual(self.detached(),
                         [[coldcopy.KIT_BIN, 'rollout', '--here', '--target', self.newer, '--automatic']])
        with switch.rollout_lock(self.m.state, owner_label=f'rollout {self.newer}'):  # it runs: asked again later
            self.assertEqual(self.follow(f'v{self.newer}')[0], switch.FOLLOW_LATER)
        with journal.lock(self.m.state, 'switch', exclusive=True):
            self.assertEqual(self.follow(f'v{self.newer}')[0], switch.FOLLOW_LATER)
        self.assertEqual(len(self.detached()), 1)

    def test_a_live_build_as_new_or_newer_is_done_and_a_bad_tag_is_refused(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        self.assertEqual(self.follow(f'v{fx.LIVE}'), (0, f'golive: t3 {fx.LIVE} runs here: {fx.LIVE} or newer is live'))
        self.assertEqual(self.follow('v0.0.1')[0], 0)
        self.assertEqual(self.follow('v../evil')[0], 1)
        self.assertEqual(self.detached(), [])

    def test_a_run_to_settle_or_a_build_a_switch_went_back_from_is_not_tried_on_its_own(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        with self.assertRaises(RuntimeError), journal.run(self.m.state, 'switch') as run:
            with run.step('install-target', version=self.newer):
                pass
            raise RuntimeError('verify did not hold')
        code, line = self.follow(f'v{self.newer}')
        self.assertEqual(code, 1)
        self.assertIn('settle', line)
        journal.settle(self.m.state, 'W1 put the old build back')
        code, line = self.follow(f'v{self.newer}')
        self.assertEqual(code, 1)
        self.assertIn(f'a switch to t3 {self.newer} went back here', line)
        newest = '0.2.0-nightly.20261222.10000.fork.1'
        self.assertEqual(self.follow(f'v{newest}')[0], switch.FOLLOW_LATER)  # the next release is followed
        self.assertEqual(self.detached(),
                         [[coldcopy.KIT_BIN, 'rollout', '--here', '--target', newest, '--automatic']])

    def test_a_release_that_runs_the_same_starts_no_switch_and_any_doubt_does(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        same, other = f'{"a" * 64}\n', f'{"b" * 64}\n'
        published = {}  # version -> its runtime.sha256, as its SHA256SUMS lists that file

        def sums(url, max_bytes):
            text = published.get(url.rsplit('/', 2)[-2][1:])
            if isinstance(text, Exception):
                raise text
            version = url.rsplit('/', 2)[-2][1:]
            stamp = '' if text is None else f'{hashlib.sha256(text.encode()).hexdigest()}  runtime.sha256\n'
            return f'{"0" * 64}  t3-{version}-{live.platform_key()}.tar.gz\n{stamp}'.encode()

        kits = [f'0.2.0-nightly.20261221.{n}.fork.1' for n in (9001, 9002, 9003)]
        real = '0.2.0-nightly.20261221.9004.fork.1'
        mine = f'home/runtime/versions/{fx.LIVE}/client/runtime.sha256'
        with mock.patch.object(stage, '_download_bytes', side_effect=sums):
            self.m.write(mine, same)
            published.update({v: same for v in kits}, **{real: other})
            for version in [*kits, kits[-1]]:  # several in a row, and one seen twice
                code, line = self.follow(f'v{version}')
                self.assertEqual(code, 0, line)
                self.assertIn(f't3 {version} runs the same code as t3 {fx.LIVE}', line)
            self.assertEqual(self.detached(), [])
            self.assertEqual(self.follow(f'v{real}')[0], switch.FOLLOW_LATER)  # against what runs, not the last skipped
            moved = [[coldcopy.KIT_BIN, 'rollout', '--here', '--target', real, '--automatic']]
            self.assertEqual(self.detached(), moved)

            none = 'none: no source map\n'
            for running, release in ((None, same), (none, none), ('', ''), (same, None),
                                     (same, journal.Refused('download failed'))):
                with self.subTest(running=running, release=release):
                    if running is None:
                        os.unlink(self.m.path(mine))
                    else:
                        self.m.write(mine, running)
                    published[kits[0]] = release
                    # update_request reads the same sums, so a failed read would stop it: only the asking counts here
                    with mock.patch.object(switch, 'update_request', return_value=0) as asked:
                        self.assertEqual(self.follow(f'v{kits[0]}')[0], switch.FOLLOW_LATER)
                    asked.assert_called_once()


class WebOnly(Published, SwitchBase):
    """#3042: a release in which only the web app changed goes live through the link runtime/web-live, beside the
    running server. The fake server follows the link as apps/server/src/fork/liveWeb.ts does (Machine.web_file)."""
    first, second, third = [f'0.1.10-nightly.20261113.4600.fork.{n}' for n in (1, 2, 3)]

    def setUp(self):
        super().setUp()
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        for name, text in self.web(fx.LIVE).items():
            self.m.write(f'home/runtime/versions/{fx.LIVE}/{name}', text)
        patcher = mock.patch.object(webfiles, 'TRY_AGAIN', 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def web(self, version, **stamps):
        """client/ of a build; stamps: server, contracts (None: a release without it)."""
        of = {'server': 'a' * 64, 'contracts': 'c' * 64, 'runtime': hashlib.sha256(version.encode()).hexdigest(),
              **stamps}
        return {'client/index.html': f'<p>{version}</p>', 'client/assets/main.js': version,
                **{f'client/{k}.sha256': f'{v}\n' for k, v in of.items() if v is not None}}

    def release(self, version, **stamps):
        sums = self.m.path('stage/SHA256SUMS')
        with open(sums, encoding='utf-8') as f:
            earlier = f.read()
        with open(SLEEP, 'rb') as f:
            self.m.stage_release(version, files={'t3': f.read(), 'lib/runtime.txt': 'x', **self.web(version, **stamps)})
        with open(sums, 'a', encoding='utf-8') as f:
            f.write(''.join(line for line in earlier.splitlines(True) if f't3-{version}-' not in line))

    def rollout(self, version):
        return switch.run_rollout(config.load().with_target(version), self.adapter, owner_says_go=True,
                                  say=self.said.append)

    def follow(self, version):
        out = io.StringIO()
        return switch.follow(config.load(), self.adapter, f'v{version}', out, out), out.getvalue()

    def page(self):
        return live.page(self.server(), '/', 1000)[0].decode()

    def linked(self):
        return webfiles.linked(self.m.home)

    def web_folders(self):
        versions = self.m.path('home/runtime/versions')
        return sorted(n for n in os.listdir(versions) if n.startswith('.golive') or webfiles.ours(f'{versions}/{n}'))

    def test_a_web_only_release_sets_the_link_and_stops_nothing(self):
        self.release(self.first)
        server = self.server()
        self.assertEqual(self.rollout(self.first), {'webFiles': self.first})
        self.assertIn('web files only, no restart', self.said[-1])
        self.assertEqual(os.readlink(self.m.path('home/runtime/web-live')), f'versions/{self.first}/client')
        self.assertEqual((self.page(), self.server()), (f'<p>{self.first}</p>', server))
        self.assertEqual((self.calls(), os.listdir(self.m.backups)), ([], []))  # no hook, stop, guard or copy
        code, said = self.follow(self.first)
        self.assertEqual(code, 0)
        self.assertIn(f'the web files of t3 {self.first} are live beside the server t3 {fx.LIVE}', said)
        out = io.StringIO()
        check.main(['check', '--target', self.first], out=out)
        beside = f'web files of t3 {self.first} are live beside the server t3 {fx.LIVE}'
        self.assertIn(beside, out.getvalue())
        self.assertIn(beside, '\n'.join(back.status(config.load(), self.adapter)[1]))

    def test_the_next_web_only_release_moves_the_link_on_and_is_compared_with_the_running_server(self):
        for version in (self.first, self.second, self.third):
            self.release(version)
            self.assertEqual(self.rollout(version), {'webFiles': version})
            self.assertEqual(self.page(), f'<p>{version}</p>')
        self.assertEqual(self.web_folders(), [self.second, self.third])  # the one before serves the pages still open
        self.release(fx.TARGET)
        with mock.patch.object(coldcopy, '_free_bytes', return_value=0):  # never linked: the older one stays live
            self.assertIsNone(webfiles.go_live(config.load(), self.adapter, self.said.append))
        self.assertEqual(self.page(), f'<p>{self.third}</p>')
        # The linked version's own stamps say nothing about the server that runs.
        self.m.write(f'home/runtime/versions/{self.third}/client/server.sha256', f'{"b" * 64}\n')
        self.release(fx.TARGET, server='b' * 64)
        self.assertIsNone(webfiles.fits(config.load(), self.adapter, fx.TARGET))

    def test_a_release_with_a_server_change_or_without_a_stamp_takes_the_normal_switch(self):
        self.release(self.first)
        self.rollout(self.first)
        for stamps in ({'server': 'b' * 64}, {'server': None}, {'server': 'none: no source map'},
                       {'contracts': 'd' * 64}, {'contracts': None}):
            with self.subTest(stamps):
                self.release(self.second, **stamps)
                cfg = config.load().with_target(self.second)
                self.assertIsNone(webfiles.go_live(cfg, self.adapter, self.said.append))
                self.assertEqual(self.linked(), self.first)
        self.release(fx.TARGET, server='b' * 64)
        self.rehearsed()
        self.assertEqual(self.rollout(fx.TARGET)['verified'], fx.TARGET)
        self.assertIn('stop', self.calls())
        self.assertFalse(os.path.lexists(self.m.path('home/runtime/web-live')))  # it does not fit the new server
        self.assertEqual(back._verified(self.last_run()), fx.TARGET)  # not the version of the link it removed
        self.assertEqual(self.web_folders(), [])

    def test_a_page_that_is_not_served_removes_the_link_and_takes_the_normal_switch(self):
        self.m.serves_link = False
        self.release(fx.TARGET)
        self.rehearsed()
        self.assertEqual(self.rollout(fx.TARGET)['verified'], fx.TARGET)
        self.assertTrue(any('they are not live: the server serves another index.html' in line for line in self.said),
                        self.said)
        web = [run for run in journal.read(self.m.state)[0] if run['command'] == 'web-live'][-1]
        self.assertIn('web-unlink', self.names(run=web))  # at once: the switch that follows can still be refused
        self.assertIn('stop', self.calls())
        self.assertFalse(os.path.lexists(self.m.path('home/runtime/web-live')))
        self.assertEqual(self.web_folders(), [])  # the whole build took the place of its web files

    def test_killed_at_any_step_it_needs_no_settling_and_runs_again(self):
        for step in ('web-install', 'web-link', 'web-read-back'):
            for phase in ('started', 'done'):
                with self.subTest(step=step, phase=phase):
                    self.release(self.first)
                    self.kill_after(step, phase, run=lambda: self.rollout(self.first))
                    self.assertIsNone(journal.unfinished(self.m.state))
                    self.assertIn(self.page(), (f'<p>{fx.LIVE}</p>', f'<p>{self.first}</p>'))
                    self.assertEqual(self.rollout(self.first), {'webFiles': self.first})
                    self.assertEqual(self.page(), f'<p>{self.first}</p>')
                    os.unlink(self.m.path('home/runtime/web-live'))
        self.release(self.second)
        self.rollout(self.second)
        self.assertEqual(self.web_folders(), [self.second])  # what the killed runs left is gone

    def test_a_link_left_by_hand_or_to_a_pruned_version_is_told_and_replaced(self):
        link = self.m.path('home/runtime/web-live')
        self.release(self.first)
        for to in (self.m.path('stage'), self.m.path(f'home/runtime/versions/{fx.LIVE}/client'),
                   'versions/0.1.10-nightly.1.fork.1/client'):
            with self.subTest(to):
                os.symlink(to, link)
                self.assertIn('is not in use', '\n'.join(back.status(config.load(), self.adapter)[1]))
                self.assertEqual(self.rollout(self.first), {'webFiles': self.first})
                self.assertEqual(self.page(), f'<p>{self.first}</p>')
                os.unlink(link)

    def test_a_press_of_update_says_so_and_a_second_one_is_told_it_is_live(self):
        self.release(self.first)

        def press():
            out = io.StringIO()
            env = {'T3CODE_UPDATE_TARGET_VERSION': self.first, 'T3CODE_UPDATE_ORIGIN': 'manual'}
            return switch.update_request(config.load(), self.adapter, env, out, io.StringIO()), out.getvalue()

        marker = self.m.write('home/runtime/.restart-pending', '')
        with self.subTest('precheck'):
            code, said = press()
            self.assertEqual(code, 1)
            self.assertIn('markers present', said.splitlines()[0])
        os.unlink(marker)
        failure = switch.osadapter.AdapterError('could not start rollout')
        with self.subTest('launch'), mock.patch.object(self.adapter, 'run_detached', side_effect=failure):
            code, said = press()
            self.assertEqual(code, 1)
            self.assertIn(str(failure), said.splitlines()[0])
        code, said = press()
        self.assertEqual(code, 0, said)
        self.assertIn(f'golive: t3 {self.first}: web files only, no restart', said)
        started = [c[2][1] for c in self.m.calls('fake-adapter-calls.jsonl') if c[0] == 'run_detached']
        self.assertEqual(started, ['rollout'])  # never the switch, although its build is staged
        self.rollout(self.first)
        code, said = press()
        self.assertEqual(code, 1)
        self.assertIn(f'the web files of t3 {self.first} are live here already', said)

    def test_follow_compares_a_release_with_the_web_files_that_are_live(self):
        self.release(self.first)
        self.kill_after('web-link', 'done', run=lambda: self.rollout(self.first))

        def sums(url, max_bytes):  # .2 changes nothing against .1; .3 takes the web change back
            version = url.rsplit('/', 2)[-2][1:]
            runtime = self.web(fx.LIVE if version == self.third else self.first)['client/runtime.sha256']
            stamp = hashlib.sha256(runtime.encode()).hexdigest()
            return f'{"0" * 64}  t3-{version}-{live.platform_key()}.tar.gz\n{stamp}  runtime.sha256\n'.encode()
        with mock.patch.object(stage, '_download_bytes', side_effect=sums):
            self.m.serves_link = False
            self.assertEqual((self.linked(), self.page()), (self.first, f'<p>{fx.LIVE}</p>'))
            for version in (self.first, self.second, self.third):
                with self.subTest(unserved=version):
                    code, said = self.follow(version)
                    self.assertEqual(code, switch.FOLLOW_LATER, said)
            self.m.serves_link = True
            self.assertEqual(self.follow(self.first)[0], 0)
            code, said = self.follow(self.second)
            self.assertEqual(code, 0)
            self.assertIn('runs the same code', said)
            self.assertEqual(self.follow(self.third)[0], switch.FOLLOW_LATER)

    def test_prune_keeps_the_staged_release_the_link_names(self):
        self.configure(keepStaged=0)
        for version in (self.first, self.second):
            self.release(version)
        self.rollout(self.first)
        with journal.run(self.m.state, 'prune', scratch=True) as run:
            switch.prune.staged_releases(run, config.load(), self.said.append)
        staged = os.listdir(self.m.stage)
        self.assertIn(self.first, staged)
        self.assertNotIn(self.second, staged)
        self.assertEqual(self.page(), f'<p>{self.first}</p>')


class StageAndRollout(SwitchBase):
    """`stage.ensure_staged` and `switch.run_rollout`: safe checksum staging + copy/rehearse/switch pipeline."""

    def _make_archive_bytes(self, version, files=None, extra_members=()):
        key = live.platform_key()
        name = f't3-{version}-{key}.tar.gz'
        buf = io.BytesIO()
        if files is None:
            with open(self.m.path(f'stage/{fx.TARGET}/t3'), 'rb') as f:
                files = {'t3': f.read(), 'lib/runtime.txt': f'{version}\n'.encode()}
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            for rel, raw in files.items():
                data = raw.encode() if isinstance(raw, str) else raw
                info = tarfile.TarInfo(f't3-{version}-{key}/{rel}')
                info.size = len(data)
                info.mode = 0o755 if rel == 't3' else 0o644
                tar.addfile(info, io.BytesIO(data))
            for info, data in extra_members:
                tar.addfile(info, io.BytesIO(data) if data is not None else None)
        raw_archive = buf.getvalue()
        return name, raw_archive, hashlib.sha256(raw_archive).hexdigest()

    def test_stage_downloads_verifies_merges_sums_and_is_idempotent(self):
        self.m.config(releaseBaseUrl='https://releases.example.test/download')
        cfg = config.load()
        newer = '0.2.0-nightly.20261221.9999.fork.2'
        name, raw_archive, digest = self._make_archive_bytes(newer)
        calls = []

        def fake_bytes(url, max_bytes):
            calls.append(('bytes', url))
            return f'{digest}  {name}\n'.encode()

        def fake_file(url, dest, max_bytes):
            calls.append(('file', url))
            with open(dest, 'wb') as f:
                f.write(raw_archive)
            return len(raw_archive), digest

        # Leave a stale `.staging-` dir from a killed run to verify cleanup.
        stale = os.path.join(cfg.stage_dir, '.staging-killed-123')
        os.makedirs(stale, exist_ok=True)
        with open(os.path.join(cfg.stage_dir, 'SHA256SUMS'), encoding='utf-8') as f:
            existing_sums = f.read()

        binary, sha_got, downloaded = stage.ensure_staged(cfg, newer, say=lambda *_: None,
                                                          fetch_bytes=fake_bytes, fetch_file=fake_file)
        self.assertTrue(downloaded)
        self.assertEqual(sha_got, digest)
        self.assertTrue(os.path.isfile(binary))
        self.assertFalse(os.path.exists(stale))
        # Merged SHA256SUMS preserves earlier entries alongside the new archive.
        with open(os.path.join(cfg.stage_dir, 'SHA256SUMS'), encoding='utf-8') as f:
            merged = f.read()
        self.assertIn(existing_sums.strip().splitlines()[0], merged)
        self.assertIn(f'{digest}  {name}', merged)
        # Running again is idempotent: no network calls.
        calls.clear()
        _, sha_again, downloaded_again = stage.ensure_staged(cfg, newer, say=lambda *_: None,
                                                             fetch_bytes=fake_bytes, fetch_file=fake_file)
        self.assertFalse(downloaded_again)
        self.assertEqual(sha_again, digest)
        self.assertEqual(calls, [])

    def test_a_disk_error_while_staging_is_refused_naming_the_path(self):
        self.m.config(releaseBaseUrl='https://releases.example.test/download')
        cfg = config.load()
        full = OSError(errno.ENOSPC, 'No space left on device', cfg.stage_dir)
        with mock.patch.object(stage.tempfile, 'mkdtemp', side_effect=full), \
             self.assertRaises(journal.Refused) as cm:
            stage.ensure_staged(cfg, '0.2.0-nightly.20261221.9999.fork.5', say=lambda *_: None,
                                fetch_bytes=lambda *_: self.fail('nothing is fetched'))
        self.assertIn(f"No space left on device: '{cfg.stage_dir}'", str(cm.exception))
        self.assertIn('nothing live was changed', str(cm.exception))

    def test_stage_refuses_bad_checksum_symlink_traversal_and_http_redirect(self):
        self.m.config(releaseBaseUrl='https://releases.example.test/download')
        cfg = config.load()
        newer = '0.2.0-nightly.20261221.9999.fork.3'
        name, raw_archive, digest = self._make_archive_bytes(newer)
        def write_raw(raw, sha_val):
            def _fetch(_u, dest, _m):
                with open(dest, 'wb') as f:
                    f.write(raw)
                return len(raw), sha_val
            return _fetch

        # Bad checksum: refuses before extracting, leaves stageDir untouched.
        with self.assertRaises(journal.Refused) as cm:
            stage.ensure_staged(
                cfg, newer, say=lambda *_: None,
                fetch_bytes=lambda *_: f'{"0" * 64}  {name}\n'.encode(),
                fetch_file=write_raw(raw_archive, digest))
        self.assertIn('checksum mismatch', str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(cfg.stage_dir, newer)))
        # Symlink in archive: refused, nothing installed.
        link = tarfile.TarInfo(f't3-{newer}-{live.platform_key()}/evil')
        link.type = tarfile.SYMTYPE
        link.linkname = '/etc/passwd'
        bad_name, bad_raw, bad_sha = self._make_archive_bytes(newer, extra_members=[(link, None)])
        with self.assertRaises(journal.Refused) as cm:
            stage.ensure_staged(
                cfg, newer, say=lambda *_: None,
                fetch_bytes=lambda *_: f'{bad_sha}  {bad_name}\n'.encode(),
                fetch_file=write_raw(bad_raw, bad_sha))
        self.assertIn('non-file entry', str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(cfg.stage_dir, newer)))
        # Non-HTTPS redirect refused.
        handler = stage._HttpsOnlyRedirect()
        req = urllib.request.Request('https://releases.example.test/download/v1.0.0/SHA256SUMS')
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, 'Found', {}, 'http://insecure.example.test/x')

    def test_rollout_stages_copies_rehearses_and_switches_end_to_end(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        newer = '0.2.0-nightly.20261221.9999.fork.4'
        cfg = config.load().with_target(newer)
        self.m.stage_release(newer)  # staged (already present)
        self.m.set_report({**self.before, 'version': newer})
        # Empty backupDir (no copy of live yet): rollout runs copy -> rehearse -> switch.
        self.assertEqual(os.listdir(self.m.backups), [])
        calls = []

        def fake_copy(c, ad, owner_says_go=False, say=print, ssh_clients_ok=False, rollout_copy=False):
            calls.append(('copy', c.target_version, owner_says_go, ssh_clients_ok, rollout_copy))
            copy_dir = self.m.path(f'backups/t3-copy-20261221T000000Z-{fx.LIVE}')
            os.makedirs(os.path.join(copy_dir, 'userdata'), exist_ok=True)
            if rollout_copy:
                with open(os.path.join(copy_dir, coldcopy.ROLLOUT_COPY_MARK), 'w') as f:
                    f.write('r1')
            with open(os.path.join(copy_dir, 'manifest.json'), 'w', encoding='utf-8') as f:
                json.dump({'manifestVersion': coldcopy.MANIFEST_VERSION, 'complete': True,
                           'createdAt': '20261221T000000Z', 'runId': 'r1', 'home': c.home,
                           'liveVersion': fx.LIVE, 'bytes': 0, 'files': []}, f)
            return {'copy': copy_dir}

        def fake_rehearse(c, copy_dir, port, say=print):
            calls.append(('rehearse', c.target_version, copy_dir))
            sha_newer = live.staged_build(c.stage_dir, c.target_version)[1]
            self.rehearsed(targetVersion=c.target_version, targetSha256=sha_newer)
            return {'fromVersion': fx.LIVE, 'targetVersion': c.target_version}

        def fake_switch(c, ad, owner_says_go=False, say=print, ssh_clients_ok=False):
            calls.append(('switch', c.target_version, owner_says_go, ssh_clients_ok))
            return {'verified': c.target_version}

        with mock.patch.object(coldcopy, 'run_copy', side_effect=fake_copy), \
             mock.patch.object(rehearse, 'run_rehearse', side_effect=fake_rehearse), \
             mock.patch.object(switch, 'run_switch', side_effect=fake_switch):
            out = switch.run_rollout(cfg, self.adapter, owner_says_go=False, say=lambda *_: None,
                                     ssh_clients_ok=False)
        self.assertEqual(out, {'verified': newer})
        self.assertEqual([c[0] for c in calls], ['copy', 'rehearse', 'switch'])
        # Run again when rehearsal already passed: skips copy and rehearse, calls switch directly.
        calls.clear()
        with mock.patch.object(coldcopy, 'run_copy', side_effect=fake_copy), \
             mock.patch.object(rehearse, 'run_rehearse', side_effect=fake_rehearse), \
             mock.patch.object(switch, 'run_switch', side_effect=fake_switch):
            out = switch.run_rollout(cfg, self.adapter, owner_says_go=True, say=lambda *_: None,
                                     ssh_clients_ok=True)
        self.assertEqual(out, {'verified': newer})
        self.assertEqual(calls, [('switch', newer, True, True)])

    def test_rollout_skips_rehearsal_when_built_in_migrations_are_identical(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        newer = '0.2.0-nightly.20261221.9999.fork.4'
        cfg = config.load().with_target(newer)
        self.m.stage_release(newer)
        report_no_pending = {**self.before, 'version': newer,
                             'database': {**self.before['database'], 'pendingMigrations': []}}
        self.m.set_report(report_no_pending)
        said, calls = [], []
        same_migs = {'head': 167, 'ids': list(range(1, 168))}
        with mock.patch.object(live, 'build_migrations', return_value=same_migs), \
             mock.patch.object(coldcopy, 'run_copy', side_effect=lambda *a, **k: calls.append('copy')), \
             mock.patch.object(rehearse, 'run_rehearse', side_effect=lambda *a, **k: calls.append('rehearse')), \
             mock.patch.object(switch, 'run_switch', side_effect=lambda *a, **k: (calls.append('switch'), {'verified': newer})[1]):
            out = switch.run_rollout(cfg, self.adapter, owner_says_go=True, say=said.append)
        self.assertEqual(out, {'verified': newer})
        self.assertEqual(calls, ['switch'], 'identical built-in migrations skip both copy and rehearse')
        self.assertTrue(any('skipping rehearsal' in line and 'identical built-in migrations' in line for line in said),
                        said)
        # Switch itself also accepts skipping rehearsal when built-in migrations match, and refuses when they differ.
        self.m.set_report(report_no_pending)
        diff_side = [{'head': 167, 'ids': list(range(1, 168))}, {'head': 168, 'ids': list(range(1, 169))}]
        with mock.patch.object(live, 'build_migrations', side_effect=diff_side):
            with self.assertRaises(journal.Refused):
                switch.run_switch(cfg, self.adapter, owner_says_go=True, say=lambda *_: None)

    def test_rollout_checks_space_before_copy_and_removes_own_copy_on_failure(self):
        self.configure(releaseBaseUrl='https://releases.example.test/download')
        newer = '0.2.0-nightly.20261221.9999.fork.4'
        cfg = config.load().with_target(newer)
        self.m.stage_release(newer)
        self.m.set_report({**self.before, 'version': newer})
        # Upfront space check refuses BEFORE any copy or T3 stop.
        calls = []
        with mock.patch.object(switch, '_rollout_space_check',
                               side_effect=journal.Refused('needs 99999 MB for rollout; nothing was changed')), \
             mock.patch.object(coldcopy, 'run_copy', side_effect=lambda *a, **k: calls.append('copy')):
            with self.assertRaises(journal.Refused) as cm:
                switch.run_rollout(cfg, self.adapter, owner_says_go=True, say=lambda *_: None)
        self.assertIn('needs 99999 MB', str(cm.exception))
        self.assertEqual(calls, [], 'copy must not start when upfront space check refuses')

        # When rehearsal fails after rollout took its own copy, both the copy and t3-rehearsal are removed.
        created = []

        def make_rollout_copy(c, ad, owner_says_go=False, say=print, ssh_clients_ok=False, rollout_copy=False):
            copy_dir = self.m.path(f'backups/t3-copy-20261221T141042Z-{fx.LIVE}')
            os.makedirs(os.path.join(copy_dir, 'userdata'), exist_ok=True)
            with open(os.path.join(copy_dir, 'userdata', 'statev2.sqlite'), 'wb') as f:
                f.write(b'db')
            if rollout_copy:
                with open(os.path.join(copy_dir, coldcopy.ROLLOUT_COPY_MARK), 'w') as f:
                    f.write('r-fail')
            with open(os.path.join(copy_dir, 'manifest.json'), 'w') as f:
                json.dump({'manifestVersion': coldcopy.MANIFEST_VERSION, 'complete': True,
                           'createdAt': '20261221T141042Z', 'runId': 'r-fail', 'home': c.home,
                           'liveVersion': fx.LIVE, 'bytes': 2, 'files': []}, f)
            created.append(copy_dir)
            return {'copy': copy_dir}

        def failing_rehearse(c, copy_dir, port, say=print):
            self.m.write(f'backups/{rehearse.REHEARSAL}/{rehearse.MARK}', '{}')
            self.m.write(f'backups/{rehearse.REHEARSAL}/home/userdata/statev2.sqlite', b'clone')
            raise rehearse.Failed('boom')

        with mock.patch.object(coldcopy, 'run_copy', side_effect=make_rollout_copy), \
             mock.patch.object(rehearse, 'run_rehearse', side_effect=failing_rehearse):
            with self.assertRaises(rehearse.Failed):
                switch.run_rollout(cfg, self.adapter, owner_says_go=True, say=lambda *_: None)
        self.assertEqual(len(created), 1)
        self.assertFalse(os.path.lexists(created[0]), 'failed rollout removes its own rehearsal copy')
        self.assertFalse(os.path.lexists(self.m.path(f'backups/{rehearse.REHEARSAL}')),
                         'failed rollout removes rehearsal scratch')

    def test_rollout_here_refuses_outside_rollout_unit(self):
        cfg = config.load()
        err = io.StringIO()
        self.adapter.own = 'user.slice'
        code = switch.main_rollout(cfg, self.adapter, True, False, err, err)
        self.assertEqual(code, 1)
        self.assertIn('rollout --here', err.getvalue())


class WayBack(SwitchBase):
    def test_a_fork_build_that_never_gets_ready_goes_back_with_w1(self):
        self.rehearsed()
        self.mode = 'never'
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('rolled back', str(cm.exception))
        run = self.assert_rolled_back()
        self.assertEqual(self.done('verify', run)[0], {'version': fx.LIVE, 'pid': self.server()['pid'],
                                                       'marker': 'removed',  # W1's: verified, its marker gone
                                                       # 0.1.9 takes no serving lock: the kit let go before the start
                                                       'handover': 'before the start (a build that takes no serving '
                                                                   'lock)'})
        self.assertEqual(self.done('runtime', run)[0]['putBack'], True)  # the update pruned it: put back from kept
        self.assertEqual(run['end']['result'], 'failed')  # the owner looks, then settles
        self.assertEqual(self.names(run=run)[-7:], ['stop-service', 'restore', 'update', 'verify', 'links',
                                                    'rolled-back', 'post-hooks'])
        # the switch moved the user's t3 to the target; W1 moves it back to the build it runs
        self.assertEqual(os.path.realpath(self.link), self.m.path(f'home/runtime/versions/{fx.LIVE}/t3'))

    def filled_by_the_update(self, short):
        """A disk far below the floor once the update ran, `short` bytes too small for what W1 then writes: free() of
        coldcopy for a disk that holds the home's files and runtimes. The target never gets ready; its service runs."""
        self.configure(freeFloorMb=4096)
        self.rehearsed()
        self.mode, self.short, size = 'never', short, []
        data, versions = self.m.path('home/userdata'), self.m.path('home/runtime/versions')

        def used():
            return space.tree_bytes(versions) + sum(
                os.lstat(os.path.join(data, n)).st_size for n in os.listdir(data)
                if os.path.isfile(os.path.join(data, n)) and not n.startswith((coldcopy.OWNER_LOCK,
                                                                               'server-runtime')))

        def free(_path):
            if not any(c[1] == 'update' for c in self.t3_calls):
                return 1 << 40
            if not size:
                files = coldcopy.read_manifest(self.copied())['files']
                size.append(used() + space.RUNNING_MARGIN + space.old_runtime(config.load(), fx.LIVE) + sum(
                    f['bytes'] for f in files if f['path'] in coldcopy.ROLLBACK_FILES) + sum(
                    os.path.getsize(os.path.join(data, n))
                    for n in coldcopy._replaced(data, coldcopy.DEFAULT_RESTORE)))
            return size[0] - used() - self.short
        self.enterContext(mock.patch.object(coldcopy, '_free_bytes', free))
        self.enterContext(mock.patch.object(coldcopy, 'supports_reflink', return_value=False))

    def copied(self):
        return back.copies(config.load())[0][0]

    def test_the_way_back_may_use_the_reserve_once_t3_is_down(self):
        self.filled_by_the_update(short=0)
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('rolled back', str(cm.exception))
        self.assert_rolled_back()

    def test_a_way_back_one_byte_short_leaves_the_target_running_and_by_hand_it_needs_no_more(self):
        self.filled_by_the_update(short=1)
        with self.assertRaisesRegex(RuntimeError, 'putting T3 back failed.* margin 768 MB'):
            self.switch()
        at = coldcopy.read_manifest(self.copied())['createdAt']

        def by_hand():
            return back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at, say=self.said.append)
        again = f'`t3-golive back --way w1 --lose-work-since {at}`'
        for self.short, step in ((300 * coldcopy.MB, '; nothing was'),  # too little with T3 stopped too: no step
                                 (1, f', and that is free: stop T3 .* {again}')):
            with self.assertRaisesRegex(
                    journal.Refused, f'margin 768 MB.*; once T3 is stopped the same way back needs 512 MB there{step}'):
                by_hand()
        self.assertEqual(self.calls().count('stop'), 1)  # the switch's own
        self.assertTrue(self.adapter.service()['active'])
        self.short = 0
        self.assertEqual(by_hand()['version'], fx.LIVE)
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)

    def began_with_no_byte_to_spare(self, written):
        """A switch without migrations on a disk where clones work, with exactly the room its last look asks for. Then
        the final pass writes every block of the copy again, the kit `written` bytes more until W1 looks, and one more
        step of the margin until restore() does. The target never gets ready; its service runs."""
        self.configure(freeFloorMb=100)
        self.rehearsed(migrations=[])
        self.m.set_report(self.after)
        self.mode, self.taken, self.size = 'never', 0, None
        data, versions = self.m.path('home/userdata'), self.m.path('home/runtime/versions')
        self.m.write(f'home/userdata/{live.DATABASE}', b'A' * 4 * coldcopy.MB)
        self.db_before = sha(self.m.path(f'home/userdata/{live.DATABASE}'))
        look, finish, w1 = switch._room_gone, coldcopy.finish_copy, back.restore_and_downgrade

        def used():
            return self.taken + space.tree_bytes(versions) + sum(
                e.stat().st_size for e in os.scandir(data)
                if e.is_file() and not e.name.startswith(coldcopy.OWNER_LOCK))

        def last_look(*args):
            low, high = used(), 1 << 40
            while low < high:
                self.size = (low + high) // 2
                low, high = (low, self.size) if look(*args) is None else (self.size + 1, high)
            self.size = low
            return look(*args)

        def final_pass(*args):
            got = finish(*args)
            self.taken += got[1]
            return got

        def way_back(run, cfg, adapter, *args, **kw):
            self.m.write(f'home/userdata/{live.DATABASE}', b'B' * 4 * coldcopy.MB)  # the target's, as large as before
            self.taken += written
            stop = adapter.stop

            def stopping():
                self.taken += 255 * coldcopy.MB * adapter.service()['active']
                stop()
            with mock.patch.object(adapter, 'stop', stopping):
                return w1(run, cfg, adapter, *args, **kw)
        for module, name, value in (
                (coldcopy, '_free_bytes', lambda _: 1 << 50 if self.size is None else self.size - used()),
                (coldcopy, 'supports_reflink', lambda *_: True), (switch, '_room_gone', last_look),
                (coldcopy, 'finish_copy', final_pass), (back, 'restore_and_downgrade', way_back)):
            self.enterContext(mock.patch.object(module, name, value))

    def test_what_the_kit_writes_after_the_last_look_never_refuses_the_way_back(self):
        self.began_with_no_byte_to_spare(255 * coldcopy.MB)  # the last MB of the step: the fake target's own files
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('rolled back', str(cm.exception))
        self.assert_rolled_back()

    def test_a_way_back_refused_for_what_t3_wrote_goes_through_by_the_step_it_names(self):
        self.began_with_no_byte_to_spare(300 * coldcopy.MB)
        with self.assertRaisesRegex(RuntimeError, 'putting T3 back failed.*, and that is free: stop T3 '):
            self.switch()
        self.taken -= 300 * coldcopy.MB  # way_back adds it again
        self.adapter.stop()
        at = coldcopy.read_manifest(self.copied())['createdAt']
        self.assertEqual(back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at,
                                       say=self.said.append)['version'], fx.LIVE)
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)

    def test_a_server_that_dies_mid_verify_goes_back(self):
        self.rehearsed()
        real = switch._report

        def report_then_die(binary, home):
            got = real(binary, home)
            if got['database']['pendingMigrations'] == [] and self.m.server is not None:
                fx.kill(self.m.server)
            return got
        with mock.patch.object(switch, '_report', side_effect=report_then_die), self.assertRaises(RuntimeError):
            self.switch()
        self.assert_rolled_back()

    def test_an_installed_target_that_is_not_the_rehearsed_build_goes_back(self):
        self.rehearsed()
        self.tamper = True
        began = time.monotonic()
        with mock.patch.object(switch, 'MIN_LIMIT', 60), self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertLess(time.monotonic() - began, 30)  # the real clock: verify fails at once, no polling to the limit
        self.assertIn('not the rehearsed build', str(cm.exception))
        self.assert_rolled_back()

    def test_a_staged_folder_changed_during_the_run_is_not_installed(self):
        self.rehearsed()
        real = coldcopy.finish_copy

        def change_then(*args):
            self.m.write(f'stage/{fx.TARGET}/lib/runtime.txt', 'changed')
            return real(*args)
        with mock.patch.object(coldcopy, 'finish_copy', change_then), self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('does not match its archive', str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)
        self.assertFalse(os.path.exists(self.m.path(f'home/runtime/versions/{fx.TARGET}')))

    def test_a_whole_other_build_staged_during_the_run_is_not_installed(self):
        self.rehearsed()  # the archive, SHA256SUMS and folder all replaced by another build: consistent, not rehearsed
        real = coldcopy.finish_copy
        t3 = self.m.path(f'stage/{fx.TARGET}/t3')

        def restage_then(*args):
            with open(t3, 'rb') as f:
                self.m.stage_release(fx.TARGET, files={'t3': f.read(), 'lib/runtime.txt': 'another build'})
            return real(*args)
        with mock.patch.object(coldcopy, 'finish_copy', restage_then), self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('changed since the rehearsal', str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)
        self.assertFalse(os.path.exists(self.m.path(f'home/runtime/versions/{fx.TARGET}')))

    def test_an_existing_target_folder_is_reused_when_it_is_the_build_else_set_aside(self):
        self.rehearsed()
        cfg = config.load()
        archive, target_sha = live.staged_archive(cfg.stage_dir, fx.TARGET)[0], live.staged_build(cfg.stage_dir,
                                                                                                 fx.TARGET)[1]
        self.m.write(f'home/runtime/versions/{fx.TARGET}/t3', b'other')  # no .install-complete: not the build
        self.m.write(f'home/runtime/versions/{switch.INSTALL}{fx.TARGET}/left', 'an install that was stopped')
        with journal.run(cfg.state_dir, 'switch') as run:
            with run.step('install-target') as facts:
                facts.update(switch._install_target(run, cfg, archive, target_sha))
            self.assertTrue(facts['installed'])
            self.assertEqual(sha(os.path.join(facts['setAside'], 't3')), hashlib.sha256(b'other').hexdigest())
            self.assertFalse(os.path.exists(self.m.path(f'home/runtime/versions/{switch.INSTALL}{fx.TARGET}')))
            self.assertEqual(switch._identity(cfg, archive, target_sha), [])
            with run.step('install-target') as again:
                again.update(switch._install_target(run, cfg, archive, target_sha))
            self.assertEqual(again, {'runtime': keptruntime.runtime_dir(cfg.home, fx.TARGET), 'installed': False,
                                     'runtimeSha256': facts['runtimeSha256']})
            with self.assertRaises(RuntimeError):
                switch._install_target(run, cfg, archive, target_sha)  # outside a step

    def test_a_server_that_changed_during_the_stop_is_started_again_without_a_copy(self):
        self.rehearsed()
        with mock.patch.object(coldcopy, '_same_after_stop', side_effect=RuntimeError('changed while stopping')):
            with self.assertRaises(RuntimeError):
                self.switch()
        self.assertNotIn('cold-copy', self.names('started'))
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)

    def test_a_stopped_home_with_unknown_counts_starts_the_old_build_again(self):
        self.rehearsed()
        blind = {**self.before, 'database': {**self.before['database'], 'counts': {}}}
        self.adapter.on['stop'] = lambda: self.m.set_report(blind)
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('gave no counts', str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.calls()[-2:], ['start', 'post'])

    def test_a_stopped_home_with_a_feature_on_or_other_migrations_starts_the_old_build_again(self):
        for i, (change, words) in enumerate((
                ({'fork': {**self.before['fork'], 'featuresOn': ['waitFor']}}, 'waitFor: off at the check, on now'),
                ({'database': {**self.before['database'], 'pendingMigrations': [82]}}, 'migrations'))):
            with self.subTest(words), mock.patch.object(coldcopy, '_stamp', return_value=f'2099010{i + 1}T000000Z'):
                if journal.unfinished(self.m.state):
                    journal.settle(self.m.state, 'test: put right')
                self.m.set_report(self.before)
                self.rehearsed()
                self.adapter.on['stop'] = lambda: self.m.set_report({**self.before, **change})
                with self.assertRaises(RuntimeError) as cm:
                    self.switch()
                self.assertIn(words, str(cm.exception))
                self.assertNotIn('update', self.names('started'))
                self.assertEqual(self.server()['version'], fx.LIVE)

    def test_extras_are_read_back(self):
        self.rehearsed()
        real = switch._copy_extras

        def then_spoil(cfg, unit_path, dest, deadline):
            entries = real(cfg, unit_path, dest, deadline)
            with open(os.path.join(dest, 'extra', 'runtime', 'service-state.json'), 'a') as f:
                f.write(' ')
            return entries
        with mock.patch.object(switch, '_copy_extras', then_spoil), self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('read-back', str(cm.exception))
        self.assertNotIn('update', self.names('started'))

    def test_an_old_build_preflight_that_is_not_ready_starts_t3_again_without_an_update(self):
        self.rehearsed()
        self.preflight = 'blocked'
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('blocked', str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.calls()[-2:], ['start', 'post'])

    def test_a_failed_w1_leaves_t3_stopped_and_disabled_once_and_status_names_it(self):
        self.rehearsed()
        self.mode = 'never'
        self.m.write('update.code', '1')  # the stub's downgrade fails
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        text = ' '.join([str(cm.exception), *getattr(cm.exception, '__notes__', ())])
        self.assertIn('putting T3 back failed', text)
        self.assertIn('no post hook ran', text)
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertTrue(switch.w1_holds(run['steps']))
        self.assertFalse(self.adapter.service()['active'])
        self.assertFalse(self.adapter.service()['enabled'])
        self.assertNotIn('post', self.calls())
        self.assertEqual(len(self.downgrades()), 1)
        # The guard does not run W1 again; status says the way back stopped T3 and what to run.
        n = len(self.calls())
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'], wait=True)))
        self.assertEqual(len(self.calls()), n)
        self.assertEqual(len(self.downgrades()), 1)
        code, lines = back.status(config.load(), self.adapter)
        self.assertEqual(code, 1)
        self.assertIn('T3 is DOWN', lines[0])
        self.assertIn('W1 stopped T3', '\n'.join(lines))
        self.assertIn('t3-golive back --way w1', '\n'.join(lines))
        # A rerun of the same back by hand finishes it (#397's W1 contract).
        os.unlink(self.m.path('update.code'))
        copy, at = self.copy_at(run)
        got = back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at, say=self.said.append)
        self.assertEqual(got['version'], fx.LIVE)
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertEqual(self.calls()[-1], 'post')
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual(self.started_data('plan')['copy'], copy)

    def test_w2_follows_a_switch_whose_automatic_w1_got_past_its_update_and_is_stuck_on_its_verify(self):
        self.rehearsed()
        self.mode = 'never'
        self.m.write('never-starts', fx.LIVE)  # the old build does not come up on the restored home
        with mock.patch.object(coldcopy, 'START_WAIT', 0.3), self.assertRaises(RuntimeError) as cm:
            self.switch()
        text = ' '.join([str(cm.exception), *getattr(cm.exception, '__notes__', ())])
        self.assertIn('putting T3 back failed', text)
        self.assertIn('did not come back', text)
        self.assertIn('if its verify then fails again, `t3-golive back --way w2` or `--way w3` may follow it', text)
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertEqual(self.names('started', run)[-3:], ['update', 'verify', 'verify-failed'])  # W1's own
        with mock.patch.object(coldcopy, 'START_WAIT', 0.3):
            self.assertIn('nothing to do', ' '.join(self.guard(run['id'], wait=True)))
        self.assert_w2_follows_the_stuck_w1(run)

    def test_an_archive_restaged_after_the_install_does_not_fail_a_good_target(self):
        self.rehearsed()
        real = switch._update
        t3 = self.m.path(f'stage/{fx.TARGET}/t3')

        def restage_then(*args):
            with open(t3, 'rb') as f:
                self.m.stage_release(fx.TARGET, files={'t3': f.read(), 'lib/runtime.txt': 'another build'})
            return real(*args)
        with mock.patch.object(switch, '_update', restage_then):
            self.assertEqual(self.switch()['verified'], fx.TARGET)

    def test_a_home_folder_of_another_build_restaged_mid_run_is_never_reused(self):
        self.rehearsed()  # the stage and the home's target folder both become one other, consistent build
        real = coldcopy.finish_copy
        t3 = self.m.path(f'stage/{fx.TARGET}/t3')

        def restage_then(*args):
            with open(t3, 'rb') as f:
                self.m.stage_release(fx.TARGET, files={'t3': f.read(), 'lib/runtime.txt': 'another build'})
            dest = self.m.path(f'home/runtime/versions/{fx.TARGET}')
            shutil.copytree(self.m.path(f'stage/{fx.TARGET}'), dest)
            with open(os.path.join(dest, '.install-complete'), 'w') as f:
                f.write(fx.TARGET)
            return real(*args)
        with mock.patch.object(coldcopy, 'finish_copy', restage_then), self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('changed since the rehearsal', str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)

    def test_before_runs_the_installed_target_never_the_stage(self):
        self.rehearsed()
        real, ran = switch._report, []
        stage_t3 = self.m.path(f'stage/{fx.TARGET}/t3')
        copy = coldcopy.finish_copy

        def report(binary, home):
            ran.append(binary)
            return real(binary, home)

        def change_stage_then(*args):
            with open(stage_t3, 'ab') as f:
                f.write(b'changed after the checks')
            return copy(*args)
        with mock.patch.object(switch, '_report', report), \
                mock.patch.object(coldcopy, 'finish_copy', change_stage_then), self.assertRaises(RuntimeError):
            self.switch()
        self.assertNotIn(stage_t3, ran)
        self.assertNotIn('before', self.names('started'))  # install-target refused the changed stage first
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)
        journal.settle(self.m.state, 'test: put right')
        with open(SLEEP, 'rb') as f:
            self.m.stage_release(fx.TARGET, files={'t3': f.read(), 'lib/runtime.txt': 'runtime data'})
        self.rehearsed()
        ran.clear()
        with mock.patch.object(switch, '_report', report), \
                mock.patch.object(coldcopy, '_stamp', return_value='20990102T000000Z'):  # its own copy name
            self.switch()
        self.assertEqual(ran[0], keptruntime.home_t3(self.m.home, fx.TARGET))
        self.assertNotIn(stage_t3, ran)

    def test_the_way_back_downgrade_runs_with_a_fixed_environment(self):
        self.rehearsed()
        self.mode = 'never'
        env_log = self.m.path('downgrade-env.txt')
        wrapper = self.m.write('bin/t3-env-stub', f'#!/bin/sh\n/usr/bin/env > {env_log}\nexec {back.T3_STUB} "$@"\n',
                               mode=0o755)
        with mock.patch.dict(os.environ, {'T3CODE_RELEASE_BASE_URL': 'http://elsewhere.invalid/', 'SOME_TOKEN': 'x'}), \
                mock.patch.object(back, 'T3_STUB', wrapper), self.assertRaises(RuntimeError):
            self.switch()
        with open(env_log, encoding='utf-8') as f:
            seen = f.read()
        self.assertNotIn('T3CODE_RELEASE_BASE_URL', seen)
        self.assertNotIn('SOME_TOKEN', seen)
        self.assertIn(f'HOME={self.m.root}', seen)
        self.assert_rolled_back()


class Guard(SwitchBase):
    def hold_lock_while(self, run_id, check_blocked):
        """The guard (as its timer runs it) starts while something else holds the kit's lock: it must wait."""
        out = {}
        with journal.lock(self.m.state, 'back', exclusive=True):
            t = threading.Thread(target=lambda: out.setdefault('did', self.guard(run_id)), daemon=True)
            t.start()
            time.sleep(0.3)
            self.assertTrue(t.is_alive(), 'the guard did not wait for the lock')
            check_blocked()
        t.join(30)
        self.assertFalse(t.is_alive())
        return out['did']

    def test_the_guard_waits_for_the_lock_then_acts_on_the_killed_run(self):
        self.rehearsed()
        run = self.kill_after('update', 'done')
        n = len(self.last_run()['steps'])
        did = self.hold_lock_while(run['id'], lambda: self.assertEqual(len(self.last_run()['steps']), n))
        self.assertIn('rolled back', ' '.join(did))
        self.assertEqual(self.last_run()['end']['result'], 'failed')
        self.assert_rolled_back()

    def test_a_pause_held_before_the_switch_stays_on_however_the_switch_ends(self):
        marker = pause.marker_path(self.m.state)
        os.makedirs(self.m.state, 0o700)
        pause.mark(self.m.state, pause.BY, 'a planned window')
        self.rehearsed()
        run = self.kill_after('update', 'done')
        self.assertEqual(self.started_data('pre-hooks', run), {'heldBefore': True})
        did = self.guard(run['id'])  # W1, then no post hook
        self.assertIn('stays on', did[-1])
        self.assert_rolled_back(post=False)
        journal.settle(self.m.state, 'looked at it')
        self.m.set_report(self.before)
        self.rehearsed()
        self.mode = 'never'  # the switch's own way back
        with mock.patch.object(coldcopy, '_stamp', return_value='20990101T000000Z'), self.assertRaises(RuntimeError):
            self.switch()
        self.assert_rolled_back(post=False)
        journal.settle(self.m.state, 'looked at it')
        self.m.set_report(self.before)
        self.rehearsed()
        self.mode = 'ok'
        with mock.patch.object(coldcopy, '_stamp', return_value='20990101T000001Z'):
            self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertNotIn('post', self.calls())
        self.assertTrue(os.path.exists(marker))

    def test_a_guard_timer_firing_into_a_running_back_waits_and_then_does_nothing(self):
        self.rehearsed()
        run = self.kill_after('update', 'done')
        _, at = self.copy_at(run)
        real, out = coldcopy.restore, {}

        def restore_with_a_guard_firing(*args, **kw):
            t = threading.Thread(target=lambda: out.setdefault('did', self.guard(run['id'])), daemon=True)
            t.start()
            out['thread'] = t
            time.sleep(0.3)
            self.assertTrue(t.is_alive(), 'the guard did not wait for the running back')
            return real(*args, **kw)
        with mock.patch.object(coldcopy, 'restore', restore_with_a_guard_firing):
            got = back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at, say=self.said.append)
        out['thread'].join(30)
        self.assertEqual(got['version'], fx.LIVE)
        self.assertIn('nothing to do', ' '.join(out['did']))
        self.assertEqual(len(self.downgrades()), 1)
        self.assertEqual(self.last_run()['command'], 'back')
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual(self.server()['version'], fx.LIVE)

    def test_killed_after_the_stop_before_the_copy_the_guard_starts_the_old_build(self):
        self.rehearsed()
        run = self.kill_after('stopping', 'done')
        self.guard(run['id'], wait=True)
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.calls()[-2:], ['start', 'post'])
        run = self.last_run()
        self.assertTrue(switch.final(run))
        self.assertEqual(run['end']['result'], 'failed')
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'])))

    def test_killed_before_the_stop_the_guard_finds_the_old_build_still_running(self):
        self.rehearsed()
        old = self.server()
        run = self.kill_after('stopping', 'started')
        self.guard(run['id'])
        self.assertEqual(self.server()['pid'], old['pid'])
        self.assertNotIn('start', self.calls())
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)
        self.assertTrue(switch.final(self.last_run()))

    def test_killed_before_or_mid_keep_nothing_live_changed_and_a_rerun_keeps_again(self):
        self.rehearsed()
        for phase in ('started', 'done'):
            with self.subTest(phase):
                if phase == 'started':  # mid-keep: the kit's own unfinished copy is left
                    real = keptruntime._copy_tree

                    def copy_then_die(src, dst, entries, verify=False):
                        real(src, dst, entries[:1], verify)
                        raise Killed('mid-keep')
                    with mock.patch.object(keptruntime, '_copy_tree', copy_then_die):
                        with self.assertRaises(Killed):
                            self.switch()
                    path = os.path.join(self.m.state, 'journal.jsonl')
                    with open(path, 'rb') as f:
                        lines = f.read().splitlines(keepends=True)
                    with open(path, 'wb') as f:
                        f.write(b''.join(lines[:-1]))
                else:
                    self.kill_after('keep-runtime', 'done')
                run = self.last_run()
                self.assertNotIn('stop', self.calls())
                self.assertEqual(self.server()['version'], fx.LIVE)
                self.assertIn('T3 was never stopped', ' '.join(self.guard(run['id'])))
                self.assertEqual(self.last_run()['end']['result'], 'failed')
                self.assertIsNone(journal.unfinished(self.m.state))  # nothing to settle: the next run keeps it again
        self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertEqual(keptruntime.check(config.load(), fx.LIVE)[0], keptruntime.kept_dir(config.load(), fx.LIVE))
        self.assertEqual([n for n in os.listdir(os.path.join(self.m.state, 'kept-runtimes'))
                          if n.startswith('.partial')], [])

    def test_killed_mid_copy_the_copy_stays_incomplete_and_the_guard_starts_the_old_build(self):
        self.rehearsed()
        run = self.kill_after('cold-copy', 'started')
        copy = self.started_data('stopping', run)['copy']
        self.guard(run['id'])
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertNotIn('update', self.names('started'))
        self.assertFalse(os.path.exists(os.path.join(copy, coldcopy.MANIFEST)))

    def test_killed_after_the_install_before_the_update_the_guard_starts_the_old_build(self):
        self.rehearsed()
        run = self.kill_after('install-target', 'done')
        self.guard(run['id'])
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)

    def test_killed_after_the_update_before_verify_the_guard_goes_back(self):
        self.rehearsed()
        run = self.kill_after('update', 'done')
        self.assertEqual(self.server()['version'], fx.TARGET)
        self.guard(run['id'])
        self.assertEqual(self.last_run()['end']['result'], 'failed')
        self.assert_rolled_back()

    def test_killed_mid_verify_the_guard_goes_back(self):
        self.rehearsed()
        self.mode = 'never'
        run = self.kill_after('verify', 'started')
        self.guard(run['id'])
        self.assert_rolled_back()

    def test_after_a_reboot_a_back_by_hand_finds_the_switch_copy_and_the_kept_runtime(self):
        # A reboot ends the guard and its timer. The journal still shows the switch unfinished: check refuses, and
        # `t3-golive back --way w1` by hand takes the switch's own copy and the kept old runtime.
        self.rehearsed()
        self.mode = 'never'
        run = self.kill_after('update', 'done')
        self.assertEqual(check.run_check(config.load(), self.adapter)[0], 1)
        copy, at = self.copy_at(run)
        w1 = back.ways(config.load(), self.adapter)['w1']
        self.assertTrue(w1['ok'], w1['why'])
        self.assertEqual((w1['copy'], w1['version']), (copy, fx.LIVE))
        self.assertEqual(w1['kept'], keptruntime.kept_dir(config.load(), fx.LIVE))
        with self.assertRaises(journal.Refused):
            back.run_back(config.load(), self.adapter, 'w1', say=self.said.append)  # W1 by hand needs the time
        got = back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at, say=self.said.append)
        self.assertEqual(got['version'], fx.LIVE)
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)
        self.assertEqual(self.done('runtime')[0]['putBack'], True)
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'])))

    def test_killed_mid_way_back_the_guard_does_not_redo_it_and_a_back_by_hand_finishes_it(self):
        self.rehearsed()
        self.mode = 'never'
        run = self.kill_after('restore', 'started')
        did = ' '.join(self.guard(run['id']))
        self.assertIn('not run again', did)
        self.assertIn('no post hook ran', did)
        self.assertNotIn('post', self.calls())
        self.assertEqual(self.downgrades(), [])
        self.assertFalse(self.adapter.service()['active'])
        self.assertFalse(self.adapter.service()['enabled'])
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertTrue(switch.w1_holds(run['steps']))
        _, at = self.copy_at(run)
        got = back.run_back(config.load(), self.adapter, 'w1', lose_work_since=at, say=self.said.append)
        self.assertEqual(got['version'], fx.LIVE)
        self.assertTrue(self.adapter.service()['enabled'])
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)
        self.assertEqual(self.calls()[-1], 'post')

    def test_killed_after_w1_planned_before_it_stopped_t3_the_guard_runs_w1(self):
        self.rehearsed()
        self.mode = 'never'
        run = self.kill_after('plan', 'done')
        self.assertNotIn('stop-service', self.names('started', run))
        self.guard(run['id'])
        self.assertEqual(len(self.downgrades()), 1)
        self.assert_rolled_back()

    def test_killed_after_w1_stopped_t3_a_second_guard_does_nothing(self):
        self.rehearsed()
        self.mode = 'never'
        run = self.kill_after('update', 'started', nth=2)  # W1's downgrade started; the kill came before it ran
        self.guard(run['id'])
        n = len(self.calls())
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'], wait=True)))
        self.assertEqual(len(self.calls()), n)
        self.assertFalse(self.adapter.service()['enabled'])

    def test_killed_after_verify_before_the_post_hooks_the_guard_runs_them(self):
        self.rehearsed()
        run = self.kill_after('verify', 'done')
        self.assertNotIn('post', self.calls())
        self.guard(run['id'])
        self.assertEqual(self.calls()[-1], 'post')
        self.assertEqual(self.server()['version'], fx.TARGET)
        self.assertNotIn('stop-service', self.names('started'))

    def test_a_journal_the_guard_cannot_read_fails_open(self):
        self.rehearsed()
        run = self.kill_after('stopping', 'done')
        with open(os.path.join(self.m.state, 'journal.jsonl'), 'ab') as f:
            f.write(b'not json\n{"also": "bad"}\n')
        did = self.guard(run['id'])
        self.assertIn('unreadable', ' '.join(did))
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.calls()[-1], 'post')

    def test_a_guard_for_another_run_does_nothing_even_when_the_last_run_needs_it(self):
        self.rehearsed()
        run = self.kill_after('update', 'done')
        self.assertIn('nothing to do', ' '.join(self.guard('some-other-run')))
        self.assertNotIn('plan', self.names('started'))
        self.guard(run['id'])
        self.assert_rolled_back()

    def test_a_guard_for_an_older_run_does_nothing(self):
        self.rehearsed()
        self.switch()
        self.assertIn('nothing to do', ' '.join(self.guard('some-older-run')))

    def test_a_missing_kept_runtime_or_copy_refuses_w1_and_leaves_the_target_running(self):
        for i, lose in enumerate(('kept', 'copy')):
            with self.subTest(lose):
                if journal.unfinished(self.m.state):
                    journal.settle(self.m.state, 'test: put right')
                self.m.t3_home(fx.LIVE)
                self.adapter._svc(ActiveState='active', MainPID=os.getpid(), UnitFileState='enabled')
                self.m.set_report(self.before)
                self.rehearsed()
                with mock.patch.object(coldcopy, '_stamp', return_value=f'2099010{i + 1}T000000Z'):
                    run = self.kill_after('update', 'done')
                if lose == 'kept':
                    shutil.rmtree(os.path.join(self.m.state, 'kept-runtimes'))
                else:
                    os.unlink(os.path.join(self.copy_at(run)[0], coldcopy.MANIFEST))
                did = ' '.join(self.guard(run['id']))
                self.assertIn('putting T3 back failed', did)
                self.assertIn('nothing was changed', did)
                self.assertEqual(self.server()['version'], fx.TARGET)
                self.assertNotIn('stop-service', self.names('started'))
                self.assertEqual(self.calls()[-1], 'post')
                self.assertEqual(self.last_run()['end']['result'], 'failed')

    def test_killed_after_w1_verified_before_rolled_back_the_guard_records_it_and_runs_the_post_hooks(self):
        self.rehearsed()
        self.mode = 'never'
        run = self.kill_after('verify', 'done')  # W1's verify: the forward one never got there
        self.assertIn('stop-service', self.names('started', run))
        did = ' '.join(self.guard(run['id']))
        self.assertIn('rolled back', did)
        self.assertNotIn('stays stopped', did)
        self.assertEqual(len(self.downgrades()), 1)
        self.assert_rolled_back()

    def test_killed_after_w1s_update_the_guards_verify_fails_and_w2_follows_it(self):
        self.rehearsed()
        self.mode = 'never'
        self.m.write('never-starts', fx.LIVE)
        run = self.kill_after('update', 'done', nth=2)  # the forward update, then W1's downgrade
        self.assertIn('restore', self.names('done', run))
        with mock.patch.object(coldcopy, 'START_WAIT', 0.3):
            did = ' '.join(self.guard(run['id']))
        self.assertIn('putting T3 back failed', did)
        self.assertIn('did not come back', did)
        self.assertIn('if its verify then fails again, `t3-golive back --way w2` or `--way w3` may follow it', did)
        self.assertIn('no post hook ran', did)
        self.assertEqual(len(self.downgrades()), 1)
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assert_w2_follows_the_stuck_w1(run)

    def reboot(self):
        with open(switch.BOOT_ID, 'w', encoding='utf-8') as f:
            f.write('boot-two\n')

    def test_a_guard_that_cannot_tell_the_boot_needs_lose_work_since_for_w1(self):
        # After a reboot, or with a journal written before the boot was kept, a running target may hold work done
        # since the copy: W1 only goes with the copy time given by hand, and a wrong time puts nothing back.
        for i, how in enumerate(('reboot', 'no boot in the journal')):
            with self.subTest(how):
                if i:
                    journal.settle(self.m.state, 'test: wrong time given')
                    self.m.t3_home(fx.LIVE)
                    self.adapter._svc(ActiveState='active', MainPID=os.getpid(), UnitFileState='enabled')
                    self.m.set_report(self.before)
                self.rehearsed()
                with mock.patch.object(coldcopy, '_stamp', return_value=f'2099010{i + 1}T000000Z'):
                    run = self.kill_after('update', 'done')
                if how == 'reboot':
                    self.reboot()
                else:  # an older journal line has no boot; rewrite the chain the way journal.py writes it
                    path = os.path.join(self.m.state, 'journal.jsonl')
                    with open(path, encoding='utf-8') as f:
                        rows = [json.loads(line) for line in f.read().splitlines()]
                    for row in rows:
                        if row.get('step') == 'guard' and row.get('phase') == 'done':
                            row['data'].pop('boot', None)
                    journal_rewrite(path, rows)
                n = len(self.calls())
                did = ' '.join(self.guard(run['id']))
                self.assertIn('--lose-work-since', did)
                self.assertEqual(self.calls()[n:], [])  # no W1, no post hook
                self.assertIsNone(self.last_run()['end'])  # still unfinished: status names it, the guard can rerun
                self.assertEqual(self.server()['version'], fx.TARGET)
                did = ' '.join(switch.guard(config.load(), self.adapter, run['id'], False, say=self.said.append,
                                            lose_work_since='20000101T000000Z'))
                self.assertIn('putting T3 back failed', did)
                self.assertEqual(self.downgrades(), [])
                self.assertEqual(journal.read(self.m.state)[0][-1]['end']['result'], 'failed')

    def test_the_guard_names_the_build_the_run_installed_not_the_machine_files(self):
        # `switch --target` installs another build than golive.targetVersion, and its guard runs without --target.
        self.rehearsed()
        run = self.kill_after('update', 'done')
        self.reboot()
        did = ' '.join(switch.guard(config.load().with_target('9.9.9'), self.adapter, run['id'], False,
                                    say=self.said.append))
        self.assertIn(f'so t3 {fx.TARGET} may have served work since', did)
        self.assertNotIn('9.9.9', did)

    def test_after_a_reboot_the_guard_with_the_copy_time_runs_w1(self):
        self.rehearsed()
        run = self.kill_after('update', 'done')
        self.reboot()
        _, at = self.copy_at(run)
        switch.guard(config.load(), self.adapter, run['id'], False, say=self.said.append, lose_work_since=at)
        run = self.last_run()
        self.assertEqual(self.started_data('plan', run)['automatic'], False)
        self.assertEqual(self.done('rolled-back', run)[-1]['result'], 'rolled back')
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.calls()[-1], 'post')

    def test_after_a_reboot_the_guard_still_starts_the_old_build_when_no_update_ran(self):
        self.rehearsed()
        run = self.kill_after('cold-copy', 'done')
        self.reboot()
        self.guard(run['id'])
        self.assertEqual(self.done('back-start')[0]['version'], fx.LIVE)
        self.assertEqual(self.calls()[-2:], ['start', 'post'])


class Barrier(fx.PreStopFailures, SwitchBase):
    """#886 S10: a live build with the update barrier is stopped once every run is paused, never at a quiet point."""
    BUSY = [{'threadId': 't1', 'title': 'Long build', 'why': 'tool call running: npm test', 'since': None}]

    update = SwitchBase.switch

    def setUp(self):
        super().setUp()
        self.barrier = fx.FakeBarrier(self.m)
        self.m.spawn_server(fx.LIVE)  # with the new listener
        self.configure(quietCommand=None, pauseWaitSeconds=1)
        patcher = mock.patch.multiple(barrier, POLL=0.01, LIFT_WAIT=0.2)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rehearsed()

    def own_calls(self):
        return [c for c in self.calls() if c != 'run_detached']

    def test_it_waits_for_the_busy_run_and_lifts_only_after_the_verify(self):
        looks = iter([self.BUSY])
        self.barrier.busy = lambda: next(looks, [])
        up = []
        self.adapter.on['stop'] = lambda: up.append(self.barrier.barrier['by'])
        with pause.hooks_lock(self.m.state):
            pause.mark(self.m.state, 't3-golive copy', 'previous', runId='earlier')
        self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertIsNone(pause.read(self.m.state))
        self.assertEqual(self.calls().count('post'), 1)
        self.assertEqual(self.own_calls(), ['raise', 'pre', 'stop', 'lift', 'post'])
        self.assertEqual(up, [f't3-golive {self.last_run()["id"]} switch'])
        names = self.names()
        self.assertLess(names.index('pre-copy'), names.index('barrier'))
        self.assertLess(names.index('verify'), names.index('barrier-lift'))
        self.assertIn('waiting for: "Long build" (tool call running: npm test)', self.said)
        n = len(self.calls())  # the same update again: nothing is paused or stopped
        self.assertEqual(self.switch()['nothing'], 'already-on-target')
        self.assertEqual(len(self.calls()), n)

    def test_a_run_that_never_pauses_is_named_and_nothing_is_cut(self):
        self.barrier.busy = lambda: self.BUSY
        said = self.refused('not every run paused within 1 s', '"Long build" (tool call running: npm test)',
                            '--owner-says-go', 'T3 was not stopped')
        self.assertNotIn('settle', said)
        self.assertEqual(self.own_calls(), ['raise', 'lift'])  # no hook ran
        self.barrier.busy = lambda: []
        with mock.patch.object(coldcopy, '_stamp', return_value='20990101T000000Z'):
            self.assertEqual(self.switch()['verified'], fx.TARGET)

    def test_a_run_busy_again_after_the_pre_hooks_is_not_cut(self):
        looks = iter([[], self.BUSY])  # paused; busy at the last look, which is not asked twice
        self.barrier.busy = lambda: next(looks, [])
        self.refused('not paused any more: "Long build"')
        self.assertEqual(self.own_calls(), ['raise', 'pre', 'post', 'lift'])

    def test_a_terminal_that_redraws_at_the_last_look_gets_one_more(self):
        self.barrier.only_in_use = True
        looks = iter([[], self.BUSY, self.BUSY])  # paused, then in use at both last looks: no third one
        self.barrier.busy = lambda: next(looks, [])
        self.refused('not paused any more: "Long build"')
        looks = iter([[], self.BUSY, []])
        with mock.patch.object(coldcopy, '_stamp', return_value='20990101T000000Z'):
            self.assertEqual(self.switch()['verified'], fx.TARGET)

    def test_the_owners_go_names_what_it_cuts_and_does_not_wait(self):
        self.barrier.busy = lambda: self.BUSY
        self.assertEqual(self.switch(owner_says_go=True)['verified'], fx.TARGET)
        self.assertIn('Long build', self.done('barrier')[0]['cut'])
        self.assertEqual(self.own_calls(), ['raise', 'pre', 'stop', 'lift', 'post'])

    def test_a_barrier_that_cannot_be_raised_or_is_anothers_refuses(self):
        self.barrier.raise_as('somebody else')
        self.refused('already up, raised by somebody else')
        self.assertEqual(self.barrier.barrier['by'], 'somebody else')  # never lifted for them
        self.barrier.barrier, self.barrier.refuse = None, 'work held by the last update has not all started yet'
        with mock.patch.object(coldcopy, '_stamp', return_value='20990101T000000Z'):
            self.refused('could not be raised: work held by the last update')

    def test_one_a_dead_run_left_up_is_raised_anew(self):
        self.barrier.raise_as('t3-golive an-old-run switch')
        self.switch()
        self.assertEqual(self.own_calls(), ['lift', 'raise', 'pre', 'stop', 'lift', 'post'])

    def killed_at(self, step, phase, runs):
        """A kill at any stage ends with the barrier down on a verified T3; the timer's guard does nothing twice."""
        run = self.kill_after(step, phase)
        self.guard(run['id'], wait=True)
        self.assertIsNone(self.barrier.barrier)
        self.assertEqual(self.server()['version'], runs)
        if step == 'barrier':
            self.assertIsNone(journal.unfinished(self.m.state))  # T3 untouched: nothing to settle
        calls = self.calls()
        self.guard(run['id'])
        self.assertEqual(self.calls(), calls)

    def test_killed_while_it_raises(self):
        self.killed_at('barrier', 'started', fx.LIVE)

    def test_killed_once_every_run_is_paused(self):
        self.killed_at('barrier', 'done', fx.LIVE)

    def test_killed_after_the_pre_hooks(self):
        self.killed_at('pre-hooks', 'done', fx.LIVE)

    def test_killed_while_t3_is_stopped(self):
        self.killed_at('cold-copy', 'started', fx.LIVE)

    def test_killed_after_the_install(self):
        self.killed_at('install-target', 'done', fx.LIVE)

    def test_killed_after_the_update(self):
        self.killed_at('update', 'done', fx.LIVE)

    def test_killed_after_the_verify(self):
        self.killed_at('verify', 'done', fx.TARGET)

    def test_killed_while_it_lifts(self):
        self.killed_at('barrier-lift', 'started', fx.TARGET)

    def test_killed_after_the_lift(self):
        self.killed_at('barrier-lift', 'done', fx.TARGET)

    def test_a_rollback_lifts_on_the_old_build(self):
        self.mode = 'never'
        with self.assertRaises(RuntimeError):
            self.switch()
        self.assertIsNone(self.barrier.barrier)
        names = self.names()
        self.assertLess(names.index('rolled-back'), names.index('barrier-lift'))
        self.assert_rolled_back()

    def test_a_way_back_that_stops_keeps_it_up_until_a_back_by_hand_ends_ok(self):
        self.mode = 'never'
        self.m.write('never-starts', fx.LIVE)
        with mock.patch.object(coldcopy, 'START_WAIT', 0.3), self.assertRaises(RuntimeError):
            self.switch()
        self.assertTrue(switch.w1_holds(self.last_run()['steps']))
        self.guard(self.last_run()['id'])
        self.assertIsNotNone(self.barrier.barrier)
        os.remove(self.m.path('never-starts'))
        self.adapter.start()
        back.run_back(config.load(), self.adapter, 'w1', say=self.said.append)
        self.assertIsNone(self.barrier.barrier)

    def test_a_lift_that_fails_is_told_and_the_guard_lifts_later(self):
        with mock.patch.object(barrier, 'release', return_value={'state': 'failed', 'why': 'no answer'}), \
                self.assertRaisesRegex(RuntimeError, 'could not be lifted: no answer'):
            self.switch()
        self.assertEqual(self.server()['version'], fx.TARGET)
        self.assertIsNotNone(self.barrier.barrier)
        self.guard(self.last_run()['id'])
        self.assertIsNone(self.barrier.barrier)

    def test_a_dead_guard_and_failed_post_hook_still_release_this_switch(self):
        self.m.write('post.code', '4')
        with mock.patch.object(coldcopy, '_guard_alive', return_value=False), \
                self.assertRaisesRegex(RuntimeError, 'guard .*not running.*post hook failed.*exited 4'):
            self.switch()
        self.assertEqual(self.own_calls(), ['raise', 'pre', 'post', 'lift'])
        self.assertIsNone(self.barrier.barrier)
        self.assertFalse(barrier.needs_lift(self.last_run()))
        self.assertEqual(self.last_run()['end']['result'], 'failed')

    def test_a_failed_marker_removal_and_lift_keep_the_refusal_and_allow_recovery(self):
        self.adapter.guard_alive = False
        with (
            mock.patch.object(pause, 'unmark', side_effect=OSError('cannot unlink marker')),
            mock.patch.object(barrier, 'release', side_effect=OSError('lift unavailable')) as lift,
            self.assertRaisesRegex(RuntimeError, 'guard .*not running.*cannot unlink marker.*lift unavailable'),
        ):
            self.switch()
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertRegex(run['end']['detail'], 'guard .*not running.*cannot unlink marker.*lift unavailable')
        self.assertTrue(barrier.needs_lift(run))
        self.assertIsNotNone(pause.read(self.m.state))
        self.assertEqual(lift.call_args.args[-1], run['id'])
        self.guard(run['id'])
        self.assertIsNone(self.barrier.barrier)
        self.assertIsNotNone(pause.read(self.m.state))
        self.assertNotIn('stop', self.calls())

    def test_a_press_cannot_force_an_update_after_an_inconclusive_status(self):
        env = {'T3CODE_UPDATE_TARGET_VERSION': fx.TARGET, 'T3CODE_UPDATE_ORIGIN': 'manual'}
        for code in (503, 404):
            out = io.StringIO()
            with self.subTest(code=code), mock.patch.object(self.barrier, 'answer', return_value=(code, None)):
                self.assertEqual(switch.update_request(config.load(), self.adapter, env, out, out), 1, out.getvalue())
                self.assertIn(f'HTTP {code}', out.getvalue())
        self.assertNotIn('run_detached', self.calls())
        self.barrier.busy = lambda: self.BUSY
        self.refused('not every run paused')
        self.assertEqual(self.own_calls(), ['raise', 'lift'])

    def test_a_press_of_update_uses_the_barrier_too(self):
        for origin in ('manual', 'automatic'):
            out = io.StringIO()
            env = {'T3CODE_UPDATE_TARGET_VERSION': fx.TARGET, 'T3CODE_UPDATE_ORIGIN': origin}
            self.assertEqual(switch.update_request(config.load(), self.adapter, env, out, out), 0, out.getvalue())
            argv = [c for c in self.m.calls('fake-adapter-calls.jsonl') if c[0] == 'run_detached'][-1][2]
            self.assertNotIn('--owner-says-go', argv)
            self.assertEqual('--automatic' in argv, origin == 'automatic')

    def automatic(self):
        said, cfg = [], config.load()
        with switch.rollout_lock(cfg.state_dir):
            return switch._until_paused(cfg, self.adapter, True, lambda: switch.run_switch(
                cfg, self.adapter, say=said.append), said.append), said

    def test_only_an_automatic_update_says_so_when_it_raises_the_barrier(self):
        """T3 refuses that raise for an hour after a person's "Not now", and never one a person asked for."""
        seen = []
        for automatic in (False, True):
            with mock.patch.object(switch, 'run_switch',
                                   lambda cfg, *a, **k: seen.append(cfg.automatic) or {'verified': 'x'}), \
                    mock.patch.object(self.adapter, 'own_unit', lambda: 't3-golive-switch-20261228t000000z.service',
                                      create=True):
                out = io.StringIO()
                self.assertEqual(switch.main_switch(config.load(), self.adapter, True, False, out, out,
                                                    automatic=automatic), 0, out.getvalue())
        self.assertEqual(seen, [False, True])
        self.barrier.refuse = 'a person put automatic updates off until 2026-12-28T04:00:00.000Z'
        with self.assertRaisesRegex(journal.Refused, 'put automatic updates off'):
            switch.run_switch(config.load().with_automatic(True), self.adapter, say=lambda line: None)
        self.barrier.refuse = None
        self.switch()
        self.assertEqual([body.get('automatic') for body in self.barrier.raised], [True, None])

    def test_an_automatic_update_tries_again_when_the_call_it_named_ends(self):
        self.barrier.busy = lambda: self.BUSY
        asked, answers = [], iter([False, False, True])

        def ended(body):
            asked.append(body)
            self.assertIsNone(self.barrier.barrier)  # everyone works on while it waits
            done = next(answers)
            if done:
                self.barrier.busy = lambda: []
            return done
        self.barrier.ended = ended
        result, said = self.automatic()
        self.assertEqual(result['verified'], fx.TARGET)
        self.assertEqual(self.own_calls(),
                         ['raise', 'lift', 'ended', 'ended', 'ended', 'raise', 'pre', 'stop', 'lift', 'post'])
        self.assertEqual({tuple(a['threadIds']) for a in asked}, {('t1',)})
        self.assertIn('Long build', next(line for line in said if 'Trying again' in line))

    def test_a_terminal_t3_cannot_judge_ends_the_automatic_update_at_once(self):
        unknown = 'T3 cannot tell whether the terminal "Terminal 1" in thread "Build" is idle: close it, or update by hand'
        self.barrier.cannot_tell = unknown
        with mock.patch.object(barrier, 'POLL', 60), \
                self.assertRaisesRegex(journal.Refused, 'Terminal 1.*close it, or update by hand.*not stopped') as e:
            self.automatic()
        self.assertNotIsInstance(e.exception, barrier.StillBusy)
        self.assertEqual(self.own_calls(), ['raise', 'lift'])
        self.assertIsNone(self.barrier.barrier)
        # It broke while the run waited for the work it named: no second raise either.
        self.barrier.cannot_tell, self.barrier.busy = None, lambda: self.BUSY
        self.barrier.ended = lambda body: unknown
        with self.assertRaisesRegex(journal.Refused, 'Terminal 1.*close it, or update by hand'):
            self.automatic()
        self.assertEqual(self.own_calls(), ['raise', 'lift', 'raise', 'lift', 'ended'])

    def test_without_the_question_the_automatic_update_refuses_as_before(self):
        self.barrier.busy = lambda: self.BUSY  # a live build older than the question
        with self.assertRaisesRegex(barrier.StillBusy, 'not every run paused within 1 s'):
            self.automatic()
        self.assertEqual(self.own_calls(), ['raise', 'lift'])

    def test_a_press_takes_over_an_automatic_update_that_waits_for_a_call(self):
        self.barrier.busy = lambda: self.BUSY
        self.barrier.ended = lambda body: time.sleep(0.05) or False
        box = []

        def run():
            try:
                self.automatic()
            except Exception as e:
                box.append(e)
        with mock.patch.object(switch, 'TAKEOVER_LOOK', 0.02):
            waiting = threading.Thread(target=run)
            waiting.start()
            end = time.monotonic() + 20
            while coldcopy.quiet_wait_holder(self.m.state) is None and time.monotonic() < end:
                time.sleep(0.02)
            out = io.StringIO()
            env = {'T3CODE_UPDATE_TARGET_VERSION': fx.TARGET, 'T3CODE_UPDATE_ORIGIN': 'automatic'}
            self.assertEqual(switch.update_request(config.load(), self.adapter, env, out, out), 1)  # one at a time
            env['T3CODE_UPDATE_ORIGIN'] = 'manual'
            self.assertEqual(switch.update_request(config.load(), self.adapter, env, out, out), 0, out.getvalue())
            waiting.join(20)
        self.assertIsInstance(box[0], coldcopy.QuietSuperseded)

    def test_a_build_that_went_back_is_not_asked_for_again_on_its_own(self):
        run = {'id': 'r1', 'command': 'switch', 'began': 'x', 'pid': 1, 'end': {'result': 'failed'}, 'settled': None,
               'steps': [{'step': 'update', 'phase': 'started', 'data': {'version': fx.TARGET}}]}
        out = io.StringIO()
        env = {'T3CODE_UPDATE_TARGET_VERSION': fx.TARGET, 'T3CODE_UPDATE_ORIGIN': 'automatic'}
        with mock.patch.object(journal, 'read', return_value=([run], None)), \
                mock.patch.object(journal, 'describe', return_value='a switch'):
            self.assertEqual(switch.update_request(config.load(), self.adapter, env, out, out), 1)
        self.assertIn('went back here', out.getvalue())
        self.assertEqual(self.own_calls(), [])


class Interrupts(SwitchBase):
    """A Ctrl-C (SIGINT), SIGTERM or SIGHUP from the guard step on never ends the run half-way.
    The run notes it, stops at the next step and puts T3 back itself (or finishes its way back first). Python's
    default SIGTERM and SIGHUP end the process; here they raise Killed instead (the test runner must live), so a run
    that does not handle them fails these tests the same way."""

    def setUp(self):
        super().setUp()
        for sig in (signal.SIGTERM, signal.SIGHUP):
            old = signal.signal(sig, self.die)
            self.addCleanup(signal.signal, sig, old)

    @staticmethod
    def die(signum, frame):
        raise Killed(signal.Signals(signum).name)

    def interrupted(self, sig, patcher):
        """Run the switch with `patcher` sending `sig` to this process; the run must end by itself (never Killed,
        never a KeyboardInterrupt) with T3 put back, and say which signal stopped it."""
        with patcher:
            try:
                self.switch()
            except RuntimeError as e:
                error = ' '.join([str(e), *getattr(e, '__notes__', ())])
            except journal.Refused as e:
                error = str(e)
            except (KeyboardInterrupt, Killed) as e:
                self.fail(f'the run ended half-way on {type(e).__name__}; T3: {self.adapter.service()}')
            else:
                self.fail('an interrupted switch ended ok')
        self.assertIn(signal.Signals(sig).name, error)
        run = self.last_run()
        self.assertEqual(run['end']['result'], 'failed')
        self.assertTrue(switch.final(run))
        return run, error

    def send(self, sig):
        os.kill(os.getpid(), sig)

    def at_copy(self, sig):
        real = coldcopy.finish_copy

        def copy(*args):
            self.send(sig)
            return real(*args)
        return mock.patch.object(coldcopy, 'finish_copy', copy)

    def after_step(self, sig, step, phase='done'):
        real = journal.Run._append

        def append(run, event, **fields):
            real(run, event, **fields)
            if event == 'step' and (fields.get('step'), fields.get('phase')) == (step, phase):
                self.send(sig)
        return mock.patch.object(journal.Run, '_append', append)

    def check_started_again(self, run):
        self.assertEqual(self.done('back-start', run)[0]['version'], fx.LIVE)
        self.assertNotIn('update', self.names('started', run))
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(self.calls()[-2:], ['start', 'post'])
        self.assertIn('nothing to do', ' '.join(self.guard(run['id'])))

    def test_sigint_during_the_copy_starts_the_old_build_again(self):
        self.rehearsed()
        run, _ = self.interrupted(signal.SIGINT, self.at_copy(signal.SIGINT))
        self.assertEqual(self.done('cold-copy', run)[0]['bytes'] > 0, True)  # the copy itself was not cut
        self.check_started_again(run)

    def test_sigterm_during_the_copy_starts_the_old_build_again(self):
        self.rehearsed()
        run, _ = self.interrupted(signal.SIGTERM, self.at_copy(signal.SIGTERM))
        self.check_started_again(run)

    def test_sigint_after_the_update_goes_back_with_w1(self):
        self.rehearsed()
        run, _ = self.interrupted(signal.SIGINT, self.after_step(signal.SIGINT, 'update'))
        self.assertNotIn('verify', [s for s, p in self.steps(run)[:self.steps(run).index(('plan', 'started'))]])
        self.assert_rolled_back(run)

    def test_sigterm_after_the_update_goes_back_with_w1(self):
        self.rehearsed()
        run, _ = self.interrupted(signal.SIGTERM, self.after_step(signal.SIGTERM, 'update'))
        self.assert_rolled_back(run)

    def test_sigint_mid_verify_goes_back_with_w1_at_once(self):
        self.rehearsed()
        self.mode = 'never'
        real, began = switch._look, time.monotonic()

        def look(*args, **kw):
            self.send(signal.SIGINT)
            return real(*args, **kw)
        with mock.patch.object(switch, 'MIN_LIMIT', 60):
            run, error = self.interrupted(signal.SIGINT, mock.patch.object(switch, '_look', look))
        self.assertLess(time.monotonic() - began, 30)  # verify stopped at its next look, not at its 60 s limit
        self.assertIn('verify failed', error)
        self.assert_rolled_back(run)

    def test_sigterm_and_sigint_during_w1_let_w1_finish(self):
        self.rehearsed()
        self.mode = 'never'
        real = coldcopy.restore

        def restore(*args, **kw):
            self.send(signal.SIGTERM)
            self.send(signal.SIGINT)
            return real(*args, **kw)
        run, error = self.interrupted(signal.SIGTERM, mock.patch.object(coldcopy, 'restore', restore))
        self.assertIn('SIGINT', error)
        self.assert_rolled_back(run)

    def test_sighup_before_the_stop_runs_the_post_hooks_and_refuses(self):
        self.rehearsed()
        real = coldcopy._hooks

        def hooks(run, step, *args):
            if step == 'pre-hooks':
                self.send(signal.SIGHUP)
            return real(run, step, *args)
        with mock.patch.object(coldcopy, '_hooks', hooks):
            try:
                self.switch()
            except (KeyboardInterrupt, Killed) as e:
                self.fail(f'the run ended half-way on {type(e).__name__}')
            except journal.Refused as e:
                error = str(e)
        self.assertIn('SIGHUP', error)
        self.assertNotIn('stop', self.calls())
        self.assertEqual(self.calls()[-1], 'post')
        self.assertEqual(self.server()['version'], fx.LIVE)

    def test_the_old_signal_handlers_come_back_after_the_run(self):
        self.rehearsed()
        before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        self.switch()
        self.assertEqual({s: signal.getsignal(s) for s in before}, before)

    def test_a_keyboard_interrupt_after_the_stop_leaves_no_end_line_and_the_guard_puts_t3_back(self):
        # The belt: an interrupt raised past the handlers (no main thread, or a KeyboardInterrupt from elsewhere) is
        # a kill to the journal, so the waiting guard acts on it.
        for i, (step, check) in enumerate((('cold-copy', self.check_started_again),
                                           ('update', lambda run: self.assert_rolled_back(run)))):
            with self.subTest(step), mock.patch.object(coldcopy, '_stamp', return_value=f'2099010{i + 1}T000000Z'):
                if journal.unfinished(self.m.state):
                    journal.settle(self.m.state, 'test: put right')
                self.rehearsed()
                real = journal.Run._append

                def append(run, event, **fields):
                    real(run, event, **fields)
                    if event == 'step' and (fields.get('step'), fields.get('phase')) == (step, 'done'):
                        raise KeyboardInterrupt
                with mock.patch.object(journal.Run, '_append', append), self.assertRaises(KeyboardInterrupt):
                    self.switch()
                run = self.last_run()
                self.assertIsNone(run['end'])
                self.guard(run['id'], wait=True)
                check(self.last_run())

    def test_a_keyboard_interrupt_before_the_guard_still_ends_the_run(self):
        self.rehearsed()
        with mock.patch.object(keptruntime, 'keep', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.switch()
        self.assertEqual(self.last_run()['end']['result'], 'failed')
        self.assertNotIn('stop', self.calls())


class ForkFeatures(SwitchBase):
    """Fork #529: from the second switch on the live build is a fork build and features may be on (design 4.7).
    The switch keeps them as they are: check records the list, the stopped home's `before` and verify require it.
    The live fixture build is upstream, so these tests say it is a fork build (check.test.py ForkFeatures checks
    the version rule itself)."""
    ON = ['agentSlots', 'waitFor']

    def setUp(self):
        super().setUp()
        for r in (self.before, self.after):
            r['fork'] = {**r['fork'], 'featuresOn': list(self.ON), 'featuresWhere': {f: ['server'] for f in self.ON}}
        self.m.set_report(self.before)
        patcher = mock.patch.object(live, 'fork_build', return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def with_features(self, report, on):
        return {**report, 'fork': {**report['fork'], 'featuresOn': on}}

    def changed_after_the_check(self, on):
        real = check.run_check

        def run_check(*args, **kw):
            answer = real(*args, **kw)
            self.m.set_report(self.with_features(self.before, on))  # an owner switched a feature since
            return answer
        return mock.patch.object(check, 'run_check', run_check)

    def test_features_on_are_kept_through_the_switch_and_verified(self):
        self.rehearsed()
        self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertEqual(self.done('before')[0]['featuresOn'], self.ON)
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_features_changed_since_the_check_refuse_with_t3_running_and_a_rerun_goes(self):
        # State: the list changed between check and the stop (on to fewer, or off to on). Refused before the
        # stop, nothing changed; a rerun reads the new list and goes through.
        for i, (on, said) in enumerate(((['agentSlots'], 'waitFor: on then, off now'),
                                        (self.ON + ['handoff'], 'handoff: off then, on now'))):
            with self.subTest(on), mock.patch.object(coldcopy, '_stamp', return_value=f'2099010{i + 1}T000000Z'):
                self.m.set_report(self.before)
                self.rehearsed()
                before = len(self.calls())
                with self.changed_after_the_check(on):
                    words = self.refused('the fork features changed since the check', said)
                self.assertIn('T3 was not stopped', words)
                self.assertEqual(self.server()['version'], fx.LIVE)
                self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)
                # Feature validation already refused. Go straight to cleanup without another quiet command.
                self.assertEqual(self.calls()[before:], ['quiet', 'quiet', 'run_detached', 'pre', 'post'])
        self.after = self.with_features(self.after, self.ON + ['handoff'])
        self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertEqual(self.done('before')[0]['featuresOn'], sorted(self.ON + ['handoff']))  # in any order

    def test_features_changed_while_t3_was_stopped_start_the_old_build_again(self):
        self.rehearsed()
        self.adapter.on['stop'] = lambda: self.m.set_report(self.with_features(self.before, []))
        with self.assertRaises(RuntimeError) as cm:
            self.switch()
        self.assertIn('other fork features than the check read: agentSlots: on at the check, off now; waitFor: on',
                      str(cm.exception))
        self.assertNotIn('update', self.names('started'))
        self.assertEqual(self.server()['version'], fx.LIVE)

    def live_build_says(self, fork):
        """The live build's own report reads `fork` (here every report runs the target stub: patch by binary)."""
        real, live_binary = live.fork_report, self.server()['binary']

        def report(binary, home):
            out = real(binary, home)
            return {**out, 'fork': {**out['fork'], **fork}} if os.path.realpath(binary) == live_binary else out
        return mock.patch.object(live, 'fork_report', report)

    def test_a_target_that_reads_other_features_than_the_live_build_refuses_with_t3_running(self):
        # The target build reads usagePacingGate as enforce, the live build as advise; both on.
        for r in (self.before, self.after):
            r['fork'] = {**r['fork'], 'features': {**r['fork']['features'], 'usagePacingGate': 'enforce'}}
        self.m.set_report(self.before)
        self.rehearsed()
        with self.live_build_says({'features': {**self.before['fork']['features'], 'usagePacingGate': 'advise'}}):
            words = self.refused('the target build reads other fork features than the live build',
                                 'usagePacingGate: "advise" in the live', '"enforce" in the target')
        self.assertEqual(self.server()['version'], fx.LIVE)
        self.assertEqual(sha(self.m.path('home/userdata/statev2.sqlite')), self.db_before)
        self.assertNotIn('stop', self.calls())
        # State: the owner sets it the same for both builds; the rerun goes through and keeps it.
        self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertEqual(self.done('before')[0]['features']['values']['usagePacingGate'], 'enforce')

    def test_the_live_build_reading_another_set_since_the_check_refuses_before_the_stop(self):
        # Re-read before the stop by both builds: a change only the live build sees (a key the target ignores)
        # still refuses with T3 running.
        self.rehearsed()
        real = check.run_check

        def run_check(*args, **kw):
            answer = real(*args, **kw)
            patcher = self.live_build_says({'featuresOn': self.ON + ['handoff']})
            patcher.start()
            self.addCleanup(patcher.stop)
            return answer
        with mock.patch.object(check, 'run_check', run_check):
            words = self.refused('the fork features, read again before the stop',
                                 'handoff: on in the live', 'off in the target')
        self.assertIn('T3 was not stopped', words)
        self.assertEqual(self.server()['version'], fx.LIVE)

    def test_a_check_result_without_the_list_refuses(self):
        real = check.run_check

        def run_check(*args, **kw):
            code, result = real(*args, **kw)
            result.pop('features', None)
            return code, result
        self.rehearsed()
        with mock.patch.object(check, 'run_check', run_check):
            self.refused('no list of the fork features', 'nothing was changed')


class FirstSwitchFeatures(SwitchBase):
    """The first switch (upstream live, all off): a feature switched on between check and the stop refuses with
    T3 still running (before #529 only the stopped home's `before` saw it, after the stop)."""

    def test_a_feature_switched_on_since_the_check_refuses_before_the_stop(self):
        self.rehearsed()
        real = check.run_check

        def run_check(*args, **kw):
            answer = real(*args, **kw)
            self.m.set_report({**self.before, 'fork': {**self.before['fork'], 'featuresOn': ['waitFor']}})
            return answer
        with mock.patch.object(check, 'run_check', run_check):
            self.refused('the fork features changed since the check: waitFor: off then, on now', 'not stopped')
        self.assertEqual(self.server()['version'], fx.LIVE)


class Pieces(unittest.TestCase):
    def test_t3_runs_with_a_fixed_environment_only(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        script = os.path.join(root, 'printenv')
        with open(script, 'w', encoding='utf-8') as f:
            f.write('#!/bin/sh\nenv\n')
        os.chmod(script, 0o755)
        with mock.patch.dict(os.environ, {'T3CODE_RELEASE_BASE_URL': 'http://elsewhere.invalid/',
                                          'HOME': root, 'SOME_TOKEN': 'x'}):
            code, out = REAL_T3(script, [], 10)
        self.assertEqual(code, 0)
        self.assertIn(f'HOME={root}', out)
        self.assertNotIn('T3CODE_RELEASE_BASE_URL', out)
        self.assertNotIn('SOME_TOKEN', out)

    def test_only_this_home_s_launchers_move(self):
        """A launcher of another install, a user's own wrapper, a script nobody can run, and a missing default t3
        are not this home's launchers: repoint leaves them byte for byte (upstream's findPosixLaunchers)."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        home, other = os.path.join(root, 'home'), os.path.join(root, 'other')
        for h in (home, other):
            os.makedirs(os.path.join(h, 'runtime', 'versions', 'v1'))
        mine, foreign, wrapper, dead = (os.path.join(root, n) for n in ('mine', 'foreign', 'wrapper', 'dead'))
        launchers.write_script(mine, os.path.join(home, 'runtime/versions/v1/t3'))
        launchers.write_script(foreign, os.path.join(other, 'runtime/versions/v1/t3'))
        launchers.write_script(dead, os.path.join(home, 'runtime/versions/v1/t3'))
        os.chmod(dead, 0o644)
        with open(wrapper, 'w', encoding='utf-8') as f:
            f.write(launchers.script_text(os.path.join(home, 'runtime/versions/v1/t3')) + 'echo mine\n')
        os.chmod(wrapper, 0o755)
        with open(os.path.join(home, 'runtime', 'launchers'), 'w', encoding='utf-8') as f:
            f.write(''.join(f'\n{p}\n' for p in (mine, foreign, wrapper, dead)))
        def read(path):
            with open(path, 'rb') as f:
                return f.read()
        before = {p: read(p) for p in (foreign, wrapper, dead)}
        with mock.patch.dict(os.environ, {'T3CODE_INSTALL_BIN_DIR': os.path.join(root, 'no-bin')}):
            self.assertEqual(launchers.repoint(home, 'v2'), [mine])
            self.assertEqual(launchers.repoint(home, 'v2'), [], 'run again: nothing left to move')
        self.assertEqual({p: read(p) for p in before}, before)
        self.assertEqual(launchers.script_target(mine), os.path.join(home, 'runtime/versions/v2/t3'))

    def test_the_cli_runs_switch_detached_and_refuses_here_inside_the_service(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        m.standard()
        adapter = fx.FakeAdapter(m.root, m)
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(switch.main_switch(config.load(), adapter, False, False, out, err), 0)
        [call] = m.calls('fake-adapter-calls.jsonl')
        self.assertEqual(call[2][1:3], ['switch', '--here'])
        with mock.patch.object(adapter, 'inside_service', return_value=True):
            self.assertEqual(switch.main_switch(config.load(), adapter, True, False, out, err), 1)
        self.assertIn('without --here', err.getvalue())

    def test_a_t3_child_dies_with_a_killed_run(self):
        # A run killed while its `t3` child runs takes the child with it, so the
        # guard's W1 never runs beside a forward `t3 update` that is still going.
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        pidfile = os.path.join(root, 'pid')
        script = os.path.join(root, 't3')
        with open(script, 'w', encoding='utf-8') as f:
            f.write(f'#!/bin/sh\necho $$ > {pidfile}.tmp && mv {pidfile}.tmp {pidfile}\nexec sleep 297\n')
        os.chmod(script, 0o755)
        run = os.fork()
        if run == 0:
            try:
                REAL_T3(script, ['update'], 300)
            finally:
                os._exit(0)
        end = time.monotonic() + 20
        while not os.path.exists(pidfile) and time.monotonic() < end:
            time.sleep(0.02)
        with open(pidfile, encoding='utf-8') as f:
            child = int(f.read())
        self.addCleanup(kill_if_ours, child)
        time.sleep(0.2)  # the exec into sleep
        self.assertTrue(ours(child))
        os.kill(run, signal.SIGKILL)
        os.waitpid(run, 0)
        end = time.monotonic() + 5
        while ours(child) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertFalse(ours(child), 'the t3 child outlived the killed run')

    def test_a_t3_child_is_killed_on_a_time_out_or_an_interrupt_in_the_run(self):
        # run_t3 kills the child's whole group when it runs too long or when
        # anything is raised while it waits, so no `t3 update` is left going.
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        pidfile = os.path.join(root, 'pid')
        script = os.path.join(root, 't3')
        with open(script, 'w', encoding='utf-8') as f:
            f.write(f'#!/bin/sh\necho $$ > {pidfile}\nexec sleep 297\n')
        os.chmod(script, 0o755)

        def child():
            with open(pidfile, encoding='utf-8') as f:
                pid = int(f.read())
            self.addCleanup(kill_if_ours, pid)
            return pid
        began = time.monotonic()
        code, out, err = live.run_t3([script, 'update'], 1)
        self.assertLess(time.monotonic() - began, 30)  # killed, not waited for (its sleep is 297 s)
        self.assertIsNone(code)
        self.assertIn('killed: still running after 1 s', err)
        self.assertFalse(ours(child()))
        os.unlink(pidfile)

        def interrupt(signum, frame):
            raise KeyboardInterrupt
        old = signal.signal(signal.SIGALRM, interrupt)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        signal.setitimer(signal.ITIMER_REAL, 1)
        began = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            live.run_t3([script, 'update'], 300)
        self.assertLess(time.monotonic() - began, 30)
        self.assertFalse(ours(child()))

    def test_the_cli_runs_here_only_inside_the_kits_own_switch_unit(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        m.standard()
        adapter = fx.FakeAdapter(m.root, m)
        out, err = io.StringIO(), io.StringIO()
        cgroup = m.write('cgroup-terminal', '0::/user.slice/user-1000.slice/session-3.scope\n')
        with mock.patch.object(switch.osadapter, 'CGROUP_FILE', cgroup), \
                mock.patch.object(switch, 'run_switch', return_value={'verified': fx.TARGET}) as ran:
            self.assertEqual(switch.main_switch(config.load(), adapter, True, False, out, err), 1)
            self.assertIn('only inside its own unit', err.getvalue())
            ran.assert_not_called()
            unit = m.write('cgroup-unit', '0::/user.slice/user-1000.slice/user@1000.service/app.slice/'
                                          't3-golive-switch-20990101t000000z.service\n')
            switch.osadapter.CGROUP_FILE = unit
            self.assertEqual(switch.main_switch(config.load(), adapter, True, False, out, err), 0)
            ran.assert_called_once()

    def test_the_switch_unit_may_finish_putting_t3_back_when_it_is_stopped(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        m.standard()
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(check.main(['switch'], out=out, err=err), 0, err.getvalue())
        [call] = m.calls('systemd-run-calls.jsonl')
        grace = switch.stop_grace(config.load())
        self.assertIn(f'--property=TimeoutStopSec={grace}', call[:call.index('--')])
        self.assertGreaterEqual(grace, back.UPDATE_TIMEOUT + coldcopy.START_WAIT)

    def test_switch_guard_takes_lose_work_since(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        m.standard()
        with mock.patch.object(switch, 'guard', return_value=[]) as g:
            self.assertEqual(check.main(['switch-guard', '--run', 'r1', '--lose-work-since', '20990101T000000Z'],
                                        out=io.StringIO(), err=io.StringIO()), 0)
        self.assertEqual(g.call_args.kwargs['lose_work_since'], '20990101T000000Z')

    def test_the_command_line_wires_switch_and_switch_guard(self):
        m = fx.Machine()
        self.addCleanup(m.close)
        m.standard()
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(check.main(['switch', '--owner-says-go'], out=out, err=err), 0, err.getvalue())
        [call] = m.calls('systemd-run-calls.jsonl')
        self.assertEqual(call[call.index('--') + 1:], [coldcopy.KIT_BIN, 'switch', '--here', '--owner-says-go'])
        self.assertEqual(check.main(['switch-guard', '--run', 'no-such-run'], out=out, err=err), 0)
        self.assertIn('nothing to do', out.getvalue())
        for gone in (['back', '--auto', '--run', 'no-such-run'], ['switch-guard']):
            with self.subTest(gone), self.assertRaises(SystemExit):
                check.main(gone, out=out, err=io.StringIO())


class Prune(SwitchBase):
    """#1628: a verified switch keeps the newest keepCopies known-good copies and removes the rest, last."""

    def old_copy(self, created, name=None, good=True, journalled=True, manifest=True):
        """A copy folder in backupDir from an earlier `t3-golive copy` run (journalled=False: one this journal does
        not hold, as an older kit or a journal moved aside leaves it). good=False: its run never verified."""
        dest = os.path.join(self.m.backups, name or f't3-copy-{created}-{fx.LIVE}')
        self.m.write(os.path.join(dest, 'userdata/statev2.sqlite'), b'old copy' * 100)
        m = {'manifestVersion': coldcopy.MANIFEST_VERSION, 'complete': True, 'createdAt': created, 'home': self.m.home,
             'liveVersion': fx.LIVE, 'bytes': 800, 'files': [], 'runId': 'not-in-this-journal'}
        if not journalled:
            if manifest:
                self.m.write(os.path.join(dest, coldcopy.MANIFEST), json.dumps(m))
            return dest
        with journal.run(self.m.state, 'copy') as r:
            for step in ('cold-copy', 'read-back', 'manifest', 'verify'):
                if step == 'verify' and not good or step == 'manifest' and not manifest:
                    continue
                with r.step(step, **({'dest': dest} if step == 'cold-copy' else {})):
                    if step == 'manifest':
                        coldcopy.write_manifest(r, dest, {**m, 'runId': r.id})
        return dest

    def pruned(self, run=None):
        return [(s['data']['path'], s['data']['kind']) for s in (run or self.last_run())['steps']
                if (s['step'], s['phase']) == ('prune', 'started')]

    def staged(self, version):
        # Like stage, preserve earlier checksums (in particular the switch target's).
        sums = self.m.path('stage/SHA256SUMS')
        earlier = b''
        if os.path.exists(sums):
            with open(sums, 'rb') as f:
                earlier = f.read()
        self.m.stage_release(version)
        with open(sums, 'ab') as f:
            f.write(earlier)
        return self.m.path(f'stage/{version}'), self.m.path('stage/' + stage._archive_name(version))

    def test_stage_cleanup_is_opt_in_and_counts_only_nonnegative_integers(self):
        old = self.staged('0.1.1-nightly.1')
        self.assertIsNone(config.load().keep_staged)
        self.rehearsed()
        self.switch()
        self.assertTrue(all(os.path.exists(p) for p in old))
        for bad in (-1, True, 1.5, '2'):
            self.configure(keepStaged=bad)
            with self.subTest(bad), self.assertRaisesRegex(config.machine_file.MachineFileError, 'keepStaged'):
                config.load()

    def test_stage_plan_matches_journal_and_protects_rollback_before_counting_extra_versions(self):
        self.configure(keepCopies=2, keepStaged=1)
        backup = '0.1.8-nightly.1.fork.2'
        folder = self.old_copy('20260101T000000Z')
        manifest = coldcopy.read_manifest(folder)
        self.m.write(os.path.join(folder, coldcopy.MANIFEST), json.dumps({**manifest, 'liveVersion': backup}))
        keep = [fx.LIVE, bx.BASE, '0.1.11', '0.1.12+build-1', backup, back.base_of(backup), '0.1.8-nightly.10']
        kept = [p for version in keep for p in self.staged(version)]
        old = self.staged('0.1.8-nightly.2')
        size = sum(switch.prune._bytes(p) for p in old)
        sums = self.m.path('stage/SHA256SUMS')
        before = sha(sums)
        self.rehearsed()
        output = io.StringIO()
        self.assertEqual(check.main(['stage-plan'], out=output), 0)
        self.assertIn(f'would remove 2 paths ({size} bytes)', output.getvalue())
        self.assertTrue(all(p in output.getvalue() and os.path.exists(p) for p in old))
        self.assertFalse(os.path.exists(os.path.join(self.m.state, stage.STAGE_LOCK)))
        result = self.switch()
        self.assertEqual(result['pruned'], list(old))
        self.assertEqual(self.pruned(), [(old[0], 'staged release'), (old[1], 'staged archive')])
        self.assertTrue(all(d['removed'] for d in self.done('prune')))
        self.assertTrue(all(os.path.exists(p) for p in kept))
        self.assertFalse(any(os.path.exists(p) for p in old))
        self.assertEqual(sha(sums), before)
        self.assertTrue(live.staged_build(self.m.stage, fx.TARGET))

    def test_stage_plan_with_an_override_protects_live_previous_and_both_targets_even_without_copies(self):
        old, active, target = ['0.1.7-nightly.1.fork.' + str(i) for i in (1, 2, 3)]
        self.m.write('home/runtime/service-state.json', json.dumps({'protocol': 3, 'activeVersion': active}))
        with journal.run(self.m.state, 'switch') as run:
            with run.step('stopping', version=old, copy='gone'):
                pass
            with run.step('verify', version=active):
                pass
        for version in (active, old, target, back.base_of(old)):
            self.staged(version)
        output = io.StringIO()
        self.assertEqual(check.main(['stage-plan', '--target', target, '--keep', '0'], out=output), 0)
        self.assertIn('would remove 0 paths', output.getvalue())

    def test_stage_cleanup_skips_empty_legacy_unknown_linked_and_mounted_entries(self):
        cfg = config.load()
        os.rename(cfg.stage_dir, cfg.stage_dir + '.saved')
        for _ in range(2):
            self.assertEqual(switch.prune._stage_plan(cfg, 0)['remove'], [])
            os.makedirs(cfg.stage_dir, exist_ok=True)
        self.m.write('stage/SHA256SUMS.old', 'untouched')
        self.m.write('stage/0.1.3-nightly.5/t3', 'no archive')
        self.staged('0.1.3-nightly.7')
        self.m.write('stage/.removing-0.1.3-nightly.7/t3', 'no record')
        self.m.write('stage/unknown/t3', 'unknown')
        self.m.write('stage/' + stage._archive_name('unknown'), 'not a release')
        mount, _ = self.staged('0.1.3-nightly.1')
        linked, _ = self.staged('0.1.3-nightly.2')
        os.symlink(self.m.home, os.path.join(linked, 'nested'))
        _, archive = self.staged('0.1.3-nightly.3')
        os.unlink(archive)
        os.symlink(self.m.home, archive)
        _, mounted_file = self.staged('0.1.3-nightly.4')
        with mock.patch.object(switch.prune.osadapter, 'mount_points', return_value=[mount + '/lib', mounted_file]):
            plan = switch.prune._stage_plan(cfg, 0)
        self.assertEqual(plan['remove'], [])
        self.assertEqual(len(plan['skip']), 5)

    def test_busy_stage_lock_leaves_a_verified_switch_alone(self):
        self.configure(keepStaged=0)
        old = self.staged('0.1.2-nightly.1')
        self.rehearsed()
        with stage._stage_lock(self.m.state):
            with self.assertRaises(journal.Busy):
                stage.ensure_staged(config.load())
            self.assertEqual(self.switch()['verified'], fx.TARGET)
        self.assertTrue(all(os.path.exists(p) for p in old))
        self.assertIn('another golive stage', ' '.join(self.said))

    def test_stage_removal_resumes_after_each_rename_and_then_has_nothing_to_do(self):
        self.configure(keepStaged=0)
        folder, archive = self.staged('0.1.2-nightly.1')
        self.rehearsed()
        real = shutil.rmtree

        def fail(path, *args, **kw):
            if os.path.basename(path).startswith(coldcopy.REMOVING):
                os.unlink(os.path.join(path, 't3'))
                raise OSError('interrupted')
            return real(path, *args, **kw)

        with mock.patch.object(shutil, 'rmtree', fail):
            result = self.switch()
        self.assertEqual(result['verified'], fx.TARGET)
        self.assertIn('interrupted', self.done('prune')[-1]['error'])
        half, pending = [os.path.join(self.m.stage, coldcopy.REMOVING + os.path.basename(p)) for p in (folder, archive)]
        self.assertTrue(os.path.isdir(half) and os.path.isfile(archive))
        cfg = config.load()
        original = os.unlink

        def interrupted(path, *args, **kw):
            if path == pending:
                raise OSError('interrupted')
            return original(path, *args, **kw)

        with journal.run(self.m.state, 'switch') as run, mock.patch.object(os, 'unlink', interrupted):
            self.assertEqual(switch.prune.after_switch(run, cfg, result['copy'], self.said.append), [half])
        self.assertTrue(os.path.isfile(pending))
        for expected in ([pending], []):
            with journal.run(self.m.state, 'switch') as run:
                self.assertEqual(switch.prune.after_switch(run, cfg, result['copy'], self.said.append), expected)
        self.assertFalse(os.path.lexists(pending))

    def test_a_verified_switch_prunes_to_keep_copies_last(self):
        self.configure(keepCopies=2)
        a, b, c = (self.old_copy(f'2026010{n}T000000Z') for n in (1, 2, 3))
        old_zst, new_zst = (self.m.write(f'backups/hand-{n}.tar.zst', b'z' * 50) for n in (0, 1))
        os.utime(old_zst, (1, 1))  # older than every kept copy; hand-1 is newer than the oldest kept one
        os.utime(new_zst, (2 ** 31,) * 2)
        self.m.write(f'backups/{switch.prune.rehearse.REHEARSAL}/{switch.prune.rehearse.MARK}', '{}')
        self.m.write(f'backups/{switch.prune.rehearse.REHEARSAL}/home/userdata/statev2.sqlite', 'clone')
        size = 800 + os.path.getsize(os.path.join(a, coldcopy.MANIFEST))
        self.rehearsed()
        result = self.switch()
        copy = result['copy']
        # a, old_zst and t3-rehearsal are pruned before the pre-copy; b is pruned after the verified switch.
        self.assertEqual(self.names()[-1 - len(result['pruned']):], ['post-hooks', 'prune'])
        self.assertEqual(sorted(self.pruned()), sorted([(a, 'copy'), (b, 'copy'), (old_zst, 'archive'),
                                                        (self.m.path('backups/t3-rehearsal'), 'rehearsal')]))
        self.assertEqual(result['pruned'], [b])
        self.assertEqual(sorted(os.listdir(self.m.backups)), sorted(os.path.basename(p) for p in (c, copy, new_zst)))
        before = [s['data'] for s in self.last_run()['steps'] if (s['step'], s['phase']) == ('prune', 'started')]
        self.assertEqual([d['bytes'] for d in before if d['path'] == a], [size])
        self.assertTrue(all(d['removed'] for d in self.done('prune')))
        self.assertEqual(self.last_run()['end']['result'], 'ok')
        self.assertEqual([f for f, _ in back.copies(config.load())], [copy, c])

    def test_nothing_is_pruned_after_a_failed_verify(self):
        self.configure(keepStaged=0)
        old = self.staged('0.1.3-nightly.1')
        a, b, c = (self.old_copy(f'2026010{n}T000000Z') for n in (1, 2, 3))
        self.rehearsed()
        self.mode = 'never'
        with self.assertRaises(RuntimeError):
            self.switch()
        self.assertTrue(all(os.path.exists(p) for p in old))
        # Old copies (a, b) beyond keepCopies=1 were pruned before the copy (c stayed as the rollback point);
        # nothing was pruned AFTER the failed verify (c and the switch's own copy stay).
        steps = self.names()
        self.assertNotIn('prune', steps[steps.index('stopping'):])
        self.assertTrue(os.path.isdir(c))

    def test_a_stop_asked_during_the_switch_prunes_nothing(self):
        a, b, c = (self.old_copy(f'2026010{n}T000000Z') for n in (1, 2, 3))
        self.m.write('bin/post', f'#!{sys.executable} -I\nimport os, signal\nos.kill(os.getppid(), signal.SIGHUP)\n',
                     mode=0o755)  # the run notes it (_Stops) and finishes the switch first
        self.rehearsed()
        result = self.switch()
        self.assertEqual(result['pruned'], [])
        self.assertIn('old copies: not pruned, as a stop was asked', self.said)
        # c stayed protected before the switch, and was not pruned after the switch because a stop was asked.
        self.assertTrue(os.path.isdir(c))

    def test_an_unfinished_folder_or_a_copy_not_known_good_is_never_counted_nor_is_an_unfinished_one_removed(self):
        self.configure(keepCopies=2)
        unfinished = self.old_copy('20260100T000000Z', manifest=False)
        a = self.old_copy('20260101T000000Z')
        b = self.old_copy('20260102T000000Z', good=False)  # its copy run never verified
        c = self.old_copy('20260103T000000Z', journalled=False)  # an older kit's: no run in this journal
        self.rehearsed()
        result = self.switch()
        self.assertEqual(result['pruned'], [])  # the switch's own copy and a are the 2 known good: nothing older
        for folder in (unfinished, a, b, c):
            self.assertTrue(os.path.isdir(folder))
        self.configure(keepCopies=1)
        p = switch.prune.plan(config.load())
        self.assertEqual(p['good'], 1)
        self.assertEqual(sorted(p['remove']), sorted([(a, 'copy'), (b, 'copy'), (c, 'copy')]))  # never unfinished

    def test_never_the_copy_the_live_server_came_from_and_prunes_old_and_failed_rollout_copies(self):
        old_pre = self.old_copy('20260101T000000Z')
        self.rehearsed()
        switched = self.switch()['copy']
        # A later t3-copy-* (e.g. from a failed rollout on the live version) is NOT live_from(runs): with default
        # keepCopies=1, prune keeps ONLY switched (the rollback copy for the live server) and removes the extra copy!
        failed_rollout = self.old_copy('20990101T000000Z')
        cfg = config.load()
        p = switch.prune.plan(cfg, keep=())
        self.assertEqual(p['keep'], [switched])
        self.assertEqual(p['remove'], [(failed_rollout, 'copy')])
        # An abandoned rollout copy (marked ROLLOUT_COPY_MARK, even incomplete) is also pruned, never switched.
        abandoned = os.path.join(self.m.backups, f't3-copy-20990102T000000Z-{fx.LIVE}')
        os.makedirs(os.path.join(abandoned, 'userdata'), exist_ok=True)
        with open(os.path.join(abandoned, coldcopy.ROLLOUT_COPY_MARK), 'w') as f:
            f.write('killed-rollout')
        removed = switch.prune.run_prune(cfg, say=lambda *_: None)
        self.assertEqual(sorted(removed), sorted([failed_rollout, abandoned]))
        self.assertTrue(os.path.isdir(switched), 'rollback copy of live server is never deleted')
        self.assertFalse(os.path.lexists(old_pre))
        # Idempotent rerun: nothing left to remove.
        self.assertEqual(switch.prune.run_prune(cfg, say=lambda *_: None), [])

    def test_a_half_removed_folder_is_never_counted_and_the_next_prune_finishes_it(self):
        self.configure(keepCopies=2)
        a = self.old_copy('20260101T000000Z')
        b = self.old_copy('20260102T000000Z')
        self.rehearsed()
        real = shutil.rmtree

        def stops_half_way(path, *args, **kw):  # the machine goes down mid-removal: part of the folder is gone
            if not os.path.basename(path).startswith(coldcopy.REMOVING):
                return real(path, *args, **kw)
            os.unlink(os.path.join(path, 'userdata/statev2.sqlite'))
            raise Killed(path)
        with mock.patch.object(switch.prune.shutil, 'rmtree', stops_half_way):
            with self.assertRaises(Killed):
                self.switch()
        half = os.path.join(self.m.backups, coldcopy.REMOVING + os.path.basename(a))
        self.assertTrue(os.path.exists(os.path.join(half, coldcopy.MANIFEST)))  # a whole manifest, all the same
        run = self.last_run()
        self.assertEqual([p for p, _ in self.pruned(run)], [a])
        self.assertEqual(self.done('prune', run), [])
        cfg = config.load()
        self.assertNotIn(half, [f for f, _ in back.copies(cfg)])  # never a copy to back, rehearse or the count
        self.assertEqual(coldcopy.leftovers(self.m.backups), [half])
        self.assertTrue(switch.final(run))  # verified: the guard puts nothing back
        [said] = [line for line in back.status(cfg, self.adapter)[1] if line.startswith('FAIL  journal:')]
        self.assertIn(f'the switch verified t3 {fx.TARGET}', said)  # #1656: nothing to put back, only to settle
        self.assertIn('t3-golive settle', said)
        self.assertNotIn('take a way back', said)
        journal.settle(self.m.state, 'looked: the switch verified, a prune stopped')
        p = switch.prune.plan(cfg)
        self.assertEqual(p['remove'], [(half, 'unfinished removal')])
        self.assertEqual(p['good'], 2)  # the switch's copy and b; not the half-removed one
        with journal.run(self.m.state, 'switch') as r:
            switch.prune.after_switch(r, cfg, self.started_data('stopping', run)['copy'], self.said.append)
        self.assertFalse(os.path.lexists(half))
        self.assertTrue(os.path.isdir(b))
        with journal.run(self.m.state, 'switch') as r:  # runs again: nothing to do
            self.assertEqual(switch.prune.after_switch(r, cfg, self.started_data('stopping', run)['copy'],
                                                       self.said.append), [])
        self.assertEqual(self.pruned(), [])

    def test_an_empty_or_missing_backup_dir_and_a_folder_with_a_mount_or_a_link_are_left(self):
        self.rehearsed()
        self.switch()
        self.assertEqual(switch.prune.plan(config.load())['remove'], [])  # one copy: nothing older
        target = self.old_copy('20260101T000000Z')
        self.configure(keepCopies=1)
        with mock.patch.object(switch.prune.osadapter, 'mount_points', return_value=[os.path.join(target, 'userdata')]):
            p = switch.prune.plan(config.load())
        self.assertEqual((p['remove'], p['skip']), ([], [(target, 'a mount point is in it')]))
        os.rename(target, self.m.path('elsewhere'))
        os.symlink(self.m.path('elsewhere'), target)  # a link named as a copy
        p = switch.prune.plan(config.load())
        self.assertEqual((p['remove'], p['skip']), ([], [(target, 'a link or not a folder')]))
        half = os.path.join(self.m.backups, coldcopy.REMOVING + os.path.basename(target))
        os.symlink(self.m.path('elsewhere'), half)  # #1656: a link named as a removal stopped half-way
        self.assertEqual(switch.prune.plan(config.load())['skip'], [(half, 'a link or not a folder'),
                                                                     (target, 'a link or not a folder')])
        os.unlink(half)
        os.unlink(target)
        os.rename(self.m.path('elsewhere'), target)
        self.assertEqual(switch.prune.plan(config.load())['remove'], [(target, 'copy')])
        shutil.rmtree(self.m.backups)
        self.assertEqual(switch.prune.plan(config.load())['remove'], [])
        os.makedirs(self.m.backups)
        self.assertEqual(switch.prune.plan(config.load())['remove'], [])

    def test_a_journal_that_cannot_be_written_during_the_prune_ends_the_prune_not_the_switch(self):
        # #1656: a full disk on the state folder; the switch is verified, nothing is lost
        a, b = (self.old_copy(f'2026010{n}T000000Z') for n in (1, 2))
        self.rehearsed()
        real = journal.Run._append

        def disk_full(run, event, **fields):
            if fields.get('step') == 'prune' and fields.get('phase') == 'started' and fields['data']['path'] == b:
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(run, event, **fields)
        with mock.patch.object(journal.Run, '_append', disk_full):
            result = self.switch()
        self.assertEqual((result['verified'], result['pruned']), (fx.TARGET, []))
        self.assertTrue(any(line.startswith('old copies: pruning stopped (OSError') for line in self.said), self.said)
        self.assertTrue(os.path.isdir(b))
        self.assertEqual(self.last_run()['end']['result'], 'ok')

    def test_a_restore_stopped_half_way_or_an_unreadable_journal_prunes_nothing(self):
        self.old_copy('20260101T000000Z')
        self.rehearsed()
        self.switch()
        self.configure(keepCopies=1)
        self.m.write(f'home/userdata/{coldcopy.RESTORE_MARK}', '{}')
        self.assertIn('restore stopped half-way', switch.prune.plan(config.load())['why'])
        os.unlink(self.m.path(f'home/userdata/{coldcopy.RESTORE_MARK}'))
        with mock.patch.object(switch.prune.osadapter, 'mount_points',
                               side_effect=switch.prune.osadapter.Unsupported('no list')):
            self.assertIn('mount list', switch.prune.plan(config.load())['why'])
        with open(os.path.join(self.m.state, 'journal.jsonl'), 'ab') as f:
            f.write(b'not json\n{"also": "bad"}\n')
        p = switch.prune.plan(config.load())
        self.assertIn('journal cannot be read', p['why'])
        self.assertEqual(p['remove'], [])

    def test_keep_copies_defaults_to_1_and_an_out_of_range_value_is_refused_not_clamped(self):
        self.assertEqual(config.load().keep_copies, 1)
        for bad in (0, -1, '2', True, 1.5):
            self.configure(keepCopies=bad)
            with self.subTest(bad), self.assertRaisesRegex(config.machine_file.MachineFileError, 'keepCopies'):
                config.load()
        self.configure(keepCopies=2)
        self.assertEqual(config.load().keep_copies, 2)


if __name__ == '__main__':
    unittest.main()
