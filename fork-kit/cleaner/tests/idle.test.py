"""The `idle` rule (lib/cleaner/idle.py) and its keys (config.py). Every folder lives in the test's own temporary
folder. The state cases: a second run (nothing left to do), an entry that changes or becomes one of the newest
between the plan and its delete (the last check keeps it, and reads only that entry), an entry inside a git work tree
(only what git ignores goes), an entry that is or holds a clone (never taken), a KEEP file above, and a machine file
without the section (the rule looks at nothing). A delete stopped half-way (a failure or a killed run, then a new
run) and an entry whose folder or inode times alone changed (chmod, a move out and back) take no place among the
newest that stay. The newest are ranked by when each entry was made: a copy that keeps its source's file times
(cp -a) and rotated copies of unchanged data rank right, one born with the last that stays stays too, and where a
birth time cannot be read every entry stays. RedCheck breaks each rule in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/idle.test.py
"""
import os, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402


class Case(fx.Case):
    c = fx.load()

    def server(self, *parts, days=30, depth=1, holds='server.properties'):
        """A test-server folder at `parts`, `holds` `depth` folders down, all of it `days` days old."""
        top = self.mkdir(*parts)
        self.file(os.path.join(top, *(['run'] * (depth - 1)), holds), 'motd=test')
        self.file(os.path.join(top, 'world', 'level.dat'), 'level')
        return self.age(top, days)

    def tick(self, path):
        """Waits until an entry made now is born after `path`: the kernel's file times move in steps of a few ms, so
        entries made one after the other may share a birth time, and those tie (all stay)."""
        born = getattr(self.c.idle, 'birth_time', None)
        if born is None:            # a copy of the code that ranks by something else
            time.sleep(0.02)
            return path
        then, probe = born(path, os.lstat(path)), self.path('.tick')
        for _ in range(200):
            os.mkdir(probe)
            now = born(probe, os.lstat(probe))
            os.rmdir(probe)
            if then is None or now is None or now > then:
                return path
            time.sleep(0.005)
        raise AssertionError(f'the birth time never moved past {path}')

    def idle_cfg(self, *folders, **section):
        return self.cfg(idle={'folders': list(folders)}, **section)

    def servers(self, **over):
        return {'root': self.path('plugins', '*', '.local'), 'holds': ['server.properties'], 'days': 14, **over}


class Idle(Case):
    def test_without_the_section_nothing_is_looked_at(self):
        self.server('plugins', 'a', '.local', 'one')
        for cfg in (self.cfg(), self.idle_cfg()):
            self.assertEqual(cfg.idle_roots, frozenset())
            plan = self.plan(cfg)
            self.assertEqual((plan.items, plan.kept), ([], []))
        self.assertTrue(os.path.isdir(self.path('plugins', 'a', '.local', 'one')))

    def test_a_server_idle_for_its_days_goes_and_the_rest_stay(self):
        gone = [self.server('plugins', 'a', '.local', 'one'), self.server('plugins', 'b', '.local', 'two', depth=3)]
        stay = [self.server('plugins', 'a', '.local', 'young', days=3),
                self.server('plugins', 'a', '.local', 'deep', depth=5),          # deeper than `depth` looks
                self.server('plugins', 'a', '.local', 'notes', holds='README'),  # holds no server.properties
                self.server('plugins', 'a', '.local', '.cache'),                 # hidden: never
                self.server('plugins', 'a', 'elsewhere')]                        # not in a folder of the rule
        self.age(self.file(self.path('plugins', 'a', '.local', 'server.properties')), 30)   # a file holds nothing
        cfg = self.idle_cfg(self.servers())
        plan = self.plan(cfg)
        for path in gone:
            self.assertIn('.local: 14 days)', self.assertDeletes(plan, path, 'idle').why)
        for path in stay:
            self.assertNotCandidate(plan, path)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual([p for p in gone + stay if os.path.lexists(p)], stay)
        code, lines = self.run_cleaner(cfg)                      # runs again: nothing left to do
        self.assertEqual((code, [line for line in lines if line.startswith('deleted ')]), (0, []))

    def test_the_run_folders_fork_precheck_keeps_go_7_days_after_they_last_changed(self):
        """#2387: built in, with no idle section: fork-precheck keeps a run folder after a failure, and they never
        grow without end. Its other entries stay; a must-keep path over it leaves it out (it may only keep more)."""
        runs = ('home', '.local', 'state', 'fork-precheck', 'runs')
        old = self.age(self.file(os.path.join(self.mkdir(*runs, 'run-20261201T000000Z-a1'), 'rerun.sh'), 'x'), 8)
        young = self.age(self.file(os.path.join(self.mkdir(*runs, 'run-20261220T000000Z-b2'), 'rerun.sh'), 'x'), 3)
        other = self.age(self.mkdir(*runs, 'notes'), 30)
        self.age(os.path.dirname(old), 8)
        self.age(os.path.dirname(young), 3)
        plan = self.plan(self.cfg())
        self.assertIn('runs: 7 days)', self.assertDeletes(plan, os.path.dirname(old), 'idle').why)
        for path in (os.path.dirname(young), other):
            self.assertNotCandidate(plan, path)
        code, lines = self.run_cleaner(self.cfg())
        self.assertEqual(code, 0, lines)
        self.assertEqual([os.path.lexists(p) for p in (os.path.dirname(old), os.path.dirname(young), other)],
                         [False, True, True])
        keep = self.cfg(mustKeep=[os.path.join(self.home, '.local', 'state')])
        self.assertEqual(keep.idle_roots, frozenset())

    def test_the_newest_change_inside_counts(self):
        one = self.server('plugins', 'a', '.local', 'one')
        cfg = self.idle_cfg(self.servers())
        self.assertDeletes(self.plan(cfg), one)
        region = self.file(os.path.join(one, 'world', 'region.mca'))
        self.age(one, 30)
        self.age(region, 2)
        self.assertNotCandidate(self.plan(cfg), one)

    def test_its_newest_stay_and_names_pick_the_group(self):
        root = self.mkdir('backups')
        made = [self.tick(self.age(self.file(os.path.join(root, f'copy-{n}.tar')), days))
                for n, days in ((1, 40), (2, 30), (3, 20))]
        other = self.age(self.file(os.path.join(root, 'switch-1.tar')), 40)
        cfg = self.idle_cfg({'root': root, 'names': ['copy-*'], 'days': 7, 'keepNewest': 2})
        plan = self.plan(cfg)
        self.assertIn('its 2 newest stay', self.assertDeletes(plan, made[0], 'idle').why)
        for path in made[1:] + [other]:
            self.assertNotCandidate(plan, path)

    def test_a_folder_entry_that_comes_first_takes_the_name(self):
        root, other = self.mkdir('backups'), self.mkdir('other')
        old = self.age(self.file(os.path.join(root, 'copy-1.tar')), 40)
        there = self.age(self.file(os.path.join(other, 'copy-1.tar')), 40)
        cfg = self.idle_cfg({'root': root, 'names': ['copy-*'], 'days': 60}, {'root': root, 'days': 7},
                            {'root': other, 'days': 7})
        plan = self.plan(cfg)
        self.assertNotCandidate(plan, old)
        self.assertDeletes(plan, there, 'idle')

    def test_an_entry_that_cannot_be_read_never_pushes_another_out_of_the_newest(self):
        root = self.mkdir('backups')
        locked = self.mkdir('backups', 'copy-9')
        self.file(os.path.join(locked, 'server.properties'))
        old = self.server('backups', 'copy-1', days=40)
        self.age(locked, 40)
        os.chmod(locked, 0)
        cfg = self.idle_cfg({'root': root, 'holds': ['server.properties'], 'days': 7, 'keepNewest': 1})
        plan = self.plan(cfg)
        self.assertKept(plan, locked, 'could not read')
        self.assertNotCandidate(plan, old)

    def test_the_hard_refusals_hold_here_too(self):
        one = self.server('plugins', 'a', '.local', 'one')
        self.age(self.file(os.path.join(one, 'forwarding.secret')), 30)
        self.age(one, 30)
        self.assertKept(self.plan(self.idle_cfg(self.servers())), one, 'credential name')

    def test_a_keep_file_above_or_in_its_folder_keeps_all(self):
        one = self.server('plugins', 'a', '.local', 'one')
        cfg = self.idle_cfg(self.servers())
        for keep in (self.path('plugins', 'KEEP'), self.path('plugins', 'a', '.local', 'KEEP')):
            with self.subTest(keep=keep):
                self.file(keep, 'for the audit')
                self.assertKept(self.plan(cfg), os.path.dirname(one), 'KEEP file')
                os.unlink(keep)
        self.assertDeletes(self.plan(cfg), one)

    def test_a_root_inside_git_metadata_is_refused(self):
        for kind in ('checkout', 'linked worktree', 'separate git dir'):
            with self.subTest(kind=kind):
                repo = self.mkdir(kind, 'repo')
                gitdir = os.path.join(repo, '.git')
                init = ['init', '-q', '-b', 'main']
                if kind == 'separate git dir':
                    gitdir = self.path(kind, 'metadata')
                    init.extend(['--separate-git-dir', gitdir])
                self.git(repo, *init)
                self.git(repo, 'commit', '-qm', 'initial', '--allow-empty')
                root = os.path.join(gitdir, 'refs', 'heads')
                if kind == 'linked worktree':
                    self.git(repo, 'worktree', 'add', '-qb', 'topic', self.path(kind, 'topic'))
                    root = os.path.join(gitdir, 'worktrees', 'topic')
                self.age(root, 30)
                cfg = self.idle_cfg({'root': root, 'days': 14})
                self.assertKept(self.plan(cfg), root, 'git folder')
                before = sorted(os.listdir(root))
                code, lines = self.run_cleaner(cfg)
                self.assertEqual(code, 0, lines)
                self.assertEqual(sorted(os.listdir(root)), before)

    def test_in_a_git_work_tree_only_what_git_ignores_goes(self):
        repo = self.mkdir('plugins')
        self.git(repo, 'init', '-q')
        self.file(os.path.join(repo, '.gitignore'), 'a/.local/\n')
        self.git(repo, 'add', '.gitignore')
        self.git(repo, 'commit', '-qm', 'ignore')
        ignored = self.server('plugins', 'a', '.local', 'one')
        untracked = self.server('plugins', 'b', '.local', 'two')         # not ignored: git would see it go
        tracked = self.server('plugins', 'a', '.local', 'three')
        self.git(repo, 'add', '-f', os.path.join('a', '.local', 'three', 'server.properties'))
        self.git(repo, 'commit', '-qm', 'tracked')                       # clean: only ls-files sees it
        self.age(tracked, 30)
        cfg = self.idle_cfg(self.servers())
        plan = self.plan(cfg)
        item = self.assertDeletes(plan, ignored, 'idle')
        self.assertKept(plan, untracked, 'git folder')
        self.assertKept(plan, tracked, 'git folder')

        with self.subTest(checkout='redirected work tree'):
            other = self.mkdir('elsewhere')
            self.git(repo, 'config', 'core.worktree', other)
            try:
                plan = self.plan(cfg)
                refusal = self.c.rules.recheck(cfg, self.facts(cfg), item)
            finally:
                self.git(repo, 'config', '--unset', 'core.worktree')
            self.assertKept(plan, untracked, 'git folder')
            self.assertIsNotNone(refusal)
            self.assertEqual(refusal.code, 'git folder')

        with self.subTest(checkout='symlinked Git directory'):
            dotgit = os.path.join(repo, '.git')
            metadata = self.path('metadata')
            os.rename(dotgit, metadata)
            os.symlink(metadata, dotgit)
            plan = self.plan(cfg)
            self.assertKept(plan, os.path.dirname(ignored), 'git folder')
            self.assertNotCandidate(plan, ignored)

    def test_the_last_check_reads_it_all_again(self):
        root = self.mkdir('backups')
        old = self.tick(self.server('backups', 'copy-1', days=40))
        self.server('backups', 'copy-2', days=30)
        cfg = self.idle_cfg({'root': root, 'days': 7, 'keepNewest': 1})
        item = self.assertDeletes(self.plan(cfg), old)
        facts = self.facts(cfg)
        self.assertIsNone(self.c.rules.recheck(cfg, facts, item))
        os.rename(self.path('backups', 'copy-2'), self.path('backups', 'gone-2'))    # copy-1 is the newest now
        cfg = self.idle_cfg({'root': root, 'names': ['copy-*'], 'days': 7, 'keepNewest': 1})
        self.assertEqual(self.c.rules.recheck(cfg, facts, item).code, 'not a candidate')
        os.rename(self.path('backups', 'gone-2'), self.path('backups', 'copy-2'))
        self.age(self.file(os.path.join(old, 'world', 'new.dat')), 1)            # changed since the plan
        self.assertEqual(self.c.rules.recheck(cfg, facts, item).code, 'not a candidate')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(old))

    def backups(self, *days):
        """copy-1, copy-2, ... in `backups`, each a folder of two files, `days` days old each."""
        made = []
        for n, old in enumerate(days, 1):
            d = self.mkdir('backups', f'copy-{n}')
            self.file(os.path.join(d, 'a.bin'))
            self.file(os.path.join(d, 'b.bin'))
            made.append(self.tick(self.age(d, old)))
        return made

    def intact(self, made):
        return [os.path.basename(d) for d in made
                if os.path.isfile(os.path.join(d, 'a.bin')) and os.path.isfile(os.path.join(d, 'b.bin'))]

    def test_a_delete_stopped_part_way_takes_no_place_among_the_newest(self):
        real = self.c.rules.delete
        for stop, by_hand in ((OSError(5, 'Input/output error'), False), (SystemExit(9), False),
                              (OSError(5, 'Input/output error'), True)):
            with self.subTest(stop=repr(stop), journal_line_deleted=by_hand):
                self.fresh_backups()
                made = self.backups(40, 30, 20, 10)
                cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 2})

                def dies(item):
                    if item.path == made[0]:
                        os.unlink(os.path.join(item.path, 'a.bin'))     # the delete stops after one file
                        raise stop
                    real(item)
                with mock.patch.object(self.c.rules, 'delete', dies):
                    try:
                        self.run_cleaner(cfg)
                    except SystemExit:
                        pass                    # the run was killed: its journal line stays, a new run starts
                left = ['copy-1', 'copy-3', 'copy-4'] if isinstance(stop, OSError) else ['copy-1', 'copy-2', 'copy-3', 'copy-4']
                self.assertEqual([os.path.basename(d) for d in made if os.path.lexists(d)], left)
                self.assertEqual(self.intact(made), left[1:])
                if by_hand:                     # a person deletes its line to have it judged again
                    self.c.engine.write_journal(cfg, [])
                self.run_cleaner(cfg)
                self.run_cleaner(cfg)
                self.assertEqual(self.intact(made), ['copy-3', 'copy-4'])

    def fresh_backups(self):
        import shutil
        shutil.rmtree(self.path('backups'), ignore_errors=True)
        cfg = self.idle_cfg()
        os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
        self.c.engine.write_journal(cfg, [])

    def test_a_half_deleted_entry_in_the_journal_takes_no_place_among_the_newest(self):
        made = self.backups(40, 30, 20)
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 2})
        self.assertDeletes(self.plan(cfg), made[0])
        os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
        half = [{'kind': 'path', 'path': made[1], 'rule': 'idle', 'at': 'then'}]
        self.c.engine.write_journal(cfg, half)
        plan = self.plan(cfg)
        for path in made:                   # copy-1 is one of the two whole copies that stay now
            self.assertEqual([i for i in plan.items if i.path == path], [])
        inside = os.path.join(made[2], 'b.bin')     # a delete of another rule stopped inside one
        self.c.engine.write_journal(cfg, half + [{'kind': 'path', 'path': inside, 'rule': 'tmp', 'at': 'then'}])
        plan = self.plan(cfg)
        self.assertKept(plan, made[2], 'half deleted', inside)
        self.assertEqual([i for i in plan.items if i.path in made], [])
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)    # half deleted: a person has to look
        self.assertTrue(all(os.path.isdir(d) for d in made))
        # Between the plan and the delete: a delete started on the entry itself, or on one of the newest that stay.
        self.c.engine.write_journal(cfg, [])
        item = self.assertDeletes(self.plan(cfg), made[0])
        facts = self.facts(cfg)
        for half, code in ((made[0], 'half deleted'), (os.path.join(made[0], 'a.bin'), 'half deleted'),
                           (made[1], 'not a candidate')):
            with self.subTest(half=half):
                self.c.engine.write_journal(cfg, [{'kind': 'path', 'path': half, 'rule': 'idle', 'at': 'then'}])
                self.assertEqual(self.c.rules.recheck(cfg, facts, item).code, code)
        self.c.engine.write_journal(cfg, [])
        self.assertIsNone(self.c.rules.recheck(cfg, facts, item))

    def test_a_folder_with_no_file_in_it_ranks_below_one_with_files(self):
        old = self.server('backups', 'copy-1', days=40)
        empty = self.age(self.mkdir('backups', 'copy-2', 'world'), 20)      # its files are gone, its folders newer
        self.age(os.path.dirname(empty), 20)
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 1})
        plan = self.plan(cfg)
        self.assertDeletes(plan, os.path.dirname(empty), 'idle')
        self.assertNotCandidate(plan, old)

    def test_a_folder_or_inode_time_alone_never_makes_an_entry_newer(self):
        for how in ('chmod', 'move'):
            with self.subTest(how=how):
                self.fresh_backups()
                made = self.backups(40, 30, 20, 10)
                cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 2})
                bumped = set()      # the inode times a real chmod -R or rename sets to now (the fixture's are mtime)
                if how == 'chmod':
                    for top, dirs, files in os.walk(made[0]):
                        for n in [''] + dirs + files:
                            os.chmod(os.path.join(top, n), 0o700 if n in dirs or not n else 0o600)
                            bumped.add(os.lstat(os.path.join(top, n)).st_ino)
                else:
                    os.rename(made[0], self.path('copy-1.away'))
                    os.rename(self.path('copy-1.away'), made[0])
                    bumped.add(os.lstat(made[0]).st_ino)
                now = self.now
                inode = lambda st: now if st.st_ino in bumped else st.st_mtime
                with mock.patch.object(self.c.guard, 'changed', inode):
                    plan = self.plan(cfg)
                    self.assertDeletes(plan, made[1], 'idle')
                    for path in made[2:]:
                        self.assertNotCandidate(plan, path)
                    self.run_cleaner(cfg)
                self.assertEqual(self.intact(made), ['copy-1', 'copy-3', 'copy-4'])   # copy-1: changed now, so not yet

    def left(self, root='backups'):
        return sorted(os.listdir(self.path(root)))

    def test_a_copy_ranks_by_when_it_was_made_not_by_the_times_of_its_files(self):
        # cp -a, rsync -a and tar x keep the source's file times: the October copy still holds a log that was
        # rotated away before the November copy was made, so its newest file is newer than any in November's.
        old = self.mkdir('backups', 'app-2026-10-01')
        self.file(os.path.join(old, 'app.jar'), days=60)
        self.file(os.path.join(old, 'run.log'), days=50)
        self.age(self.tick(old), 50)
        new = self.mkdir('backups', 'app-2026-11-01')
        self.file(os.path.join(new, 'app.jar'), days=60)
        os.utime(new, (self.now - 20 * fx.DAY,) * 2)
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 1})
        self.assertDeletes(self.plan(cfg), old, 'idle')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual((code, self.left()), (0, ['app-2026-11-01']), lines)
        self.run_cleaner(cfg)                               # runs again: the newest copy still stays
        self.assertEqual(self.left(), ['app-2026-11-01'])

    def test_rotated_copies_rank_by_when_each_was_made(self):
        # logrotate style: state.1 is the newest; each round renames the others up and makes a new state.1. The data
        # did not change, so every copy has the same file times; a rename keeps when the copy was made.
        for _ in range(3):
            for n in (2, 1):
                if os.path.isdir(self.path('backups', f'state.{n}')):
                    os.rename(self.path('backups', f'state.{n}'), self.path('backups', f'state.{n + 1}'))
            made = self.mkdir('backups', 'state.1')
            self.file(os.path.join(made, 'a'), days=60)
            self.tick(self.age(made, 60))
        for n, days in ((1, 10), (2, 20), (3, 30)):
            os.utime(self.path('backups', f'state.{n}'), (self.now - days * fx.DAY,) * 2)
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 1})
        code, lines = self.run_cleaner(cfg)
        self.assertEqual((code, self.left()), (0, ['state.1']), lines)

    def test_an_entry_born_with_the_last_that_stays_stays_too(self):
        made = self.backups(40, 30, 20, 10)
        born = dict(zip(made, (100.0, 200.0, 200.0, 300.0)))   # copy-2 and copy-3 were made in the same tick
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 2})
        with mock.patch.object(self.c.idle, 'birth_time', lambda path, st: born[path]):
            plan = self.plan(cfg)
            item = self.assertDeletes(plan, made[0], 'idle')
            for path in made[1:]:
                self.assertNotCandidate(plan, path)
            self.assertEqual([path for path, _ in item.stay], [made[3], made[2], made[1]])
            self.assertIsNone(self.c.rules.recheck(cfg, self.facts(cfg), item))
            self.run_cleaner(cfg)
        self.assertEqual(self.left(), ['copy-2', 'copy-3', 'copy-4'])

    def test_without_a_birth_time_nothing_of_that_folder_entry_is_ranked_or_taken(self):
        made = self.backups(40, 30, 20, 10)
        young = self.tick(self.age(self.mkdir('backups', 'copy-5'), 1))
        self.file(os.path.join(young, 'a.bin'))
        real = self.c.idle.birth_time
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 2})
        with mock.patch.object(self.c.idle, 'birth_time', lambda path, st: None if path == made[2] else real(path, st)):
            plan = self.plan(cfg)
            for path in made:
                self.assertKept(plan, path, 'could not read', f'the birth time of {made[2]}')
            self.assertEqual([k for k in plan.kept if k.path == young], [])     # too young to be taken: not named
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(self.left(), ['copy-1', 'copy-2', 'copy-3', 'copy-4', 'copy-5'], lines)
            nothing = self.idle_cfg({'root': self.path('backups'), 'days': 7})       # no ranking: no birth time needed
            self.assertDeletes(self.plan(nothing), made[0], 'idle')

    def test_a_birth_time_is_read_or_said_unknown(self):
        made = self.mkdir('backups', 'copy-1')
        st, before = os.lstat(made), self.c.idle.birth_time
        born = before(made, st)
        if born is None:
            self.skipTest('this file system keeps no birth time')
        self.assertLess(abs(born - time.time()), 60)
        os.rename(made, self.path('backups', 'copy-0'))
        self.mkdir('backups', 'copy-1')
        self.assertIsNone(before(made, st))                 # another entry now has its name
        zero = self.file(self.path('bin', 'stat'), f'#!{sys.executable} -I\nimport os, sys\n'
                         'st = os.lstat(sys.argv[-1])\nprint(st.st_dev, st.st_ino, 0)\n')    # a file system without one
        os.chmod(zero, 0o755)
        for stat_command in (zero, self.path('bin', 'no-such-stat')):
            with self.subTest(stat=stat_command), mock.patch.object(self.c.idle, 'STAT', stat_command):
                self.assertIsNone(self.c.idle.birth_time(made, os.lstat(made)))

    def test_an_entry_that_is_or_holds_a_clone_is_never_taken(self):
        root = self.mkdir('projects')
        clone = self.clone('game', into=root)                   # clean, everything pushed
        self.file(os.path.join(clone, 'local', 'world', 'level.dat'), 'a world git ignores')
        shelf = self.mkdir('projects', 'shelf')
        deep = self.clone('old', into=shelf)
        self.file(os.path.join(deep, 'local', 'server.properties'), 'motd=test')
        bare = self.mkdir('projects', 'mirror.git')
        self.git(bare, 'init', '-q', '--bare')
        plain = self.server('projects', 'plain', days=40)
        for d in (clone, shelf, bare):
            self.age(d, 40)
        for folder in ({'root': root, 'days': 7}, {'root': root, 'days': 7, 'holds': ['server.properties']}):
            with self.subTest(folder=folder):
                plan = self.plan(self.idle_cfg(folder))
                self.assertDeletes(plan, plain, 'idle')
                self.assertKept(plan, shelf, 'git folder', 'old')
                if not folder.get('holds'):
                    self.assertKept(plan, clone, 'git folder', "worktrees rule's")
                    self.assertKept(plan, bare, 'git folder')
        self.run_cleaner(self.idle_cfg({'root': root, 'days': 7}))
        self.assertTrue(all(os.path.isdir(d) for d in (clone, deep, bare)))
        self.assertTrue(os.path.isfile(os.path.join(clone, 'local', 'world', 'level.dat')))
        self.assertFalse(os.path.lexists(plain))

    def test_the_last_check_reads_only_that_entry(self):
        made = self.backups(40, 30, 20, 10)
        cfg = self.idle_cfg({'root': self.path('backups'), 'days': 7, 'keepNewest': 2})
        item = self.assertDeletes(self.plan(cfg), made[0])
        facts = self.facts(cfg)
        read, scandir, listdir = [], os.scandir, os.listdir
        def scan(path='.'):
            read.append(os.fspath(path))
            return scandir(path)
        def names(path='.'):
            read.append(os.fspath(path))
            return listdir(path)
        with mock.patch.object(os, 'scandir', scan), mock.patch.object(os, 'listdir', names):
            self.assertIsNone(self.c.rules.recheck(cfg, facts, item))
        self.assertEqual(sorted({p for p in read if not p.startswith(made[0])}), [])
        self.assertIn(made[0], read)

    def test_its_folders_are_checked_when_the_config_is_read(self):
        self.mkdir('plugins', 'a', '.local')
        self.mkdir('home', 'work')
        bad = [{'root': self.path('plugins', '*', '.local'), 'days': 6},             # under the floor
               {'root': self.path('plugins', '*', '.local'), 'days': 14, 'names': []},
               {'root': self.path('plugins', '[a]', '.local'), 'days': 14},
               {'root': self.path('plugins', '*', '.local'), 'days': 14, 'holds': ['*.properties']},
               {'root': self.path('plugins', '*', '.local'), 'days': 14, 'depth': 9},
               {'root': os.path.dirname(self.home) + '/*', 'days': 14},              # matches the home folder
               {'root': self.path('home', '.claude'), 'days': 14}]
        self.mkdir('home', '.claude')
        for folder in bad:
            with self.subTest(folder=folder), self.assertRaises(machine_file.MachineFileError):
                self.idle_cfg(folder)
        with self.assertRaises(machine_file.MachineFileError):        # another rule's folder
            self.idle_cfg({'root': self.trees, 'days': 14}, worktrees={'repos': [{'root': self.trees, 'github': fx.REPO}]})
        with self.assertRaises(machine_file.MachineFileError):        # one folder of the rule inside another
            self.idle_cfg({'root': self.path('plugins'), 'days': 14}, {'root': self.path('plugins', 'a'), 'days': 14})
        cfg = self.idle_cfg(self.servers())
        self.assertEqual(cfg.idle_roots, frozenset({self.path('plugins', 'a', '.local')}))
        self.assertIn(self.path('plugins', 'a', '.local'), cfg.roots())


MUTATIONS = {
    'idle: its own folders': ('idle', 'if root in folder.roots and matches(name, folder.names):',
                              'if matches(name, folder.names):', Idle, 'test_a_folder_entry_that_comes_first_takes_the_name'),
    'idle: days': ('idle', 'if age < folder.days * DAY:', 'if False:', Idle, 'test_the_newest_change_inside_counts'),
    'idle: hidden never': ('idle', 'if matches(name, NEVER):', 'if False:', Idle, 'test_a_server_idle_for_its_days_goes_and_the_rest_stay'),
    'idle: holds': ('idle', 'if not folder and entry.name in names:', 'if True:', Idle,
                    'test_a_server_idle_for_its_days_goes_and_the_rest_stay'),
    'idle: depth': ('idle', 'for _ in range(depth):', 'for _ in range(9):', Idle,
                    'test_a_server_idle_for_its_days_goes_and_the_rest_stay'),
    'idle: newest stay': ('idle', 'entries[cut:]', 'entries', Idle, 'test_its_newest_stay_and_names_pick_the_group'),
    'idle: the first entry': ('idle', '    for folder in cfg.idle_folders:', '    for folder in reversed(cfg.idle_folders):',
                              Idle, 'test_a_folder_entry_that_comes_first_takes_the_name'),
    'idle: unread is the oldest': ('idle', 'FILES, NO_FILES, UNREAD_RANK = 2, 1, 0', 'FILES, NO_FILES, UNREAD_RANK = 2, 1, 3',
                                   Idle, 'test_an_entry_that_cannot_be_read_never_pushes_another_out_of_the_newest'),
    'idle: ranked by birth': ('idle', '(FILES if has_file(path, st) else NO_FILES, born)', '(FILES, top)', Idle,
                              'test_a_folder_or_inode_time_alone_never_makes_an_entry_newer'),
    'idle: a stopped delete ranks by birth': ('idle', '(FILES if has_file(path, st) else NO_FILES, born)', '(FILES, top)',
                                              Idle, 'test_a_delete_stopped_part_way_takes_no_place_among_the_newest'),
    'idle: a copy ranks by birth': ('idle', '(FILES if has_file(path, st) else NO_FILES, born)',   # by its newest file
                                    '(FILES, max(e.stat().st_mtime for e in os.scandir(path)))', Idle,
                                    'test_a_copy_ranks_by_when_it_was_made_not_by_the_times_of_its_files'),
    'idle: a rotated copy ranks by birth': ('idle', 'entries.sort(key=lambda e: (e[0] or (0, 0.0), e[1]), reverse=True)',
                                            'entries.sort(key=lambda e: e[1], reverse=True)', Idle,
                                            'test_rotated_copies_rank_by_when_each_was_made'),
    'idle: no file ranks below': ('idle', '(FILES if has_file(path, st) else NO_FILES, born)', '(FILES, born)', Idle,
                                  'test_a_folder_with_no_file_in_it_ranks_below_one_with_files'),
    'idle: a folder only holds no file': ('idle', '                if entry.is_dir(follow_symlinks=False):\n                    stack.append(entry.path)\n                else:',
                                          '                if True:', Idle,
                                          'test_a_folder_with_no_file_in_it_ranks_below_one_with_files'),
    'idle: a tie with the last that stays stays': ('idle', '            cut += 1            # born with the last that stays',
                                                   '            break            # born with the last that stays', Idle,
                                                   'test_an_entry_born_with_the_last_that_stays_stays_too'),
    'idle: no birth time keeps all': ('idle', 'if folder.keep and any(rank is None for rank, *_ in entries):', 'if False:',
                                      Idle, 'test_without_a_birth_time_nothing_of_that_folder_entry_is_ranked_or_taken'),
    'idle: stat 0 is unknown': ('idle', 'return born if born > 0 else None', 'return born', Idle,
                                'test_a_birth_time_is_read_or_said_unknown'),
    'idle: the birth time is of that entry': ('idle', 'if done.returncode != 0 or (int(dev), int(ino)) != (st.st_dev, st.st_ino):',
                                              'if done.returncode != 0:', Idle, 'test_a_birth_time_is_read_or_said_unknown'),
    'idle: half deleted takes no place': ('idle', '            continue            # half deleted: the engine names it',
                                          '            pass            # half deleted: the engine names it', Idle,
                                          'test_a_half_deleted_entry_in_the_journal_takes_no_place_among_the_newest'),
    'idle: holding a half delete': ('idle', '        inside = started_in(path, started)\n', '        inside = None\n', Idle,
                                    'test_a_half_deleted_entry_in_the_journal_takes_no_place_among_the_newest'),
    'idle: the last check reads the journal': ('idle', '    inside = item.path if item.path in started else started_in(item.path, started)',
                                               '    inside = None', Idle,
                                               'test_a_half_deleted_entry_in_the_journal_takes_no_place_among_the_newest'),
    'idle: the newest that stay are not half deleted': ('idle', 'if path in started or st is None or', 'if st is None or', Idle,
                                                        'test_a_half_deleted_entry_in_the_journal_takes_no_place_among_the_newest'),
    'idle: clones are never taken': ('idle', 'if look.refusal is None and look.gits:', 'if False:', Idle,
                                     'test_an_entry_that_is_or_holds_a_clone_is_never_taken'),
    'idle: the guard names the git folders': ('guard', '        look.gits = [where for where, _ in gits]\n', '', Idle,
                                              'test_an_entry_that_is_or_holds_a_clone_is_never_taken'),
    'idle: the hard refusals': ('idle', "look = guard.examine(cfg, facts, path, 'path')", 'look = guard.Look(size=1, newest=0.0)',
                                Idle, 'test_the_hard_refusals_hold_here_too'),
    'idle: KEEP above': ('idle', 'refusal = guard.above_refusal(root, mounts, gits=gits)', 'refusal = None', Idle,
                         'test_a_keep_file_above_or_in_its_folder_keeps_all'),
    'idle: KEEP in its folder': ('idle', "if found is not None and found[0] == 'KEEP file':", 'if False:', Idle,
                                 'test_a_keep_file_above_or_in_its_folder_keeps_all'),
    'idle: git ignores all': ('idle', 'if tracked or changed:', 'if False:', Idle, 'test_in_a_git_work_tree_only_what_git_ignores_goes'),
    'idle: tracked counts': ('idle', 'if tracked or changed:', 'if changed:', Idle, 'test_in_a_git_work_tree_only_what_git_ignores_goes'),
    'idle: git above is collected': ('guard', '        if found is not None and here not in gits:\n            gits.append(here)', '',
                                     Idle, 'test_in_a_git_work_tree_only_what_git_ignores_goes'),
    'idle: the last check': ('rules', '    if item.rule == idle.RULE:\n        return idle.recheck(cfg, facts, item)\n', '',
                             Idle, 'test_the_last_check_reads_it_all_again'),
    'idle: the newest that stay are still there': ('idle', '    for path, ident in stay:\n', '    for path, ident in ():\n',
                                                   Idle, 'test_the_last_check_reads_it_all_again'),
    'idle: the floor': ('config', "'days': (int, machine_file.REQUIRED, _at_least(MIN_IDLE_DAYS)),",
                        "'days': (int, machine_file.REQUIRED, None),", Idle, 'test_its_folders_are_checked_when_the_config_is_read'),
    # The home folder and the folders above it hold must-keep paths too: that check stands behind the home check.
    'idle: not a must-keep path': ('config', "                    held = must_keep_match(self.must_keep, form)\n                    if held is not None:\n                        raise machine_file.MachineFileError(f'{at}.root:",
                                   "                    held = must_keep_match(self.must_keep, form)\n                    if False:\n                        raise machine_file.MachineFileError(f'{at}.root:",
                                   Idle, 'test_its_folders_are_checked_when_the_config_is_read'),
    'idle: in the roots': ('config', 'return frozenset(roots | self.idle_roots)', 'return frozenset(roots)', Idle,
                           'test_its_folders_are_checked_when_the_config_is_read'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
