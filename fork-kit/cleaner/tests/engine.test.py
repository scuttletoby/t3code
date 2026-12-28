"""The `tmp` and `docker` rules, the config, and `plan` / `run` themselves (lib/cleaner/rules.py, config.py,
engine.py). Folders live in the test's own temporary folder; Docker is a stub command. RedCheck breaks each rule
in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/engine.test.py
"""
import fcntl, json, os, re, resource, shutil, subprocess, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402


class Case(fx.Case):
    c = fx.load()

    def listing(self):
        return sorted(os.path.join(root, n) for root, dirs, files in os.walk(self.dir) for n in dirs + files)

    def log(self, cfg):
        with open(cfg.log_file) as f:
            return f.read().splitlines()


class Tmp(Case):
    def test_no_patterns_means_nothing_is_looked_at(self):
        self.old_dir('crash-test-1', 400)
        read = AssertionError('the temp folder was read')       # the first config names the real temp folder
        with mock.patch.object(self.c.rules, '_entries', side_effect=read):
            for cfg in (self.cfg(), self.cfg(tmp={'root': self.tmp}), self.cfg(tmp={'root': self.tmp, 'patterns': {}})):
                plan = self.plan(cfg)
                self.assertEqual((plan.items, plan.kept), ([], []))
                self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertTrue(os.path.isdir(self.path('tmp', 'crash-test-1')))

    def test_a_pattern_gives_the_days(self):
        cfg = self.tmp_cfg({'crash-test-*': 1, 'build-?': 7})
        gone = [self.old_dir('crash-test-1', 2), self.old_dir('build-a', 8),
                self.file(self.path('tmp', 'crash-test-log'), days=2)]
        stay = [self.old_dir('crash-test-2', 0.5), self.old_dir('build-b', 6), self.old_dir('other', 400),
                self.old_dir('build-long', 400)]
        plan = self.plan(cfg)
        for path in gone:
            self.assertDeletes(plan, path, 'tmp')
        for path in stay:
            self.assertNotCandidate(plan, path)
        self.assertIn('crash-test-*: 1 day', self.assertDeletes(plan, gone[0]).why)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual([p for p in gone + stay if os.path.lexists(p)], stay)
        code, lines = self.run_cleaner(cfg)                      # runs again: nothing left to do
        self.assertEqual((code, [line for line in lines if line.startswith('deleted ')]), (0, []))

    def test_the_first_pattern_that_matches_counts(self):
        early, late = self.old_dir('keep-longer-1', 10), self.old_dir('job-1', 10)
        plan = self.plan(self.tmp_cfg({'keep-longer-*': 30, '*': 7}))
        self.assertNotCandidate(plan, early)
        self.assertDeletes(plan, late)

    def test_the_newest_change_inside_counts(self):
        d = self.old_dir('job-1', 30)
        self.assertDeletes(self.plan(self.tmp_cfg()), d)
        deep = self.file(os.path.join(d, 'a', 'b', 'still-written.log'))
        self.age(d, 30)
        self.age(deep, 2)
        self.assertNotCandidate(self.plan(self.tmp_cfg()), d)

    def test_a_folder_copied_today_with_old_dates_is_not_old(self):
        d = self.old_dir('job-1', 30)                            # the dates say 30 days; the files were written now
        self.assertDeletes(self.plan(self.tmp_cfg()), d)
        with mock.patch.object(self.c.guard, 'changed', self.real_changed):
            self.assertNotCandidate(self.plan(self.tmp_cfg()), d)

    def test_names_it_never_takes(self):
        names = ('.hidden', '.X11-unix', 'claude-1000', 'tmux-1000', 'ssh-XXXXabcd', 'systemd-private-0a1b-x.service-y',
                 'snap-private-tmp')
        kept = [self.old_dir(name, 400) for name in names]
        other = self.old_dir('job-1', 400)
        plan = self.plan(self.tmp_cfg({'*': 1, '.*': 1, 'claude-*': 1}))
        for path in kept:
            self.assertNotCandidate(plan, path)
        self.assertDeletes(plan, other)

    def test_the_hard_refusals_hold_here_too(self):
        cfg = self.tmp_cfg()
        held = self.old_dir('job-held')
        self.age(self.file(os.path.join(held, 'KEEP'), 'bench data\n'), 30)
        self.age(held, 30)
        link = self.path('tmp', 'job-link')
        target = self.old_dir('job-target', 1)
        os.symlink(target, link)
        os.utime(link, (self.now - 30 * fx.DAY,) * 2, follow_symlinks=False)
        used = self.old_dir('job-used')
        self.busy.update(self.c.facts.ancestors(used))
        plan = self.plan(cfg)
        self.assertKept(plan, held, 'KEEP file', 'bench data')
        self.assertKept(plan, link, 'symbolic link')
        self.assertKept(plan, used, 'in use')
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertTrue(os.path.isdir(held) and os.path.islink(link) and os.path.isdir(used))
        self.assertTrue(os.path.isfile(os.path.join(target, 'data.bin')))

    def test_everything_is_read_again_just_before_the_delete(self):
        cfg = self.tmp_cfg()
        d, other = self.old_dir('job-1'), self.old_dir('job-2')
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.assertEqual(len(plan.items), 2)
        self.file(os.path.join(d, 'written-after-the-plan.txt'))               # no longer old
        self.busy.update(self.c.facts.ancestors(other))                        # a process moved in
        lines = []
        with mock.patch.object(self.c.facts, 'PROCESS_SECONDS', 0):
            self.assertEqual(self.c.engine.delete_all(cfg, facts, plan.items, True, lines.append), 0)
        self.assertEqual(sorted(line.split()[0] for line in lines), ['REFUSED', 'REFUSED'], lines)
        self.assertTrue(os.path.isdir(d) and os.path.isdir(other))

    def test_the_last_check_takes_only_entries_of_the_temp_folder(self):
        cfg = self.tmp_cfg()
        inside = self.old_dir('job-1')
        outside = self.age(self.file(os.path.join(self.mkdir('elsewhere', 'job-2'), 'data.bin')) and self.path('elsewhere', 'job-2'), 30)
        facts = self.facts(cfg)
        self.assertIsNone(self.c.rules.recheck(cfg, facts, self.c.rules.Item('path', inside, 'tmp', '', 0)))
        refusal = self.c.rules.recheck(cfg, facts, self.c.rules.Item('path', outside, 'tmp', '', 0))
        self.assertEqual(refusal.code, 'not a candidate')

    def test_test_prefixes_are_only_reported_until_enforced(self):
        """#1604: what tests leave in the temp folder, by name start, after 2 days unless the machine file says more;
        a pattern that matches first counts; kept as `report only` (the last check too) until tmp.tests.enforce."""
        link = self.path('tmp', 'ci-run-link')
        os.symlink(self.old_dir('elsewhere-1', 1), link)
        os.utime(link, (self.now - 30 * fx.DAY,) * 2, follow_symlinks=False)
        young, other = self.old_dir('ci-run-2', 1.5), self.old_dir('other-1', 400)
        for name, tests, patterns, want in (
                ('report only by default', {'prefixes': ['ci-run-']}, {}, 'report only'),
                ('enforced', {'prefixes': ['ci-run-'], 'enforce': True}, {}, 'deletes'),
                ('more days', {'prefixes': ['ci-run-'], 'days': 5, 'enforce': True}, {}, None),
                ('a pattern first', {'prefixes': ['ci-run-'], 'enforce': True}, {'ci-run-*': 30}, None),
                ('no prefix', {'enforce': True}, {}, None)):
            with self.subTest(name):
                old = self.old_dir('ci-run-1', 3)                      # again after a run that deleted it
                cfg = self.cfg(tmp={'root': self.tmp, 'patterns': patterns, 'tests': tests})
                plan = self.plan(cfg)
                for path in (young, other):
                    self.assertNotCandidate(plan, path)
                if want is None:
                    self.assertNotCandidate(plan, old)
                elif want == 'report only':
                    self.assertIn('ci-run-*: 2 days', self.assertKept(plan, old, 'report only').detail)
                    refusal = self.c.rules.recheck(cfg, self.facts(cfg), self.c.rules.Item('path', old, 'tmp', '', 0))
                    self.assertEqual(refusal.code, 'not a candidate')
                else:
                    self.assertDeletes(plan, old, 'tmp')
                if want is not None:
                    self.assertKept(plan, link, 'symbolic link')
                code, lines = self.run_cleaner(cfg)
                self.assertEqual((code, os.path.isdir(old)), (0, want != 'deletes'), lines)
                self.assertTrue(os.path.isdir(young) and os.path.isdir(other) and os.path.islink(link))
        with self.subTest('a file'):            # a test prefix takes folders only; a pattern still takes a file
            shutil.rmtree(self.tmp)
            self.mkdir('tmp')
            folder, file = self.old_dir('ci-run-d', 10), self.file(self.path('tmp', 'ci-run-f'), days=10)
            job = self.file(self.path('tmp', 'job-f'), days=10)
            cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7},
                                'tests': {'prefixes': ['ci-run-'], 'enforce': True}})
            plan = self.plan(cfg)
            self.assertEqual(sorted(i.path for i in plan.items), [folder, job])
            self.assertKept(plan, file, 'not a folder')
            refusal = self.c.rules.recheck(cfg, self.facts(cfg), self.c.rules.Item('path', file, 'tmp', '', 0))
            self.assertEqual(refusal.code, 'not a folder')
            code, lines = self.run_cleaner(cfg)
            self.assertEqual((code, os.path.lexists(folder), os.path.lexists(job), os.path.isfile(file)),
                             (0, False, False, True), lines)

    def test_a_large_temp_folder_is_judged_max_entries_at_a_time(self):
        """#1604: at most tmp.maxEntries old entries a plan or run, this user's oldest first (a link is no one's
        own), and one line says how many wait; entries too new are not counted."""
        link = self.path('tmp', 'job-0-link')
        os.symlink(self.old_dir('elsewhere-1', 1), link)
        os.utime(link, (self.now - 90 * fx.DAY,) * 2, follow_symlinks=False)
        jobs = [self.old_dir(f'job-{n}', days) for n, days in ((1, 10), (2, 40), (3, 20), (4, 30), (5, 2))]
        cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'maxEntries': 2})
        plan = self.plan(cfg)
        self.assertEqual(sorted(i.path for i in plan.items), [jobs[1], jobs[3]])
        self.assertIn('3 more old entries than tmp.maxEntries (2)', self.assertKept(plan, self.tmp, 'left for a later run').detail)
        for left, gone in ((jobs[0], [jobs[1], jobs[3]]), (link, [jobs[0], jobs[2]])):
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(code, 0, lines)
            self.assertFalse(any(os.path.lexists(p) for p in gone), lines)
            self.assertTrue(os.path.lexists(left))
        plan = self.plan(cfg)
        self.assertKept(plan, link, 'symbolic link')
        self.assertEqual([k.code for k in plan.kept if k.path == self.tmp], [])
        self.assertTrue(os.path.isdir(jobs[4]))
        # Older entries the cleaner keeps on every run take no delete slot, so a newer deletable one still goes.
        for name, code, older in (
                ('report-only test folders', 'report only', lambda n: self.old_dir(f'ci-{n}', 30)),
                ('KEEP files', 'KEEP file', lambda n: self.file(os.path.join(self.old_dir(f'job-k{n}', 0), 'KEEP'))),
                ('credential names', 'credential name', lambda n: self.old_dir(f'job-c{n}', 0, inside='token')),
                ('in use', 'in use', lambda n: self.busy.update(self.c.facts.ancestors(self.old_dir(f'job-u{n}', 0))))):
            with self.subTest(name):
                shutil.rmtree(self.tmp)
                self.mkdir('tmp')
                self.busy.clear()
                for n in range(3):
                    older(n)
                kept = sorted(self.path('tmp', e) for e in os.listdir(self.tmp))
                for path in kept:
                    self.age(path, 32 - kept.index(path))                 # the first is the oldest
                job = self.old_dir('job-1', 10)
                cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'tests': {'prefixes': ['ci-']},
                                    'maxEntries': 2})
                self.forget_the_start(cfg)
                plan = self.plan(cfg)
                # Two kept entries spend this run's reads of kept entries; the next run goes on after them.
                self.assertEqual(([i.path for i in plan.items], sorted(k.path for k in plan.kept if k.code == code)),
                                 ([job], kept[:2]) if code == 'report only' else ([], kept[:2]))
                self.assertIn('1 more report-only entry than tmp.maxEntries (2)' if code == 'report only' else
                              '2 more old entries than tmp.maxEntries (2)',
                              self.assertKept(plan, self.tmp, 'left for a later run').detail)
                for _ in range(3):
                    code_, lines = self.run_cleaner(cfg)
                    self.assertEqual(code_, 0, lines)
                self.assertEqual((os.path.isdir(job), [p for p in kept if os.path.isdir(p)]), (False, kept), lines)
        with self.subTest('half deleted'):      # the journal's entries are finished (finish_tmp) and take no slot
            shutil.rmtree(self.tmp)
            self.mkdir('tmp')
            halves = [self.old_dir(f'job-h{n}', 30) for n in range(2)]
            reported = self.old_dir('ci-h0', 30)  # a test prefix's, not enforced: only reported, never finished
            jobs = [self.old_dir(f'job-{n}', 10) for n in range(1, 4)]
            cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'tests': {'prefixes': ['ci-']},
                                'maxEntries': 2})
            self.forget_the_start(cfg)
            os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
            with open(cfg.journal_file, 'w') as f:
                f.writelines(json.dumps({'kind': 'path', 'path': h, 'rule': 'tmp', 'at': '2026-01-01T00:00:00Z'}) + '\n'
                             for h in halves + [reported])
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(code, 1, lines)
            finished = [line for line in lines if line.startswith('deleted ') and 'an earlier run began its delete' in line]
            self.assertEqual(len(finished), 2, lines)
            self.assertEqual(len([p for p in jobs if os.path.lexists(p)]), 1, lines)     # both slots went to jobs
            for _ in range(2):
                code, lines = self.run_cleaner(cfg)
                self.assertEqual(code, 1, lines)
                halved = [line for line in lines if line.startswith('kept ') and 'half deleted' in line]
                self.assertEqual([line.split()[1] for line in halved], [reported], lines)
            self.assertEqual(([p for p in jobs + halves if os.path.lexists(p)], os.path.isdir(reported)), ([], True),
                             lines)
        with self.subTest('written inside'):    # an old folder written inside is read whole: it counts as read
            shutil.rmtree(self.tmp)
            self.mkdir('tmp')
            busy = []
            for name in [f'job-n{n}' for n in range(10)] + [f'ci-{n}' for n in range(10)]:
                busy.append(self.old_dir(name, 30))
                self.age(os.path.join(busy[-1], 'data.bin'), 0)
            job = self.old_dir('job-1', 10)
            cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'tests': {'prefixes': ['ci-']},
                                'maxEntries': 2})
            self.forget_the_start(cfg)
            real, read = self.c.guard.examine, []

            def examine(cfg, facts, path, *args, **kwargs):
                read.append(os.path.basename(path))
                return real(cfg, facts, path, *args, **kwargs)
            with mock.patch.object(self.c.guard, 'examine', examine):
                for _ in range(6):
                    del read[:]
                    code, lines = self.run_cleaner(cfg)
                    self.assertEqual(code, 0, lines)
                    self.assertLessEqual(len([n for n in read if n.startswith('job-n')]), 2, read)
                    self.assertLessEqual(len([n for n in read if n.startswith('ci-')]), 2, read)
            self.assertEqual((os.path.lexists(job), [p for p in busy if os.path.isdir(p)]), (False, busy), lines)

    def forget_the_start(self, cfg):
        """No place an earlier run of this test left for the tmp rule's next run (cfg.tmp_start_file)."""
        try:
            os.unlink(cfg.tmp_start_file)
        except FileNotFoundError:
            pass

    def test_bad_patterns_are_refused(self):
        for patterns in ({'job-*': 0}, {'job-*': -1}, {'job-*': 1.5}, {'job-*': '7'}, {'a/b': 7}, {'': 7}, {'..': 7}, {'.': 7}):
            with self.subTest(patterns=patterns), self.assertRaises(machine_file.MachineFileError):
                self.cfg(tmp={'root': self.tmp, 'patterns': patterns})
        for tmp in ({'tests': {'prefixes': ['ci-*']}}, {'tests': {'prefixes': ['a/b']}}, {'tests': {'prefixes': ['']}},
                    {'tests': {'prefixes': ['ci[1]']}}, {'tests': {'prefixes': 'ci-'}}, {'tests': {'days': 0}},
                    {'tests': {'enforce': 'yes'}}, {'tests': {'prefix': ['ci-']}}, {'maxEntries': 0}, {'tests': []}):
            with self.subTest(tmp=tmp), self.assertRaises(machine_file.MachineFileError):
                self.cfg(tmp={'root': self.tmp, **tmp})
        for root in ('/', 'tmp', self.home, os.path.dirname(self.home), self.tmp + '/../tmp'):
            with self.subTest(root=root), self.assertRaises(machine_file.MachineFileError):
                self.cfg(tmp={'root': root, 'patterns': {'*': 7}})

    def precious(self):
        return self.file(self.path('home', '.claude', 'projects', 'p', 'session.jsonl'), 'transcript\n')

    def swap_after_the_last_check(self, path, swap):
        """rules.recheck as it is, then `swap(path)`: the entry changes between the last check and the delete."""
        real = self.c.rules.recheck

        def recheck(cfg, facts, item):
            refusal = real(cfg, facts, item)
            if item.path == path:
                swap(path)
            return refusal
        return mock.patch.object(self.c.rules, 'recheck', recheck)

    def test_an_entry_swapped_after_the_last_check_is_never_followed(self):
        """The lens probe: after the last check passed, the entry is replaced by a link to a folder that must be
        kept, or by another folder. The delete removes nothing and says why; the run fails."""
        cfg = self.tmp_cfg()
        precious = self.file(self.path('home', '.claude', 'projects', 'p', 'session.jsonl'), 'transcript\n')
        other = self.file(self.path('elsewhere', 'other', 'notes.txt'), 'notes\n')
        d = self.path('tmp', 'job-1')
        for name, swap, undo in (
                ('a link', lambda p: (os.rename(p, self.path('moved-1')), os.symlink(os.path.dirname(precious), p)),
                 lambda p: os.unlink(p)),
                ('another folder', lambda p: (os.rename(p, self.path('moved-2')), os.rename(os.path.dirname(other), p)),
                 lambda p: os.rename(p, os.path.dirname(other)))):
            with self.subTest(swap=name):
                self.old_dir('job-1')
                with self.swap_after_the_last_check(d, swap):
                    code, lines = self.run_cleaner(cfg)
                self.assertEqual(code, 1, lines)
                failed = [line for line in lines if line.startswith('FAILED ')]
                self.assertEqual(len(failed), 1, lines)
                self.assertIn('is not what the last check saw', failed[0])
                self.assertNotIn('half deleted', failed[0])
                undo(d)
                for path, text in ((precious, 'transcript\n'), (other, 'notes\n')):
                    with open(path) as f:
                        self.assertEqual(f.read(), text)
                self.assertFalse(os.path.exists(cfg.journal_file))

    def test_an_entry_swapped_between_its_check_and_its_open_is_not_entered(self):
        """The narrowest gap: the delete has just compared the name with the last check, and the entry is swapped
        before it is opened. The folder it opened is compared again, so nothing in the other one is touched."""
        cfg = self.tmp_cfg()
        precious = self.precious()
        other = self.file(self.path('elsewhere', 'other', 'notes.txt'), 'notes\n')
        d = self.path('tmp', 'job-1')

        class Os:
            def __getattr__(self, name):
                return getattr(os, name)
        for name, target in (('a link', os.path.dirname(precious)), ('another folder', os.path.dirname(other))):
            with self.subTest(swap=name):
                self.old_dir('job-1')
                proxy, swapped = Os(), []

                def stat(path, *args, dir_fd=None, follow_symlinks=True):
                    st = os.stat(path, *args, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
                    if path == 'job-1' and dir_fd is not None and not swapped:
                        swapped.append(path)
                        os.rename(d, self.path('moved'))
                        if name == 'a link':
                            os.symlink(target, d)
                        else:
                            os.rename(target, d)
                    return st
                proxy.stat = stat
                with mock.patch.object(self.c.rules, 'os', proxy):
                    code, lines = self.run_cleaner(cfg)
                if name == 'a link':
                    os.unlink(d)
                else:
                    os.rename(d, target)
                shutil.rmtree(self.path('moved'))
                self.assertEqual(swapped, ['job-1'])
                self.assertEqual(code, 1, lines)
                failed = [line for line in lines if line.startswith('FAILED ')]
                self.assertEqual(len(failed), 1, lines)
                self.assertIn('nothing removed', failed[0])
                self.assertNotIn('half deleted', failed[0])
                if name == 'another folder':
                    self.assertIn('changed as it was opened', failed[0])
                for path, text in ((precious, 'transcript\n'), (other, 'notes\n')):
                    with open(path) as f:
                        self.assertEqual(f.read(), text)

    def test_a_folder_moved_into_an_entry_after_the_last_check_is_not_deleted(self):
        cfg = self.tmp_cfg()
        d = self.old_dir('job-1')
        self.file(os.path.join(d, 'sub', 'old.txt'))
        self.age(d, 30)
        other = self.file(self.path('elsewhere', 'other', 'notes.txt'), 'notes\n')

        def swap(path):
            os.rename(os.path.join(path, 'sub'), self.path('moved'))
            os.rename(os.path.dirname(other), os.path.join(path, 'sub'))
        with self.swap_after_the_last_check(d, swap):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        failed = [line for line in lines if line.startswith('FAILED ')]
        self.assertIn('sub: not there at the last check', failed[0])
        self.assertIn('half deleted', failed[0])                  # data.bin went first: a person looks at the rest
        with open(os.path.join(d, 'sub', 'notes.txt')) as f:
            self.assertEqual(f.read(), 'notes\n')

    def rmdirs(self, before):
        """The delete's `os`, with before(name, dir_fd) called ahead of each rmdir."""
        class Os:
            def __getattr__(self, name):
                return getattr(os, name)

            def rmdir(self, name, dir_fd=None):
                before(name, dir_fd)
                os.rmdir(name, dir_fd=dir_fd)
        return mock.patch.object(self.c.rules, 'os', Os())

    def test_a_tree_deeper_than_the_open_file_limit_goes_whole(self):
        """Also one an earlier run left half deleted."""
        cfg, levels = self.tmp_cfg(), 200
        d = self.old_dir('job-1')
        for path in (os.path.join(d, *['d'] * n) for n in (levels // 2, levels)):
            self.file(os.path.join(path, 'f'))
            self.mkdir('tmp', os.path.relpath(path, self.tmp), 'z')
        self.age(d, 30)
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        resource.setrlimit(resource.RLIMIT_NOFILE, (len(os.listdir('/dev/fd')) + 30, hard))
        done = []

        def stops(name, dir_fd):
            done.append(name)
            if len(done) > levels // 2:
                raise OSError(5, 'Input/output error')
        with self.rmdirs(stops):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('half deleted', [line for line in lines if line.startswith('FAILED ')][0])
        self.assertTrue(os.path.isdir(os.path.join(d, 'd')))
        self.age(d, 30)                                           # the pattern's days count again from the first try
        code, lines = self.run_cleaner(cfg)
        self.assertEqual((code, os.listdir(self.tmp)), (0, []), lines)
        self.assertFalse(os.path.exists(cfg.journal_file))

    def test_a_folder_swapped_or_moved_during_the_walk_stops_the_delete(self):
        """job-1/a/b/c: when c is about to be removed, a folder above it is moved away and a link to a folder that
        must be kept, or that folder itself, takes its place. Nothing more is deleted in either."""
        cfg = self.tmp_cfg()
        precious = os.path.dirname(self.precious())
        other = os.path.dirname(self.file(self.path('elsewhere', 'other', 'notes.txt'), 'notes\n'))
        empty = self.mkdir('elsewhere', 'empty')
        d, out, beside = self.path('tmp', 'job-1'), self.path('moved'), self.path('tmp', 'job-1', 'moved')
        gone, taken = 'moved while it was deleted', 'another entry took its place'
        for swapped, to, by, said in (
                ('a', out, precious, f'a: {gone}'), ('a', out, other, f'a: {gone}'), ('a/b', out, None, f'a/b: {gone}'),
                ('a', beside, precious, f'a: {taken}'), ('a', beside, empty, f'a: {taken}'),
                ('.', out, empty, f'job-1: {taken}')):
            with self.subTest(swapped=swapped, to=to, by=by):
                self.file(os.path.join(d, 'a', 'b', 'c', 'f'))
                self.age(d, 30)
                at, link = os.path.normpath(os.path.join(d, swapped)), by == precious

                def swap(name, dir_fd):
                    if name == 'c':
                        os.rename(at, to)
                        if by is not None:
                            (os.symlink if link else os.rename)(by, at)
                with self.rmdirs(swap):
                    code, lines = self.run_cleaner(cfg)
                self.assertEqual(code, 1, lines)
                self.assertIn(said, [line for line in lines if line.startswith('FAILED ')][0])
                if by is not None:
                    self.assertEqual(os.path.islink(at), link)
                    os.unlink(at) if link else os.rename(at, by)
                shutil.rmtree(to)
                shutil.rmtree(d, ignore_errors=True)
                self.assertEqual([os.listdir(p) for p in (precious, other, empty)],
                                 [['session.jsonl'], ['notes.txt'], []])


class Docker(Case):
    def docker(self, volumes, **state):
        exe, self.state = self.stub('docker', fx.STUB_DOCKER, {'volumes': volumes, **state})
        patch = mock.patch.object(self.c.facts, 'DOCKER', exe)
        patch.start()
        self.addCleanup(patch.stop)

    def volume(self, days=30, **more):
        return {'created': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.now - days * fx.DAY)), **more}

    def volumes(self):
        with open(self.state) as f:
            return sorted(json.load(f)['volumes'])

    def on(self, **docker):
        return self.cfg(docker={'enabled': True, **docker})

    def planned(self, cfg=None):
        return self.plan(cfg or self.on(), dangling=self.c.facts.docker_dangling)

    def ran(self, cfg=None):
        return self.run_cleaner(cfg or self.on(), dangling=self.c.facts.docker_dangling)

    def test_it_is_off_unless_the_config_turns_it_on(self):
        self.docker({fx.HEX: self.volume(400)})
        for cfg in (self.cfg(), self.cfg(docker={}), self.cfg(docker={'enabled': False, 'days': 30})):
            plan = self.planned(cfg)
            self.assertEqual((plan.items, plan.kept), ([], []))
            self.assertEqual(self.ran(cfg)[0], 0)
        self.assertEqual(self.calls(self.state), [])                         # Docker is not even asked
        self.assertEqual(self.volumes(), [fx.HEX])

    def test_an_old_unused_anonymous_volume_is_removed(self):
        self.docker({fx.HEX: self.volume(8)})
        item = self.assertDeletes(self.planned(), fx.HEX, 'docker')
        self.assertEqual(item.kind, 'volume')
        code, lines = self.ran()
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.volumes(), [])
        self.assertEqual(len([line for line in lines if line.startswith(f'deleted docker volume {fx.HEX} ')]), 1, lines)
        self.assertEqual(self.ran()[0], 0)                                    # runs again: nothing left to do

    def test_a_named_volume_is_never_removed(self):
        names = ('pgdata', 'app_db-data', fx.HEX[:63], fx.HEX + 'a', fx.HEX.upper(), 'g' + fx.HEX[1:])
        self.docker({name: self.volume(400) for name in names})
        plan = self.planned()
        self.assertEqual((plan.items, plan.kept), ([], []))
        self.assertEqual(self.ran()[0], 0)
        self.assertEqual(self.volumes(), sorted(names))

    def test_a_volume_any_container_uses_is_never_removed(self):
        self.docker({fx.HEX: self.volume(400, used=True)})                   # a stopped container counts
        self.assertEqual(self.planned().items, [])
        self.assertEqual(self.ran()[0], 0)
        self.assertEqual(self.volumes(), [fx.HEX])
        self.assertIn(['volume', 'ls', '-q', '--filter', 'dangling=true'], self.calls(self.state))

    def test_a_volume_under_seven_days_old_is_kept(self):
        young = fx.HEX[::-1]
        self.docker({fx.HEX: self.volume(7.1), young: self.volume(6.9)})
        plan = self.planned()
        self.assertDeletes(plan, fx.HEX)
        self.assertKept(plan, young, 'under 7 days old')
        self.assertKept(self.planned(self.on(days=30)), fx.HEX, 'under 30 days old')
        with self.assertRaises(machine_file.MachineFileError):
            self.on(days=6)

    def test_docker_that_cannot_answer_means_keep(self):
        for state in ({'fail': True}, {}):
            self.docker({fx.HEX: self.volume(400) if state else {'created': 'long ago'}}, **state)
            self.assertKept(self.planned(), 'docker', 'could not read', 'Docker')
            code, lines = self.ran()
            self.assertEqual(code, 1, lines)
            self.assertEqual(self.volumes(), [fx.HEX])
        with mock.patch.object(self.c.facts, 'DOCKER', self.path('no-such-docker')):
            self.assertKept(self.planned(), 'docker', 'could not read', 'Docker')

    def test_a_process_in_the_volume_keeps_it(self):
        mount = self.mkdir('volumes', fx.HEX, '_data')
        self.docker({fx.HEX: self.volume(400, mountpoint=mount)})
        self.busy.update(self.c.facts.ancestors(os.path.join(mount, 'db')))
        self.assertKept(self.planned(), fx.HEX, 'in use')

    def test_docker_is_asked_again_just_before_the_delete(self):
        self.docker({fx.HEX: self.volume(400)})
        cfg = self.on()
        facts = self.facts(cfg, dangling=self.c.facts.docker_dangling)
        plan = self.c.rules.plan(cfg, facts)
        self.assertDeletes(plan, fx.HEX)
        self.stub('docker', fx.STUB_DOCKER, {'volumes': {fx.HEX: self.volume(400, used=True)}})   # a container took it
        lines = []
        self.assertEqual(self.c.engine.delete_all(cfg, facts, plan.items, True, lines.append), 0)
        self.assertEqual([line.split()[0] for line in lines], ['REFUSED'], lines)
        self.assertNotIn('rm', [call[1] for call in self.calls(self.state)])
        with mock.patch.object(self.c.rules, 'recheck', lambda *a: None):     # and Docker itself refuses as well
            failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual(failed, 1)
        self.assertEqual(lines[-1].split()[0], 'FAILED', lines)
        self.assertEqual(self.calls(self.state)[-1], ['volume', 'rm', fx.HEX])       # never with --force
        self.assertEqual(self.volumes(), [fx.HEX])


    def test_the_last_check_wants_the_rule_still_on(self):
        self.docker({fx.HEX: self.volume(400)})
        item = self.c.rules.Item('volume', fx.HEX, 'docker', '', None)
        on, off = self.on(), self.cfg()
        self.assertIsNone(self.c.rules.recheck(on, self.facts(on, dangling=self.c.facts.docker_dangling), item))
        refusal = self.c.rules.recheck(off, self.facts(off, dangling=self.c.facts.docker_dangling), item)
        self.assertEqual(refusal.code, 'not a candidate')

    def test_an_answer_for_too_few_volumes_means_keep(self):
        self.docker({fx.HEX: self.volume(400), fx.HEX[::-1]: self.volume(400)})
        real = self.c.facts._docker

        def short(*args):
            out = real(*args)
            return out.splitlines(True)[0] if args[:2] == ('volume', 'inspect') else out
        with mock.patch.object(self.c.facts, '_docker', short):
            self.assertKept(self.planned(), 'docker', 'could not read', 'every volume')

    def test_creation_times_with_a_time_zone(self):
        base = self.c.facts._docker_time('2026-01-02T03:04:05Z')
        self.assertEqual(self.c.facts._docker_time('2026-01-02T04:04:05+01:00'), base)
        self.assertEqual(self.c.facts._docker_time('2026-01-02T00:34:05.123456789-02:30'), base)


class Engine(Case):
    def jobs(self):
        """Three old folders the plan takes, one young one, one with a KEEP file."""
        cfg = self.tmp_cfg({'job-*': 7})
        old = [self.old_dir(f'job-{i}') for i in range(3)]
        young = self.old_dir('job-young', 1)
        held = self.mkdir('tmp', 'job-held')
        self.file(os.path.join(held, 'KEEP'), 'needed for the report\n')
        self.age(held, 30)
        return cfg, old, young, held

    def test_plan_changes_nothing_and_writes_no_log(self):
        cfg, old, young, held = self.jobs()
        before = self.listing()
        code, lines = self.run_cleaner(cfg, really=False)
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.listing(), before)                             # not even a log file or its folder
        self.assertEqual(sorted(line.split()[2] for line in lines if line.startswith('would delete ')), old)
        self.assertEqual([line for line in lines if line.startswith('deleted ')], [])
        self.assertIn(f'kept {held} (tmp: KEEP file: needed for the report)', lines)
        self.assertRegex(lines[-1], r'^total: would delete 3 \(\d+(\.\d)? [KMG]?B\), kept 1$')
        self.assertEqual([line for line in lines if young in line], [])

    def test_run_writes_one_log_line_for_each_delete(self):
        cfg, old, young, held = self.jobs()
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual([p for p in old + [young, held] if os.path.lexists(p)], [young, held])
        log = self.log(cfg)
        deleted = sorted(line for line in log if 'Z deleted ' in line)
        self.assertEqual(len(deleted), 3, log)
        for path in old:                                                     # "deleting" first, then "deleted"
            said = [line.split(' ', 2)[1] for line in log if f' {path} (' in line]
            self.assertEqual(said, ['deleting', 'deleted'], log)
        for path, line in zip(old, deleted):
            self.assertRegex(line, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ deleted ' + re.escape(path)
                             + r' \(\d+(\.\d)? [KMG]?B, tmp: not changed for 30 days \(job-\*: 7 days\)\)$')
        self.assertRegex(lines[-1], r'^total: deleted 3 \(\d+(\.\d)? [KMG]?B\), kept 1, failed 0$')
        self.assertIn(lines[-1], log[-1])
        self.assertEqual(os.stat(cfg.log_file).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_cleaner(cfg)[0], 0)                        # runs again: no new delete line
        self.assertEqual(len([line for line in self.log(cfg) if 'Z deleted ' in line]), 3)

    @unittest.skipIf(os.getuid() == 0, 'root deletes from a read-only folder anyway')
    def test_a_read_only_folder_of_its_own_is_deleted_whole(self):
        """A test or a build leaves a folder of this user's with no write bit (`dr-x------`, with a file in it): the
        delete gives it its owner's write bit through its descriptor and removes everything. Before, it stopped
        half way (EACCES) and every later plan exited 1 with the entry half deleted."""
        cfg = self.tmp_cfg({'job-*': 7})
        d = self.old_dir('job-1')
        shut = self.mkdir('tmp', 'job-1', 'opt', 'shut')
        self.file(os.path.join(shut, 'f'))
        self.age(d, 30)
        fx.read_only(shut)
        fx.read_only(d)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(d))

    @unittest.skipIf(os.getuid() == 0, 'root reads and deletes any folder anyway')
    def test_a_folder_of_its_own_it_may_not_read_or_enter_never_stops_a_delete_half_way(self):
        """A folder its owner may not read or enter (`dr--------`, `d-wx------`, `d---------`, all with files in
        them) is refused up front by the plan (the guard cannot read it), so nothing in it is touched. One that gets
        such a mode after the last check (the mode is no part of what the check compares) is given u+rwx by the
        delete, through a descriptor of that very folder, and goes whole. Before, the delete gave only the write bit
        and stopped half way: EACCES on the stat in a `dr--------` folder, or on the open of a `d---------` one."""
        modes = (0o400, 0o300, 0o000)
        cfg = self.tmp_cfg({'job-*': 7})
        early = self.old_dir('job-early')
        for mode in modes:
            self.file(os.path.join(early, f'shut-{mode:o}', 'f'))
        self.age(early, 30)
        for mode in modes:
            os.chmod(os.path.join(early, f'shut-{mode:o}'), mode)
        if os.access(os.path.join(early, 'shut-0'), os.R_OK):
            self.skipTest('runs as a user who reads every folder')
        late = self.old_dir('job-late')
        for mode in modes:
            self.file(os.path.join(late, 'opt', f'shut-{mode:o}', 'f'))
        self.age(late, 30)
        real = self.c.rules.recheck

        def shut_after_the_check(cfg, facts, item):
            refusal = real(cfg, facts, item)
            if refusal is None and item.path == late:
                for mode in modes:
                    os.chmod(os.path.join(late, 'opt', f'shut-{mode:o}'), mode)
                os.chmod(os.path.join(late, 'opt'), 0o000)
            return refusal
        with mock.patch.object(self.c.rules, 'recheck', shut_after_the_check):
            code, lines = self.run_cleaner(cfg)
        text = '\n'.join(lines)
        self.assertIn(f'kept {early} (tmp: could not read', text)
        self.assertEqual(code, 1, lines)                                     # what it could not read
        self.assertEqual([line for line in lines if line.startswith('FAILED ')], [])
        self.assertFalse(os.path.lexists(late), lines)
        for mode in modes:
            os.chmod(os.path.join(early, f'shut-{mode:o}'), 0o700)
            self.assertTrue(os.path.isfile(os.path.join(early, f'shut-{mode:o}', 'f')))

    def test_a_half_deleted_temp_entry_is_judged_again(self):
        """A temp entry an earlier run began to delete (its journal line) is finished when every check of the rule
        still passes for what is left; one the rule does not take now (too young, a KEEP file) stays half deleted,
        named, and fails the run until a person looks."""
        cfg, old, young, held = self.jobs()
        at = '2026-01-01T00:00:00Z'
        self.journal(cfg, *({'kind': 'path', 'path': p, 'rule': 'tmp', 'at': at} for p in (old[1], young, held)))
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertFalse(os.path.lexists(old[1]))
        self.assertTrue(os.path.isdir(young) and os.path.isdir(held))
        text = '\n'.join(lines)
        self.assertIn(f'kept {young} (tmp: half deleted: since {at}: ', text)
        self.assertRegex(text, rf'kept {re.escape(held)} \(tmp: half deleted: since {at}: [^\n]*KEEP')
        with open(cfg.journal_file) as f:
            self.assertEqual([json.loads(line)['path'] for line in f], [young, held])   # the finished one left the list

    def test_the_log_keeps_its_newest_lines(self):
        cfg = self.tmp_cfg({'job-*': 7}, logLines=10)
        for i in range(25):
            self.old_dir(f'job-{i:02}')
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        log = self.log(cfg)
        self.assertEqual(len(log), 10)
        self.assertIn('total: deleted 25', log[-1])
        self.assertIn(self.path('tmp', 'job-24'), log[-2])
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(logLines=9)

    def test_a_delete_that_fails_is_reported_and_the_run_goes_on(self):
        cfg = self.tmp_cfg({'job-*': 7})
        stuck, fine = self.old_dir('job-1'), self.old_dir('job-2')
        inode, real = os.stat(stuck).st_ino, os.unlink

        def refused(name, *, dir_fd=None):        # a folder of another owner: its names cannot be removed
            if name == 'data.bin' and dir_fd is not None and os.fstat(dir_fd).st_ino == inode:
                raise PermissionError(13, 'Permission denied', name)
            return real(name, dir_fd=dir_fd)
        with mock.patch.object(self.c.rules.os, 'unlink', refused):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(os.path.isfile(os.path.join(stuck, 'data.bin')))
        self.assertFalse(os.path.exists(fine))
        self.assertEqual(len([line for line in self.log(cfg) if f' FAILED {stuck} (tmp: ' in line]), 1)
        self.assertRegex(lines[-1], r'^total: deleted 1 \(.*\), kept 0, failed 1$')

    def test_a_log_that_cannot_be_written_stops_the_run_before_the_next_delete(self):
        cfg, old, young, held = self.jobs()
        real = os.write

        def full(fd, data):
            if b' deleting ' in data and self.path('tmp', 'job-1').encode() in data:
                raise OSError(28, 'No space left on device')
            return real(fd, data)
        with mock.patch.object(self.c.engine.os, 'write', full):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('stopped, cannot write the log', lines[-1])
        self.assertEqual([os.path.isdir(p) for p in old], [False, True, True])     # job-0 went before; none after

    def test_it_refuses_to_run_as_root(self):
        d = self.old_dir('job-1')
        Config.machine(self, {'cleaner': {**self.section, 'tmp': {'root': self.tmp, 'patterns': {'job-*': 7}}}})
        lines = []
        with mock.patch.object(self.c.engine.os, 'geteuid', lambda: 0):
            self.assertEqual(self.c.engine.main(['run'], say=lines.append), 2)
        self.assertIn('root', lines[-1])
        self.assertTrue(os.path.isdir(d))

    def test_the_last_check_reads_the_machine_again(self):
        cfg = self.tmp_cfg()
        unit, pr = self.old_dir('job-unit'), self.old_dir('job-proc')
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.assertEqual(len(plan.items), 2)
        self.unit_names.update(self.c.facts.ancestors(os.path.join(unit, 'service.db')))   # a unit was set up since
        self.busy.update(self.c.facts.ancestors(pr))                                        # a process moved in
        failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual(sorted(line.split()[0] for line in lines), ['REFUSED', 'REFUSED'], lines)
        self.assertTrue(os.path.isdir(unit) and os.path.isdir(pr))

    def test_what_it_could_not_read_at_the_last_check_makes_the_run_fail(self):
        cfg, old, young, held = self.jobs()
        asked = []

        def processes():
            asked.append(1)
            if len(asked) > 1:
                raise self.c.facts.Unreadable('/proc: Permission denied')
            return self.processes()
        code, lines = self.run_cleaner(cfg, processes=processes)
        self.assertEqual(code, 1, lines)
        self.assertEqual([p for p in old if not os.path.isdir(p)], [])
        self.assertEqual(len([line for line in lines if line.startswith('REFUSED ')]), 3, lines)

    def journal(self, cfg, *entries, text=None):
        os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
        with open(cfg.journal_file, 'w') as f:
            f.write(text if text is not None else ''.join(json.dumps(e) + '\n' for e in entries))

    def test_a_delete_that_stopped_part_way_is_named_and_kept(self):
        cfg, old, young, held = self.jobs()
        real = self.c.rules.delete

        def dies(item):
            if item.path == old[0]:
                os.unlink(os.path.join(item.path, 'data.bin'))
                raise OSError(5, 'Input/output error')
            real(item)
        with mock.patch.object(self.c.rules, 'delete', dies):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('(half deleted: see the next plan)', [line for line in lines if line.startswith('FAILED ')][0])
        self.assertTrue(os.path.isdir(old[0]))
        for really in (False, True):                           # the next plan and run name it, keep it, exit 1
            code, lines = self.run_cleaner(cfg, really=really)
            self.assertEqual(code, 1, lines)
            half = [line for line in lines if line.startswith(f'kept {old[0]} ')]
            self.assertEqual(len(half), 1, lines)
            self.assertIn('half deleted', half[0])
            self.assertIn(f'delete its line from {cfg.journal_file}', half[0])
            self.assertTrue(os.path.isdir(old[0]))
        os.rmdir(old[0])                                       # removed by hand: the line goes, the alarm stops
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertFalse(os.path.exists(cfg.journal_file))

    def test_a_run_that_was_killed_leaves_its_delete_named(self):
        """A worktree is never judged again: one a killed run began to delete stays, named, though the plan would
        take it otherwise (its PR merged). A temp entry the rule does not take now stays named too."""
        _, old, young, held = self.jobs()
        tree = self.finished()
        cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}},
                       worktrees={'repos': [{'root': self.trees, 'github': fx.REPO}]})
        self.journal(cfg, {'kind': 'path', 'path': young, 'rule': 'tmp', 'at': '2026-01-01T00:00:00Z'},
                     {'kind': 'worktree', 'path': tree, 'rule': 'worktrees', 'at': '2026-01-01T00:00:00Z'},
                     {'kind': 'path', 'path': self.path('tmp', 'gone'), 'rule': 'tmp', 'at': '2026-01-01T00:00:00Z'})
        code, lines = self.run_cleaner(cfg, really=False)
        self.assertEqual(code, 1, lines)
        self.assertFalse(any(line.startswith(f'would delete {tree} ') for line in lines), lines)
        self.assertIn(f'kept {tree} (worktrees: half deleted:', '\n'.join(lines))
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(os.path.isdir(young) and os.path.isdir(tree))
        self.assertFalse(os.path.exists(old[0]))
        self.assertIn(f'kept {tree} (worktrees: half deleted: since 2026-01-01T00:00:00Z: ', '\n'.join(lines))
        with open(cfg.journal_file) as f:
            self.assertEqual([json.loads(line)['path'] for line in f], [young, tree])   # the gone path left the list

    def test_a_journal_it_cannot_read_stops_the_run(self):
        cfg, old, young, held = self.jobs()
        self.journal(cfg, text='{"kind": "path", "path": 7}\n')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('nothing deleted', lines[-1])
        self.assertEqual([p for p in old if not os.path.isdir(p)], [])
        code, lines = self.run_cleaner(cfg, really=False)
        self.assertEqual(code, 1, lines)

    def test_what_it_could_not_read_makes_the_run_fail(self):
        cfg, old, young, held = self.jobs()

        def no_list():
            raise self.c.facts.Unreadable('/proc: Permission denied')
        code, lines = self.run_cleaner(cfg, processes=no_list)
        self.assertEqual(code, 1, lines)
        self.assertEqual([p for p in old if not os.path.isdir(p)], [])
        self.assertIn(f'kept {old[0]} (tmp: could not read: the process list (/proc: Permission denied))', lines)

    def test_two_runs_at_once(self):
        cfg, old, young, held = self.jobs()
        os.makedirs(os.path.dirname(cfg.lock_file))
        with open(cfg.lock_file, 'w') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(code, 1, lines)
            self.assertIn('another run', lines[-1])
            self.assertEqual([p for p in old if not os.path.isdir(p)], [])
            self.assertEqual(self.run_cleaner(cfg, really=False)[0], 0)          # a plan needs no lock
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertEqual([p for p in old if os.path.isdir(p)], [])

    def test_no_log_file_means_no_delete(self):
        cfg, old, young, held = self.jobs()
        os.makedirs(os.path.dirname(cfg.log_file))
        for text in ('not a log\n', '2026-01-01T00:00:00Z total: deleted 0 (0 B), kept 0, failed 0\n'):
            elsewhere = self.file(self.path('elsewhere.txt'), text)           # even another log of the cleaner's
            os.symlink(elsewhere, cfg.log_file)
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(code, 2, lines)         # the same refusal a plan gives: nothing opened
            self.assertIn('log', lines[-1])
            self.assertEqual([p for p in old if not os.path.isdir(p)], [])
            with open(elsewhere) as f:
                self.assertEqual(f.read(), text)
            os.unlink(cfg.log_file)

    def test_a_log_swapped_for_a_link_after_its_check_is_never_opened(self):
        """The log is checked by its name before anything is made, then opened without following a link: a link put
        there between the two is refused by the open itself."""
        cfg, old, young, held = self.jobs()
        os.makedirs(os.path.dirname(cfg.log_file))
        text = '2026-01-01T00:00:00Z total: deleted 0 (0 B), kept 0, failed 0\n'
        elsewhere = self.file(self.path('elsewhere.txt'), text)
        real = self.c.engine.log_problem

        def log_problem(fd=None, path=None):
            problem = real(fd=fd, path=path)
            if path is not None and not os.path.lexists(path):
                os.symlink(elsewhere, path)
            return problem
        with mock.patch.object(self.c.engine, 'log_problem', log_problem):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('log', lines[-1])
        self.assertEqual([p for p in old if not os.path.isdir(p)], [])
        with open(elsewhere) as f:
            self.assertEqual(f.read(), text)

    def test_a_log_file_that_is_not_the_cleaners_is_never_written(self):
        cfg, old, young, held = self.jobs()
        for text in ('important notes\n', '#!/bin/sh\nexit 0\n'):
            self.file(cfg.log_file, text)
            for really in (False, True):
                code, lines = self.run_cleaner(cfg, really=really)
                self.assertEqual(code, 2, lines)
                self.assertIn("is not the cleaner's log", lines[-1])
            with open(cfg.log_file) as f:
                self.assertEqual(f.read(), text)
            self.assertFalse(os.path.exists(cfg.lock_file))         # nothing made next to it either
            self.assertEqual([p for p in old if not os.path.isdir(p)], [])
        for text in ('', '2026-01-01T00:00:00Z total: deleted 0 (0 B), kept 0, failed 0\n'):     # new, or its own
            self.file(cfg.log_file, text)
            self.assertEqual(self.run_cleaner(cfg, really=False)[0], 0)
        self.assertEqual(self.run_cleaner(cfg)[0], 0)

    def test_the_log_is_never_in_a_must_keep_path_or_a_root(self):
        for log in ('~/.claude/cleaner.log', '~/.codex/log/cleaner.log', '~/notes/repair-backups/cleaner.log'):
            with self.subTest(log=log), self.assertRaises(machine_file.MachineFileError):
                self.cfg(logFile=log)
        with self.assertRaises(machine_file.MachineFileError):
            self.tmp_cfg(logFile=os.path.join(self.tmp, 'cleaner.log'))
        with self.assertRaises(machine_file.MachineFileError):
            self.repo_cfg(logFile=os.path.join(self.trees, 'state', 'cleaner.log'))
        # The log's folder is judged as its links resolve.
        os.symlink(self.mkdir('home', '.claude', 'state'), self.path('home', 'into-claude'))
        os.symlink(self.tmp, self.path('home', 'into-tmp'))
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(logFile='~/into-claude/cleaner.log')
        with self.assertRaises(machine_file.MachineFileError):
            self.tmp_cfg(logFile='~/into-tmp/cleaner.log')
        # The lock and the journal next to the log are the cleaner's own files too: never in a must-keep path.
        for own in ('cleaner.log.lock', 'cleaner.log.deleting', 'cleaner.log.reported', 'cleaner.log.dedupe', 'cleaner.log.dedupe-own'):
            with self.subTest(own=own), self.assertRaises(machine_file.MachineFileError):
                self.cfg(mustKeep=[self.path('state', own)])
        self.cfg(mustKeep=[self.path('state', 'cleaner.log.other')])

    def test_the_totals_name_each_reason(self):
        cfg, old, young, held = self.jobs()
        self.busy.update(self.c.facts.ancestors(old[0]))
        code, lines = self.run_cleaner(cfg, really=False)
        self.assertRegex('\n'.join(lines), r'(?m)^  tmp: would delete 2 paths \(.*\)$')
        self.assertRegex('\n'.join(lines), r'(?m)^  tmp: kept 1 \(.*\): KEEP file$')
        self.assertRegex('\n'.join(lines), r'(?m)^  tmp: kept 1 \(.*\): in use$')

    def test_the_journal_names_a_delete_before_it_starts(self):
        cfg, old, young, held = self.jobs()
        real, named = self.c.rules.delete, []

        def delete(item):
            named.append([entry['path'] for entry in self.c.engine.read_journal(cfg)])
            real(item)
        with mock.patch.object(self.c.rules, 'delete', delete):
            self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertEqual(named, [[path] for path in old])
        self.assertFalse(os.path.exists(cfg.journal_file))

    @unittest.skipIf(os.getuid() == 0, 'root writes to a read-only folder')
    def test_a_journal_that_cannot_be_written_stops_the_run(self):
        cfg, old, young, held = self.jobs()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        log = self.c.engine.Log(cfg)
        os.chmod(os.path.dirname(cfg.journal_file), 0o500)
        try:
            with self.assertRaises(self.c.engine.LogError):
                self.c.engine.delete_all(cfg, facts, plan.items, True, [].append, log, [])
        finally:
            os.chmod(os.path.dirname(cfg.journal_file), 0o700)
            log.close()
        self.assertEqual([p for p in old if not os.path.isdir(p)], [])

    def test_a_journal_that_is_not_a_readable_file_stops_the_run_and_the_plan_keeps_everything(self):
        cfg, old, young, held = self.jobs()
        for how in ('a pipe', 'unreadable'):
            if how == 'unreadable' and os.getuid() == 0:
                continue
            with self.subTest(how=how):
                if os.path.lexists(cfg.journal_file):         # left by a failed subtest: never write into a pipe
                    os.unlink(cfg.journal_file)
                if how == 'a pipe':
                    os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
                    os.mkfifo(cfg.journal_file)
                else:
                    self.journal(cfg, {'kind': 'path', 'path': self.path('tmp', 'gone'), 'rule': 'tmp'})
                    os.chmod(cfg.journal_file, 0)
                code, lines = self.run_cleaner(cfg)
                self.assertEqual(code, 1, lines)
                self.assertIn('nothing deleted', lines[-1])
                self.assertEqual([p for p in old if not os.path.isdir(p)], [])
                code, lines = self.run_cleaner(cfg, really=False)
                self.assertEqual(code, 1, lines)
                self.assertEqual([line for line in lines if line.startswith('would delete')], [], lines)
                for path in old:
                    self.assertIn(f'kept {path} (tmp: could not read: the journal of deletes in progress cannot be read',
                                  '\n'.join(lines))
                os.unlink(cfg.journal_file)

    def test_a_log_of_another_owner_is_not_the_cleaners(self):
        cfg = self.tmp_cfg()
        self.file(cfg.log_file, '2026-01-01T00:00:00Z total: deleted 0 (0 B), kept 0, failed 0\n')
        self.assertIsNone(self.c.engine.log_problem(path=cfg.log_file))
        me = os.getuid()
        with mock.patch.object(self.c.engine.os, 'getuid', lambda: me + 1):
            self.assertEqual(self.c.engine.log_problem(path=cfg.log_file), 'another owner')


class Config(Case):
    def test_the_example_in_the_readme_is_a_config(self):
        with open(os.path.join(fx.KIT, 'README.md')) as f:
            example = re.search(r'```json\n(.*?)```', f.read(), re.S).group(1)
        data = json.loads(example)
        self.assertEqual(data['version'], 1)
        cfg = self.c.config.Config(data[self.c.config.KIT], home='/srv/example-home')    # the test's home is in /tmp
        self.assertTrue(cfg.docker_enabled)
        self.assertEqual([repo.github for repo in cfg.repos], ['example-owner/example-repo'])
        self.assertTrue(cfg.tmp_patterns)
        self.assertNotIn('/home/', example)

    def test_an_empty_section_does_nothing(self):
        cfg = self.c.config.Config({}, home=self.home)
        self.assertEqual(cfg.roots(), frozenset())
        self.assertEqual(cfg.log_file, os.path.join(self.home, '.local', 'state', 'fork-cleaner', 'cleaner.log'))
        self.old_dir('job-1', 400)
        self.finished()
        cfg = self.cfg()
        code, lines = self.run_cleaner(cfg)
        self.assertEqual((code, lines[-1]), (0, 'total: deleted 0 (0 B), kept 0, failed 0'))

    def test_unknown_keys_and_wrong_values_are_refused(self):
        repo = {'root': self.trees, 'github': fx.REPO}
        for section in ({'rules': []}, {'tmp': {'days': 7}}, {'docker': {'named': True}}, {'docker': {'enabled': 'yes'}},
                        {'worktrees': {'repos': [{**repo, 'force': True}]}}, {'worktrees': {'repos': [{'root': self.trees}]}},
                        {'worktrees': {'repos': [{**repo, 'github': 'https://github.com/acme/widget'}]}},
                        {'worktrees': {'repos': [{**repo, 'root': 'trees'}]}}, {'worktrees': {'repos': [{**repo, 'root': '/'}]}},
                        {'worktrees': {'repos': [{**repo, 'regenerable': ['a/b']}]}}, {'worktrees': {'repos': ['x']}},
                        {'mustKeep': ['relative/path']}, {'mustKeep': ['~']}, {'mustKeep': [7]}, {'mustKeep': ['/a/../b']},
                        {'logFile': 'cleaner.log'}):
            with self.subTest(section=section), self.assertRaises(machine_file.MachineFileError):
                self.cfg(**section)

    def machine(self, section):
        """A machine file of the test's own, and no systemd units but the test's."""
        path = self.path('machine.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, **section}, f)
        for module, name, value in ((self.c.config, 'MACHINE_FILE', path), (self.c.config, 'MACHINE_OWNER', os.getuid()),
                                    (self.c.facts, 'UNIT_DIRS', (self.mkdir('units'),))):
            patch = mock.patch.object(module, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, *argv):
        lines = []
        return self.c.engine.main(list(argv), say=lines.append), lines

    def test_the_command_reads_the_machine_file(self):
        d = self.old_dir('job-1')
        self.machine({'cleaner': {**self.section, 'tmp': {'root': self.tmp, 'patterns': {'job-*': 7}}}})
        code, lines = self.main('plan')
        self.assertEqual(code, 0, lines)
        self.assertTrue(os.path.isdir(d))
        self.assertIn('total: would delete 1', lines[-1])
        with mock.patch.object(self.c.guard, 'changed', self.real_changed):       # written a moment ago: it stays
            self.assertEqual(self.main('run')[0], 0)
            self.assertTrue(os.path.isdir(d))
        code, lines = self.main('run')
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(d))

    def test_no_usable_machine_file_means_nothing_is_done(self):
        d = self.old_dir('job-1')
        for section in ({}, {'cleaner': {'tmp': {'root': self.tmp, 'patterns': {'job-*': 0}}}}, {'cleaner': []}):
            self.machine(section)
            for command in ('plan', 'run'):
                code, lines = self.main(command)
                self.assertEqual(code, 2, lines)
                self.assertIn('machine.json', lines[-1])
        with mock.patch.object(self.c.config, 'MACHINE_FILE', self.path('no-such-file.json')):
            self.assertEqual(self.main('run')[0], 2)
        self.assertTrue(os.path.isdir(d))

    def test_the_command_takes_plan_or_run_and_nothing_else(self):
        self.machine({'cleaner': dict(self.section)})
        for argv in ((), ('delete',), ('run', '--force'), ('plan', '--config', self.path('machine.json')), ('plan', 'run')):
            code, lines = self.main(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn('usage', lines[-1])
        self.assertEqual(self.main('--help')[0], 0)

    def test_every_key_says_whether_it_can_loosen_a_refusal(self):
        """A key may pick what a rule looks at, raise a floor, or keep more; the keys that free more (regenerable of a
        repo or a clones root, layered) take plain names only (worktrees.test.py, clones.test.py). A new key fails here until it is placed and argued for."""
        cf = self.c.config
        keys = set(cf.SPEC) | {f'worktrees.{k}' for k in cf.WORKTREES_SPEC} | {f'repos.{k}' for k in cf.REPO_SPEC} \
            | {f'docker.{k}' for k in cf.DOCKER_SPEC} | {f'tmp.{k}' for k in cf.TMP_SPEC} | {f'tests.{k}' for k in cf.TMP_TESTS_SPEC} \
            | {f'daily.{k}' for k in cf.DAILY_SPEC} | {f'compare.{k}' for k in cf.COMPARE_SPEC} \
            | {f'compressCold.{k}' for k in cf.COMPRESS_SPEC} | {f'folders.{k}' for k in cf.FOLDER_SPEC} \
            | {f'agentScratch.{k}' for k in cf.SCRATCH_SPEC} | {f'keepFirst.{k}' for k in cf.KEEP_FIRST_SPEC} \
            | {f'dedupe.{k}' for k in cf.DEDUPE_SPEC} | {f'report.{k}' for k in cf.REPORT_SPEC} \
            | {f'idle.{k}' for k in cf.IDLE_SPEC} | {f'idleFolder.{k}' for k in cf.IDLE_FOLDER_SPEC} \
            | {f'clones.{k}' for k in cf.CLONES_SPEC} | {f'roots.{k}' for k in cf.CLONE_ROOT_SPEC} \
            | {f'backups.{k}' for k in cf.BACKUPS_SPEC} | {f'checkpoints.{k}' for k in cf.CHECKPOINTS_SPEC}
        keys.update(f'workFolder.{k}' for k in cf.WORK_FOLDER_SPEC)
        self.assertEqual(set(cf.KEY_KINDS), keys)
        self.assertLessEqual(set(cf.KEY_KINDS.values()), {'own file', 'floor', 'keeps more', 'picks', 'loosens', 'compare only',
                                                          'report only'})
        self.assertEqual([k for k, v in cf.KEY_KINDS.items() if v == 'loosens'],
                         ['repos.regenerable', 'repos.pushedToDefault', 'folders.layered', 'roots.regenerable',
                          'workFolder.regenerable'])

    def test_the_launcher_runs(self):
        exe = os.path.join(fx.KIT, 'bin', 'fork-cleaner')
        self.assertTrue(os.access(exe, os.X_OK))
        with open(exe) as f:
            self.assertEqual(f.readline(), '#!/usr/bin/python3 -IB\n')
        done = subprocess.run([sys.executable, '-I', '-B', exe, '--help'], capture_output=True, text=True, cwd=self.dir)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertIn('fork-cleaner plan', done.stdout)


MUTATIONS = {
    'tmp: no patterns, nothing': ('rules', 'if not cfg.tmp_patterns and not cfg.tmp_tests:', 'if False:', Tmp, 'test_no_patterns_means_nothing_is_looked_at'),
    'tmp: the days of the pattern': ('rules', 'if age < days * DAY:\n        return None', 'if False:\n        return None', Tmp, 'test_the_newest_change_inside_counts'),
    'tmp: only names a pattern matches': ('rules', 'match = None', "match = ('*', 1)", Tmp, 'test_a_pattern_gives_the_days'),
    'tmp: the first pattern': ('rules', 'for pattern, days in cfg.tmp_patterns:', 'for pattern, days in reversed(cfg.tmp_patterns):',
                               Tmp, 'test_the_first_pattern_that_matches_counts'),
    'tmp: the newest change inside': ('guard', 'look.newest = max(look.newest, changed(est))', 'pass', Tmp, 'test_the_newest_change_inside_counts'),
    'tmp: the inode time counts': ('guard', 'return max(st.st_mtime, st.st_ctime)', 'return st.st_mtime',
                                   Tmp, 'test_a_folder_copied_today_with_old_dates_is_not_old'),
    'tmp: names it never takes': ('rules', 'if matches(name, TMP_NEVER):', 'if False:', Tmp, 'test_names_it_never_takes'),
    'tmp: the hard refusals': ('rules', "look = guard.examine(cfg, facts, path, 'path', orphans=True, folders=folders)\n    age", 'look = guard.Look(size=1, newest=0.0)\n    age',
                               Tmp, 'test_the_hard_refusals_hold_here_too'),
    'tmp: the last check before a delete': ('engine', 'refusal = rules.recheck(cfg, facts, item)', 'refusal = None',
                                            Tmp, 'test_everything_is_read_again_just_before_the_delete'),
    'tmp: at least one day': ('config', 'if type(days) is not int or days < 1:', 'if False:', Tmp, 'test_bad_patterns_are_refused'),
    'tmp: a root that is safe': ('config', 'if _holds(root, self.home):', 'if False:', Tmp, 'test_bad_patterns_are_refused'),
    'docker: off by default': ('rules', 'if not cfg.docker_enabled:', 'if False:', Docker, 'test_it_is_off_unless_the_config_turns_it_on'),
    'docker: off by default in the config': ('config', "'enabled': (bool, False, None),\n    'days': (int, MIN_DOCKER_DAYS",
                                             "'enabled': (bool, True, None),\n    'days': (int, MIN_DOCKER_DAYS",
                                             Docker, 'test_it_is_off_unless_the_config_turns_it_on'),
    'docker: named never': ('rules', 'if not ANONYMOUS.match(volume.name):', 'if False:', Docker, 'test_a_named_volume_is_never_removed'),
    'docker: used by a container': ('facts', "'--filter', 'dangling=true'", "'--filter', 'dangling=false'",
                                    Docker, 'test_a_volume_any_container_uses_is_never_removed'),
    'docker: seven days': ('rules', 'if age < cfg.docker_days * DAY:', 'if False:', Docker, 'test_a_volume_under_seven_days_old_is_kept'),
    'docker: the seven day floor': ('config', "'days': (int, MIN_DOCKER_DAYS, _at_least(MIN_DOCKER_DAYS))", "'days': (int, MIN_DOCKER_DAYS, None)",
                                    Docker, 'test_a_volume_under_seven_days_old_is_kept'),
    'docker: no answer': ('rules', "kept.append(Kept('docker', 'docker', 'could not read', str(ex)))", 'pass',
                          Docker, 'test_docker_that_cannot_answer_means_keep'),
    'docker: a failed command': ('facts', 'if done.returncode != 0:  # docker', 'if False:', Docker, 'test_docker_that_cannot_answer_means_keep'),
    'docker: a process in the volume': ('rules', 'if volume.mountpoint in processes.busy:', 'if False:', Docker, 'test_a_process_in_the_volume_keeps_it'),
    'docker: asked again before the delete': ('rules', 'return recheck_volume(cfg, facts, item)', 'return None', Docker, 'test_docker_is_asked_again_just_before_the_delete'),
    'docker: the last check wants the rule on': ('rules', 'if not cfg.docker_enabled or not ANONYMOUS.match(item.path):', 'if False:',
                                                 Docker, 'test_the_last_check_wants_the_rule_still_on'),
    'docker: an answer for every volume': ('facts', 'if len(volumes) != len(names):', 'if False:', Docker, 'test_an_answer_for_too_few_volumes_means_keep'),
    'docker: time zones': ('facts', "seconds -= offset if zone[0] == '+' else -offset", "seconds += offset if zone[0] == '+' else -offset",
                           Docker, 'test_creation_times_with_a_time_zone'),
    'tmp: the last check in the temp folder only': ('rules', 'if os.path.dirname(item.path) != cfg.tmp_root:', 'if False:',
                                                    Tmp, 'test_the_last_check_takes_only_entries_of_the_temp_folder'),
    'docker: no --force': ('facts', "'volume', 'rm', name)", "'volume', 'rm', '--force', name)", Docker, 'test_docker_is_asked_again_just_before_the_delete'),
    'plan deletes nothing': ('engine', "if not really:\n            show_planned(item, out)", "if False:\n            show_planned(item, out)", Engine, 'test_plan_changes_nothing_and_writes_no_log'),
    'plan writes no log': ('engine', 'log = Log(cfg) if really else None', 'log = Log(cfg)', Engine, 'test_plan_changes_nothing_and_writes_no_log'),
    'one log line per delete': ('engine', "out(f'{done} {getattr(item, \"result\", None) or told}')", 'pass',
                                Engine, 'test_run_writes_one_log_line_for_each_delete'),
    'the log is trimmed': ('engine', 'if len(lines) > self.cfg.log_lines:', 'if False:', Engine, 'test_the_log_keeps_its_newest_lines'),
    'a failed delete fails the run': ('engine', "failed += 1\n            item.done = 'failed'\n            gone", "item.done = 'failed'\n            gone", Engine, 'test_a_delete_that_fails_is_reported_and_the_run_goes_on'),
    'what it could not read fails the run': ('engine', 'unread = [k for k in plan.kept if k.code in UNREAD]', 'unread = []',
                                             Engine, 'test_what_it_could_not_read_makes_the_run_fail'),
    'one run at a time': ('engine', 'fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)', 'pass', Engine, 'test_two_runs_at_once'),
    'the log is never a link': ('engine', 'NEW = os.O_CREAT | os.O_NOFOLLOW', 'NEW = os.O_CREAT', Engine, 'test_a_log_swapped_for_a_link_after_its_check_is_never_opened'),
    'the log: only its own file': ('engine', "return None if STAMP.match(first) else", 'return None if True else',
                                   Engine, 'test_a_log_file_that_is_not_the_cleaners_is_never_written'),
    'the log: a plan says so too': ('engine', 'return 2  # log', 'pass', Engine, 'test_a_log_file_that_is_not_the_cleaners_is_never_written'),
    'the log: never in a must-keep path': ('config', 'if kept is not None or any(', 'if False and any(',
                                           Engine, 'test_the_log_is_never_in_a_must_keep_path_or_a_root'),
    'the log: never in a root': ('config', 'if _holds(root, own) or _holds(own, root):', 'if False:', Engine, 'test_the_log_is_never_in_a_must_keep_path_or_a_root'),
    'the log: deleting before the delete': ('engine', "log.write(one_line(f'{doing} {told}'))", 'pass',
                                            Engine, 'test_run_writes_one_log_line_for_each_delete'),
    'the log: a failed write stops the run': ('engine', "raise LogError(f'the log {self.cfg.log_file}: {ex.strerror}') from None", 'pass',
                                              Engine, 'test_a_log_that_cannot_be_written_stops_the_run_before_the_next_delete'),
    'never as root': ('engine', 'return 2  # root', 'pass', Engine, 'test_it_refuses_to_run_as_root'),
    'the last check: read anew': ('engine', 'facts.forget()                  # the last check reads the machine anew, not what the plan saw', 'pass', Engine, 'test_the_last_check_reads_the_machine_again'),
    'the last check: could not read fails the run': ('engine', "               if item.refusal.code == 'could not read']", '               if False]',
                                                     Engine, 'test_what_it_could_not_read_at_the_last_check_makes_the_run_fail'),
    'half deleted: noted before the delete': ('engine', 'journal.append(entry)', 'pass', Engine, 'test_a_delete_that_stopped_part_way_is_named_and_kept'),
    'half deleted: never deleted again': ('engine', 'halves = {kept.path for kept in half} | {item.path for item in finish}', 'halves = set()',
                                          Engine, 'test_a_run_that_was_killed_leaves_its_delete_named'),
    'half deleted: fails the run': ('engine', "UNREAD = ('could not read', 'half deleted')", "UNREAD = ('could not read',)",
                                    Engine, 'test_a_delete_that_stopped_part_way_is_named_and_kept'),
    'half deleted: a gone path ends the alarm': ('engine', "if entry['kind'] == 'volume' or not os.path.lexists(entry['path']):", "if entry['kind'] == 'volume':",
                                                 Engine, 'test_a_delete_that_stopped_part_way_is_named_and_kept'),
    'half deleted: an unreadable journal stops a run': ('engine', "        if really:\n            out(f'stopped:", "        if False:\n            out(f'stopped:",
                                                        Engine, 'test_a_journal_it_cannot_read_stops_the_run'),
    'the journal: written before the delete': ('engine', 'journal.append(entry)\n            write_journal(cfg, journal)\n        try:',
                                               'journal.append(entry)\n        try:', Engine, 'test_the_journal_names_a_delete_before_it_starts'),
    'the journal: a failed write stops the run': ('engine', "raise LogError(f'the journal {cfg.journal_file}: {ex.strerror}') from None", 'return',
                                                  Engine, 'test_a_journal_that_cannot_be_written_stops_the_run'),
    'the journal: unreadable stops the run': ('engine', "        raise Unreadable(f'{cfg.journal_file}: {ex.strerror}') from None\n    try:",
                                              '        return []\n    try:', Engine,
                                              'test_a_journal_that_is_not_a_readable_file_stops_the_run_and_the_plan_keeps_everything'),
    'the journal: only a regular file': ('engine', 'if not stat.S_ISREG(os.fstat(fd).st_mode):', 'if False:', Engine,
                                         'test_a_journal_that_is_not_a_readable_file_stops_the_run_and_the_plan_keeps_everything'),
    'the journal: a plan keeps everything when it is unreadable': ('engine', '    if unread_journal:              #', '    if False:              #',
                                                                   Engine, 'test_a_journal_that_is_not_a_readable_file_stops_the_run_and_the_plan_keeps_everything'),
    'the log: no lock next to a file that is not the log': ('engine', 'problem = log_problem(path=cfg.log_file)        # before',
                                                            'problem = None        # before', Engine,
                                                            'test_a_log_file_that_is_not_the_cleaners_is_never_written'),
    'the log: its owner': ('engine', "if st.st_uid != os.getuid():", 'if False:', Engine, 'test_a_log_of_another_owner_is_not_the_cleaners'),
    'the log: its folder through links': ('config', 'os.path.join(os.path.realpath(os.path.dirname(log)), os.path.basename(log))', 'log',
                                          Engine, 'test_the_log_is_never_in_a_must_keep_path_or_a_root'),
    'the log: lock and journal never in a must-keep path': ('config', 'for own in (self.log_file, self.lock_file, self.journal_file, self.report_file, self.report_lock_file,\n                    self.dedupe_cache, self.dedupe_own, self.tmp_start_file):',
                                                            'for own in (self.log_file,):', Engine, 'test_the_log_is_never_in_a_must_keep_path_or_a_root'),
    'delete: the entry the last check judged': ('rules', 'if (st.st_dev, st.st_ino) != look.ident:  # ident', 'if False:',
                                                Tmp, 'test_an_entry_swapped_after_the_last_check_is_never_followed'),
    'delete: only what the last check saw inside': ('rules', 'if st.st_dev != look.ident[0] or st.st_ino not in look.seen:  # seen', 'if False:',
                                                    Tmp, 'test_a_folder_moved_into_an_entry_after_the_last_check_is_not_deleted'),
    'delete: the folder opened is the one compared': ('rules', 'if (tst.st_dev, tst.st_ino) != look.ident:', 'if False:', Tmp,
                                                      'test_an_entry_swapped_between_its_check_and_its_open_is_not_entered'),
    'delete: back up in the folder it came from': ('rules', 'if (ust.st_dev, ust.st_ino) != ident:  # back up', 'if False:', Tmp,
                                                   'test_a_folder_swapped_or_moved_during_the_walk_stops_the_delete'),
    'delete: the folder removed is the one emptied': ('rules', 'if (st.st_dev, st.st_ino) != ident:  # emptied', 'if False:', Tmp,
                                                      'test_a_folder_swapped_or_moved_during_the_walk_stops_the_delete'),
    'delete: one open folder at a time': ('rules', '            here, up = sub, here\n            os.close(up)', '            here = sub', Tmp,
                                          'test_a_tree_deeper_than_the_open_file_limit_goes_whole'),
    'delete: a read-only folder of its own': ('rules', 'writable(top, tst)', 'pass', Engine,
                                              'test_a_read_only_folder_of_its_own_is_deleted_whole'),
    'delete: a read-only folder inside': ('rules', 'writable(sub, sst)', 'pass', Engine,
                                          'test_a_read_only_folder_of_its_own_is_deleted_whole'),
    'delete: u+rwx, not only the write bit': ('rules', 'os.fchmod(fd, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)',
                                              'os.fchmod(fd, stat.S_IMODE(st.st_mode) | stat.S_IWUSR)', Engine,
                                              'test_a_folder_of_its_own_it_may_not_read_or_enter_never_stops_a_delete_half_way'),
    'delete: a folder it may not open': ('rules', '    except PermissionError:\n        if st.st_uid != os.geteuid():\n            raise',
                                         '    except ArithmeticError:\n        if st.st_uid != os.geteuid():\n            raise', Engine,
                                         'test_a_folder_of_its_own_it_may_not_read_or_enter_never_stops_a_delete_half_way'),
    'half deleted: a temp entry judged again': ('rules', "FINISH = {SCRATCH: finish_scratch, 'tmp': finish_tmp}",
                                                'FINISH = {SCRATCH: finish_scratch}', Engine,
                                                'test_a_half_deleted_temp_entry_is_judged_again'),
    'half deleted: a report-only test entry is not finished': ('rules', '    if answer is None or not answer[2]:     # a test prefix',
                                                               '    if answer is None:     # a test prefix', Tmp,
                                                               'test_a_large_temp_folder_is_judged_max_entries_at_a_time'),
    'half deleted: a temp entry judged by every check': ('rules', "        return Kept(path, 'tmp', look.refusal.code, look.refusal.detail)\n    return Item('path', path, 'tmp', why + '; an earlier",
                                                         "        pass\n    return Item('path', path, 'tmp', why + '; an earlier", Engine,
                                                         'test_a_half_deleted_temp_entry_is_judged_again'),
    'config: every key placed': ('config', "'repos.github': 'picks', ", '', Config, 'test_every_key_says_whether_it_can_loosen_a_refusal'),
    'config: unknown keys': ('config', 'values = machine_file.fields(section, SPEC, where)',
                             'values = machine_file.fields({k: v for k, v in section.items() if k in SPEC}, SPEC, where)',
                             Config, 'test_unknown_keys_and_wrong_values_are_refused'),
    'config: a bad machine file stops the command': ('engine', 'return 2  # config', 'return 0  # config',
                                                     Config, 'test_no_usable_machine_file_means_nothing_is_done'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
