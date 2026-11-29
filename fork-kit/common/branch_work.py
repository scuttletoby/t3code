"""branch_work: does a local branch hold commits of its own? One rule for every kit that reads branches: the
gardener's worktrees check (which reports) and the cleaner (which removes) read it from here, so the two never
disagree about a branch (gardener #1265: a fresh worktree that was only rebased was "merged" to one and kept by the
other).

A branch has commits of its own when its upstream is a branch other than the base (it was pushed under its own
name, so its commits were made somewhere), or when its reflog holds a commit: a `commit`, `merge`, `cherry-pick`,
`pull`, `am` or `revert` entry. A reflog of only its creation, rebases onto the base, resets and renames holds no
commit of its own: such a branch is never "merged", whatever its tip is in; at most it is unused. No reflog at all
(expired, or never written) says nothing: the caller keeps its own rule for that case.

Pure: the caller reads git its own way and passes the reflog's subjects (`git reflog --format=%gs`, or the text
after the tab of each line of .git/logs/refs/heads/NAME).
"""
import re

# The reflog subject of an update that put a commit on the branch. Anything else (branch: Created from ...,
# rebase (finish): ..., reset: moving to ..., Branch: renamed ...) put none there.
WORK = re.compile(r'(?:commit(?: \([a-z ]+\))?|merge [^:]*|cherry-pick|pull(?: [^:]*)?|am|revert)\s*:', re.I)


def upstream_branch(upstream):
    """The branch name of an upstream ref (refs/remotes/origin/x or refs/heads/x): x; '' when there is none."""
    return re.sub(r'^refs/(?:heads/|remotes/[^/]+/)', '', upstream or '')


def own_commits(subjects, upstream='', base_branch=''):
    """True when the branch has commits of its own, False when its reflog shows none, None when there is no reflog
    to tell (and no upstream of its own). `subjects`: its reflog's subjects, any order; `upstream`: its upstream ref
    (`%(upstream)`), '' for none; `base_branch`: the branch "merged" means merged into (main), not origin/main."""
    up = upstream_branch(upstream)
    if upstream and up not in (base_branch, 'HEAD'):
        return True
    subjects = [s for s in subjects if s is not None]
    if not subjects:
        return None
    return any(WORK.match(s.strip()) for s in subjects)
