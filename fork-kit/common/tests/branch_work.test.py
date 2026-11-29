"""Contract tests for fork-kit/common/branch_work.py: the one rule for "has this branch commits of its own?" that the
gardener's worktrees check and the cleaner both read. Pure: no git, no files.

  python3 -I -B fork-kit/common/tests/branch_work.test.py
"""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import branch_work  # noqa: E402

CREATED = 'branch: Created from main'
REBASED = 'rebase (finish): refs/heads/x onto 0123abc'


class OwnCommits(unittest.TestCase):
    def test_only_made_or_rebased_is_no_work(self):
        for subjects in ([CREATED], [REBASED, CREATED], ['reset: moving to HEAD~1', CREATED], ['Branch: renamed a to b']):
            with self.subTest(subjects=subjects):
                self.assertIs(branch_work.own_commits(subjects, '', 'main'), False)

    def test_a_commit_is_work(self):
        for entry in ('commit: add x', 'commit (amend): add x', 'commit (merge): Merge main', 'commit (initial): x',
                      "merge origin/main: Fast-forward", 'cherry-pick: x', 'pull: Fast-forward', 'am: x', 'revert: x'):
            with self.subTest(entry=entry):
                self.assertIs(branch_work.own_commits([REBASED, entry, CREATED], '', 'main'), True)

    def test_a_reset_onto_the_base_or_back_is_no_work(self):
        for target in ('main', 'origin/main', 'refs/remotes/origin/main', 'refs/heads/main', 'HEAD', 'HEAD~2',
                       'HEAD@{1}'):
            with self.subTest(target=target):
                self.assertIs(branch_work.own_commits([f'reset: moving to {target}', CREATED], '', 'main'), False)

    def test_a_reset_onto_other_work_says_nothing(self):
        """#1283 code lens: a branch moved onto a pull request's commits (`git reset --hard FETCH_HEAD`) and pushed
        without -u holds that work: the reflog cannot tell, so the caller's own rule judges it."""
        for target in ('FETCH_HEAD', 'origin/fix-2', '0123abcd', 'refs/pull/8/head'):
            with self.subTest(target=target):
                self.assertIsNone(branch_work.own_commits([f'reset: moving to {target}', CREATED], '', 'main'))
        self.assertIs(branch_work.own_commits(['commit: x', 'reset: moving to FETCH_HEAD', CREATED], '', 'main'), True)

    def test_no_reflog_says_nothing(self):
        self.assertIsNone(branch_work.own_commits([], '', 'main'))
        self.assertIsNone(branch_work.own_commits([None], 'refs/remotes/origin/main', 'main'))

    def test_an_upstream_of_its_own_is_work(self):
        self.assertIs(branch_work.own_commits([CREATED], 'refs/remotes/origin/fix-2', 'main'), True)
        self.assertIs(branch_work.own_commits([], 'refs/heads/other', 'main'), True)

    def test_tracking_the_base_is_no_work(self):
        self.assertIs(branch_work.own_commits([CREATED], 'refs/remotes/origin/main', 'main'), False)
        self.assertIs(branch_work.own_commits([CREATED], 'refs/heads/main', 'main'), False)

    def test_upstream_branch(self):
        self.assertEqual(branch_work.upstream_branch('refs/remotes/origin/a/b'), 'a/b')
        self.assertEqual(branch_work.upstream_branch('refs/heads/main'), 'main')
        self.assertEqual(branch_work.upstream_branch(''), '')
        self.assertEqual(branch_work.upstream_branch(None), '')


if __name__ == '__main__':
    unittest.main()
