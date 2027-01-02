"""The `clones` rule (lib/cleaner/rules.py): loose git clones directly in a root that `cleaner.clones.roots` names,
of any GitHub repository. One goes when nothing in it is only on this machine (no change, no untracked or ignored
file that is no build output, no commit, tag or stash GitHub does not have) and either its branch is finished (a
pull request from it merged or was closed, or its remote branch is gone) and nothing changed in it for
finishedHours, or nothing changed in it for usedHours. A process in it, an agent thread working in it or a git
command writing to it keeps it. Real git in a temporary folder; "GitHub" is a bare repository plus pull request
rows the test writes. RedCheck breaks each refusal in a copy of the code and shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/clones.test.py
"""
import json, os, shutil, sqlite3, subprocess, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402


class Case(fx.Case):
    c = fx.load()

    def setUp(self):
        super().setUp()
        self.work = self.mkdir('work')
        # This rule's waits are the point of these tests: the real reader of the last use, not the fixture's "never".
        real = mock.patch.object(self.c.rules, 'last_used', self.real_last_used)
        real.start()
        self.addCleanup(real.stop)
        self.when(72)

    def when(self, hours):
        """Commits and reflog lines made from now on carry a time `hours` back."""
        stamp = f'@{int(self.now - hours * fx.HOUR)} +0000'
        os.environ['GIT_COMMITTER_DATE'] = os.environ['GIT_AUTHOR_DATE'] = stamp

    def clones_cfg(self, regenerable=None, **clones):
        root = {'root': self.work}
        if regenerable is not None:
            root['regenerable'] = regenerable
        return self.cfg(clones={'roots': [root], **clones})

    def planned(self, **over):
        return self.plan(self.clones_cfg(), **over)

    def loose(self, name='fix', push=True, hours=72):
        """A clone in the root on a branch of its own with one commit (pushed with its upstream set when `push`),
        nothing in it or in its git files changed for `hours`."""
        self.when(hours)
        clone = self.clone(name, into=self.work)
        self.git(clone, 'checkout', '-q', '-b', f'{name}-work')
        self.commit(clone)
        if push:
            self.push(clone)
        return self.idle(clone, hours)

    def idle(self, path, hours=72):
        self.age(path, hours / 24)
        return path

    def swap_after_the_last_check(self, path, swap):
        real = self.c.rules.recheck

        def recheck(cfg, facts, item):
            refusal = real(cfg, facts, item)
            if refusal is None and item.path == path:
                swap(path)
            return refusal
        return mock.patch.object(self.c.rules, 'recheck', recheck)


class Clones(Case):
    def test_an_idle_clone_with_nothing_only_here_goes_once(self):
        clone = self.loose()
        self.installed_packages(clone)
        package = os.path.join(clone, 'node_modules', 'js-tokens', 'index.js')
        os.link(package, package + '.copy')
        oid = self.head(clone)
        os.link(os.path.join(clone, '.git', 'objects', oid[:2], oid[2:]), self.path('saved-object'))
        self.idle(clone)
        cfg = self.clones_cfg()
        item = self.assertDeletes(self.plan(cfg), clone, 'clones')
        self.assertEqual(item.kind, 'clone')
        self.assertIn('on fix-work, unused for 72 h, nothing in it that is only here', item.why)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.lexists(clone))
        self.assertTrue(os.path.isdir(self.work))
        code, lines = self.run_cleaner(cfg)                     # runs again: nothing left to do
        self.assertEqual(code, 0, lines)
        self.assertEqual([line for line in lines if line.startswith('deleted ')], [])

    def test_without_roots_nothing_is_looked_at(self):
        clone = self.loose()
        self.assertNotCandidate(self.plan(self.cfg()), clone)

    def test_used_within_used_hours_is_kept(self):
        clone = self.loose(hours=20)
        self.assertKept(self.planned(), clone, 'used under 24 h ago')
        self.assertDeletes(self.plan(self.clones_cfg(usedHours=12)), clone)
        old = self.loose('old', hours=30)
        self.assertKept(self.plan(self.clones_cfg(usedHours=48)), old, 'used under 48 h ago')
        for bad in ({'usedHours': 5}, {'finishedHours': 0}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.clones_cfg(**bad)

    def test_a_finished_branch_goes_after_finished_hours(self):
        merged, closed, gone = (self.loose(name, hours=3) for name in ('merged', 'closed', 'gone'))
        self.pr(merged, 7)
        self.pr(closed, 8, state='closed')
        bare = self.origin()
        self.git(bare, 'update-ref', 'refs/heads/main', self.head(gone))      # its commit is on main now
        self.git(bare, 'branch', '-q', '-D', 'gone-work')
        plain = self.loose('plain', hours=3)                    # nothing finishes it: the long wait
        plan = self.planned()
        self.assertIn(f'#7 of {fx.REPO} merged', self.assertDeletes(plan, merged).why)
        self.assertIn(f'#8 of {fx.REPO} closed', self.assertDeletes(plan, closed).why)
        self.assertIn(f'its remote branch gone-work is gone from {fx.REPO}', self.assertDeletes(plan, gone).why)
        self.assertKept(plan, plain, 'used under 24 h ago')
        fresh = self.loose('fresh', hours=1.5)
        self.pr(fresh, 9)
        self.assertKept(self.planned(), fresh, 'used under 2 h ago', '.git')
        self.assertKept(self.plan(self.clones_cfg(finishedHours=4)), merged, 'used under 4 h ago')

    def test_a_pull_request_that_does_not_hold_this_head_does_not_finish_it(self):
        clone = self.loose('later', hours=3)
        self.pr(clone, 7)
        self.when(3)
        self.commit(clone, 'second.txt')
        self.push(clone)
        self.idle(clone, 3)
        fork = self.loose('fork', hours=3)
        self.pr(fork, 8, fork=True)
        plan = self.planned()
        self.assertKept(plan, clone, 'used under 24 h ago')
        self.assertKept(plan, fork, 'used under 24 h ago')

    def test_a_detached_head_goes_only_by_used_hours(self):
        self.when(30)
        clone = self.clone('detached', into=self.work)
        self.git(clone, 'checkout', '-q', '--detach')
        self.idle(clone, 3)
        self.assertKept(self.planned(), clone, 'used under 24 h ago')
        self.idle(clone, 30)
        self.assertIn('HEAD detached, unused for 30 h', self.assertDeletes(self.planned(), clone).why)

    def test_whatever_is_only_here_keeps_it(self):
        untracked, unpushed, reflog, stash, tag, ignored = (
            self.loose(name, push=name != 'unpushed')
            for name in ('untracked', 'unpushed', 'reflog', 'stash', 'tag', 'ignored'))
        self.file(os.path.join(untracked, 'new.txt'))
        self.commit(reflog, 'lost.txt')
        self.git(reflog, 'reset', '-q', '--hard', 'HEAD~1')
        self.file(os.path.join(stash, 'README.md'), 'changed\n')
        self.git(stash, 'stash', '-q')
        self.git(tag, 'tag', 'v1')
        self.file(os.path.join(ignored, 'local', 'notes.txt'))
        for path in (untracked, unpushed, reflog, stash, tag, ignored):
            self.idle(path)
        plan = self.planned()
        self.assertKept(plan, untracked, 'uncommitted or untracked', 'new.txt')
        self.assertKept(plan, unpushed, 'commits GitHub does not have')
        self.assertKept(plan, reflog, 'commits GitHub does not have')
        self.assertKept(plan, stash, 'stash entries')
        self.assertKept(plan, tag, 'tags GitHub does not have', 'v1')
        self.assertKept(plan, ignored, 'ignored files', 'local')

    def test_build_output_the_root_names_goes_with_it(self):
        clone = self.loose()
        self.file(os.path.join(clone, 'node_modules', 'x', 'index.js'))        # build output everywhere
        self.idle(clone)
        self.assertDeletes(self.planned(), clone)
        self.file(os.path.join(clone, '.vite-hooks', '_', '.gitignore'), '*')
        self.file(os.path.join(clone, '.vite-hooks', '_', 'pre-commit'))
        self.idle(clone)
        self.assertDeletes(self.planned(), clone)
        self.file(os.path.join(clone, 'local', 'index.js'))
        self.idle(clone)
        self.assertKept(self.planned(), clone, 'ignored files', 'local')
        self.assertDeletes(self.plan(self.clones_cfg(regenerable=['local'])), clone)
        with self.assertRaises(machine_file.MachineFileError):
            self.clones_cfg(regenerable=['local/x'])

        cfg = self.clones_cfg(regenerable=['local', 'build'])
        outputs = ('pkg/SqlCredentials.class', 'pkg/token.js', 'secrets.js/item')
        protected = (
            'pkg/.env',
            'pkg/.netrc',
            'pkg/server.pem',
            'pkg/id_rsa',
            'pkg/.env.local.js',
            'pkg/id_rsa.class',
            'pkg/api-token.json',
            'pkg/password',
        )
        for pattern in ('build/', 'build/*/*'):
            self.file(os.path.join(clone, '.git', 'info', 'exclude'), pattern + '\n')
            for name in outputs + protected:
                path = self.file(os.path.join(clone, 'build', name))
                with self.subTest(pattern=pattern, name=name):
                    entry = 'build/' if pattern == 'build/' else 'build/' + name
                    status = self.git(clone, 'status', '--porcelain', '--ignored=matching')
                    self.assertIn('!! ' + entry, status.splitlines())
                    self.idle(clone)
                    if name in outputs:
                        self.assertDeletes(self.plan(cfg), clone)
                    else:
                        self.assertKept(self.plan(cfg), clone, 'ignored files', 'build')
                os.unlink(path)
                os.rmdir(os.path.dirname(path))

    def test_build_reports_stashes_and_packages_can_sit_beside_credentials(self):
        clone = self.loose()
        cfg = self.clones_cfg(regenerable=['build'])
        examples = (
            ('reports/tests/suite/neverQuoteThePassword(Path).html', '.env'),
            ('tmp/compile/stash-dir/Service$Credentials.class.uniqueId15', 'server.pem'),
            ('tmp/expanded/lib/tokens/Item.class', '.netrc'),
        )
        for output, secret in examples:
            folder = os.path.dirname(output)
            for pattern in ('build/', f'build/{folder}/*'):
                self.file(os.path.join(clone, '.git', 'info', 'exclude'), pattern + '\n')
                path = self.file(os.path.join(clone, 'build', output))
                with self.subTest(output=output, pattern=pattern):
                    status = self.git(clone, 'status', '--porcelain', '--ignored=matching').splitlines()
                    self.assertIn('!! build/' + ('' if pattern == 'build/' else output), status)
                    self.idle(clone)
                    self.assertDeletes(self.plan(cfg), clone)
                companion = self.file(os.path.join(os.path.dirname(path), secret))
                with self.subTest(output=output, pattern=pattern, secret=secret):
                    self.idle(clone)
                    self.assertKept(self.plan(cfg), clone, 'ignored files', 'build')
                os.unlink(companion)
                os.unlink(path)

    def test_names_in_caches_and_of_links_in_build_output_do_not_count(self):
        """Packages ship such names and installers link them. A cache in build output is a cache, and so is
        everything in a cache. A real credential file beside them in build output still counts."""
        caches = ('.pytest_cache/pkg', 'build/.pytest_cache/pkg', '.pytest_cache/build/pkg')
        names = ('cacert.pem', '.env', 'passwords.json')
        cases = [(folder, name, link) for folder in caches for name, link in (*((n, False) for n in names), ('js-tokens', True))]
        cases += [('build/pkg', name, True) for name in (*names, 'js-tokens')]
        clone = self.loose()
        cfg = self.clones_cfg(regenerable=['build'])
        for folder, name, link in cases:
            path = os.path.join(self.mkdir(clone, *folder.split('/')), name)
            if link:
                os.symlink('elsewhere', path)
            else:
                self.file(path)
            for pattern in (folder.split('/')[0] + '/', folder + '/*'):
                with self.subTest(folder=folder, name=name, link=link, pattern=pattern):
                    self.file(os.path.join(clone, '.git', 'info', 'exclude'), pattern + '\n')
                    status = self.git(clone, 'status', '--porcelain', '--ignored=matching').splitlines()
                    self.assertIn('!! ' + (pattern if pattern.endswith('/') else f'{folder}/{name}'), status)
                    self.idle(clone)
                    self.assertDeletes(self.plan(cfg), clone)
                    if folder == 'build/pkg':
                        secret = self.file(os.path.join(clone, folder, 'server.pem'))
                        self.idle(clone)
                        self.assertKept(self.plan(cfg), clone, 'ignored files', 'build')
                        os.unlink(secret)
            os.unlink(path)

    def test_names_of_folders_above_a_cache_count_only_for_listed_output(self):
        """`packages/secret-provider/node_modules` holds packages, whatever the package beside it is called."""
        clone = self.loose()
        cfg = self.clones_cfg(regenerable=['build'])
        for name, goes in (
            ('packages/secret-provider/.pytest_cache/pkg/item', True),
            ('packages/secret-provider/.pytest_cache/build/item', True),
            ('packages/secret-provider/build/item', False),
            ('packages/secret-provider/build/.pytest_cache/item', False),
            ('packages/build/secret-provider', False),
        ):
            path = self.file(os.path.join(clone, name))
            for pattern in ('.pytest_cache/\nbuild/', os.path.dirname(name) + '/*'):
                with self.subTest(name=name, pattern=pattern):
                    self.file(os.path.join(clone, '.git', 'info', 'exclude'), pattern + '\n')
                    status = self.git(clone, 'status', '--porcelain', '--ignored=matching').splitlines()
                    self.assertEqual('!! ' + name in status, pattern.endswith('/*'), status)
                    self.idle(clone)
                    if goes:
                        self.assertDeletes(self.plan(cfg), clone)
                    else:
                        self.assertKept(self.plan(cfg), clone, 'ignored files', 'build')
            os.unlink(path)
            shutil.rmtree(os.path.join(clone, 'packages'))

        shared = self.file(self.path('shared', 'item'))
        os.symlink(os.path.dirname(shared), os.path.join(self.mkdir(clone, 'packages', 'secret-provider'), '.pytest_cache'))
        for pattern in ('.pytest_cache', 'packages/secret-provider/*'):
            with self.subTest('a linked cache', pattern=pattern):
                self.file(os.path.join(clone, '.git', 'info', 'exclude'), pattern + '\n')
                self.idle(clone)
                item = self.assertDeletes(self.plan(cfg), clone)
        self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
        self.assertFalse(os.path.exists(clone))
        self.assertTrue(os.path.isfile(shared))

    def test_ignored_cache_contents_are_checked_before_removal(self):
        cases = (
            ('build/', 'pkg/output.pyc', 'pkg/.netrc', False),
            ('.pytest_cache/', 'pkg/output.pyc', 'pkg/unreadable', True),
            ('build/pkg/*', 'pkg/output.pyc', 'pkg/.netrc', False),
            ('.pytest_cache/pkg/*', 'pkg/output.pyc', 'pkg/unreadable', True),
            ('build/*', 'one\ntwo/entry', 'one\rtwo/.netrc', False),
            ('build/*/*', 'one\ntwo/entry', 'one\rtwo/entry', True),
        )
        for index, (pattern, output, name, unreadable) in enumerate(cases):
            with self.subTest(pattern=pattern, name=name):
                self.work = self.mkdir('case', str(index))
                clone = self.loose(f'cache-{index}')
                cfg = self.clones_cfg(regenerable=['build'])
                self.file(os.path.join(clone, '.git', 'info', 'exclude'), pattern + '\n')
                folder = pattern.split('/')[0]
                generated = os.path.join(clone, folder, output)
                if folder != 'build':
                    self.file(generated, 'output')
                self.idle(clone)
                item = self.assertDeletes(self.plan(cfg), clone)
                if folder == 'build':
                    self.file(generated, 'output')
                path = self.file(os.path.join(clone, folder, name), 'fixture')
                if unreadable:
                    os.chmod(path, 0)
                self.idle(clone)
                with self.subTest(stage='plan'):
                    self.assertKept(self.plan(cfg), clone, 'ignored files', folder)
                with self.subTest(stage='recheck'):
                    self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
                    self.assertEqual(item.done, 'refused')
                self.assertEqual(self.c.engine.read_journal(cfg), [])
                os.chmod(path, 0o600)
                for saved, expected in ((path, b'fixture'), (generated, b'output')):
                    with open(saved, 'rb') as f:
                        self.assertEqual(f.read(), expected)
                status = self.c.facts.git(clone, 'status', '--porcelain', '-z', '--ignored=matching')
                entry = folder + '/' + name
                if pattern.endswith('/'):
                    entry = folder + '/'
                elif pattern == 'build/*':
                    entry = os.path.dirname(entry) + '/'
                self.assertIn('!! ' + entry, status.split('\0'))

    def test_command_reader_preserves_path_bytes(self):
        data = b'one\rtwo\r\nthree\nfour\xff\0'
        echo = 'import sys; data = sys.stdin.buffer.read(); sys.stdout.buffer.write(data); sys.stderr.buffer.write(data)'
        done = self.c.facts._run([sys.executable, '-I', '-c', echo], 'echo', stdin=os.fsdecode(data))
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, os.fsdecode(data))
        self.assertEqual(done.stderr, os.fsdecode(data))

    def test_what_is_no_clone_is_kept_and_named(self):
        clone = self.loose()
        tree = self.worktree(clone, 'tree', into=self.work)
        os.symlink(clone, os.path.join(self.work, 'link'))
        empty = self.mkdir('work', 'empty')
        plain = self.file(os.path.join(self.work, 'plain', 'notes.txt'))
        loose_file = self.file(os.path.join(self.work, 'file.txt'))
        for path in (clone, tree, empty, os.path.dirname(plain), loose_file):
            self.idle(path)
        cfg = self.clones_cfg()
        plan = self.plan(cfg)
        self.assertKept(plan, clone, 'worktrees hang off it', 'tree')
        self.assertKept(plan, tree, 'not a clone', 'a worktree')
        self.assertKept(plan, os.path.join(self.work, 'link'), 'not a clone', 'a symbolic link')
        self.assertKept(plan, empty, 'not a clone', 'without a .git folder')
        self.assertKept(plan, os.path.dirname(plain), 'not a clone', 'without a .git folder')
        self.assertKept(plan, loose_file, 'not a clone', 'no folder')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)                        # kept for what they are: no error
        for path in (clone, tree, empty, plain, loose_file, os.path.join(self.work, 'link')):
            self.assertTrue(os.path.lexists(path), path)

    def test_a_worktree_with_a_line_break_in_its_path_keeps_the_clone(self):
        """Its index, HEAD and reflog are in the clone. Git prints the path as it is, and the worktree is outside
        every root, so only git's list names it. An older Git cannot give that list: no answer keeps."""
        for index, mark in enumerate(('\r', '\u2028', '\n\n')):
            clone = self.loose(f'fix-{index}')
            cfg = self.clones_cfg()
            item = self.assertDeletes(self.plan(cfg), clone)
            self.worktree(clone, f'lin{mark}ked', f'linked-{index}', into=self.mkdir('elsewhere'))
            self.idle(clone)
            with self.subTest(mark=mark, stage='plan'):
                self.assertKept(self.plan(cfg), clone, 'worktrees hang off it', f'lin{mark}ked')
            with self.subTest(mark=mark, stage='recheck'):
                self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
                self.assertEqual(item.done, 'refused')
                self.assertEqual(self.c.engine.read_journal(cfg), [])
                self.assertTrue(os.path.isfile(os.path.join(clone, '.git', 'index')))

        clone = self.loose('plain')
        item = self.assertDeletes(self.plan(cfg), clone)
        real = self.c.facts._run

        def old_git(argv, *args, **options):
            if 'worktree' in argv and '-z' in argv:
                return subprocess.CompletedProcess(argv, 129, '', "error: unknown switch `z'\n")
            return real(argv, *args, **options)
        with mock.patch.object(self.c.facts, '_run', old_git):
            self.assertKept(self.plan(cfg), clone, 'could not read', 'worktree: exit 129')
            self.delete_all(cfg, self.facts(cfg), [item])
        self.assertEqual(item.done, 'refused')
        self.assertTrue(os.path.isdir(clone))

    def test_no_remote_or_no_github_remote_keeps_it(self):
        alone = self.mkdir('work', 'alone')
        self.git(alone, 'init', '-q', '-b', 'main')
        self.commit(alone)
        other = self.loose('other')
        self.git(other, 'remote', 'set-url', 'origin', 'https://git.example.invalid/secret-name/x.git')
        for path in (alone, other):
            self.idle(path)
        plan = self.planned()
        self.assertKept(plan, alone, 'no remote', 'no origin')
        kept = self.assertKept(plan, other, 'no remote', 'no GitHub repository')
        self.assertNotIn('secret-name', kept.detail)            # a URL may hold a login: never printed

    def test_a_clone_being_made_or_fetched_is_kept(self):
        """A clone or fetch in progress writes git's own files; one changed under finishedHours keeps the clone
        before git is asked anything (a half-made clone may not answer yet)."""
        clone = self.loose()
        git_dir = os.path.join(clone, '.git')
        for name in ('', 'HEAD', 'index', 'FETCH_HEAD', 'config', 'objects/pack', 'refs/remotes/origin'):
            with self.subTest(name=name):
                path = os.path.join(git_dir, name)
                if not os.path.lexists(path):
                    self.file(path, 'x\n')
                os.utime(path)
                self.assertKept(self.planned(), clone, 'used under 2 h ago', '.git')
                self.idle(clone)
        half = self.mkdir('work', 'half', '.git', 'objects', 'pack')           # `git clone` just began
        self.assertKept(self.planned(), os.path.dirname(os.path.dirname(os.path.dirname(half))), 'used under 2 h ago')

    def test_a_process_inside_keeps_it(self):
        clone = self.loose()
        self.busy.update(self.c.facts.ancestors(os.path.join(clone, 'sub')))
        self.assertKept(self.planned(), clone, 'in use')

    def test_an_agent_workspace_keeps_it(self):
        clone, other = self.loose(), self.loose('other')
        for spaces in ({clone}, {os.path.join(clone, 'apps')}):
            with self.subTest(spaces=spaces):
                plan = self.planned(workspaces=lambda spaces=spaces: set(spaces))
                self.assertKept(plan, clone, 'agent workspace', min(spaces))
                self.assertDeletes(plan, other)

        def unreadable():
            raise self.c.facts.Unreadable('state.sqlite: database is locked')
        self.assertKept(self.planned(workspaces=unreadable), clone, 'could not read', 'database is locked')

    def test_t3s_own_databases_name_the_workspaces(self):
        """The real reader: a live thread's worktree path keeps the clone; a deleted thread's does not."""
        clone = self.loose()
        db_path = self.path('home', '.t3', 'userdata', 'state.sqlite')
        os.makedirs(os.path.dirname(db_path))
        db = sqlite3.connect(db_path)
        db.execute('CREATE TABLE projection_threads (worktree_path TEXT, deleted_at TEXT, archived_at TEXT)')
        db.execute('INSERT INTO projection_threads VALUES (?, NULL, NULL)', (clone,))
        db.commit()
        self.assertKept(self.planned(), clone, 'agent workspace')
        db.execute("UPDATE projection_threads SET deleted_at = '2026-11-01'")
        db.commit()
        db.close()
        self.assertDeletes(self.planned(), clone)

    def t3_database(self, *statements, rows=()):
        """T3's state database in the fake home, made of `statements`, with `rows` as (statement, values)."""
        db_path = self.path('home', '.t3', 'userdata', 'state.sqlite')
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        db = sqlite3.connect(db_path)
        for statement in statements:
            db.execute(statement)
        for statement, values in rows:
            db.execute(statement, values)
        db.commit()
        db.close()
        return db_path

    def test_the_current_t3_thread_table_names_the_workspaces(self):
        """The current T3 keeps a thread's folder as worktreePath in orchestration_v2_projection_threads.payload_json:
        a live thread there keeps the clone, an archived or deleted one does not."""
        clone, other = self.loose(), self.loose('other')
        table = ('CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, archived_at TEXT, '
                 'deleted_at TEXT, payload_json TEXT NOT NULL)')
        add = 'INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?)'
        db_path = self.t3_database(table, rows=[
            (add, ('t1', None, None, json.dumps({'worktreePath': os.path.join(clone, 'apps'), 'title': 'x'}))),
            (add, ('t2', None, '2026-11-01', json.dumps({'worktreePath': other}))),
            (add, ('t3', '2026-11-01', None, json.dumps({'worktreePath': other}))),
            (add, ('t4', None, None, json.dumps({'worktreePath': None}))),
        ])
        plan = self.planned()
        self.assertKept(plan, clone, 'agent workspace', os.path.join(clone, 'apps'))
        self.assertDeletes(plan, other)
        db = sqlite3.connect(db_path)
        db.execute("UPDATE orchestration_v2_projection_threads SET deleted_at = '2026-11-02'")
        db.commit()
        db.close()
        self.assertDeletes(self.planned(), clone)

    def test_a_t3_database_without_thread_tables_or_unreadable_keeps_every_clone(self):
        """A database the pattern matches that has none of the thread tables T3 is known to keep (an empty file,
        another layout), or that cannot be read, cannot say which folder a live thread works in: every clone stays."""
        clone = self.loose()
        for case, make in (
                ('empty file', lambda: open(self.path('home', '.t3', 'userdata', 'state.sqlite'), 'w').close()),
                ('no thread table', lambda: self.t3_database('CREATE TABLE projection_projects (workspace_root TEXT)')),
                ('another layout', lambda: self.t3_database('CREATE TABLE orchestration_v2_projection_threads (id TEXT)')),
                ('not a database', lambda: self.file(self.path('home', '.t3', 'userdata', 'state.sqlite'), 'x' * 4096)),
                ('broken payload', lambda: self.t3_database(
                    'CREATE TABLE orchestration_v2_projection_threads (payload_json TEXT)',
                    rows=[('INSERT INTO orchestration_v2_projection_threads VALUES (?)', ('{not json',))]))):
            with self.subTest(case=case):
                os.makedirs(self.path('home', '.t3', 'userdata'), exist_ok=True)
                for name in os.listdir(self.path('home', '.t3', 'userdata')):
                    os.unlink(self.path('home', '.t3', 'userdata', name))
                make()
                self.assertKept(self.planned(), clone, 'could not read', 'state.sqlite')
        # The old table alone is still a thread table: an old T3 that names no clone lets it go.
        os.unlink(self.path('home', '.t3', 'userdata', 'state.sqlite'))
        self.t3_database('CREATE TABLE projection_threads (worktree_path TEXT, deleted_at TEXT, archived_at TEXT)')
        self.assertDeletes(self.planned(), clone)

    def test_a_workspace_stored_through_a_link_keeps_it(self):
        """T3 stored the folder through a symbolic link to the root: both sides are matched after links resolve."""
        clone = self.loose()
        link = self.path('work-link')
        os.symlink(self.work, link)
        stored = os.path.join(link, os.path.basename(clone), 'apps')
        self.assertKept(self.planned(workspaces=lambda: {stored}), clone, 'agent workspace')

    def test_a_clone_another_clone_borrows_objects_from_is_kept(self):
        """`git clone --reference` (objects/info/alternates) in another clone of a root borrows this clone's objects:
        this one stays while the borrower is there; the borrower itself may go."""
        source = self.loose('source')
        borrower = os.path.join(self.work, 'borrower')
        self.git(self.dir, 'clone', '-q', '--reference', source, f'https://github.com/{fx.REPO}.git', borrower)
        self.git(borrower, 'checkout', '-q', 'source-work')
        self.idle(borrower)
        plan = self.planned()
        self.assertKept(plan, source, 'objects borrowed', 'borrower')
        self.assertDeletes(plan, borrower)
        unreadable = os.path.join(borrower, '.git', 'objects', 'info', 'alternates')
        for entry in (unreadable, os.path.dirname(unreadable)):
            with self.subTest(entry=entry):
                mode = os.stat(entry).st_mode
                os.chmod(entry, 0)
                try:
                    if not os.access(entry, os.R_OK):
                        self.assertKept(self.planned(), source, 'could not read', 'alternates')
                finally:
                    os.chmod(entry, mode)
        self.git(borrower, 'repack', '-a', '-d', '-q')
        os.unlink(unreadable)
        self.idle(borrower)
        self.assertDeletes(self.planned(), source)

        backup = os.path.join(self.work, 'backup.git')
        self.git(self.work, 'clone', '-q', '--bare', '--shared', source, backup)
        self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
        self.age(source, 8)
        cfg = self.cfg(workFolders=[dict(root=self.work, approved=['source'], keep=['backup.git'])])
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
        self.assertKept(self.planned(), source, 'objects borrowed', 'backup.git')

    def test_a_borrower_added_after_planning_keeps_the_common_clone(self):
        for case in ('quoted', 'separate', 'bare', 'chain', 'linked'):
            with self.subTest(case=case):
                self.work = self.mkdir(case)
                source = self.loose(case, hours=192)
                cfg = self.clones_cfg()
                if case == 'bare':
                    self.trees = self.work
                    self.pr(source)
                    cfg = self.repo_cfg()
                elif case == 'separate':
                    cfg = self.cfg(workFolders=[{'root': self.work, 'approved': [case], 'keep': ['backup']}])
                item = self.assertDeletes(self.plan(cfg), source)
                backup = os.path.join(self.work, 'backup')
                if case == 'linked':
                    external = self.path('external')
                    self.git(self.work, 'clone', '-q', '--shared', source, external)
                    self.worktree(external, 'backup', into=self.work)
                else:
                    options = {'bare': ['--bare'], 'separate': ['--separate-git-dir', self.path('metadata')]}
                    self.git(self.work, 'clone', '-q', '--shared', *options.get(case, []), source, backup)
                alt = os.path.join(backup, '.git', 'objects', 'info', 'alternates')
                objects = os.path.join(source, '.git', 'objects')
                if case == 'quoted':
                    self.file(alt, f'"{objects}"\n')
                if case == 'chain':
                    middle = self.mkdir('outside', 'store ')
                    self.file(os.path.join(middle, 'info', 'alternates'), os.path.relpath(objects, middle) + '\n')
                    self.file(alt, middle + '\n')
                self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
                plan = self.plan(cfg)
                self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
                self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
                self.assertEqual(item.done, 'refused')
                self.assertEqual(item.refusal.code, 'objects borrowed')
                self.assertKept(plan, source, 'objects borrowed', 'backup')

    def test_checkout_paths_needed_after_planning(self):
        for case in ('clones', 'worktrees', 'workFolders', 'gitfile', 'commondir', 'alternate', 'link', 'link-parent'):
            with self.subTest(case=case):
                self.work = self.mkdir(case)
                source = self.loose(case, hours=192)
                self.file(os.path.join(source, '.git', 'info', 'exclude'), 'build/\n')
                build = self.mkdir(source, 'build')
                external = self.clone('external-' + case, into=self.dir)
                common = os.path.join(external, '.git')
                backup = os.path.join(self.work, 'backup')
                cfg = self.clones_cfg(regenerable=['build'])
                if case == 'worktrees':
                    self.trees = self.work
                    self.pr(source)
                    cfg = self.repo_cfg(regenerable=['build'])
                elif case == 'workFolders':
                    root = {'root': self.work, 'approved': [case], 'keep': ['backup'], 'regenerable': ['build']}
                    cfg = self.cfg(workFolders=[root])

                # Ordinary relative paths to an unrelated store must leave the clone eligible.
                if case == 'alternate':
                    self.git(self.work, 'clone', '-q', '--shared', external, backup)
                    objects = os.path.join(backup, '.git', 'objects')
                    pointer = os.path.join(objects, 'info', 'alternates')
                    target = os.path.join(common, 'objects')
                    self.file(pointer, os.path.relpath(target, objects) + '\n')
                elif case in ('link', 'link-parent'):
                    os.symlink(external, backup)
                else:
                    self.worktree(external, 'backup', into=self.work)
                    admin = os.path.join(common, 'worktrees', 'backup')
                    pointer, target = os.path.join(backup, '.git'), admin
                    if case == 'commondir':
                        pointer, target = os.path.join(admin, 'commondir'), common
                    elif case != 'gitfile':
                        moved = shutil.copytree(admin, os.path.join(build, 'metadata'))
                        self.file(os.path.join(moved, 'commondir'), common + '\n')
                self.age(source, 8)
                item = self.assertDeletes(self.plan(cfg), source)
                head = self.head(backup)
                index = self.git(backup, 'ls-files', '--stage')
                self.assertTrue(index)
                if case in ('link', 'link-parent'):
                    link = os.path.join(build, 'link')
                    if case == 'link':
                        os.symlink(external, link)
                    else:
                        link = os.path.join(source, os.path.relpath(external, source))
                    os.unlink(backup)
                    os.symlink(link, backup)
                elif case in ('gitfile', 'commondir', 'alternate'):
                    via = os.path.join(source, os.path.relpath(target, source))
                    self.file(pointer, ('gitdir: ' if case == 'gitfile' else '') + via + '\n')
                else:
                    self.file(pointer, 'gitdir: ' + moved + '\n')
                self.age(source, 8)
                self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
                plan = self.plan(cfg)
                self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
                self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
                self.assertEqual(self.head(backup), head)
                self.assertEqual(self.git(backup, 'ls-files', '--stage'), index)
                self.assertEqual(self.c.engine.read_journal(cfg), [])
                self.assertEqual(item.done, 'refused')
                self.assertEqual(item.refusal.code, 'objects borrowed')
                self.assertKept(plan, source, 'objects borrowed', 'backup')

    def test_other_roots_are_checked_only_for_removing_the_whole_clone(self):
        source = self.loose(hours=192)
        cfg = self.repo_cfg(clones={'roots': [{'root': self.work}]})
        item = self.assertDeletes(self.plan(cfg), source)
        backup = self.path('outside')
        self.git(self.work, 'clone', '-q', '--shared', source, backup)
        os.symlink(backup, os.path.join(self.trees, 'sibling'))
        self.assertKept(self.plan(cfg), source, 'objects borrowed')
        self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
        self.assertEqual(item.refusal.code, 'objects borrowed')
        tree = self.finished(clone=source)
        self.age(source, 8)
        self.age(tree, 8)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(tree))
        self.assertEqual(self.git(backup, 'cat-file', '-t', 'HEAD'), 'commit')
        self.age(source, 8)  # git worktree remove just updated the common clone
        self.assertKept(self.plan(cfg), source, 'objects borrowed')

    def test_absent_root_is_optional_but_broken_or_unreadable_metadata_keeps_the_clone(self):
        source = self.loose()
        root = self.path('optional')
        cfg = self.cfg(clones={'roots': [{'root': self.work}, {'root': root}]})
        self.assertDeletes(self.plan(cfg), source)
        os.symlink(self.path('missing'), root)
        self.assertKept(self.plan(cfg), source, 'could not read', 'alternates')
        os.unlink(root)
        self.mkdir('optional', 'kept')
        if os.geteuid() != 0:
            os.chmod(root, 0)
            try:
                self.assertKept(self.plan(cfg), source, 'could not read', 'alternates')
            finally:
                os.chmod(root, 0o700)
        dot = self.file(os.path.join(root, 'kept', '.git'), 'gitdir:\n')
        self.assertKept(self.plan(cfg), source, 'could not read', 'alternates')
        os.unlink(dot)
        self.assertDeletes(self.plan(cfg), source)

    def test_an_absent_path_keeps_only_the_clone_that_would_contain_it(self):
        """Nobody can lose what is not there. Everything else the same checkout needs still counts, and so does
        everything that comes after it in the inventory."""
        source, other = self.loose('source'), self.loose('other')
        cfg = self.clones_cfg()
        item = self.assertDeletes(self.plan(cfg), source)
        gone = self.path('gone', 'store')
        user = os.path.join(self.work, 'a-user')    # before every other entry of the root
        objects = os.path.join(source, '.git', 'objects')
        inside = os.path.join(source, '.git', 'worktrees', 'a-user')
        through = os.path.join(source, '..', '..', 'gone', 'store')

        def orphan(target):
            self.file(os.path.join(user, '.git'), f'gitdir: {target}\n')

        def no_common(target):
            self.file(os.path.join(user, '.git', 'commondir'), target + '\n')

        def lenders(*targets):
            self.git(self.work, 'init', '-q', user)
            self.file(os.path.join(user, '.git', 'objects', 'info', 'alternates'), '\n'.join(targets) + '\n')

        cases = (
            # what the user is, how to make it, the path that is not there, whether the source is needed
            ('orphan', lambda: orphan(gone), gone, False),
            ('common folder', lambda: no_common(gone), gone, False),
            ('no objects', lambda: self.mkdir(user, '.git'), os.path.join(user, '.git', 'objects'), False),
            ('lender', lambda: lenders(gone), gone, False),
            ('link', lambda: os.symlink(gone, user), gone, False),
            ('orphan of the source', lambda: orphan(inside), inside, True),
            ('orphan through the source', lambda: orphan(through), gone, True),
            ('absent lender first', lambda: lenders(gone, objects), gone, True),
            ('absent lender last', lambda: lenders(objects, gone), gone, True),
        )
        for name, make, absent, needed in cases:
            with self.subTest(name):
                make()
                plan = self.plan(cfg)
                if needed:
                    self.assertKept(plan, source, 'objects borrowed', 'a-user')
                    self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
                    self.assertEqual(item.refusal.code, 'objects borrowed')
                else:
                    self.assertDeletes(plan, source)
                self.assertDeletes(plan, other)
                lines = self.run_cleaner(cfg, really=False)[1]
                self.assertTrue([line for line in lines if f'not there: {absent}, which {user} needs' in line], lines)
            os.unlink(user) if os.path.islink(user) else shutil.rmtree(user)

        # In a second root: always read after the user, whatever order the folder lists its names in.
        backup = os.path.join(self.mkdir('second'), 'backup')
        self.git(self.work, 'clone', '-q', '--shared', source, backup)
        both = self.cfg(clones={'roots': [{'root': self.work}, {'root': os.path.dirname(backup)}]})
        os.symlink(gone, user)
        with self.subTest('another user after a dangling link'):
            self.assertKept(self.plan(both), source, 'objects borrowed', 'backup')
        os.unlink(user)
        orphan(gone)
        with self.subTest('another user after an orphan'):
            self.assertKept(self.plan(both), source, 'objects borrowed', 'backup')
        with self.subTest('the last check'):
            item = self.assertDeletes(self.plan(cfg), source)
            self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
            self.assertFalse(os.path.exists(source))
            self.assertTrue(os.path.isdir(user))

    def test_any_other_error_on_a_needed_path_keeps_every_clone(self):
        source = self.loose()
        with mock.patch.object(os, 'stat', side_effect=FileNotFoundError), self.assertRaisesRegex(self.c.facts.Unreadable, 'changed while'):
            self.c.rules._dependency_path(source, set())
        user = os.path.join(self.work, 'a-user')
        shut = self.mkdir('shut')
        self.file(os.path.join(shut, 'file'))
        os.symlink('missing', os.path.join(shut, 'link'))
        for name in ('file/store', 'link/store', 'link'):
            with self.subTest(name):
                self.file(os.path.join(user, '.git'), f'gitdir: {shut}/{name}\n')
                self.assertKept(self.planned(), source, 'could not read', 'alternates')
        if os.geteuid() != 0:
            self.file(os.path.join(user, '.git'), f'gitdir: {shut}/store\n')
            os.chmod(shut, 0)
            try:
                self.assertKept(self.planned(), source, 'could not read', 'alternates')
            finally:
                os.chmod(shut, 0o700)

    def test_deleted_merged_branch_needs_live_commit_proof_again_before_delete(self):
        clone = self.loose()
        oid = self.head(clone)
        self.pr(clone, 7)
        self.git(self.origin(), 'branch', '-D', 'fix-work')
        self.assertEqual(self.git(clone, 'rev-parse', 'origin/fix-work'), oid)
        self.assertKept(self.planned(), clone, 'commits GitHub does not have', oid[:10])
        self.merged.clear()  # the old head is no longer in the list
        for response in ({'fail': True}, {'raw': ''}, {'raw': json.dumps({'sha': '0' * 40})}):
            with self.subTest(response=response):
                self.github_commits(**response)
                self.assertKept(self.planned(), clone, 'could not read')
        self.github_commits(oid)
        cfg = self.clones_cfg()
        item = self.assertDeletes(self.plan(cfg), clone)
        self.assertEqual(self.calls(self.commit_state)[-1],
                         ['api', '--hostname', 'github.com', f'repos/{fx.REPO}/git/commits/{oid}'])
        self.github_commits(fail=True)
        self.delete_all(cfg, self.facts(cfg), [item])
        self.assertTrue(os.path.isdir(clone))
        self.github_commits(oid)
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertFalse(os.path.exists(clone))
        self.assertEqual(self.run_cleaner(cfg)[0], 0)

    def test_one_confirmed_tip_does_not_cover_a_local_reflog_commit(self):
        clone = self.loose()
        lost = self.commit(clone, 'private.txt')
        self.git(clone, 'reset', '--hard', 'HEAD~1')
        self.when(48)
        oid = self.commit(clone, 'published.txt')
        self.idle(clone)
        self.github_commits(oid)
        self.assertKept(self.planned(), clone, 'commits GitHub does not have', lost[:10])
        self.assertEqual([call[-1].split('/')[-1] for call in self.calls(self.commit_state)], [oid, lost])

    def test_github_down_keeps_even_an_old_clone(self):
        clone = self.loose()
        self.pr(clone, 7)

        def down(repo):
            raise self.c.facts.Unreadable('GitHub (gh pr list: could not connect)')
        self.assertKept(self.planned(prs=down), clone, 'could not read', 'GitHub')

    def test_a_change_after_the_last_check_stops_the_delete_half_way_and_git_stays(self):
        """Working files go first and .git last: a delete stopped half way leaves the history, and every later
        plan names the clone "half deleted" (exit 1) until somebody looks at it."""
        clone = self.loose()
        cfg = self.clones_cfg()
        late = os.path.join(clone, 'zz-written-after-the-check.txt')
        with self.swap_after_the_last_check(clone, lambda path: self.file(late)):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        failed = [line for line in lines if line.startswith('FAILED ')]
        self.assertEqual(len(failed), 1, lines)
        self.assertIn('half deleted', failed[0])
        self.assertTrue(os.path.isfile(late))
        self.assertFalse(os.path.exists(os.path.join(clone, 'README.md')))
        self.assertTrue(os.path.isdir(os.path.join(clone, '.git')))
        self.assertEqual(self.git(clone, 'rev-parse', 'fix-work'), self.head(clone))
        code, lines = self.run_cleaner(cfg, really=False)
        self.assertEqual(code, 1, lines)
        self.assertTrue([line for line in lines if clone in line and 'half deleted' in line], lines)
        self.assertEqual(self.run_cleaner(cfg)[0], 1)           # runs again: still kept, still named
        self.assertTrue(os.path.isdir(os.path.join(clone, '.git')))

    def test_filtered_overwrite_after_the_last_check_stays_with_its_journal(self):
        for name in ('clones', 'hardlink', 'worktrees', 'work-folders'):
            with self.subTest(name=name):
                self.work = self.mkdir(name)
                clone = self.loose(name, hours=192)
                self.git(clone, 'config', 'filter.scrub.clean', "sed 's/^local:.*/local: default/'")
                self.file(os.path.join(clone, '.gitattributes'), '*.txt filter=scrub\n')
                self.commit(clone, 'report.txt', 'local: default\n')
                self.push(clone)
                report = os.path.join(clone, 'report.txt')
                cfg = self.clones_cfg()
                if name == 'worktrees':
                    self.trees = self.work
                    self.pr(clone)
                    cfg = self.repo_cfg()
                if name == 'hardlink':
                    os.link(report, self.path('other-name'))
                if name == 'work-folders':
                    cfg = self.cfg(workFolders=[{'root': self.work, 'approved': [name]}])
                self.age(clone, 8)
                item = self.assertDeletes(self.plan(cfg), clone, 'clones' if name == 'hardlink' else name)

                def overwrite(path):
                    self.file(os.path.join(path, 'report.txt'), 'local: changed\n')
                    self.assertEqual(self.git(path, '--no-optional-locks', 'status', '--porcelain'), '')

                with self.swap_after_the_last_check(clone, overwrite):
                    failed, lines = self.delete_all(cfg, self.facts(cfg), [item])
                self.assertEqual(failed, 1, lines)
                self.assertIn('report.txt: changed after the last check', '\n'.join(lines))
                with open(report, 'rb') as f:
                    self.assertEqual(f.read(), b'local: changed\n')
                self.assertTrue(os.path.isdir(os.path.join(clone, '.git')))
                self.assertEqual([e['path'] for e in self.c.engine.read_journal(cfg)], [clone])

    def test_a_root_that_clashes_with_another_rule_or_holds_the_home_is_refused(self):
        for roots in ([{'root': self.trees}], [{'root': self.home}], [{'root': self.work}, {'root': self.work}]):
            with self.subTest(roots=roots), self.assertRaises(machine_file.MachineFileError):
                self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO}]}, clones={'roots': roots})


class WorkFolders(Case):
    def inventory(self, *keep):
        cfg, lines = self.cfg(), []
        module = self.c.work_folders
        code = module.listing(cfg, self.facts(cfg), self.c.config.WorkRoot(self.work, keep), lines.append)
        self.assertFalse(os.path.exists(cfg.log_file))
        self.assertFalse(os.path.exists(cfg.lock_file))
        rows = [dict(zip(lines[0].split('\t'), line.split('\t'), strict=True)) for line in lines[1:]]
        return code, {row['path']: row for row in rows}

    def test_inventory_measures_files_and_retains_unknown_data_and_links(self):
        data = self.mkdir('work', 'measure')
        result = os.path.join(data, 'result.tsv')
        self.file(result, 'one row')
        self.age(data, 10)
        os.utime(data, None)
        outside = self.mkdir('outside')
        self.file(os.path.join(outside, 'archive'))
        link = self.mkdir('work', 'link')
        os.symlink(outside, os.path.join(link, 'out'))
        empty = self.age(self.mkdir('work', 'empty'), 9)
        self.file(self.path('work', 'loose'))
        code, rows = self.inventory()
        self.assertEqual((code, set(rows)), (0, {data, link, empty}))
        self.assertEqual(rows[data]['newest_file_utc'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(os.stat(result).st_mtime)))
        self.assertEqual(rows[data]['class'], 'unclear')
        self.assertEqual((rows[link]['files'], rows[link]['class']), ('1', 'keep'))
        self.assertEqual(rows[empty]['class'], 'may go')
        self.assertEqual(self.inventory('emp*')[1][empty]['class'], 'keep')
        self.assertTrue(os.path.isfile(result))

    @unittest.skipIf(os.geteuid() == 0, 'root reads every folder')
    def test_inventory_checks_git_and_keeps_unreadable_siblings(self):
        clean = self.age(self.clone('clean', into=self.work), 8)
        stash = self.clone('stash', into=self.work)
        self.file(os.path.join(stash, 'README.md'), 'local')
        self.git(stash, 'stash')
        self.age(stash, 8)
        unreadable = self.mkdir('work', 'private')
        os.chmod(unreadable, 0)
        try:
            code, rows = self.inventory()
        finally:
            os.chmod(unreadable, 0o700)
        self.assertEqual((code, rows[unreadable]['class']), (1, 'keep'))
        # An unreadable sibling could borrow this clone's objects. Check both again once it is readable.
        self.assertIn('alternates', rows[clean]['reason'])
        code, rows = self.inventory()
        self.assertEqual(code, 0)
        self.assertIn('stash', rows[stash]['reason'])
        self.assertEqual(rows[clean]['class'], 'may go', rows[clean])
        self.assertEqual(rows[clean]['project'], fx.REPO)

    def work_cfg(self, *approved, **options):
        return self.cfg(workFolders=[dict(root=self.work, approved=list(approved), **options)])

    def test_only_reviewed_rows_go_and_a_second_run_does_nothing(self):
        for name in ('empty', 'cache', 'hold', 'backup', 'unknown', 'recent', 'other'):
            folder = self.mkdir('work', name)
            if name == 'cache':
                self.file(os.path.join(folder, 'build', 'output'))
            if name == 'unknown':
                self.file(os.path.join(folder, 'report.csv'))
            self.age(folder, 1 if name == 'recent' else 8)
        self.assertFalse(self.plan(self.cfg()).items)
        self.assertFalse(self.plan(self.work_cfg()).items)
        cfg = self.work_cfg('empty', 'cache', 'hold', 'backup', 'unknown', 'recent',
                            keep=['ho*'], move=['backup'], regenerable=['build'])
        lines = []
        self.assertEqual(self.c.work_folders.listing(cfg, self.facts(cfg), self.c.config.WorkRoot(self.work), lines.append), 0)
        self.assertTrue(any('/backup\t' in line and '\tmove\t' in line for line in lines))
        self.assertTrue(any('/hold\t' in line and '\tkeep\t' in line for line in lines))
        for _ in range(2):
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(code, 0, lines)
            self.assertEqual(set(os.listdir(self.work)), {'hold', 'backup', 'unknown', 'recent', 'other'})
        with open(cfg.log_file) as log:
            deleted = [line for line in log if ' deleted /' in line]
        self.assertEqual(len(deleted), 2)
        self.assertTrue(all('work-folders' in line for line in deleted))

    def test_last_check_keeps_new_users_and_a_change_during_read(self):
        cfg = self.work_cfg('job')
        path = self.age(self.mkdir('work', 'job'), 8)
        self.assertFalse(self.plan(cfg, workspaces=lambda: [os.path.join(path, 'src')]).items)
        self.unit_names.add(path)
        self.assertFalse(self.plan(cfg).items)
        self.unit_names.clear()
        item, = self.plan(cfg).items
        self.busy.add(path)
        self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
        self.assertEqual(item.done, 'refused')
        self.busy.clear()
        original = self.c.guard.examine

        def changed(*args, **kwargs):
            self.file(os.path.join(path, 'new'))
            return original(*args, **kwargs)

        with mock.patch.object(self.c.guard, 'examine', changed):
            code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertTrue(any('in use' in line for line in lines), lines)
        self.assertTrue(os.path.isfile(os.path.join(path, 'new')))

    def test_a_configured_root_that_is_not_there_keeps_an_approved_clone(self):
        """Checkouts in it may borrow from the clone, and nobody can ask them while the drive is away."""
        source = self.age(self.loose('source', hours=192), 8)
        second, away = self.path('second'), self.path('away')
        work = [dict(root=self.work, approved=['source'])]
        for kind, cfg in (
            ('workFolders', self.cfg(workFolders=[*work, dict(root=second)])),
            ('clones', self.cfg(workFolders=work, clones={'roots': [{'root': second}]})),
            ('worktrees', self.cfg(workFolders=work, worktrees={'repos': [{'root': second, 'github': fx.REPO}]})),
        ):
            with self.subTest(kind):
                self.mkdir('second')
                item = self.assertDeletes(self.plan(cfg), source)
                borrower = os.path.join(second, 'borrower')
                self.git(second, 'clone', '-q', '--shared', source, borrower)
                self.assertKept(self.plan(cfg), source, 'objects borrowed', 'borrower')
                os.rename(second, away)
                self.assertKept(self.plan(cfg), source, 'could not read', second)
                self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
                self.assertEqual(item.refusal.code, 'could not read')
                os.rename(away, second)
                self.assertKept(self.plan(cfg), source, 'objects borrowed', 'borrower')
                self.assertEqual(self.git(borrower, 'cat-file', '-t', 'HEAD'), 'commit')
                shutil.rmtree(second)

    def test_interrupted_delete_is_journaled_and_never_resumed(self):
        cfg = self.work_cfg('clone')
        path = self.age(self.clone('clone', into=self.work), 8)
        with mock.patch.object(self.c.rules, '_clear', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_cleaner(cfg)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertTrue(any('half deleted' in line for line in lines))
        self.assertTrue(os.path.isdir(path))

    def test_git_and_link_checks_are_repeated_after_approval(self):
        cfg = self.work_cfg('clean', 'local', 'linked', 'ignored', 'external', 'history', regenerable=['out'])
        clean, local, linked, ignored, external, history = [self.clone(n, into=self.work) for n in
                                                          ('clean', 'local', 'linked', 'ignored', 'external', 'history')]
        self.file(os.path.join(clean, 'out', 'generated'))
        self.commit(local)
        self.worktree(linked, 'another')
        self.file(os.path.join(ignored, 'node_modules', 'only\rhere'))
        os.symlink(self.home, os.path.join(external, 'out'))
        self.commit(history)
        self.git(history, 'reset', '--hard', 'HEAD~')
        for path in (clean, local, linked, ignored, external, history):
            self.age(path, 8)
        plan = self.plan(cfg)
        self.assertKept(plan, ignored, 'local files', 'node_modules/only\rhere')
        items = plan.items
        self.assertEqual([item.path for item in items], [clean])
        self.file(os.path.join(clean, '.git', 'local-notes'))
        self.age(clean, 8)
        self.assertKept(self.plan(cfg), clean, 'local git data')
        self.assertEqual(self.delete_all(cfg, self.facts(cfg), items)[0], 0)
        self.assertEqual(items[0].done, 'refused')
        self.assertEqual(len(os.listdir(self.work)), 6)
        self.git(history, 'reflog', 'expire', '--expire=now', '--all')
        self.age(history, 8)
        self.assertKept(self.plan(cfg), history, 'unreferenced commit')

        os.unlink(os.path.join(clean, '.git', 'local-notes'))
        self.git(clean, 'config', 'filter.unset.clean', "sed 's/^local:.*/local: default/'")
        self.file(os.path.join(clean, '.gitattributes'), '*.txt filter=unset\n')
        self.commit(clean, 'report.txt', 'local: default\n')
        self.push(clean)
        self.age(clean, 8)
        item = self.assertDeletes(self.plan(cfg), clean)
        report = self.file(os.path.join(clean, 'report.txt'), 'local: changed\n')
        self.assertEqual(self.git(clean, '--no-optional-locks', 'status', '--porcelain'), '')
        self.age(clean, 8)
        self.assertEqual(self.delete_all(cfg, self.facts(cfg), [item])[0], 0)
        self.assertTrue(os.path.isfile(report))
        self.assertEqual(item.refusal.code, 'working bytes differ from git')
        self.assertIn('report.txt', item.refusal.detail)
        self.assertKept(self.plan(cfg), clean, 'working bytes differ from git', 'report.txt')

    def test_approval_and_output_names_are_literal_and_roots_are_exclusive(self):
        for key in ('regenerable', 'approved', 'move'):
            with self.assertRaises(machine_file.MachineFileError):
                self.cfg(workFolders=[{'root': self.work, key: ['*']}])
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(workFolders=[{'root': self.work}], clones={'roots': [{'root': self.work}]})


MUTATIONS = {
    'clones: the rule runs': ('rules', 'CLONES: plan_clones, ', '', Clones, 'test_an_idle_clone_with_nothing_only_here_goes_once'),
    'clones: usedHours': ('rules', 'hours = cfg.clone_finished_hours if finished else cfg.clone_used_hours',
                          'hours = cfg.clone_finished_hours', Clones, 'test_used_within_used_hours_is_kept'),
    'clones: a merged or closed pull request finishes it': ('rules', 'if oid == head or (oid in here', 'if False and (oid in here',
                                                            Clones, 'test_a_finished_branch_goes_after_finished_hours'),
    'clones: a remote branch gone finishes it': ('rules', "if merge not in remote_refs(path, 'origin', '--heads'):", 'if False:',
                                                 Clones, 'test_a_finished_branch_goes_after_finished_hours'),
    'clones: only a pull request that holds HEAD': ('rules', "git_code(path, 'merge-base', '--is-ancestor', head, oid) == 0",
                                                    'True', Clones, 'test_a_pull_request_that_does_not_hold_this_head_does_not_finish_it'),
    'clones: git files being written': ('rules', 'if age < cfg.clone_finished_hours * 3600:', 'if False:',
                                        Clones, 'test_a_clone_being_made_or_fetched_is_kept'),
    'clones: agent workspace': ('rules', "if named:\n            return Refusal('agent workspace'",
                                "if False:\n            return Refusal('agent workspace'", Clones, 'test_an_agent_workspace_keeps_it'),
    'clones: workspaces unreadable': ('rules', "return Refusal('could not read', f'the workspaces of the T3 threads ({ex})')",
                                      'return None', Clones, 'test_an_agent_workspace_keeps_it'),
    'clones: T3 databases by default': ('config', '(*WORKSPACE_GLOBS, *clones', '((), *clones', Clones,
                                        'test_t3s_own_databases_name_the_workspaces'),
    'clones: the current T3 thread table': ('facts', "WORKSPACE_PAYLOADS = (('orchestration_v2_projection_threads', 'payload_json', 'worktreePath'),)",
                                            'WORKSPACE_PAYLOADS = ()', Clones, 'test_the_current_t3_thread_table_names_the_workspaces'),
    'clones: no thread table is unreadable': ('facts', 'if not found.intersection(THREAD_TABLES):', 'if False:', Clones,
                                              'test_a_t3_database_without_thread_tables_or_unreadable_keeps_every_clone'),
    'clones: a thread row that is no JSON': ('facts', "raise Unreadable(f'{table}.{column}: a row is no JSON') from None", 'value = None',
                                             Clones, 'test_a_t3_database_without_thread_tables_or_unreadable_keeps_every_clone'),
    'clones: stored workspaces with links resolved': ('rules', "forms.update({os.path.realpath(space): space for space in spaces "
                                                      "if os.path.realpath(space) not in forms})", 'pass', Clones,
                                                      'test_a_workspace_stored_through_a_link_keeps_it'),
    'clones: objects another clone borrows': ('rules', "if users:\n        return Refusal('objects borrowed'",
                                              "if False:\n        return Refusal('objects borrowed'", Clones,
                                              'test_a_clone_another_clone_borrows_objects_from_is_kept'),
    'clones: alternates unreadable': ('rules', "return Refusal('could not read', f'the alternates of the clones ({ex})')",
                                      'borrowed = {}', Clones, 'test_a_clone_another_clone_borrows_objects_from_is_kept'),
    'clones: only an absent path is no error': ('rules', "    except FileNotFoundError:\n        absent = True", "    except OSError:\n        return None",
                                                Clones, 'test_any_other_error_on_a_needed_path_keeps_every_clone'),
    'clones: an absent path is still needed': ('rules', "            gone, here = True, child\n            continue", "            return None",
                                               Clones, 'test_an_absent_path_keeps_only_the_clone_that_would_contain_it'),
    'clones: the plan names an absent path': ('rules', 'out.notes += absent_notes(cfg)', 'pass',
                                              Clones, 'test_an_absent_path_keeps_only_the_clone_that_would_contain_it'),
    'clones: a user after a dangling link': ('rules', "            if path is None:\n                continue", "            if path is None:\n                break",
                                             Clones, 'test_an_absent_path_keeps_only_the_clone_that_would_contain_it'),
    'clones: a path that changed while it was read': ('rules', 'if absent and not gone:', 'if False:',
                                                      Clones, 'test_any_other_error_on_a_needed_path_keeps_every_clone'),
    'work-folders: a root that is not there': ('rules', '        elif strict:', '        elif False:',
                                               WorkFolders, 'test_a_configured_root_that_is_not_there_keeps_an_approved_clone'),
    'clones: names above a linked cache': ('rules', 'above = parts if os.path.islink(full) else folders', 'above = folders',
                                           Clones, 'test_names_of_folders_above_a_cache_count_only_for_listed_output'),
    'clones: names above listed output': ('rules', 'None) in REGENERABLE', 'None) is not None',
                                          Clones, 'test_names_of_folders_above_a_cache_count_only_for_listed_output'),
    'clones: a GitHub origin': ('rules', "if found is None:\n            return Refusal('no remote'",
                                "if found is None:\n            found = re.match('(.*)', url)\n        if False:\n            return Refusal('no remote'",
                                Clones, 'test_no_remote_or_no_github_remote_keeps_it'),
    'clones: only clones': ('rules', "if kind != 'clone':\n        what", "if kind is None:\n        what", Clones,
                            'test_what_is_no_clone_is_kept_and_named'),
    'clones: worktrees hang off it': ('rules', "if others:\n            return Refusal('worktrees hang off it', f'{len("
                                      "others)}: {some([os.path.basename(o) for o in others])}'), '', None",
                                      "if False:\n            return Refusal('worktrees hang off it', f'{len("
                                      "others)}: {some([os.path.basename(o) for o in others])}'), '', None", Clones,
                                      'test_what_is_no_clone_is_kept_and_named'),
    'clones: commits GitHub does not have': ('rules', "alone = unconfirmed(path, has, github)", "alone = ''",
                                             Clones, 'test_whatever_is_only_here_keeps_it'),
    'clones: the guard has the last word': ('rules', "look = guard.examine(cfg, facts, path, 'clone', ignored_dirs=ignored_dirs)\n    if look.refusal is not None:\n        return look.refusal, '', look",
                                            "look = guard.examine(cfg, facts, path, 'clone', ignored_dirs=ignored_dirs)", Clones, 'test_a_process_inside_keeps_it'),
    'clones: .git goes last': ('rules', "remove_tree(item.path, item.look, last='.git')", 'remove_tree(item.path, item.look)',
                               Clones, 'test_a_change_after_the_last_check_stops_the_delete_half_way_and_git_stays'),
    'clones: roots do not clash': ('config', "if clash is not None:\n                raise machine_file.MachineFileError(f'{at}.root: {croot",
                                   "if False:\n                raise machine_file.MachineFileError(f'{at}.root: {croot", Clones,
                                   'test_a_root_that_clashes_with_another_rule_or_holds_the_home_is_refused'),
}


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
