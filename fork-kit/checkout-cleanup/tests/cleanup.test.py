"""checkout-cleanup (fork-kit/checkout-cleanup): one test per reason to keep or delete, on real git repositories in a
temporary home. The "GitHub" of these tests is a bare repository behind an ssh command that stays on this machine.

  python3 -I -B fork-kit/checkout-cleanup/tests/cleanup.test.py
"""
# The subvolume test needs a btrfs disk and an unprivileged user (root would pass the delete's permission check either
# way); CI's runners have neither, so it skips there and runs on btrfs hosts:
# fork-ci: may skip Deletes.test_a_worktree_that_is_a_btrfs_subvolume_goes_and_its_subvolume_root_stays
import contextlib, fcntl, io, json, os, shutil, sqlite3, struct, subprocess, sys, tempfile, time, unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = 86400


def load():
    loader = SourceFileLoader('checkout_cleanup', os.path.join(KIT, 'bin', 'checkout-cleanup'))
    module = module_from_spec(spec_from_loader('checkout_cleanup', loader))
    loader.exec_module(module)
    return module


tool = load()


def subvolume(path):
    """A new empty btrfs subvolume at `path`, as a tool that keeps its worktrees out of snapshots makes them
    (BTRFS_IOC_SUBVOL_CREATE, no root needed); False on a disk that is not btrfs."""
    parent = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(parent, 0x5000940E, bytearray(struct.pack('q4088s', 0, os.path.basename(path).encode())))
        return True
    except OSError:
        return False
    finally:
        os.close(parent)


def stamp(when):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(when))


class Case(unittest.TestCase):
    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp(prefix='fork-checkout-cleanup-'))
        self.addCleanup(shutil.rmtree, self.top, True)
        self.home, self.root = self.at('home'), self.at('home', 'agents')
        os.makedirs(self.root)
        environ = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'XDG_'))}
        patch = mock.patch.dict(os.environ, dict(environ, HOME=self.home), clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        ssh = self.write(self.at('ssh'), '#!/bin/sh\nfor last; do :; done\nexec sh -c "$last"\n')
        os.chmod(ssh, 0o755)
        # No automatic maintenance: a newer git (2.48+) starts it detached after a commit, and that process, still
        # working in the checkout, made the run keep it ("a process works in it") now and then.
        self.write(self.at('home', '.gitconfig'), '[user]\nname = t\nemail = t@example.invalid\n[init]\ndefaultBranch = '
                   f'main\n[commit]\ngpgsign = false\n[core]\nsshCommand = {ssh}\n[ssh]\nvariant = ssh\n'
                   '[maintenance]\nauto = false\n[gc]\nauto = 0\n')
        self.hub = self.at('hub.git')
        self.git(self.top, 'init', '-q', '--bare', self.hub)
        seed = self.at('seed')
        self.git(self.top, 'clone', '-q', self.url(), seed)
        self.write(os.path.join(seed, '.gitignore'), 'node_modules\n.env\n_\n')
        self.commit(seed, 'a.txt')
        self.git(seed, 'push', '-q', 'origin', 'HEAD:main')
        self.database = self.at('home', '.t3', 'userdata', 'statev2.sqlite')
        os.makedirs(os.path.dirname(self.database))
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id, payload_json, archived_at, deleted_at)')
            db.execute('CREATE TABLE orchestration_v2_projection_runs (thread_id, status, requested_at, completed_at)')
            db.execute('CREATE TABLE scheduled_tasks (thread_id, enabled)')
            db.execute('CREATE TABLE projection_projects (workspace_root, deleted_at)')
        self.section = {'roots': [{'path': '~/agents'}], 'minFreeGB': 0}
        self.now = time.time() + 3 * DAY        # everything the test makes is three days old in a run

    def at(self, *parts):
        return os.path.join(self.top, *parts)

    def url(self):
        return f'ssh://git@hub.example.invalid{self.hub}'

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return path

    def replace(self, path, old, new):
        with open(path, encoding='utf-8') as f:
            text = f.read()
        self.assertIn(old, text)
        self.write(path, text.replace(old, new))

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, repo, name):
        self.write(os.path.join(repo, name), name)
        self.git(repo, 'add', '-A')
        self.git(repo, 'commit', '-q', '-m', name)

    def clone(self, name='one', thread=True):
        """A clone in the root; `thread`: with a T3 thread that worked in it and has ended."""
        path = os.path.join(self.root, name)
        self.git(self.top, 'clone', '-q', self.url(), path)
        if thread:
            self.thread(path, self.now - 3 * DAY)
        return path

    def worktree(self, name='tree', branch='work', thread=True):
        """A pushed worktree in the root, of a main repository outside it."""
        main = self.at('home', 'main')
        if not os.path.isdir(main):
            self.git(self.top, 'clone', '-q', self.url(), main)
        path = os.path.join(self.root, name)
        self.git(main, 'worktree', 'add', '-q', '-b', branch, path)
        self.commit(path, f'{branch}.txt')
        self.git(path, 'push', '-q', 'origin', branch)
        if thread:
            self.thread(path, self.now - 3 * DAY)
        return path

    def drops(self, folder, earlier):
        path = self.clone(folder)
        branch = f'HEAD:refs/heads/drop-{folder}'
        for day, (name, value) in enumerate(
            (('side', 'a'), ('side', 'a'), ('mode', earlier), ('mode', 'off\n'), ('mode', 'on\n')), 1
        ):
            date = f'2025-01-{day:02d}T12:00:00Z'
            with mock.patch.dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date):
                self.write(os.path.join(path, name), value)
                self.git(path, 'add', name)
                self.git(path, 'commit', '-qm', name)
            if day in (1, 5):
                self.git(path, 'reset', '-q', '--hard', 'HEAD~1')
        self.git(path, 'push', '-q', 'origin', branch)
        return path

    def github(self, path, pulls):
        """Its origin as written is a GitHub repository (git still reaches the test's own), and `pulls` is what a
        fake gh says GitHub has for its branch."""
        self.git(path, 'config', 'remote.origin.url', 'https://github.com/o/r.git')
        self.git(path, 'config', f'url.{self.url()}.insteadOf', 'https://github.com/o/r.git')
        answer = self.write(self.at('pulls.json'), json.dumps(pulls))
        gh = self.write(self.at('gh'), f'#!/bin/sh\necho "$@" >> "{self.at("gh.log")}"\ncat "{answer}"\n')
        os.chmod(gh, 0o755)
        self.section['githubCommand'] = [gh]

    def event(self, really=True, **named):
        """An event's run: its exit code and its lines as one text."""
        self.lines = []
        pick = tool.picker(set(named.get('thread', ())), named.get('path', ()), set(named.get('branch', ())))
        code = tool.Run(self.settings(), really, self.lines.append, self.now).whole(pick)
        return code, '\n'.join(self.lines)

    def thread(self, folder, ended=None, run='completed', ran=None, key=None, **extra):
        payload = {'worktreePath': folder, 'lineage': {}, **extra}
        if ended is not None:
            payload.update(settledOverride='settled', settledAt=stamp(ended))
        key = key or f't{time.monotonic_ns()}'
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL)', (key, json.dumps(payload)))
            db.execute('INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?)',
                       (key, run, stamp(ran or self.now - 9 * DAY), stamp(ran or self.now - 9 * DAY)))
        return key

    def settings(self, **other):
        return tool.Settings(self.settings_file(**other))

    def settings_file(self, **other):
        path = self.write(self.at('machine.json'), json.dumps({'version': 1, 'checkout-cleanup': self.section, **other}))
        os.chmod(path, 0o600)
        return path

    def run_tool(self, really=True, now=None, **other):
        """The run's exit code and its lines as one text."""
        self.lines = []
        code = tool.Run(self.settings(**other), really, self.lines.append, now or self.now).whole()
        return code, '\n'.join(self.lines)

    def kept(self, path, why, code=0, **more):
        got, text = self.run_tool(**more)
        self.assertTrue(os.path.isdir(path), text)
        self.assertIn(why, text)
        self.assertEqual(got, code, text)

    def goes(self, path):
        code, text = self.event(path=[path])
        self.assertEqual((code, os.path.exists(path)), (0, False), text)

    def stays(self, path, why, code=0):
        """kept(), judging only this checkout."""
        got, text = self.event(path=[path])
        self.assertTrue(os.path.isdir(path), text)
        self.assertIn(why, text)
        self.assertEqual(got, code, text)


class Deletes(Case):
    def test_a_clean_old_pushed_clone_goes_and_a_second_run_finds_nothing(self):
        path = self.clone()
        self.write(os.path.join(path, 'node_modules', 'x', 'index.js'), 'x')
        os.chmod(os.path.join(path, 'node_modules', 'x'), 0o500)
        self.write(os.path.join(path, '.husky', '_', 'h'), 'x')
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        self.assertIn(f'deleted {path}', text)
        self.assertEqual(self.run_tool(), (0, 'total: deleted 0, kept 0'))

    def test_a_worktree_goes_and_its_repository_keeps_the_branch(self):
        self.worktree()
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        main = self.at('home', 'main')
        self.assertIn('work', self.git(main, 'branch', '--list', 'work'))
        self.assertNotIn('agents', self.git(main, 'worktree', 'list'))
        # Where its main repository keeps its own files is no matter of the worktree, and git may be told to refuse a
        # git directory that nobody named.
        path = self.worktree('second', 'second')
        self.git(main, 'config', 'core.worktree', '../../no/such')
        self.git(self.top, 'config', '--global', 'safe.bareRepository', 'explicit')
        code, text = self.run_tool(really=False)
        self.assertEqual((code, 'would delete 1' in text), (0, True), text)
        self.git(self.top, 'config', '--global', '--unset', 'safe.bareRepository')
        self.goes(path)
        with self.assertRaisesRegex(tool.Unreadable, '^git cat-file: '):
            tool.git(path, 'cat-file', '-e', 'HEAD', bare=True)

    def test_git_gc_in_the_repository_is_no_use_of_its_worktrees(self):
        path = self.worktree()
        os.utime(self.at('home', 'main', '.git', 'worktrees', 'tree', 'logs', 'HEAD'), (self.now, self.now))
        self.assertEqual(self.run_tool()[0], 0)
        self.assertFalse(os.path.exists(path))

    def test_a_branch_deleted_after_its_squash_merge_counts_as_pushed(self):
        path = self.clone()
        self.commit(path, 'b.txt')
        self.git(path, 'push', '-q', 'origin', 'HEAD:refs/pull/1/head')     # all GitHub keeps of it
        self.assertEqual(self.run_tool()[0], 0)
        self.assertFalse(os.path.exists(path))

    def test_in_a_partial_clone_nothing_is_fetched_and_a_failed_object_list_keeps_all(self):
        """Pushed commits the clone lacks (other pull requests) are never asked of git, which would start a refused
        fetch for each; the local objects are listed once instead, and a list that fails keeps the checkout."""
        self.git(self.hub, 'config', 'uploadpack.allowFilter', 'true')
        self.git(self.top, 'clone', '-q', '--filter=blob:none', self.url(), self.at('home', 'main'))
        seed = self.at('seed')
        for n in range(1, 31):
            made = self.git(seed, 'commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', str(n))
            self.git(seed, 'update-ref', f'refs/pull/{n}/head', made)
        self.git(seed, 'push', '-q', 'origin', 'refs/pull/*:refs/pull/*')
        pushed, mine = self.worktree('pushed', 'done'), self.worktree('mine', 'open')
        self.commit(mine, 'only-here.txt')
        real, said, inventories = tool.run_git, [], []

        def failing(cwd, *args, stdin=None, **options):
            done = real(cwd, *args, stdin=stdin, **options)
            said.append(done.stderr)
            if '--batch-all-objects' in args:
                inventories.append(cwd)
                return subprocess.CompletedProcess(done.args, 1, done.stdout, done.stderr)
            return done
        with mock.patch.object(tool, 'run_git', failing):
            self.kept(pushed, 'could not read', code=1)
        self.assertEqual(len(inventories), 1)

        def watched(cwd, *args, stdin=None, **options):
            done = real(cwd, *args, stdin=stdin, **options)
            said.append(done.stderr)
            return done
        with mock.patch.object(tool, 'run_git', watched):
            code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(pushed), os.path.exists(mine)), (0, False, True), text)
        self.assertIn('unpushed commits', text)
        self.assertFalse([e for e in said if 'not allowed' in e or 'lazy fetch' in e], text)

    def test_a_partial_clone_without_the_committed_content_is_judged_by_the_hash_of_its_files(self):
        """The times in the index are not those of the files (a move to another disk) and the blobs are not there."""
        seed = self.at('seed')
        self.write(os.path.join(seed, '.gitattributes'), '* text=auto eol=lf\n')
        self.commit(seed, 'b.txt')
        self.git(seed, 'push', '-q', 'origin', 'HEAD:main')
        self.git(self.hub, 'config', 'uploadpack.allowFilter', 'true')
        main = self.at('home', 'main')
        self.git(self.top, 'clone', '-q', '--no-checkout', '--filter=blob:none', self.url(), main)
        trees = {}
        for name in ('same', 'edited', 'gone', 'staged', 'new'):
            path = trees[name] = os.path.join(self.root, name)
            self.git(main, 'worktree', 'add', '-q', '--detach', '--no-checkout', path)
            self.git(path, 'read-tree', 'HEAD')
            for day in (9, 8):                  # the index learns the first copies, then the folder moves
                for file in ('.gitignore', '.gitattributes', 'a.txt', 'b.txt'):
                    shutil.copyfile(os.path.join(seed, file), os.path.join(path, file))
                    os.utime(os.path.join(path, file), (self.now - day * DAY,) * 2)
                if day == 9:
                    tree = self.git(path, 'hash-object', '-t', 'tree', '/dev/null')
                    with mock.patch.dict(os.environ, GIT_ATTR_SOURCE=tree):
                        self.git(path, 'update-index', '--refresh')
            self.thread(path, self.now - 3 * DAY)
        self.write(os.path.join(trees['edited'], 'a.txt'), 'A.txt')
        os.unlink(os.path.join(trees['gone'], 'a.txt'))
        self.git(trees['staged'], 'update-index', '--force-remove', 'a.txt')    # git rm would fetch its blob
        self.write(os.path.join(trees['new'], 'c.txt'), 'c')
        index = self.git(trees['edited'], 'rev-parse', '--git-path', 'index')
        with open(index, 'rb') as f:
            before = f.read()
        objects = self.git(main, 'count-objects', '-v')
        self.assertEqual(tool.lacking(trees['edited'], ['not-there.txt', 'a.txt']), 'a.txt')
        self.assertIsNone(tool.lacking(trees['gone'], ['a.txt']))           # no file, so nothing to compare
        for _ in range(2):                      # a second run says the same and is not red either
            code, text = self.run_tool()
            self.assertEqual((code, sorted(os.listdir(self.root))), (0, ['edited', 'gone', 'new', 'staged']), text)
            # A newer git (2.56) tells this change without the committed content.
            self.assertRegex(text, rf'kept {trees["edited"]}: (a file that is not as committed, .* \(a\.txt\)'
                                   r'|uncommitted or untracked changes \(1: a\.txt)')
            for name in ('gone', 'staged', 'new'):
                self.assertIn(f'kept {trees[name]}: uncommitted or untracked changes', text)
        with open(index, 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.git(main, 'count-objects', '-v'), objects)

    def test_a_dry_run_names_it_and_changes_nothing(self):
        path = self.clone('owner')
        # The worktree sorts first. Once it goes the clone can go in the same run.
        tree = os.path.join(self.root, 'first')
        self.git(path, 'worktree', 'add', '-q', '--detach', tree)
        self.thread(tree, self.now)
        code, text = self.event(really=False, path=[path])
        self.assertEqual(code, 0, text)
        self.assertIn('a worktree hangs off it', text)
        cfg = self.write(self.at('machine.json'), json.dumps({'version': 1, 'checkout-cleanup': self.section}))
        os.chmod(cfg, 0o600)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tool.time, 'time', return_value=self.now):
            self.assertEqual(tool.main(['run', '--dry-run', '--config', cfg]), 0)
        self.assertIn(f'would delete {tree}', out.getvalue())
        self.assertIn(f'would delete {path}', out.getvalue())
        self.assertTrue(os.path.isdir(tree))
        self.assertIn(tree, self.git(path, 'worktree', 'list'))
        self.assertTrue(os.path.isdir(path))
        self.assertFalse(os.path.exists(self.at('home', '.local')))
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)

    def test_nested_unreadable_directories_and_windows_paths_in_remove_tree(self):
        # Nested 0o000 directories inside a 0o000 directory must keep the error handler on retry (#2083).
        tree = self.at('remove-me')
        outer = os.path.join(tree, 'outer')
        inner = os.path.join(outer, 'inner')
        self.write(os.path.join(inner, 'f.txt'), 'x')
        os.chmod(inner, 0o000)
        os.chmod(outer, 0o000)
        self.addCleanup(lambda: (os.path.exists(outer) and os.chmod(outer, 0o700),
                                 os.path.exists(inner) and os.chmod(inner, 0o700)))
        tool.remove_tree(tree)
        self.assertFalse(os.path.exists(tree))

        # Windows UNC paths get \\?\UNC\ and case-mismatched retries still chmod inside top (#2083).
        seen, chmodded = [], []

        def fake_rmtree(target, onexc=None, onerror=None):
            seen.append(target)
            handler = onexc or onerror
            if handler and len(seen) == 2:
                handler(os.unlink, '\\\\?\\c:\\agents\\one\\sub\\f', PermissionError('ro'))

        def fake_normcase(p):
            return p.replace('/', '\\').lower()

        with mock.patch.object(tool, 'WINDOWS', True), \
                mock.patch.object(tool.os, 'sep', '\\'), \
                mock.patch.object(tool.os.path, 'abspath', side_effect=lambda p: p), \
                mock.patch.object(tool.os.path, 'normcase', side_effect=fake_normcase), \
                mock.patch.object(tool.os.path, 'dirname', side_effect=lambda p: p.rsplit('\\', 1)[0]), \
                mock.patch.object(tool.os.path, 'lexists', return_value=True), \
                mock.patch.object(tool.os, 'lstat', return_value=mock.Mock(st_mode=0o100444, st_file_attributes=0)), \
                mock.patch.object(tool.os, 'chmod', side_effect=lambda p, m: chmodded.append(p)), \
                mock.patch.object(tool.os, 'unlink'), \
                mock.patch.object(tool.shutil, 'rmtree', side_effect=fake_rmtree):
            tool.remove_tree('\\\\server\\share\\agents\\one')
            tool.remove_tree('C:\\Agents\\one')
        self.assertEqual(seen[0], '\\\\?\\UNC\\server\\share\\agents\\one')
        self.assertIn('\\\\?\\c:\\agents\\one\\sub\\f', chmodded)

    def test_remove_tree_handles_0o400_dirs_and_fails_closed_on_other_errors(self):
        # 0o400 and 0o600 directories (readable, not searchable) must delete cleanly without stranding
        # .checkout-cleanup-deleting-* or following symlinks (#2089 follow-up).
        outside = self.write(self.at('outside-target.txt'), 'keep')
        path = self.clone('ro-dirs')
        ro400 = os.path.join(path, '.git', 'ro400')
        nested = os.path.join(ro400, 'nested')
        ro600 = os.path.join(path, '.git', 'ro600')
        self.write(os.path.join(ro400, 'f.txt'), 'x')
        self.write(os.path.join(nested, 'g.txt'), 'x')
        self.write(os.path.join(ro600, 'h.txt'), 'x')
        os.symlink(outside, os.path.join(ro400, 'link'))
        os.chmod(nested, 0o400)
        os.chmod(ro400, 0o400)
        os.chmod(ro600, 0o600)
        self.addCleanup(lambda: [os.chmod(p, 0o700) for p in (ro400, nested, ro600) if os.path.exists(p)])
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        self.assertTrue(os.path.isfile(outside))
        self.assertEqual(self.run_tool(), (0, 'total: deleted 0, kept 0'))

        # Non-FileNotFoundError must surface even when lstat raises PermissionError (which lexists hides),
        # os.lstat failures on regular files unlink instead of calling rmtree, and FileNotFoundError returns cleanly.
        target = self.at('fail-closed')
        leaf = self.write(os.path.join(target, 'leaf.txt'), 'x')

        def fake_rmtree_err(err, func=os.unlink, item=None):
            def _run(p, onexc=None, onerror=None):
                handler = onexc or onerror
                exc = err if onexc else (type(err), err, None)
                handler(func, item or os.path.join(p, 'x'), exc)
            return _run

        with mock.patch.object(tool.shutil, 'rmtree', side_effect=fake_rmtree_err(PermissionError('denied'))), \
                mock.patch.object(tool.os, 'lstat', side_effect=PermissionError('denied')), \
                self.assertRaises(PermissionError):
            tool.remove_tree(target)
        with mock.patch.object(tool.shutil, 'rmtree', side_effect=fake_rmtree_err(OSError('io'))), \
                self.assertRaises(OSError):
            tool.remove_tree(target)
        with mock.patch.object(tool.shutil, 'rmtree', side_effect=fake_rmtree_err(PermissionError('ro'), os.lstat, leaf)):
            tool.remove_tree(target)
        self.assertFalse(os.path.exists(leaf))
        with mock.patch.object(tool.shutil, 'rmtree', side_effect=fake_rmtree_err(FileNotFoundError('gone'))):
            tool.remove_tree(target)

        # An unfixable delete error fails closed (exit 1, FAILED); a rerun tries to finish it, and names it while it
        # still fails.
        self.clone('stranded')
        with mock.patch.object(tool, 'remove_tree', side_effect=PermissionError('stuck')):
            code, text = self.run_tool()
        half = os.path.join(self.root, tool.DELETING + 'stranded')
        self.assertEqual(code, 1, text)
        self.assertIn('FAILED', text)
        self.assertTrue(os.path.isdir(half))
        with mock.patch.object(tool, 'remove_tree', side_effect=PermissionError('stuck')):
            self.kept(half, 'FAILED to finish the delete', code=1)
        self.assertEqual(self.run_tool()[0], 0)
        self.assertFalse(os.path.exists(half))

    def test_worktree_admin_junction_is_not_deleted_or_followed(self):
        # Run.delete must check is_link(os.lstat(admin)) so Windows junctions are not deleted or followed (#2089).
        path = self.worktree('wt-junc', branch='wt-junc')
        admin = self.at('home', 'main', '.git', 'worktrees', 'wt-junc')
        real_lstat, real_remove, removed = os.lstat, tool.remove_tree, []

        def lstat_with_junction(p, *args, **kwargs):
            st = real_lstat(p, *args, **kwargs)
            if os.path.normpath(p) == os.path.normpath(admin):
                return mock.Mock(st_mode=st.st_mode, st_ino=st.st_ino, st_dev=st.st_dev, st_file_attributes=0x400)
            return st

        def spy_remove(p):
            removed.append(os.path.normpath(p))
            return real_remove(p)

        with mock.patch.object(tool.os, 'lstat', side_effect=lstat_with_junction), \
                mock.patch.object(tool, 'remove_tree', side_effect=spy_remove):
            code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(path)), (1, True), text)
        self.assertNotIn(os.path.normpath(admin), removed)
        self.assertTrue(os.path.isdir(admin), 'junction admin dir should not be removed')

        # Missing admin dir (e.g. already removed) during cleanup must not fail the delete.
        path2 = self.worktree('wt-gone-admin', branch='wt-gone-admin')
        admin2 = self.at('home', 'main', '.git', 'worktrees', 'wt-gone-admin')
        real_remove = tool.remove_tree

        def remove_and_drop_admin(p):
            real_remove(p)
            if os.path.exists(admin2):
                shutil.rmtree(admin2)

        with mock.patch.object(tool, 'remove_tree', side_effect=remove_and_drop_admin):
            code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(path2)), (0, False), text)


    def test_a_tool_folder_that_ignores_its_own_files_counts_as_made_again(self):
        seed = self.at('seed')
        self.write(os.path.join(seed, '.gitignore'), '.env\n')
        self.git(seed, 'commit', '-q', '-am', 'no _ in the ignore list')
        self.git(seed, 'push', '-q', 'origin', 'HEAD:main')
        for folder in ('.vite-hooks/_', '.ruff_cache', 'pkg/.pytest_cache', 'pkg/.mypy_cache'):
            with self.subTest(folder):
                path = self.clone(folder.split('/')[-1])
                cache = os.path.join(path, folder)
                self.write(os.path.join(cache, '.gitignore'), '*')
                self.write(os.path.join(cache, 'entry'), 'x')
                self.write(os.path.join(cache, 'version', 'data'), 'x')
                self.assertIn(f'!! {folder}/entry', self.git(path, 'status', '--porcelain', '--ignored=matching'))
                neighbor = self.write(os.path.join(os.path.dirname(cache), '.env'), 'mine')
                self.kept(path, '.env')
                os.unlink(neighbor)
                code, text = self.run_tool()
                self.assertEqual((code, os.path.exists(path)), (0, False), text)

    def test_build_folders_belong_only_to_the_configured_repository(self):
        folders = ['apps/marketing/.astro', 'apps/mobile/.generated']
        for folder in folders:
            with self.subTest(folder):
                path = self.clone(os.path.basename(folder))
                self.github(path, [])
                self.write(os.path.join(path, '.git', 'info', 'exclude'), f'/{folder}/\n/{folder}-local\n')
                self.write(os.path.join(path, folder, 'output'), 'x')
                self.section.pop('regenerableByRepository', None)
                self.kept(path, folder)
                self.section['regenerableByRepository'] = {'other/r': folders}
                self.kept(path, folder)
                self.section['regenerableByRepository'] = {'o/r': folders}
                self.git(path, 'config', '--add', 'remote.origin.url', 'https://github.com/other/r.git')
                self.kept(path, 'expected one origin URL', code=1)
                self.git(path, 'config', '--replace-all', 'remote.origin.url', 'https://github.com/o/r.git')
                local = self.write(os.path.join(path, folder + '-local'), 'mine')
                self.kept(path, folder + '-local')
                os.unlink(local)
                neighbor = self.write(os.path.join(path, os.path.dirname(folder), '.env'), 'mine')
                self.kept(path, '.env')
                os.unlink(neighbor)
                code, text = self.run_tool()
                self.assertEqual((code, os.path.exists(path)), (0, False), text)

    def test_an_ignored_folder_goes_only_when_listed_paths_cover_every_file_in_it(self):
        path = self.clone()
        self.github(path, [])
        self.write(os.path.join(path, '.git', 'info', 'exclude'), '.data/\nnext-env.d.ts\n')
        listed = {'o/r': ['.data/browser-tests', '.data/deep/er/cache', 'next-env.d.ts']}
        data, outside = os.path.join(path, '.data'), self.at('outside')
        self.write(os.path.join(outside, 'theirs'), 'x')
        self.write(os.path.join(data, 'browser-tests', 'run', 'log'), 'x')
        self.write(os.path.join(data, 'deep', 'er', 'cache', 'x'), 'x')
        self.write(os.path.join(path, 'next-env.d.ts'), 'x')
        os.makedirs(os.path.join(data, 'empty', 'too'))
        self.assertIn('!! .data/\n', self.git(path, 'status', '--porcelain', '--ignored=matching') + '\n')
        self.kept(path, 'only here')                            # nothing listed
        self.section['regenerableByRepository'] = {'other/r': listed['o/r']}
        self.kept(path, 'only here')
        self.section['regenerableByRepository'] = listed
        # One file of a person's keeps it, by its own name: beside, deeper, a listed or default name elsewhere.
        for name in ('.data/notes.txt', '.data/deep/er/notes.txt', '.data/browser-tests-mine/x', '.data/next-env.d.ts',
                     '.data/build/x', '.data/x.pyc', 'pkg/next-env.d.ts', 'pkg/.data/browser-tests/x'):
            with self.subTest(name):
                mine = self.write(os.path.join(path, name), 'mine')
                self.kept(path, f'1: {name}, ...')
                os.unlink(mine)
        # A link is never followed, to a folder with nothing in it either, nor taken for the listed path it stands at.
        os.makedirs(self.at('nothing'))
        for name, target in (('.data/link', self.at('nothing')), ('.data/deep/er/link', outside),
                             ('.data/browser-tests', outside), ('next-env.d.ts', os.path.join(outside, 'theirs'))):
            with self.subTest(link=name):
                link, aside = os.path.join(path, name), self.at('aside')
                if os.path.lexists(link):
                    os.rename(link, aside)
                os.symlink(target, link)
                self.kept(path, f'1: {name}, ...')
                os.unlink(link)
                if os.path.lexists(aside):
                    os.rename(aside, link)
        # The walk ends at the first file that is not listed, and reads no listed folder.
        for number in range(50):
            self.write(os.path.join(data, 'many', str(number), 'x'), 'x')
        read, scandir = [], os.scandir
        with mock.patch.object(tool.os, 'scandir', lambda top: read.append(top) or scandir(top)):
            self.assertRegex(tool.only_here(path, '.data/', listed['o/r']), r'^\.data/many/\d+/x$')
            self.assertLess(len(read), 10)
            shutil.rmtree(os.path.join(data, 'many'))
            read.clear()
            self.assertEqual(tool.only_here(path, '.data/', listed['o/r']), '')
        self.assertFalse({'browser-tests', 'cache'} & {os.path.basename(top) for top in read}, read)
        code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(path)), (0, False), text)
        self.assertTrue(os.path.isfile(os.path.join(outside, 'theirs')))

    def test_an_ignored_folder_with_no_file_keeps_nothing_in_any_repository(self):
        path = self.clone()
        os.makedirs(os.path.join(path, '_', 'empty', 'too'))
        self.assertIn('!! _/', self.git(path, 'status', '--porcelain', '--ignored=matching'))
        code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(path)), (0, False), text)

    def test_a_worktree_that_is_a_btrfs_subvolume_goes_and_its_subvolume_root_stays(self):
        os.rmdir(self.root)                 # the root a subvolume too
        if not subvolume(self.root):
            self.skipTest(f'{self.top} is not on btrfs: no subvolume can be made here')
        self.assertTrue(subvolume(os.path.join(self.root, 'tree')))
        path = self.worktree()              # git fills the empty subvolume
        self.assertEqual((os.stat(self.root).st_ino, os.stat(path).st_ino), (256, 256))
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        self.assertIn(f'deleted {path}', text)
        self.assertEqual(os.stat(self.root).st_ino, 256)
        self.assertEqual(self.run_tool(), (0, 'total: deleted 0, kept 0'))

    def test_leftovers_whose_changes_live_on_in_a_pushed_commit_keep_nothing(self):
        """An amend, a rebase onto a moved main, a squash and a picked commit each leave commits only the reflog has."""
        seed = self.at('seed')
        self.write(os.path.join(seed, 'long.txt'), ''.join(f'line {n}\n' for n in range(30)))
        self.commit(seed, 'c.txt')
        self.git(seed, 'push', '-q', 'origin', 'HEAD:main')
        for make in (self.clone, self.worktree):
            kind = make.__name__
            with self.subTest(kind, leftover='amend'):
                path = make(f'{kind}-amend', **({'branch': 'amend'} if make == self.worktree else {}))
                self.commit(path, 'mine.txt')
                self.write(os.path.join(path, 'mine.txt'), 'mine.txt\nand a line more\n')
                self.git(path, 'commit', '-q', '-a', '--amend', '-m', 'better words')
                self.git(path, 'push', '-q', '-f', 'origin', f'HEAD:refs/pull/{kind}1/head')
                self.goes(path)
            with self.subTest(kind, leftover='rebase, then merged'):
                path = make(f'{kind}-rebase', **({'branch': 'rebase'} if make == self.worktree else {}))
                self.replace(os.path.join(path, 'long.txt'), 'line 25\n', f'line 25\nmine {kind}\n')
                self.git(path, 'commit', '-q', '-a', '-m', 'one line in a long file')
                self.git(seed, 'pull', '-q', 'origin', 'main')
                self.replace(os.path.join(seed, 'long.txt'), f'line {len(kind)}\n', '')      # main moves
                self.git(seed, 'commit', '-q', '-a', '-m', 'one line less')
                self.git(seed, 'push', '-q', 'origin', 'HEAD:main')
                self.git(path, 'fetch', '-q', 'origin')
                self.git(path, 'rebase', '-q', 'origin/main')
                self.git(path, 'push', '-q', 'origin', 'HEAD:main')
                self.goes(path)
            with self.subTest(kind, leftover='squash and cherry-pick'):
                path = make(f'{kind}-squash', **({'branch': 'squash'} if make == self.worktree else {}))
                self.commit(path, f'{kind}-one.txt')
                self.commit(path, f'{kind}-two.txt')
                self.git(path, 'reset', '-q', '--soft', 'HEAD~2')
                self.git(path, 'commit', '-q', '-m', 'both')
                self.git(path, 'checkout', '-q', '--detach')
                self.git(path, 'cherry-pick', '--allow-empty', '--keep-redundant-commits', 'HEAD@{2}')
                self.git(path, 'checkout', '-q', '-')
                self.git(path, 'push', '-q', '-f', 'origin', f'HEAD:refs/pull/{kind}2/head')
                self.goes(path)

    def test_a_deleted_checkout_leaves_the_names_and_sizes_of_the_ignored_paths_that_went_with_it(self):
        path = self.clone()
        self.write(os.path.join(path, '.git', 'info', 'exclude'), '__pycache__/\ndist/\n*.pyc\n')
        self.write(os.path.join(path, 'node_modules', 'x', 'index.js'), 'secret' * 1000)
        self.write(os.path.join(path, 'dist', 'packed\nby hand'), 'x' * 10)
        for number in range(tool.LOGGED_PATHS + 5):
            self.write(os.path.join(path, f'p{number:02}', '__pycache__', 'a'), 'x')
        real = tool.remove_tree

        def power_cut(gone):
            raise KeyboardInterrupt
        with mock.patch.object(tool, 'remove_tree', power_cut), self.assertRaises(KeyboardInterrupt):
            self.run_tool()
        line, = [line for line in self.lines if line.startswith(f'goes with {path}: ')]     # there before the delete
        self.assertIn(f'goes with {path}: node_modules/ (5.9 KB), dist/ (10 B), p', line)
        self.assertRegex(line, r', and 7 more \(7 B\)$')
        self.assertNotIn('secret', line)
        self.assertIs(tool.remove_tree, real)
        self.assertEqual(self.run_tool()[0], 0)
        self.assertEqual(os.listdir(self.root), [])
        self.write(os.path.join(self.clone('two'), 'node_modules', 'a\nb'), 'x')
        self.write(os.path.join(self.root, 'two', '.git', 'info', 'exclude'), 'c*\n')
        self.section['regenerable'] = ['node_modules', 'c*']
        self.write(os.path.join(self.root, 'two', 'c\nd'), 'x')
        self.assertEqual(self.run_tool()[0], 0)
        self.assertIn('c\\x0ad (1 B)', '\n'.join(self.lines))        # a name never makes a line of its own

    def test_an_old_days_setting_is_read_and_waits_no_more(self):
        self.section['days'] = 2
        self.thread(self.clone(), self.now - 60)          # its last thread ended a minute ago
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)


class TakenOff(Case):
    """notRegenerableByRepository: names one repository takes off the `regenerable` list."""

    def test_the_names_keep_a_checkout_at_any_depth_and_only_in_that_repository(self):
        path = self.clone()
        self.github(path, [])
        self.write(os.path.join(path, '.git', 'info', 'exclude'), 'dist/\nout/\nbuild/\n/listed/\n')
        for folder in ('build/classes', 'listed'):
            self.write(os.path.join(path, folder, 'x'), 'x')
        self.section['regenerableByRepository'] = {'o/r': ['listed']}
        self.section['notRegenerableByRepository'] = {'o/r': ['dist', 'out']}
        for name in ('dist/mine', 'pkg/out/mine', 'build/deep/out/mine', 'build/dist', 'listed/deep/dist/mine'):
            with self.subTest(name):
                mine = self.write(os.path.join(path, name), 'mine')
                self.stays(path, f'ignored files that are only here (1: {name}, ...)')
                os.unlink(mine)                     # the folder it was in holds no file now, and keeps nothing
        os.symlink(self.at('seed'), os.path.join(path, 'build', 'out'))
        self.stays(path, '1: build/out, ...')
        os.unlink(os.path.join(path, 'build', 'out'))
        # The same words in any URL that ends in the repository; no origin or two of them keep every checkout.
        shutil.rmtree(os.path.join(path, 'listed'))         # listed paths count for a GitHub URL only
        self.write(os.path.join(path, 'dist', 'mine'), 'mine')
        for url in ('https://github.com/O/R', 'git@work-login:o/r.git', '/srv/mirror/o/r'):
            with self.subTest(url):
                self.git(path, 'config', 'remote.origin.url', url)
                with self.assertRaisesRegex(tool.Keep, '1: dist/mine, ...'):
                    tool.no_changes(path, self.settings())
                self.stays(path, 'origin is on this machine' if url.startswith('/') else '1: dist/mine, ...')
        shutil.rmtree(os.path.join(path, 'dist'))
        self.git(path, 'config', 'remote.origin.url', 'https://github.com/o/r.git')
        self.git(path, 'config', '--add', 'remote.origin.url', 'https://github.com/other/r.git')
        self.stays(path, 'expected one origin URL', code=1)
        self.git(path, 'config', '--unset-all', 'remote.origin.url')
        with self.assertRaisesRegex(tool.Keep, 'no origin URL'):
            tool.no_changes(path, self.settings())
        self.stays(path, 'kept')
        self.git(path, 'config', 'remote.origin.url', 'https://github.com/o/r.git')
        self.goes(path)
        # Another repository, and no setting: today's answer.
        for setting in ({'other/r': ['dist']}, None):
            with self.subTest(setting):
                self.section.pop('notRegenerableByRepository', None)
                if setting:
                    self.section['notRegenerableByRepository'] = setting
                path = self.clone(f'as-today-{bool(setting)}')
                self.github(path, [])
                self.write(os.path.join(path, '.git', 'info', 'exclude'), 'dist/\n')
                self.write(os.path.join(path, 'dist', 'x'), 'x')
                self.goes(path)

    def test_a_tracked_sibling_makes_git_report_only_the_ignored_child(self):
        path = self.clone()
        self.github(path, [])
        self.commit(path, 'pkg/dist/README')
        self.git(path, 'push', '-q', 'origin', 'HEAD:main')
        self.write(os.path.join(path, '.git', 'info', 'exclude'), 'dist/\n')
        self.write(os.path.join(path, 'pkg/dist/build/mine'), 'mine')
        self.assertEqual(self.git(path, 'status', '--porcelain', '--ignored=matching'), '!! pkg/dist/build/')
        self.section['notRegenerableByRepository'] = {'o/r': ['dist']}
        self.section['regenerableByRepository'] = {'o/r': ['pkg']}
        self.stays(path, '1: pkg/dist/build/mine, ...')
        self.section['regenerableByRepository']['o/r'] = ['pkg/dist/build/mine']
        self.goes(path)

    def test_a_listed_link_is_not_an_exemption(self):
        path = self.clone()
        self.github(path, [])
        self.section['regenerableByRepository'] = {'o/r': ['out']}
        os.symlink(self.at('seed'), os.path.join(path, 'out'))
        self.write(os.path.join(path, '.git', 'info', 'exclude'), 'out\n')
        self.section['notRegenerableByRepository'] = {'o/r': ['out']}
        self.stays(path, '1: out, ...')

    def test_a_slip_in_the_setting_is_refused(self):
        for bad in ({'O/R': ['dist']}, {'r': ['dist']}, {'o/r': 'dist'}, {'o/r': []}, {'o/r': ['']}, {'o/r': ['dits']},
                    ['dist']):
            self.section['notRegenerableByRepository'] = bad
            with self.subTest(bad), self.assertRaises(tool.Refused):
                self.settings()


class Events(Case):
    def test_a_parent_event_revisits_the_checkouts_that_end_with_it(self):
        parent = self.thread(None)
        sub = {'relationshipToParent': 'subagent', 'parentThreadId': parent}
        child = self.thread(self.clone('child', thread=False), lineage=sub)
        nested = dict(sub, parentThreadId=child)
        self.thread(self.clone('nested', thread=False), lineage=nested)
        self.thread(self.clone('pinned', thread=False), lineage=sub, pinnedAt=stamp(self.now))
        self.thread(self.clone('running', thread=False), lineage=nested, run='running')
        middle = self.thread(self.clone('middle', thread=False), lineage=sub, run='running')
        self.thread(self.clone('deep', thread=False), lineage=dict(sub, parentThreadId=middle))
        self.thread(self.clone('shared', thread=False), lineage=sub)
        self.thread(os.path.join(self.root, 'shared'))
        self.thread(self.clone('other', thread=False), self.now - DAY, lineage=dict(sub, relationshipToParent='fork'))
        code, text = self.event(thread=[child])
        self.assertEqual(code, 0, text)
        self.assertIn('has not ended', text)
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE orchestration_v2_projection_threads SET archived_at = ? WHERE thread_id = ?',
                       (stamp(self.now - DAY), parent))
        code, text = self.event(thread=[parent])
        left = ['deep', 'middle', 'other', 'pinned', 'running', 'shared']
        self.assertEqual((code, sorted(os.listdir(self.root))), (0, left), text)
        self.assertIn('total: deleted 2, kept 1', text)
        self.assertIn('total: deleted 0, kept 1', self.event(thread=[parent])[1])
        # The middle of a chain ends last: its own event takes what is below it too.
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE orchestration_v2_projection_runs SET status = 'completed' WHERE thread_id = ?", (middle,))
        code, text = self.event(thread=[middle])
        self.assertEqual((code, sorted(os.listdir(self.root))), (0, ['other', 'pinned', 'running', 'shared']), text)

    def test_an_event_judges_only_what_it_names_and_again_finds_nothing(self):
        mine, other = self.clone('mine'), self.clone('other')
        key = self.thread(mine, self.now - 60)
        code, text = self.event(thread=[key])
        self.assertEqual((code, os.listdir(self.root)), (0, ['other']), text)
        self.assertEqual(self.event(thread=[key]), (0, 'total: deleted 0, kept 0'))
        self.worktree()
        code, text = self.event(branch=['work'])
        self.assertEqual((code, os.listdir(self.root)), (0, ['other']), text)
        code, text = self.event(path=[os.path.join(other, 'src')])
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)


class Keeps(Case):
    def test_an_unpushed_commit_on_any_branch(self):
        path = self.clone()
        self.git(path, 'checkout', '-q', '-b', 'side')
        self.commit(path, 'b.txt')
        self.git(path, 'checkout', '-q', 'main')
        self.kept(path, 'unpushed commits')

    def test_a_worktree_with_an_unpushed_commit(self):
        path = self.worktree()
        self.commit(path, 'more.txt')
        self.kept(path, 'unpushed commits')

    def test_a_commit_only_a_reflog_has_and_the_reason_names_it(self):
        for make in (self.clone, self.worktree):
            kind = make.__name__
            more = (lambda name: {'branch': name}) if make == self.worktree else (lambda name: {})
            with self.subTest(kind, lost='reset'):
                path = make(f'{kind}-reset', **more('reset'))
                self.commit(path, 'dropped.txt')
                lost = self.git(path, 'rev-parse', '--short=10', 'HEAD')
                self.git(path, 'reset', '-q', '--hard', 'HEAD~1')
                self.stays(path, f'a commit that only a reflog has ({lost} dropped.txt: dropped.txt)')
            with self.subTest(kind, lost='detached'):
                path = make(f'{kind}-detached', **more('detached'))
                self.git(path, 'checkout', '-q', '--detach')
                self.commit(path, 'aside.txt')
                self.git(path, 'checkout', '-q', '-')
                self.stays(path, 'only a reflog has')
            with self.subTest(kind, lost='part of an amended commit'):
                path = make(f'{kind}-amend', **more('amend'))
                self.write(os.path.join(path, 'mine.txt'), 'one\ntwo\n')
                self.commit(path, 'other.txt')
                self.write(os.path.join(path, 'mine.txt'), 'one\n')
                self.git(path, 'commit', '-q', '-a', '--amend', '-m', 'without two')
                self.git(path, 'push', '-q', '-f', 'origin', f'HEAD:refs/pull/{kind}/head')
                self.stays(path, 'mine.txt)')
            with self.subTest(kind, lost='a file made executable, a binary, moved lines'):
                path = make(f'{kind}-other', **more('other'))
                self.write(os.path.join(path, 'mine.txt'), 'one\ntwo\n')
                self.commit(path, 'other.txt')
                self.git(path, 'push', '-q', '-f', 'origin', f'HEAD:refs/pull/{kind}o/head')
                for change in (lambda: os.chmod(os.path.join(path, 'mine.txt'), 0o755),
                               lambda: self.write(os.path.join(path, 'mine.txt'), 'one\0two\n'),
                               lambda: self.write(os.path.join(path, 'mine.txt'), 'two\none\n'),
                               lambda: os.unlink(os.path.join(path, 'mine.txt'))):
                    change()
                    self.git(path, 'commit', '-q', '-a', '-m', 'dropped')
                    self.git(path, 'reset', '-q', '--hard', 'HEAD~1')
                    self.stays(path, 'dropped: mine.txt)')
                    self.git(path, 'reflog', 'expire', '--expire=now', '--all')
                # An emptied reflog names nothing: git has let go of the commits too. A missing one says nothing.
                log = self.git(path, 'rev-parse', '--path-format=absolute', '--git-path', 'logs/HEAD')
                self.assertEqual(os.path.getsize(log), 0)
                os.unlink(log)
                self.stays(path, 'no reflog of HEAD')
                self.write(log, 'no reflog line\n')
                self.stays(path, 'could not read: a reflog', code=1)
                self.write(log, '')
                self.goes(path)
        path = self.clone('branch-log')                 # in a clone every branch's own reflog counts too
        self.git(path, 'checkout', '-q', '-b', 'side')
        self.commit(path, 'aside.txt')
        self.git(path, 'reset', '-q', '--hard', 'main')
        self.git(path, 'reflog', 'expire', '--expire=now', '--expire-unreachable=now', 'HEAD')
        self.stays(path, 'only a reflog has')

        # A reflog names a commit that is not found. Nothing tells whether it is gone or only out of sight.
        for make in (self.clone, self.worktree):
            with self.subTest(make.__name__, lost='gone from the repository'):
                name = f'{make.__name__}-gone'
                path = make(name, **({'branch': name} if make == self.worktree else {}))
                self.commit(path, 'dropped.txt')
                lost = self.git(path, 'rev-parse', 'HEAD')
                self.git(path, 'reset', '-q', '--hard', 'HEAD~1')
                store = self.git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
                os.unlink(os.path.join(store, 'objects', lost[:2], lost[2:]))
                self.stays(path, f'could not read: commit {lost}, which its reflog names, is not found', code=1)

    def test_another_repository_in_its_place_while_its_reflog_is_checked(self):
        """Another clone answers for a moment, or from then on. It has everything but the dropped commit."""
        local, judge = tool.git_objects.Local, tool.Run.judge
        missing, only = ('which its reflog names, is not found', 1), ('a commit that only a reflog has', 0)
        cases = [
            (self.worktree, 'main/.git', '_look_up', True, missing),
            (self.worktree, 'main', '_look_up', True, missing),
            (self.worktree, '.git', '_look_up', True, only),
            (self.worktree, '.git', 'with_tips', True, missing),
            (self.worktree, '.git', 'with_tips', False, missing),
            (self.clone, '.git', '_look_up', True, missing),
            (self.clone, '.git', 'with_tips', True, missing),
            (self.clone, '.git', 'with_tips', False, missing),
            (self.clone, '.', '_look_up', True, missing),
            (self.clone, '.', 'with_tips', True, missing),
            # The questions after that one: git fails, or a file is missing, which proves nothing.
            *((make, place, asked, True, answer)
              for make, place in ((self.worktree, 'main/.git'), (self.worktree, '.git'), (self.clone, '.'))
              for asked, answer in (('rev-list', ('could not read: git rev-list: ', 1)),
                                    ('changed_files', ('could not read: git log: ', 1)),
                                    ('lines_of', ('could not read: git cat-file: ', 1) if '/' in place else only))),
        ]
        for number, (make, place, asked, back, answer) in enumerate(cases):
            with self.subTest(make.__name__, place=place, asked=asked, back=back):
                name = f'swap-{number}'
                other, used, aside = (self.at('home', f'{what}-{number}') for what in ('other', 'used', 'aside'))
                path = make(name, **({'branch': name} if make == self.worktree else {}))
                self.git(self.top, 'clone', '-q', self.url(), other)
                self.git(other, 'fetch', '-q', path, 'refs/heads/*:refs/remotes/all/*')   # every branch tip
                self.git(path, 'checkout', '-q', '--detach')                 # no branch's reflog has the commit
                here, there = os.path.normpath(os.path.join(path, place)), os.path.normpath(os.path.join(other, place))
                if place.startswith('main'):
                    here, there = self.at('home', place), other + place[len('main'):]
                elif make == self.worktree:
                    there = self.write(self.at('home', f'link-{number}'), f'gitdir: {other}/.git\n')
                holder, patched = (local, asked) if hasattr(local, asked) else (tool, asked)
                if asked == 'rev-list':
                    patched = 'run_git'
                real, swaps = getattr(holder, patched), []

                def judged(run, checkout, borrowed):
                    run.local.objects(path)                                  # as for a sibling before it
                    self.commit(path, 'dropped.txt')
                    self.git(path, 'reset', '-q', '--hard', 'HEAD~1')
                    judge(run, checkout, borrowed)

                def swapped(*args, **options):
                    if swaps or asked == 'rev-list' and (args[1] != asked or '--max-count=1' in args):
                        return real(*args, **options)
                    swaps.append(args)
                    os.rename(here, aside)
                    os.rename(there, here)
                    try:
                        return real(*args, **options)
                    finally:
                        if back:
                            os.rename(here, used)
                            os.rename(aside, here)
                try:
                    with mock.patch.object(tool.Run, 'judge', judged), mock.patch.object(holder, patched, swapped):
                        self.stays(path, *answer)
                    self.assertEqual(len(swaps), 1)
                finally:
                    shutil.rmtree(path, ignore_errors=True)

    def test_an_earlier_drop_does_not_widen_a_later_drops_history(self):
        for earlier in ('on\n', 'on\nextra\n'):
            with self.subTest(earlier):
                self.stays(self.drops(f'drops-{len(earlier)}', earlier), 'mode: mode)')

    def test_what_is_inside_a_checkout_is_told_without_reading_a_file_of_it(self):
        path, outside = self.clone(), self.at('outside')
        inside = os.path.join(path, 'node_modules')
        for number in range(20):
            self.write(os.path.join(inside, 'x', f'{number}.js'), 'x')
        os.makedirs(os.path.join(outside, '.git'))
        os.symlink(outside, os.path.join(inside, 'link'))       # never entered: it would keep the checkout
        real, read = os.lstat, []

        def lstat(name, **changed):
            read.append(os.path.relpath(name, path))
            st = real(name)
            return mock.Mock(st_mode=st.st_mode, st_dev=changed.get(read[-1], st.st_dev),
                             st_file_attributes=0x400 if read[-1] == changed.get('junction') else 0)
        with mock.patch.object(tool.os, 'lstat', lstat):
            tool.nothing_inside(path)
        self.assertEqual(sorted(read), ['.', 'node_modules', os.path.join('node_modules', 'x')])
        with mock.patch.object(tool.os, 'lstat', lambda name: lstat(name, node_modules=-1)):
            with self.assertRaisesRegex(tool.Keep, 'another disk is mounted inside'):
                tool.nothing_inside(path)
        for make in (lambda git: os.makedirs(git), lambda git: self.write(git, 'gitdir: ../../.git/modules/x')):
            nested = os.path.join(inside, 'x', '.git')          # a clone's folder, a submodule's file
            make(nested)
            self.kept(path, 'another git folder inside')
            with mock.patch.object(tool.os, 'lstat', lambda name: lstat(name, junction='node_modules')):
                tool.nothing_inside(path)                       # a junction is not entered either
            shutil.rmtree(nested) if os.path.isdir(nested) else os.unlink(nested)

    def test_an_entry_whose_type_cannot_be_read_keeps_the_checkout(self):
        path, scandir = self.clone(), os.scandir
        lost = os.path.join(path, 'node_modules', 'lost')

        def refused(**_):
            raise PermissionError(13, 'Permission denied', lost)
        # A file system that lists no types: the answer is an error, or "nothing" for an entry that is gone.
        for answer, why in ((refused, 'Permission denied'), (lambda **_: False, 'No such file')):
            entry = mock.Mock(path=lost, is_file=answer, is_dir=answer, is_symlink=answer)
            entry.name = 'lost'

            def listing(top):
                return contextlib.nullcontext([entry]) if top == os.path.dirname(lost) else scandir(top)
            os.makedirs(os.path.dirname(lost), exist_ok=True)
            with self.subTest(why), mock.patch.object(tool.os, 'scandir', listing):
                self.kept(path, why, code=1)

    def test_the_first_look_by_itself_names_what_keeps_a_checkout(self):
        # A dry run renames nothing, so the second look cannot stand in for a check the first one lost.
        for name, change, why in (
            ('KEEP', lambda top: self.write(os.path.join(top, 'KEEP'), ''), 'a KEEP file'),
            ('merge', lambda top: self.write(os.path.join(top, '.git', 'MERGE_HEAD'), ''), 'an unfinished git'),
            ('modules', lambda top: os.mkdir(os.path.join(top, '.git', 'modules')), 'it has submodules'),
            ('elsewhere', lambda top: self.git(top, 'config', 'core.worktree', self.at('seed')), 'git names another'),
            ('unborn', lambda top: self.git(top, 'symbolic-ref', 'HEAD', 'refs/heads/unborn'), 'HEAD has no commit'),
            ('changed', lambda top: self.write(os.path.join(top, 'a.txt'), 'mine'), 'uncommitted or untracked'),
            ('link', lambda top: (os.rename(os.path.join(top, '.git'), self.at('moved')),
                                  os.symlink(self.at('moved'), os.path.join(top, '.git'))), 'its .git is a link'),
        ):
            with self.subTest(name):
                path = self.clone(name)
                change(path)
                code, text = self.event(really=False, path=[path])
                self.assertEqual(code, 0, text)
                self.assertIn(f'kept {path}: {why}', text)
                self.assertIn('total: would delete 0, kept 1', text)

    def test_a_changed_an_untracked_and_a_precious_ignored_file(self):
        for name, why in (('a.txt', 'uncommitted'), ('new.txt', 'uncommitted or untracked'), ('.env', 'only here')):
            with self.subTest(name):
                path = self.clone(name)
                self.write(os.path.join(path, name), 'mine')
                self.kept(path, why)
        # Precious ignored file inside a tracked directory whose name is in REGENERABLE (#2081).
        path = self.clone('tracked-build')
        self.commit(path, os.path.join('scripts', 'build', 'run.sh'))
        self.git(path, 'push', '-q', 'origin', 'HEAD:main')
        self.write(os.path.join(path, 'scripts', 'build', '.env'), 'SECRET=1')
        self.kept(path, 'only here')

    def test_a_stash_entry(self):
        for make in (self.clone, self.worktree):
            with self.subTest(make.__name__):
                path = make()
                self.write(os.path.join(path, 'a.txt'), 'mine')
                self.git(path, 'stash')
                self.kept(path, 'stash entries')
        # Clone with refs/stash whose stash reflog is missing or expired must stay (#2080).
        path = self.clone('reflogless-stash')
        self.write(os.path.join(path, 'a.txt'), 'mine')
        self.git(path, 'stash')
        self.git(path, 'reflog', 'expire', '--expire=now', '--all')
        stash_log = os.path.join(path, '.git', 'logs', 'refs', 'stash')
        if os.path.exists(stash_log):
            os.unlink(stash_log)
        self.assertTrue(self.git(path, 'for-each-ref', 'refs/stash'))
        self.assertEqual(self.git(path, 'log', '-g', '--format=%gs', 'refs/stash', '--'), '')
        self.kept(path, 'stash entries')
        # Worktree with reflog-less refs/stash must keep its branch's worktree via the log -1 fallback,
        # while a worktree on another branch can still go (#2089 follow-up).
        main = self.at('home', 'main')
        wt = os.path.join(self.root, 'tree')
        other = self.worktree('other-wt', branch='other-branch')
        self.git(main, 'reflog', 'expire', '--expire=now', '--all')
        main_stash_log = os.path.join(main, '.git', 'logs', 'refs', 'stash')
        if os.path.exists(main_stash_log):
            os.unlink(main_stash_log)
        self.assertTrue(self.git(wt, 'for-each-ref', 'refs/stash'))
        self.assertEqual(self.git(wt, 'log', '-g', '--format=%gs', 'refs/stash', '--'), '')
        self.kept(wt, 'stash entries made on work')
        self.assertFalse(os.path.exists(other))

    def test_no_thread_known_it_goes_only_when_github_says_its_pull_request_ended(self):
        path = self.clone(thread=False)
        self.kept(path, 'no T3 thread knows it, and it has no branch with an origin on GitHub')
        head = self.git(path, 'rev-parse', 'HEAD')
        self.github(path, [])
        self.kept(path, 'no ended pull request of its branch has its HEAD')
        self.github(path, [{'number': 7, 'state': 'closed', 'head': {'sha': head}},
                           {'number': 8, 'state': 'open', 'head': {'sha': head}}])
        self.kept(path, 'an open pull request has its branch (#8)')
        self.github(path, [{'number': 7, 'state': 'closed', 'head': {'sha': '0' * 40}}])
        self.kept(path, 'no ended pull request of its branch has its HEAD')
        self.github(path, [{'number': 7, 'state': 'closed', 'head': {'sha': head}}])
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        self.assertIn('pull request #7 ended', text)
        with open(self.at('gh.log'), encoding='utf-8') as f:
            self.assertIn('repos/o/r/pulls -f state=all -f head=o:main', f.read())

    def test_a_thread_decides_when_it_is_known(self):
        ago = {'live': None, 'one minute': self.now - 60, 'three days': self.now - 3 * DAY}
        for name, ended in ago.items():
            self.thread(self.clone(name, thread=False), ended)
        self.thread(self.clone('works'), self.now - 3 * DAY, run='running')
        self.thread(self.clone('ran late'), self.now - 3 * DAY, ran=self.now - DAY)
        self.thread(os.path.dirname(self.clone('scratch/clone')))       # a clone in a live thread's scratch folder
        # Subagents: an unsettled or pinned subagent never inherits its settled parent (#2082).
        parent = self.thread(self.clone('parent'), self.now - 3 * DAY)
        sub = {'parentThreadId': parent, 'relationshipToParent': 'subagent'}
        self.thread(self.clone('sub-done'), None, lineage=sub)
        self.thread(self.clone('sub-active'), None, lineage=sub, settledOverride='active')
        self.thread(self.clone('sub-pinned'), None, lineage=sub, pinnedAt=stamp(self.now - 5 * DAY))
        # Enabled scheduled task keeps a settled thread; a nested T3 project folder keeps its checkouts.
        sched = self.thread(self.clone('scheduled'), self.now - 3 * DAY)
        nested_proj = self.clone('proj/sub')
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('INSERT INTO scheduled_tasks VALUES (?, 1)', (sched,))
            db.execute('INSERT INTO projection_projects VALUES (?, NULL)', (os.path.dirname(nested_proj),))
        code, text = self.run_tool()
        self.assertTrue(os.path.isdir(nested_proj), text)
        self.assertEqual(sorted(os.listdir(self.root)),
                         ['live', 'proj', 'scheduled', 'scratch', 'sub-active', 'sub-pinned', 'works'], text)
        self.assertEqual((code, text.count('has not ended')), (0, 6), text)

    def test_v1_database_checks_settlement_and_live_runs(self):
        # Legacy V1 projection_threads must check settled_override, unsettled_at and active sessions/turns (#2082).
        v1 = self.at('home', '.t3', 'userdata', 'legacy.sqlite')
        old, recent = stamp(self.now - 3 * DAY), stamp(self.now - DAY)
        paths = {k: self.clone(k) for k in ('v1-done', 'v1-active', 'v1-reopened', 'v1-session', 'v1-turn')}
        with contextlib.closing(sqlite3.connect(v1)) as db, db:
            db.execute('CREATE TABLE projection_threads (thread_id, worktree_path, archived_at, deleted_at, '
                       'settled_override, settled_at, unsettled_at, updated_at)')
            db.execute('CREATE TABLE projection_thread_sessions (thread_id, status, active_turn_id, updated_at)')
            db.execute('CREATE TABLE projection_turns (thread_id, state, requested_at, completed_at)')
            db.executemany('INSERT INTO projection_threads VALUES (?, ?, NULL, NULL, ?, ?, ?, ?)', [
                ('t-done', paths['v1-done'], 'settled', old, None, old),
                ('t-active', paths['v1-active'], 'active', old, None, old),
                ('t-reopened', paths['v1-reopened'], 'settled', old, recent, old),
                ('t-session', paths['v1-session'], 'settled', old, None, old),
                ('t-turn', paths['v1-turn'], 'settled', old, None, old),
            ])
            db.executemany('INSERT INTO projection_thread_sessions VALUES (?, ?, ?, ?)', [
                ('t-done', 'ready', None, old),
                ('t-session', 'running', None, old),
            ])
            db.execute('INSERT INTO projection_turns VALUES (?, ?, ?, ?)', ('t-turn', 'running', old, None))
        self.section['t3Databases'] = [v1]
        code, text = self.run_tool()
        self.assertEqual((code, sorted(os.listdir(self.root))),
                         (0, ['v1-active', 'v1-reopened', 'v1-session', 'v1-turn']), text)

    def test_frozen_v1_state_beside_statev2_and_missing_statev2(self):
        # Frozen V1 state.sqlite beside statev2.sqlite must not pin checkouts, and missing statev2.sqlite must fail
        # closed instead of reading leftover state.sqlite as "no thread known" (#2078).
        frozen = self.at('home', '.t3', 'userdata', 'state.sqlite')
        first = self.clone('upgraded')
        self.thread(first, self.now - 3 * DAY)
        with contextlib.closing(sqlite3.connect(frozen)) as db, db:
            db.execute('CREATE TABLE projection_threads (thread_id, worktree_path, archived_at, deleted_at, '
                       'settled_override, settled_at, updated_at)')
            db.execute('CREATE TABLE projection_projects (workspace_root, deleted_at)')
            db.execute('INSERT INTO projection_threads VALUES (?, ?, NULL, NULL, NULL, NULL, ?)',
                       ('old-t', first, stamp(self.now - 9 * DAY)))
            db.execute('INSERT INTO projection_projects VALUES (?, NULL)', (first,))
        # Default t3Databases ignores frozen state.sqlite and deletes the settled V2 checkout.
        code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(first)), (0, False), text)
        # Even a legacy state*.sqlite glob ignores frozen state.sqlite when statev2.sqlite sits beside it.
        second = self.clone('legacy-glob')
        self.thread(second, self.now - 3 * DAY)
        with contextlib.closing(sqlite3.connect(frozen)) as db, db:
            db.execute('INSERT INTO projection_threads VALUES (?, ?, NULL, NULL, NULL, NULL, ?)',
                       ('old-t2', second, stamp(self.now - 9 * DAY)))
        self.section['t3Databases'] = ['~/.t3/userdata/state*.sqlite']
        code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(second)), (0, False), text)
        # Missing statev2.sqlite with stale state.sqlite left behind must fail closed (Unreadable, exit 1).
        del self.section['t3Databases']
        os.unlink(self.database)
        third = self.clone('v2-missing', thread=False)
        self.kept(third, 'no T3 database', code=1)

    def test_a_clone_others_need(self):
        lender, borrower = self.clone('lender'), os.path.join(self.root, 'borrower')
        self.git(self.top, 'clone', '-q', '--reference', lender, self.url(), borrower)
        self.write(os.path.join(borrower, 'new.txt'), 'mine')
        self.kept(lender, 'borrows its objects')
        with self.subTest('excluded borrower'):
            self.section['roots'][0]['match'] = ['lender']
            self.stays(lender, 'borrows its objects')
            self.assertEqual(self.git(borrower, 'rev-parse', '--verify', 'HEAD^{commit}'),
                             self.git(lender, 'rev-parse', 'HEAD'))
        self.section['roots'][0]['depth'] = 2
        outer = self.clone('outer')
        for case in ('nested', 'separate', 'quoted', 'info', 'subtree', 'root', 'bare'):
            with self.subTest(case):
                lender = self.clone('lender-' + case)
                self.section['roots'][0]['match'] = [os.path.basename(lender)]
                base = outer if case == 'nested' else self.root
                other = os.path.join(base, case)
                extra = ['--separate-git-dir', self.at('store')] if case == 'separate' else []
                if case == 'bare':
                    extra = ['--bare']
                self.git(self.top, 'clone', '-q', '--shared', *extra, lender, other)
                info = os.path.join(other, '.git', 'objects', 'info')
                if case == 'quoted':
                    quoted = json.dumps(os.path.join(lender, '.git', 'objects'))
                    self.write(os.path.join(info, 'alternates'), quoted + '\n')
                blocked = None
                if case in ('subtree', 'root'):
                    blocked = self.at('hidden') if case == 'root' else os.path.join(self.root, 'hidden')
                    os.mkdir(blocked)
                    parent = blocked
                    if case == 'root':
                        parent = os.path.join(blocked, 'agents')
                        os.mkdir(parent)
                        self.section['roots'].append({'path': parent})
                    os.rename(other, os.path.join(parent, case))
                    other = os.path.join(parent, case)
                elif case == 'info':
                    blocked = info
                self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
                if blocked:
                    os.chmod(blocked, 0)
                try:
                    code, text = self.event(path=[lender])
                finally:
                    if blocked:
                        os.chmod(blocked, 0o700)
                self.assertEqual((code, os.path.isdir(lender)), (int(bool(blocked)), True), text)
                self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
        with self.subTest('the configured root itself borrows'):
            lender, other = self.clone('lender-at-root'), self.at('other')
            self.git(self.top, 'clone', '-q', '--shared', lender, other)
            self.section['roots'][0]['match'] = ['lender-at-root']
            self.section['roots'].append({'path': other, 'match': ['never']})
            self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
            self.stays(lender, 'borrows its objects')
            self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
            self.section['roots'].pop()
        # A nested repository is visible to the dependency walk only.
        child = self.clone('outer/child')
        self.section['roots'][0]['match'] = ['child']
        self.assertIn('total: deleted 0, kept 0', self.event(path=[child])[1])
        self.assertTrue(os.path.isdir(child))
        del self.section['roots'][0]['match']
        owner = self.clone('owner')
        tree = self.at('home', 'elsewhere')
        self.git(owner, 'worktree', 'add', '-q', '--detach', tree)
        self.stays(owner, 'a worktree hangs off it')
        self.commit(tree, 'private')
        self.git(tree, 'reset', '-q', '--hard', 'HEAD~1')
        shutil.rmtree(tree)
        self.stays(owner, 'a worktree hangs off it')

        for case in ('embedded', 'worktree', 'admin', 'linked-first', 'linked-last'):
            with self.subTest(case):
                self.root = self.at('home', case)
                os.mkdir(self.root)
                self.section['roots'] = [{'path': self.root, 'match': ['target']}]
                target = self.worktree('target') if case == 'worktree' else self.clone('target')
                store = os.path.join(target, 'node_modules', 'cache', 'store')
                other = os.path.join(self.root, 'other')
                if case == 'embedded':
                    other = store
                    self.git(self.top, 'clone', '-q', '--bare', self.url(), other)
                elif case in ('worktree', 'admin'):
                    if case == 'admin':
                        store = os.path.join(target, '.git', 'extra', 'store')
                    os.makedirs(os.path.dirname(store))
                    self.git(self.top, 'clone', '-q', '--separate-git-dir', store, self.url(), other)
                    self.commit(other, 'private')
                else:
                    sibling = self.at('home', case + '-root')
                    other = os.path.join(sibling, 'other')
                    self.section['roots'].insert(int(case == 'linked-last'), {'path': sibling})
                    self.git(self.top, 'clone', '-q', '--shared', target, other)
                    objects = os.path.join(other, '.git', 'objects')
                    shutil.rmtree(objects)
                    os.symlink(os.path.join(target, '.git', 'objects'), objects)
                self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
                dry = self.event(False, path=[target])[1]
                _, text = self.event(path=[target])
                self.assertNotIn(f'would delete {target}', dry)
                self.assertTrue(os.path.isdir(target), text)
                self.git(other, 'cat-file', '-e', 'HEAD^{commit}')

    def test_what_is_only_on_this_machine_or_cannot_be_asked(self):
        near = self.clone('near')
        self.git(near, 'remote', 'set-url', 'origin', self.hub)
        self.kept(near, 'origin is on this machine')
        shutil.rmtree(near)
        far = self.clone('far')
        shutil.move(self.hub, self.hub + '.away')
        self.kept(far, 'could not read', code=1)
        self.write(os.path.join(far, 'new.txt'), 'mine')        # a reason of its own needs no answer: no failure
        self.kept(far, 'uncommitted or untracked')

    def test_a_checkout_a_process_works_in(self):
        path = self.clone()
        sleeper = subprocess.Popen(['sleep', '60'], cwd=path)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        self.kept(path, 'a process works in it')

    def test_a_checkout_a_process_has_a_file_of_open_mapped_or_running(self):
        """Its working folder is elsewhere: a virtual machine with its disk image in the checkout, say."""
        path, program = self.clone(), shutil.which('sleep')
        self.write(os.path.join(path, '.git', 'info', 'exclude'), 'build/\n')
        image = self.write(os.path.join(path, 'build', 'disk.img'), 'x' * 5000)
        shutil.copy(program, os.path.join(path, 'build', 'sleep'))
        # Mapped with the file closed again: Python's own mmap would keep it open.
        hold = 'import ctypes, sys, time; f = open(sys.argv[1]); c = ctypes.CDLL(None); c.mmap.restype = ctypes.c_void_p\n' \
               'c.mmap(None, ctypes.c_size_t(4096), 1, 2, f.fileno(), ctypes.c_long(0)); f.close()\n' \
               'print("ready", flush=True); time.sleep(60)'
        for how, argv in (('open', [sys.executable, '-c', 'import sys, time; f = open(sys.argv[1]); print("ready", '
                                                          'flush=True); time.sleep(60)', image]),
                          ('mapped', [sys.executable, '-c', hold, image]),
                          ('running', [os.path.join(path, 'build', 'sleep'), '60'])):
            with self.subTest(how):
                process = subprocess.Popen(argv, cwd=self.top, stdout=subprocess.PIPE, text=True)
                try:
                    if how != 'running':
                        self.assertEqual(process.stdout.readline(), 'ready\n')
                    self.kept(path, f'a process uses it (pid {process.pid}: build/')
                finally:
                    process.kill()
                    process.wait()
                    process.stdout.close()
        self.goes(path)

    def test_what_lsof_says_on_macos(self):
        path, answers = '/Users/me/agents/Caf\u00e9', []
        real = path.lower()

        def lsof(argv, **more):
            self.assertEqual(argv, ['/usr/sbin/lsof', '-w', '-n', '-P', '-Fpfn'])     # every file, in one call
            return subprocess.CompletedProcess(argv, 1, answers.pop().encode(), b'')
        rest = 'p7\nfcwd\nn/\nftxt\nn/bin/sleep\n'
        with mock.patch.object(tool.sys, 'platform', 'darwin'), mock.patch.object(tool.subprocess, 'run', lsof):
            for name, says in ((f'{path}/disk.img', 'uses it (pid 9: disk.img)'), (path, 'works in it (pid 9)'),
                               ('/Users/me/agents/Caf\\xc3\\xa9/a', 'uses it (pid 9: a)')):       # outside a UTF-8 locale
                answers.append(f'{rest}p9\nf12u\nn{name}\n')
                with self.subTest(name), self.assertRaises(tool.Keep) as caught:
                    tool.used_by(real, tool.in_use())
                self.assertIn(says, str(caught.exception))
            answers.append(f'{rest}p9\nf12u\nn{path}-other/a\nf13u\nnlocalhost:80\n')
            tool.used_by(real, tool.in_use())
            answers.append('')
            with self.assertRaisesRegex(tool.Unreadable, 'lsof named no process'):
                tool.in_use()

    def test_check_reads_the_settings_and_the_threads_and_looks_at_no_checkout(self):
        self.clone()
        self.settings()
        err = io.StringIO()
        with mock.patch.object(tool.Run, 'checkouts', side_effect=AssertionError('a scan')), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(err):
            check = ['check', '--config', self.at('machine.json')]
            self.assertEqual(tool.main(check), 0)
            self.assertIn('1 roots, 1 folders', out.getvalue())
            self.section['roots'] += [{'path': '~/file/one'}, {'path': '~/file/two'}]
            self.write(self.at('home', 'file'), 'no folder')
            self.settings_file()
            self.assertEqual(tool.main(check), 2)
            self.assertEqual(tool.main([*check, '--allow-shut-roots']), 0)
            for name in ('one', 'two'):
                self.assertRegex(out.getvalue(), f'root may not be opened, .*{self.at("home", "file", name)}')
            self.write(self.database, 'no database')
            self.assertEqual(tool.main(check), 2)
            self.section['roots'] = []
            self.settings_file()
            self.assertEqual(tool.main(check), 2)
        self.assertRegex(err.getvalue(), r'T3 database .*\n.*must name at least one folder')
        self.assertFalse(os.path.exists(self.at('home', '.local')))

    def test_everything_when_the_threads_cannot_be_read(self):
        path = self.clone()
        self.write(self.database, 'no database')
        self.kept(path, 'every checkout kept', code=1)
        os.unlink(self.database)
        self.kept(path, 'no T3 database', code=1)


class Roots(Case):
    def test_nothing_outside_a_root_is_deleted(self):
        outside = self.at('home', 'outside')
        self.git(self.top, 'clone', '-q', self.url(), outside)
        os.symlink(outside, os.path.join(self.root, 'link'))
        self.assertEqual(self.run_tool(), (0, 'total: deleted 0, kept 0'))
        run = tool.Run(self.settings(), True, print, self.now)
        for path, why in ((outside, 'outside'), (self.root, 'outside'), (os.path.join(self.root, 'link'), 'link'),
                          (os.path.join(self.root, '..', 'outside'), 'outside')):
            with self.subTest(path), self.assertRaisesRegex(tool.Keep, why):
                run.delete(tool.Checkout(path, self.root))
        self.assertTrue(os.path.isfile(os.path.join(outside, 'a.txt')))

    def test_match_takes_only_those_names_and_never_widens_a_root(self):
        main, mine = self.clone('main'), self.clone('wt-1')
        self.section['roots'] = [{'path': '~/agents', 'depth': 1, 'match': ['WT-*', 'wt-2*']}]   # case counts
        self.assertEqual(self.run_tool(), (0, 'total: deleted 0, kept 0'))
        self.section['roots'][0]['match'].append('wt-*')
        code, text = self.run_tool()
        self.assertEqual((code, sorted(os.listdir(self.root))), (0, ['main']), text)
        self.assertIn(f'deleted {mine}', text)
        with self.assertRaisesRegex(tool.Keep, 'matches no "match" pattern'):
            tool.Run(self.settings(), True, print, self.now).delete(tool.Checkout(main, self.root))
        # Empty, blank, a path, not a list, a misspelled key: the whole run is refused, nothing is deleted.
        for bad in ({'match': []}, {'match': ['']}, {'match': ['~/agents/wt-*']}, {'match': 'wt-*'},
                    {'match': None}, {'matches': ['wt-*']}):
            self.section['roots'] = [{'path': '~/agents', **bad}]
            with self.subTest(bad), self.assertRaises(tool.Refused):
                self.settings()
        self.assertTrue(os.path.isfile(os.path.join(main, 'a.txt')))

    def test_overlapping_roots_keep_the_deepest_borrower_search_and_their_own_limits(self):
        path = self.clone()
        nested = os.path.join(self.root, 'nested')
        borrower = os.path.join(nested, 'sub', 'excluded')
        self.git(self.top, 'clone', '-q', '--shared', path, borrower)
        alias = self.at('alias')
        os.symlink(nested, alias)
        self.section['roots'] = [{'path': self.root, 'depth': 1}, {'path': alias, 'depth': 2, 'match': ['never']}]
        for _ in range(2):
            self.stays(path, 'borrows its objects')
            self.git(borrower, 'cat-file', '-e', 'HEAD^{commit}')
            self.assertIn('total: deleted 0, kept 0', self.event(path=[borrower])[1])
            self.section['roots'].reverse()
        self.section['roots'].append({'path': path})
        self.stays(path, 'holds a configured root')

    def test_a_root_that_holds_the_home_folder_or_is_not_absolute_is_refused(self):
        for path in ('/', '~', self.top, 'agents'):
            self.section['roots'] = [{'path': path}]
            with self.subTest(path), self.assertRaises(tool.Refused):
                self.settings()

    def test_a_windows_drive_seen_from_wsl_is_refused(self):
        with mock.patch.object(tool, 'mounts', return_value=[('/', 'ext4'), (self.root, '9p')]), \
                mock.patch.object(tool.os, 'uname', return_value=mock.Mock(release='6-Microsoft-standard-WSL2')), \
                self.assertRaisesRegex(tool.Refused, 'Windows drive'):
            self.settings()

    def test_a_root_that_is_not_there_is_named_and_the_others_still_run(self):
        path = self.clone()
        self.section['roots'].insert(0, {'path': '~/gone'})
        code, text = self.run_tool()
        self.assertIn('root not there, skipped', text)
        self.assertEqual((code, os.path.exists(path)), (0, False))


class Stops(Case):
    def interrupt(self, path, checked):
        stop = mock.patch.object(tool, 'remove_tree') if checked else mock.patch.object(tool.Run, 'finish_one')
        with stop as interrupted, self.assertRaises(KeyboardInterrupt):
            interrupted.side_effect = KeyboardInterrupt
            self.event(path=[path])
        half = os.path.join(os.path.dirname(path), tool.DELETING + os.path.basename(path))
        record = tool.Run(self.settings(), True, self.lines.append).record(half)
        with open(record, encoding='utf-8') as f:
            self.assertIs(json.load(f)['checked'], checked)
        return half, record

    def test_a_borrower_appearing_during_a_delete_keeps_its_object_store(self):
        for stage in ('judge', 'checked', 'before', 'after', 'original', 'checked-original', 'bare', 'separate',
                      'store', 'info', 'alternates', 'new-alternates', 'gitfile', 'common'):
            with self.subTest(stage):
                self.root = self.at('home', stage)
                os.mkdir(self.root)
                self.section.update(roots=[{'path': self.root}], stateDir=self.at('state-' + stage))
                self.late_borrower(stage)

    def late_borrower(self, stage):
        path, other = self.clone(stage), os.path.join(self.root, 'uses-' + stage)
        judge, write = tool.Run.judge, tool.write_json

        def borrow(source):
            self.git(self.top, 'clone', '-q', '--shared', source, other)

        def late(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            if stage == 'judge':
                borrow(path)

        def mark(record, entry):
            write(record, entry)
            if stage == 'checked' and entry['checked']:
                borrow(entry['gone'])

        if stage in ('judge', 'checked'):
            with mock.patch.object(tool.Run, 'judge', late), mock.patch.object(tool, 'write_json', mark):
                code, text = self.event(path=[path])
        elif stage in ('store', 'info', 'alternates', 'new-alternates', 'gitfile', 'common'):
            half, record = self.interrupt(path, True)
            admin = self.at(stage + '-admin') if stage == 'gitfile' else os.path.join(other, '.git')
            extra = ['--separate-git-dir', admin] if stage == 'gitfile' else []
            self.git(self.top, 'clone', '-q', *extra, self.url(), other)
            objects = os.path.join(admin, 'objects')
            info = os.path.join(objects, 'info')
            if stage == 'info':
                shutil.rmtree(info)
            elif stage == 'alternates':
                self.write(os.path.join(info, 'alternates'), os.path.join(self.hub, 'objects') + '\n')
            read = tool.alternates

            def change(store):
                yield from read(store)
                if store != objects:
                    return
                moved = os.path.join(half, '.git')
                if stage == 'gitfile':
                    self.write(os.path.join(other, '.git'), f'gitdir: {moved}\n')
                elif stage == 'common':
                    self.write(os.path.join(admin, 'commondir'), moved + '\n')
                else:
                    if stage == 'store':
                        os.rename(objects, self.at('saved-objects'))
                    self.write(os.path.join(info, 'alternates'), os.path.join(moved, 'objects') + '\n')
                self.git(other, 'cat-file', '-e', 'HEAD^{commit}')

            with mock.patch.object(tool, 'alternates', change):
                code, text = self.event(thread=['unrelated'])
            self.assertTrue(os.path.isfile(record), text)
        else:
            half, _ = self.interrupt(path, stage not in ('before', 'original'))
            if stage == 'bare':
                self.git(self.top, 'clone', '-q', '--bare', '--shared', half, other)
            elif stage == 'separate':
                store = os.path.join(half, 'node_modules', 'store')
                os.makedirs(os.path.dirname(store))
                self.git(self.top, 'clone', '-q', '--separate-git-dir', store, self.url(), other)
                self.commit(other, 'private')
            else:
                borrow(half)
            if stage.endswith('original'):
                self.write(
                    os.path.join(other, '.git', 'objects', 'info', 'alternates'),
                    os.path.join(path, '.git', 'objects') + '\n',
                )
            code, text = self.event(thread=['unrelated'])
        restored = stage in ('judge', 'original')
        self.assertEqual((code, os.path.isdir(path)), (int(not restored), restored), text)
        if stage == 'checked-original':
            self.assertTrue(os.path.isdir(half), text)
        else:
            self.git(other, 'cat-file', '-e', 'HEAD^{commit}')

    def test_a_missing_root_must_stay_absent_until_the_dependency_check_finishes(self):
        for replay in (False, True):
            for stage in ('before', 'during', 'unreadable', 'absent'):
                with self.subTest(stage=stage, replay=replay):
                    self.missing_root(stage, replay)

    def missing_root(self, stage, replay):
        name = f'{stage}-{replay}'
        self.root = self.at('home', name)
        os.mkdir(self.root)
        missing = self.at(name, 'missing')
        other = os.path.join(missing, 'excluded')
        self.section.update(
            roots=[{'path': self.root}, {'path': missing, 'match': ['never'], 'depth': 1}],
            stateDir=self.at('state-' + name),
        )
        path = self.clone(name)
        lender, record = self.interrupt(path, True) if replay else (path, None)
        settings = self.settings()
        lines = []
        pick = tool.picker(paths=[path])
        follow = tool.Dependencies.follow
        scans = 0

        def borrow():
            self.git(self.top, 'clone', '-q', '--shared', lender, other)
            self.git(other, 'cat-file', '-e', 'HEAD^{commit}')

        def late(inventory, original):
            nonlocal scans
            scans += 1
            follow(inventory, original)
            # After discovery, before verification of the fresh inventory used to act.
            if stage == 'during' and scans == (1 if replay else 2):
                borrow()

        if stage == 'before':
            borrow()
            if not replay:
                dry = tool.Run(settings, False, lines.append, self.now)
                self.assertEqual((dry.whole(pick), dry.deleted), (1, 0), lines)
        if stage == 'unreadable':
            os.symlink(self.at(name), self.at(name))  # lstat of the configured root now fails with ELOOP
        with mock.patch.object(tool.Dependencies, 'follow', late):
            code = tool.Run(settings, True, lines.append, self.now).whole(pick)
        if stage == 'absent':
            self.assertEqual((code, os.path.exists(lender)), (0, False), lines)
        else:
            self.assertEqual((code, os.path.isdir(lender)), (1, True), lines)
            if stage != 'unreadable':
                self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
            if replay:
                self.assertTrue(os.path.isfile(record), lines)

    def test_what_others_do_in_the_root_during_the_scan_stops_no_checkout(self):
        """#3438: a busy host saves files, adds and removes checkouts in the root all the time."""
        follow = tool.Dependencies.follow
        for stage in ('file', 'folder', 'removed', 'borrower', 'deep-borrower', 'inside'):
            with self.subTest(stage):
                self.root = self.at('home', 'busy-' + stage)
                os.mkdir(self.root)
                self.section.update(roots=[{'path': self.root}], stateDir=self.at('state-busy-' + stage))
                path, other = self.clone(stage), self.clone('other', thread=False)
                scans = []

                def late(inventory, original):
                    follow(inventory, original)
                    scans.append(1)
                    name = os.path.join(self.root, f'late-{len(scans)}')
                    if stage == 'file':
                        self.write(name, 'x')               # in every scan, also the one right before the rename
                    elif stage == 'removed':
                        shutil.rmtree(other, True)
                    elif stage == 'inside' and len(scans) == 1:
                        self.write(os.path.join(path, 'late.txt'), 'mine')
                    elif len(scans) == 1:
                        deep = os.path.join(name, 'deep') if stage == 'deep-borrower' else name
                        self.git(self.top, 'clone', '-q', *([] if stage == 'folder' else ['--shared']),
                                 self.url() if stage == 'folder' else path, deep)
                with mock.patch.object(tool.Dependencies, 'follow', late):
                    code, text = self.event(path=[path])
                why = {'borrower': 'borrows its objects', 'deep-borrower': 'borrows its objects',
                       'inside': 'uncommitted or untracked changes (1: late.txt'}.get(stage)
                self.assertEqual((code, os.path.exists(path)), (0, why is not None), text)
                self.assertIn(why or f'deleted {path}', text)

    def test_a_borrower_that_only_the_last_look_finds_keeps_the_checkout(self):
        """It comes after the scan of its parent folder and before the inventory is verified (#3446)."""
        for when, how in ((when, how) for when in ('before the rename', 'after the rename')
                          for how in ('alternates', 'copied worktree', 'added worktree', 'alternates to the moved one')):
            if (when, how) != ('before the rename', 'alternates to the moved one'):
                with self.subTest(when, how=how):
                    self.last_look(when, how)

    def last_look(self, when, how):
        name = f'{when.split()[0]}-{how.replace(" ", "-")}'
        self.root = self.at('home', name)
        os.mkdir(self.root)
        self.section.update(roots=[{'path': self.root}], stateDir=self.at('state-' + name))
        path = self.worktree(name, name) if how == 'copied worktree' else self.clone(name)
        half, other = os.path.join(self.root, tool.DELETING + name), os.path.join(self.root, 'late')
        verify, looks = tool.Dependencies.verify, []

        def late(inventory):
            looks.append(1)
            if len(looks) == (2 if when == 'before the rename' else 3):     # 1: the run's own inventory
                here = path if when == 'before the rename' else half
                self.assertTrue(os.path.isdir(here))
                if how == 'copied worktree':
                    shutil.copytree(here, other)                            # its .git names the same Git folder
                elif how == 'added worktree':
                    self.git(here, 'worktree', 'add', '-q', '--detach', other)
                else:
                    self.git(self.top, 'clone', '-q', '--shared', here, other)
                    if how == 'alternates':
                        self.write(os.path.join(other, '.git', 'objects', 'info', 'alternates'),
                                   os.path.join(path, '.git', 'objects') + '\n')
            verify(inventory)
        with mock.patch.object(tool.Dependencies, 'verify', late), \
                mock.patch.object(tool.os, 'rename', wraps=os.rename) as moves:
            code, text = self.event(path=[path])
        self.assertEqual(mock.call(path, half) in moves.mock_calls, when == 'after the rename', text)
        # Who names the moved folder would lose it if it went back: that one waits there for a person.
        waits = when == 'after the rename' and how in ('added worktree', 'alternates to the moved one')
        self.assertEqual((os.path.isdir(path), os.path.isdir(half), code), (not waits, waits, int(waits)), text)
        self.git(other, 'cat-file', '-e', 'HEAD^{commit}')
        self.git(half if waits else path, 'status', '--porcelain')

    def test_two_runs_in_a_row_that_keep_most_checkouts_for_a_change_are_for_a_person(self):
        path, other = self.clone(), self.clone('mine')
        self.write(os.path.join(other, 'mine.txt'), 'mine')

        def changes(inventory):
            raise tool.Busy('changed while checking Git dependencies: x')
        said = 'two runs in a row kept most checkouts (2 of 2 now)'
        with mock.patch.object(tool.Dependencies, 'verify', changes):
            self.assertEqual(self.run_tool(really=False)[0], 0)             # a dry run leaves no mark
            code, text = self.run_tool()
            self.assertEqual((code, said in text), (0, False), text)
            self.assertIn('kept 2 (2 only because something changed during the check)', text)
            self.assertEqual(self.event(path=[path])[0], 0)                 # an event is no run of all
            self.kept(path, said, code=1)
        self.assertEqual(self.run_tool()[0], 0)
        self.assertEqual(os.listdir(self.root), ['mine'])
        with mock.patch.object(tool.Dependencies, 'verify', changes):
            self.assertEqual(self.run_tool()[0], 0)                         # a quiet run between: it counts anew

    def test_a_present_root_must_still_name_the_same_directory(self):
        for stage in ('judge', 'during', 'replay', 'replaced', 'missing', 'inaccessible', 'stable'):
            with self.subTest(stage):
                self.present_root(stage)

    def present_root(self, stage):
        path = self.clone(stage)
        alias, old, new = (self.at(stage + suffix) for suffix in ('-alias', '-old', '-new'))
        os.mkdir(old)
        os.mkdir(new)
        os.symlink(old, alias)
        other = os.path.join(new, 'other')
        self.section['roots'] = [{'path': self.root}, {'path': alias, 'depth': 1, 'match': ['never']}]
        lender, record = self.interrupt(path, True) if stage == 'replay' else (path, None)
        if stage in ('judge', 'during', 'replay'):
            self.git(self.top, 'clone', '-q', '--shared', lender, other)
        judge, follow = tool.Run.judge, tool.Dependencies.follow

        def change():
            if stage == 'replaced':
                os.rename(old, old + '-saved')
                os.mkdir(old)
            elif stage != 'stable':
                os.unlink(alias)
                if stage != 'missing':
                    os.symlink(alias if stage == 'inaccessible' else new, alias)

        def after_judge(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            if stage != 'during':
                change()

        def during(inventory, original):
            follow(inventory, original)
            if stage in ('during', 'replay') and os.path.realpath(alias) == old:
                change()

        with mock.patch.object(tool.Run, 'judge', after_judge), mock.patch.object(tool.Dependencies, 'follow', during):
            code, text = self.event(path=[path])
        if stage == 'stable':
            self.assertEqual((code, os.path.exists(path)), (0, False), text)
            return
        self.assertEqual((code, os.path.isdir(lender)), (1, True), text)
        if stage in ('judge', 'during', 'replay'):
            self.git(os.path.join(alias, 'other'), 'cat-file', '-e', 'HEAD^{commit}')
            if record:
                self.assertEqual(self.event(thread=['other'])[0], 1)
                self.assertTrue(os.path.isfile(record))
            else:
                self.stays(path, 'borrows its objects')
            shutil.rmtree(other)
        self.section['roots'].pop()
        self.goes(path)
        self.assertFalse(os.path.exists(lender))

    def test_a_new_disk_in_build_output_keeps_the_checkout_without_statting_plain_files(self):
        path = self.clone()
        folder = os.path.join(path, 'node_modules', 'cache')
        file = self.write(os.path.join(folder, 'output'), 'generated')
        lstat = os.lstat
        with mock.patch.object(tool.os, 'lstat', wraps=lstat) as calls:
            tool.nothing_inside(path)
        self.assertNotIn(mock.call(file), calls.call_args_list)

        def mounted(name, *args, **kwargs):
            st = lstat(name, *args, **kwargs)
            if isinstance(name, str) and tool.DELETING in name and name.endswith('/cache'):
                return mock.Mock(st_mode=st.st_mode, st_dev=st.st_dev + 1, st_file_attributes=0)
            return st

        with mock.patch.object(tool.os, 'lstat', mounted):
            self.stays(path, 'another disk')
        self.goes(path)

    def test_a_repository_added_deep_in_build_output_before_the_move_survives(self):
        path, judge = self.clone(), tool.Run.judge
        nested = os.path.join(path, 'node_modules', 'cache', 'nested.git')

        def late(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            self.git(self.top, 'clone', '-q', '--bare', self.url(), nested)
            private = self.git(nested, 'commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'private')
            self.git(nested, 'update-ref', 'refs/heads/private', private)

        with mock.patch.object(tool.Run, 'judge', late):
            self.stays(path, 'another git folder')
        self.stays(path, 'another git folder')
        self.assertEqual(self.git(nested, 'log', '-1', '--format=%s', 'private'), 'private')

    def test_shared_refs_must_protect_the_drop_until_the_registration_goes(self):
        for stage in ('judge', 'history', 'intact', 'admin', 'after-tree', 'stable'):
            with self.subTest(stage):
                self.rescue(stage)

    def rescue(self, stage):
        path = self.worktree(stage, stage)
        owner, admin = self.at('home', 'main'), tool.worktree_admin(path)
        self.section['stateDir'] = self.at('state-' + stage)
        self.git(path, 'switch', '--detach')
        self.commit(path, 'private-' + stage)
        private = self.git(path, 'rev-parse', 'HEAD')
        self.git(path, 'reset', '--hard', 'HEAD~1')
        ref = 'refs/' + ('tags/' if stage == 'intact' else 'heads/') + 'rescue-' + stage
        if stage != 'history':
            self.git(owner, 'update-ref', ref, private)
        replay = stage in ('intact', 'admin')
        if replay:
            half, record = self.interrupt(path, True)
            if stage == 'admin':
                shutil.rmtree(half)
        judge, follow, remove, git = tool.Run.judge, tool.Dependencies.follow, tool.remove_tree, tool.git

        def drop():
            self.git(owner, 'update-ref', '-d', ref)
            self.assertNotIn(private, self.git(owner, 'rev-list', '--all').split())
            self.assertIn(private, self.git(owner, 'rev-list', '--all', '--reflog').split())

        def late(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            if stage == 'judge':
                drop()

        def during(inventory, original):
            follow(inventory, original)
            if replay:
                drop()

        def after_tree(folder):
            remove(folder)
            if stage == 'after-tree' and folder != admin:
                drop()

        def temporary(cwd, *args, **kwargs):
            if stage == 'history' and args[:2] == ('rev-list', '--stdin'):
                self.git(owner, 'update-ref', ref, private)
                try:
                    return git(cwd, *args, **kwargs)
                finally:
                    drop()
            return git(cwd, *args, **kwargs)

        with (
            mock.patch.object(tool.Run, 'judge', late),
            mock.patch.object(tool.Dependencies, 'follow', during),
            mock.patch.object(tool, 'remove_tree', after_tree),
            mock.patch.object(tool, 'git', temporary),
        ):
            code, text = self.event(thread=['other']) if replay else self.event(path=[path])
        if stage != 'stable':
            self.assertTrue(os.path.isdir(admin), text)
            self.assertNotIn(private, self.git(owner, 'rev-list', '--all').split())
            self.assertIn(private, self.git(owner, 'rev-list', '--all', '--reflog').split())
            if replay:
                self.assertEqual((code, os.path.isfile(record)), (1, True), text)
            self.git(owner, 'update-ref', ref, private)
            code, text = self.event(path=[path])
        self.assertEqual((code, os.path.exists(admin)), (0, False), text)
        self.assertIn(private, self.git(owner, 'rev-list', '--all').split())

    def test_only_the_registration_remains_and_the_rescue_branch_or_pushed_tip_disappears(self):
        path = self.worktree()
        owner = self.at('home', 'main')
        admin = tool.worktree_admin(path)
        self.git(path, 'switch', '--detach')
        self.commit(path, 'private')
        private = self.git(path, 'rev-parse', 'HEAD')
        self.git(path, 'branch', 'rescue')
        self.git(path, 'reset', '--hard', 'HEAD~1')
        half, record = self.interrupt(path, True)
        shutil.rmtree(half)
        self.git(owner, 'branch', '-D', 'rescue')
        self.assertNotIn(private, self.git(owner, 'rev-list', '--all').split())
        code, text = self.event(thread=['other'])
        self.assertEqual((code, os.path.isfile(record), os.path.isdir(admin)), (1, True, True), text)
        self.assertIn('only a reflog has', text)
        self.assertIn(private, self.git(owner, 'rev-list', '--all', '--reflog').split())

        self.git(owner, 'branch', 'rescue', private)
        self.git(owner, 'push', 'origin', '--delete', 'work')
        code, text = self.event(thread=['other'])
        self.assertEqual((code, os.path.isfile(record), os.path.isdir(admin)), (1, True, True), text)
        self.assertIn('unpushed commits', text)
        self.git(owner, 'push', 'origin', 'work')
        code, text = self.event(thread=['other'])
        self.assertEqual((code, os.path.exists(record), os.path.exists(admin)), (0, False, False), text)
        self.assertIn(private, self.git(owner, 'rev-list', '--all').split())

    def test_private_worktree_refs_and_logs_survive_deletion_and_recovery(self):
        for stage, space in (
            ('judge', 'worktree'),
            ('intact', 'bisect'),
            ('admin', 'rewritten'),
            ('log', 'worktree'),
            ('late', 'worktree'),
            ('link', 'worktree'),
        ):
            with self.subTest(stage):
                self.private_ref(stage, space)

    def private_ref(self, stage, space):
        self.root = self.at('home', 'root-' + stage)
        os.mkdir(self.root)
        self.section['roots'] = [{'path': self.root}]
        self.section['stateDir'] = self.at('state-' + stage)
        path = self.worktree(stage, stage)
        admin = tool.worktree_admin(path)
        ref = f'refs/{space}/save'
        for base in (admin, os.path.join(admin, 'logs')):
            os.makedirs(os.path.join(base, 'refs', space), exist_ok=True)
        private = self.git(path, 'commit-tree', 'main^{tree}', '-p', 'HEAD', '-m', 'private')

        def save():
            self.git(admin, 'update-ref', '--create-reflog', ref, private)

        if stage in ('judge', 'link'):
            if stage == 'judge':
                save()
            else:
                os.symlink(self.at('missing'), os.path.join(admin, ref))
            code, text = self.event(path=[path])
            self.assertTrue(os.path.isdir(path), text)
        else:
            half, record = self.interrupt(path, True)
            remove = tool.remove_tree

            def late(folder):
                remove(folder)
                if folder == half and stage == 'late':
                    save()

            if stage != 'late':
                save()
            if stage == 'intact':
                os.unlink(os.path.join(admin, 'logs', ref))
            if stage == 'log':
                os.unlink(os.path.join(admin, ref))
            if stage in ('admin', 'log'):
                shutil.rmtree(half)
            with mock.patch.object(tool, 'remove_tree', late):
                code, text = self.event(thread=['other'])
            self.assertEqual((code, os.path.isfile(record)), (1, True), text)
            if stage == 'intact':
                self.assertTrue(os.path.isdir(half), text)
        self.assertTrue(os.path.isdir(admin), text)
        if stage == 'log':
            with open(os.path.join(admin, 'logs', ref), encoding='utf-8') as f:
                self.assertIn(private, f.read())
        elif stage != 'link':
            self.assertEqual(self.git(admin, 'rev-parse', ref), private)
            self.git(admin, 'cat-file', '-e', private)

    def test_a_reused_worktree_registration_keeps_its_own_history(self):
        for checked in (False, True):
            with self.subTest(checked=checked):
                owner = self.clone('owner-' + str(checked))
                name = 'tree-' + str(checked)
                path, replacement = os.path.join(self.root, name), self.at(name)
                self.git(owner, 'worktree', 'add', '-q', '--detach', path)
                self.thread(path, self.now)
                self.interrupt(path, checked)
                self.git(owner, 'worktree', 'prune', '--expire=now')
                self.git(owner, 'worktree', 'add', '-q', '--detach', replacement)
                self.commit(replacement, 'private')
                private = self.git(replacement, 'rev-parse', 'HEAD')
                self.git(replacement, 'reset', '-q', '--hard', 'HEAD~1')
                shutil.rmtree(replacement)
                self.event(path=[owner])
                log = os.path.join(owner, '.git', 'worktrees', name, 'logs', 'HEAD')
                self.assertTrue(os.path.isfile(log), self.lines)
                with open(log, encoding='utf-8') as f:
                    self.assertIn(private, f.read())
                self.git(owner, 'cat-file', '-e', private)

        # Even with identical files and backlinks, a new directory is a different registration. This time
        # the interruption left only the admin step to do.
        path = self.worktree()
        half, _ = self.interrupt(path, True)
        admin = self.at('home', 'main', '.git', 'worktrees', 'tree')
        shutil.rmtree(half)
        os.rename(admin, self.at('saved'))
        shutil.copytree(self.at('saved'), admin)
        code, text = self.event(thread=['unrelated'])
        self.assertEqual((code, os.path.isdir(admin)), (1, True), text)

    def test_a_delete_stopped_half_way_is_finished_or_put_back_by_the_next_run(self):
        path = self.clone()
        half, _ = self.interrupt(path, True)
        shutil.rmtree(half)  # removal completed, only the journal is left
        code, text = self.event(thread=['nothing'])
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        self.assertIn(f'finished the delete an earlier run stopped in: {path}', text)
        self.assertEqual(os.listdir(self.at('home', '.local', 'state', 'fork-kit', 'checkout-cleanup', 'deleting')), [])
        # Stopped right after the rename: the next run looks again, and a change seen there puts it back.
        path = self.clone('two')
        with mock.patch.object(tool.Run, 'finish_one', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.run_tool()
        half = os.path.join(self.root, tool.DELETING + 'two')
        self.write(os.path.join(half, 'late.txt'), 'mine')
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, ['two']), text)
        self.assertIn('put back', text)
        # A half-deleted folder with no journal (an older run's) is named for a person and never judged.
        os.rename(path, half)
        self.kept(half, 'half deleted', code=1)

        # A journal that cannot be read stays for a person, and no new delete of that checkout writes over it.
        record = tool.Run(self.settings(), True, self.lines.append).record(half)
        self.write(record, '{')
        os.rename(half, path)
        os.unlink(os.path.join(path, 'late.txt'))
        self.stays(path, 'unresolved deletion journal', code=1)
        with open(record, encoding='utf-8') as f:
            self.assertEqual(f.read(), '{')

        for stage in ('intact', 'partial', 'private', 'policy', 'depth', 'match', 'parent', 'root', 'worktree', 'merge',
                      'remote', 'replaced'):
            with self.subTest(stage):
                self.root = self.at('home', stage)
                os.mkdir(self.root)
                root = {'path': self.root, 'depth': 2}
                self.section = {'roots': [root], 'stateDir': self.at('state-' + stage), 'minFreeGB': 0}
                path = self.worktree('sub/a') if stage == 'worktree' else self.clone('sub/a')
                if stage == 'policy':
                    self.github(path, [])
                    self.write(os.path.join(path, 'node_modules', 'mine'), 'keep')
                elif stage == 'remote':
                    self.commit(path, 'pushed.txt')
                    self.git(path, 'push', '-q', 'origin', 'HEAD:refs/heads/only')
                half, record = self.interrupt(path, stage != 'depth')
                if stage == 'partial':
                    os.unlink(os.path.join(half, 'a.txt'))
                elif stage == 'private':
                    self.commit(half, 'private')
                    commit = self.git(half, 'rev-parse', 'HEAD')
                    self.git(half, 'reset', '--hard', 'HEAD~1')
                elif stage == 'policy':
                    self.section['notRegenerableByRepository'] = {'o/r': ['node_modules']}
                elif stage == 'depth':
                    root['depth'] = 1
                    other = os.path.join(self.root, 'sub', 'b')
                    self.git(self.top, 'clone', '-q', '--shared', half, other)
                elif stage == 'match':
                    root['match'] = ['other']
                elif stage == 'parent':
                    self.git(self.root, 'init', '-q', 'sub')
                elif stage == 'root':
                    root['path'] = os.path.dirname(path)
                elif stage == 'worktree':
                    self.write(os.path.join(half, 'mine'), 'keep')
                elif stage == 'merge':
                    self.write(os.path.join(half, '.git', 'MERGE_HEAD'), '')
                elif stage == 'remote':                                 # its commit is nowhere else any more
                    self.git(self.hub, 'branch', '-D', 'only')
                elif stage == 'replaced':                               # alike, but not the folder that was judged
                    os.rename(half, self.at('judged'))
                    shutil.copytree(self.at('judged'), half, symlinks=True)
                code, text = self.event(thread=['unrelated'])
                kept = stage != 'intact'
                self.assertEqual((code, os.path.isdir(half), os.path.isfile(record)), (int(kept), kept, kept), text)
                if stage == 'private':
                    self.git(half, 'cat-file', '-e', commit)
                elif stage == 'depth':
                    self.git(other, 'cat-file', '-e', 'HEAD^{commit}')

    def test_a_change_or_a_new_thread_during_the_check_puts_the_checkout_back(self):
        path, judge = self.clone(), tool.Run.judge

        def change(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            self.write(os.path.join(path, 'late.txt'), 'mine')
        with mock.patch.object(tool.Run, 'judge', change):
            self.kept(path, 'uncommitted or untracked')
        self.assertEqual(os.listdir(self.root), ['one'])
        os.unlink(os.path.join(path, 'late.txt'))
        # The same inside an ignored folder that held no file at the check, or that cannot be read any more.
        folder = os.path.join(path, '_', 'empty')
        os.makedirs(folder)

        def fill(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            self.write(os.path.join(folder, 'late.txt'), 'mine')
        with mock.patch.object(tool.Run, 'judge', fill):
            self.kept(path, '1: _/empty/late.txt, ...')
        os.unlink(os.path.join(folder, 'late.txt'))
        scandir = os.scandir

        def refuse(top):
            if os.path.basename(top) == 'empty' and tool.DELETING in top:
                raise PermissionError(13, 'Permission denied', top)
            return scandir(top)
        with mock.patch.object(tool.os, 'scandir', refuse):
            self.kept(path, 'could not read: ignored _/empty: Permission denied', code=1)
        self.assertEqual(os.listdir(self.root), ['one'])

        def taken(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            self.thread(path)                   # a new thread takes the folder
        with mock.patch.object(tool.Run, 'judge', taken):
            self.kept(path, 'its thread has not ended')
        self.assertEqual(os.listdir(self.root), ['one'])

    def test_a_file_opened_or_a_commit_dropped_during_the_check_puts_the_checkout_back(self):
        path, look, rename, opened = self.clone(), tool.Run.look_again, os.rename, []
        self.addCleanup(lambda: [f.close() for f in opened])

        def opens(run, entry):
            opened.append(open(os.path.join(entry['gone'], 'a.txt'), encoding='utf-8'))
            return look(run, entry)
        with mock.patch.object(tool.Run, 'look_again', opens):          # after the last look before the rename
            self.kept(path, f'a process uses it (pid {os.getpid()}: a.txt)')
        opened.pop().close()

        def drops(old, new):
            if new.endswith(tool.DELETING + 'one'):
                self.commit(path, 'late.txt')
                self.git(path, 'reset', '-q', '--hard', 'HEAD~1')
            rename(old, new)
        with mock.patch.object(tool.os, 'rename', drops):
            self.kept(path, 'a commit or ref in it changed during the check')
        self.assertEqual(os.listdir(self.root), ['one'])
        self.kept(path, 'only a reflog has')
        shutil.rmtree(path)

        path, judge = self.worktree(), tool.Run.judge

        def fetches(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            self.git(path, 'fetch', '-q')
        with mock.patch.object(tool.Run, 'judge', fetches):
            code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, ['tree']), text)
        self.assertIn(f'kept {path}: worktree registration changed', text)
        self.assertIn('(1 only because something changed during the check)', text)
        self.goes(path)

    def test_a_worktree_added_during_deletion_keeps_the_owner_even_on_recovery(self):
        for stopped in ('before', 'after', 'live'):
            with self.subTest(stopped):
                self.root = self.at('home', 'root-' + stopped)
                os.mkdir(self.root)
                self.section.update(roots=[{'path': self.root}], stateDir=self.at('state-' + stopped))
                path = self.clone(stopped)
                half, record = self.interrupt(path, stopped == 'after')
                tree = self.at('home', stopped)
                self.git(half, 'worktree', 'add', '-q', '--detach', tree)
                if stopped != 'live':
                    shutil.rmtree(tree)
                self.event(thread=['nothing'])
                if stopped == 'live':
                    self.assertTrue(os.path.isfile(record), self.lines)
                    self.git(tree, 'cat-file', '-e', 'HEAD^{commit}')
                kept = path if stopped == 'before' else half
                self.assertTrue(os.path.isfile(os.path.join(kept, '.git', 'worktrees', stopped, 'logs', 'HEAD')))
        with self.subTest('in a root, right before the rename'):
            self.root = self.at('home', 'root-rename')
            os.mkdir(self.root)
            self.section.update(roots=[{'path': self.root}], stateDir=self.at('state-rename'))
            path, tree, rename = self.clone('rename'), os.path.join(self.root, 'tree'), os.rename

            def late(old, new):
                if old == path:
                    self.git(path, 'worktree', 'add', '-q', '--detach', tree)
                rename(old, new)

            with mock.patch.object(tool.os, 'rename', late):
                code, text = self.event(path=[path])
            half = os.path.join(self.root, tool.DELETING + 'rename')
            self.assertEqual((code, os.path.isdir(half)), (1, True), text)      # its Git folder moved: for a person
            self.assertEqual(self.event(thread=['nothing'])[0], 1)
            self.assertTrue(os.path.isdir(os.path.join(half, '.git', 'worktrees', 'tree')))

    def test_a_journal_of_an_older_version_is_looked_at_as_a_new_checkout(self):
        path = self.clone()
        with mock.patch.object(tool.Run, 'finish_one', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.run_tool()
        folder = self.at('home', '.local', 'state', 'fork-kit', 'checkout-cleanup', 'deleting')
        record = os.path.join(folder, os.listdir(folder)[0])
        with open(record, encoding='utf-8') as f:
            entry = json.load(f)
        entry['version'] = 1
        entry['state'] = entry['state'][:2]                             # it did not know about reflogs
        self.write(record, json.dumps(entry))
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)
        self.assertIn(f'put back {path}', text)

        for stage in ('unchecked', 'checked', 'partial', 'damaged'):
            with self.subTest(stage):
                self.section['stateDir'] = self.at('state-' + stage)
                path = self.drops(stage, 'on\n')
                # Simulate the former approval, interrupt the actual delete and persist just the v1 fields.
                with mock.patch.object(tool, 'only_in_a_reflog'):
                    half, record = self.interrupt(path, stage in ('checked', 'partial'))
                with open(record, encoding='utf-8') as f:
                    entry = json.load(f)
                keys = ('path', 'gone', 'root', 'kind', 'gitDir', 'state', 'checked')
                self.write(record, json.dumps(dict({k: entry[k] for k in keys}, version=1, common='')))
                if stage in ('partial', 'damaged'):
                    os.unlink(os.path.join(half, 'a.txt'))
                code, text = self.event(thread=['unrelated'])
                if stage == 'unchecked':
                    self.assertEqual((code, os.path.isdir(path), os.path.exists(record)), (0, True, False), text)
                    self.stays(path, 'mode: mode)')
                else:
                    self.assertEqual((code, os.path.isdir(half), os.path.isfile(record)), (1, True, True), text)

    def test_a_checkout_another_job_removes_during_the_scan_is_no_failure(self):
        judge, away = tool.Run.judge, self.at('away')

        def run(before):
            """A run in which `before` happens between the listing and the first judge."""
            todo = [before]

            def judged(run, checkout, borrowed):
                if todo:
                    todo.pop()()
                judge(run, checkout, borrowed)
            with mock.patch.object(tool.Run, 'judge', judged):
                return self.run_tool()

        path = self.clone('one')
        self.clone('two')
        code, text = run(lambda: shutil.rmtree(path))
        self.assertEqual((code, os.listdir(self.root)), (0, []), text)       # the next one is still judged and goes
        self.assertIn(f'gone during the scan: {path}\n', text)
        self.assertIn('total: deleted 1, kept 0', text)

        path, git = self.clone('one'), tool.run_git
        # Gone between two git commands: the next one cannot start in it.
        def vanishes(cwd, *args, **more):
            shutil.rmtree(path, ignore_errors=True)
            return git(cwd, *args, **more)
        with mock.patch.object(tool, 'run_git', vanishes):
            code, text = self.run_tool()
        self.assertEqual(code, 0, text)
        self.assertIn(f'gone during the scan: {path}\n', text)

        # A worktree goes, loses its .git or points at another repository after common directory discovery. Its
        # sibling still needs the list of their own repository, from the one scan of the run.
        other = self.at('home', 'other')
        self.git(self.top, 'init', '-q', other)
        self.commit(other, 'other.txt')

        def during_inventory(cwd, *args, **more):
            if '--batch-all-objects' not in args:
                return git(cwd, *args, **more)
            scans.append(cwd)
            if len(scans) == 1:
                if what == 'gone':
                    shutil.rmtree(first)
                else:
                    os.unlink(link)
                if what.startswith('swapped'):
                    self.write(link, f'gitdir: {other}/.git\n')
            try:
                return git(cwd, *args, **more)
            finally:
                if what == 'swapped and back':
                    self.write(link, linked)

        for what, left, right in (
            ('gone', 'first', 'second'),
            ('partial', 'partial', 'sibling'),
            ('swapped', 'swapped', 'twin'),
            ('swapped and back', 'back', 'brother'),
        ):
            with self.subTest(what):
                first, second, scans = self.worktree(left, left), self.worktree(right, right), []
                link = os.path.join(first, '.git')
                with open(link, encoding='utf-8') as f:
                    linked = f.read()
                with mock.patch.object(tool, 'run_git', during_inventory):
                    code, text = self.run_tool()
                self.assertFalse(os.path.exists(second), text)
                self.assertEqual(len(scans), 1, text)
                if what in ('partial', 'swapped'):
                    unread = f'kept {first}: could not read: git ' in text
                    self.assertEqual(code, int(unread), text)
                    if not unread:                                           # the other repository lacks its files
                        self.assertEqual(what, 'swapped', text)
                        self.assertIn(f'kept {first}: uncommitted or untracked changes', text)
                    shutil.rmtree(first)
                else:
                    self.assertEqual((code, os.path.exists(first)), (0, False), text)
                    self.assertEqual(f'gone during the scan: {first}\n' in text, what == 'gone', text)

        path, main = self.worktree('last', 'last'), self.at('home', 'main')

        def together(cwd, *args, **more):
            if '--batch-all-objects' in args:
                shutil.rmtree(path)
                shutil.rmtree(main)
            return git(cwd, *args, **more)
        with mock.patch.object(tool, 'run_git', together):
            code, text = self.run_tool()
        self.assertEqual((code, f'gone during the scan: {path}\n' in text), (0, True), text)
        path = self.worktree('last', 'again')
        with mock.patch.object(tool, 'run_git', together), self.assertRaises(tool.Unreadable) as failed:
            tool.git_objects.Local(tool.git, tool.Unreadable).objects(path)
        self.assertIsInstance(failed.exception.__context__, FileNotFoundError)   # what tells "gone" from "unreadable"

        path = self.clone('one')
        code, text = run(lambda: shutil.rmtree(os.path.join(path, '.git')))  # it is there, something inside is not
        self.assertEqual((code, os.path.isdir(path)), (1, True), text)
        self.assertIn(f'FAILED {path}: ', text)
        shutil.rmtree(path)

        for what, after in (('the parent folder is missing', lambda: None),
                            ('an empty mount point is left', lambda: os.mkdir(self.root))):
            with self.subTest(what):
                path = self.clone('one')
                code, text = run(lambda: (os.rename(self.root, away), after()))
                self.assertEqual(code, 1, text)
                self.assertIn(f'FAILED {path}: ', text)
                self.assertNotIn('gone during the scan', text)
                if os.path.isdir(self.root):
                    os.rmdir(self.root)
                os.rename(away, self.root)
                shutil.rmtree(path)

        path = self.clone('one')                                             # gone after this run's own delete began
        with mock.patch.object(tool.Run, 'delete', lambda run, checkout: (shutil.rmtree(path), os.lstat(path))):
            code, text = self.run_tool()
        self.assertEqual(code, 1, text)
        self.assertIn(f'FAILED {path}: ', text)

    def test_a_second_run_waits_for_the_first(self):
        import threading
        name, got = self.at('lock'), threading.Event()

        def second():
            with tool.lock(name):
                got.set()
        with tool.lock(name):
            waiting = threading.Thread(target=second)
            waiting.start()
            self.assertFalse(got.wait(0.3))
        waiting.join()
        self.assertTrue(got.is_set())

    def test_a_worktree_whose_repository_is_gone_or_that_was_copied_is_named(self):
        path = self.worktree()
        shutil.copytree(path, os.path.join(self.root, 'copy'))
        self.write(os.path.join(path, 'mine.txt'), 'mine')
        self.kept(os.path.join(self.root, 'copy'), 'broken worktree: its repository knows it at another place')
        shutil.rmtree(self.at('home', 'main'))
        self.kept(path, 'broken worktree: its git folder')
        for case in ('admin', 'common', 'objects', 'alternates', 'parent'):
            for stage in ('beside', 'inside', 'appears', 'blocked'):
                with self.subTest(case, stage=stage):
                    self.absent_target(case, stage)
        with self.subTest('no logs folder'):
            self.root = self.at('home', 'no-logs')
            os.mkdir(self.root)
            self.section['roots'] = [{'path': self.root}]
            path = self.worktree('no-logs', 'no-logs')
            shutil.rmtree(os.path.join(tool.worktree_admin(path), 'logs'))
            for _ in range(2):
                self.kept(path, 'no reflog of HEAD')

    def absent_target(self, case, stage):
        """A checkout whose Git folder, common folder, objects or lender (or the lender's parent) is not there."""
        name = f'{case}-{stage}'
        self.root = self.at('home', name)
        os.mkdir(self.root)
        self.section.update(roots=[{'path': self.root}], stateDir=self.at('state-' + name))
        safe, broken = self.clone('safe'), os.path.join(self.root, 'broken')
        # What is missing is in the safe clone itself, or in a folder that is no checkout.
        away = os.path.join(safe, '.git') if stage == 'inside' else self.at('away-' + name)
        os.makedirs(away, exist_ok=True)
        gone = os.path.join(away, 'gone', 'deeper') if case == 'parent' else os.path.join(away, 'gone')
        why = ''
        if case == 'admin':
            self.write(os.path.join(broken, '.git'), f'gitdir: {gone}\n')
            why = 'broken worktree: its git folder'
        elif case == 'common':
            admin = self.at('admin-' + name)
            self.write(os.path.join(admin, 'commondir'), gone + '\n')
            self.write(os.path.join(broken, '.git'), f'gitdir: {admin}\n')
        elif case == 'objects' and stage == 'beside':
            # Removal itself stopped inside .git: the remainder and its journal wait for a person.
            broken, record = self.interrupt(self.clone('broken'), True)
            gone = os.path.join(broken, '.git', 'objects')
            shutil.rmtree(gone)
            why = 'cannot finish'
        elif case == 'objects':
            admin = os.path.join(away, 'store')
            self.write(os.path.join(admin, 'HEAD'), 'ref: refs/heads/main\n')
            self.write(os.path.join(broken, '.git'), f'gitdir: {admin}\n')
            gone = os.path.join(admin, 'objects')
        else:
            self.clone('broken', thread=False)
            self.write(os.path.join(broken, '.git', 'objects', 'info', 'alternates'), gone + '\n')
        follow, scans = tool.Dependencies.follow, 0

        def late(inventory, original):
            nonlocal scans
            scans += 1
            follow(inventory, original)
            if scans == 2:                  # the fresh scan right before the rename
                os.makedirs(gone)

        if stage == 'beside':
            for again in (False, True):
                path = self.clone('later') if again else safe
                code, text = self.run_tool()
                self.assertEqual((os.path.exists(path), os.path.isdir(broken)), (False, True), text)
                self.assertTrue([x for x in self.lines if broken in x and why in x], text)
                self.assertEqual(code, 0 if case in ('admin', 'alternates', 'parent') else 1, text)
                if case == 'objects':
                    self.assertTrue(os.path.isfile(record), text)
        elif stage == 'inside':
            self.stays(safe, 'borrows its objects or Git directory')
        elif stage == 'appears':
            with mock.patch.object(tool.Dependencies, 'follow', late):
                self.stays(safe, 'changed while checking Git dependencies')
            self.assertEqual(scans, 2)
        else:
            os.chmod(away, 0)
            try:
                self.stays(safe, 'Permission denied', code=1)
            finally:
                os.chmod(away, 0o700)


class LowDisk(Case):
    def test_it_warns_in_the_log_and_through_the_alert_channel(self):
        self.section['minFreeGB'] = 10 ** 9
        got = self.at('alert.txt')
        sender = self.write(self.at('send'), f'#!/bin/sh\n{{ echo "$FORK_KIT_ALERT_EVENT"; cat; }} > "{got}"\n')
        os.chmod(sender, 0o755)
        code, text = self.run_tool(alert={'command': [sender]})
        self.assertEqual(code, 0)
        self.assertIn('LOW DISK', text)
        with open(got, encoding='utf-8') as f:
            self.assertRegex(f.read(), r'^low-disk\nLOW DISK: .* GB free')


if __name__ == '__main__':
    unittest.main()
