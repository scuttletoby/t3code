"""The `pack-backups` rule (lib/cleaner/pack.py): in `cleaner.backups.folder`, the newest `keep` backups of each
prefix stay as they are; each older backup folder is packed into `<name>.tar.zst` beside it, the archive is read
back whole against the folder, and only then does the folder go. No archive is ever deleted. Real tar and zstd in a
temporary folder. RedCheck breaks each refusal in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/pack.test.py
"""
import io, os, shutil, stat, subprocess, sys, tarfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402

STAMPS = ('20261101T010000Z', '20261110T010000Z', '20261120T010000Z', '20261127T010000Z')


@unittest.skipUnless(shutil.which('zstd') and os.access('/usr/bin/tar', os.X_OK), 'needs zstd and GNU tar')
class Case(fx.Case):
    c = fx.load()

    def setUp(self):
        super().setUp()
        self.backups = self.mkdir('backups')

    def pack_cfg(self, **backups):
        return self.cfg(backups={'folder': self.backups, **backups}, compressCold={'keepFreeGB': 1})

    def planned(self, **over):
        return self.plan(self.pack_cfg(), **over)

    def backup(self, stamp, prefix='t3-copy-', hours=48):
        """A backup folder as the update tool leaves one: files, a nested folder, an empty folder, a link, a hard
        link and a file only its owner may read."""
        path = self.mkdir('backups', f'{prefix}{stamp}')
        self.file(os.path.join(path, 'userdata', 'state.sqlite'), f'db {stamp}\n' * 50)
        self.file(os.path.join(path, 'userdata', 'logs', 'server.log'), 'log line\n' * 10)
        os.makedirs(os.path.join(path, 'empty'))
        os.symlink('userdata/state.sqlite', os.path.join(path, 'link'))
        os.link(os.path.join(path, 'userdata', 'logs', 'server.log'), os.path.join(path, 'hard.log'))
        secret = self.file(os.path.join(path, 'userdata', 'secrets', 'token'), 'not printed\n')
        os.chmod(secret, 0o600)
        return self.age(path, hours / 24)

    def archive_of(self, folder):
        return folder + '.tar.zst'

    def members(self, archive):
        """{name: (kind, bytes or link target)} of a .tar.zst."""
        data = subprocess.run(['zstd', '-q', '-d', '-c', archive], check=True, capture_output=True).stdout
        out = {}
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as tar:
            for member in tar:
                if member.isdir():
                    out[member.name.rstrip('/')] = ('dir', None)
                elif member.issym():
                    out[member.name] = ('link', member.linkname)
                else:
                    out[member.name] = ('file', tar.extractfile(member).read())
        return out

    def contents(self, folder):
        """The same, read from a folder."""
        top, out = os.path.dirname(folder), {}
        for root, dirs, files in os.walk(folder):
            out[os.path.relpath(root, top)] = ('dir', None)
            for name in dirs + files:
                path = os.path.join(root, name)
                if os.path.islink(path):
                    out[os.path.relpath(path, top)] = ('link', os.readlink(path))
                elif not os.path.isdir(path):
                    with open(path, 'rb') as f:
                        out[os.path.relpath(path, top)] = ('file', f.read())
        return out

    def tar_by_hand(self, folder, archive=None, hours=48, also=(), tar=None):
        """An archive of the folder as somebody else made it (GNU tar and zstd, the usual way), last changed `hours`
        ago; `also`: more names of the backups folder in it; `tar`: these tar bytes instead."""
        archive = archive or self.archive_of(folder)
        if tar is None:
            tar = subprocess.run(['/usr/bin/tar', '--create', '--file=-', '--hard-dereference', '-C', self.backups,
                                  os.path.basename(folder), *also], check=True, capture_output=True).stdout
        with open(archive, 'wb') as f:
            f.write(subprocess.run(['zstd', '-q', '-c'], input=tar, check=True, capture_output=True).stdout)
        when = self.now - hours * fx.HOUR
        os.utime(archive, (when, when))
        return archive

    def swap_after_the_last_check(self, path, swap):
        real = self.c.rules.recheck

        def recheck(cfg, facts, item):
            refusal = real(cfg, facts, item)
            if refusal is None and item.path == path:
                swap(path)
            return refusal
        return mock.patch.object(self.c.rules, 'recheck', recheck)


class Pack(Case):
    def test_the_newest_two_stay_and_older_ones_are_packed_read_back_and_removed(self):
        folders = [self.backup(stamp) for stamp in STAMPS]
        switch = self.backup(STAMPS[0], prefix='t3-switch-')
        cfg = self.pack_cfg()
        plan = self.plan(cfg)
        for path in folders[2:]:
            self.assertKept(plan, path, 'newest 2 kept as they are')
        self.assertKept(plan, switch, 'newest 2 kept as they are')        # each prefix counts its own
        wanted = {path: self.contents(path) for path in folders[:2]}
        for path in folders[:2]:
            item = self.assertDeletes(plan, path, 'pack-backups')
            self.assertEqual(item.kind, 'pack')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        for path in folders[:2]:
            self.assertFalse(os.path.lexists(path), lines)
            archive = self.archive_of(path)
            self.assertEqual(stat.S_IMODE(os.stat(archive).st_mode), 0o600)     # a backup holds logins
            self.assertEqual(self.members(archive), wanted[path])
        self.assertTrue(all(os.path.isdir(path) for path in folders[2:] + [switch]))
        self.assertEqual(sorted(n for n in os.listdir(self.backups) if n.startswith('.')), [])     # no part left
        made = {path: os.stat(self.archive_of(path)) for path in folders[:2]}
        code, lines = self.run_cleaner(cfg)                                     # runs again: nothing to do
        self.assertEqual(code, 0, lines)
        self.assertEqual([line for line in lines if line.startswith(('packed ', 'deleted '))], [], lines)
        for path, st in made.items():
            self.assertEqual(os.stat(self.archive_of(path)).st_ino, st.st_ino)

    def test_keep_is_the_machine_files_and_has_a_floor(self):
        folders = [self.backup(stamp) for stamp in STAMPS]
        plan = self.plan(self.pack_cfg(keep=1))
        self.assertKept(plan, folders[3], 'newest 1 kept as they are')
        for path in folders[:3]:
            self.assertDeletes(plan, path)
        for bad in ({'keep': 0}, {'prefixes': ['t3']}, {'prefixes': ['../x-']}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.pack_cfg(**bad)

    def test_without_a_folder_nothing_is_looked_at(self):
        self.backup(STAMPS[0])
        self.backup(STAMPS[1])
        self.backup(STAMPS[2])
        plan = self.plan(self.cfg())
        self.assertEqual([x for x in plan.items + plan.kept if x.rule == 'pack-backups'], [])
        shutil.rmtree(self.backups)
        plan = self.planned()
        self.assertEqual([x for x in plan.items + plan.kept if x.rule == 'pack-backups'], [])

    def test_archives_and_other_names_are_never_touched(self):
        """Archives of any age stay (the owner decides), and do not count toward the newest; names that are no backup of a
        listed prefix, and another tool's part file beside the newest folder, are left alone and do not shift the
        count of the newest."""
        old = self.backup(STAMPS[0])
        self.tar_by_hand(old)
        shutil.rmtree(old)
        newest = self.backup(STAMPS[3])
        second = self.backup(STAMPS[2])
        third = self.backup(STAMPS[1])
        other_part = self.file(newest + '.tar.zst.part', 'being written by another tool')
        others = [self.backup('latest'), self.backup(STAMPS[0], prefix='t3-rehearsal-'),
                  self.file(os.path.join(self.backups, 'notes.txt'), 'x', days=30)]
        archive = os.stat(self.archive_of(old))
        cfg = self.pack_cfg()
        plan = self.plan(cfg)
        self.assertKept(plan, newest, 'newest 2 kept as they are')
        self.assertKept(plan, second, 'newest 2 kept as they are')
        self.assertDeletes(plan, third)
        for path in [self.archive_of(old), other_part] + others:
            self.assertNotCandidate(plan, path)
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertEqual(os.stat(self.archive_of(old)).st_ino, archive.st_ino)
        for path in [other_part, newest, second] + others:
            self.assertTrue(os.path.lexists(path), path)

    def test_a_part_file_an_earlier_run_left_is_removed_and_the_folder_packed_again(self):
        folders = [self.backup(stamp) for stamp in STAMPS[:3]]
        part = self.file(os.path.join(self.backups, f'.{os.path.basename(folders[0])}.tar.zst.0123abcd.cleaner-part'),
                         'killed half way', days=1)
        cfg = self.pack_cfg()
        item = self.assertDeletes(self.plan(cfg), part, 'pack-backups')
        self.assertEqual(item.kind, 'part')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(part))
        self.assertFalse(os.path.lexists(folders[0]))
        self.assertTrue(os.path.isfile(self.archive_of(folders[0])))

    def test_an_archive_left_beside_its_folder_is_read_back_and_then_the_folder_goes(self):
        """Killed after the archive got its name, or half-way through removing the folder: the next run reads the
        archive back against what is left and removes the rest. The archive is never written again."""
        whole, half = self.backup(STAMPS[0]), self.backup(STAMPS[1])
        self.backup(STAMPS[2])
        self.backup(STAMPS[3])
        made = {path: os.stat(self.tar_by_hand(path)) for path in (whole, half)}
        os.unlink(os.path.join(half, 'userdata', 'state.sqlite'))
        self.age(half, 2)
        cfg = self.pack_cfg()
        plan = self.plan(cfg)
        self.assertIn('already there', self.assertDeletes(plan, whole).why)
        self.assertDeletes(plan, half)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        for path, st in made.items():
            self.assertFalse(os.path.lexists(path))
            self.assertEqual(os.stat(self.archive_of(path)).st_ino, st.st_ino)

    def test_an_archive_that_differs_from_its_folder_keeps_both(self):
        changed, grown, broken = (self.backup(stamp) for stamp in STAMPS[:3])
        self.backup(STAMPS[3])
        self.backup('20261128T010000Z')
        for path in (changed, grown):
            self.tar_by_hand(path)
        with open(os.path.join(changed, 'userdata', 'logs', 'server.log'), 'r+') as f:
            f.write('LOG')                                      # the same size, other bytes
        self.file(os.path.join(grown, 'userdata', 'new.txt'))
        with open(self.archive_of(broken), 'wb') as f:
            f.write(b'\x28\xb5\x2f\xfd' + b'not zstd at all' * 10)
        os.utime(self.archive_of(broken), (self.now - 2 * fx.DAY,) * 2)
        for path in (changed, grown, broken):
            self.age(path, 2)
        before = {path: os.stat(self.archive_of(path)).st_size for path in (changed, grown, broken)}
        cfg = self.pack_cfg()
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        failed = sorted(line for line in lines if line.startswith('FAILED '))
        self.assertEqual(len(failed), 3, lines)
        self.assertTrue(any('differs from the folder: both stay' in line for line in failed), failed)
        self.assertTrue(any('the archive lacks' in line and 'new.txt' in line for line in failed), failed)
        self.assertTrue(any('both stay' in line and os.path.basename(broken) in line for line in failed), failed)
        for path, size in before.items():
            self.assertTrue(os.path.isdir(path), path)
            self.assertEqual(os.stat(self.archive_of(path)).st_size, size)
        self.assertNotIn('not printed', '\n'.join(lines))

    def test_the_newest_folders_stay_when_the_newest_backups_are_archives(self):
        """`keep` counts folders only: when the newest backups of a prefix are archives already (packed by hand), the
        newest `keep` folders still stay as they are, and only older folders are packed."""
        for stamp in STAMPS[2:]:
            packed = self.backup(stamp)
            self.tar_by_hand(packed)
            shutil.rmtree(packed)
        newest, second = self.backup(STAMPS[1]), self.backup(STAMPS[0])
        older = self.backup('20261031T010000Z')
        plan = self.planned()
        self.assertKept(plan, newest, 'newest 2 kept as they are', 'number 1 from the newest')
        self.assertKept(plan, second, 'newest 2 kept as they are', 'number 2 from the newest')
        self.assertDeletes(plan, older)

    def test_an_archive_already_there_is_quiet_and_synced_before_it_is_trusted(self):
        """An archive somebody else made beside its folder: one changed in the last QUIET_HOURS may still be being
        written, and keeps the folder (at the plan and again just before the read-back); an older one is synced to
        the disk first (its pages may still be only in memory), then read back, and only then does the folder go."""
        fresh, older, touched = self.backup(STAMPS[0]), self.backup(STAMPS[1]), self.backup('20261031T010000Z')
        self.backup(STAMPS[2])
        self.backup(STAMPS[3])
        self.tar_by_hand(fresh, hours=0.5)
        self.tar_by_hand(older)
        self.tar_by_hand(touched)
        cfg = self.pack_cfg()
        plan = self.plan(cfg)
        self.assertKept(plan, fresh, 'changed under 1 h ago', 'tar.zst')
        self.assertDeletes(plan, older)
        synced, real_fsync, real_verify = set(), os.fsync, self.c.pack.verify

        def fsync(fd):
            synced.add(os.fstat(fd).st_ino)
            return real_fsync(fd)

        def verify(fd, *args, **kwargs):
            self.assertIn(os.fstat(fd).st_ino, synced, 'read back before it was synced')
            return real_verify(fd, *args, **kwargs)

        def touch(path):
            os.utime(self.archive_of(path))             # written again after the last check
        with mock.patch.object(self.c.pack.os, 'fsync', fsync), mock.patch.object(self.c.pack, 'verify', verify), \
                self.swap_after_the_last_check(touched, touch):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        failed = [line for line in lines if line.startswith('FAILED ')]
        self.assertEqual(len(failed), 1, lines)
        self.assertIn(os.path.basename(touched), failed[0])
        self.assertIn('changed under 1 h ago', failed[0])
        self.assertFalse(os.path.lexists(older))
        self.assertTrue(os.path.isdir(fresh))
        self.assertTrue(os.path.isdir(touched))

    def test_an_archive_with_a_name_twice_or_one_the_folder_lacks_keeps_both(self):
        """The read-back must find each name once and nothing outside the folder: an archive that lists a name twice
        (tar -r: the first copy right, a second other one, which a restore brings back) or holds a name beside the
        folder keeps the folder. An archive this run wrote must match the folder exactly."""
        twice, beside, gone = self.backup(STAMPS[0]), self.backup(STAMPS[1]), self.backup('20261031T010000Z')
        self.backup(STAMPS[2])
        self.backup(STAMPS[3])
        name = os.path.basename(twice)
        tar = subprocess.run(['/usr/bin/tar', '--create', '--file=-', '--hard-dereference', '-C', self.backups, name],
                             check=True, capture_output=True).stdout
        other = self.mkdir('other')
        self.file(os.path.join(other, name, 'userdata', 'logs', 'server.log'), 'another log\n')
        tar_path = self.path('twice.tar')
        with open(tar_path, 'wb') as f:
            f.write(tar)
        subprocess.run(['/usr/bin/tar', '--append', f'--file={tar_path}', '-C', other,
                        f'{name}/userdata/logs/server.log'], check=True)
        with open(tar_path, 'rb') as f:
            self.tar_by_hand(twice, tar=f.read())
        self.file(os.path.join(self.backups, 'stray.txt'), 'beside the backups', days=2)
        self.tar_by_hand(beside, also=['stray.txt'])
        real = self.c.pack._write_part

        def write_then_lose_a_file(cfg, parent, folder, base, part, size):
            real(cfg, parent, folder, base, part, size)
            if base == os.path.basename(gone):
                os.unlink(os.path.join(gone, 'userdata', 'state.sqlite'))
        cfg = self.pack_cfg()
        with mock.patch.object(self.c.pack, '_write_part', write_then_lose_a_file):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        failed = sorted(line for line in lines if line.startswith('FAILED '))
        self.assertEqual(len(failed), 3, lines)
        self.assertTrue(any(name in line and 'more than once' in line for line in failed), failed)
        self.assertTrue(any(os.path.basename(beside) in line and 'stray.txt' in line for line in failed), failed)
        self.assertTrue(any(os.path.basename(gone) in line and 'state.sqlite' in line and 'not in the folder' in line
                            for line in failed), failed)
        for path in (twice, beside, gone):
            self.assertTrue(os.path.isdir(path), path)
        self.assertFalse(os.path.lexists(self.archive_of(gone)))
        self.assertEqual([n for n in os.listdir(self.backups) if n.endswith('.cleaner-part')], [])

    def crafted(self, folder, *extra):
        """The tar bytes GNU tar makes of the folder, then `extra` members appended: (name, b'bytes') for a file,
        (name, '->target') for a link."""
        tar_path = self.path(f'{os.path.basename(folder)}.tar')
        with open(tar_path, 'wb') as f:
            f.write(subprocess.run(['/usr/bin/tar', '--create', '--file=-', '--hard-dereference', '-C', self.backups,
                                    os.path.basename(folder)], check=True, capture_output=True).stdout)
        with tarfile.open(tar_path, 'a') as tar:
            for name, body in extra:
                info = tarfile.TarInfo(name)
                if isinstance(body, str):
                    info.type, info.linkname = tarfile.SYMTYPE, body[2:]
                    tar.addfile(info)
                else:
                    info.size = len(body)
                    tar.addfile(info, io.BytesIO(body))
        with open(tar_path, 'rb') as f:
            return f.read()

    def odd_names(self, name):
        """Archives a person could make that pass a check by name but restore other bytes over a file (state lens
        and security lens, round 2): a second copy under a name written another way, or written through a link."""
        evil = b'EVIL\n'
        return {'./': [(f'./{name}/userdata/state.sqlite', evil)],
                '.': [(f'{name}/./userdata/state.sqlite', evil)],
                '//': [(f'{name}/userdata//state.sqlite', evil)],
                '..': [(f'{name}/userdata/logs/../state.sqlite', evil)],
                'trailing /': [(f'{name}/userdata/new.txt/', evil)],
                'through a link': [(f'{name}/zz', '->userdata'), (f'{name}/zz/state.sqlite', evil)],
                'a link over a folder': [(f'{name}/yy/state.sqlite', evil), (f'{name}/yy', '->userdata')]}

    def test_a_name_not_in_normal_form_or_below_a_link_keeps_the_folder_in_both_modes(self):
        """The read-back refuses (the folder stays) any member name not in normal form (`./`, `.`, `//`, `..`, a
        trailing `/` on a file) and any member below a link member, both for an archive already there and for one
        this run wrote. Before, an archive already there passed with them, the folder went, and a plain `tar -x`
        then restored EVIL over userdata/state.sqlite."""
        folder = self.backup(STAMPS[0])
        name = os.path.basename(folder)
        cfg = self.pack_cfg()
        look = self.c.guard.examine(cfg, self.facts(cfg), folder, 'pack')
        self.assertIsNone(look.refusal)
        for n, (case, extra) in enumerate(self.odd_names(name).items()):
            archive = self.tar_by_hand(folder, archive=self.path(f'odd-{n}.tar.zst'), tar=self.crafted(folder, *extra))
            for exact in (False, True):
                with self.subTest(case=case, exact=exact):
                    fd = os.open(archive, os.O_RDONLY)
                    try:
                        # this run's own archive refuses any name the folder lacks; the odd names are refused first
                        why = 'normal form|below a link' + ('|not in the folder' if exact else '')
                        with self.assertRaisesRegex(self.c.facts.Untouched, why):
                            self.c.pack.verify(fd, folder, look, look.size, exact=exact)
                    finally:
                        os.close(fd)
        plain = self.tar_by_hand(folder, archive=self.path('plain.tar.zst'))
        fd = os.open(plain, os.O_RDONLY)
        try:
            self.c.pack.verify(fd, folder, look, look.size, exact=False)     # GNU tar's own names pass
        finally:
            os.close(fd)

    def test_an_archive_already_there_with_odd_names_keeps_its_folder(self):
        cases = self.odd_names('x')
        stamps = [f'202610{day:02d}T010000Z' for day in range(1, len(cases) + 1)]
        folders = {case: self.backup(stamp) for case, stamp in zip(cases, stamps)}
        self.backup(STAMPS[2])
        self.backup(STAMPS[3])
        for case, folder in folders.items():
            name = os.path.basename(folder)
            self.tar_by_hand(folder, tar=self.crafted(folder, *self.odd_names(name)[case]))
        code, lines = self.run_cleaner(self.pack_cfg())
        self.assertEqual(code, 1, lines)
        failed = [line for line in lines if line.startswith('FAILED ')]
        self.assertEqual(len(failed), len(cases), lines)
        for case, folder in folders.items():
            with self.subTest(case=case):
                self.assertTrue(os.path.isdir(folder))
                with open(os.path.join(folder, 'userdata', 'state.sqlite')) as f:
                    self.assertNotIn('EVIL', f.read())

    def test_a_folder_changed_in_the_last_hour_is_kept(self):
        young = self.backup(STAMPS[0], hours=0.5)
        self.backup(STAMPS[1])
        self.backup(STAMPS[2])
        self.assertKept(self.planned(), young, 'changed under 1 h ago')

    def test_in_use_or_marked_is_kept(self):
        busy, marked, git = (self.backup(stamp) for stamp in STAMPS[:3])
        self.backup(STAMPS[3])
        self.backup('20261128T010000Z')
        self.busy.update(self.c.facts.ancestors(os.path.join(busy, 'userdata')))
        self.file(os.path.join(marked, 'KEEP'), days=2)
        os.makedirs(os.path.join(git, 'repo', '.git'))
        self.age(git, 2)
        plan = self.planned()
        self.assertKept(plan, busy, 'in use')
        self.assertKept(plan, marked, 'KEEP file')
        self.assertKept(plan, git, 'another git folder inside')

    def test_no_room_is_refused_before_anything_is_written_and_a_full_disk_stops_it(self):
        folders = [self.backup(stamp) for stamp in STAMPS[:3]]
        with mock.patch.object(self.c.pack, '_free', lambda path: 10):
            self.assertKept(self.planned(), folders[0], 'disk too full')
        cfg = self.pack_cfg()
        # Room enough at the plan and the last check (_free), then the disk fills while the archive is written.
        with mock.patch.object(self.c.pack, '_free', lambda path: 1 << 50), \
                mock.patch.object(self.c.pack, 'FREE_EVERY', 1), mock.patch.object(self.c.pack, 'free_bytes', lambda fd: 10):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('too full', '\n'.join(lines))
        self.assertTrue(os.path.isdir(folders[0]))
        self.assertEqual([n for n in os.listdir(self.backups) if n.endswith(('.tar.zst', '.cleaner-part'))], [])

    def test_a_tar_that_fails_or_a_file_made_after_the_check_leaves_the_folder_whole(self):
        folders = [self.backup(stamp) for stamp in STAMPS[:3]]
        failing = self.file(self.path('bin-tar'), '#!/bin/sh\necho "tar: cannot read" >&2\nexit 2\n')
        os.chmod(failing, 0o755)
        cfg = self.pack_cfg()
        with mock.patch.object(self.c.pack, 'TAR', failing):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('cannot read', '\n'.join(lines))
        late = os.path.join(folders[0], 'userdata', 'late.txt')
        with self.swap_after_the_last_check(folders[0], lambda path: self.file(late)):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('not there at the last check', '\n'.join(lines))
        self.assertTrue(os.path.isfile(late))
        self.assertTrue(os.path.isfile(os.path.join(folders[0], 'userdata', 'state.sqlite')))
        self.assertEqual([n for n in os.listdir(self.backups) if n.endswith(('.tar.zst', '.cleaner-part'))], [])

    def test_a_backup_folder_that_clashes_or_must_stay_is_refused(self):
        for section in ({'mustKeep': [self.backups]},
                        {'clones': {'roots': [{'root': self.backups}]}}):
            with self.subTest(section=section), self.assertRaises(machine_file.MachineFileError):
                self.cfg(backups={'folder': self.backups}, **section)


MUTATIONS = {
    'pack: the rule runs': ('rules', 'pack.RULE: pack.plan_pack}', '}', Pack,
                            'test_the_newest_two_stay_and_older_ones_are_packed_read_back_and_removed'),
    'pack: the newest stay': ('pack', 'if index < cfg.backup_keep:\n                plan.kept', 'if False:\n                plan.kept',
                              Pack, 'test_the_newest_two_stay_and_older_ones_are_packed_read_back_and_removed'),
    'pack: read back first': ('pack', 'verify(fd, path, item.look, item.size, exact=made is not None)', 'pass', Pack,
                              'test_an_archive_that_differs_from_its_folder_keeps_both'),
    'pack: every folder entry in the archive': ('pack', 'if left:\n        missing', 'if False:\n        missing', Pack,
                                                'test_an_archive_that_differs_from_its_folder_keeps_both'),
    'pack: the same bytes': ('pack', "ok = digest.hexdigest() == _file_sha(parent_dir, name, st)", 'ok = True', Pack,
                             'test_an_archive_that_differs_from_its_folder_keeps_both'),
    'pack: other names do not count': ("pack", "if base.endswith('.tar') or '.tar.' in base:\n                continue",
                                       "if False:\n                continue", Pack, 'test_archives_and_other_names_are_never_touched'),
    'pack: a part file left behind': ('pack', 'found = PART_NAME.match(name)\n        if found is None:\n            continue',
                                      'continue', Pack, 'test_a_part_file_an_earlier_run_left_is_removed_and_the_folder_packed_again'),
    'pack: quiet for an hour': ('pack', "if age < QUIET_HOURS * 3600:\n        return Refusal(f'changed under {QUIET_HOURS} h ago', f'something",
                                "if False:\n        return Refusal(f'changed under {QUIET_HOURS} h ago', f'something", Pack,
                                'test_a_folder_changed_in_the_last_hour_is_kept'),
    'pack: an archive already there is quiet': ('pack', "if age < QUIET_HOURS * 3600:\n        return Refusal(f'changed under {QUIET_HOURS} h ago', f'{os",
                                                 "if False:\n        return Refusal(f'changed under {QUIET_HOURS} h ago', f'{os", Pack,
                                                 'test_an_archive_already_there_is_quiet_and_synced_before_it_is_trusted'),
    'pack: quiet again before the read-back': ('pack', "if refusal is not None:\n                    raise Untouched(f'{refusal.code}",
                                               "if False:\n                    raise Untouched(f'{refusal.code}", Pack,
                                               'test_an_archive_already_there_is_quiet_and_synced_before_it_is_trusted'),
    'pack: synced before the read-back': ('pack', '                os.fsync(fd)\n            item.look.checked',
                                          '                pass\n            item.look.checked', Pack,
                                          'test_an_archive_already_there_is_quiet_and_synced_before_it_is_trusted'),
    'pack: each name once': ('pack', 'if name in names:', 'if False:', Pack,
                             'test_an_archive_with_a_name_twice_or_one_the_folder_lacks_keeps_both'),
    'pack: names in normal form': ('pack', "    if name.startswith('/') or name.endswith('/') or any(part in ('', '.', '..') for part in name.split('/')):",
                                   '    if False:', Pack, 'test_a_name_not_in_normal_form_or_below_a_link_keeps_the_folder_in_both_modes'),
    'pack: normal form before the folder is gone': ('pack', "    if name.startswith('/') or name.endswith('/') or any(part in ('', '.', '..') for part in name.split('/')):",
                                                    '    if False:', Pack, 'test_an_archive_already_there_with_odd_names_keeps_its_folder'),
    'pack: never below a link member': ('pack', 'if through or (member.issym() and name in above):', 'if member.issym() and name in above:',
                                        Pack, 'test_a_name_not_in_normal_form_or_below_a_link_keeps_the_folder_in_both_modes'),
    'pack: never a link over a folder member': ('pack', 'if through or (member.issym() and name in above):', 'if through:',
                                                Pack, 'test_a_name_not_in_normal_form_or_below_a_link_keeps_the_folder_in_both_modes'),
    'pack: nothing beside the folder': ('pack', "if name != top and not name.startswith(top + '/'):", 'if False:', Pack,
                                        'test_an_archive_with_a_name_twice_or_one_the_folder_lacks_keeps_both'),
    'pack: what this run wrote, exactly': ('pack', 'if exact:\n                            raise', 'if False:\n                            raise',
                                           Pack, 'test_an_archive_with_a_name_twice_or_one_the_folder_lacks_keeps_both'),
    'pack: keep counts folders': ('pack', 'return enumerate(backup for backup in backups if backup[2])',
                                  'return ((i, b) for i, b in enumerate(backups) if b[2])', Pack,
                                  'test_the_newest_folders_stay_when_the_newest_backups_are_archives'),
    'pack: the guard has the last word': ('pack', "look = guard.examine(cfg, facts, path, 'pack')\n    if look.refusal is not None:\n        return look.refusal, look",
                                          "look = guard.examine(cfg, facts, path, 'pack')", Pack, 'test_in_use_or_marked_is_kept'),
    'pack: room before it starts': ('pack', 'if free < _needed(cfg, look.size):', 'if False:', Pack,
                                    'test_no_room_is_refused_before_anything_is_written_and_a_full_disk_stops_it'),
    'pack: room while it packs': ('pack', 'if free < cfg.keep_free:', 'if False:', Pack,
                                  'test_no_room_is_refused_before_anything_is_written_and_a_full_disk_stops_it'),
    'pack: only what the check saw': ('pack', "if here != path and (st.st_dev != look.ident[0] or st.st_ino not in look.seen):",
                                      'if False:', Pack, 'test_a_tar_that_fails_or_a_file_made_after_the_check_leaves_the_folder_whole'),
    'pack: archives only owner-readable': ('pack', 'os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600', 'os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644',
                                           Pack, 'test_the_newest_two_stay_and_older_ones_are_packed_read_back_and_removed'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
