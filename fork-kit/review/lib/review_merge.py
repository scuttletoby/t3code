"""`review_kit.py merge`: merge one pull request only when the head gate would pass its head now (../README.md, "Merge").

The merge conveyor (the `fork:merge-ready` label) merged pull requests with fewer lens reads than their review rules
ask (a critical change with the code lens alone, issue #1287): the gate's check was never required, so nothing held
them. This command is the gate's own judgement, run by whoever merges, before the merge: head_check.decide in bare mode
(the same code the gate's check run uses, imported, never copied), on the base tip and the head fetched by sha into a
new bare repository. The config and the review rules come from the base tip, so a pull request cannot loosen its own.
In `enforce` the path rules name the lenses of the head's weight (a seam-list-only change hits the `gate` rule, so it
needs the merge-path and state lenses), and every one of them must have read this head, or an override must vouch for
it.

Fail closed: the merge runs only after a pass. Anything else holds the pull request and says why: GitHub or git cannot
be read, the pull request is not open, a draft, into another branch or at another head than the caller named, the
config at the base tip is missing or the gate refuses it, the path rules cannot judge the change, a required lens has
not read the head, a finding or round is open. The merge itself is pinned to the judged head (`gh pr merge
--match-head-commit`), so a push after the judgement is refused by GitHub, and it is no auto-merge: GitHub's required
checks must already pass, or GitHub refuses and the pull request is held.

Exit codes: 0 merged (with --dry-run: would merge), 1 held, 2 a bad call (review_kit.Problem).
State: reads, then at most one merge. A run stopped half-way leaves nothing (the bare repository is removed); a run
again judges again from scratch.
"""
import os
import shutil
import sys
import tempfile
import time

sys.dont_write_bytecode = True

import head_check  # noqa: E402  (review_kit put fork-ci/actions/head-check and pr-queue on the path)
import head_gate  # noqa: E402
import pr_queue  # noqa: E402

HELD, MERGED = 1, 0


def base_tip(repo, gh):
    """(branch, tip sha, None) or (None, None, why): the default branch and its tip, as the gate reads them."""
    branch, why = head_gate.default_branch(repo, gh)
    if branch is None:
        return None, None, why
    ref, why, _ = head_gate.api(gh, f'repos/{repo}/git/ref/heads/{head_gate.urllib.parse.quote(branch, safe="/")}')
    tip = str(((ref or {}).get('object') or {}).get('sha') or '').lower() if isinstance(ref, dict) else ''
    if not pr_queue.SHA.fullmatch(tip):
        return branch, None, f'could not read the tip of {branch}: {why or "no sha"}'
    return branch, tip, None


def pull_head(repo, number, branch, gh, want=None):
    """(head sha, None) or (None, why): the pull request is open, ready and into `branch`, at `want` when given."""
    listed, why = head_gate.open_heads(repo, gh, branch)
    if listed is None:
        return None, why
    found = [(draft, sha) for n, draft, sha, base in listed if n == number and base == branch]
    if not found:
        return None, f'#{number} is no open pull request into {branch} (closed, merged or into another branch)'
    draft, sha = found[0]
    if draft:
        return None, f'#{number} is a draft'
    if want and sha != want:
        return None, f'#{number} is at {sha[:12]} now, not at {want[:12]} (pushed again): judge the new head'
    return sha, None


def judge_at(repo, number, branch, tip, config_path, required_text, work, remote, gh, out, sleep, decide, want=None):
    sha, why = pull_head(repo, number, branch, gh, want)
    if why:
        return False, why, None, None
    required, problems = head_check.required_names(required_text)
    if problems:
        return False, 'the required lenses name no lens: ' + '; '.join(problems), sha, None
    problem = pr_queue.git_problem() or pr_queue.remote_problem(remote)
    if problem:
        return False, problem, sha, None
    path, problem = head_gate.bare_repository(work, f'merge-{sha[:12]}')
    try:
        if problem:
            return False, problem, sha, None
        checkout = head_check.Checkout(path, bare=(tip, sha), remote=remote)
        problem = head_gate.fetch(checkout, tip, sha)
        if problem:
            return False, f'could not fetch the base and the head: {problem}', sha, None
        if not required and (problem := head_gate.empty_lenses_problem(checkout, config_path)):
            return False, problem, sha, None
        shared = list(filter(None, [checkout.problem()]))
        _, good, why, rows = decide(repo, str(number), config_path, checkout, required, False, gh, sleep, out, shared)
        head_check.report(good, why, rows, str(number), {}, out)
        if not good:
            return False, why, sha, None
        cfg = head_check.base_config(checkout, config_path, [])
        if cfg is None:   # decide read it a moment ago: unknown never merges
            return False, f'the config {config_path} at the base tip cannot be read again', sha, None
        return True, why, sha, cfg.merge_method
    finally:
        if path:
            shutil.rmtree(path, ignore_errors=True)


def merge(repo, number, config_path, required_text='', head=None, dry_run=False, work=None, remote=None,
          gh=head_gate.gh_run, out=print, sleep=time.sleep, decide=head_check.decide):
    """MERGED or HELD, after printing why. See the module's doc."""
    def held(why):
        out(f'held: #{number}: {head_check.escape(why)}')
        return HELD
    if not pr_queue.REPO_RE.fullmatch(repo or ''):
        return held(f'--repo {repo!r} is not owner/name')
    if head is not None and not pr_queue.SHA.fullmatch(head):
        return held(f'--head {head!r} is not a full lower-case commit sha')
    remote = remote or f'{head_gate.SERVER}/{repo}.git'
    own = work is None
    work = tempfile.mkdtemp(prefix='review-merge-') if own else work
    try:
        try:
            branch, tip, why = base_tip(repo, gh)
            if why:
                return held(why)
            ok, why, sha, method = judge_at(repo, number, branch, tip, config_path, required_text, work, remote, gh,
                                            out, sleep, decide, head)
        except Exception as e:   # unknown never merges
            return held(f'the judgement failed: {type(e).__name__}: {e}')
        if not ok:
            return held(why)
        if dry_run:
            out(f'would merge: #{number} at {sha} ({method}): {head_check.escape(why)}')
            return MERGED
        r = gh('pr', 'merge', str(number), '--repo', repo, f'--{method}', '--match-head-commit', sha)
        if r.returncode != 0:
            return held(f'GitHub did not merge it at {sha[:12]}: {head_gate.said(r)}')
        out(f'merged: #{number} at {sha} ({method})')
        return MERGED
    finally:
        if own:
            shutil.rmtree(work, ignore_errors=True)
