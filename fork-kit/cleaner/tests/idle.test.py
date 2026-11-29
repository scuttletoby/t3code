"""The `idle` rule (lib/cleaner/idle.py) and its keys (config.py). Every folder lives in the test's own temporary
folder. The state cases: a second run (nothing left to do), an entry that changes or becomes one of the newest
between the plan and its delete (the last check keeps it), an entry inside a git work tree (only what git ignores
goes), a KEEP file above, and a machine file without the section (the rule looks at nothing). A delete stopped
half-way is the engine's journal (engine.test.py): the rule's entries are plain paths. RedCheck breaks each rule in
a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/idle.test.py
"""
import os, sys, unittest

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
        made = [self.age(self.file(os.path.join(root, f'copy-{n}.tar')), days) for n, days in ((1, 40), (2, 30), (3, 20))]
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
        plan = self.plan(self.idle_cfg(self.servers()))
        self.assertDeletes(plan, ignored, 'idle')
        self.assertKept(plan, untracked, 'git folder')
        self.assertKept(plan, tracked, 'git folder')

    def test_the_last_check_reads_it_all_again(self):
        root = self.mkdir('backups')
        old = self.server('backups', 'copy-1', days=40)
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
    'idle: newest stay': ('idle', 'entries[folder.keep:]', 'entries', Idle, 'test_its_newest_stay_and_names_pick_the_group'),
    'idle: the first entry': ('idle', '    for folder in cfg.idle_folders:', '    for folder in reversed(cfg.idle_folders):',
                              Idle, 'test_a_folder_entry_that_comes_first_takes_the_name'),
    'idle: unread is the oldest': ('idle', "UNREAD = float('-inf')", "UNREAD = float('inf')", Idle,
                                   'test_an_entry_that_cannot_be_read_never_pushes_another_out_of_the_newest'),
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
    'idle: the last check ranks again': ("idle", "    found = [(folder, top) for path, folder, top in taken if path == item.path]",
                                         "    found = [(f, guard.changed(os.lstat(item.path))) for f in cfg.idle_folders]",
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
