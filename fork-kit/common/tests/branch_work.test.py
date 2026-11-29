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

    def test_a_tip_at_an_ended_pull_requests_head_is_work(self):
        """#1342 lenses: every way a branch lands on a pull request's commits without a commit entry (made on them,
        `branch -f`, `checkout -B`, a rebase onto them, `fetch . pr:x`, a reset to HEAD@{n}) counts as work once its
        tip is the head of a merged or closed pull request: the caller then judges it by that pull request."""
        routes = (['branch: Created from FETCH_HEAD'], ['branch: Reset to fix', CREATED], [REBASED, CREATED],
                  ['fetch . pr:x: storing head'], ['fetch . pr:x: fast-forward', CREATED],
                  ['reset: moving to HEAD@{1}', CREATED], [])
        for subjects in routes:
            with self.subTest(subjects=subjects):
                self.assertIs(branch_work.own_commits(subjects, '', 'main', tip='0123abcd', heads={'0123abcd'}), True)
                if subjects:   # a tip that is no such head: still no work, so the cleaner keeps it, as before
                    self.assertIs(branch_work.own_commits(subjects, '', 'main', tip='0123abcd', heads={'4567'}),
                                  False)
        self.assertIs(branch_work.own_commits([CREATED], '', 'main', tip='', heads={''}), False)

    def test_the_base_is_the_real_remotes_default_branch(self):
        """#1342 state lens: `feature/main` (a local branch) and `upstream/main` (another remote) are not the base."""
        for target in ('main', 'origin/main', 'refs/heads/main', 'refs/remotes/origin/main'):
            with self.subTest(target=target):
                self.assertTrue(branch_work.onto_base(target, 'main'))
        for target in ('feature/main', 'upstream/main', 'refs/remotes/upstream/main', 'refs/heads/feature/main',
                       'origin/feature/main', 'mainx', ''):
            with self.subTest(target=target):
                self.assertFalse(branch_work.onto_base(target, 'main'))
        self.assertTrue(branch_work.onto_base('upstream/main', 'main', remote='upstream'))
        self.assertFalse(branch_work.onto_base('main', ''))

    def test_doubts_keep_the_answer_and_change_the_reason(self):
        """A reflog cut short by expiry, a reset to HEAD@{n}, and a reset onto a branch merely named like the base
        still read as no work (the cleaner keeps the branch, nothing moves toward a delete), but say why the reflog
        cannot tell."""
        cases = {
            ('reset: moving to HEAD~1',): 'expired',
            ('rebase (finish): refs/heads/x onto 0123abc',): 'expired',
            ('reset: moving to HEAD@{1}', CREATED): 'HEAD@{1}',
            ('reset: moving to feature/main', CREATED): 'feature/main',
            ('reset: moving to refs/remotes/upstream/main', CREATED): 'refs/remotes/upstream/main',
        }
        for subjects, word in cases.items():
            with self.subTest(subjects=subjects):
                self.assertIs(branch_work.own_commits(list(subjects), '', 'main'), False)
                self.assertIn(word, branch_work.no_work_doubt(list(subjects), 'main'))

    def test_no_doubt_when_the_reflog_tells(self):
        for subjects in ([CREATED], [REBASED, CREATED], ['reset: moving to HEAD~1', CREATED],
                         ['reset: moving to origin/main', CREATED], ['Branch: renamed a to b', CREATED],
                         ['fetch . pr:x: storing head'], ['clone: from https://example.invalid/r.git'],
                         ['Branch: renamed refs/heads/e to refs/heads/e2', 'Branch: copied refs/heads/f to refs/heads/e'],
                         [], [None]):
            with self.subTest(subjects=subjects):
                self.assertEqual(branch_work.no_work_doubt(subjects, 'main'), '')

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
