"""branch_work: does a local branch hold commits of its own? One rule for every kit that reads branches: the
gardener's worktrees check (which reports) and the cleaner (which removes) read it from here, so the two never
disagree about a branch (gardener #1265: a fresh worktree that was only rebased was "merged" to one and kept by the
other).

A branch has commits of its own when its upstream is a branch other than the base (it was pushed under its own
name, so its commits were made somewhere), when its tip is the head of a merged or closed pull request (the caller
passes those heads; the gardener, which reads no GitHub, passes none), or when its reflog holds a commit: a
`commit`, `merge`, `cherry-pick`, `pull`, `am` or `revert` entry. The tip rule closes every way a branch lands on a
pull request's commits without a commit entry: made on them (`branch: Created from FETCH_HEAD`), moved with
`branch -f` or `checkout -B` (`branch: Reset to ...`), rebased onto them, `fetch . pr:x`, or reset to `HEAD@{n}`.

A reflog of only its creation, rebases, resets and renames holds no commit of its own: such a branch is never
"merged", whatever its tip is in; at most it is unused. A reset counts as no work only when it moves onto the base,
back along the branch (`HEAD~1`) or to `HEAD@{n}`; a reset onto anything else (a pull request's commits fetched with
`reset --hard FETCH_HEAD`, then pushed without -u) may have put work there that the reflog cannot see, so it says
nothing, as no reflog at all (never written, or all expired) does: the caller keeps its own rule for that case.

Some "no work" answers rest on a reflog that cannot really tell: one cut short by expiry (it no longer starts at the
branch's creation), a reset to `HEAD@{n}` (HEAD's own reflog: after a checkout it names another branch's tip), a
reset onto a branch only named like the base (`feature/main`, `upstream/main`). They stay "no work", so the cleaner
keeps the branch as before (nothing moves toward a delete); `no_work_doubt` names the reason, so neither kit calls
such a branch empty with a wrong one.

Pure: the caller reads git its own way and passes the reflog's subjects (`git reflog --format=%gs`, or the text
after the tab of each line of .git/logs/refs/heads/NAME).
"""
import re

# The reflog subject of an update that put a commit on the branch. Anything else (branch: Created from ...,
# rebase (finish): ..., reset: moving to ..., Branch: renamed ...) put none there.
WORK = re.compile(r'(?:commit(?: \([a-z ]+\))?|merge [^:]*|cherry-pick|pull(?: [^:]*)?|am|revert)\s*:', re.I)
# The first entry of a branch's reflog: `branch`, `checkout -b`/`-B`, `switch -c`, `worktree add -b`; `clone`;
# `fetch a:b` making b; `branch -c` (which copies the old branch's reflog, its creation too).
CREATED = re.compile(r'(?:branch: Created from |clone: from |Branch: copied |fetch .*: storing head$)')

RESET = re.compile(r'reset: moving to (.*)$', re.I)
BACK = re.compile(r'HEAD(?:[~^@].*)?$')
HEAD_LOG = re.compile(r'HEAD@\{')


def upstream_branch(upstream):
    """The branch name of an upstream ref (refs/remotes/origin/x or refs/heads/x): x; '' when there is none."""
    return re.sub(r'^refs/(?:heads/|remotes/[^/]+/)', '', upstream or '')


def onto_base(target, base_branch, remote='origin'):
    """True when a reset's target is the base branch itself: main, refs/heads/main, origin/main or
    refs/remotes/origin/main, where `remote` is the remote whose default branch the base is. Not feature/main (a
    local branch) or upstream/main (another remote, with commits origin may lack)."""
    r, b = re.escape(remote), re.escape(base_branch)
    return bool(base_branch) and re.fullmatch(rf'(?:refs/heads/|(?:refs/remotes/)?{r}/)?{b}', target) is not None


def like_base(target, base_branch):
    """True when a target is the base or only named like it, one folder further down: feature/main, upstream/main,
    refs/remotes/upstream/main. A reset onto one still reads as no work (keep); no_work_doubt says it is not the base."""
    return bool(base_branch) and re.fullmatch(r'(?:refs/heads/|(?:refs/remotes/)?[^/]+/)?' + re.escape(base_branch),
                                              target) is not None


def own_commits(subjects, upstream='', base_branch='', tip='', heads=()):
    """True when the branch has commits of its own, False when its reflog shows none, None when there is no reflog
    to tell (and no upstream of its own). `subjects`: its reflog's subjects, any order; `upstream`: its upstream ref
    (`%(upstream)`), '' for none; `base_branch`: the branch "merged" means merged into (main), not origin/main;
    `tip`: the branch's commit; `heads`: the head commits of merged or closed pull requests."""
    up = upstream_branch(upstream)
    if upstream and up not in (base_branch, 'HEAD'):
        return True
    if tip and tip in heads:
        return True
    subjects = [s for s in subjects if s is not None]
    if not subjects:
        return None
    if any(WORK.match(s.strip()) for s in subjects):
        return True
    for s in subjects:
        m = RESET.match(s.strip())
        if m and not (BACK.match(m.group(1)) or like_base(m.group(1), base_branch)):
            return None
    return False


def no_work_doubt(subjects, base_branch, remote='origin'):
    """Why a reflog that own_commits reads as no work cannot really tell, '' when it can. The answer stays no work
    (the cleaner keeps the branch); this is only the reason to give instead of "no commits of its own"."""
    subjects = [s.strip() for s in subjects if s is not None]
    if not subjects:
        return ''
    if not any(CREATED.match(s) for s in subjects):
        return 'its reflog no longer goes back to where the branch was made: expired'
    for s in subjects:
        m = RESET.match(s)
        target = m.group(1) if m else ''
        if HEAD_LOG.match(target):
            return f"it was reset to {target}, which may have been another branch's tip"
        if m and like_base(target, base_branch) and not onto_base(target, base_branch, remote):
            return f'it was reset onto {target}, which is not {remote}/{base_branch}'
    return ''
