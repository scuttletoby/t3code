"""`fork-cleaner report` (lib/cleaner/report.py): GB per class from the cleaner's own class list, sizes without
following links and with hard links counted once, "could not read" per class, and what runs freed since the last
report from the cleaner's log. Everything lives in the test's own temporary folder; Docker is a stub command.
RedCheck breaks each rule in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/report.test.py
"""
import contextlib, errno, fcntl, json, os, shutil, stat, sys, time, types, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402
import machine_file  # noqa: E402

MB = 1024 * 1024
GB = 1024 ** 3
HOST = 'host-1'


NOW = time.time()


def stamp(seconds_ago=0):
    """One clock for the whole run: the same line built twice is the same text, as in the real append-only log,
    where a line is written once. The mark names a line by its text, so a line rebuilt a second later would not be
    the line the mark names."""
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(NOW - seconds_ago))


class Case(fx.Case):
    c = fx.load()

    def big(self, path, mb=1):
        """A file of `mb` MB of real (not sparse) data."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(b'\1' * (mb * MB))
        return path

    def classes(self, cfg, docker=None, mount_points=()):
        """{class: Sized} as one report measures them."""
        sizer = self.c.report.Sizer(mount_points)
        return {name: self.c.report.measure(cfg, sizer, name, source, docker or self.no_docker)
                for name, source in self.c.config.CLASSES}

    def no_docker(self):
        raise AssertionError('Docker was asked')

    def report(self, cfg, docker=None, disk=(100 * GB, 200 * GB, None), mounts=lambda: {'/'}, **options):
        """(exit code, lines) of one report. `disk` is (used, size, device[, free]) of the home folder's disk; device
        None means the home folder's own; free (what this user may write) is size - used unless given. `mounts` gives
        the mount points. `options`: out, mark."""
        used, size, dev = disk[:3]
        free = disk[3] if len(disk) > 3 else size - used
        lines = []
        code = self.c.report.report(cfg, lines.append, docker=docker or self.no_docker, host=HOST, mounts=mounts,
                                    disk_of=lambda cfg: (used, size, dev if dev is not None else os.stat(cfg.home).st_dev,
                                                         free),
                                    **options)
        return code, lines

    def part(self, line, name):
        """The text of one class in the line."""
        body = line.split(': ', 1)[1].split('; ')[0]
        found = [p for p in body.split(', ') if p.startswith(name + ' ')]
        self.assertEqual(len(found), 1, line)
        return found[0][len(name) + 1:]

    def write_log(self, cfg, lines, end='\n'):
        os.makedirs(os.path.dirname(cfg.log_file), exist_ok=True)
        with open(cfg.log_file, 'w') as f:
            f.write('\n'.join(lines) + end)

    def listing(self):
        return sorted(os.path.join(root, n) for root, dirs, files in os.walk(self.dir) for n in dirs + files)


class Classes(Case):
    def test_the_classes_are_the_cleaners_own_list(self):
        """One source: the line names exactly config.CLASSES, in order, then everything else; a class added there is
        in the line with no other change."""
        code, lines = self.report(self.cfg())
        self.assertEqual(code, 0, lines)
        body = lines[0].split(': ', 1)[1].split('; ')[0]
        names = [name for name, _ in self.c.config.CLASSES] + ['everything else']
        self.assertEqual([p for p in body.split(', ') if not any(p.startswith(n + ' ') for n in names)], [], body)
        self.assertEqual([n for n in names if f'{n} ' in body], names)
        self.assertEqual(sorted(body.index(f'{n} ') for n in names), [body.index(f'{n} ') for n in names])
        extra = self.c.config.CLASSES + (('sample class', ('~/sample',)),)
        self.big(self.path('home', 'sample', 'a.bin'), 2)
        with mock.patch.object(self.c.report, 'CLASSES', extra):
            line = self.report(self.cfg())[1][0]
        self.assertEqual(self.part(line, 'sample class'), '0.0 GB')

    def test_every_rule_and_every_must_keep_path_has_a_class(self):
        cf = self.c.config
        sources = [s for _, s in cf.CLASSES]
        self.assertEqual(sorted(s for s in sources if isinstance(s, str)),
                         ['rule:agent-scratch', 'rule:checkpoints', 'rule:clones', 'rule:compress-cold', 'rule:dedupe',
                          'rule:docker', 'rule:idle', 'rule:pack-backups', 'rule:tmp', 'rule:work-folders', 'rule:worktrees'])
        self.assertEqual(sorted(p for s in sources if isinstance(s, tuple) for p in s), sorted(cf.MUST_KEEP))
        self.assertEqual(cf.MUST_KEEP, cf.AGENT_HOMES + cf.T3_DATA)
        # Every rule of the rule list (rules.RULES, which plan() runs) has its class, and every class names a rule.
        classed = {s[len('rule:'):] for s in sources if isinstance(s, str)}
        self.assertEqual(sorted(set(self.c.rules.RULES) - classed), [], 'a rule without a class in config.CLASSES')
        self.assertEqual(sorted(classed - set(self.c.rules.RULES)), [], 'a class of a rule that is not in rules.RULES')
        self.assertEqual(set(self.c.report.RULES), set(self.c.rules.RULES))
        self.assertEqual(dict(cf.CLASSES)['build caches'], None)
        line = self.report(self.cfg())[1][0]
        self.assertEqual(self.part(line, 'build caches'), 'no rule yet')

    @unittest.skipIf(os.geteuid() == 0, 'root reads every folder')
    def test_every_rule_a_plan_runs_is_in_the_rule_list(self):
        """A plan names only rules of rules.RULES (so each has a class): every rule here keeps something."""
        os.chmod(self.trees, 0o300)
        os.chmod(self.tmp, 0o300)
        cold = self.mkdir('cold')
        os.chmod(cold, 0o300)
        scratch = self.mkdir('scratch')
        os.chmod(scratch, 0o300)
        dd = self.mkdir('dd')
        os.chmod(dd, 0o300)
        idle = self.mkdir('idle')
        os.chmod(idle, 0o300)
        loose = self.mkdir('loose')
        os.chmod(loose, 0o300)
        backups = self.mkdir('backups')
        os.chmod(backups, 0o300)
        work = self.mkdir('work')
        self.mkdir('work', 'sample')
        cp_repo = self.mkdir('cp-repo')
        cfg = self.repo_cfg(docker={'enabled': True}, tmp={'root': self.tmp, 'patterns': {'job-*': 1}},
                            compressCold={'folders': [{'path': cold, 'days': 7}]},
                            dedupe={'folders': [{'path': dd, 'days': 7}]},
                            agentScratch={'enabled': True, 'root': scratch},
                            idle={'folders': [{'root': idle, 'days': 7}]},
                            clones={'roots': [{'root': loose}]}, backups={'folder': backups},
                            workFolders=[{'root': work}],
                            checkpoints={'repos': [cp_repo]})

        def dangling():
            raise self.c.facts.Unreadable('Docker is down')
        plan = self.plan(cfg, dangling=dangling)
        named = {entry.rule for entry in plan.items + plan.kept}
        self.assertEqual(named, set(self.c.rules.RULES))

    def test_idle_folders_are_the_entries_its_names_take(self):
        backups = self.mkdir('backups')
        self.big(os.path.join(backups, 'copy-1.tar'), 2)
        self.big(os.path.join(backups, 'other.tar'), 1)
        self.big(os.path.join(backups, '.hidden.tar'), 1)
        cfg = self.cfg(idle={'folders': [{'root': backups, 'names': ['copy-*'], 'days': 7}]})
        sized = self.classes(cfg)['idle folders']
        self.assertEqual(sized.problems, [])
        self.assertGreaterEqual(sized.total, 2 * MB)
        self.assertLess(sized.total, 3 * MB)
        self.assertEqual(self.classes(self.cfg())['idle folders'].total, 0)

        marked = self.mkdir('backups', 'marked')
        self.big(os.path.join(marked, 'data'), 2)
        self.file(os.path.join(marked, 'run', 'marker'))
        self.big(self.path('backups', 'unmarked', 'data'), 4)
        self.big(self.path('backups', 'loose-file'), 4)
        self.big(self.path('backups', 'too-deep', 'data'), 4)
        self.file(self.path('backups', 'too-deep', 'run', 'nested', 'marker'))
        cfg = self.cfg(idle={'folders': [{'root': self.path('backups'), 'holds': ['marker'], 'depth': 2, 'days': 7}]})
        sized = self.classes(cfg)['idle folders']
        self.assertEqual(sized.total, self.c.report.Sizer().size(marked)[0])
        self.assertEqual(sized.unread, [])

        locked = self.mkdir('backups', 'locked')
        scan = os.scandir

        def scandir(path):
            if path == locked:
                raise PermissionError(errno.EACCES, 'Permission denied', path)
            return scan(path)

        with mock.patch.object(os, 'scandir', side_effect=scandir):
            code, lines = self.report(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn(f'could not read 1 folder: {locked}: Permission denied', self.part(lines[0], 'idle folders'))
        self.assertIn('(with what could not be read)', self.part(lines[0], 'everything else'))

    def test_worktrees_are_the_folders_the_rule_looks_at(self):
        clone = self.clone('base')
        tree = self.worktree(clone, 'fix-1')
        self.big(os.path.join(tree, 'build.bin'), 2)
        self.big(self.path('trees', 'not-git', 'a.bin'), 3)            # in the root, but no worktree of the repository
        other = self.clone('other', repo='acme/other')
        self.big(os.path.join(other, 'b.bin'), 4)                      # a clone of another repository
        sized = self.classes(self.repo_cfg())['worktrees']
        self.assertEqual(sized.problems, [])
        self.assertGreaterEqual(sized.total, 2 * MB)
        self.assertLess(sized.total, 3 * MB)
        self.assertEqual(self.classes(self.cfg())['worktrees'].total, 0)

    def test_one_worktree_that_cannot_be_read_is_named_and_the_rest_still_count(self):
        clone = self.clone('base')
        tree = self.worktree(clone, 'fix-1')
        self.big(os.path.join(tree, 'build.bin'), 2)
        gone = self.clone('gone', into=self.mkdir('elsewhere'))
        orphan = self.worktree(gone, 'fix-2')                          # its main repository is broken below
        shutil.rmtree(gone)
        os.makedirs(os.path.join(gone, '.git', 'worktrees', 'fix-2'))  # its git folder is there, and git fails
        sized = self.classes(self.repo_cfg())['worktrees']
        self.assertEqual(sized.problems, [])
        self.assertGreaterEqual(sized.total, 2 * MB)
        self.assertEqual(len(sized.unread), 1, sized.unread)
        self.assertTrue(sized.unread[0].startswith(orphan + ' ('), sized.unread)
        code, lines = self.report(self.repo_cfg())
        self.assertEqual(code, 1, lines)
        text = self.part(lines[0], 'worktrees')
        self.assertTrue(text.startswith('0.0 GB (could not read 1 worktree: ' + orphan + ' ('), text)
        self.assertIn('(with what could not be read)', self.part(lines[0], 'everything else'))

    def test_an_orphaned_worktree_counts_and_is_no_error(self):
        """A worktree whose main repository is gone (its git folder too) is no "could not read": git can never
        answer for it, and the worktrees rule keeps it under its own name. It counts in the class."""
        gone = self.clone('gone', into=self.mkdir('elsewhere'))
        orphan = self.worktree(gone, 'fix-2')
        self.big(os.path.join(orphan, 'build.bin'), 2)
        shutil.rmtree(gone)
        sized = self.classes(self.repo_cfg())['worktrees']
        self.assertEqual((sized.problems, sized.unread), ([], []))
        self.assertGreaterEqual(sized.total, 2 * MB)
        code, lines = self.report(self.repo_cfg())
        self.assertEqual(code, 0, lines)

    def test_shared_machine_skips_foreign_roots_and_temp_entries_but_reports_own_errors(self):
        foreign = self.mkdir('other-home')
        private = os.path.join(foreign, 'repo')
        tmp = self.old_dir('job-other')
        idle = self.mkdir('other-idle')
        cfg = self.repo_cfg(checkpoints={'repos': [private]}, idle={'folders': [{'root': idle, 'days': 7}]},
                            tmp={'root': self.tmp, 'patterns': {'job-*': 7}})
        lstat = os.lstat

        def owned(path, *args, **kwargs):
            if path == private:
                raise PermissionError(errno.EACCES, 'Permission denied', path)
            st = lstat(path, *args, **kwargs)
            if path in (foreign, tmp, idle, self.trees):
                other = types.SimpleNamespace(**{k: getattr(st, k) for k in dir(st) if k.startswith('st_')})
                other.st_uid += 1
                return other
            return st
        with mock.patch.object(os, 'lstat', owned):
            code, lines = self.run_cleaner(cfg, really=False)
            self.assertEqual(code, 0, lines)
            for path in (private, self.trees, idle):
                self.assertTrue(any(path in line and "not this user's" in line for line in lines), lines)
            self.assertEqual(self.classes(cfg)['temp'].total, 0)
            self.assertEqual(self.report(cfg)[0], 0)
            self.assertTrue(os.path.isdir(tmp))
        with mock.patch.object(os, 'lstat', side_effect=lambda path, *a, **k:
                               owned(path) if path == private else lstat(path, *a, **k)):
            self.assertEqual(self.run_cleaner(cfg, really=False)[0], 1)

    def test_temp_is_the_entries_a_pattern_takes(self):
        self.big(self.path('tmp', 'job-1', 'a.bin'), 2)                # taken by the pattern, whatever its age
        self.big(self.path('tmp', 'other', 'a.bin'), 3)
        self.big(self.path('tmp', 'claude-1', 'a.bin'), 4)              # a name no pattern may take
        sized = self.classes(self.tmp_cfg({'job-*': 7, 'claude-*': 1}))['temp']
        self.assertGreaterEqual(sized.total, 2 * MB)
        self.assertLess(sized.total, 3 * MB)
        self.assertEqual(self.classes(self.cfg())['temp'].total, 0)    # no pattern: the rule looks at nothing
        self.big(self.path('tmp', 'job-2', 'a.bin'), 2)                # more than tmp.maxEntries: a lower bound, said
        cfg = self.cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 7}, 'maxEntries': 1})
        sized = self.classes(cfg)['temp']
        self.assertEqual((sized.unsized, sized.total >= 2 * MB, sized.total < 3 * MB), (1, True, True))
        code, lines = self.report(cfg)
        self.assertIn('temp at least 0.0 GB (1 more entries not sized: tmp.maxEntries)', lines[-1])
        self.assertIn('everything else 100.0 GB (with what was not sized)', lines[-1])

    def test_agent_transcripts_and_t3_data_are_the_must_keep_groups(self):
        self.big(self.path('home', '.claude', 'projects', 'a.jsonl'), 1)
        self.big(self.path('home', '.claude-2', 'b.jsonl'), 2)
        self.big(self.path('home', '.codex', 'sessions', 'c.jsonl'), 1)
        self.big(self.path('home', '.t3', 'userdata', 'state.sqlite'), 3)
        self.big(self.path('home', '.t3', 'projects', 'big.bin'), 5)     # not T3's data: everything else
        got = self.classes(self.cfg())
        self.assertGreaterEqual(got['agent tool homes'].total, 4 * MB)
        self.assertLess(got['agent tool homes'].total, 5 * MB)
        self.assertGreaterEqual(got['T3 data'].total, 3 * MB)
        self.assertLess(got['T3 data'].total, 4 * MB)

    def test_docker_volumes_are_dockers_own_measure_and_off_unless_turned_on(self):
        exe, state = self.stub('docker', fx.STUB_DOCKER, {'volumes': {fx.HEX: {'size': '1.5GB'}, 'named': {'size': '500MB'}},
                                                          'root': self.dir})
        with mock.patch.object(self.c.facts, 'DOCKER', exe):
            code, lines = self.report(self.cfg(), docker=self.c.facts.docker_volume_sizes)
            self.assertEqual(self.part(lines[0], 'all docker volumes'), 'off')
            self.assertEqual(self.calls(state), [])                     # off: Docker is not even asked
            code, lines = self.report(self.cfg(docker={'enabled': True}), docker=self.c.facts.docker_volume_sizes)
            self.assertEqual(code, 0, lines)
            self.assertEqual(self.part(lines[0], 'all docker volumes'), f'{2e9 / GB:.1f} GB')
            with open(state) as f:
                broken = {**json.load(f), 'fail': True}
            with open(state, 'w') as f:
                json.dump(broken, f)
            code, lines = self.report(self.cfg(docker={'enabled': True}), docker=self.c.facts.docker_volume_sizes)
        self.assertEqual(code, 1)
        self.assertIn('could not read (Docker', self.part(lines[0], 'all docker volumes'))

    def test_a_size_docker_cannot_tell_is_could_not_read(self):
        exe, _ = self.stub('docker', fx.STUB_DOCKER, {'volumes': {fx.HEX: {'size': 'N/A'}}, 'root': self.dir})
        with mock.patch.object(self.c.facts, 'DOCKER', exe):
            code, lines = self.report(self.cfg(docker={'enabled': True}), docker=self.c.facts.docker_volume_sizes)
        self.assertEqual(code, 1)
        self.assertIn('could not read', self.part(lines[0], 'all docker volumes'))

    def test_everything_else_is_the_rest_of_the_used_disk(self):
        cfg = self.cfg(docker={'enabled': True})
        docker = lambda: ({fx.HEX: 5 * GB}, self.dir)   # noqa: E731  (on the test folder's disk)
        line = self.report(cfg, docker=docker, disk=(10 * GB, 50 * GB, None))[1][0]
        self.assertEqual(self.part(line, 'all docker volumes'), '5.0 GB')
        self.assertEqual(self.part(line, 'everything else'), '5.0 GB (10.0 GB of 50.0 GB used)')
        line = self.report(cfg, docker=docker, disk=(10 * GB, 50 * GB, -1))[1][0]
        self.assertEqual(self.part(line, 'all docker volumes'), '5.0 GB (on another disk)')
        self.assertEqual(self.part(line, 'everything else'), '10.0 GB (10.0 GB of 50.0 GB used)')

        self.big(self.path('home', '.claude', 'a.jsonl'), 2)
        counted = self.classes(self.cfg())['agent tool homes'].total
        line = self.report(self.cfg(), disk=(10 * GB, 50 * GB, None))[1][0]
        self.assertEqual(self.part(line, 'everything else'), f'{(10 * GB - counted) / GB:.1f} GB (10.0 GB of 50.0 GB used)')
        # A class on another disk is shown, and not taken off this disk's rest.
        line = self.report(self.cfg(), disk=(10 * GB, 50 * GB, -1))[1][0]
        self.assertEqual(self.part(line, 'agent tool homes'), '0.0 GB (on another disk)')
        self.assertEqual(self.part(line, 'everything else'), '10.0 GB (10.0 GB of 50.0 GB used)')

    def test_the_report_deletes_and_changes_nothing(self):
        d = self.old_dir('job-1', 400)
        self.finished('fix-1', hours=400)
        self.big(self.path('home', '.claude', 'a.jsonl'))
        cfg = self.repo_cfg(tmp={'root': self.tmp, 'patterns': {'job-*': 1}})
        before = self.listing()
        code, lines = self.report(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.listing(), before)                       # no log yet: not even a mark
        self.assertTrue(os.path.isdir(d))


class Sizes(Case):
    def test_links_are_never_followed(self):
        self.big(self.path('elsewhere', 'big.bin'), 8)
        os.makedirs(self.path('home', '.claude'))
        os.symlink(self.path('elsewhere', 'big.bin'), self.path('home', '.claude', 'link.bin'))
        os.symlink(self.path('elsewhere'), self.path('home', '.claude', 'link-dir'))
        os.symlink(self.path('elsewhere'), self.path('home', '.claude-linked'))    # a whole agent home that is a link
        os.makedirs(self.path('home', '.t3'))
        os.symlink(self.path('elsewhere'), self.path('home', '.t3', 'userdata'))
        got = self.classes(self.cfg())
        self.assertLess(got['agent tool homes'].total, MB)
        self.assertLess(got['T3 data'].total, MB)
        os.symlink(self.path('elsewhere'), self.path('home', '.t3x'))             # a link in the middle of a pattern
        os.makedirs(self.path('elsewhere', 'userdata'))
        self.big(self.path('elsewhere', 'userdata', 'db'), 4)
        self.assertLess(self.classes(self.cfg())['T3 data'].total, MB)

        self.big(self.path('elsewhere', 'backups', 'data'), 4)
        for link, target, root in (
            (self.path('backups'), self.path('elsewhere', 'backups'), self.path('backups')),
            (self.path('alias'), self.path('elsewhere'), self.path('alias', 'backups')),
        ):
            with self.subTest(root=root):
                os.symlink(target, link)
                cfg = self.cfg(idle={'folders': [{'root': root, 'days': 7}]})
                self.assertIn(root, cfg.idle_roots)
                self.assertEqual(self.classes(cfg)['idle folders'].total, 0)

    def test_hard_links_count_once_in_a_class_and_across_classes(self):
        one = self.big(self.path('home', '.claude', 'a.bin'), 4)
        os.link(one, self.path('home', '.claude', 'b.bin'))
        os.makedirs(self.path('home', '.t3', 'userdata'))
        os.link(one, self.path('home', '.t3', 'userdata', 'c.bin'))
        got = self.classes(self.cfg())
        self.assertGreaterEqual(got['agent tool homes'].total, 4 * MB)
        self.assertLess(got['agent tool homes'].total, 5 * MB)
        self.assertLess(got['T3 data'].total, MB)                      # counted in the first class that reached it

    @unittest.skipIf(os.geteuid() == 0, 'root reads every folder')
    def test_a_class_that_cannot_be_read_says_so_and_the_rest_still_prints(self):
        self.big(self.path('home', '.claude', 'a.jsonl'))
        self.big(self.path('home', '.t3', 'userdata', 'locked', 'db'))
        os.chmod(self.path('home', '.t3', 'userdata', 'locked'), 0)
        code, lines = self.report(self.cfg())
        self.assertEqual(code, 1, lines)
        self.assertIn('could not read', self.part(lines[0], 'T3 data'))
        self.assertIn('Permission denied', self.part(lines[0], 'T3 data'))
        self.assertTrue(self.part(lines[0], 'agent tool homes').endswith(' GB'))
        self.assertIn('(with what could not be read)', self.part(lines[0], 'everything else'))
        self.assertIn('freed', lines[0])

    @unittest.skipIf(os.geteuid() == 0, 'root reads every folder')
    def test_an_unreadable_root_or_pattern_folder_is_could_not_read(self):
        self.mkdir('tmp', 'job-1')
        os.chmod(self.tmp, 0o300)
        self.assertNotEqual(self.classes(self.tmp_cfg({'job-*': 1}))['temp'].problems, [])
        os.chmod(self.tmp, 0o700)
        os.makedirs(self.path('home', '.t3-locked'))
        os.chmod(self.path('home', '.t3-locked'), 0o300)            # it may be passed through: nothing missed
        self.assertEqual(self.classes(self.cfg())['T3 data'].problems, [])
        os.chmod(self.path('home', '.t3-locked'), 0)                # whether its userdata is there cannot be told
        self.assertNotEqual(self.classes(self.cfg())['T3 data'].problems, [])
        os.chmod(self.path('home', '.t3-locked'), 0o700)
        os.chmod(self.home, 0o300)                                  # the * of ~/.t3* cannot be listed
        try:
            self.assertNotEqual(self.classes(self.cfg())['T3 data'].problems, [])
        finally:
            os.chmod(self.home, 0o755)

    def scandir_with_device(self, path, dev):
        """os.scandir, but the entry at `path` says it is on device `dev` (another filesystem mounted there)."""
        real = os.scandir

        @contextlib.contextmanager
        def scandir(folder):
            with real(folder) as it:
                entries = list(it)
            yield [types.SimpleNamespace(name=e.name, path=e.path, stat=self.stat_on(e, dev) if e.path == path else e.stat)
                   for e in entries]
        return mock.patch.object(os, 'scandir', scandir)

    @staticmethod
    def stat_on(entry, dev):
        def stat(follow_symlinks=True):
            st = entry.stat(follow_symlinks=follow_symlinks)
            return types.SimpleNamespace(st_mode=st.st_mode, st_nlink=st.st_nlink, st_ino=st.st_ino,
                                         st_blocks=st.st_blocks, st_dev=dev)
        return stat

    def test_another_filesystem_is_not_entered(self):
        self.big(self.path('home', '.claude', 'disk', 'big.bin'), 4)
        self.assertGreaterEqual(self.classes(self.cfg())['agent tool homes'].total, 4 * MB)
        with self.scandir_with_device(self.path('home', '.claude', 'disk'), os.stat(self.home).st_dev + 1):
            self.assertLess(self.classes(self.cfg())['agent tool homes'].total, MB)

    def test_a_mount_point_inside_is_not_entered(self):
        """A bind mount of a folder of the same disk has the same device number: only the mount list shows it."""
        self.big(self.path('home', '.claude', 'bound', 'big.bin'), 4)
        self.assertGreaterEqual(self.classes(self.cfg())['agent tool homes'].total, 4 * MB)
        got = self.classes(self.cfg(), mount_points={'/', self.path('home', '.claude', 'bound')})
        self.assertLess(got['agent tool homes'].total, MB)

    def test_the_report_uses_the_mount_list_and_says_when_it_cannot_read_it(self):
        seen, real = [], self.c.report.Sizer
        with mock.patch.object(self.c.report, 'Sizer', lambda points=(): seen.append(set(points)) or real(points)):
            code, lines = self.report(self.cfg(), mounts=lambda: {'/', '/x'})
        self.assertEqual((code, seen), (0, [{'/', '/x'}]), lines)
        self.assertIn('/', self.c.report.mount_points())                # the default reads this machine's list

        def broken():
            raise self.c.facts.Unreadable('/proc/self/mountinfo: Permission denied')
        code, lines = self.report(self.cfg(), mounts=broken)
        self.assertEqual(code, 1, lines)
        self.assertIn('; the mount list could not be read (/proc/self/mountinfo: Permission denied)', lines[0])

    def test_a_folder_that_is_gone_counts_nothing(self):
        self.assertEqual(self.c.report.Sizer().size(self.path('no-such')), (0, None, []))

    def test_a_too_deep_path_is_counted_as_could_not_read_without_failing_the_report(self):
        """A tree deeper than PATH_MAX (ENAMETOOLONG) is counted as could not read on its class and carried in
        everything else, while the rest of the class still counts and the report still exits 0."""
        def make_deep(top, depth=1500):
            os.makedirs(top)
            fd = os.open(top, os.O_RDONLY | os.O_DIRECTORY)
            try:
                for _ in range(depth):
                    os.mkdir('dd', dir_fd=fd)
                    down = os.open('dd', os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                    os.close(fd)
                    fd = down
                os.close(os.open('f', os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd))
            finally:
                os.close(fd)

        def remove_deep(top):
            if not os.path.lexists(top):
                return
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            below, fd = [], os.open(top, flags)
            try:
                while True:
                    sub = None
                    with os.scandir(fd) as entries:
                        for e in entries:
                            if e.is_dir(follow_symlinks=False):
                                sub = e.name
                                break
                            os.unlink(e.name, dir_fd=fd)
                    if sub is not None:
                        down = os.open(sub, flags, dir_fd=fd)
                        os.close(fd)
                        fd = down
                        below.append(sub)
                    elif below:
                        up = os.open('..', flags, dir_fd=fd)
                        os.close(fd)
                        fd = up
                        os.rmdir(below.pop(), dir_fd=fd)
                    else:
                        break
            finally:
                os.close(fd)
            os.rmdir(top)

        self.big(self.path('tmp', 'job-good', 'a.bin'), 2)
        deep = self.path('tmp', 'job-deep')
        self.addCleanup(remove_deep, deep)
        make_deep(deep)
        cfg = self.tmp_cfg({'job-*': 7})
        sized = self.classes(cfg)['temp']
        self.assertEqual(sized.problems, [])
        self.assertEqual(len(sized.soft_unread), 1, sized.soft_unread)
        self.assertIn('File name too long', sized.soft_unread[0])
        self.assertGreaterEqual(sized.total, 2 * MB)
        code, lines = self.report(cfg)
        self.assertEqual(code, 0, lines)
        text = self.part(lines[0], 'temp')
        self.assertTrue(text.startswith('0.0 GB (could not read 1 path: '), text)
        self.assertIn('File name too long', text)
        self.assertIn('(with what could not be read)', self.part(lines[0], 'everything else'))


class Freed(Case):
    def deleted(self, path, size='1.0 GB', rule='tmp', ago=0):
        return f'{stamp(ago)} deleted {path} ({size}, {rule}: not changed for 9 days (x: 1 day))'

    def tail(self, line):
        return line.split('; ', 1)[1]

    def test_no_log_means_nothing_freed(self):
        cfg = self.cfg()
        code, lines = self.report(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.tail(lines[0]), 'freed 0.0 GB (no delete in the log yet)')
        self.assertFalse(os.path.lexists(cfg.report_file))
        self.assertFalse(os.path.lexists(os.path.dirname(cfg.log_file)))    # nothing made where the log would be

    def test_the_deletes_in_the_log_add_up(self):
        cfg = self.cfg()
        self.write_log(cfg, [f'{stamp(99)} deleting /tmp/a (1.0 GB, tmp: old)', self.deleted('/tmp/a', '1.5 GB', ago=99),
                             self.deleted('docker volume ' + fx.HEX, 'size not known', 'docker'),
                             self.deleted('/w/x', '512.0 MB', 'worktrees'), f'{stamp()} total: deleted 3 (2.0 GB), kept 0, failed 0'])
        code, lines = self.report(cfg)
        self.assertEqual(code, 0, lines)
        self.assertIn(f'freed since the log began at {stamp(99)[:10]}', self.tail(lines[0]))
        self.assertIn('2.0 GB (3 deletes, 1 of unknown size)', self.tail(lines[0]))
        self.assertNotIn('not understood', lines[0])

    def test_the_next_report_counts_only_what_came_after(self):
        cfg = self.cfg()
        log = [self.deleted('/tmp/a', '2.0 GB')]
        self.write_log(cfg, log)
        self.assertIn('2.0 GB (1 delete)', self.report(cfg)[1][0])
        self.assertTrue(os.path.isfile(cfg.report_file))
        line = self.report(cfg)[1][0]
        self.assertIn('freed since the last report at', line)
        self.assertIn(' 0.0 GB (0 deletes)', line)
        log += [self.deleted('/tmp/b', '3.0 GB'), f'{stamp()} total: deleted 1 (3.0 GB), kept 0, failed 0']
        self.write_log(cfg, log)
        self.assertIn(' 3.0 GB (1 delete)', self.report(cfg)[1][0])
        self.assertNotIn('trimmed', line)
        # The log was trimmed past the last report's line: every line left is newer than that report, and deletes
        # trimmed away with that line were never counted, so the figure is a floor and says so.
        log = [self.deleted('/tmp/c', '1.0 GB'), self.deleted('/tmp/d', '1.0 GB')]
        self.write_log(cfg, log)
        line = self.report(cfg)[1][0]
        self.assertIn(' at least 2.0 GB (2 deletes); log trimmed since the last report', line)
        self.assertNotIn('trimmed', self.report(cfg)[1][0])             # the next report has its line again

    def test_two_reports_at_once_the_second_waits_its_turn(self):
        """A second report while one runs says so, exits 1 and leaves the mark: the deletes are counted once."""
        cfg = self.cfg()
        a = self.deleted('/tmp/a', '2.0 GB')
        self.write_log(cfg, [a])
        self.assertIn(' 2.0 GB (1 delete)', self.report(cfg)[1][0])
        with open(cfg.report_file) as f:
            mark = f.read()
        self.write_log(cfg, [a, self.deleted('/tmp/b', '3.0 GB')])
        fd = os.open(cfg.report_lock_file, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)              # the first report, still running
            code, lines = self.report(cfg)
        finally:
            os.close(fd)
        self.assertEqual(code, 1, lines)
        self.assertEqual(lines, [f'fork-cleaner: another report is running (it holds {cfg.report_lock_file}): no report, the mark stays'])
        with open(cfg.report_file) as f:
            self.assertEqual(f.read(), mark)
        self.assertIn(' 3.0 GB (1 delete)', self.report(cfg)[1][0])    # the lock is free again: counted once

    def test_lines_of_an_older_version_are_skipped_and_counted(self):
        cfg = self.cfg()
        self.write_log(cfg, [self.deleted('/tmp/a', '1.0 GB'),
                             f'{stamp()} removed /tmp/old (rule tmp)',               # a word this version does not write
                             f'{stamp()} deleted /tmp/b 1.0 GB',                    # a delete without its size and rule
                             f'{stamp()} deleted /tmp/c (1.0 GB, scratch: old)',      # a rule this version does not have
                             'a line without a time'])
        code, lines = self.report(cfg)
        self.assertEqual(code, 0, lines)
        self.assertIn(' 1.0 GB (1 delete); 4 log lines not understood, skipped', lines[0])

    def test_a_line_still_being_written_waits_for_the_next_report(self):
        cfg = self.cfg()
        a, b = self.deleted('/tmp/a', '1.0 GB'), self.deleted('/tmp/b', '4.0 GB')
        self.write_log(cfg, [a, b[:30]], end='')
        self.assertIn(' 1.0 GB (1 delete)', self.report(cfg)[1][0])
        self.write_log(cfg, [a, b])
        self.assertIn(' 4.0 GB (1 delete)', self.report(cfg)[1][0])

    def test_a_log_that_is_not_the_cleaners_is_could_not_read(self):
        cfg = self.cfg()
        self.write_log(cfg, ['somebody else\'s file'])
        code, lines = self.report(cfg)
        self.assertEqual(code, 1)
        self.assertIn('freed could not read (the log', lines[0])
        self.assertFalse(os.path.lexists(cfg.report_file))

    def test_a_mark_it_cannot_use_counts_the_whole_log_and_says_so(self):
        cfg = self.cfg()
        self.write_log(cfg, [self.deleted('/tmp/a', '1.0 GB')])
        with open(cfg.report_file, 'w') as f:
            f.write('{"version": 99}\n')
        code, lines = self.report(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn(' 1.0 GB (1 delete) (the last report\'s mark could not be read', lines[0])
        self.assertEqual(self.report(cfg)[0], 0)                       # the mark was written anew

    def test_a_mark_that_cannot_be_written_is_said(self):
        cfg = self.cfg()
        self.write_log(cfg, [self.deleted('/tmp/a', '1.0 GB')])
        os.mkdir(cfg.report_file)
        code, lines = self.report(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('the next report counts these deletes again', lines[-1])


    def test_with_out_the_line_is_written_before_the_mark_moves(self):
        """#491: a line that went nowhere must be counted again. With --out the line is appended to the file (and
        synced) first; when that fails the mark stays, so the next report counts the same deletes."""
        cfg = self.cfg()
        a = self.deleted('/tmp/a', '2.0 GB')
        self.write_log(cfg, [a])
        out = self.path('state', 'daily', 'report.log')
        code, lines = self.report(cfg, out=out)
        self.assertEqual(code, 0, lines)
        with open(out) as f:
            self.assertEqual(f.read(), lines[0] + '\n')
        self.assertIn('2.0 GB (1 delete)', lines[0])
        self.assertTrue(os.path.isfile(cfg.report_file))
        self.write_log(cfg, [a, self.deleted('/tmp/b', '3.0 GB')])
        os.remove(out)
        os.mkdir(out)                                          # the line cannot be written
        mark = open(cfg.report_file).read()
        code, lines = self.report(cfg, out=out)
        self.assertEqual(code, 1, lines)
        self.assertIn('the mark stays', lines[-1])
        self.assertEqual(open(cfg.report_file).read(), mark)
        os.rmdir(out)
        code, lines = self.report(cfg, out=out)                # delivered now: the same delete is counted
        self.assertEqual(code, 0, lines)
        self.assertIn(' 3.0 GB (1 delete)', lines[0])
        os.remove(out)
        os.symlink(self.path('elsewhere.log'), out)            # never written through a link
        self.assertEqual(self.report(cfg, out=out)[0], 1)
        self.assertFalse(os.path.lexists(self.path('elsewhere.log')))
        os.remove(out)
        open(out, 'w').close()                                 # there already: only the line is synced
        mark = open(cfg.report_file).read()
        with mock.patch.object(self.c.report.os, 'fsync', side_effect=OSError(5, 'Input/output error')):
            self.assertEqual(self.report(cfg, out=out)[0], 1)      # written but not known to be on disk
        self.assertEqual(open(cfg.report_file).read(), mark)

    def test_with_out_a_new_file_is_synced_with_its_folder(self):
        """The first line makes the file: its folder is synced too, else a power cut can keep the mark and lose the
        file. A file already there needs only its own sync."""
        cfg = self.cfg()
        self.write_log(cfg, [self.deleted('/tmp/a', '2.0 GB')])
        out = self.path('state', 'daily', 'report.log')
        synced, real = [], os.fsync

        def fsync(fd):
            synced.append('folder' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file')
            real(fd)
        for there, want in ((False, ['file', 'folder']), (True, ['file'])):
            with self.subTest(there=there):
                synced.clear()
                with mock.patch.object(self.c.report.os, 'fsync', fsync):
                    code, lines = self.report(cfg, out=out)
                self.assertEqual(code, 0, lines)
                self.assertEqual(synced, want)

    def test_no_mark_leaves_the_mark(self):
        cfg = self.cfg()
        self.write_log(cfg, [self.deleted('/tmp/a', '2.0 GB')])
        for _ in range(2):
            code, lines = self.report(cfg, mark=False)
            self.assertEqual(code, 0, lines)
            self.assertIn('2.0 GB (1 delete)', lines[0])
            self.assertFalse(os.path.lexists(cfg.report_file))

    def test_an_old_tools_log_left_behind_is_not_read_or_changed(self):
        """#491, state: the tool the cleaner replaces leaves its log, with lines that look like the cleaner's
        ("<time> deleted <path> (<size>, <rule>: ...)"). The cleaner's own log is another file: the old deletes are
        not counted, and the old log is not touched."""
        old = self.file(self.path('home', '.local', 'state', 'old-retention.log'),
                        self.deleted('/tmp/old', '9.0 GB') + '\n')
        before = (open(old).read(), os.stat(old).st_mtime)
        cfg = self.cfg(logFile='~/.local/state/fork-cleaner/cleaner.log')
        code, lines = self.report(cfg, out=self.path('state', 'daily', 'report.log'))
        self.assertEqual(code, 0, lines)
        self.assertIn('freed 0.0 GB (no delete in the log yet)', lines[0])
        self.assertEqual((open(old).read(), os.stat(old).st_mtime), before)


class LowDisk(Case):
    """#982: the daily report warns when the home folder's disk has less than cleaner.report.warnFreeGB free (60 GB
    unless the machine file says otherwise), and names the largest folders in the home folder."""

    def test_under_the_warning_the_line_names_the_largest_folders_in_the_home(self):
        self.big(self.path('home', 'work', 'a', 'a.bin'), 3)
        self.big(self.path('home', '.cache', 'b.bin'), 2)
        for i in range(5):
            self.big(self.path('home', f'small-{i}', 'c.bin'), 1)
        self.big(self.path('home', 'notes.bin'), 4)          # a file, not a folder
        os.symlink(self.path('home', 'work'), self.path('home', 'work-link'))     # a link is not followed
        code, lines = self.report(self.cfg(), disk=(150 * GB, 200 * GB, None, 50 * GB))
        self.assertEqual(code, 0, lines)
        tail = lines[0].split('; ')[-1]
        self.assertTrue(tail.startswith(f'LOW DISK: 50.0 GB free, under 60 GB: largest folders in {self.home}: '
                                        'work 3.0 MB, .cache 2.0 MB, small-'), tail)
        self.assertEqual(tail.count(' MB'), 5, 'the five largest')
        self.assertNotIn('notes.bin', tail)
        self.assertNotIn('work-link', tail)
        # above it: no warning, and the home is not walked for it
        code, lines = self.report(self.cfg(), disk=(100 * GB, 200 * GB, None, 61 * GB))
        self.assertNotIn('LOW DISK', lines[0])

    def test_the_machine_file_sets_the_warning_and_0_turns_it_off(self):
        code, lines = self.report(self.cfg(report={'warnFreeGB': 40}), disk=(150 * GB, 200 * GB, None, 50 * GB))
        self.assertNotIn('LOW DISK', lines[0])
        code, lines = self.report(self.cfg(report={'warnFreeGB': 100}), disk=(150 * GB, 200 * GB, None, 50 * GB))
        self.assertIn('LOW DISK: 50.0 GB free, under 100 GB', lines[0])
        code, lines = self.report(self.cfg(report={'warnFreeGB': 0}), disk=(199 * GB, 200 * GB, None, 0))
        self.assertNotIn('LOW DISK', lines[0])
        for bad in ({'warnFreeGB': -1}, {'warnFreeGB': '60'}, {'warn': 60}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.cfg(report=bad)

    def test_a_folder_on_another_disk_or_at_a_mount_point_is_not_walked_or_named(self):
        # a share mounted in the home folder would otherwise be walked in full, and it is not this disk's space
        self.big(self.path('home', 'work', 'a.bin'), 1)
        share, other = self.big(self.path('home', 'share', 'b.bin'), 3), self.big(self.path('home', 'other', 'c.bin'), 2)
        share, other = os.path.dirname(share), os.path.dirname(other)
        real = os.lstat

        def lstat(path, *a, **kw):              # `other` is on another disk: another device number
            st = real(path, *a, **kw)
            if path != other:
                return st
            return types.SimpleNamespace(**{**{k: getattr(st, k) for k in dir(st) if k.startswith('st_')},
                                            'st_dev': st.st_dev + 1})
        with mock.patch.object(self.c.report.os, 'lstat', lstat):
            code, lines = self.report(self.cfg(), disk=(150 * GB, 200 * GB, None, 50 * GB), mounts=lambda: {'/', share})
        self.assertEqual(code, 0, lines)
        tail = lines[0].split('; ')[-1]
        self.assertTrue(tail.endswith(f'largest folders in {self.home}: work 1.0 MB'), tail)

    @unittest.skipIf(os.geteuid() == 0, 'root reads every folder')
    def test_a_folder_it_cannot_read_in_full_says_at_least(self):
        self.big(self.path('home', 'locked', 'inner', 'a.bin'), 2)
        os.chmod(self.path('home', 'locked', 'inner'), 0)
        self.addCleanup(os.chmod, self.path('home', 'locked', 'inner'), 0o700)
        code, lines = self.report(self.cfg(), disk=(150 * GB, 200 * GB, None, 50 * GB))
        self.assertIn('locked at least ', lines[0].split('; ')[-1])


class Command(Case):
    def test_the_command_reads_the_machine_file(self):
        path = self.path('machine.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'cleaner': dict(self.section)}, f)
        lines = []
        with mock.patch.object(self.c.config, 'MACHINE_FILE', path), \
                mock.patch.object(self.c.config, 'MACHINE_OWNER', os.getuid()):
            self.assertEqual(self.c.engine.main(['report'], say=lines.append), 0)
            self.assertTrue(lines[0].startswith('disk on '), lines)
            with mock.patch.object(self.c.engine.os, 'geteuid', lambda: 0):
                self.assertEqual(self.c.engine.main(['report'], say=lines.append), 2)
            self.assertEqual(self.c.engine.main(['report', '--all'], say=lines.append), 2)
            for bad in (['report', '--out'], ['report', '--out', 'relative.log'], ['plan', '--no-mark'],
                        ['report', '--out', '/a', '--out', '/b']):
                self.assertEqual(self.c.engine.main(bad, say=lines.append), 2, bad)
            out = self.path('out', 'report.log')
            self.assertEqual(self.c.engine.main(['report', '--no-mark', '--out', out], say=lines.append), 0)
            with open(out) as f:
                self.assertEqual(f.read(), lines[-1] + '\n')

    def test_the_command_measures_the_tests_own_home_and_not_the_runners(self):
        # under the warning level the report walks the whole home folder: on a runner with less free disk than the
        # default 60 GB this test measured the runner's real home for many minutes
        self.big(self.path('home', 'work', 'a.bin'), 1)
        path = self.path('machine.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'cleaner': {**self.section, 'report': {'warnFreeGB': 10 ** 9}}}, f)
        lines = []
        with mock.patch.object(self.c.config, 'MACHINE_FILE', path), \
                mock.patch.object(self.c.config, 'MACHINE_OWNER', os.getuid()):
            self.assertEqual(self.c.config.load().home, self.home)
            self.assertEqual(self.c.engine.main(['report', '--no-mark'], say=lines.append), 0, lines)
        self.assertTrue(lines[-1].endswith(f'largest folders in {self.home}: work 1.0 MB'), lines)


MUTATIONS = {
    'low disk: another disk is not walked': ('report', ' or st.st_dev != home_dev', '', LowDisk,
                                             'test_a_folder_on_another_disk_or_at_a_mount_point_is_not_walked_or_named'),
    'low disk: a mount point is not walked': ('report', ' or path in sizer.mount_points', '', LowDisk,
                                              'test_a_folder_on_another_disk_or_at_a_mount_point_is_not_walked_or_named'),
    'out: the mark moves only after the line is written': ('report', "            return 1\n    say(line)", "            pass\n    say(line)",
                                                           Freed, 'test_with_out_the_line_is_written_before_the_mark_moves'),
    'out: synced': ('report', '        os.fsync(fd)\n', '', Freed, 'test_with_out_the_line_is_written_before_the_mark_moves'),
    'out: a new file\'s folder synced': ('report', '            os.fsync(dfd)\n', '            pass\n', Freed,
                                         'test_with_out_a_new_file_is_synced_with_its_folder'),
    'an orphaned worktree counts': ('rules', "    if kind == 'worktree' and orphaned_worktree(path) is not None:\n        return kind\n",
                                    '', Classes, 'test_an_orphaned_worktree_counts_and_is_no_error'),
    'no mark': ('report', 'if mark and got.problem is None', 'if got.problem is None', Freed, 'test_no_mark_leaves_the_mark'),
    'one class list': ('report', 'for name, source in CLASSES]', "for name, source in CLASSES[:1]]",
                       Classes, 'test_the_classes_are_the_cleaners_own_list'),
    'worktrees: the rule\'s own folders': ('report', 'if kind is not None:', 'if True:', Classes, 'test_worktrees_are_the_folders_the_rule_looks_at'),
    'temp: the rule\'s own entries': ('report', 'if rules.tmp_match(cfg, entry) is not None]', 'if True]',
                                      Classes, 'test_temp_is_the_entries_a_pattern_takes'),
    'docker: off is not asked': ('report', 'if not cfg.docker_enabled:', 'if False:',
                                 Classes, 'test_docker_volumes_are_dockers_own_measure_and_off_unless_turned_on'),
    'docker: no size is no answer': ('facts', 'if not found:\n            raise Unreadable(f\'Docker (docker system df',
                                     'if False:\n            raise Unreadable(f\'Docker (docker system df',
                                     Classes, 'test_a_size_docker_cannot_tell_is_could_not_read'),
    'everything else: only this disk': ('report', 'counted = sum(s.by_dev.get(home_dev, 0) for s in classes)',
                                        'counted = sum(s.total for s in classes)', Classes, 'test_everything_else_is_the_rest_of_the_used_disk'),
    'links: not followed': ('report', 'est = entry.stat(follow_symlinks=False)', 'est = entry.stat()', Sizes, 'test_links_are_never_followed'),
    'links: not in a pattern': ('report', 'st = _lstat(base)', 'st = os.stat(base) if os.path.exists(base) else None',
                                Sizes, 'test_links_are_never_followed'),
    'could not read: a path in a pattern': ('report', "raise Unreadable(f'{path}: {ex.strerror}') from None", 'return None',
                                            Sizes, 'test_an_unreadable_root_or_pattern_folder_is_could_not_read'),
    'hard links: once': ('report', 'if key in self.seen:', 'if False:', Sizes, 'test_hard_links_count_once_in_a_class_and_across_classes'),
    'could not read: a folder': ('report', "problems.append(f'{folder}: {ex.strerror}')", 'pass',
                                 Sizes, 'test_a_class_that_cannot_be_read_says_so_and_the_rest_still_prints'),
    'could not read: ENAMETOOLONG does not fail the report': (
        'report', 'SOFT_UNREAD = frozenset({errno.ENAMETOOLONG, errno.ELOOP, errno.ENOTDIR, errno.EOVERFLOW})',
        'SOFT_UNREAD = frozenset()', Sizes,
        'test_a_too_deep_path_is_counted_as_could_not_read_without_failing_the_report'),
    'could not read: fails the report': ('report', 'failed = (any(s.problems or s.unread for s in classes) or', 'failed = (False and',
                                         Sizes, 'test_a_class_that_cannot_be_read_says_so_and_the_rest_still_prints'),
    'could not read: a pattern folder': ('report', "raise Unreadable(f'{base}: {ex.strerror}') from None", 'continue',
                                         Sizes, 'test_an_unreadable_root_or_pattern_folder_is_could_not_read'),
    'freed: no log is 0': ('report', 'except FileNotFoundError:\n        return out\n    except OSError as ex:\n        out.problem',
                           'except FileNotFoundError:\n        out.since = \'x\'\n        return out\n    except OSError as ex:\n        out.problem',
                           Freed, 'test_no_log_means_nothing_freed'),
    'freed: deletes add up': ('report', 'out.bytes += size', 'pass', Freed, 'test_the_deletes_in_the_log_add_up'),
    'freed: after the mark only': ('report', 'start = hits[-1] + 1 if hits else 0', 'start = 0', Freed, 'test_the_next_report_counts_only_what_came_after'),
    'freed: a trimmed log is said': ('report', 'out.trimmed = not hits', 'out.trimmed = False', Freed,
                                     'test_the_next_report_counts_only_what_came_after'),
    'freed: one report at a time': ('report', 'fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)', 'pass', Freed,
                                    'test_two_reports_at_once_the_second_waits_its_turn'),
    'every rule has a class': ('rules', "RULES = {'worktrees': plan_worktrees,", "RULES = {'no-such-rule': plan_tmp, 'worktrees': plan_worktrees,",
                               Classes, 'test_every_rule_and_every_must_keep_path_has_a_class'),
    'a plan names only listed rules': ('rules', 'planner(cfg, facts, out, measure)\n',
                                       "planner(cfg, facts, out, measure)\n    out.kept.append(Kept('/x', 'no-such-rule', 'x', 'x'))\n",
                                       Classes, 'test_every_rule_a_plan_runs_is_in_the_rule_list'),
    'worktrees: one unreadable does not hide the rest': ("report", "sized.unread.append(f'{path} ({ex})')   # one broken worktree",
                                                         "sized.problems.append(f'{path} ({ex})')   # one broken worktree",
                                                         Classes, 'test_one_worktree_that_cannot_be_read_is_named_and_the_rest_still_count'),
    'worktrees: an unreadable one fails the report': ('report', 'failed = (any(s.problems or s.unread for s in classes)',
                                                      'failed = (any(s.problems for s in classes)',
                                                      Classes, 'test_one_worktree_that_cannot_be_read_is_named_and_the_rest_still_count'),
    'mounts: another filesystem is not entered': ('report', 'est.st_dev != dev or ', '', Sizes, 'test_another_filesystem_is_not_entered'),
    'mounts: a mount point inside is not entered': ('report', ' or entry.path in self.mount_points', '', Sizes,
                                                    'test_a_mount_point_inside_is_not_entered'),
    'mounts: the report reads the mount list': ('report', 'sizer = Sizer(points)', 'sizer = Sizer()', Sizes,
                                                'test_the_report_uses_the_mount_list_and_says_when_it_cannot_read_it'),
    'mounts: an unreadable list fails the report': ('report', '\n              or mount_problem)', ')', Sizes,
                                                    'test_the_report_uses_the_mount_list_and_says_when_it_cannot_read_it'),
    'freed: the mark is moved': ('report', 'write_mark(cfg, got.mark)', 'pass', Freed, 'test_the_next_report_counts_only_what_came_after'),
    'freed: old lines counted': ('report', 'out.skipped += 1            # a line of an older', 'pass            # a line of an older',
                                 Freed, 'test_lines_of_an_older_version_are_skipped_and_counted'),
    'freed: a delete of an old format': ('report', 'if size is None:\n                out.skipped += 1', 'if size is None:\n                pass',
                                         Freed, 'test_lines_of_an_older_version_are_skipped_and_counted'),
    'freed: a half-written line waits': ('report', ".split('\\n')[:-1]", ".split('\\n')", Freed, 'test_a_line_still_being_written_waits_for_the_next_report'),
    'freed: only the cleaner\'s log': ('report', 'problem = log_problem(path=cfg.log_file)', 'problem = None',
                                       Freed, 'test_a_log_that_is_not_the_cleaners_is_could_not_read'),
    'freed: a bad mark is said': ('report', 'or got.mark_problem\n', '\n', Freed, 'test_a_mark_it_cannot_use_counts_the_whole_log_and_says_so'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
