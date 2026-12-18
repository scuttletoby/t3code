"""`review_kit.py merge`: merge one pull request only when the head gate would pass its head now (../README.md, "Merge").

The merge conveyor (the `fork:merge-ready` label) merged pull requests with fewer lens reads than their review rules
ask (a critical change with the code lens alone, issue #1287): the gate's check was never required, so nothing held
them. This command is the gate's own judgement, run by whoever merges, before the merge: head_check.decide in bare mode
(the same code the gate's check run uses, imported, never copied), on the base tip and the head fetched by sha into a
bare repository. In `enforce` the path rules name the lenses of the head's weight (a seam-list-only change hits the
`gate` rule, so it needs the merge-path and state lenses), and every one of them must have read this head, or an
override must vouch for it.

The base tip is the trust root, never the checkout that runs the command: the kit settings (which name the queue
config), the config and the review rules are read from the base tip in the bare repository, and the command's own code
and the gate code it imports (CODE_DIRS) must be the base tip's, byte for byte, or the pull request is held. Run from a
pull request's worktree that changes that code, or from a stale checkout, it judges nothing.

Fail closed: the merge runs only after a pass. Anything else holds the pull request and says why: GitHub or git cannot
be read, the pull request is not open, a draft, into another branch or at another head than the caller named, the
running code is not the base tip's, the config at the base tip is missing or the gate refuses it, the path rules cannot
judge the change, a required lens has not read the head, a finding or round is open, the newest fork-ci-result on the
head is not green or is no full run, or a check only the full run posts (the config's label_run_checks) is missing or
not green (ci_problem), the head or the base tip moved between the judgement and the merge call. A hold also
turns GitHub's auto-merge off when it is on (or when GitHub does not say), since an armed auto-merge would merge the
held head once CI is green. The merge itself is pinned to the judged head (`gh pr merge --match-head-commit`), so a push
after the judgement is refused by GitHub, and it is no auto-merge: GitHub's required checks must already pass, or GitHub
refuses and the pull request is held. A merge call that fails or times out is checked against GitHub again: a pull
request GitHub merged at the judged head is merged.

Exit codes: 0 merged (with --dry-run: would merge; also a pull request already merged at the head asked for), 1 held,
2 a bad call (review_kit.Problem).
State: reads, then at most one merge, or on a hold at most one auto-merge switch-off. A run again judges again from
scratch. Only git objects stay between runs, in one cache per repository (cache_path, head_gate.Cache); when it cannot
be used the run fetches into a new repository and removes it.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True

import daytime  # noqa: E402
import head_check  # noqa: E402  (review_kit put fork-ci/actions/head-check and pr-queue on the path)
import head_gate  # noqa: E402
import pr_queue  # noqa: E402

HELD, MERGED = 1, 0
GH_TIMEOUT = 120   # seconds for one gh call: a hung gh holds the pull request instead of hanging the run
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# The code that judges: this command, the kit it is part of, and the gate code they import. It must be the base tip's.
CODE_DIRS = ('fork-kit/review/lib', 'fork-ci/actions/head-check', 'fork-ci/actions/pr-queue')

# The fork's CI result. GitHub's required check holds a red head too, but a login the ruleset lets bypass merges past
# it, so the conveyor reads the check itself (#1873). A green full run counts, one of only the changed parts too
# (#1858); a config that does not require the check asks for none. A full run is one that posted TESTED_MAIN (the main
# commit it tested, a notice of fork-tests.yml's fork_ci_result): a pull request's push runs only the cheap tier, whose
# green says nothing about the app jobs and posts none (#1858: fork:merge-ready starts the full run). How old that main
# commit may be is the conveyor's call (fork-merge-skip.cjs), not this command's.
CI_CHECK = 'fork-ci-result'
TESTED_MAIN = 'tested main'


def gh_run(*a, stdin=None):
    """head_gate.gh_run with a timeout: a gh that does not answer in GH_TIMEOUT seconds is a failed call (exit 124)."""
    try:
        return subprocess.run(['gh', *a], input=stdin, text=True, capture_output=True, timeout=GH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(['gh', *a], 124, '', f'gh {a[0] if a else ""} timed out after {GH_TIMEOUT} s')


def cache_path(repo):
    """The merge command's git cache for `repo` (head_gate.Cache)."""
    folder = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return os.path.join(folder, 'fork-review-merge', repo.replace('/', '--') + '.git')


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


def blob_sha(data):
    """git's SHA-1 object id of a blob with these bytes (`git hash-object`, no filters)."""
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def code_problem(checkout, tip, root=ROOT):
    """None when every .py file of CODE_DIRS in `root` (the checkout that runs this, tests aside) is the base tip's
    file, byte for byte; else why the pull request is held. A file the tip does not have counts as changed."""
    r = checkout.git('ls-tree', '-r', '-z', '--full-tree', tip, '--', *CODE_DIRS, errors='surrogateescape')
    if r.returncode != 0:
        return f'could not list the code at the base tip {tip[:12]}: {r.stderr.strip()[-300:]}'
    at_tip = {}
    for entry in filter(None, r.stdout.split('\0')):
        meta, _, path = entry.partition('\t')
        at_tip[path] = meta.split(' ')[-1]
    changed = []
    for d in CODE_DIRS:
        try:
            names = sorted(os.listdir(os.path.join(root, d)))
        except OSError as e:
            return f'could not read the running code in {d}: {e}'
        for name in names:
            if not name.endswith('.py') or name.endswith('.test.py'):
                continue
            with open(os.path.join(root, d, name), 'rb') as f:
                if at_tip.get(f'{d}/{name}') != blob_sha(f.read()):
                    changed.append(f'{d}/{name}')
    if changed:
        return (f'the code that runs this is not the base tip\'s ({", ".join(changed)} differ from {tip[:12]}): run '
                f'it from an up-to-date checkout of the base branch, never from a pull request\'s worktree')
    return None


def tip_settings(checkout, tip, settings):
    """(queue config path, hint): the kit settings as the base tip holds them (`settings`, else the kit's default
    file), never the caller's working tree. hint names a file at the tip that looks like kit settings under another
    name when there is no settings file, for the held line."""
    import review_kit   # lazily: review_kit imports this module for its merge command
    loaded, note = review_kit.load_settings(checkout.git_dir, settings, base=tip)
    others = review_kit.other_settings(checkout.git_dir, tip) if note else []
    hint = (f'; {others[0]} at the base tip looks like kit settings under another name: if it is this project\'s, '
            f'pass --settings {others[0]}') if others else ''
    return loaded['queue_config'], hint


def judge_at(repo, number, branch, tip, settings, required_text, work, remote, gh, out, sleep, decide, want=None,
             root=ROOT, cache=None, pilot=False):
    sha, why = pull_head(repo, number, branch, gh, want)
    if why:
        return False, why, None, None
    required, problems = head_check.required_names(required_text)
    if problems:
        return False, 'the required lenses name no lens: ' + '; '.join(problems), sha, None
    problem = pr_queue.git_problem() or pr_queue.remote_problem(remote)
    if problem:
        return False, problem, sha, None
    with head_gate.repository(work, number, tip, sha, remote, cache, out) as (checkout, problem):
        problem = problem or checkout.problem() or code_problem(checkout, tip, root)
        if problem:
            return False, problem, sha, None
        config_path, hint = tip_settings(checkout, tip, settings)
        if pilot:
            paths, reason = daytime.eligible(checkout.git, tip, sha, config_path)
            if not paths:
                return False, f'daytime pilot: {reason}', sha, None
        if not required and (problem := head_gate.empty_lenses_problem(checkout, config_path)):
            return False, problem + hint, sha, None
        _, good, why, rows = decide(repo, str(number), config_path, checkout, required, False, gh, sleep, out, [])
        head_check.report(good, why, rows, str(number), {}, out)
        if not good:
            return False, why + hint, sha, None
        cfg = head_check.base_config(checkout, config_path, [])
        if cfg is None:   # decide read it a moment ago: unknown never merges
            return False, f'the config {config_path} at the base tip cannot be read again', sha, None
        return True, why, sha, cfg


def newest_run(repo, sha, name, gh):
    """(newest check run named `name` on `sha`, None), (None, None) when there is none, or (None, why) when GitHub
    cannot be read. Only the newest counts: a re-run (a new run id) replaces an older red one."""
    data, why, _ = head_gate.api(
        gh, f'repos/{repo}/commits/{sha}/check-runs?check_name={name}&filter=all&per_page=100')
    runs = data.get('check_runs') if isinstance(data, dict) else None
    if not isinstance(runs, list) or data.get('total_count') != len(runs):   # over one page: the newest may be missing
        return None, f'could not read the {name} runs of {sha[:12]}: {why or "not one whole page of check runs"}'
    runs = sorted((r for r in runs if r.get('name') == name), key=lambda r: r['id'], reverse=True)
    return (runs[0] if runs else None), None


def ci_problem(repo, sha, cfg, gh):
    """None when the newest CI_CHECK run on `sha` is green, by GitHub Actions and a full run (it posted TESTED_MAIN), or
    when the config does not require that check, and the newest run of each of the config's `label_run_checks` (checks
    only the label's full run posts, such as fork-full-result) is green and by GitHub Actions too; else why the pull
    request is held. Only the newest counts: a newer red or unfinished run holds, whatever an older one said, a green
    re-run after a red one merges, and a newer cheap run holds after a full one (a push after the label starts a full
    run of the new head)."""
    relabel = ('take fork:merge-ready off and put it back (that starts a new full run; re-labelling cancels a full run '
               'that is going)')
    if CI_CHECK in cfg.required_checks:
        run, why = newest_run(repo, sha, CI_CHECK, gh)
        if why:
            return why
        if run is None:
            return f'{sha[:12]} has no {CI_CHECK} run yet: wait for its CI'
        state = run['conclusion'] if run['status'] == 'completed' else run['status']
        if state != 'success':
            return f'{CI_CHECK} on {sha[:12]} is {state}, not green: wait for it, or fix it'
        if (run.get('app') or {}).get('slug') != 'github-actions':
            return f'{CI_CHECK} on {sha[:12]} is not by GitHub Actions'
        notes, why, _ = head_gate.api(gh, f'repos/{repo}/check-runs/{run["id"]}/annotations?per_page=100')
        if not isinstance(notes, list):
            return f'could not read the notices of {CI_CHECK} on {sha[:12]}: {why or "not a list"}'
        if not any(isinstance(n, dict) and n.get('annotation_level') == 'notice' and n.get('title') == TESTED_MAIN
                   and pr_queue.SHA.fullmatch(str(n.get('message') or '').strip()) for n in notes):
            return (f'{CI_CHECK} on {sha[:12]} is green but no full run (no `{TESTED_MAIN}` notice): a push runs only '
                    f'the cheap tier, and fork:merge-ready starts the full run; wait for it. Only if no Fork tests run '
                    f'is queued or running on this head: {relabel}')
    # GitHub's ruleset holds a head without them too, but the conveyor would call a merge GitHub refuses on every pass.
    for name in cfg.label_run_checks:
        run, why = newest_run(repo, sha, name, gh)
        if why:
            return why
        if run is None:
            return (f'{sha[:12]} has no {name} run: only the full run fork:merge-ready starts posts it, as one of its '
                    f'last jobs. Wait while that run still has jobs going; if it has finished without one (or started '
                    f'before {name} existed): {relabel}')
        state = run['conclusion'] if run['status'] == 'completed' else run['status']
        if run['status'] != 'completed':
            return f'{name} on {sha[:12]} is {state}: wait for it'
        if state != 'success':
            return (f'{name} on {sha[:12]} is {state}, not green: fix it, re-run its failed jobs (Actions, "Re-run '
                    f'failed jobs"), or {relabel}')
        if (run.get('app') or {}).get('slug') != 'github-actions':
            return f'{name} on {sha[:12]} is not by GitHub Actions'
    return None


def daytime_ci_problem(repo, number, sha, tip, gh):
    """The pilot handoff requires the old full check and the new proof for this exact base."""
    runs = []
    for name in (CI_CHECK, 'fork-full-result', daytime.RESULT):
        run, why = newest_run(repo, sha, name, gh)
        if why:
            return why
        if (not run or run.get('head_sha') != sha or run.get('status') != 'completed'
                or run.get('conclusion') != 'success' or (run.get('app') or {}).get('slug') != 'github-actions'):
            return f'daytime pilot: waiting for green {name} on {sha[:12]}'
        url = re.fullmatch(rf'https://github\.com/{re.escape(repo)}/actions/runs/([0-9]+)/job/[0-9]+',
                           run.get('details_url') or '', re.IGNORECASE)
        if not url:
            return f'daytime pilot: no workflow run for {name}'
        runs.append((url[1], run['id']))
    if len({run_id for run_id, _ in runs}) != 1:
        return 'daytime pilot: the checks come from different workflow runs'
    run_id, check_id = runs[-1]
    workflow, why, _ = head_gate.api(gh, f'repos/{repo}/actions/runs/{run_id}')
    if (not isinstance(workflow, dict) or workflow.get('path') != '.github/workflows/fork-tests.yml'
            or workflow.get('event') != 'pull_request' or workflow.get('head_sha') != sha
            or workflow.get('conclusion') != 'success'):
        return f'daytime pilot: no successful Fork tests pull-request run ({why or "wrong run"})'
    pulls = workflow.get('pull_requests')
    if not isinstance(pulls, list) or not any(
        pull.get('number') == number and (pull.get('head') or {}).get('sha') == sha
        and (pull.get('base') or {}).get('sha') == tip for pull in pulls
    ):
        return 'daytime pilot: the workflow run did not test this pull request at the current base'
    notes, why, _ = head_gate.api(gh, f'repos/{repo}/check-runs/{check_id}/annotations?per_page=100')
    if not isinstance(notes, list) or not any(
        isinstance(note, dict) and note.get('annotation_level') == 'notice'
        and note.get('title') == daytime.NOTICE and note.get('message') == tip for note in notes
    ):
        return f'daytime pilot: missing affected-suite proof for {tip[:12]} ({why or "base or scope changed"})'
    return None


def unchanged(repo, number, branch, tip, sha, gh):
    """None when the pull request is still at the judged head and the base branch still at the judged tip, read again
    right before the merge call; else why not (judge again)."""
    _, why = pull_head(repo, number, branch, gh, sha)
    if why:
        return f'after the judgement: {why}'
    _, now, why = base_tip(repo, gh)
    if why:
        return f'after the judgement: {why}'
    if now != tip:
        return (f'{branch} moved from {tip[:12]} to {now[:12]} during the judgement, so its rules were not the ones '
                f'judged: run again')
    return None


def merge(repo, number, settings=None, required_text='', head=None, dry_run=False, work=None, remote=None,
          gh=gh_run, out=print, sleep=time.sleep, decide=head_check.decide, root=ROOT, cache=None, pilot=False):
    """MERGED or HELD, after printing why. `settings`: the kit settings file at the base tip (None: the kit's
    default). `cache`: the git cache kept between runs (cache_path), None for a new repository. See the module's
    doc."""
    if pilot and (not head or required_text):
        out('held: --daytime requires --head and uses the base review rules')
        return HELD

    def pull_now():
        pull, why, _ = head_gate.api(gh, f'repos/{repo}/pulls/{number}')
        return (pull, None) if isinstance(pull, dict) else (None, why or 'no pull request')

    def merged(pull, want):
        at = str((pull.get('head') or {}).get('sha') or '').lower()
        commit = pull.get('merge_commit_sha') or '?'
        if want and at != want:
            out(f'held: #{number}: it was merged at {at[:12]} (merge commit {str(commit)[:12]}), not at {want[:12]}')
            return HELD
        out(f'merged: #{number} at {at} (merge commit {commit})')
        return MERGED

    def disarm(pull, why):
        """The held line's tail: an armed auto-merge (or one GitHub would not say about) is turned off."""
        if pull is not None and (pull.get('state') != 'open' or not pull.get('auto_merge')):
            return ''
        r = gh('pr', 'merge', str(number), '--repo', repo, '--disable-auto')
        known = 'auto-merge was on' if pull is not None else f'could not read whether auto-merge is on ({why})'
        if r.returncode == 0:
            return f'; {known}: turned it off'
        return (f'; {known}, and turning it off failed ({head_gate.said(r)}): turn it off with gh pr merge {number} '
                f'--repo {repo} --disable-auto')

    def held(why, want=None):
        if pilot:
            out(f'held: #{number}: {head_check.escape(why)}')
            return HELD
        tail = ''
        try:
            pull, read_why = pull_now()
            if pull is not None and pull.get('merged'):
                return merged(pull, want or head)
            tail = disarm(pull, read_why)
        except Exception as e:   # the hold stands; say that auto-merge may still be on
            tail = f'; could not check auto-merge ({type(e).__name__}: {e}): turn it off if it is on'
        out(f'held: #{number}: {head_check.escape(why + tail)}')
        return HELD

    if not pr_queue.REPO_RE.fullmatch(repo or ''):
        out(f'held: #{number}: --repo {repo!r} is not owner/name')
        return HELD
    if head is not None and not pr_queue.SHA.fullmatch(head):
        out(f'held: #{number}: --head {head!r} is not a full lower-case commit sha')
        return HELD
    remote = remote or f'{head_gate.SERVER}/{repo}.git'
    own = work is None
    work = tempfile.mkdtemp(prefix='review-merge-') if own else work
    try:
        sha = None
        try:
            branch, tip, why = base_tip(repo, gh)
            if why:
                return held(why)
            if pilot:
                pull, why = pull_now()
                if not pull or (pull.get('head', {}).get('repo') or {}).get('full_name', '').lower() != repo.lower():
                    return held(why or 'the daytime pilot requires a branch in this repository')
            ok, why, sha, cfg = judge_at(repo, number, branch, tip, settings, required_text, work, remote, gh,
                                         out, sleep, decide, head, root, cache, pilot=pilot)
            # Ordinary dry runs judge review only. The pilot also probes CI for the handoff.
            red = ci_problem(repo, sha, cfg, gh) if ok and (pilot or not dry_run) else None
            if ok and pilot and not red:
                red = daytime_ci_problem(repo, number, sha, tip, gh)
            problem = red or (unchanged(repo, number, branch, tip, sha, gh) if ok else None)
            if problem:
                ok, why = False, problem
        except Exception as e:   # unknown never merges
            return held(f'the judgement failed: {type(e).__name__}: {e}', sha)
        if not ok:
            return held(why, sha)
        method = cfg.merge_method
        if dry_run:
            out(f'would merge: #{number} at {sha} ({method}): {head_check.escape(why)}')
            return MERGED
        try:
            r = gh('pr', 'merge', str(number), '--repo', repo, f'--{method}', '--match-head-commit', sha)
            failed = None if r.returncode == 0 else head_gate.said(r)
        except Exception as e:
            failed = f'{type(e).__name__}: {e}'
        if failed:
            return held(f'GitHub did not merge it at {sha[:12]}: {failed}', sha)   # held() reads it again: merged?
        out(f'merged: #{number} at {sha} ({method})')
        return MERGED
    finally:
        if own:
            shutil.rmtree(work, ignore_errors=True)
