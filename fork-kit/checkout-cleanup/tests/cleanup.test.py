"""checkout-cleanup (fork-kit/checkout-cleanup): one test per reason to keep or delete, on real git repositories in a
temporary home. The "GitHub" of these tests is a bare repository behind an ssh command that stays on this machine.

  python3 -I -B fork-kit/checkout-cleanup/tests/cleanup.test.py
"""
import contextlib, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, time, unittest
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
        self.database = self.at('home', '.t3', 'userdata', 'state.sqlite')
        os.makedirs(os.path.dirname(self.database))
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id, payload_json, archived_at, deleted_at)')
            db.execute('CREATE TABLE orchestration_v2_projection_runs (thread_id, status, requested_at, completed_at)')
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

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, repo, name):
        self.write(os.path.join(repo, name), name)
        self.git(repo, 'add', '-A')
        self.git(repo, 'commit', '-q', '-m', name)

    def clone(self, name='one'):
        path = os.path.join(self.root, name)
        self.git(self.top, 'clone', '-q', self.url(), path)
        return path

    def worktree(self, name='tree', branch='work'):
        """A pushed worktree in the root, of a main repository outside it."""
        main = self.at('home', 'main')
        if not os.path.isdir(main):
            self.git(self.top, 'clone', '-q', self.url(), main)
        path = os.path.join(self.root, name)
        self.git(main, 'worktree', 'add', '-q', '-b', branch, path)
        self.commit(path, f'{branch}.txt')
        self.git(path, 'push', '-q', 'origin', branch)
        return path

    def thread(self, folder, ended=None, run='completed', ran=None):
        payload = {'worktreePath': folder, 'lineage': {}}
        if ended is not None:
            payload.update(settledOverride='settled', settledAt=stamp(ended))
        key = f't{time.monotonic_ns()}'
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL)', (key, json.dumps(payload)))
            db.execute('INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?)',
                       (key, run, stamp(ran or self.now - 9 * DAY), stamp(ran or self.now - 9 * DAY)))

    def settings(self, **other):
        path = self.write(self.at('machine.json'), json.dumps({'version': 1, 'checkout-cleanup': self.section, **other}))
        return tool.Settings(path)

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

    def test_a_dry_run_names_it_and_changes_nothing(self):
        path = self.clone()
        self.write(self.at('machine.json'), json.dumps({'version': 1, 'checkout-cleanup': self.section}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(tool.time, 'time', return_value=self.now):
            self.assertEqual(tool.main(['run', '--dry-run', '--config', self.at('machine.json')]), 0)
        self.assertIn(f'would delete {path}', out.getvalue())
        self.assertTrue(os.path.isdir(path))
        self.assertFalse(os.path.exists(self.at('home', '.local')))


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

    def test_a_changed_an_untracked_and_a_precious_ignored_file(self):
        for name, why in (('a.txt', 'uncommitted'), ('new.txt', 'uncommitted or untracked'), ('.env', 'only here')):
            with self.subTest(name):
                path = self.clone(name)
                self.write(os.path.join(path, name), 'mine')
                self.kept(path, why)

    def test_a_stash_entry(self):
        for make in (self.clone, self.worktree):
            with self.subTest(make.__name__):
                path = make()
                self.write(os.path.join(path, 'a.txt'), 'mine')
                self.git(path, 'stash')
                self.kept(path, 'stash entries')

    def test_a_file_changed_less_than_two_days_ago_when_no_thread_is_known(self):
        path = self.clone()
        self.kept(path, 'a file in it changed under 2 days ago', now=time.time() + 1.9 * DAY)
        file = os.path.join(path, 'a.txt')
        os.utime(file, (self.now - DAY, self.now - DAY))
        self.kept(path, 'a file in it changed under 2 days ago')
        os.utime(file, (0, 0))
        os.utime(os.path.join(path, '.git', 'index'), (self.now - DAY, self.now - DAY))
        self.kept(path, 'a file in it changed under 2 days ago')

    def test_a_thread_decides_when_it_is_known(self):
        ago = {'live': None, 'one day': self.now - DAY, 'three days': self.now - 3 * DAY}
        for name, ended in ago.items():
            self.thread(self.clone(name), ended)
        self.thread(self.clone('works'), self.now - 3 * DAY, run='running')
        self.thread(self.clone('ran late'), self.now - 3 * DAY, ran=self.now - DAY)
        self.thread(os.path.dirname(self.clone('scratch/clone')))       # a clone in a live thread's scratch folder
        code, text = self.run_tool()
        self.assertEqual(sorted(os.listdir(self.root)), ['live', 'one day', 'ran late', 'scratch', 'works'], text)
        self.assertEqual((code, text.count('has not ended'), text.count('ended under 2')), (0, 3, 2), text)

    def test_a_clone_others_need(self):
        lender, borrower = self.clone('lender'), os.path.join(self.root, 'borrower')
        self.git(self.top, 'clone', '-q', '--reference', lender, self.url(), borrower)
        self.write(os.path.join(borrower, 'new.txt'), 'mine')
        self.kept(lender, 'borrows its objects')
        owner = self.clone('owner')
        self.git(owner, 'worktree', 'add', '-q', '--detach', self.at('home', 'elsewhere'))
        self.kept(owner, 'a worktree hangs off it')

    def test_what_is_only_on_this_machine_or_cannot_be_asked(self):
        near = self.clone('near')
        self.git(near, 'remote', 'set-url', 'origin', self.hub)
        self.kept(near, 'origin is on this machine')
        shutil.rmtree(near)
        far = self.clone('far')
        shutil.move(self.hub, self.hub + '.away')
        self.kept(far, 'could not read', code=1)

    def test_a_checkout_a_process_works_in(self):
        path = self.clone()
        sleeper = subprocess.Popen(['sleep', '60'], cwd=path)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        self.kept(path, 'a process works in it')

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
    def test_a_half_deleted_checkout_is_named_and_never_judged_again(self):
        path = self.clone()

        def power_cut(gone):
            os.unlink(os.path.join(gone, 'a.txt'))
            raise KeyboardInterrupt
        with mock.patch.object(tool, 'remove_tree', power_cut), self.assertRaises(KeyboardInterrupt):
            self.run_tool()
        half = os.path.join(self.root, tool.DELETING + 'one')
        self.assertFalse(os.path.exists(path))
        self.git(half, 'checkout', '-q', '.')       # even when it looks clean again
        self.kept(half, 'half deleted', code=1)

    def test_a_change_during_the_check_puts_the_checkout_back(self):
        path, judge = self.clone(), tool.Run.judge

        def change(run, checkout, borrowed):
            judge(run, checkout, borrowed)
            self.write(os.path.join(path, 'late.txt'), 'mine')
        with mock.patch.object(tool.Run, 'judge', change):
            self.kept(path, 'uncommitted or untracked')
        self.assertEqual(os.listdir(self.root), ['one'])

    def test_a_second_run_at_the_same_time_is_refused(self):
        name = self.at('lock')
        with tool.lock(name), self.assertRaises(tool.Refused):
            tool.lock(name)

    def test_a_worktree_whose_repository_is_gone_or_that_was_copied_is_named(self):
        path = self.worktree()
        shutil.copytree(path, os.path.join(self.root, 'copy'))
        self.write(os.path.join(path, 'mine.txt'), 'mine')
        self.kept(os.path.join(self.root, 'copy'), 'broken worktree: its repository knows it at another place')
        shutil.rmtree(self.at('home', 'main'))
        self.kept(path, 'broken worktree: its git folder')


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
