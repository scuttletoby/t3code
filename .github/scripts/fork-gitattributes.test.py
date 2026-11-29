#!/usr/bin/env python3
"""Tests of .github/.gitattributes (fork only): merge=union applies to fork-ci-tests.txt and to nothing else, every
rule names a file that exists, and two branches that each add a test line merge cleanly in local git (a throwaway
repository carrying this file). Run: python3 -I -B <this>."""
import os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GITHUB = os.path.dirname(HERE)
ROOT = os.path.dirname(GITHUB)
ATTRS = os.path.join(GITHUB, '.gitattributes')
GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}


def git(cwd, *args, check=True):
    return subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, check=check,
                          env={**os.environ, **GIT_ENV})


def rules():
    with open(ATTRS) as f:
        return [line.split() for line in f if line.strip() and not line.lstrip().startswith('#')]


class Attributes(unittest.TestCase):
    def test_fork_ci_tests_list_merges_by_union(self):
        r = git(ROOT, 'check-attr', 'merge', '--', '.github/fork-ci-tests.txt')
        self.assertEqual(r.stdout.strip(), '.github/fork-ci-tests.txt: merge: union', r.stderr)

    def test_order_sensitive_and_structured_lists_do_not(self):
        for path in ('.github/fork-owned-paths.txt', '.github/fork-secret-sweep-gone-tips.txt',
                     '.github/fork-seams.json', '.github/workflows/fork-checks.yml', 'FORK_CHANGES.md'):
            r = git(ROOT, 'check-attr', 'merge', '--', path)
            self.assertEqual(r.stdout.strip(), f'{path}: merge: unspecified', path)

    def test_only_union_rules_for_files_that_exist(self):
        """A renamed or removed list must take its rule with it; any other attribute needs its own review."""
        self.assertTrue(rules())
        for rule in rules():
            self.assertEqual(rule[1:], ['merge=union'], rule)
            self.assertNotIn('*', rule[0], rule)
            self.assertTrue(os.path.isfile(os.path.join(GITHUB, rule[0])), rule)


class LocalMerge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='fork-gitattributes-')
        self.addCleanup(shutil.rmtree, self.tmp)
        git(self.tmp, 'init', '-q', '-b', 'main')
        os.makedirs(os.path.join(self.tmp, '.github'))

    def write(self, path, text):
        with open(os.path.join(self.tmp, path), 'w') as f:
            f.write(text)
        git(self.tmp, 'add', path)

    def two_branches_add_a_test(self, attrs):
        if attrs:
            shutil.copy(ATTRS, os.path.join(self.tmp, '.github', '.gitattributes'))
            git(self.tmp, 'add', '.github/.gitattributes')
        self.write('.github/fork-ci-tests.txt', 't1\nt2\nt3\n')
        git(self.tmp, 'commit', '-q', '-m', 'base')
        git(self.tmp, 'switch', '-q', '-c', 'pr')
        self.write('.github/fork-ci-tests.txt', 't1\nt2\ntP\nt3\n')
        git(self.tmp, 'commit', '-q', '-m', 'P')
        git(self.tmp, 'switch', '-q', 'main')
        self.write('.github/fork-ci-tests.txt', 't1\nt2\ntM\nt3\n')
        git(self.tmp, 'commit', '-q', '-m', 'M')
        return git(self.tmp, 'merge', '-q', '--no-edit', 'pr', check=False)

    def test_two_added_tests_merge_cleanly(self):
        r = self.two_branches_add_a_test(attrs=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.tmp, '.github', 'fork-ci-tests.txt')) as f:
            self.assertEqual(f.read().split(), ['t1', 't2', 'tM', 'tP', 't3'])

    def test_without_the_file_they_conflict(self):
        """What the rule saves: the same two branches without it."""
        r = self.two_branches_add_a_test(attrs=False)
        self.assertNotEqual(r.returncode, 0)


if __name__ == '__main__':
    unittest.main()
