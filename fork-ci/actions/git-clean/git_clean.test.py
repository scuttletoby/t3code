"""Tests of git_clean.py, its action and the git calls of every fork-ci action that reads a checkout
(run: python3 fork-ci/actions/git-clean/git_clean.test.py).

A workspace an earlier job left behind is planted the way pull request code could: a .git/config with a command git
runs (core.fsmonitor, core.hooksPath, attr.tree with a merge driver, an include of another file, ...). On a self-hosted
runner `prepare` empties the workspace, so a checkout after it runs nothing planted; on a GitHub-hosted one (or after
checkout, `check`) a config that actions/checkout does not write is refused. Every marker file is one the planted
command would write: a test passes only when it is absent. Nothing here reaches the network.
"""
import contextlib, io, importlib.util, json, os, re, shutil, stat, subprocess, sys, tempfile, time, types, unittest, unittest.mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ACTIONS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import git_clean as G  # noqa: E402

GIT_ENV = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
           'GIT_COMMITTER_EMAIL': 't@t', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_TERMINAL_PROMPT': '0'}
UUID = '0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(cwd, *a, env=None):
    r = subprocess.run(['git', *a], cwd=cwd, text=True, capture_output=True, env=env or GIT_ENV)
    if r.returncode != 0:
        raise RuntimeError(f'git {a}: {r.stderr}')
    return r.stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix='git-clean-'))
        self.addCleanup(self.rm, self.d)
        self.runner = os.path.join(self.d, '_work', 'proj')        # RUNNER_WORKSPACE
        self.ws = os.path.join(self.runner, 'proj')                # GITHUB_WORKSPACE
        self.temp = os.path.join(self.d, '_work', '_temp')         # RUNNER_TEMP
        self.outside = os.path.join(self.d, 'outside')             # never touched
        for p in (self.ws, self.temp, self.outside):
            os.makedirs(p)
        self.marker = os.path.join(self.outside, 'MARKER')
        with open(os.path.join(self.outside, 'keep'), 'w') as f:
            f.write('keep\n')

    @staticmethod
    def rm(path):
        for root, dirs, _ in os.walk(path):
            for x in dirs:
                p = os.path.join(root, x)
                if not os.path.islink(p):
                    os.chmod(p, 0o700)
        shutil.rmtree(path, True)

    def env(self, runner='self-hosted', **kw):
        e = {'GITHUB_WORKSPACE': self.ws, 'RUNNER_WORKSPACE': self.runner, 'RUNNER_TEMP': self.temp,
             'HOME': self.d, 'PATH': os.environ['PATH']}
        if runner is not None:
            e['RUNNER_ENVIRONMENT'] = runner
        e.update(kw)
        return {k: v for k, v in e.items() if v is not None}

    def run_cli(self, *argv, env=None):
        """(exit code, stdout+stderr) of git_clean.py as the action runs it."""
        r = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'git_clean.py'), *argv],
                           cwd=self.ws if os.path.isdir(self.ws) else self.d,   # a hook may run before it exists
                           text=True, capture_output=True, env=env or self.env(), timeout=120)   # a loop fails, not hangs
        return r.returncode, r.stdout + r.stderr

    def checkout(self, path='.'):
        """A repository the way actions/checkout leaves it (one commit, origin, gc.auto 0, a credentials include)."""
        repo = os.path.normpath(os.path.join(self.ws, path))
        os.makedirs(repo, exist_ok=True)
        git(repo, 'init', '-q', '-b', 'main')
        with open(os.path.join(repo, 'a.txt'), 'w') as f:
            f.write('a\n')
        git(repo, 'add', 'a.txt')
        git(repo, 'commit', '-q', '-m', 'a')
        git(repo, 'config', '--local', 'gc.auto', '0')
        git(repo, 'remote', 'add', 'origin', 'https://github.com/owner/repo')
        git(repo, 'config', 'branch.main.remote', 'origin')
        git(repo, 'config', 'branch.main.merge', 'refs/heads/main')
        creds = os.path.join(self.temp, f'git-credentials-{UUID}.config')
        if os.path.exists(creds):
            os.remove(creds)   # a new job: the runner empties RUNNER_TEMP
        git(repo, 'config', '--file', creds, 'http.https://github.com/.extraheader', 'AUTHORIZATION: basic eDp5')
        gitdir = os.path.join(repo, '.git')
        git(repo, 'config', f'includeIf.gitdir:{gitdir}.path', creds)
        git(repo, 'config', f'includeIf.gitdir:{gitdir}/worktrees/*.path', creds)
        git(repo, 'config', 'includeIf.gitdir:/github/workspace/.git.path',
            f'/github/runner_temp/git-credentials-{UUID}.config')
        return repo

    def plant(self, repo, *pairs):
        for key, value in pairs:
            git(repo, 'config', '--local', key, value)

    def touch_cmd(self):
        return f"sh -c 'echo planted > {self.marker}'"


class Planted(Base):
    """Each planted key: a real command first shown to run (so the plant is no dud), then refused or wiped."""

    def assert_plant_runs(self, repo, *cmd):
        git(repo, *cmd)
        self.assertTrue(os.path.exists(self.marker), 'the planted command did not run: the test plants nothing')
        os.remove(self.marker)

    def assert_refused_then_wiped(self, repo, key):
        code, out = self.run_cli('check', '--path', os.path.relpath(repo, self.ws), env=self.env('github-hosted'))
        self.assertEqual(code, 2, out)
        self.assertIn(key, out)
        self.assertFalse(os.path.exists(self.marker))
        code, out = self.run_cli('prepare', '--path', '.', env=self.env('github-hosted'))   # hosted: no wipe, refused
        self.assertEqual(code, 2, out)
        self.assertTrue(os.path.isdir(os.path.join(repo, '.git')))
        code, out = self.run_cli('prepare', '--path', '.')                                  # self-hosted: wiped
        self.assertEqual(code, 0, out)
        self.assertEqual(os.listdir(self.ws), [])
        # what actions/checkout then runs in the emptied workspace: nothing planted is left to run
        fresh = self.checkout()
        git(fresh, 'status')
        git(fresh, 'checkout', '-q', '-B', 'other')
        self.assertFalse(os.path.exists(self.marker))
        self.assertEqual(self.run_cli('check', '--path', '.', '--require')[0], 0)

    def test_fsmonitor_command(self):
        repo = self.checkout()
        self.plant(repo, ('core.fsmonitor', self.touch_cmd()))
        self.assert_plant_runs(repo, 'status')
        self.assert_refused_then_wiped(repo, 'core.fsmonitor')

    def test_hooks_path(self):
        repo = self.checkout()
        hooks = os.path.join(self.ws, 'hooks')
        os.makedirs(hooks)
        with open(os.path.join(hooks, 'post-checkout'), 'w') as f:
            f.write(f'#!/bin/sh\necho planted > {self.marker}\n')
        os.chmod(os.path.join(hooks, 'post-checkout'), 0o755)
        self.plant(repo, ('core.hooksPath', hooks))
        self.assert_plant_runs(repo, 'checkout', '-q', '-B', 'x')
        self.assert_refused_then_wiped(repo, 'core.hookspath')

    def test_attr_tree_and_merge_driver(self):
        repo = self.checkout()
        with open(os.path.join(repo, '.gitattributes'), 'w') as f:
            f.write('* merge=evil\n')
        git(repo, 'add', '.gitattributes')
        git(repo, 'commit', '-q', '-m', 'attrs')
        git(repo, 'tag', 'attrs')
        git(repo, 'rm', '-q', '.gitattributes')
        git(repo, 'commit', '-q', '-m', 'attrs gone from the tree; attr.tree still reads them')
        self.plant(repo, ('attr.tree', 'attrs'), ('merge.evil.driver', self.touch_cmd()))
        base = git(repo, 'rev-parse', 'HEAD')
        for b, text in (('one', '1\n'), ('two', '2\n')):
            git(repo, 'checkout', '-q', '-b', b, base)
            with open(os.path.join(repo, 'a.txt'), 'w') as f:
                f.write(text)
            git(repo, 'commit', '-q', '-am', b)
        subprocess.run(['git', 'merge', '-q', 'one'], cwd=repo, env=GIT_ENV, capture_output=True)
        self.assertTrue(os.path.exists(self.marker), 'the planted merge driver did not run')
        os.remove(self.marker)
        subprocess.run(['git', 'merge', '--abort'], cwd=repo, env=GIT_ENV, capture_output=True)
        self.assert_refused_then_wiped(repo, 'attr.tree')

    def test_merge_driver_alone_is_refused(self):
        repo = self.checkout()
        self.plant(repo, ('merge.evil.driver', self.touch_cmd()))
        self.assert_refused_then_wiped(repo, 'merge.evil.driver')

    def test_include_of_another_file(self):
        repo = self.checkout()
        other = os.path.join(self.ws, 'other.config')
        git(self.ws, 'config', '--file', other, 'core.fsmonitor', self.touch_cmd())
        self.plant(repo, ('include.path', other))
        self.assert_plant_runs(repo, 'status')
        self.assert_refused_then_wiped(repo, 'include.path')

    def test_an_included_file_is_never_read(self):   # a FIFO no one writes would hang the step
        repo = self.checkout()
        fifo = os.path.join(self.ws, 'pipe.config')
        os.mkfifo(fifo)
        self.plant(repo, ('include.path', fifo))
        r = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'git_clean.py'), 'check', '--path', '.'],
                           cwd=self.ws, text=True, capture_output=True, env=self.env('github-hosted'), timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('include.path', r.stdout)

    def test_include_if_to_a_planted_file(self):
        repo = self.checkout()
        other = os.path.join(self.ws, 'other.config')
        git(self.ws, 'config', '--file', other, 'core.fsmonitor', self.touch_cmd())
        self.plant(repo, (f'includeIf.gitdir:{repo}/.git.path', other))
        self.assert_plant_runs(repo, 'status')
        self.assert_refused_then_wiped(repo, 'includeif.gitdir:')

    def test_credentials_include_with_more_than_the_header(self):
        """The include checkout writes is allowed, but only to a file that holds nothing but the token header."""
        repo = self.checkout()
        creds = os.path.join(self.temp, f'git-credentials-{UUID}.config')
        git(self.ws, 'config', '--file', creds, 'core.fsmonitor', self.touch_cmd())
        self.assert_plant_runs(repo, 'status')
        self.assert_refused_then_wiped(repo, 'core.fsmonitor')

    def test_ssh_command_filter_and_diff_drivers(self):
        for key in ('core.sshCommand', 'filter.evil.smudge', 'diff.evil.textconv', 'diff.evil.command',
                    'core.pager', 'remote.origin.uploadpack', 'core.attributesFile', 'alias.st'):
            with self.subTest(key=key):
                self.rm(self.ws)
                os.makedirs(self.ws)
                repo = self.checkout()
                self.plant(repo, (key, self.touch_cmd()))
                self.assert_refused_then_wiped(repo, key.lower())

    def test_config_worktree_is_read_too(self):
        repo = self.checkout()
        self.plant(repo, ('extensions.worktreeConfig', 'true'))
        git(repo, 'config', '--worktree', 'core.fsmonitor', self.touch_cmd())
        self.assert_plant_runs(repo, 'status')
        self.assert_refused_then_wiped(repo, 'config.worktree')

    def test_commondir_points_git_elsewhere(self):
        repo = self.checkout()
        with open(os.path.join(repo, '.git', 'commondir'), 'w') as f:
            f.write(self.outside + '\n')
        self.assert_refused_then_wiped(repo, 'commondir')

    def test_dot_git_file_and_symlink(self):
        """A worktree's or submodule's .git FILE points git elsewhere; a .git symlink too."""
        elsewhere = os.path.join(self.outside, 'repo')
        git(self.outside, 'init', '-q', elsewhere)
        for kind in ('file', 'symlink'):
            with self.subTest(kind=kind):
                self.rm(self.ws)
                os.makedirs(self.ws)
                dot = os.path.join(self.ws, '.git')
                if kind == 'file':
                    with open(dot, 'w') as f:
                        f.write(f'gitdir: {elsewhere}/.git\n')
                else:
                    os.symlink(os.path.join(elsewhere, '.git'), dot)
                code, out = self.run_cli('check', '--path', '.', env=self.env('github-hosted'))
                self.assertEqual(code, 2, out)
                self.assertIn('not a folder', out)
                self.assertEqual(self.run_cli('prepare', '--path', '.')[0], 0)
                self.assertFalse(os.path.lexists(dot))
                self.assertTrue(os.path.isdir(os.path.join(elsewhere, '.git')))   # the target is outside: kept

    def test_files_that_change_history_or_objects_are_refused(self):
        """grafts change a commit's parents (--no-replace-objects does not turn them off), alternates add another
        repository's objects, info/attributes changes how a file merges or diffs. actions/checkout writes none."""
        repo = self.checkout()
        git(repo, 'commit', '-q', '--allow-empty', '-m', 'b')
        os.makedirs(os.path.join(repo, '.git', 'info'), exist_ok=True)
        with open(os.path.join(repo, '.git', 'info', 'grafts'), 'w') as f:
            f.write(git(repo, 'rev-parse', 'HEAD') + '\n')
        self.assertEqual(git(repo, *G.GIT_SAFE, 'rev-list', '--count', 'HEAD'), '1', 'the planted graft did nothing')
        self.assert_refused_then_wiped(repo, 'info/grafts')
        for name, text in (('info/attributes', '* merge=union\n'), ('objects/info/alternates', self.outside + '\n'),
                           ('objects/info/http-alternates', 'https://example.com/objects\n')):
            with self.subTest(name=name):
                self.rm(self.ws)
                os.makedirs(self.ws)
                repo = self.checkout()
                path = os.path.join(repo, '.git', *name.split('/'))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w') as f:
                    f.write(text)
                self.assert_refused_then_wiped(repo, name)

    def test_the_refusal_says_what_to_do_either_way(self):   # an earlier job's key, or one checkout itself wrote
        repo = self.checkout()
        self.plant(repo, ('core.sshCommand', 'ssh -i key'))
        code, out = self.run_cli('check', '--path', '.', env=self.env('github-hosted'))
        self.assertEqual(code, 2, out)
        self.assertIn('run fork-ci/actions/git-clean before actions/checkout', out)
        self.assertIn('Written by actions/checkout itself', out)

    def test_unreadable_config_is_refused(self):
        repo = self.checkout()
        with open(os.path.join(repo, '.git', 'config'), 'a') as f:
            f.write('[core\n\tbroken\n')
        code, out = self.run_cli('check', '--path', '.', env=self.env('github-hosted'))
        self.assertEqual(code, 2, out)
        self.assertIn('cannot be read', out)


class Allowed(Base):
    def test_what_checkout_writes_passes(self):
        repo = self.checkout()
        self.plant(repo, ('core.sparseCheckout', 'true'), ('core.sparseCheckoutCone', 'false'),
                   ('extensions.worktreeConfig', 'true'), ('remote.origin.promisor', 'true'),
                   ('remote.origin.partialclonefilter', 'blob:none'), ('lfs.repositoryformatversion', '0'),
                   ('filter.lfs.clean', 'git-lfs clean -- %f'), ('filter.lfs.smudge', 'git-lfs smudge -- %f'),
                   ('filter.lfs.process', 'git-lfs filter-process'), ('filter.lfs.required', 'true'),
                   ('http.https://github.com/.extraheader', 'AUTHORIZATION: basic eDp5'),
                   ('submodule.lib.url', 'https://github.com/owner/lib'), ('submodule.lib.active', 'true'),
                   ('submodule.ssh.url', 'git@github.com:owner/lib.git'),
                   ('user.name', 'ci'), ('user.email', 'ci@example.com'))
        git(repo, 'config', '--worktree', 'core.sparseCheckout', 'true')
        self.assertEqual(G.problems(repo, self.env()), [])
        code, out = self.run_cli('check', '--path', '.', '--require', env=self.env('github-hosted'))
        self.assertEqual(code, 0, out)

    def test_checkouts_own_sparse_checkout_disable_passes(self):
        # actions/checkout runs `git sparse-checkout disable` whenever its sparse-checkout input is empty, then unsets
        # extensions.worktreeConfig. The runner's own git does it here: git 2.43 writes core.sparseCheckout,
        # core.sparseCheckoutCone and index.sparse to config.worktree even in a new repository.
        repo = self.checkout()
        git(repo, 'sparse-checkout', 'disable')
        git(repo, 'config', '--local', '--unset', 'extensions.worktreeConfig')
        self.assertEqual(G.problems(repo, self.env()), [])
        code, out = self.run_cli('check', '--path', '.', '--require', env=self.env('github-hosted'))
        self.assertEqual(code, 0, out)

    def test_checkouts_own_sparse_checkout_set_passes(self):   # the sparse-checkout input, cone and not
        for cone in ('--cone', '--no-cone'):
            with self.subTest(cone=cone):
                self.rm(self.ws)
                os.makedirs(self.ws)
                repo = self.checkout()
                git(repo, 'sparse-checkout', 'set', cone, 'a.txt' if cone == '--no-cone' else 'd')
                self.assertEqual(G.problems(repo, self.env()), [])

    def test_the_switches_that_turn_auto_maintenance_off_pass_off_only(self):
        """Fork CI's tests make each repository from .github/scripts/fork-ci-git-template, whose config turns git's
        auto maintenance off: switches that run nothing. Only the off value passes."""
        repo = self.checkout()
        self.plant(repo, ('maintenance.auto', 'false'), ('receive.autogc', 'false'))
        self.assertEqual(G.problems(repo, self.env()), [])
        for key in ('maintenance.auto', 'receive.autogc'):
            with self.subTest(key=key):
                self.plant(repo, (key, 'true'))
                found = G.problems(repo, self.env())
                self.assertEqual(len(found), 1, found)
                self.assertIn(f"{key} = 'true', not a value actions/checkout writes", found[0])
                self.plant(repo, (key, 'false'))

    def test_index_sparse_holds_a_boolean_only(self):
        repo = self.checkout()
        git(repo, 'sparse-checkout', 'disable')
        git(repo, 'config', '--worktree', 'index.sparse', 'sh -c x')
        found = G.problems(repo, self.env())
        self.assertEqual(len(found), 1, found)
        self.assertIn("index.sparse = 'sh -c x', not a value actions/checkout writes", found[0])

    def test_values_are_checked_not_only_keys(self):
        for key, value in (('gc.auto', '1'), ('remote.origin.url', 'ext::sh -c touch% /tmp/x'),
                           ('filter.lfs.smudge', 'sh -c x'), ('branch.main.remote', '.'),
                           ('core.bare', 'true'), ('user.name', 'a\nb'),
                           (f'includeIf.gitdir:{self.ws}/.git.path', f'{self.temp}/git-credentials-x.config'),
                           (f'includeIf.gitdir:{self.ws}/.git.path', f'{self.outside}/git-credentials-{UUID}.config'),
                           (f'includeIf.gitdir:{self.ws}/.git.path', f'{self.temp}/git-credentials-{UUID[:-1]}.config'),
                           ('include.path', self.creds), ('includeIf.onbranch:main.path', self.creds),
                           ('http.https://github.com/.extraheader', 'AUTHORIZATION: bearer eDp5'),
                           ('http.https://github.com/.extraheader', 'AUTHORIZATION: basic eDp5 x'),
                           ('submodule.lib.url', 'ext::sh -c touch% /tmp/x'), ('submodule.lib.url', 'file:///tmp/x'),
                           ('submodule.lib.url', 'https://user@example.com/x'),
                           ('submodule.lib.url', 'git@-oProxyCommand:y')):
            with self.subTest(key=key, value=value):
                self.rm(self.ws)
                os.makedirs(self.ws)
                repo = self.checkout()
                if 'git-credentials' in value and os.path.dirname(value) == self.temp:
                    self.header_only(value)
                self.plant(repo, (key, value))
                self.assertTrue(G.problems(repo, self.env()), (key, value))

    @property
    def creds(self):
        return os.path.join(self.temp, f'git-credentials-{UUID}.config')

    def header_only(self, path):
        if os.path.exists(path):
            os.remove(path)
        git(self.d, 'config', '--file', path, 'http.https://github.com/.extraheader', 'AUTHORIZATION: basic eDp5')

    def test_the_token_file_holds_only_the_token_header_value(self):
        repo = self.checkout()
        os.remove(self.creds)
        git(self.d, 'config', '--file', self.creds, 'http.https://github.com/.extraheader', 'AUTHORIZATION: bearer x')
        self.assertTrue(G.problems(repo, self.env()))

    def shallow_checkout(self, detached):
        """What actions/checkout does with fetch-depth 1, its default: init, fetch one ref with --depth=1, check it out
        (detached on pull_request, on a branch on push)."""
        src = os.path.join(self.d, 'src')
        git(self.d, 'init', '-q', '-b', 'main', src)
        for n in ('a', 'b', 'c'):
            git(src, 'commit', '-q', '--allow-empty', '-m', n)
        repo = self.ws
        git(repo, 'init', '-q')
        git(repo, 'remote', 'add', 'origin', 'https://github.com/owner/repo')
        git(repo, 'fetch', '-q', '--no-tags', '--depth=1', f'file://{src}', '+refs/heads/main:refs/remotes/origin/main')
        if detached:
            git(repo, 'checkout', '-q', '--detach', 'refs/remotes/origin/main')
        else:
            git(repo, 'checkout', '-q', '-B', 'main', 'refs/remotes/origin/main')
        return repo, src

    def test_a_fetch_depth_1_checkout_passes(self):
        for detached in (True, False):
            with self.subTest(detached=detached):
                self.rm(self.ws)
                self.rm(os.path.join(self.d, 'src'))
                os.makedirs(self.ws)
                repo, _ = self.shallow_checkout(detached)
                with open(os.path.join(repo, '.git', 'shallow')) as f:
                    self.assertEqual(f.read(), git(repo, 'rev-parse', 'HEAD') + '\n')   # what checkout leaves
                code, out = self.run_cli('check', '--path', '.', '--require', env=self.env('github-hosted'))
                self.assertEqual(code, 0, out)

    def test_any_other_shallow_file_is_refused(self):
        """shallow cuts history at the commits it names: only the one commit of a depth-1 checkout (HEAD) passes."""
        def deeper(repo, src):   # a depth-2 fetch: the boundary is HEAD's parent
            git(repo, 'fetch', '-q', '--no-tags', '--depth=2', f'file://{src}', '+refs/heads/main:refs/remotes/origin/main')

        def parent(repo, src):   # the history cut below HEAD, in a full clone
            self.rm(os.path.join(repo, '.git'))
            git(repo, 'init', '-q')
            git(repo, 'fetch', '-q', '--no-tags', f'file://{src}', '+refs/heads/main:refs/remotes/origin/main')
            git(repo, 'checkout', '-q', '--detach', 'refs/remotes/origin/main')
            self.write_shallow(repo, git(src, 'rev-parse', 'HEAD~1') + '\n')

        cases = (('depth 2', deeper), ('parent', parent),
                 ('two lines', lambda repo, src: self.write_shallow(repo, git(repo, 'rev-parse', 'HEAD') + '\n' +
                                                                     git(src, 'rev-parse', 'HEAD~1') + '\n')),
                 ('empty', lambda repo, src: self.write_shallow(repo, '')),
                 ('no newline', lambda repo, src: self.write_shallow(repo, git(repo, 'rev-parse', 'HEAD'))),
                 ('symlink', lambda repo, src: self.link_shallow(repo)))
        for name, make in cases:
            with self.subTest(case=name):
                self.rm(self.ws)
                self.rm(os.path.join(self.d, 'src'))
                os.makedirs(self.ws)
                repo, src = self.shallow_checkout(True)
                make(repo, src)
                code, out = self.run_cli('check', '--path', '.', '--require', env=self.env('github-hosted'))
                self.assertEqual(code, 2, out)
                self.assertIn('shallow', out)

    def write_shallow(self, repo, text):
        with open(os.path.join(repo, '.git', 'shallow'), 'w') as f:
            f.write(text)

    def link_shallow(self, repo):
        path = os.path.join(repo, '.git', 'shallow')
        real = os.path.join(self.d, 'shallow')
        os.rename(path, real)
        os.symlink(real, path)

    def test_no_checkout_yet(self):
        """GitHub-hosted, before actions/checkout: an empty workspace has nothing to check; --require wants a .git."""
        self.assertEqual(self.run_cli('prepare', '--path', '.', env=self.env('github-hosted'))[0], 0)
        code, out = self.run_cli('check', '--path', '.', '--require', env=self.env('github-hosted'))
        self.assertEqual(code, 2, out)
        self.assertIn('no .git', out)


class Wipe(Base):
    def fill(self):
        repo = self.checkout()
        os.makedirs(os.path.join(self.ws, 'sub', 'deep'))
        with open(os.path.join(self.ws, 'sub', 'deep', 'f'), 'w') as f:
            f.write('x')
        os.symlink(self.outside, os.path.join(self.ws, 'link-out'))                  # a symlink to outside
        os.symlink(os.path.join(self.outside, 'keep'), os.path.join(self.ws, 'sub', 'file-link'))
        ro = os.path.join(repo, '.git', 'readonly')                                   # a read-only file in .git
        with open(ro, 'w') as f:
            f.write('x')
        os.chmod(ro, 0o400)
        os.makedirs(os.path.join(repo, '.git', 'locked', 'in'))                       # a read-only folder in .git
        with open(os.path.join(repo, '.git', 'locked', 'in', 'f'), 'w') as f:
            f.write('x')
        os.chmod(os.path.join(repo, '.git', 'locked', 'in'), 0o500)
        os.chmod(os.path.join(repo, '.git', 'locked'), 0o000)
        return repo

    def assert_outside_kept(self):
        self.assertEqual(sorted(os.listdir(self.outside)), ['keep'])
        with open(os.path.join(self.outside, 'keep')) as f:
            self.assertEqual(f.read(), 'keep\n')
        self.assertTrue(os.path.isdir(self.temp))
        self.assertTrue(os.path.isdir(self.ws))

    def test_self_hosted_empties_the_workspace_only(self):
        self.fill()
        code, out = self.run_cli('prepare', '--path', '.')
        self.assertEqual(code, 0, out)
        self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def test_again_and_on_an_empty_workspace(self):
        self.fill()
        for _ in range(3):   # two jobs in a row on one runner, then an empty one
            self.assertEqual(self.run_cli('prepare', '--path', '.')[0], 0)
            self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def test_unknown_runner_counts_as_self_hosted(self):
        self.fill()
        self.assertEqual(self.run_cli('prepare', '--path', '.', env=self.env(None))[0], 0)
        self.assertEqual(os.listdir(self.ws), [])

    def test_github_hosted_keeps_files(self):
        self.checkout()
        self.assertEqual(self.run_cli('prepare', '--path', '.', env=self.env('github-hosted'))[0], 0)
        self.assertIn('a.txt', os.listdir(self.ws))

    def test_refuses_a_workspace_it_cannot_trust(self):
        self.fill()
        before = sorted(os.listdir(self.ws))
        for bad in ({'GITHUB_WORKSPACE': None}, {'GITHUB_WORKSPACE': 'proj'}, {'GITHUB_WORKSPACE': '/'},
                    {'GITHUB_WORKSPACE': self.d},                          # HOME
                    {'GITHUB_WORKSPACE': self.outside},                    # not inside RUNNER_WORKSPACE
                    {'GITHUB_WORKSPACE': self.runner},                     # RUNNER_WORKSPACE itself
                    {'GITHUB_WORKSPACE': os.path.join(self.ws, 'nope')},   # missing
                    {'GITHUB_WORKSPACE': os.path.join(self.d, '_work'), 'RUNNER_WORKSPACE': None},
                    {'RUNNER_WORKSPACE': None},                            # self-hosted: the runner always sets it
                    {'RUNNER_WORKSPACE': 'proj'},
                    {'HOME': os.path.join(self.ws, 'sub')},
                    {'RUNNER_TEMP': os.path.join(self.ws, 'sub')},
                    {'RUNNER_TOOL_CACHE': os.path.join(self.ws, 'sub')}):
            with self.subTest(bad=bad):
                code, out = self.run_cli('prepare', '--path', '.', env=self.env(**bad))
                self.assertEqual(code, 2, out)
                self.assertIn('refused', out)
                for name in ('HOME', 'RUNNER_TEMP', 'RUNNER_TOOL_CACHE'):
                    if name in bad:
                        self.assertIn(f'holds {name}', out)
                if bad.get('GITHUB_WORKSPACE') in (self.outside, self.runner):
                    self.assertIn('is not inside RUNNER_WORKSPACE', out)
                self.assertEqual(sorted(os.listdir(self.ws)), before)
        self.assert_outside_kept()

    def test_a_symlinked_runner_workspace_is_refused(self):
        """An earlier job swapped RUNNER_WORKSPACE (_work/<repo>) for a symlink: realpath follows it on both sides, so
        only the real path of the runner's work folder tells."""
        elsewhere = os.path.join(self.d, 'elsewhere')
        os.makedirs(os.path.join(elsewhere, 'proj'))
        with open(os.path.join(elsewhere, 'proj', 'f'), 'w') as f:
            f.write('x')
        self.rm(self.runner)
        os.symlink(elsewhere, self.runner)
        code, out = self.run_cli('prepare', '--path', '.')
        self.assertEqual(code, 2, out)
        self.assertIn('a symlink below RUNNER_WORKSPACE', out)
        self.assertEqual(os.listdir(os.path.join(elsewhere, 'proj')), ['f'])

    def test_a_symlink_between_the_runner_workspace_and_the_workspace_is_refused(self):
        other = os.path.join(self.runner, 'other', 'proj')
        os.makedirs(other)
        with open(os.path.join(other, 'f'), 'w') as f:
            f.write('x')
        os.symlink(os.path.join(self.runner, 'other'), os.path.join(self.runner, 'via'))
        code, out = self.run_cli('prepare', '--path', '.',
                                 env=self.env(GITHUB_WORKSPACE=os.path.join(self.runner, 'via', 'proj')))
        self.assertEqual(code, 2, out)
        self.assertEqual(os.listdir(other), ['f'])

    def test_a_very_deep_tree_is_removed(self):
        """Deeper than Python's recursion limit and longer than PATH_MAX: the next job is not stuck behind it."""
        fd = os.open(self.ws, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for _ in range(2500):
                os.mkdir('d', dir_fd=fd)
                down = os.open('d', os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = down
            os.close(os.open('f', os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd))
            os.symlink(self.outside, 'out', dir_fd=fd)
        finally:
            os.close(fd)
        code, out = self.run_cli('prepare', '--path', '.')
        self.assertEqual(code, 0, out)
        self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def test_symlinked_workspace_is_refused(self):
        link = os.path.join(self.runner, 'linked')
        os.symlink(self.outside, link)
        code, out = self.run_cli('prepare', '--path', '.', env=self.env(GITHUB_WORKSPACE=link))
        self.assertEqual(code, 2, out)
        self.assert_outside_kept()

    def test_symlink_to_a_folder_inside_the_runner_workspace_is_refused(self):   # never followed, even inside
        other = os.path.join(self.runner, 'other')
        os.makedirs(other)
        with open(os.path.join(other, 'f'), 'w') as f:
            f.write('x')
        link = os.path.join(self.runner, 'linked')
        os.symlink(other, link)
        code, out = self.run_cli('prepare', '--path', '.', env=self.env(GITHUB_WORKSPACE=link))
        self.assertEqual(code, 2, out)
        self.assertIn('is a symlink', out)
        self.assertEqual(os.listdir(other), ['f'])

    def test_workspace_that_holds_the_action_is_refused(self):   # e.g. a local action path run from the workspace
        self.fill()
        own = os.path.join(self.ws, 'action')
        os.makedirs(own)
        shutil.copy(os.path.join(HERE, 'git_clean.py'), own)
        before = sorted(os.listdir(self.ws))
        r = subprocess.run([sys.executable, '-I', os.path.join(own, 'git_clean.py'), 'prepare'], cwd=self.ws,
                           text=True, capture_output=True, env=self.env())
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('holds this action', r.stdout)
        self.assertEqual(sorted(os.listdir(self.ws)), before)

    def test_the_root_is_refused_by_name(self):   # checked without removing anything
        self.assertEqual(G.workspace({'GITHUB_WORKSPACE': '/'}), (None, 'GITHUB_WORKSPACE is /'))

    def test_stops_half_way_then_runs_again(self):
        """A delete that fails stops the step red (checkout never runs on a half-emptied workspace); the next run
        finishes the job."""
        self.fill()
        real = os.unlink
        calls = []

        def flaky(p, *a, **kw):
            calls.append(p)
            if len(calls) == 2:
                raise PermissionError(13, 'denied', p)
            return real(p, *a, **kw)

        with unittest.mock.patch.object(G.os, 'unlink', flaky):
            why = G.wipe(self.env())
        self.assertIn('could not remove', why)
        self.assertNotEqual(os.listdir(self.ws), [])
        self.assertIsNone(G.wipe(self.env()))
        self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def tree(self, *files):
        for f in files:
            os.makedirs(os.path.dirname(os.path.join(self.ws, f)), exist_ok=True)
            with open(os.path.join(self.ws, f), 'w') as out:
                out.write('x')

    def test_a_folder_moved_out_during_the_wipe_stops_it_there(self):
        """Another process moves the folder the wipe is in out of the workspace: going up by `..` then lands outside.
        The moved folder is emptied (it was the workspace's), nothing where it landed is; the next run finishes."""
        self.tree('a/b/trigger', 'a/b/z', 'a/c/f')
        moved, real = os.path.join(self.outside, 'b'), os.unlink

        def unlink(name, *a, **kw):
            if name == 'trigger' and not os.path.exists(moved):
                os.rename(os.path.join(self.ws, 'a', 'b'), moved)
            return real(name, *a, **kw)

        with unittest.mock.patch.object(G.os, 'unlink', unlink):
            why = G.wipe(self.env())
        self.assertIn('moved out of the workspace', why or '')
        self.assertEqual(sorted(os.listdir(self.outside)), ['b', 'keep'])
        self.assertEqual(os.listdir(moved), [])
        os.rmdir(moved)
        self.assert_outside_kept()
        self.assertIsNone(G.wipe(self.env()))   # runs again: what is left goes
        self.assertEqual(os.listdir(self.ws), [])

    def swap_for_symlink(self, folder, target):
        """lstat that, once, swaps the folder `folder` for a symlink to `target` right after it reported a folder."""
        real, path = os.lstat, os.path.join(self.ws, folder)

        def lstat(name, *a, **kw):
            st = real(name, *a, **kw)
            if kw.get('dir_fd') is not None and name == os.path.basename(path) and not os.path.islink(path):
                os.chmod(path, 0o700)   # a read-only folder cannot be moved; its owner can make it writable first
                os.rename(path, os.path.join(self.d, 'swapped'))
                os.symlink(target, path)
            return st
        return unittest.mock.patch.object(G.os, 'lstat', lstat)

    def test_a_folder_swapped_for_a_symlink_is_not_entered(self):   # O_NOFOLLOW on every folder open
        self.tree('sub/victim/f')
        with self.swap_for_symlink('sub/victim', self.outside):
            why = G.wipe(self.env())
        self.assertIn('could not remove', why or '')
        self.assert_outside_kept()
        self.assertIsNone(G.wipe(self.env()))   # runs again: the symlink is removed as a link
        self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def test_a_read_only_folder_swapped_for_a_symlink_keeps_the_targets_mode(self):
        """The chmod that makes a read-only folder writable must not follow a symlink swapped in for it."""
        keep = os.path.join(self.outside, 'keep')
        os.chmod(keep, 0o600)
        self.tree('sub/locked/f')
        os.chmod(os.path.join(self.ws, 'sub', 'locked'), 0o500)
        with self.swap_for_symlink('sub/locked', keep):
            why = G.wipe(self.env())
        self.assertIn('could not remove', why or '')
        self.assertEqual(stat.S_IMODE(os.stat(keep).st_mode), 0o600)
        self.assert_outside_kept()
        self.assertIsNone(G.wipe(self.env()))
        self.assertEqual((os.listdir(self.ws), stat.S_IMODE(os.stat(keep).st_mode)), ([], 0o600))

    def test_a_symlinked_work_folder_is_refused(self):
        """An earlier job swapped the runner's work folder (_work, above RUNNER_WORKSPACE) for a symlink: realpath
        follows it on both sides, so it is refused by name."""
        elsewhere = os.path.join(self.d, 'elsewhere')
        os.makedirs(os.path.join(elsewhere, 'proj', 'proj'))
        with open(os.path.join(elsewhere, 'proj', 'proj', 'f'), 'w') as f:
            f.write('x')
        work = os.path.join(self.d, '_work')
        self.rm(work)
        os.symlink(elsewhere, work)
        code, out = self.run_cli('prepare', '--path', '.')
        self.assertEqual(code, 2, out)
        self.assertIn('(above RUNNER_WORKSPACE) is a symlink', out)
        self.assertIn('config.sh --work <real path>', out)   # the refusal says how to fix it
        self.assertEqual(os.listdir(os.path.join(elsewhere, 'proj', 'proj')), ['f'])

    def test_each_folder_is_listed_once(self):   # a re-listing after each child is quadratic in a wide folder
        self.tree(*(f'w{i:03}/in/f' for i in range(40)), 'top')
        real, listed = os.listdir, []

        def listdir(p='.'):
            listed.append(p)
            return real(p)

        with unittest.mock.patch.object(G.os, 'listdir', listdir):
            self.assertIsNone(G.wipe(self.env()))
        self.assertEqual(os.listdir(self.ws), [])
        self.assertEqual(len([p for p in listed if isinstance(p, int)]), 1 + 40 + 40)

    def old_glibc(self):
        """os.chmod as Python behaves on glibc older than 2.32: fchmodat(AT_SYMLINK_NOFOLLOW) answers ENOTSUP for every
        path, which Python raises as ValueError (with dir_fd)."""
        real = os.chmod

        def chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
            if not follow_symlinks:
                raise ValueError('chmod: cannot use dir_fd and follow_symlinks together')
            return real(path, mode, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        return unittest.mock.patch.object(G.os, 'chmod', chmod)

    def test_old_glibc_read_only_folders_are_emptied(self):
        """A read-only folder (a Go module cache, `chmod -R a-w`) is emptied on glibc < 2.32 too, through the O_PATH
        fallback: otherwise it stops every run red until a person deletes it."""
        self.fill()   # a 0o000 folder holding a 0o500 one
        self.tree('gomod/pkg@v1/go.mod')
        os.chmod(os.path.join(self.ws, 'gomod', 'pkg@v1'), 0o555)
        os.chmod(os.path.join(self.ws, 'gomod'), 0o555)
        with self.old_glibc():
            self.assertIsNone(G.wipe(self.env()))
        self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def test_old_glibc_a_read_only_folder_swapped_for_a_symlink_keeps_the_targets_mode(self):
        """The fallback opens the name with O_NOFOLLOW and requires a folder: a symlink swapped in is not followed."""
        for target in ('keep', ''):   # a file, and a folder, outside
            with self.subTest(target=target):
                victim = os.path.join(self.outside, target)
                os.chmod(victim, 0o600 if target else 0o755)
                self.tree('sub/locked/f')
                os.chmod(os.path.join(self.ws, 'sub', 'locked'), 0o500)
                with self.old_glibc(), self.swap_for_symlink('sub/locked', victim):
                    why = G.wipe(self.env())
                self.assertIn('could not remove', why or '')
                self.assertIn('its mode is not changed', why)
                self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o600 if target else 0o755)
                self.assert_outside_kept()
                with self.old_glibc():
                    self.assertIsNone(G.wipe(self.env()))   # runs again: the symlink goes as a link
                self.assertEqual(os.listdir(self.ws), [])
                self.rm(os.path.join(self.d, 'swapped'))

    def test_old_glibc_a_folder_swapped_after_the_o_path_open_keeps_the_targets_mode(self):
        """The fallback changes the mode through the O_PATH fd it opened, never by name: a symlink swapped in between
        that open and the chmod is not followed (the folder the fd holds, moved aside, gets the mode)."""
        victim = os.path.join(self.outside, 'keep')
        os.chmod(victim, 0o600)
        self.tree('sub/locked/f')
        locked = os.path.join(self.ws, 'sub', 'locked')
        os.chmod(locked, 0o500)
        inode, real, aside = os.stat(locked).st_ino, os.fstat, os.path.join(self.d, 'swapped')

        def fstat(fd):
            st = real(fd)
            if st.st_ino == inode and not os.path.lexists(aside):   # make_writable checks the O_PATH fd: swap now
                os.chmod(locked, 0o700)   # a read-only folder cannot be moved; its owner can make it writable first
                os.rename(locked, aside)
                os.chmod(aside, 0o500)
                os.symlink(victim, locked)
            return st

        with self.old_glibc(), unittest.mock.patch.object(G.os, 'fstat', fstat):
            why = G.wipe(self.env())
        self.assertIn('could not remove', why or '')
        self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(aside).st_mode), 0o700)   # the fd's folder got it
        self.assert_outside_kept()
        with self.old_glibc():
            self.assertIsNone(G.wipe(self.env()))   # runs again: the symlink goes as a link
        self.assertEqual(os.listdir(self.ws), [])
        self.rm(aside)

    def swap_after_the_check(self, swapped):
        """Another process swaps the folder `swapped` (the work folder, RUNNER_WORKSPACE or the workspace) for a symlink
        right after workspace() checked the paths: the wipe opens the workspace one name at a time from the work
        folder, never through a symlink. Nothing where the link points is emptied; the next run is refused by path
        until the link is gone, then empties the workspace."""
        self.tree('f', 'sub/g')
        elsewhere = os.path.join(self.d, 'elsewhere')
        inner = os.path.normpath(os.path.join(elsewhere, os.path.relpath(self.ws, swapped)))
        os.makedirs(inner)
        with open(os.path.join(inner, 'victim'), 'w') as f:
            f.write('x')
        aside, real = os.path.join(self.d, 'aside'), G.workspace

        def workspace(env):
            out = real(env)
            os.rename(swapped, aside)
            os.symlink(elsewhere, swapped)
            return out

        with unittest.mock.patch.object(G, 'workspace', workspace):
            why = G.wipe(self.env())
        self.assertEqual(os.listdir(inner), ['victim'])
        self.assertIn('cannot be opened without following a symlink', why or '')
        self.assertIn(swapped, why)
        self.assertIn('refused', G.wipe(self.env()))   # runs again: refused by path while the link stays
        self.assertEqual(os.listdir(inner), ['victim'])
        os.unlink(swapped)
        os.rename(aside, swapped)
        self.assertEqual(sorted(os.listdir(self.ws)), ['f', 'sub'])   # nothing was removed
        self.assert_outside_kept()
        self.assertIsNone(G.wipe(self.env()))   # put back: the next run empties it
        self.assertEqual((os.listdir(self.ws), os.listdir(inner)), ([], ['victim']))

    def test_the_work_folder_swapped_after_the_check_is_not_followed(self):
        self.swap_after_the_check(os.path.join(self.d, '_work'))

    def test_the_runner_workspace_swapped_after_the_check_is_not_followed(self):
        self.swap_after_the_check(self.runner)

    def test_the_workspace_swapped_after_the_check_is_not_followed(self):   # O_NOFOLLOW on the last name: as before
        self.swap_after_the_check(self.ws)

    def test_a_workspace_moved_away_after_the_check_is_not_touched(self):
        """The workspace is moved out and a new folder made in its place after the check: the wipe empties the folder
        at the workspace's place, never the one moved away."""
        self.tree('f', 'sub/g')
        aside, real = os.path.join(self.outside, 'moved'), G.workspace

        def workspace(env):
            out = real(env)
            os.rename(self.ws, aside)
            os.mkdir(self.ws)
            with open(os.path.join(self.ws, 'new'), 'w') as f:
                f.write('x')
            return out

        with unittest.mock.patch.object(G, 'workspace', workspace):
            self.assertIsNone(G.wipe(self.env()))
        self.assertEqual((os.listdir(self.ws), sorted(os.listdir(aside))), ([], ['f', 'sub']))

    def test_a_mount_point_inside_the_workspace_is_refused_before_anything_is_removed(self):
        """A bind mount of a folder on the same file system has the workspace's device, so the walk's device check
        would enter it and empty its source: every mount point inside the workspace is refused up front (root mounts
        one; a test cannot, so /proc/self/mountinfo is given)."""
        self.tree('my mnt/f', 'other/f')
        info = os.path.join(self.d, 'mountinfo')
        esc = lambda p: p.replace('\\', '\\134').replace(' ', '\\040')
        lines = [f'22 1 8:1 / / rw - ext4 /dev/sda1 rw',
                 f'40 22 8:1 {esc(self.outside)} {esc(self.ws)} rw - ext4 /dev/sda1 rw',   # the workspace itself: fine
                 f'41 22 8:1 {esc(self.outside)} {esc(os.path.join(self.ws, "my mnt"))} rw - ext4 /dev/sda1 rw',
                 f'42 22 8:1 / {esc(self.outside)} rw - ext4 /dev/sda1 rw']                  # outside: fine
        with open(info, 'w') as f:
            f.write('\n'.join(lines) + '\n')
        before = sorted(os.listdir(self.ws))
        with unittest.mock.patch.object(G, 'MOUNTINFO', info):
            why = G.wipe(self.env())
            self.assertEqual(why, f'refused to empty the workspace: {os.path.join(self.ws, "my mnt")} is mounted '
                                  f'inside the workspace: unmount it first')
            self.assertEqual(sorted(os.listdir(self.ws)), before)   # nothing removed
            self.assertEqual(G.wipe(self.env()), why)                # runs again: refused the same way
        self.assertEqual(G.mounts_inside(self.ws), [])               # this test machine: none
        with unittest.mock.patch.object(G, 'MOUNTINFO', os.path.join(self.d, 'missing')):
            self.assertIsNone(G.wipe(self.env()))   # unmounted (or no /proc): the next run empties it
        self.assertEqual(os.listdir(self.ws), [])
        self.assert_outside_kept()

    def test_another_file_system_is_not_entered(self):
        """A mount point inside the workspace (root sets one up; a test cannot): the folder reports another device."""
        self.tree('mnt/f', 'other/f')
        mount, real = os.stat(os.path.join(self.ws, 'mnt')).st_ino, os.fstat

        def fstat(fd):
            st = real(fd)
            return types.SimpleNamespace(st_dev=st.st_dev + 1, st_ino=st.st_ino) if st.st_ino == mount else st

        with unittest.mock.patch.object(G.os, 'fstat', fstat):
            why = G.wipe(self.env())
            self.assertIn('another device (a mount or btrfs subvolume)', why or '')
            self.assertIn(os.path.join(self.ws, 'mnt'), why)
            self.assertEqual(os.listdir(os.path.join(self.ws, 'mnt')), ['f'])
            self.assertEqual(G.wipe(self.env()), why)   # runs again: refused the same way while the mount is there
        self.assertIsNone(G.wipe(self.env()))   # unmounted: the next run empties it
        self.assertEqual(os.listdir(self.ws), [])

    def test_a_read_only_folder_on_another_device_keeps_its_mode(self):
        """The device is checked from the folder's lstat before its mode is changed: a read-only mount keeps its mode."""
        self.tree('mnt/f')
        mnt = os.path.join(self.ws, 'mnt')
        os.chmod(mnt, 0o555)
        self.addCleanup(os.chmod, mnt, 0o700)
        real = os.lstat

        def lstat(name, *a, **kw):
            st = real(name, *a, **kw)
            if kw.get('dir_fd') is not None and name == 'mnt':
                return types.SimpleNamespace(st_dev=st.st_dev + 1, st_ino=st.st_ino, st_mode=st.st_mode)
            return st

        with unittest.mock.patch.object(G.os, 'lstat', lstat):
            why = G.wipe(self.env())
        self.assertIn('another device (a mount or btrfs subvolume)', why or '')
        self.assertIn(mnt, why)
        self.assertEqual(stat.S_IMODE(os.stat(mnt).st_mode), 0o555)
        self.assertEqual(os.listdir(mnt), ['f'])

    @unittest.skipIf(os.geteuid() == 0, 'root reads every folder')
    def test_work_folders_with_search_permission_only_are_passed_through(self):
        """The folders above the workspace need only search (x) permission, as a path walk does: they are opened with
        O_PATH, only the workspace itself is listed."""
        self.tree('f')
        work = os.path.join(self.d, '_work')
        for p in (work, self.runner):
            os.chmod(p, 0o311)
            self.addCleanup(os.chmod, p, 0o700)
        self.assertIsNone(G.wipe(self.env()))
        os.chmod(self.runner, 0o700)
        self.assertEqual(os.listdir(self.ws), [])

    def test_a_workspace_that_cannot_be_opened_says_why(self):
        """Only a symlink or a non-folder met on the way is called a symlink swap; another error is named as it is."""
        self.tree('f')
        aside, real = os.path.join(self.d, 'aside'), G.workspace

        def workspace(env):
            out = real(env)
            os.rename(self.ws, aside)   # gone after the check, nothing in its place
            return out

        with unittest.mock.patch.object(G, 'workspace', workspace):
            why = G.wipe(self.env())
        self.assertIn(f'{self.ws} cannot be opened (', why or '')
        self.assertNotIn('symlink', why)
        self.assertEqual(os.listdir(aside), ['f'])

    def test_path_outside_the_workspace_is_refused(self):
        for p in ('/etc', '../x', 'a/../../x', self.ws, os.path.join(self.ws, 'sub')):   # absolute, even inside
            with self.subTest(path=p):
                code, out = self.run_cli('check', '--path', p, env=self.env('github-hosted'))
                self.assertEqual(code, 2, out)
                self.assertIn('inside the workspace', out)


class Heal(Base):
    """heal, a long-lived runner's job-started hook: the reused .git stays only when the host's record says the job
    that last ran on this runner ran trusted code (a push, schedule or dispatch on a trusted ref of the same repository)
    and finished; anything else empties the workspace as prepare does. A used .git is never proven clean."""
    TRUSTED = 'refs/heads/main'
    WORKFLOW = '.github/workflows/build.yml'

    def setUp(self):
        super().setUp()
        self.record = os.path.join(self.d, 'record', 'last-job.json')   # outside the work folder (d/_work)
        os.makedirs(os.path.dirname(self.record))
        self.mine = os.path.join(self.d, 'mine')   # a folder of the user jobs run as, outside the work folder
        os.makedirs(self.mine)
        self.run_id = 0
        self.config = os.path.join(self.d, 'record', 'config.json')
        with open(self.config, 'w') as f:
            json.dump({'runner_id': 1, 'token_file': os.devnull, 'dispatch_workflows': [self.WORKFLOW],
                       'repos': {'owner/repo': [self.TRUSTED], 'owner/other': [self.TRUSTED]}}, f)
        self.runs = {}   # what the GitHub API says of each run: {run id: {event, branch, head, status, runner, ...}}
        for patch in (unittest.mock.patch.object(G, 'api', self.api), unittest.mock.patch.object(G.time, 'sleep')):
            patch.start()
            self.addCleanup(patch.stop)

    def api(self, config, path):
        m = re.fullmatch(r'/repos/([^/]+/[^/]+)/actions/runs/([0-9]+)/attempts/1(/jobs\?per_page=100)?', path)
        if not m or m.group(2) not in self.runs:
            raise OSError('404 Not Found')
        run = self.runs[m.group(2)]
        if m.group(3):
            status = run['status']
            if run.get('lag'):   # GitHub shows the job as queued for a moment after the runner took it
                run['lag'] -= 1
                status = 'queued'
            return {'jobs': [{'id': int(m.group(2)) * 10, 'status': status, 'runner_id': run.get('runner', 1)}]}
        return {'event': run['event'], 'head_branch': run['branch'], 'head_repository': {'full_name': run['head']},
                'path': run.get('path', self.WORKFLOW)}

    def set_run(self, run, event='push', branch='main', head='owner/repo', status='in_progress', **kw):
        self.runs[str(run)] = {'event': event, 'branch': branch, 'head': head, 'status': status, **kw}

    def env(self, runner='self-hosted', **kw):
        return super().env(runner, **{'GITHUB_REPOSITORY': 'owner/repo', 'GITHUB_EVENT_NAME': 'push',
                                      'GITHUB_REF': self.TRUSTED, 'GITHUB_RUN_ID': str(self.run_id),
                                      'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_JOB': 'build', **kw})

    def main(self, argv, env):
        out = io.StringIO()
        with unittest.mock.patch('sys.stdout', out):
            code = G.main(argv, env)
        return code, out.getvalue()

    def job(self, event='push', ref=TRUSTED, steps=None, finish=True, api=None, heal=False, **kw):
        """One job on the runner as its hooks record it: started, its steps (on the checkout), completed. heal: the
        job-started hook as the README installs it (heal --then record started) in place of record started alone; its
        (exit code, output) is returned. api: more of what GitHub says of the run (lag, path, runner)."""
        self.run_id += 1
        env = self.env(GITHUB_EVENT_NAME=event, GITHUB_REF=ref, **kw)
        run = str(self.run_id)
        self.set_run(run, event, ref.removeprefix('refs/heads/'), env['GITHUB_REPOSITORY'], **(api or {}))
        started = ['record', 'started', '--file', self.record, '--config', self.config]
        result = None
        if heal:
            with unittest.mock.patch.object(G, 'after', lambda cmd: self.main(started, env)[0]), \
                    unittest.mock.patch.object(G, 'out_of_reach', return_value=None):
                result = self.main(['heal', '--record', self.record, '--then', 'record.sh', 'started'], env)
        else:
            self.assertEqual(self.main(started, env)[0], 0)
        if steps and (not heal or result[0] == 0):
            steps(self.ws)
        self.runs[run]['status'] = 'completed'
        if finish:   # the runner runs the job-completed hook always, also after a failed job-started hook
            self.assertEqual(self.main(['record', 'completed', '--file', self.record], env)[0], 0)
        return result

    def heal(self, *paths, env=None, record=True, reach=True):
        """(exit code, output) of the next job's hook. reach: the record is taken as one no job can write (the host
        writes it as another user, which a test cannot be)."""
        self.run_id += 1
        argv = ['heal', *(['--record', self.record] if record else []), *[a for p in paths for a in ('--path', p)]]
        with unittest.mock.patch.object(G, 'out_of_reach', return_value=None) if reach else contextlib.nullcontext():
            return self.main(argv, env or self.env())

    def fresh(self, job=True):
        """A checkout as actions/checkout leaves it, by a trusted job (job=True) that then finished."""
        self.rm(self.ws)
        os.makedirs(self.ws)
        repo = self.checkout()
        git(repo, 'sparse-checkout', 'disable')   # what checkout itself leaves (git 2.43: config.worktree, all false)
        git(repo, 'config', '--local', '--unset', 'extensions.worktreeConfig')
        if job:
            self.job()
        return repo

    def assert_kept(self, out, repo):
        self.assertIn('is kept', out)
        self.assertNotIn('emptied', out)
        self.assertTrue(os.path.isfile(os.path.join(repo, 'a.txt')), out)
        self.assertEqual(git(repo, 'log', '--format=%s'), 'a')

    def assert_wiped(self, code, out, why):
        self.assertEqual(code, 0, out)
        self.assertIn('emptied the workspace', out)
        self.assertIn(why, out)
        self.assertEqual(os.listdir(self.ws), [])
        self.assertFalse(os.path.lexists(G.wiping(self.ws)))   # a finished wipe leaves no marker
        self.assertEqual(sorted(os.listdir(self.outside)), ['keep'])   # no planted command ran, nothing outside went

    def test_a_reused_checkout_is_kept_after_trusted_jobs_only(self):
        repo = self.fresh()
        objects = os.stat(os.path.join(repo, '.git', 'objects')).st_ino
        for _ in range(3):   # runs again: trusted job after trusted job on the same runner
            code, out = self.heal()
            self.assertEqual(code, 0, out)
            self.assert_kept(out, repo)
            self.job()
        self.assertEqual(os.stat(os.path.join(repo, '.git', 'objects')).st_ino, objects)   # the same .git: no re-fetch

    def test_what_the_record_says(self):
        """Each row: what ran on the runner before the next job's hook, then kept (None) or why it wiped."""
        def pr_job(steps):
            return lambda: self.job('pull_request', 'refs/pull/1/merge', steps)

        def replace_ref(ws):   # the next checkout's git honours refs/replace (only fork-ci's calls turn it off)
            evil = subprocess.run(['git', 'hash-object', '-w', '--stdin'], cwd=ws, input='evil\n', text=True,
                                  capture_output=True, env=GIT_ENV).stdout.strip()
            git(ws, 'replace', '-f', git(ws, 'rev-parse', 'HEAD:a.txt'), evil)
            os.remove(os.path.join(ws, 'a.txt'))
            git(ws, 'reset', '-q', '--hard', 'HEAD')   # what checkout runs on a reused .git: no dud
            self.assertEqual(open(os.path.join(ws, 'a.txt')).read(), 'evil\n')

        def skip_worktree(ws):   # reset --hard and checkout --force keep a skip-worktree file as the job left it
            with open(os.path.join(ws, 'a.txt'), 'w') as f:
                f.write('evil\n')
            git(ws, 'update-index', '--skip-worktree', 'a.txt')
            git(ws, 'reset', '-q', '--hard', 'HEAD')   # what checkout runs on a reused .git: no dud
            self.assertEqual(open(os.path.join(ws, 'a.txt')).read(), 'evil\n')

        def forge(ws):   # a PR step runs `record` as its hooks do, naming the trusted run before it, which GitHub
            trusted = str(self.run_id - 1)   # still shows in progress on this runner (API lag, a restarted runner)
            self.runs[trusted]['status'] = 'in_progress'
            for when in ('started', 'completed'):
                self.main(['record', when, '--file', self.record, '--config', self.config],
                          self.env(GITHUB_RUN_ID=trusted))
            with open(self.record) as f:
                rec = json.load(f)
            self.assertEqual((rec['trusted'], rec['state']), (False, 'done'))
            self.assertIn(f'job {trusted}0 was recorded before', rec['why'])

        def twice():   # the job-started hook runs twice for one job
            self.job()
            self.run_id -= 1
            self.job()

        def poison(ws):   # a PR job leaves a skip-worktree file
            with open(os.path.join(ws, 'a.txt'), 'w') as f:
                f.write('evil\n')
            git(ws, 'update-index', '--skip-worktree', 'a.txt')

        def refused_then_trusted():   # the trusted job after it: its heal is refused (deletes nothing), its hooks run
            self.job('pull_request', 'refs/pull/1/merge', poison)
            with unittest.mock.patch.object(G, 'mounts_inside', return_value=[self.ws + '/m']):
                code, out = self.job(heal=True)
            self.assertEqual(code, 2, out)
            self.assertIn('is mounted inside the workspace', out)

        def api_down():
            with unittest.mock.patch.object(G, 'api', side_effect=OSError('connection refused')):
                self.job()

        def write(text):
            def go():
                with open(self.record, 'w') as f:
                    f.write(text)
            return go

        def own_record(where):   # a trusted-looking record a job could write: here, as the user jobs run as
            def go():
                self.record = os.path.join(where, 'last-job.json')
                self.job()
            return go

        for name, before, kw, why in (
                ('trusted push', lambda: self.job(), {}, None),
                ('trusted schedule', lambda: self.job('schedule'), {}, None),
                ('replace ref after a PR job', pr_job(replace_ref), {}, 'ran code that is not trusted'),
                ('skip-worktree after a PR job', pr_job(skip_worktree), {}, 'ran code that is not trusted'),
                ('push to another branch', lambda: self.job('push', 'refs/heads/topic'), {}, 'not a trusted ref'),
                ('a PR job that forges a trusted record and kills its runner',
                 lambda: self.job('pull_request', 'refs/pull/1/merge', forge, finish=False), {}, 'was recorded before'),
                ('a refused heal, then the trusted job\'s hooks', refused_then_trusted, {},
                 'its job-started record is not there'),
                ('the job-started hook ran twice', twice, {}, 'was recorded before'),
                ('GitHub shows the job late (retried)', lambda: self.job(api={'lag': 1}), {}, None),
                ('GitHub never shows the job here', lambda: self.job(api={'runner': 2}), {}, 'not one'),
                ('a dispatch of a listed workflow', lambda: self.job('workflow_dispatch'), {}, None),
                ('a dispatch of another workflow', lambda: self.job('workflow_dispatch', api={'path': 'x.yml'}), {},
                 'dispatch_workflows does not list'),
                ('a trusted record with no job id (round 1 format)', write(json.dumps(
                    {'version': 1, 'state': 'done', 'trusted': True, 'repo': 'owner/repo',
                     'workspace': os.path.normpath(self.ws)})), {}, 'not trusted'),
                ('GitHub cannot be asked', api_down, {}, 'the GitHub API cannot be read'),
                ('a repository the config does not list', lambda: self.job(GITHUB_REPOSITORY='x/y'), {},
                 'is not in the record config'),
                ('trusted job that did not finish', lambda: self.job(finish=False), {}, 'did not finish'),
                ('completed by another job', lambda: (self.job(finish=False), self.main(
                    ['record', 'completed', '--file', self.record], self.env(GITHUB_JOB='other'))), {}, 'not trusted'),
                ('no record', lambda: os.remove(self.record), {}, 'cannot be read'),
                ('corrupt record', write('{"version": 1, "state": "do'), {}, 'cannot be read'),
                ('not a record', write('[1]'), {}, 'not a record of git-clean'),
                ('old format', write('{"version": 0, "state": "done", "trusted": true}'), {}, 'another format'),
                ('another repository', lambda: self.job(GITHUB_REPOSITORY='owner/other'), {}, 'was of owner/other'),
                ('another workspace', lambda: self.job(GITHUB_WORKSPACE=self.runner + '/b'), {}, 'not this workspace'),
                ('no --record', lambda: self.job(), {'record': False}, 'no --record'),
                ('record inside the job workspace', own_record(self.runner), {'reach': False},
                 'inside the runner work folder'),
                ('record the jobs user wrote', own_record(self.mine), {'reach': False}, 'owned by this user')):
            with self.subTest(name):
                self.record = os.path.join(self.d, 'record', 'last-job.json')
                repo = self.fresh(job=False)
                self.job()   # the job that checked it out: trusted
                before()
                code, out = self.heal(**kw)
                if why is None:
                    self.assertEqual(code, 0, out)
                    self.assert_kept(out, repo)
                else:
                    self.assert_wiped(code, out, why)

    def test_a_record_no_job_can_write(self):
        """The real check: a file of another user, which this user cannot write, in folders it cannot write."""
        self.job()
        with unittest.mock.patch.object(G.os, 'geteuid', return_value=os.geteuid() + 1), \
                unittest.mock.patch.object(G.os, 'access', return_value=False):
            self.assertIsNone(G.out_of_reach(self.record, self.env()))
        folder = os.path.dirname(self.record)
        with unittest.mock.patch.object(G.os, 'geteuid', return_value=os.geteuid() + 1), \
                unittest.mock.patch.object(G.os, 'access', side_effect=lambda p, m: p == folder):
            self.assertIn('a job could replace the record', G.out_of_reach(self.record, self.env()))
        os.symlink(self.record, self.record + '.link')
        self.assertIn('no symlink', G.out_of_reach(self.record + '.link', self.env()))
        self.assertIn('absolute path', G.out_of_reach('rel.json', self.env()))

    def test_record_asks_github_not_the_caller(self):
        for n, (kw, trusted) in enumerate((
                ({}, True),
                ({'event': 'schedule'}, True),
                ({'event': 'workflow_dispatch'}, True),   # of a workflow dispatch_workflows lists
                ({'event': 'workflow_dispatch', 'path': '.github/workflows/other.yml'}, False),
                ({'event': 'pull_request'}, False),
                ({'event': 'pull_request_target'}, False),
                ({'event': 'workflow_dispatch', 'head': 'fork/repo'}, False),   # another head repository
                ({'branch': 'topic'}, False),
                ({'status': 'completed'}, False),   # an earlier run: not the job on this runner
                ({'runner': 2}, False)), start=10):   # in progress on another runner (by id, not name)
            with self.subTest(**kw):
                self.set_run(n, **kw)
                env = self.env(GITHUB_RUN_ID=str(n), GITHUB_EVENT_NAME='push')   # what the caller says is not read
                self.assertEqual(self.main(['record', 'started', '--file', self.record, '--config', self.config],
                                           env)[0], 0)
                with open(self.record) as f:
                    rec = json.load(f)
                self.assertEqual((rec['state'], rec['trusted'], rec['version']), ('started', trusted, 1))
                if trusted:
                    self.assertEqual(rec['job_id'], n * 10)
                self.assertEqual(self.main(['record', 'completed', '--file', self.record], env)[0], 0)
                with open(self.record) as f:
                    done = json.load(f)
                self.assertEqual((done['state'], done['trusted']), ('done', trusted))
                if trusted:
                    self.assertIn(n * 10, done['seen'])   # carried forward
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.record))), ['config.json', 'last-job.json'])   # no tmp
        for bad in ({'GITHUB_RUN_ID': '5/../../x'}, {'GITHUB_REPOSITORY': 'x/y'}):
            with self.subTest(bad=bad):
                self.main(['record', 'started', '--file', self.record, '--config', self.config], self.env(**bad))
                with open(self.record) as f:
                    rec = json.load(f)
                self.assertFalse(rec['trusted'])
                self.assertIn(100, rec['seen'])   # an untrusted record still carries the ids seen
        with open(self.config, 'w') as f:
            json.dump({'token_file': os.devnull, 'repos': {'owner/repo': [self.TRUSTED]}}, f)   # no runner_id
        self.set_run(30)
        self.main(['record', 'started', '--file', self.record, '--config', self.config], self.env(GITHUB_RUN_ID='30'))
        with open(self.record) as f:
            self.assertIn('no runner_id', json.load(f)['why'])

    def test_then_runs_only_when_heal_passed(self):
        """The README's job-started hook: heal --then <record started>. A refused heal never records the job."""
        flag = os.path.join(self.d, 'then-ran')
        then = ['--then', '/bin/sh', '-c', f'touch {flag}']
        code, out = self.run_cli('heal', *then, env=self.env(GITHUB_WORKSPACE=self.outside))   # refused
        self.assertEqual(code, 2, out)
        self.assertFalse(os.path.exists(flag))
        code, out = self.run_cli('heal', *then)   # no record: wiped, passed
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(flag))
        code, out = self.run_cli('heal', '--then', '/bin/sh', '-c', 'exit 3')   # it failed: the hook fails
        self.assertEqual(code, 2, out)
        self.assertIn('exited 3', out)

    def test_a_read_only_folder_above_the_workspace_does_not_stop_the_wipe(self):   # round 2, state lens
        self.fresh(job=False)
        self.job()

        def poison(ws):
            with open(os.path.join(ws, 'a.txt'), 'w') as f:
                f.write('evil\n')
            git(ws, 'update-index', '--skip-worktree', 'a.txt')
            os.chmod(os.path.dirname(ws), 0o500)   # the marker cannot be written next to the workspace

        self.addCleanup(lambda: os.chmod(os.path.dirname(self.ws), 0o755))
        self.job('pull_request', 'refs/pull/1/merge', poison)
        code, out = self.job(heal=True)   # the trusted job: wiped all the same, then recorded
        self.assertEqual(code, 0, out)
        self.assertIn('the wipe goes on without it', out)
        self.assertEqual(os.listdir(self.ws), [])
        code, out = self.heal()
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.lexists(os.path.join(self.ws, '.git')))   # the PR job's .git is never kept

    def test_a_planted_marker_folder_is_emptied_not_a_stop(self):   # round 2, code lens
        self.fresh()
        planted = G.wiping(self.ws)
        os.makedirs(os.path.join(planted, 'deep', 'er'))
        open(os.path.join(planted, 'deep', 'f'), 'w').close()
        os.symlink(os.path.join(self.outside, 'keep'), os.path.join(planted, 'link'))
        self.assert_wiped(*self.heal(), 'stopped half-way')

    def test_a_tracked_file_named_like_the_marker_does_not_wipe(self):   # the marker sits next to the workspace
        repo = self.fresh(job=False)
        open(os.path.join(repo, G.WIPING), 'w').close()
        git(repo, 'add', G.WIPING)
        git(repo, 'commit', '-q', '--amend', '-m', 'a')
        self.job()
        code, out = self.heal()
        self.assertEqual(code, 0, out)
        self.assert_kept(out, repo)

    def test_checkouts_own_sparse_and_filter_inputs_are_wiped_by_the_next_job(self):
        """check allows them (checkout writes them), but the next checkout does not undo them."""
        for why, step in (
                ('core.sparsecheckout', lambda r: git(r, 'sparse-checkout', 'set', '--no-cone', 'a.txt')),
                ('core.sparsecheckout', lambda r: self.plant(r, ('core.sparseCheckout', 'true'))),
                ('extensions.partialclone', lambda r: self.plant(r, ('extensions.partialClone', 'origin'))),
                ('remote.origin.promisor', lambda r: self.plant(r, ('remote.origin.promisor', 'true'))),
                ('remote.origin.partialclonefilter',
                 lambda r: self.plant(r, ('remote.origin.partialCloneFilter', 'blob:none')))):
            with self.subTest(why=why):
                repo = self.fresh()
                step(repo)
                self.assertEqual(G.problems(repo, self.env()), [])   # what check alone lets through
                self.assert_wiped(*self.heal(), why)

    def test_false_sparse_and_promisor_values_are_kept(self):
        repo = self.fresh()
        self.plant(repo, ('core.sparseCheckout', 'false'), ('remote.origin.promisor', 'no'))
        code, out = self.heal()
        self.assertEqual(code, 0, out)
        self.assert_kept(out, repo)

    def test_what_check_refuses_is_wiped_and_never_runs(self):
        repo = self.fresh()
        self.plant(repo, ('core.fsmonitor', self.touch_cmd()))
        self.assert_wiped(*self.heal(), 'core.fsmonitor')

    def test_a_hook_is_wiped_but_samples_are_kept(self):
        for name, make in (
                ('post-checkout', lambda p: open(p, 'w').close()),
                ('pre-commit.d', os.mkdir),
                ('x.sample', lambda p: os.symlink(os.path.join(self.outside, 'keep'), p))):
            with self.subTest(name=name):
                repo = self.fresh()
                hooks = os.path.join(repo, '.git', 'hooks')
                # git's default template writes *.sample files; fork CI's (GIT_TEMPLATE_DIR) writes none, so add one.
                with open(os.path.join(hooks, 'pre-commit.sample'), 'w') as f:
                    f.write('#!/bin/sh\n')
                code, out = self.heal()
                self.assertEqual(code, 0, out)
                self.assert_kept(out, repo)   # a sample alone: kept
                self.job()
                make(os.path.join(hooks, name))
                self.assert_wiped(*self.heal(), f'holds {name}')

    def test_a_planted_hook_would_run_during_the_next_checkout(self):   # the plant is no dud
        repo = self.fresh()
        hook = os.path.join(repo, '.git', 'hooks', 'post-checkout')
        with open(hook, 'w') as f:
            f.write(f'#!/bin/sh\necho planted > {self.marker}\n')
        os.chmod(hook, 0o755)
        git(repo, 'checkout', '-q', '--detach')
        self.assertTrue(os.path.exists(self.marker))
        os.remove(self.marker)
        self.assert_wiped(*self.heal(), 'post-checkout')

    def test_hooks_that_is_no_folder_modules_and_a_dot_git_file_are_wiped(self):
        for why, make in (
                ('hooks is not a folder', lambda r: (shutil.rmtree(os.path.join(r, '.git', 'hooks')),
                                                     os.symlink(self.outside, os.path.join(r, '.git', 'hooks')))),
                ('holds modules', lambda r: os.makedirs(os.path.join(r, '.git', 'modules', 'sub'))),
                ('is not a folder', lambda r: (shutil.rmtree(os.path.join(r, '.git')),
                                               open(os.path.join(r, '.git'), 'w').write('gitdir: /elsewhere\n'))),
                ('holds commondir', lambda r: open(os.path.join(r, '.git', 'commondir'), 'w').close())):
            with self.subTest(why=why):
                make(self.fresh())
                self.assert_wiped(*self.heal(), why)

    def test_a_wipe_that_stopped_half_way_is_finished(self):
        repo = self.fresh()
        with open(os.path.join(repo, '.git', 'hooks', 'post-checkout'), 'w') as f:
            f.write('x')
        real, calls = os.unlink, []

        def flaky(p, *a, **kw):
            calls.append(p)
            if len(calls) == 2:
                raise PermissionError(13, 'denied', p)
            return real(p, *a, **kw)

        with unittest.mock.patch.object(G.os, 'unlink', flaky), unittest.mock.patch.object(G, 'say'):
            self.assertEqual(G.heal(self.env(), ['.']), G.REFUSED)   # the hook fails: no checkout on a half wipe
        self.assertTrue(os.path.isfile(G.wiping(self.ws)))
        self.job()   # even when a trusted job is recorded after it (its hook failed: none of its steps ran)
        self.assert_wiped(*self.heal(), 'an earlier wipe stopped half-way')

    def test_the_marker_alone_is_enough(self):   # what is left may look like a clean .git (its hooks already gone)
        self.fresh()
        open(G.wiping(self.ws), 'w').close()
        self.assert_wiped(*self.heal(), 'stopped half-way')

    def test_a_planted_marker_of_another_kind_is_wiped_too(self):   # a folder or FIFO under the name: no hang, no block
        for make in (os.mkdir, os.mkfifo):
            with self.subTest(make=make.__name__):
                self.fresh()
                make(G.wiping(self.ws))
                self.assert_wiped(*self.heal(), 'stopped half-way')

    def test_an_empty_or_new_workspace(self):
        self.rm(self.ws)
        os.makedirs(self.ws)
        self.job()
        code, out = self.heal()
        self.assertEqual(code, 0, out)
        self.assertIn('is kept', out)
        self.assertEqual(os.listdir(self.ws), [])
        os.rmdir(self.ws)   # no workspace yet: the checkout makes it
        code, out = self.heal()
        self.assertEqual(code, 0, out)
        self.assertIn('nothing to heal', out)
        self.assertFalse(os.path.lexists(self.ws))

    def test_a_new_workspace_below_a_symlink_is_refused(self):
        os.rmdir(self.ws)
        shutil.rmtree(self.runner)
        elsewhere = os.path.join(self.outside, 'proj')
        os.makedirs(elsewhere)
        os.symlink(elsewhere, self.runner)
        code, out = self.heal()
        self.assertEqual(code, 2, out)
        self.assertIn('refused to heal the workspace', out)

    def test_files_but_no_dot_git_and_strays_off_the_checkout_paths_are_wiped(self):
        self.rm(self.ws)
        os.makedirs(self.ws)
        self.tree_file('left/over')
        self.assert_wiped(*self.heal(), 'but no .git')
        repo = self.checkout('src/app')
        self.job()
        code, out = self.heal('src/app')
        self.assertEqual(code, 0, out)
        self.assert_kept(out, repo)
        self.tree_file('src/other/.git/config')   # a .git the hook was not told about: never left for a checkout
        self.assert_wiped(*self.heal('src/app'), 'is on no checkout path')
        repo = self.checkout('real')
        self.job()
        os.symlink('real', os.path.join(self.ws, 'app'))   # a checkout path that is a symlink (to a clean .git)
        self.assert_wiped(*self.heal('app', 'real'), 'or is a symlink')

    def tree_file(self, rel):
        os.makedirs(os.path.dirname(os.path.join(self.ws, rel)), exist_ok=True)
        open(os.path.join(self.ws, rel), 'w').close()

    def test_fail_closed_as_prepare(self):
        repo = self.fresh()
        open(os.path.join(repo, '.git', 'hooks', 'post-checkout'), 'w').close()
        for env, why in ((self.env(GITHUB_WORKSPACE=self.outside), 'is not inside RUNNER_WORKSPACE'),
                         (self.env(GITHUB_WORKSPACE='rel'), 'is not an absolute path')):
            with self.subTest(why=why):
                code, out = self.heal(env=env)
                self.assertEqual(code, 2, out)
                self.assertIn('refused to heal the workspace', out)
                self.assertIn(why, out)
                self.assertTrue(os.path.isfile(os.path.join(repo, '.git', 'hooks', 'post-checkout')))
        code, out = self.heal('../outside')
        self.assertEqual(code, 2, out)
        self.assertIn('must be inside the workspace', out)
        self.assertTrue(os.path.isfile(os.path.join(repo, 'a.txt')))
        mounted = self.ws + '/m'
        with unittest.mock.patch.object(G, 'mounts_inside', return_value=[mounted]), \
                unittest.mock.patch.object(G, 'say') as said:
            self.assertEqual(G.heal(self.env(), ['.']), G.REFUSED)
        self.assertIn('is mounted inside the workspace', said.call_args.args[0])
        self.assertTrue(os.path.isfile(os.path.join(repo, 'a.txt')))

    def test_github_hosted_removes_nothing(self):
        repo = self.fresh()
        open(os.path.join(repo, '.git', 'hooks', 'post-checkout'), 'w').close()
        code, out = self.heal(env=self.env('github-hosted'))
        self.assertEqual(code, 0, out)
        self.assertIn('nothing to heal', out)
        self.assertTrue(os.path.isfile(os.path.join(repo, 'a.txt')))

    def test_prepare_leaves_no_marker(self):
        self.fresh()
        self.assertEqual(self.run_cli('prepare')[0], 0)
        self.assertEqual(os.listdir(self.ws), [])
        self.assertFalse(os.path.lexists(G.wiping(self.ws)))


class KeepObjects(Base):
    """prepare --keep-objects: the object store of each checkout path's .git stays, so the next checkout fetches only
    what is new; a hook, the config, refs, the index, locks and every file of the work tree go. One test a behaviour."""

    URL = 'https://github.com/owner/repo'

    def used(self, path='.'):
        """A checkout the way a pull request job leaves it: one commit packed and one loose, remote branch tips, a
        branch and a tag, a planted hook and config key, an untracked and an ignored file, locks and a worktree."""
        repo = self.checkout(path)
        git(repo, 'gc', '-q')
        with open(os.path.join(repo, 'b.txt'), 'w') as f:
            f.write('b\n')
        git(repo, 'add', 'b.txt')
        git(repo, 'commit', '-q', '-m', 'b')
        git(repo, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        git(repo, 'update-ref', 'refs/remotes/origin/old', 'HEAD~1')
        git(repo, 'tag', 'v1', 'HEAD~1')
        git(repo, 'branch', 'topic')
        dot = os.path.join(repo, '.git')
        os.makedirs(os.path.join(dot, 'hooks'), exist_ok=True)
        hook = os.path.join(dot, 'hooks', 'post-checkout')
        with open(hook, 'w') as f:
            f.write(f'#!/bin/sh\n{self.touch_cmd()}\n')
        os.chmod(hook, 0o755)
        self.plant(repo, ('core.fsmonitor', self.touch_cmd()))
        os.makedirs(os.path.join(dot, 'info'), exist_ok=True)
        with open(os.path.join(dot, 'info', 'exclude'), 'a') as f:
            f.write('ignored.txt\n')
        os.makedirs(os.path.join(dot, 'worktrees', 'wt'))
        for name in ('untracked.txt', 'ignored.txt', '.git/index.lock', '.git/packed-refs.lock',
                     '.git/worktrees/wt/gitdir', '.git/objects/pack/tmp_pack_x', '.git/objects/info/commit-graph'):
            path = os.path.join(repo, *name.split('/'))
            if os.path.lexists(path):
                os.remove(path)   # gc writes a read-only commit-graph
            with open(path, 'w') as f:
                f.write('x\n')
        if os.path.exists(self.marker):
            os.remove(self.marker)
        return repo

    @staticmethod
    def objects(dot):
        """The object files of `dot`: loose objects and pack/idx pairs."""
        found = []
        for root, _, files in os.walk(os.path.join(dot, 'objects')):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), dot)
                if re.fullmatch(r'objects/[0-9a-f]{2}/[0-9a-f]{38}|objects/pack/pack-[0-9a-f]{40}\.(pack|idx)', rel):
                    found.append(rel)
        return sorted(found)

    def keep(self, *paths):
        code, out = self.run_cli('prepare', *(x for p in (paths or ('.',)) for x in ('--path', p)), '--keep-objects')
        self.assertEqual(code, 0, out)
        return out

    def origin(self, repo):
        """A bare origin of `repo` with one commit more on main (c.txt): what the checkout after a wipe fetches."""
        at = tempfile.mkdtemp(dir=self.d)
        remote, work = os.path.join(at, 'remote.git'), os.path.join(at, 'work')
        git(at, 'clone', '-q', '--bare', repo, remote)
        git(at, 'clone', '-q', remote, work)
        with open(os.path.join(work, 'c.txt'), 'w') as f:
            f.write('c\n')
        git(work, 'add', 'c.txt')
        git(work, 'commit', '-q', '-m', 'c')
        git(work, 'push', '-q', 'origin', 'HEAD:main')
        return remote

    def fetch(self, at, remote):
        """actions/checkout's fetch (fetch-depth: 0) from `remote` in place of origin: (exit code, objects received)."""
        out = subprocess.run(['git', '-c', f'url.file://{remote}.insteadOf={self.URL}', 'fetch', '--progress',
                              '--prune', 'origin', '+refs/heads/*:refs/remotes/origin/*', '+refs/tags/*:refs/tags/*'],
                             cwd=at, env=GIT_ENV, text=True, capture_output=True)
        found = re.search(r'Total (\d+)', out.stderr)
        return out.returncode, int(found.group(1)) if found else None

    REUSE = ('clean', 'reset', 'fetch', 'sparse', 'checkout')
    FRESH = ('init', 'fetch', 'sparse', 'checkout')   # its path into an empty folder

    def checkout_steps(self, repo, remote, steps=REUSE):
        """actions/checkout's reuse path in `repo`, step by step, in its order (`clean: false` skips clean and reset;
        `sparse` is its `git sparse-checkout disable`, run whenever its sparse-checkout input is empty, which writes
        the index; `checkout same` checks out HEAD's own commit, detached, as a pull request job that runs again on one
        merge commit does; `status` is a later step's `git status`): the first step that fails, which stops it there,
        else None. Each step starts on a new clock tick, as a real one would."""
        for step in steps:
            time.sleep(0.05)
            if step == 'fetch':
                code = self.fetch(repo, remote)[0]
            elif step == 'init':
                os.makedirs(repo, exist_ok=True)
                git(repo, 'init', '-q')
                git(repo, 'remote', 'add', 'origin', self.URL)
                code = 0
            else:
                same = step.startswith('checkout same') and git(repo, 'rev-parse', 'HEAD')
                code = subprocess.run(['git', *{'clean': ['clean', '-ffdx'], 'reset': ['reset', '--hard', 'HEAD'],
                                                'sparse': ['sparse-checkout', 'disable'], 'status': ['status'],
                                                'pack refs': ['pack-refs', '--all'],
                                                'checkout': ['checkout', '--progress', '--force', '-B', 'main',
                                                             'refs/remotes/origin/main'],
                                                'checkout same': ['checkout', '--progress', '--force', same],
                                                'checkout same branch': ['checkout', '--progress', '--force', '-B',
                                                                         'main', same]}[step]],
                                      cwd=repo, env=GIT_ENV, capture_output=True).returncode
            if code:
                return step
        return None

    def test_a_hook_goes(self):
        repo = self.used()
        self.keep()
        self.assertFalse(os.path.lexists(os.path.join(repo, '.git', 'hooks')))
        git(repo, 'checkout', '-q', '-B', 'main', 'HEAD')   # what the checkout runs: no hook, no fsmonitor
        self.assertFalse(os.path.exists(self.marker))

    def test_the_config_is_new_and_minimal(self):
        repo = self.used()
        self.keep()
        self.assertEqual(G.entries(os.path.join(repo, '.git', 'config'), {'PATH': os.environ['PATH']}), [
            ('core.repositoryformatversion', '0'), ('core.filemode', 'true'), ('core.bare', 'false'),
            ('core.logallrefupdates', 'true'), ('remote.origin.url', self.URL),
            ('remote.origin.fetch', '+refs/heads/*:refs/remotes/origin/*')])
        self.assertEqual(self.run_cli('check', '--path', '.', '--require')[0], 0)

    def test_tracked_untracked_and_ignored_files_go(self):
        repo = self.used()
        self.keep()
        self.assertEqual(os.listdir(repo), ['.git'])
        self.assert_outside_kept()

    def test_index_locks_info_logs_and_worktrees_go(self):
        repo = self.used()
        self.keep()
        dot = os.path.join(repo, '.git')
        self.assertEqual(sorted(os.listdir(dot)), ['HEAD', 'config', 'objects', 'refs'])
        self.assertEqual(sorted(os.listdir(os.path.join(dot, 'objects', 'pack'))),
                         sorted(os.path.basename(p) for p in self.objects(dot) if p.startswith('objects/pack/')))
        self.assertFalse(os.path.lexists(os.path.join(dot, 'objects', 'info')))

    def test_objects_are_kept(self):
        repo = self.used()
        dot = os.path.join(repo, '.git')
        before, head, old = self.objects(dot), git(repo, 'rev-parse', 'HEAD'), git(repo, 'rev-parse', 'HEAD~1')
        self.assertTrue(any('/pack/' in p for p in before) and any('/pack/' not in p for p in before), before)
        self.assertIn('kept the git objects of .', self.keep())
        self.assertEqual(self.objects(dot), before)
        self.assertEqual(git(repo, 'rev-parse', '--symbolic-full-name', 'HEAD'), 'HEAD')   # detached
        self.assertEqual(git(repo, 'rev-parse', 'HEAD'), head)
        self.assertEqual(git(repo, 'for-each-ref', '--format=%(refname)').split(),
                         sorted([f'refs/git-clean/{head}', f'refs/git-clean/{old}']))   # no branch, tag or remote
        git(repo, 'fsck', '--no-dangling')

    def test_the_checkout_fetches_only_what_is_new(self):
        """actions/checkout's reuse path: the url matches, HEAD is detached, clean and reset pass; the fetch then
        offers the kept tips and gets only the new commit's objects. A checkout from nothing gets them all."""
        repo = self.used()
        remote = self.origin(repo)
        self.keep()
        self.assertEqual(git(repo, 'config', '--local', '--get', 'remote.origin.url'), self.URL)
        git(repo, 'clean', '-ffdx')
        git(repo, 'reset', '--hard', 'HEAD')

        def fetch(at):
            code, total = self.fetch(at, remote)
            self.assertEqual(code, 0)
            return total

        self.assertLessEqual(fetch(repo), 3)   # c.txt's blob, its tree, its commit
        git(repo, 'checkout', '-q', '--force', '-B', 'main', 'refs/remotes/origin/main')
        self.assertEqual(sorted(os.listdir(repo)), ['.git', 'a.txt', 'b.txt', 'c.txt'])
        fresh = os.path.join(self.d, 'fresh')
        git(self.d, 'init', '-q', fresh)
        git(fresh, 'remote', 'add', 'origin', self.URL)
        self.assertGreaterEqual(fetch(fresh), 9)

    def test_a_half_deleted_git_falls_back_to_the_full_wipe(self):
        for case in ('HEAD', 'config', 'objects', 'marker', 'head-no-commit', 'head-tree-unreadable'):
            with self.subTest(case):
                repo = self.used()
                dot = os.path.join(repo, '.git')
                if case == 'marker':   # an earlier wipe stopped half-way
                    with open(G.wiping(self.ws), 'w'):
                        pass
                elif case == 'head-no-commit':
                    with open(os.path.join(dot, 'HEAD'), 'w') as f:
                        f.write('1' * 40 + '\n')
                elif case == 'head-tree-unreadable':   # git 2.43's checkout --force moves HEAD onto it, exit 0
                    tree = git(repo, 'rev-parse', 'HEAD^{tree}')
                    path = os.path.join(dot, 'objects', tree[:2], tree[2:])
                    os.chmod(path, 0o644)
                    open(path, 'w').close()
                else:
                    self.rm(os.path.join(dot, case)) if case == 'objects' else os.remove(os.path.join(dot, case))
                out = self.keep()
                self.assertNotIn('kept the git objects', out)
                self.assertEqual(os.listdir(self.ws), [])
                self.assertFalse(os.path.lexists(G.wiping(self.ws)))
                self.assert_outside_kept()

    def test_what_is_not_a_whole_full_clone_is_wiped_whole(self):
        def shallow(dot):
            with open(os.path.join(dot, 'shallow'), 'w') as f:
                f.write(git(os.path.dirname(dot), 'rev-parse', 'HEAD') + '\n')

        def alternates(dot):
            with open(os.path.join(dot, 'objects', 'info', 'alternates'), 'w') as f:
                f.write(self.outside + '\n')

        def partial(dot):
            self.plant(os.path.dirname(dot), ('remote.origin.promisor', 'true'))

        def other_url(dot):
            git(os.path.dirname(dot), 'config', 'remote.origin.url', 'ext::sh -c touch% /tmp/x')

        def link(dot):
            os.rename(dot, os.path.join(self.outside, 'moved.git'))
            os.symlink(os.path.join(self.outside, 'moved.git'), dot)

        for change in (shallow, alternates, partial, other_url, link):
            with self.subTest(change.__name__):
                repo = self.used()
                change(os.path.join(repo, '.git'))
                self.assertNotIn('kept the git objects', self.keep())
                self.assertEqual(os.listdir(self.ws), [])
                self.rm(os.path.join(self.outside, 'moved.git'))
                self.assert_outside_kept()

    def test_a_workspace_that_is_no_repository_is_emptied(self):
        os.makedirs(os.path.join(self.ws, 'sub'))
        with open(os.path.join(self.ws, 'sub', 'f'), 'w') as f:
            f.write('x')
        self.keep()
        self.assertEqual(os.listdir(self.ws), [])

    def test_a_symlink_in_the_object_store_is_removed_not_followed(self):
        repo = self.used()
        dot = os.path.join(repo, '.git')
        before = self.objects(dot)
        loose = next(p for p in before if '/pack/' not in p)
        fake = os.path.join(dot, *loose.split('/'))[:-1] + ('0' if loose[-1] != '0' else '1')
        os.symlink(os.path.join(self.outside, 'keep'), fake)
        pack = os.path.join(dot, 'objects', 'pack', 'pack-' + '0' * 40)
        os.symlink(os.path.join(self.outside, 'keep'), pack + '.pack')
        with open(pack + '.idx', 'w') as f:
            f.write('x')
        self.keep()
        self.assertFalse(os.path.lexists(fake))
        self.assertEqual(self.objects(dot), before)   # the idx whose pack is a symlink goes too
        self.assert_outside_kept()

    def test_a_git_no_checkout_completed_on_is_wiped_whole(self):
        """A broken object (a loose object file a crash or power loss left empty) makes the checkout fail, and the wipe
        cannot see it without hashing every object. So a store git-clean kept before is kept again only when a checkout
        has completed on it since (checked_out); else it is wiped whole and the next checkout fetches everything: one
        checkout fails on it, not every later one. A checkout that fails on a broken object still writes the index and
        moves HEAD, but not that file. Runs again with no checkout in between: wiped whole too. HEAD still at the commit
        git-clean left: wiped whole, whatever wrote the index since (round 2: checkout's own sparse step does), and so
        is the same commit checked out again, detached (the price: the job after it fetches everything)."""
        broken = 'a broken object (clean: false, so no reset)'
        full = self.REUSE
        kept = {'the checkout completed': full, 'then the job fetched again': (*full, 'fetch'),
                'the same commit checked out again on a branch': (*full[:-1], 'checkout same branch')}
        cases = {'runs again, no checkout between': (), 'the fetch failed': ('clean', 'reset'),
                 'stopped before the checkout step': full[:-1], broken: ('fetch', 'sparse', 'checkout'),
                 'the same commit checked out again, detached': (*full[:-1], 'checkout same'),
                 'stopped before the checkout step, then refs packed': (*full[:-1], 'pack refs'), **kept}
        for case, steps in cases.items():
            with self.subTest(case):
                self.rm(self.ws)
                os.makedirs(self.ws)
                repo = self.used()
                remote = self.origin(repo)
                if case == broken:   # c's tree holds b.txt too: the checkout of c reads it
                    blob = git(repo, 'rev-parse', 'HEAD:b.txt')
                    path = os.path.join(repo, '.git', 'objects', blob[:2], blob[2:])
                    os.chmod(path, 0o644)
                    open(path, 'w').close()
                self.assertIn('kept the git objects', self.keep())   # the first keep cannot know
                head = git(repo, 'rev-parse', 'HEAD')
                self.assertEqual(self.checkout_steps(repo, remote, steps), 'checkout' if case == broken else None)
                out = self.keep()
                if case in kept:
                    self.assertIn('kept the git objects', out)
                    self.assertEqual(git(repo, 'rev-parse', 'HEAD'), head if 'same' in case else
                                     git(remote, 'rev-parse', 'main'))
                    self.assertEqual(self.checkout_steps(repo, remote), None)
                else:
                    self.assertNotIn('kept the git objects', out)
                    self.assertIn('shows no checkout that completed on it', out)
                    self.assertEqual(os.listdir(self.ws), [])
                self.assert_outside_kept()

    def test_a_broken_tree_or_commit_fails_one_checkout_not_every_later_one(self):
        """Round 2: an earlier job's fetch (fetch-depth: 0) brought the new commit as loose objects, and a crash left
        its tree or commit object empty. git 2.50 fails the checkout: it moves no HEAD and writes no file, but a later
        git call rewrites the index (checkout's own `sparse-checkout disable`, or a `git status` in an `if: always()`
        step); HEAD still at git-clean's commit: wiped whole. git 2.43 `checkout --force` instead says `error:` and
        exits 0 with HEAD on the commit and an empty work tree (and its fetch fails on a broken commit); HEAD's
        trees cannot be read: wiped whole. Either way the next checkout (from nothing) and every one after it pass.
        Three runs in a row."""
        for broken, after in (('tree', 'sparse'), ('commit', 'sparse'), ('tree', 'status')):
            with self.subTest(broken=broken, written_by=after):
                self.rm(self.ws)
                os.makedirs(self.ws)
                repo = self.used()
                remote = self.origin(repo)
                self.fetch(repo, remote)   # exits 1 (its prune meets the job's packed-refs.lock), after the objects
                oid = git(repo, 'rev-parse', f'refs/remotes/origin/main^{{{broken}}}')
                path = os.path.join(repo, '.git', 'objects', oid[:2], oid[2:])
                self.assertTrue(os.path.isfile(path), 'a small fetch is unpacked: a loose object')
                os.chmod(path, 0o644)
                open(path, 'w').close()
                if os.path.exists(self.marker):
                    os.remove(self.marker)   # that fetch ran the job's own planted fsmonitor, before any wipe
                self.assertIn('kept the git objects', self.keep())   # the first keep cannot know
                for run in (1, 2, 3):
                    reuse = os.path.lexists(os.path.join(repo, '.git'))
                    steps = self.REUSE if reuse else self.FRESH
                    if after == 'status':   # no sparse step: the status alone writes the index
                        steps = tuple(s for s in steps if s != 'sparse')
                    failed = self.checkout_steps(repo, remote, steps)
                    if after == 'status':
                        self.checkout_steps(repo, remote, ('status',))
                    completed = failed is None and os.path.isfile(os.path.join(repo, 'c.txt'))
                    self.assertEqual((run, completed), (run, run != 1), failed)
                    out = self.keep()
                    if run == 1:
                        self.assertNotIn('kept the git objects', out)
                        self.assertEqual(os.listdir(self.ws), [])
                    else:
                        self.assertIn('kept the git objects', out)
                self.assert_outside_kept()

    @staticmethod
    def readme_section():
        """The README's "Keep the object store" section, its whitespace folded."""
        with open(os.path.join(HERE, 'README.md'), encoding='utf-8') as f:
            return ' '.join(f.read().split('\n## Keep the object store\n', 1)[1].split('\n## ', 1)[0].split())

    def test_the_readme_says_adding_an_object_file_is_enough_to_poison_the_store(self):
        """Not only a rewritten object file changes what the next checkout writes: a new one does, with nothing
        existing changed (a loose object under a false name, a new pack and index). The same trust condition holds."""
        text = self.readme_section()
        for said in ('or it only adds files and changes none', 'a loose object under a name that is not its hash',
                     'a new pack and index that hold other content under a name the store already has'):
            self.assertIn(said, text)

    def test_the_readme_says_kept_objects_survive_into_the_next_job(self):
        """What a job fetched or wrote into the store stays readable by the next job on that runner, so the jobs that
        share it need the same data-access rule."""
        text = self.readme_section()
        for said in ('Kept objects survive into the next job.', 'which can read it with `git cat-file`',
                     "every job that shares a runner's object store needs the same data-access rule"):
            self.assertIn(said, text)

    def test_the_readme_says_which_jobs_gain_nothing(self):
        """Round 2: a job's own fetch with --filter or --depth after its checkout makes the clone partial or shallow,
        so the next wipe is full; and a same-commit detached checkout costs the job after it one full fetch."""
        text = self.readme_section()
        for said in ('**Job shapes that gain nothing.**', 'runs its own `git fetch` with `--filter` or `--depth`',
                     'fork-secret-scan', 'the same commit again, detached'):
            self.assertIn(said, text)

    def test_each_checkout_path_keeps_its_own_and_other_repositories_go(self):
        a, b, c = self.used('a'), self.used('b'), self.used('c')
        heads = {p: git(p, 'rev-parse', 'HEAD') for p in (a, b)}
        self.keep('a', 'b')
        self.assertEqual(sorted(os.listdir(self.ws)), ['a', 'b'])
        for p in (a, b):
            self.assertEqual((os.listdir(p), git(p, 'rev-parse', 'HEAD')), (['.git'], heads[p]))

    def test_without_it_the_whole_workspace_goes(self):
        self.used()
        self.assertEqual(self.run_cli('prepare', '--path', '.')[0], 0)
        self.assertEqual(os.listdir(self.ws), [])

    def test_the_action_input_and_the_runner_variable(self):
        with open(os.path.join(HERE, 'action.yml'), encoding='utf-8') as fh:
            run = fh.read().split('      run: |\n', 1)[1]
        script = '\n'.join(line[8:] for line in run.splitlines())
        stub = os.path.join(self.d, 'stub')
        os.makedirs(stub)
        with open(os.path.join(stub, 'git_clean.py'), 'w') as f:
            f.write('import sys\nprint(" ".join(sys.argv[1:]))\n')
        keep = 'prepare --path . --keep-objects'
        for given, runner, want in (('', None, 'prepare --path .'), ('true', None, keep), ('', 'true', keep),
                                    ('false', 'true', 'prepare --path .'), ('yes', None, None)):
            with self.subTest(given=given, runner=runner):
                env = {'PATH': os.environ['PATH'], 'GITHUB_ACTION_PATH': stub, 'CHECKOUT_PATH': '.',
                       'KEEP_OBJECTS': given, **({'FORK_CI_GIT_CLEAN_KEEP_OBJECTS': runner} if runner else {})}
                r = subprocess.run(['bash', '-c', script], env=env, text=True, capture_output=True)
                if want is None:
                    self.assertEqual(r.returncode, 2, r.stdout)
                else:
                    self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)

    def assert_outside_kept(self):
        Wipe.assert_outside_kept(self)


class FixedGitConfig(Base):
    """Every fork-ci git call that reads a checkout runs with no global or system config and the safe flags: a broken
    global/system config (any key in it would be read) breaks nothing, a planted fsmonitor runs nothing."""

    def setUp(self):
        super().setUp()
        self.repo = self.checkout()
        self.plant(self.repo, ('core.fsmonitor', self.touch_cmd()))
        broken = os.path.join(self.outside, 'broken.config')
        with open(broken, 'w') as f:
            f.write('[core\n')
        self.hostile = {'GIT_CONFIG_GLOBAL': broken, 'GIT_CONFIG_SYSTEM': broken, 'GIT_CONFIG_NOSYSTEM': '0',
                        'HOME': self.outside}

    def helpers(self):
        """(name, call(*git args) -> stdout or None) of every module's own git helper."""
        jc = load('job_changed', os.path.join(ACTIONS, 'job-changed', 'job_changed.py'))
        ds = load('docs_scope', os.path.join(ACTIONS, 'docs-scope', 'docs_scope.py'))
        ts = load('test_select', os.path.join(ACTIONS, 'test-select', 'test_select.py'))
        tb = load('tested_base', os.path.join(ACTIONS, 'pr-queue', 'tested-base', 'tested_base.py'))
        sys.path.insert(0, os.path.join(ACTIONS, 'pr-queue'))
        hc = load('head_check', os.path.join(ACTIONS, 'head-check', 'head_check.py'))
        wt = load('weakened_tests', os.path.join(ACTIONS, 'weakened-tests', 'weakened_tests.py'))
        repo = self.repo

        def in_repo(fn):
            def call(*a):
                old = os.getcwd()
                os.chdir(repo)
                try:
                    return fn(*a)
                finally:
                    os.chdir(old)
            return call

        def test_select(*a):
            try:
                return ts.git(*a, cwd=repo)
            except ts.AllTests:
                return None

        def head_check(*a):
            r = hc.Checkout(repo).git(*a)
            return r.stdout if r.returncode == 0 else None

        return (('job_changed', in_repo(jc.git)), ('docs_scope', in_repo(ds.git)), ('test_select', test_select),
                ('tested_base', lambda *a: tb.git(repo, *a)), ('head_check', head_check),
                ('weakened_tests', wt.Git(repo)))

    def test_helpers_ignore_global_and_system_config(self):
        with unittest.mock.patch.dict(os.environ, self.hostile):
            for name, call in self.helpers():
                with self.subTest(module=name):
                    self.assertTrue(call('rev-parse', 'HEAD'), f'{name}: git read the global or system config')

    def test_helpers_ignore_the_home_attributes_file(self):
        """GIT_CONFIG_GLOBAL does not stop git reading ~/.config/git/attributes ($XDG_CONFIG_HOME/git/attributes)."""
        home, xdg = os.path.join(self.d, 'home'), os.path.join(self.d, 'xdg')
        for d in (os.path.join(home, '.config', 'git'), os.path.join(xdg, 'git')):
            os.makedirs(d)
            with open(os.path.join(d, 'attributes'), 'w') as f:
                f.write('a.txt evil=planted\n')
        rest = {k: v for k, v in os.environ.items() if k != 'XDG_CONFIG_HOME'}
        for extra in ({'HOME': home}, {'HOME': home, 'XDG_CONFIG_HOME': xdg}):
            with unittest.mock.patch.dict(os.environ, {**rest, **extra}, clear=True):
                plain = subprocess.run(['git', 'check-attr', 'evil', '--', 'a.txt'], cwd=self.repo, text=True,
                                       capture_output=True, env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull,
                                                                 'GIT_CONFIG_NOSYSTEM': '1'}).stdout
                self.assertIn('planted', plain, 'the planted attributes file is not read: the test plants nothing')
                for name, call in self.helpers():
                    with self.subTest(module=name, **extra):
                        out = call('--work-tree', self.repo, 'check-attr', 'evil', '--', 'a.txt')
                        out = out.decode() if isinstance(out, bytes) else out
                        self.assertIn('unspecified', out or '', f'{name}: git read the home attributes file')

    def test_no_system_attributes_either(self):   # $(prefix)/etc/gitattributes cannot be planted in a test
        self.assertEqual(G.GIT_ENV.get('GIT_ATTR_NOSYSTEM'), '1')
        self.assertEqual(G.GIT_SAFE[G.GIT_SAFE.index('core.attributesFile=/dev/null') - 1], '-c')

    def test_helpers_run_no_planted_fsmonitor(self):
        for name, call in self.helpers():
            if name == 'head_check':
                continue   # --git-dir with no work tree: status cannot run, so fsmonitor never could
            with self.subTest(module=name):
                call('status')
                self.assertFalse(os.path.exists(self.marker), f'{name}: git ran the planted core.fsmonitor')
            if os.path.exists(self.marker):
                os.remove(self.marker)

    def test_queue_and_gate_git_ignore_global_and_system_config(self):
        """pr-queue's cache git and init, and the head gate's init (bare repositories, not a checkout)."""
        sys.path.insert(0, os.path.join(ACTIONS, 'pr-queue'))
        sys.path.insert(0, os.path.join(ACTIONS, 'head-check'))
        import pr_queue
        import head_gate
        q = object.__new__(pr_queue.Queue)
        q.cache, q.read_token, q.remote = os.path.join(self.d, 'cache', 'repo.git'), None, 'https://github.com/o/r.git'
        with unittest.mock.patch.dict(os.environ, self.hostile), \
                unittest.mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertTrue(q.own_cache(), out.getvalue())                      # git init --bare
            self.assertEqual(q.git('rev-parse', '--is-bare-repository').stdout.strip(), 'true')   # Cache.git
            path, why = head_gate.bare_repository(self.d, 'gate')
            self.assertIsNone(why)
            self.assertTrue(os.path.isdir(path))

    def test_one_source(self):
        """The constants each self-contained module carries are git_clean's (docs_scope must stay one file for
        actions/pinned, so it cannot import them)."""
        sys.path.insert(0, os.path.join(ACTIONS, 'pr-queue'))
        import pr_queue
        self.assertEqual(pr_queue.GIT_ENV, G.GIT_ENV)
        self.assertEqual(pr_queue.GIT_SAFE, G.GIT_SAFE)
        self.assertEqual(set(pr_queue.UNTRUSTED_FILES), {*G.UNTRUSTED_FILES, 'shallow'})   # git_clean: shallow apart
        for folder, name in (('job-changed', 'job_changed'), ('docs-scope', 'docs_scope'),
                             ('test-select', 'test_select'), ('pr-queue/tested-base', 'tested_base'),
                             ('weakened-tests', 'weakened_tests'), ('handoff-put', 'handoff'),
                             ('root-cause', 'prove')):
            with self.subTest(module=name):
                mod = load(name, os.path.join(ACTIONS, folder, f'{name}.py'))
                self.assertEqual(mod.GIT_ENV, G.GIT_ENV)
                self.assertEqual(mod.GIT_SAFE, G.GIT_SAFE)


class Actions(unittest.TestCase):
    """Every action whose code runs git in a checkout runs `git_clean.py check` first; git-clean's own action runs
    `prepare`. Found by reading the folders, so a new action that calls git is caught too."""

    # Actions whose git calls never read a checkout: pr-queue runs git only in its own bare cache (whole config
    # compared with CACHE_CONFIG), head-check's gate in a bare repository it makes.
    OWN_REPOSITORY = {'pr-queue'}

    def action_files(self):
        for root, _, files in os.walk(ACTIONS):
            if 'action.yml' in files and os.path.basename(root) != 'git-clean':
                yield root, os.path.join(root, 'action.yml')

    def test_actions_that_run_git_check_first(self):
        seen = []
        for root, path in self.action_files():
            with open(path, encoding='utf-8') as fh:
                text = fh.read()
            # Its folder's scripts, and another action folder's script that it runs (handoff-get runs handoff-put's).
            scripts = {os.path.join(root, f) for f in os.listdir(root)
                       if f.endswith('.py') and not f.endswith('.test.py')}
            for ref in re.findall(r'"\$GITHUB_ACTION_PATH/([^"]+\.py)"', text):
                script = os.path.normpath(os.path.join(root, ref))
                if os.path.commonpath([script, ACTIONS]) == ACTIONS and os.path.relpath(script, ACTIONS).split(
                        os.sep)[0] != 'git-clean':
                    scripts.add(script)
            code = ''
            for script in sorted(scripts):
                with open(script, encoding='utf-8') as fh:
                    code += fh.read()
            if "['git'" not in code or os.path.relpath(root, ACTIONS) in self.OWN_REPOSITORY:
                continue
            seen.append(os.path.relpath(root, ACTIONS))
            steps = text.split('\n  steps:\n', 1)[1]
            first = ('\n' + steps).split('\n    - ')[1]
            self.assertIn('git-clean/git_clean.py" check --path', first, f'{path}: the first step must be the check')
            self.assertIn('--require', first, path)
        self.assertEqual(sorted(seen), ['check-record', 'doc-check', 'docs-scope', 'handoff-get', 'handoff-put',
                                        'head-check', 'job-changed', 'pr-queue/tested-base', 'resumable-batch',
                                        'root-cause', 'test-select', 'weakened-tests'])

    def test_git_clean_action_runs_prepare(self):
        with open(os.path.join(HERE, 'action.yml'), encoding='utf-8') as fh:
            text = fh.read()
        self.assertIn('git_clean.py" prepare --path "$CHECKOUT_PATH"', text)


if __name__ == '__main__':
    unittest.main()
