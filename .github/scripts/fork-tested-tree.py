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

`verify`, the post-merge check (#862 S5), also in `changes` of a push to the default branch: which tests this push
still owes. L is the commit of the newest green push run (among the newest MAX_BASE_READS) whose fork_ci_result
passed its `Main verified` step, a step that runs only when every check of a push run that answered `verify` passed.
- `since`: main's caches are warm, L is on the push's first-parent line within MAX_RANGE_COMMITS (the history a
  push's test jobs fetch) and L..push changes at most MAX_RANGE_FILES files. The jobs run as a pull request's would
  for that change: its paths go to PATHS_FILE (`git diff -z` form, as ci-changes writes it, for the tooling choice),
  `since` (L) to the fork-only gates and vitest --changed.
- `nothing`: L's tree is this tree, or this push is one pull request's merge onto L whose green run of its head
  passed a `Tested main commit <L>` step (the jobs API, actions: read): that run tested exactly this change on this
  parent, with the same choice of tests.
- `all`: anything else (a cache miss (CACHE_MISS, the `warm` step), no such run, L off the line or too far back, too
  many files, an API or git error).
State: L is read live on every push and on "Re-run all jobs", so a run again gets the same range; a run that stops
half-way, goes red or is replaced while waiting leaves no mark, so the next push's range starts at the older L and
covers it; the first push after this landed finds no mark and runs every job once. Never fails its step.

Test: fork-tested-tree.test.py.
"""
import json, os, re, subprocess, sys, urllib.parse, urllib.request

WORKFLOW = '.github/workflows/fork-tests.yml'
RESULT_JOB = 'fork-ci-result'                       # fork_ci_result's name: the job whose last step carries the mark
STEP = re.compile(r'Tested tree ([0-9a-f]{40}) full suite( \+ macOS lint)?')
SHA = re.compile(r'[0-9a-f]{40}')
VERSION = re.compile(r'\b\d+\.\d+\.\d+\b')
MAX_BASE_READS = 4                                  # push runs' job lists read to find the newest full one
VERIFIED_STEP = 'Main verified'                     # fork_ci_result's step that passes in a verified push run
CACHE_SOURCE_PREFIX = 'Cache source '               # fork_ci_result's step carrying the direct cache-source run id
CACHE_SOURCE_STEP = re.compile(r'Cache source ([1-9][0-9]{0,18})')
RUN_ID_RE = re.compile(r'[1-9][0-9]{0,18}')
TESTED_ON = 'Tested main commit '                   # fork_ci_result's step named after the main commit a run tested
MAX_RANGE_COMMITS, MAX_RANGE_FILES = 100, 500       # a longer post-merge range runs every job (the test jobs' history)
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


class _Meter:
    """Counts real GitHub API calls made through `api.get`."""

    def __init__(self, api):
        self.api, self.calls = api, 0

    def get(self, path):
        self.calls += 1
        return self.api.get(path)


def is_full(job):
    """Whether a green fork-ci-result job has a single passed `Tested tree` full-suite step."""
    marks = [s for s in (job or {}).get('steps') or [] if isinstance(s, dict) and STEP.fullmatch(s.get('name') or '')]
    return len(marks) == 1 and marks[0].get('conclusion') == 'success'


def cache_source_hint(job):
    """(run_id_str, status) from a green fork-ci-result job's `Cache source <id>` step.
    Returns (None, status) when absent, skipped `none`, non-passing, malformed, or ambiguous."""
    steps = [s for s in (job or {}).get('steps') or []
             if isinstance(s, dict) and str(s.get('name') or '').startswith(CACHE_SOURCE_PREFIX)]
    if not steps:
        return None, 'none'
    if len(steps) != 1:
        return None, 'ambiguous'
    step = steps[0]
    if step.get('conclusion') != 'success':
        return None, 'none' if step.get('name') == f'{CACHE_SOURCE_PREFIX}none' else 'bad_marker'
    m = CACHE_SOURCE_STEP.fullmatch(step.get('name') or '')
    return (m[1], 'present') if m else (None, 'malformed')


def _changed_inputs(rev_parse, sha, candidate):
    try:
        rev_parse('cat-file', '-e', f'{candidate}^{{commit}}')
    except subprocess.CalledProcessError:   # not in the shallow checkout; trees only, as the detector fetches `before`
        rev_parse('fetch', '--quiet', '--no-tags', '--depth=1', '--filter=blob:none', 'origin', candidate)
    return [p for p in rev_parse('diff', '--name-only', '--no-renames', candidate, sha).splitlines()
            if CACHE_INPUT.search(p)]


def _current_lookup(previous, sha, full_run, changed_inputs, check_caches):
    """(run, why, code): today's newest-four lookup."""
    base = next((run for run in previous[:MAX_BASE_READS] if full_run(run)), None)
    if base is None:
        return None, ('no push run among the newest green ones ran every job, so whether main\'s caches hold this '
                      'push\'s cache inputs is unknown'), 'no_full_in_top4'
    since = base['head_sha']
    inputs = changed_inputs(since)
    if inputs:
        return None, (f'this push changes a cache input ({", ".join(inputs[:3])}{", …" if len(inputs) > 3 else ""}) '
                      f'since {since[:12]}, the newest push that ran every job (run {base["id"]}), and only a run '
                      'that runs its jobs saves the caches for it'), 'changed_input'
    ok, code, why, _ = check_caches()
    if not ok:
        return None, why, code
    return base, (f'main\'s caches hold every key this push saves, and no cache input changed since '
                  f'{since[:12]}, the newest push that ran every job'), 'warm'


def _validate_find_env(env):
    """(repo, sha, ref, run_id, prefixes) or (None, why, code) when inputs fail early."""
    repo, sha, ref = env.get('GITHUB_REPOSITORY', ''), env.get('SHA', ''), env.get('GITHUB_REF', '')
    try:
        run_id = int(env.get('RUN_ID', ''))
    except ValueError:
        return None, 'this run has no id', 'bad_input'
    if not SHA.fullmatch(sha):
        return None, f'the pushed commit is {sha!r}, not a full SHA', 'bad_input'
    if not ref.startswith('refs/heads/'):
        return None, f'the ref is {ref!r}, not a branch', 'bad_input'
    if env.get('RUN_ATTEMPT', '1') != '1':
        return None, 'this is a re-run of all jobs, and that saves the caches again', 'rerun'
    prefixes = [p.strip() for p in env.get('CACHE_KEYS', '').splitlines() if p.strip()]
    if not prefixes:
        return None, 'no cache key to look for', 'bad_input'
    return (repo, sha, ref, run_id, prefixes), '', ''


def _check_live_caches(api, ref, raw_prefixes, rustc):
    prefixes = list(raw_prefixes)
    if any('{rustc}' in p for p in prefixes):
        version = rustc()
        if not version:
            return False, 'rustc_unknown', (
                'the current stable rustc is unknown (rustup check), so whether the Cargo cache holds it is unknown'
            ), 'unchecked'
        prefixes = [p.replace('{rustc}', version) for p in prefixes]
    keys = main_caches(api, ref)
    missing = [p for p in prefixes if not any(k.startswith(p) for k in keys)]
    if missing:
        return False, 'cache_miss', (
            f'main\'s caches have no entry for {", ".join(missing)} (evicted, or a new key no file '
            'shows), and only a run on main that runs its jobs saves it'
        ), 'missing'
    return True, 'warm', '', 'present'


def find(env, api, rev_parse=git, rustc=stable_rustc):
    """(run, why): the push run whose saved caches already hold every key this push would save, or None and why not."""
    try:
        return lookup(env, api, rev_parse, rustc)
    except Unclear as e:
        return None, str(e)


def lookup(env, api, rev_parse, rustc):
    parsed, why, _ = _validate_find_env(env)
    if parsed is None:
        return None, why
    repo, sha, ref, run_id, prefixes = parsed
    runs = api.get(f'actions/workflows/{os.path.basename(WORKFLOW)}/runs?'
                   + urllib.parse.urlencode({'status': 'success', 'per_page': 100, 'exclude_pull_requests': 'true'}))
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    if not isinstance(runs, list):
        return None, 'the run list is unreadable'
    previous = pushes(runs, repo, run_id)
    run, why, _ = _current_lookup(
        previous, sha,
        lambda r: is_full(result_job(api, r)),
        lambda c: _changed_inputs(rev_parse, sha, c),
        lambda: _check_live_caches(api, ref, prefixes, rustc),
    )
    return run, why


def evaluate(env, api, rev_parse=git, rustc=stable_rustc):
    """Run today's lookup and, in log-only mode, the direct-source-ID shadow lookup beside it.
    Returns (cur_run, cur_why, shadow). Shadow errors are caught and logged without changing today's answer."""
    def early(why, code):
        return None, why, {
            'current': 'refresh', 'current_run': None, 'current_why': code,
            'shadow': 'refresh', 'shadow_run': None, 'shadow_why': code,
            'differ': False, 'hint': None, 'hint_status': 'not_needed',
            'caches': 'unchecked', 'cur_jobs_api': 0, 'shadow_jobs_api': 0, 'extra_api': 0,
        }

    parsed, why, code = _validate_find_env(env)
    if parsed is None:
        return early(why, code)
    repo, sha, ref, run_id, prefixes = parsed
    meter = _Meter(api)
    try:
        runs = meter.get(f'actions/workflows/{os.path.basename(WORKFLOW)}/runs?'
                         + urllib.parse.urlencode({'status': 'success', 'per_page': 100, 'exclude_pull_requests': 'true'}))
    except Exception as e:
        return early(f'the lookup failed ({type(e).__name__}: {e})', 'error')
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    if not isinstance(runs, list):
        return early('the run list is unreadable', 'error')

    previous = pushes(runs, repo, run_id)
    checked, diffs, cache_box = {}, {}, {}

    def cached_call(store, key, fn):
        if key not in store:
            try:
                store[key] = (True, fn())
            except Exception as e:
                store[key] = (False, e)
        ok, val = store[key]
        if not ok:
            raise val
        return val

    def inspect(run, touched):
        rid = run['id']
        touched.add(rid)
        return cached_call(checked, rid, lambda: result_job(meter, run))

    def changed_inputs(candidate):
        return cached_call(diffs, candidate, lambda: _changed_inputs(rev_parse, sha, candidate))

    def check_caches():
        return cached_call(cache_box, 'live', lambda: _check_live_caches(meter, ref, prefixes, rustc))

    cur_touched = set()
    try:
        cur_run, cur_why, cur_code = _current_lookup(
            previous, sha, lambda r: is_full(inspect(r, cur_touched)), changed_inputs, check_caches)
    except Unclear as e:
        cur_run, cur_why, cur_code = None, str(e), 'error'
    except Exception as e:
        cur_run, cur_why, cur_code = None, f'the lookup failed ({type(e).__name__}: {e})', 'error'

    calls_before_shadow = meter.calls
    shadow_touched = set()
    shadow_run, shadow_code, hint_id, hint_status, cache_status = None, 'error', None, 'not_needed', 'unchecked'
    try:
        s_base, via_hint = None, False
        if previous:
            newest_job = inspect(previous[0], shadow_touched)
            if is_full(newest_job):
                s_base = previous[0]
            else:
                hint_id, hint_status = cache_source_hint(newest_job)
                if hint_id is not None:
                    hinted = [r for r in previous[1:] if str(r['id']) == hint_id]
                    if len(hinted) != 1:
                        hint_status = 'ineligible'
                    elif not is_full(inspect(hinted[0], shadow_touched)):
                        hint_status = 'not_full'
                    elif changed_inputs(hinted[0]['head_sha']):
                        hint_status = 'changed_input'
                    else:
                        hint_status = 'valid'
                        s_base, via_hint = hinted[0], True
            if s_base is None:
                s_base = next((run for run in previous[:MAX_BASE_READS] if is_full(inspect(run, shadow_touched))), None)

        if s_base is None:
            shadow_code = 'no_full_in_top4'
        elif not via_hint and changed_inputs(s_base['head_sha']):
            shadow_code = 'changed_input'
        else:
            ok, code, _, cache_status = check_caches()
            if not ok:
                shadow_code = code
            else:
                shadow_run = s_base
                shadow_code = 'warm_hint' if via_hint else 'warm_top4'
    except Exception:
        shadow_run, shadow_code = None, 'error'
        if hint_status == 'present':
            hint_status = 'error'

    cur_decision = 'warm' if cur_run else 'refresh'
    shadow_decision = 'warm' if shadow_run else 'refresh'
    shadow = {
        'current': cur_decision,
        'current_run': cur_run['id'] if cur_run else None,
        'current_why': cur_code,
        'shadow': shadow_decision,
        'shadow_run': shadow_run['id'] if shadow_run else None,
        'shadow_why': shadow_code,
        'differ': cur_decision != shadow_decision,
        'hint': hint_id,
        'hint_status': hint_status,
        'caches': cache_status,
        'cur_jobs_api': len(cur_touched),
        'shadow_jobs_api': len(shadow_touched),
        'extra_api': meter.calls - calls_before_shadow,
    }
    return cur_run, cur_why, shadow


def format_shadow(shadow):
    """One structured line comparing today's cache lookup with the direct-source-ID shadow lookup."""
    return (f'Cache source shadow: current={shadow["current"]} current_run={shadow["current_run"] or "none"} '
            f'current_why={shadow["current_why"]} shadow={shadow["shadow"]} '
            f'shadow_run={shadow["shadow_run"] or "none"} shadow_why={shadow["shadow_why"]} '
            f'differ={"yes" if shadow["differ"] else "no"} hint={shadow["hint"] or "none"} '
            f'hint_status={shadow["hint_status"]} caches={shadow["caches"]} '
            f'api_jobs={shadow["cur_jobs_api"]}->{shadow["shadow_jobs_api"]} extra_api={shadow["extra_api"]}')


def find_main(env, api, **kw):
    run, why, shadow = evaluate(env, api, **kw)
    sha = env.get('SHA', '')
    if run:
        url = run.get('html_url', '')
        output(warmed_by=run['id'], warmed_by_url=url)
        line = (f'Skipped the test jobs: {why} ([run {run["id"]}]({url}), commit `{run.get("head_sha", "")[:12]}`), '
                f'so `{sha[:12]}` saves nothing new. The nightly audit runs the full suite on main. "Re-run all '
                'jobs" of this run runs every job; "Re-run failed jobs" keeps this answer and skips again.')
        print(f'::notice title=main caches warm::{line}')
    else:
        out = {'warm': 'true'}
        if shadow['shadow_run'] is not None:
            out['shadow_warmed_by'] = shadow['shadow_run']
        output(**out)
        line = f'Runs every job, so the caches are saved: {why}.'
        print(line)
    summary(line)
    shadow_line = format_shadow(shadow)
    print(shadow_line)
    summary(shadow_line)
    return 0


def result_job(api, run):
    """The run's fork-ci-result job when it passed, else None."""
    jobs = api.get(f'actions/runs/{run["id"]}/jobs?' + urllib.parse.urlencode({'filter': 'latest', 'per_page': 100}))
    jobs = jobs.get('jobs') if isinstance(jobs, dict) else None
    if not isinstance(jobs, list):
        raise Unclear(f'the job list of run {run["id"]} is unreadable')
    result = [j for j in jobs if isinstance(j, dict) and j.get('name') == RESULT_JOB]
    return result[0] if len(result) == 1 and result[0].get('conclusion') == 'success' else None


def is_verified(api, run):
    job = result_job(api, run)
    steps = [s for s in (job or {}).get('steps') or [] if isinstance(s, dict) and s.get('name') == VERIFIED_STEP]
    return len(steps) == 1 and steps[0].get('conclusion') == 'success'


def pr_tested(api, env, sha, parent):
    """(True, why) when `sha` is one pull request's merge commit and a green pull request run of its head has a passed
    `Tested main commit <parent>` step: that run tested this very change on this parent, with the same selection."""
    pulls = api.get(f'commits/{sha}/pulls')
    merged = [p for p in pulls if isinstance(p, dict) and p.get('merge_commit_sha') == sha and p.get('merged_at')] \
        if isinstance(pulls, list) else []
    if len(merged) != 1:
        return False, f'{len(merged)} merged pull requests have {sha[:12]} as their merge commit'
    number, head = merged[0].get('number'), (merged[0].get('head') or {}).get('sha') or ''
    if not SHA.fullmatch(head):
        return False, f'pull request #{number} has no head commit'
    runs = api.get(f'actions/workflows/{os.path.basename(WORKFLOW)}/runs?' + urllib.parse.urlencode(
        {'event': 'pull_request', 'head_sha': head, 'status': 'success', 'per_page': 100}))
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    green = sorted([r for r in runs or [] if isinstance(r, dict) and r.get('event') == 'pull_request'
                    and r.get('head_sha') == head and r.get('conclusion') == 'success' and r.get('path') == WORKFLOW
                    and (r.get('head_repository') or {}).get('full_name') == env.get('GITHUB_REPOSITORY')
                    and isinstance(r.get('run_started_at'), str)],
                   key=lambda r: r['run_started_at'], reverse=True)
    for run in green[:MAX_BASE_READS]:
        steps = (result_job(api, run) or {}).get('steps') or []
        tested = [s['name'][len(TESTED_ON):] for s in steps if isinstance(s, dict) and s.get('conclusion') == 'success'
                  and str(s.get('name', '')).startswith(TESTED_ON)]
        if tested == [parent]:
            return True, f'pull request #{number}\'s green run {run["id"]} tested this change on {parent[:12]}'
    return False, f'no green run of pull request #{number}\'s head {head[:12]} tested it on {parent[:12]}'


def verify(env, api, rev_parse=git):
    """The post-merge check of this push: {'mode', 'since', 'paths', 'why'}. `since`: run the tests of the change
    since L (`since`); `nothing`: L's tree, or the merged pull request's green run, already tested exactly this;
    `all`: L is unclear, or main's caches miss an entry (CACHE_MISS: that run must run and save everything)."""
    def answer(mode, why, since='', paths=()):
        return {'mode': mode, 'since': since, 'paths': list(paths), 'why': why}

    repo, sha, ref = env.get('GITHUB_REPOSITORY', ''), env.get('SHA', ''), env.get('GITHUB_REF', '')
    try:
        run_id = int(env.get('RUN_ID', ''))
    except ValueError:
        return answer('all', 'this run has no id')
    if not SHA.fullmatch(sha):
        return answer('all', f'the pushed commit is {sha!r}, not a full SHA')
    if not ref.startswith('refs/heads/'):
        return answer('all', f'the ref is {ref!r}, not a branch')
    if env.get('CACHE_MISS') == 'true':
        return answer('all', 'main\'s caches miss an entry, so this run runs every job and saves them')
    runs = api.get(f'actions/workflows/{os.path.basename(WORKFLOW)}/runs?'
                   + urllib.parse.urlencode({'status': 'success', 'per_page': 100, 'exclude_pull_requests': 'true'}))
    runs = runs.get('workflow_runs') if isinstance(runs, dict) else None
    if not isinstance(runs, list):
        return answer('all', 'the run list is unreadable')
    base = next((r for r in pushes(runs, repo, run_id)[:MAX_BASE_READS] if is_verified(api, r)), None)
    if base is None:
        return answer('all', f'no verified push run among the newest {MAX_BASE_READS} green ones, so what main last '
                             'passed is unknown')
    since = base['head_sha']
    if since == sha:
        return answer('nothing', f'run {base["id"]} verified this commit', since)
    if rev_parse('rev-parse', '--is-shallow-repository') == 'true':
        rev_parse('fetch', '--quiet', '--no-tags', '--filter=blob:none', f'--depth={MAX_RANGE_COMMITS + 1}', 'origin', sha)
    line = rev_parse('rev-list', '--first-parent', f'--max-count={MAX_RANGE_COMMITS + 1}', sha).split()
    if since not in line:
        return answer('all', f'{since[:12]}, verified by run {base["id"]}, is not on main\'s first-parent line within '
                             f'{MAX_RANGE_COMMITS} commits of this push (a rewrite, or a long range)')
    after = line.index(since)
    paths = [p for p in rev_parse('diff', '--name-only', '--no-renames', '-z', since, sha).split('\0') if p]
    if not paths:
        return answer('nothing', f'the tree is the one {since[:12]} (run {base["id"]}) verified', since)
    if len(paths) > MAX_RANGE_FILES:
        return answer('all', f'{len(paths)} files changed since {since[:12]} (run {base["id"]}), more than '
                             f'{MAX_RANGE_FILES}')
    if after == 1:
        done, why = pr_tested(api, env, sha, since)
        if done:
            return answer('nothing', f'{why}, the commit run {base["id"]} verified', since)
    return answer('since', f'{len(paths)} files changed in {after} commits since {since[:12]}, verified by run '
                           f'{base["id"]}', since, sorted(paths))


def verify_main(env, api, **kw):
    try:
        got = verify(env, api, **kw)
    except Exception as e:   # fail closed on anything: every job runs
        got = {'mode': 'all', 'since': '', 'paths': [], 'why': f'the lookup failed ({type(e).__name__}: {e})'}
    if got['mode'] == 'since':
        with open(env.get('PATHS_FILE') or os.devnull, 'w', encoding='utf-8') as f:
            f.write(''.join(p + '\0' for p in got['paths']))
        output(mode='since', since=got['since'])
        line = f'Post-merge check: the tests of the change since `{got["since"][:12]}` run ({got["why"]}).'
    elif got['mode'] == 'nothing':
        output(mode='nothing', since=got['since'])
        line = f'Post-merge check: nothing new to test ({got["why"]}).'
    else:
        output(mode='all')
        line = f'Post-merge check: every job runs ({got["why"]}).'
    print(line)
    summary(line)
    shadow_by = env.get('SHADOW_WARMED_BY', '')
    if env.get('CACHE_MISS') == 'true' and RUN_ID_RE.fullmatch(shadow_by):
        meter = _Meter(api)
        try:
            sgot = verify({**env, 'CACHE_MISS': ''}, meter, **kw)
            smode, swhy = sgot['mode'], sgot['why']
        except Exception as e:
            smode, swhy = 'error', f'{type(e).__name__}: {e}'
        sline = (f'Cache source shadow verify: current_mode={got["mode"]} shadow_mode={smode} '
                 f'shadow_run={shadow_by} extra_api={meter.calls} why={swhy}')
        print(sline)
        summary(sline)
    return 0


def main():
    env = os.environ
    if sys.argv[1:] in (['find'], ['verify']):
        api = GitHub(env.get('GH_TOKEN', ''), env.get('GITHUB_REPOSITORY', ''),
                     env.get('GITHUB_API_URL') or 'https://api.github.com')
        return (find_main if sys.argv[1] == 'find' else verify_main)(env, api)
    print(f'::error::usage: {sys.argv[0]} find|verify')
    return 1


if __name__ == '__main__':
    sys.exit(main())
