#!/usr/bin/env python3
"""A push to main runs Fork tests' jobs only when main's caches miss something it would save (#1390 tier 2).

Pull requests restore the node_modules, pnpm store, Vitest module and Cargo caches from main, and only a run on main
saves them there (a pull request's saves are for its own branch). Main's full suite is the nightly audit's job
(fork-tests-full.yml, dispatched by fork-kit/nightly-audit), and its release-mode run saves none of the push-only
caches. So the push to main is the event that keeps them current: when the caches already hold every key this push
would save, its jobs skip; on a miss it runs every job (`changes` turns every gate on, as a release run does) on
GitHub-hosted runners, whose jobs save the missing entries.

The mark: fork_ci_result's `Full suite` step (in .github/workflows/fork-tests.yml, inline, as that job checks nothing
out) judges, after every check of the run passed, whether the run was a full suite: every gate on, every package,
every test job green, not itself a skip. The job's last step is then named `Tested tree <tree> full suite` (plus
` + macOS lint` when that job passed), so the jobs API carries it: no notice, no checks permission.

This script, in the `changes` job of a push to the default branch, skips only when all of these hold, read live on
every push (never from the event's payload):
- the base: the newest green push run of this workflow that ran every job (its fork-ci-result has a passed mark step;
  a skip run has none) among the newest MAX_BASE_READS green push runs. That run saved the caches.
- no cache input (CACHE_INPUT: the files the cache keys hash) changed between the base's commit and this push. Not
  `before`: the merge conveyor can cancel a push run, whose commit then saved nothing. This covers the node_modules
  key, whose toolchain versions and paths only its install step knows.
- main's cache list (the Actions cache API, ref refs/heads/<default branch>) holds an entry for every key prefix in
  CACHE_KEYS (one per line, from the workflow, built with the same expressions as the save steps' keys; `{rustc}` is
  the current stable rustc, from `rustup check`, as the Rust job installs stable). An entry GitHub evicted, or a new
  rustc release, is a miss although no file changed.
Then `warmed_by=<base run id>` and `warmed_by_url=<url>` go to $GITHUB_OUTPUT and every other job skips. Otherwise
`warm=true`, and `changes` turns every gate on.

"Re-run all jobs" of the push run never skips: re-running is how to save the caches again by hand. "Re-run failed
jobs" keeps the first attempt's `changes` job and its answer.

State: every push reads the run list, its commits and main's cache list again, so a push run that stopped half-way
(cancelled, red, a job that saved and one that did not) leaves no base and no entry, and the next push runs every job
again; empty state (no green push run yet, no cache) runs every job; old entries for another lockfile or rustc do
not count, as the prefixes name the current ones. Fail closed: anything unclear (no base, a changed cache input, a
missing entry, an unknown rustc, an API, git or rustup error) runs every job. It never fails its step: a skip it
cannot prove is just a full run. Each answer is one summary line.

Test: fork-tested-tree.test.py.
"""
import json, os, re, subprocess, sys, urllib.parse, urllib.request

WORKFLOW = '.github/workflows/fork-tests.yml'
RESULT_JOB = 'fork-ci-result'                       # fork_ci_result's name: the job whose last step carries the mark
STEP = re.compile(r'Tested tree ([0-9a-f]{40}) full suite( \+ macOS lint)?')
SHA = re.compile(r'[0-9a-f]{40}')
VERSION = re.compile(r'\b\d+\.\d+\.\d+\b')
MAX_BASE_READS = 4                                  # push runs' job lists read to find the newest full one
CACHE_PAGE = 100                                    # the cache list's largest page
API_TIMEOUT, CMD_TIMEOUT = 20, 30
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
    return subprocess.run(['git', *args], capture_output=True, text=True, timeout=CMD_TIMEOUT,
                          check=True).stdout.strip()


def stable_rustc(run=subprocess.run):
    """The newest stable rustc (what the Rust job's `toolchain: stable` installs), from `rustup check`'s stable line:
    `stable-<host> - Up to date : 1.2.3 (...)` or `... Update available : 1.2.3 (...) -> 1.2.4 (...)`. None: unknown."""
    try:
        out = run(['rustup', 'check'], capture_output=True, text=True, timeout=CMD_TIMEOUT).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = [VERSION.findall(line) for line in (out or '').splitlines() if line.startswith('stable-')]
    return found[0][-1] if len(found) == 1 and found[0] else None


def pushes(runs, repo, run_id):
    """Green push runs of this workflow (pushes to main: its only push branch), newest first, any age."""
    keep = [r for r in runs
            if isinstance(r, dict) and r.get('id') != run_id and r.get('event') == 'push'
            and r.get('status') == 'completed' and r.get('conclusion') == 'success' and r.get('path') == WORKFLOW
            and (r.get('head_repository') or {}).get('full_name') == repo
            and SHA.fullmatch(r.get('head_sha') or '') and isinstance(r.get('run_started_at'), str)]
    return sorted(keep, key=lambda r: r['run_started_at'], reverse=True)


def main_caches(api, ref):
    """Every cache key on `ref`, page by page until the list's own total (an empty page ends it too)."""
    keys, page = [], 1
    while True:
        got = api.get('actions/caches?' + urllib.parse.urlencode(
            {'ref': ref, 'per_page': CACHE_PAGE, 'page': page}))
        entries = got.get('actions_caches') if isinstance(got, dict) else None
        total = got.get('total_count') if isinstance(got, dict) else None
        if not isinstance(entries, list) or not isinstance(total, int):
            raise Unclear(f'the cache list of {ref} is unreadable')
        keys += [e['key'] for e in entries if isinstance(e, dict) and isinstance(e.get('key'), str)]
        if not entries or page * CACHE_PAGE >= total:
            return keys
        page += 1


class Unclear(Exception):
    """An answer the lookup cannot read: no skip, and the message says why."""


def find(env, api, rev_parse=git, rustc=stable_rustc):
    """(run, why): the push run whose saved caches already hold every key this push would save, or None and why not."""
    try:
        return lookup(env, api, rev_parse, rustc)
    except Unclear as e:
        return None, str(e)


def lookup(env, api, rev_parse, rustc):
    repo, sha, ref = env.get('GITHUB_REPOSITORY', ''), env.get('SHA', ''), env.get('GITHUB_REF', '')
    try:
        run_id = int(env.get('RUN_ID', ''))
    except ValueError:
        return None, 'this run has no id'
    if not SHA.fullmatch(sha):
        return None, f'the pushed commit is {sha!r}, not a full SHA'
    if not ref.startswith('refs/heads/'):
        return None, f'the ref is {ref!r}, not a branch'
    if env.get('RUN_ATTEMPT', '1') != '1':
        return None, 'this is a re-run of all jobs, and that saves the caches again'
    prefixes = [p.strip() for p in env.get('CACHE_KEYS', '').splitlines() if p.strip()]
    if not prefixes:
        return None, 'no cache key to look for'
    runs = api.get(f'actions/workflows/{os.path.basename(WORKFLOW)}/runs?'
                   + urllib.parse.urlencode({'status': 'success', 'per_page': 100, 'exclude_pull_requests': 'true'}))
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    if not isinstance(runs, list):
        return None, 'the run list is unreadable'

    def full(run):
        """Whether the run's green fork-ci-result has a passed `Tested tree` step: it ran every job."""
        jobs = api.get(f'actions/runs/{run["id"]}/jobs?' + urllib.parse.urlencode({'filter': 'latest', 'per_page': 100}))
        jobs = jobs.get('jobs') if isinstance(jobs, dict) else None
        if not isinstance(jobs, list):
            raise Unclear(f'the job list of run {run["id"]} is unreadable')
        result = [j for j in jobs if isinstance(j, dict) and j.get('name') == RESULT_JOB]
        if len(result) != 1 or result[0].get('conclusion') != 'success':
            return False
        marks = [s for s in result[0].get('steps') or [] if isinstance(s, dict) and STEP.fullmatch(s.get('name') or '')]
        return len(marks) == 1 and marks[0].get('conclusion') == 'success'

    # The cache inputs, against the newest push run that ran every job and passed: that run saved the caches.
    base = next((run for run in pushes(runs, repo, run_id)[:MAX_BASE_READS] if full(run)), None)
    if base is None:
        return None, ('no push run among the newest green ones ran every job, so whether main\'s caches hold this '
                      'push\'s cache inputs is unknown')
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
    if any('{rustc}' in p for p in prefixes):
        version = rustc()
        if not version:
            return None, 'the current stable rustc is unknown (rustup check), so whether the Cargo cache holds it is unknown'
        prefixes = [p.replace('{rustc}', version) for p in prefixes]
    keys = main_caches(api, ref)
    missing = [p for p in prefixes if not any(k.startswith(p) for k in keys)]
    if missing:
        return None, (f'main\'s caches have no entry for {", ".join(missing)} (evicted, or a new key no file '
                      'shows), and only a run on main that runs its jobs saves it')
    return base, (f'main\'s caches hold every key this push saves, and no cache input changed since '
                  f'{since[:12]}, the newest push that ran every job')


def find_main(env, api, **kw):
    try:
        run, why = find(env, api, **kw)
    except Exception as e:   # fail closed on anything: an unproven skip is a full run
        run, why = None, f'the lookup failed ({type(e).__name__}: {e})'
    sha = env.get('SHA', '')
    if run:
        url = run.get('html_url', '')
        output(warmed_by=run['id'], warmed_by_url=url)
        line = (f'Skipped the test jobs: {why} ([run {run["id"]}]({url}), commit `{run.get("head_sha", "")[:12]}`), '
                f'so `{sha[:12]}` saves nothing new. The nightly audit runs the full suite on main. "Re-run all '
                'jobs" of this run runs every job; "Re-run failed jobs" keeps this answer and skips again.')
        print(f'::notice title=main caches warm::{line}')
    else:
        output(warm='true')
        line = f'Runs every job, so the caches are saved: {why}.'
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
