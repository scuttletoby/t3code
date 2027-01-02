"""checkout-cleanup on every kind of machine: a real run over real git repositories, with git and Python alone
(cleanup.test.py needs a POSIX shell and fcntl). .github/workflows/fork-kit-windows.yml runs it on Windows.

  python3 -I -B fork-kit/checkout-cleanup/tests/portable.test.py
"""
import contextlib, json, os, shutil, sqlite3, stat, subprocess, sys, tempfile, time, unittest  # noqa: E401
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
loader = SourceFileLoader('checkout_cleanup', os.path.join(KIT, 'bin', 'checkout-cleanup'))
tool = module_from_spec(spec_from_loader('checkout_cleanup', loader))
loader.exec_module(tool)
ENDED = '2026-01-01T00:00:00.000Z'


def remove(top):
    """Git's objects are read-only, which stops a plain rmtree on Windows."""
    for folder, _, files in os.walk(top):
        for name in files:
            os.chmod(os.path.join(folder, name), stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(top, True)


class Portable(unittest.TestCase):
    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp(prefix='fork-checkout-portable-'))
        self.addCleanup(remove, self.top)
        self.home, self.root = self.at('home'), self.at('home', 'agents')
        os.makedirs(self.root)
        environ = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'XDG_'))}
        for patch in (mock.patch.dict(os.environ, dict(environ, HOME=self.home, USERPROFILE=self.home), clear=True),
                      # The remote is a folder here. Everything else about it is asked of git as always.
                      mock.patch.object(tool, 'elsewhere', lambda url: True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.write(self.at('home', '.gitconfig'), '[user]\nname = t\nemail = t@example.invalid\n[commit]\ngpgsign = false\n'
                   '[core]\nautocrlf = false\n[maintenance]\nauto = false\n[gc]\nauto = 0\n[uploadpack]\nallowFilter = true\n')
        self.seed, self.hub = self.at('seed'), self.at('hub.git')
        self.git(self.top, 'init', '-q', '-b', 'main', self.seed)
        self.write(os.path.join(self.seed, '.gitattributes'), '* text=auto eol=lf\n')
        self.write(os.path.join(self.seed, 'a.txt'), 'a.txt\n')
        self.git(self.seed, 'add', '-A')
        self.git(self.seed, 'commit', '-qm', 'seed')
        self.git(self.top, 'clone', '-q', '--bare', self.seed, self.hub)
        self.database = self.at('home', 't3.sqlite')
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id, payload_json, archived_at, deleted_at)')
            db.execute('CREATE TABLE orchestration_v2_projection_runs (thread_id, status, requested_at, completed_at)')
            db.execute('CREATE TABLE projection_projects (workspace_root, deleted_at)')

    def at(self, *parts):
        return os.path.join(self.top, *parts)

    def write(self, path, text):
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        return path

    def git(self, cwd, *args):
        done = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, f'git {args}: {done.stderr}')
        return done.stdout.strip()

    def ended(self, path):
        """A T3 thread worked in it and has ended."""
        with contextlib.closing(sqlite3.connect(self.database)) as db, db:
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL)',
                       (path, json.dumps({'worktreePath': path, 'lineage': {}, 'settledOverride': 'settled', 'settledAt': ENDED})))
        return path

    def run_tool(self):
        settings = self.write(self.at('machine.json'), json.dumps({'version': 1, 'checkout-cleanup': {
            'roots': [{'path': self.root}], 'minFreeGB': 0, 't3Databases': [self.database], 'stateDir': self.at('state'),
            'githubCommand': [self.at('no-gh')], 'diskPaths': [self.home]}}))
        os.chmod(settings, 0o600)
        lines = []
        return tool.Run(tool.Settings(settings), True, lines.append).whole(), '\n'.join(lines)

    def test_a_moved_partial_clone_without_the_committed_content_goes_and_a_changed_one_stays(self):
        main = self.at('home', 'main')
        self.git(self.top, 'clone', '-q', '--no-checkout', '--filter=blob:none', 'file://' + ('/' if os.name == 'nt' else '')
                 + self.hub.replace('\\', '/'), main)
        for name, text in (('same', 'a.txt\n'), ('edited', 'A.txt\n')):
            path = self.ended(os.path.join(self.root, name))
            self.git(main, 'worktree', 'add', '-q', '--detach', '--no-checkout', path)
            self.git(path, 'read-tree', 'HEAD')
            for moved in (False, True):         # the index learns the first copies, then the folder moves
                for file in ('.gitattributes', 'a.txt'):
                    shutil.copyfile(os.path.join(self.seed, file), os.path.join(path, file))
                    os.utime(os.path.join(path, file), (time.time() - (8 if moved else 9) * 86400,) * 2)
                if not moved:
                    tree = self.git(path, 'hash-object', '-t', 'tree', os.devnull if os.name != 'nt' else self.write(
                        self.at('empty'), ''))
                    with mock.patch.dict(os.environ, GIT_ATTR_SOURCE=tree):
                        self.git(path, 'update-index', '--refresh')
            self.write(os.path.join(path, 'a.txt'), text)
            os.utime(os.path.join(path, 'a.txt'), (time.time() - 8 * 86400,) * 2)
        code, text = self.run_tool()
        self.assertEqual((code, os.listdir(self.root)), (0, ['edited']), text)
        self.assertRegex(text, r'kept .*edited: .*a\.txt')      # a newer git tells the change without the content

    def test_files_and_checkouts_that_others_add_during_the_scan_stop_no_checkout(self):
        path, follow, scans = self.ended(os.path.join(self.root, 'one')), tool.Dependencies.follow, []
        self.git(self.top, 'clone', '-q', self.hub, path)

        def busy(inventory, original):
            follow(inventory, original)
            scans.append(1)
            self.write(os.path.join(self.root, f'late-{len(scans)}.txt'), 'x')
            if len(scans) == 1:
                self.git(self.top, 'clone', '-q', self.hub, os.path.join(self.root, 'late'))
        with mock.patch.object(tool.Dependencies, 'follow', busy):
            code, text = self.run_tool()
        self.assertEqual((code, os.path.exists(path), os.path.isdir(os.path.join(self.root, 'late'))), (0, False, True), text)
        self.assertGreater(len(scans), 1)

    def test_a_late_checkout_that_borrows_keeps_its_lender(self):
        path, follow, scans = self.ended(os.path.join(self.root, 'one')), tool.Dependencies.follow, []
        self.git(self.top, 'clone', '-q', self.hub, path)

        def borrow(inventory, original):
            follow(inventory, original)
            scans.append(1)
            if len(scans) == 1:
                self.git(self.top, 'clone', '-q', '--shared', path, os.path.join(self.root, 'late'))
        with mock.patch.object(tool.Dependencies, 'follow', borrow):
            code, text = self.run_tool()
        self.assertEqual((code, os.path.isdir(path)), (0, True), text)
        self.assertIn('borrows its objects', text)

    def test_a_borrower_that_only_the_last_look_finds_puts_its_lender_back(self):
        """It comes after the rename and the scan, before the inventory is verified."""
        path, verify, looks = self.ended(os.path.join(self.root, 'one')), tool.Dependencies.verify, []
        self.git(self.top, 'clone', '-q', self.hub, path)
        half, late = os.path.join(self.root, tool.DELETING + 'one'), os.path.join(self.root, 'late')

        def borrow(inventory):
            looks.append(1)
            if len(looks) == 3:                 # the run's own, before the rename, after it
                self.assertTrue(os.path.isdir(half))
                self.git(self.top, 'clone', '-q', '--shared', half, late)
                self.write(os.path.join(late, '.git', 'objects', 'info', 'alternates'),
                           os.path.join(path, '.git', 'objects').replace('\\', '/') + '\n')
            verify(inventory)
        with mock.patch.object(tool.Dependencies, 'verify', borrow):
            code, text = self.run_tool()
        self.assertEqual((code, os.path.isdir(path), os.path.isdir(half)), (0, True, False), text)
        self.assertIn('borrows its objects', text)
        self.git(late, 'cat-file', '-e', 'HEAD^{commit}')


if __name__ == '__main__':
    unittest.main()
