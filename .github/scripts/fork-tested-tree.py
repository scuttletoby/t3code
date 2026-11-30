#!/usr/bin/env python3
"""A push to main whose git tree a green full-suite Fork tests run already tested skips its test jobs (#1390 tier 2).

The mark: fork_ci_result's `Full suite` step (in .github/workflows/fork-tests.yml, inline, as that job checks nothing
out) judges, after every check of the run passed, whether the run was a full suite: every gate on, every package,
every test job green, not itself a skip. The job's last step is then named `Tested tree <tree> full suite` (plus
` + macOS lint` when that job passed), so the jobs API carries it: no notice, no checks permission.

This script, in the `changes` job of a push to the default branch: the newest green run of this workflow whose
fork-ci-result has a passed `Tested tree <this tree> full suite` step and that ran the same workflow files. Writes
`tested_by=<run id>` and `tested_by_url=<url>` to $GITHUB_OUTPUT when one is found; the test jobs then skip (the
secret scan of the push still runs). A tree, not a commit: a merge train's commit and the squash merges that land it
differ, but the last one carries the same files.

A push that changes a cache input never skips: only a run on main whose jobs run saves the node_modules, Vitest, task
and Cargo caches (a push, or Fork tests daily once a day), so a skip there would leave no entry for the new key and
every pull request would start cold. The inputs are the files those keys hash (CACHE_INPUT), compared with the commit
of the newest push run that ran every job and passed (its fork-ci-result has a passed mark step; a skip run has none),
not with `before`: the merge conveyor cancels the push runs of a train's earlier members, so `before` is often a
commit whose run saved nothing. No such run among the newest green ones (MAX_BASE_READS job lists): every job runs.
What is outside the repository (the runner image's rustc or OS release) is not seen: Fork tests daily saves those.

"Re-run all jobs" of the push run never skips: re-running is how to test a skipped tree again by hand. "Re-run failed
jobs" keeps the first attempt's `changes` job and its answer, so the test jobs skip again.

Fail closed: anything unclear (no such run among the newest green ones, not a full suite, not green, other workflow
files, a macOS lint this push needs and that run did not have, a changed cache input or no full push run to compare
the cache inputs with, an API or git error) writes nothing, and the push runs
every job. It never fails its step: a skip it cannot prove is just a full run. Each answer is one summary line.

Test: fork-tested-tree.test.py.
"""
import calendar, json, os, re, subprocess, sys, time, urllib.parse, urllib.request

WORKFLOW = '.github/workflows/fork-tests.yml'
RESULT_JOB = 'fork-ci-result'                       # fork_ci_result's name: the job whose last step carries the mark
STEP = re.compile(r'Tested tree ([0-9a-f]{40}) full suite( \+ macOS lint)?')
SHA = re.compile(r'[0-9a-f]{40}')
# A run counts only when it started recently (drift between the daily full runs) and is one of the newest green ones.
MAX_AGE_SECONDS = 24 * 3600
MAX_JOB_READS = 6                                   # job lists read per push: the shared 1,000/h token budget
MAX_BASE_READS = 4                                  # push runs' job lists read to find the newest full one (same budget)
API_TIMEOUT, GIT_TIMEOUT = 20, 30
EVENTS = ('workflow_dispatch', 'push', 'pull_request')   # this order: merge trains and release-mode runs first
# What the cache keys of fork-tests.yml and fork-setup-ci-deps hash (node-modules-key.cjs: the lockfile, every
# package.json, pnpm-workspace.yaml (Vite+ version), .npmrc, pnpmfiles, patch files, the action and its key script;
# Cargo.lock), plus the file holding the key strings. Broad on purpose: a needless full run costs minutes, a missed
# input a cold cache for every pull request. Test: every hashed file matches (fork-tested-tree.test.py).
CACHE_INPUT = re.compile(r'(^|/)(package\.json|pnpm-lock\.yaml|pnpm-workspace\.yaml|\.npmrc|\.pnpmfile\.[cm]?js'
                         r'|Cargo\.lock)$|^patches/|\.(patch|diff)$'
                         r'|^\.github/actions/|^\.github/workflows/fork-tests\.yml$')


def summary(line):
    with open(os.environ.get('GITHUB_STEP_SUMMARY') or os.devnull, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def output(**values):
    with open(os.environ.get('GITHUB_OUTPUT') or os.devnull, 'a', encoding='utf-8') as f:
        for k, v in values.items():
            f.write(f'{k}={v}\n')


class GitHub:
    def __init__(self, token, repo, api):
        self.token, self.repo, self.api = token, repo, api.rstrip('/')

    def get(self, path):
        req = urllib.request.Request(f'{self.api}/repos/{self.repo}/{path}', headers={
            'Accept': 'application/vnd.github+json', 'User-Agent': 'fork-tested-tree',
            'Authorization': f'Bearer {self.token}'})
        with urllib.request.urlopen(req, timeout=API_TIMEOUT) as r:
            return json.loads(r.read())


def git(*args):
    return subprocess.run(['git', *args], capture_output=True, text=True, timeout=GIT_TIMEOUT,
                          check=True).stdout.strip()


def when(stamp):
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))


def candidates(runs, repo, run_id, now):
    keep = [r for r in runs
            if isinstance(r, dict) and r.get('id') != run_id
            and r.get('status') == 'completed' and r.get('conclusion') == 'success'
            and r.get('path') == WORKFLOW and r.get('event') in EVENTS
            and (r.get('head_repository') or {}).get('full_name') == repo
            and isinstance(r.get('run_started_at'), str) and now - when(r['run_started_at']) <= MAX_AGE_SECONDS]
    keep.sort(key=lambda r: r['run_started_at'], reverse=True)
    keep.sort(key=lambda r: EVENTS.index(r['event']))
    return keep[:MAX_JOB_READS]


def pushes(runs, repo, run_id):
    """Green push runs of this workflow (pushes to main: its only push branch), newest first, any age."""
    keep = [r for r in runs
            if isinstance(r, dict) and r.get('id') != run_id and r.get('event') == 'push'
            and r.get('status') == 'completed' and r.get('conclusion') == 'success' and r.get('path') == WORKFLOW
            and (r.get('head_repository') or {}).get('full_name') == repo
            and SHA.fullmatch(r.get('head_sha') or '') and isinstance(r.get('run_started_at'), str)]
    return sorted(keep, key=lambda r: r['run_started_at'], reverse=True)


def workflows_tree(api, sha):
    """The tree id of .github/workflows at `sha`: the workflow files a run of that commit ran."""
    entries = api.get(f'contents/.github?ref={sha}')
    found = [e.get('sha') for e in entries if isinstance(e, dict) and e.get('name') == 'workflows'
             and e.get('type') == 'dir'] if isinstance(entries, list) else []
    return found[0] if len(found) == 1 and SHA.fullmatch(found[0] or '') else None


class Unclear(Exception):
    """An answer the lookup cannot read: no skip, and the message says why."""


def find(env, api, rev_parse=git, now=time.time):
    """(run, why): the run that already tested this push's tree in full and green, or None and why not."""
    try:
        return lookup(env, api, rev_parse, now)
    except Unclear as e:
        return None, str(e)


def lookup(env, api, rev_parse, now):
    repo, sha = env.get('GITHUB_REPOSITORY', ''), env.get('SHA', '')
    try:
        run_id = int(env.get('RUN_ID', ''))
    except ValueError:
        return None, 'this run has no id'
    if not SHA.fullmatch(sha):
        return None, f'the pushed commit is {sha!r}, not a full SHA'
    if env.get('RUN_ATTEMPT', '1') != '1':
        return None, 'this is a re-run of all jobs, and that tests again'
    tree = rev_parse('rev-parse', '--verify', f'{sha}^{{tree}}')
    own = rev_parse('rev-parse', '--verify', f'{sha}:.github/workflows')
    if not SHA.fullmatch(tree) or not SHA.fullmatch(own):
        return None, f'the tree of {sha} is unknown'
    macos_needed = env.get('MACOS') != 'false'
    runs = api.get(f'actions/workflows/{os.path.basename(WORKFLOW)}/runs?'
                   + urllib.parse.urlencode({'status': 'success', 'per_page': 100, 'exclude_pull_requests': 'true'}))
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    if not isinstance(runs, list):
        return None, 'the run list is unreadable'
    read = {}

    def mark_of(run):
        """(match, None) for the passed `Tested tree` step of the run's green fork-ci-result, else (None, why not)."""
        if run['id'] not in read:
            jobs = api.get(f'actions/runs/{run["id"]}/jobs?' + urllib.parse.urlencode({'filter': 'latest', 'per_page': 100}))
            jobs = jobs.get('jobs') if isinstance(jobs, dict) else None
            if not isinstance(jobs, list):
                raise Unclear(f'the job list of run {run["id"]} is unreadable')
            read[run['id']] = jobs
        result = [j for j in read[run['id']] if isinstance(j, dict) and j.get('name') == RESULT_JOB]
        if len(result) != 1 or result[0].get('conclusion') != 'success':
            return None, f'no green {RESULT_JOB}'
        marks = [(m, s) for s in result[0].get('steps') or [] if isinstance(s, dict)
                 for m in [STEP.fullmatch(s.get('name') or '')] if m]
        if len(marks) != 1 or marks[0][1].get('conclusion') != 'success':
            return None, 'no full-suite tree mark'
        return marks[0][0], None

    # The cache inputs, against the newest push run that ran every job and passed: that run saved the caches.
    base = None
    for run in pushes(runs, repo, run_id)[:MAX_BASE_READS]:
        if mark_of(run)[0]:
            base = run
            break
    if base is None:
        return None, ('no push run among the newest green ones ran every job, so whether the caches hold this push\'s '
                      'cache inputs is unknown')
    since = base['head_sha']
    try:
        rev_parse('cat-file', '-e', f'{since}^{{commit}}')
    except subprocess.CalledProcessError:   # not in the shallow checkout; trees only, as the detector fetches `before`
        rev_parse('fetch', '--quiet', '--no-tags', '--depth=1', '--filter=blob:none', 'origin', since)
    inputs = [p for p in rev_parse('diff', '--name-only', '--no-renames', since, sha).splitlines()
              if CACHE_INPUT.search(p)]
    if inputs:
        return None, (f'this push changes a cache input ({", ".join(inputs[:3])}{", …" if len(inputs) > 3 else ""}) '
                      f'since {since[:12]}, the newest push that ran every job (run {base["id"]}), and only a run '
                      'that runs its jobs saves the caches for it')
    seen = []
    for run in candidates(runs, repo, run_id, now()):
        m, why_not = mark_of(run)
        if not m:
            seen.append(f'{run["id"]}: {why_not}')
            continue
        if m[1] != tree:
            seen.append(f'{run["id"]}: another tree')
            continue
        if macos_needed and not m[2]:
            seen.append(f'{run["id"]}: same tree, but this push needs the macOS lint and that run had none')
            continue
        # A dispatch ran the workflow files of its own commit (the branch it was sent on), which must be this push's.
        # A pull_request run ran those of its merge commit, and a branch can edit them to name a `Tested tree` step for
        # any tree: its head must carry this push's workflow files too (an honest PR that did not change them does).
        head = run.get('head_sha', '')
        if not SHA.fullmatch(head) or workflows_tree(api, head) != own:
            seen.append(f'{run["id"]}: same tree, but it ran other workflow files (from {head[:12]})')
            continue
        return run, (f'tree {tree} was tested in full and green (no cache input changed since {since[:12]}, the '
                     f'newest push that ran every job, run {base["id"]})')
    return None, f'no green full-suite run of tree {tree} among the newest runs' + (f' ({"; ".join(seen)})' if seen else '')


def find_main(env, api, **kw):
    try:
        run, why = find(env, api, **kw)
    except Exception as e:   # fail closed on anything: an unproven skip is a full run
        run, why = None, f'the lookup failed ({type(e).__name__}: {e})'
    sha = env.get('SHA', '')
    if run:
        url = run.get('html_url', '')
        output(tested_by=run['id'], tested_by_url=url)
        line = (f'Skipped the test jobs: {why} by [run {run["id"]}]({url}) ({run["event"]}, attempt '
                f'{run.get("run_attempt", 1)}, commit `{run.get("head_sha", "")[:12]}`), so `{sha[:12]}` is not '
                'tested again. Fork tests daily runs the full suite on main once a day. "Re-run all jobs" of this '
                'run tests it again; "Re-run failed jobs" keeps this answer and skips again.')
        print(f'::notice title=tree already tested::{line}')
    else:
        line = f'Runs every job: {why}.'
        print(line)
    summary(line)
    return 0


def main():
    env = os.environ
    if sys.argv[1:] == ['find']:
        api = GitHub(env.get('GH_TOKEN', ''), env.get('GITHUB_REPOSITORY', ''),
                     env.get('GITHUB_API_URL') or 'https://api.github.com')
        return find_main(env, api)
    print(f'::error::usage: {sys.argv[0]} find')
    return 1


if __name__ == '__main__':
    sys.exit(main())
