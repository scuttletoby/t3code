#!/usr/bin/env python3
"""Tests of fork-fleet.py, fork-fleet-launch.sh and fork-fleet-hook.sh, and of their wiring in fork-tests.yml,
fork-fleet.yml and fork-release.yml. Run: python3 <this>. Linux only (the gate and launcher tests run real processes)."""
# How CI runs it (.github/scripts/fork-ci-tests.cjs, which records what it ran; fork-ci-result checks that):
# with the other script tests, where LauncherAsRoot's tests skip (each named below: a new one there needs its line),
# and that class again as root, where none may.
# fork-ci: may skip LauncherAsRoot.test_one_slots_user_cannot_read_or_change_the_others
# fork-ci: may skip LauncherAsRoot.test_nothing_a_job_leaves_reaches_the_next_job_of_its_user
# fork-ci: may skip LauncherAsRoot.test_root_deletes_nothing_in_dev_shm
# fork-ci: may skip LauncherAsRoot.test_check_nets_probe_names_drives_and_sockets
# fork-ci: may skip LauncherAsRoot.test_check_net_proves_a_runners_network
# fork-ci: may skip LauncherAsRoot.test_refresh_net_takes_only_roots_lookup_stamp
# fork-ci: may skip LauncherAsRoot.test_the_walls_proof_refuses_a_host_with_a_pools_users
# fork-ci: may skip LauncherAsRoot.test_the_walls_hold_in_a_real_systemd_unit
# fork-ci: may skip LauncherAsRoot.test_the_real_job_unit_writes_its_copy_and_nothing_else
# fork-ci: run as root with FORK_FLEET_ROOT_TESTS=1 only LauncherAsRoot
import ast, copy, datetime, grp, http.client, importlib.util, io, json, os, pwd, re, shutil, signal, socket, stat
import posixpath, shlex, subprocess, sys, tempfile, textwrap, time
import unittest, unittest.mock, urllib.error, urllib.parse
from contextlib import redirect_stderr, redirect_stdout, suppress
from functools import partial

sys.dont_write_bytecode = True   # importing fork-fleet.py must not leave __pycache__ in the tree

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
LAUNCH = os.path.join(HERE, 'fork-fleet-launch.sh')
with open(LAUNCH) as _f:
    OOM_RAISE = re.search(r"^OOM_RAISE='([^']*)'$", _f.read(), re.M).group(1)   # how a job unit starts its job


def job_paths():
    """THE allow list of system paths a fleet job sees (fork-fleet-job-paths.txt, as the launcher reads it)."""
    with open(os.path.join(HERE, 'fork-fleet-job-paths.txt')) as f:
        return [x.strip() for x in f if x.strip() and not x.lstrip().startswith('#')]
_spec = importlib.util.spec_from_file_location('fork_fleet', os.path.join(HERE, 'fork-fleet.py'))
ff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ff)

CFG = ff.load()
REPO = CFG['repository']
OWNER = CFG['trusted']['actors'][0]
WORKFLOW = CFG['trusted']['workflows'][0]
POOLS = {p['name']: p for p in CFG['pools']}
FIRST, SECOND = CFG['pools'][0]['name'], CFG['pools'][1]['name']   # route fills pools in this order
WAITING = next(p for p in CFG['pools'] if p['waits'])['name']
KEYS = [k for k, _ in ff.job_keys(CFG)]
MEMORY = {k: j['memory_mb'] for k, j in ff.job_keys(CFG)}
HELD = [k for k, j in ff.job_keys(CFG) if ff.holds(POOLS[WAITING], j)]   # the jobs route may send the waiting pool
# CFG with its first pool's job_memory_mb taken out: a pool without one holds every job.
UNCAPPED = {**CFG, 'pools': [{k: v for k, v in CFG['pools'][0].items() if k != 'job_memory_mb'}, *CFG['pools'][1:]]}
HOSTED = CFG['hosted']
NONCE = '0123456789abcdef'
NEWEST_RUNNER = '2.330.0'
T0 = 1_800_000_000
SHA = '0123456789abcdef0123456789abcdef01234567'      # a pushed commit
SYNCED = 'feedface' * 5                                # a commit the upstream sync tagged
UNKNOWN = 'decafbad' * 5                               # a commit whose tag cannot be read (git fails)
SYNC_TAG = CFG['upstream_sync']['tag_prefix']
GIT_ENV = {'PATH': '/usr/bin:/bin', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1', 'LC_ALL': 'C',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}


def data_roots():
    """The folders that hold data, as the launcher's no_data has them (one source): it refuses a bound path there."""
    with open(LAUNCH) as f:
        body = f.read().split('\nno_data() {\n', 1)[1].split('\n}\n', 1)[0]
    roots = re.findall(r'(/[a-z]+)/\*', body.split(')', 1)[0])
    assert '/home' in roots, body
    return roots


def lane_job():
    """The lane job's text, as the launcher writes it into a lane unit's root (LANE_JOB, its heredoc)."""
    with open(LAUNCH, encoding='utf-8') as f:
        text = f.read()
    return re.search(r"^read -r -d '' LANE_JOB <<'EOF' \|\| true\n(.*?)\nEOF\n", text, re.M | re.S).group(1)


def launcher_tmp():
    """A temp folder for the launcher's tests, which bind it (WORK_ROOT, HOOK, RESOLV_CONF): never under a folder that
    holds data, which the launcher refuses, even when TMPDIR is one (a local run with TMPDIR under /home)."""
    base = os.path.realpath(tempfile.gettempdir())
    if any(base == r or base.startswith(r + '/') for r in data_roots()):
        base = next(d for d in ('/tmp', '/var/tmp') if os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK))
    return tempfile.mkdtemp(dir=base)


def remove_tree(path):
    """Remove PATH (and everything in it) without recursion or PATH_MAX limits, never following links.
    Missing PATH is a no-op; any real delete failure raises (never hidden by ignore_errors)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(path)
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    below, fd = [], os.open(path, flags)
    try:
        while True:
            sub = None
            with os.scandir(fd) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        sub = e.name
                        break
                    os.unlink(e.name, dir_fd=fd)
            if sub is not None:                   # down into it; back up once it is empty
                child = os.open(sub, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                below.append(sub)
            elif below:
                up = os.open('..', flags, dir_fd=fd)
                os.close(fd)
                fd = up
                os.rmdir(below.pop(), dir_fd=fd)
            else:
                break
    finally:
        os.close(fd)
    os.rmdir(path)


def fake_ls_remote(argv, **kw):
    """`git ls-remote --exit-code <repo> <ref>` of this repository: SYNCED's tag exists, UNKNOWN's read fails."""
    code = 0 if argv[-1].endswith(SYNCED) else 128 if argv[-1].endswith(UNKNOWN) else 2
    return subprocess.CompletedProcess(argv, code, '', '')


REAL_MADE_BY_THE_SYNC = ff.made_by_the_sync


def made_by_the_sync_offline(cfg, sha, run=fake_ls_remote):
    return REAL_MADE_BY_THE_SYNC(cfg, sha, run=run)


ff.made_by_the_sync = made_by_the_sync_offline   # every test but UpstreamSync and GateProcess: no network


def sync_remote(top):
    """(SYNC_REMOTE of a local bare copy of this repository, a commit the sync tagged there) for the real git."""
    def git(*a):
        return subprocess.run(['git', *a], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()
    remote = os.path.join(top, 'remote', '{}.git')
    work = os.path.join(top, 'work')
    git('init', '-q', '--bare', remote.format(REPO))
    git('init', '-q', work)
    git('-C', work, 'commit', '-q', '--allow-empty', '-m', 'upstream')
    sha = git('-C', work, 'rev-parse', 'HEAD')
    git('-C', work, 'push', '-q', remote.format(REPO), f'HEAD:refs/tags/{SYNC_TAG}{sha}')
    return 'file://' + remote, sha


def env(**over):
    e = {'GITHUB_REPOSITORY': REPO, 'GITHUB_WORKFLOW_REF': f'{REPO}/{WORKFLOW}@refs/heads/main',
         'GITHUB_ACTOR': OWNER, 'GITHUB_TRIGGERING_ACTOR': OWNER, 'GITHUB_EVENT_NAME': 'push',
         'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': SHA, 'GITHUB_RUN_ID': '5', 'GITHUB_RUN_ATTEMPT': '1'}
    e.update(over)
    return {k: v for k, v in e.items() if v is not None}


PUSH = {'repository': {'full_name': REPO}}
PR_ENV = dict(GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/7/merge')


def pr(head=REPO, base=REPO, user=OWNER):
    return {'pull_request': {'head': {'repo': {'full_name': head}}, 'base': {'repo': {'full_name': base}},
                             'user': {'login': user}}}


def labels(pool, key, nonce=NONCE):
    """What `route` puts out for a fleet job."""
    return [POOLS[pool]['label'], f'{POOLS[pool]["label"]}-{key}-{nonce}']


def job_labels(pool, key, nonce=NONCE, attempt=1):
    """The labels a fleet job of that run attempt asks for: runs-on adds the attempt to route's run label."""
    pool_label, run_label = labels(pool, key, nonce)
    return [pool_label, f'{run_label}-a{attempt}']


def quiet(fn, *a, **k):
    out = io.StringIO()
    with redirect_stdout(out):
        got = fn(*a, **k)
    return got, out.getvalue()


def iso(t):
    return ff.time.strftime('%Y-%m-%dT%H:%M:%SZ', ff.time.gmtime(t))


def http_error(code):
    return urllib.error.HTTPError('https://api.github.test/x', code, 'no', None, None)


def a_run(rid=5, *, actor=OWNER, triggering=None, event='push', branch='main', attempt=1, status='queued',
          conclusion=None, prs=(), head_repo=REPO, repo=REPO, path=WORKFLOW, sha=SHA):
    """A workflow run as GitHub's API records it."""
    return {'id': rid, 'run_attempt': attempt, 'status': status, 'conclusion': conclusion, 'event': event,
            'head_branch': branch, 'head_sha': sha, 'path': path, 'repository': {'full_name': repo},
            'head_repository': {'full_name': head_repo}, 'actor': {'login': actor},
            'triggering_actor': {'login': triggering or actor}, 'pull_requests': [{'number': n} for n in prs]}


def a_job(jid, job_labels, *, status='queued', runner=None, conclusion=None, created=T0, completed=None, steps=(),
          name=None):
    return {'id': jid, 'name': name or f'job {jid}', 'labels': list(job_labels), 'status': status,
            'runner_name': runner, 'conclusion': conclusion, 'created_at': iso(created),
            'completed_at': iso(completed) if completed else None, 'steps': list(steps)}


class FakeGitHub:
    """This repository as GitHub's API shows it: runs and their jobs, runners, pull requests, branches, variables.
    Records every call; `trouble` is [(regex of 'METHOD path', exception)]."""

    def __init__(self):
        self.runs, self.jobs, self.pulls, self.branches, self.variables = {}, {}, {}, {}, {}
        self.runners, self.calls, self.trouble = [], [], []
        self.on_cancel = None
        self.annotations = {}
        self.newest = NEWEST_RUNNER
        self.ids = iter(range(900, 10_000))
        self.latest = None

    def add(self, run, *jobs):
        self.runs[run['id']] = run
        self.jobs[run['id']] = list(jobs)
        return run

    def own_pr(self, number=7, head=REPO, base=REPO, user=OWNER):
        self.pulls[number] = {'number': number, 'head': {'repo': {'full_name': head}},
                              'base': {'repo': {'full_name': base}}, 'user': {'login': user}}

    def pages(self, path, key, most=10):
        return self.call(path)[key]

    def writes(self):
        return [(m, p) for m, p, _ in self.calls if m != 'GET']

    def call(self, path, method='GET', data=None):
        self.calls.append((method, path, data))
        route = f'{method} {path}'
        for match, error in self.trouble:
            if re.fullmatch(match, route):
                raise error
        if m := re.fullmatch(r'GET actions/runs\?status=(\w+)', route):
            return {'workflow_runs': [r for r in self.runs.values() if r['status'] == m[1]]}
        if re.fullmatch(r'GET actions/workflows/[\w.-]+/runs\?created=%3E%3D[\dT:Z-]+', route):
            return {'workflow_runs': sorted(self.runs.values(), key=lambda r: -r['id'])}
        if m := re.fullmatch(r'GET actions/workflows/([\w.-]+)/runs\?event=push&branch=(\w+)&per_page=1', route):
            mine = [r for r in self.runs.values() if r['event'] == 'push' and r['head_branch'] == m[2]
                    and os.path.basename(r['path']) == m[1]]
            return {'workflow_runs': sorted(mine, key=lambda r: -r['id'])[:1]}
        if route == 'GET releases/latest':
            return copy.deepcopy(self.latest)
        if m := re.fullmatch(r'GET actions/workflows/([\w.-]+)/runs\?event=workflow_dispatch', route):
            return {'workflow_runs': sorted((r for r in self.runs.values() if r['event'] == 'workflow_dispatch'
                                             and os.path.basename(r['path']) == m[1]), key=lambda r: -r['id'])}
        if re.fullmatch(r'POST actions/workflows/[\w.-]+/dispatches', route):
            return {}
        if m := re.fullmatch(r'GET check-runs/(\d+)/annotations', route):
            return copy.deepcopy(self.annotations.get(int(m[1]), []))
        if m := re.fullmatch(r'GET actions/runs/(\d+)/(?:jobs\?filter=latest|attempts/\d+/jobs)', route):
            return {'jobs': copy.deepcopy(self.jobs[int(m[1])])}
        if m := re.fullmatch(r'GET actions/runs/(\d+)', route):
            return copy.deepcopy(self.runs[int(m[1])])
        if re.fullmatch(r'POST actions/jobs/\d+/rerun', route):
            return {}
        if m := re.fullmatch(r'POST actions/runs/(\d+)/(cancel|rerun|rerun-failed-jobs)', route):
            if m[2] == 'cancel' and self.on_cancel:
                self.on_cancel(int(m[1]))
            return {}
        if m := re.fullmatch(r'GET branches/(.+)', route):
            name = urllib.parse.unquote(m[1])
            if name not in self.branches:
                raise http_error(404)
            return {'name': name, 'commit': {'sha': self.branches[name]}}
        if m := re.fullmatch(r'GET pulls/(\d+)', route):
            return copy.deepcopy(self.pulls[int(m[1])])
        if route == 'GET /repos/actions/runner/releases/latest':
            return {'tag_name': f'v{self.newest}'}
        if route == 'GET actions/runners':
            return {'runners': copy.deepcopy(self.runners)}
        if route == 'POST actions/runners/generate-jitconfig':
            if any(r['name'] == data['name'] for r in self.runners):
                raise http_error(409)
            rid = next(self.ids)
            self.runners.append({'id': rid, 'name': data['name'], 'status': 'offline', 'busy': False,
                                 'labels': [{'name': x} for x in ['self-hosted', 'Linux', 'X64'] + data['labels']]})
            return {'runner': {'id': rid, 'name': data['name']}, 'encoded_jit_config': f'SklUc2VjcmV0{rid}=='}
        if m := re.fullmatch(r'DELETE actions/runners/(\d+)', route):
            if not any(r['id'] == int(m[1]) for r in self.runners):
                raise http_error(404)
            self.runners = [r for r in self.runners if r['id'] != int(m[1])]
            return {}
        if m := re.fullmatch(r'PATCH actions/variables/(\w+)', route):
            if m[1] not in self.variables:
                raise http_error(404)
            self.variables[m[1]] = data['value']
            return {}
        if route == 'POST actions/variables':
            if data['name'] in self.variables:
                raise http_error(409)
            self.variables[data['name']] = data['value']
            return {}
        raise AssertionError(f'unexpected call {route}')


class Config(unittest.TestCase):
    def test_the_repository_config_is_valid(self):
        self.assertEqual(ff.check_config(CFG), [])

    def test_broken_configs_are_refused(self):
        cases = {
            'a generic label': (lambda c: c['pools'][0].__setitem__('label', 'self-hosted'), 'label'),
            'two pools, one label': (lambda c: c['pools'][1].__setitem__('label', c['pools'][0]['label']), 'label'),
            'a beacon GitHub owns': (lambda c: c['pools'][0].__setitem__('beacon', 'GITHUB_X'), 'beacon'),
            'no launch command': (lambda c: c['pools'][0].__setitem__('launch', []), 'launch'),
            'no waiting pool': (lambda c: [p.__setitem__('waits', False) for p in c['pools']], 'waits'),
            'two waiting pools': (lambda c: [p.__setitem__('waits', True) for p in c['pools']], 'waits'),
            'no slots': (lambda c: c['pools'][0].__setitem__('slots', 0), 'slots'),
            'a job id with a dash': (lambda c: c['jobs'][0].__setitem__('job', 'a-b'), 'id'),
            'a dispatcher pace of 0': (lambda c: c['dispatch'].__setitem__('every_seconds', 0), 'every_seconds'),
            'no stuck bound': (lambda c: c.pop('stuck_seconds'), 'stuck_seconds'),
            'an upstream sync with no tag prefix': (lambda c: c['upstream_sync'].pop('tag_prefix'), 'upstream_sync'),
            'a landing rule without its list': (lambda c: c['upstream_sync'].pop('approvals'), 'upstream_sync.approvals'),
            'a sync tag prefix without its /': (lambda c: c['upstream_sync'].__setitem__('tag_prefix', 'synced'),
                                                'tag_prefix'),
        }
        for name, (change, word) in cases.items():
            with self.subTest(name):
                bad = copy.deepcopy(CFG)
                change(bad)
                problems = ff.check_config(bad)
                self.assertTrue(any(word in p for p in problems), problems)

    def test_shards_expand_to_keys(self):
        self.assertIn('test_server-1', KEYS)
        self.assertNotIn('test_server-2', KEYS)
        self.assertNotIn('test_server', KEYS)
        self.assertIn('lint', KEYS)

    def test_the_setting(self):
        self.assertEqual(ff.mode_of(None), 'auto')
        self.assertEqual(ff.mode_of(''), 'auto')
        self.assertEqual(ff.mode_of(' Fleet '), 'fleet')
        with self.assertRaises(ValueError):
            ff.mode_of('fleeet')   # a typo must not quietly mean auto


class Rule(unittest.TestCase):
    def test_push_to_main_by_the_owner(self):
        self.assertIsNone(ff.refused(CFG, env(), PUSH))

    def test_own_pull_request(self):
        self.assertIsNone(ff.refused(CFG, env(**PR_ENV), pr()))

    def test_refused(self):
        cases = {
            'pull request from a fork': (env(**PR_ENV), pr(head='someone/t3code')),
            'pull request into another repo': (env(**PR_ENV), pr(base='pingdotgg/t3code')),
            'pull request opened by someone else': (env(**PR_ENV), pr(user='dependabot[bot]')),
            'actor': (env(GITHUB_ACTOR='someone'), PUSH),
            'triggering actor (a re-run by someone else)': (env(GITHUB_TRIGGERING_ACTOR='someone'), PUSH),
            'push to another branch': (env(GITHUB_REF='refs/heads/fork/x'), PUSH),
            'push to a tag': (env(GITHUB_REF='refs/tags/v1'), PUSH),
            'another repository': (env(GITHUB_REPOSITORY='someone/t3code'), PUSH),
            'a push payload of another repository': (env(), {'repository': {'full_name': 'someone/t3code'}}),
            'another workflow': (env(GITHUB_WORKFLOW_REF=f'{REPO}/.github/workflows/ci.yml@refs/heads/main'), PUSH),
            'a workflow whose path only starts the same': (
                env(GITHUB_WORKFLOW_REF=f'{REPO}/{WORKFLOW}x@refs/heads/main'), PUSH),
            'workflow_dispatch (release runs)': (env(GITHUB_EVENT_NAME='workflow_dispatch'), {}),
            'schedule': (env(GITHUB_EVENT_NAME='schedule'), {}),
            'pull_request_target': (env(GITHUB_EVENT_NAME='pull_request_target'), pr()),
            'no payload': (env(), None),
            'no variables': ({}, PUSH),
            'a push the upstream sync made (its tag exists)': (env(GITHUB_SHA=SYNCED), PUSH),
            'a push whose sync tag cannot be read': (env(GITHUB_SHA=UNKNOWN), PUSH),
            'a push with no commit sha': (env(GITHUB_SHA=None), PUSH),
            'a push with a short sha': (env(GITHUB_SHA=SHA[:12]), PUSH),
        }
        for name, (e, event) in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(ff.refused(CFG, e, event))


class RunRefused(unittest.TestCase):
    """The rule on GitHub's own record of a run: what the dispatcher and the sweep decide by."""

    def check(self, run, gh=None):
        gh = gh or FakeGitHub()
        return ff.run_refused(CFG, gh, run), gh

    def test_a_push_to_main_by_the_owner(self):
        self.assertIsNone(self.check(a_run())[0])

    def test_the_owners_own_pull_request_is_read_from_the_api(self):
        gh = FakeGitHub()
        gh.own_pr()
        why, gh = self.check(a_run(event='pull_request', branch='fork/x', prs=[7]), gh)
        self.assertIsNone(why)
        self.assertIn(('GET', 'pulls/7', None), gh.calls)

    def test_refused(self):
        def stranger_pr(gh):
            gh.own_pr(user='someone')

        def other_head(gh):
            gh.own_pr(head='someone/t3code')
        cases = {
            'a pull request run listing no pull request (one from a fork)':
                (a_run(event='pull_request', branch='x', head_repo='someone/t3code'), None),
            'a pull request whose head is not the run\'s': (a_run(event='pull_request', branch='x', prs=[7]), other_head),
            'a pull request someone else opened': (a_run(event='pull_request', branch='x', prs=[7]), stranger_pr),
            'a re-run by github-actions (the sweep\'s own)': (a_run(attempt=2, triggering='github-actions[bot]'), None),
            'a re-run by someone else': (a_run(attempt=2, triggering='someone'), None),
            'a stranger\'s push': (a_run(actor='someone'), None),
            'a push to another branch': (a_run(branch='fork/x'), None),
            'another workflow': (a_run(path='.github/workflows/ci.yml'), None),
            'another repository': (a_run(repo='someone/t3code'), None),
            'a workflow_dispatch run': (a_run(event='workflow_dispatch'), None),
            'a workflow_run run': (a_run(event='workflow_run'), None),
            'the push run of a commit the upstream sync made': (a_run(sha=SYNCED), None),
            'a push run whose sync tag cannot be read': (a_run(sha=UNKNOWN), None),
        }
        for name, (run, setup) in cases.items():
            with self.subTest(name):
                gh = FakeGitHub()
                if setup:
                    setup(gh)
                self.assertIsNotNone(self.check(run, gh)[0])


class Gate(unittest.TestCase):
    """The hook's decision (the kill itself: GateProcess)."""

    def gate(self, e, event=PUSH):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'event.json')
            if event is not None:
                with open(path, 'w') as f:
                    f.write(event if isinstance(event, str) else json.dumps(event))
            stops = []
            got, log = quiet(ff.gate, CFG, dict(e, GITHUB_EVENT_PATH=path), stop=lambda why: stops.append(why) or 1)
        return got, stops

    MADE = dict(FORK_FLEET_RUN='5', FORK_FLEET_ATTEMPT='1')

    def test_the_job_its_runner_was_made_for(self):
        self.assertEqual(self.gate(env(**self.MADE)), (0, []))
        self.assertEqual(self.gate(env(**PR_ENV, **self.MADE), pr()), (0, []))

    def test_refused_and_stopped(self):
        cases = {
            'a runner the dispatcher did not start': env(),
            'another run': env(GITHUB_RUN_ID='6', **self.MADE),
            'a re-run on a runner made for attempt 1': env(GITHUB_RUN_ATTEMPT='2', **self.MADE),
            'a stranger\'s run': env(GITHUB_ACTOR='someone', **self.MADE),
            'a push the upstream sync made': env(GITHUB_SHA=SYNCED, **self.MADE),
        }
        for name, e in cases.items():
            with self.subTest(name):
                got, stops = self.gate(e)
                self.assertEqual((got, len(stops)), (1, 1))
        for name, event in {'a fork\'s pull request': pr(head='someone/t3code'), 'no event file': None,
                            'a broken event file': '{'}.items():
            with self.subTest(name):
                got, stops = self.gate(env(**PR_ENV, **self.MADE), event)
                self.assertEqual((got, len(stops)), (1, 1))

    def test_made_for(self):
        self.assertIsNone(ff.made_for(env(**self.MADE)))
        self.assertIn('not started by the dispatcher', ff.made_for(env()))
        self.assertIn('attempt 1, not run 5 attempt 2', ff.made_for(env(GITHUB_RUN_ATTEMPT='2', **self.MADE)))

    def test_stop_job_escapes_what_the_runner_would_read_in_its_error_line(self):
        """Issue #1660 item 3: the runner reads %0A in a ::error:: message as a line break (and %25 as %), so a reason
        that holds a % (git's stderr in made_by_the_sync's) says it as it is, on one line."""
        _, log = quiet(ff.stop_job, "cannot be told (git ls-remote exit 128: fatal: 'a%0Ab%25c')",
                       kill=lambda pid, sig: None, find=lambda: 1, pause=lambda s: None)
        line, = [x for x in log.splitlines() if x.startswith('::error::')]
        self.assertIn("fatal: 'a%250Ab%2525c') (.github/fork-fleet.md)", line)
        self.assertEqual(ff.command_text('100%\r\nx'), '100%25%0D%0Ax')

    def test_stop_job_kills_the_worker(self):
        kills = []
        got, log = quiet(ff.stop_job, 'why', kill=lambda pid, sig: kills.append((pid, sig)), find=lambda: 4321,
                         pause=lambda s: None)
        self.assertEqual((got, kills), (1, [(4321, signal.SIGKILL)]))
        self.assertIn('::error::', log)
        kills.clear()
        got, log = quiet(ff.stop_job, 'why', kill=lambda pid, sig: kills.append(pid), find=lambda: None,
                         pause=lambda s: None)
        self.assertEqual((got, kills), (1, []))
        self.assertIn('cannot be stopped', log)


class WorkerAbove(unittest.TestCase):
    def proc(self, d, table):
        for pid, (comm, ppid) in table.items():
            os.makedirs(os.path.join(d, str(pid)))
            with open(os.path.join(d, str(pid), 'stat'), 'w') as f:
                f.write(f'{pid} ({comm}) S {ppid} {pid} {pid} 0 -1 4194560 0 0\n')

    def test_the_nearest_worker_among_the_ancestors(self):
        with tempfile.TemporaryDirectory() as d:
            self.proc(d, {40: ('python3', 30), 30: ('a) S 7 (b', 20), 20: ('Runner.Worker', 15),
                          15: ('Runner.Worker', 10), 10: ('Runner.Listener', 1)})
            self.assertEqual(ff.worker_above(40, proc=d), 20)

    def test_none_without_a_worker(self):
        with tempfile.TemporaryDirectory() as d:
            self.proc(d, {40: ('python3', 30), 30: ('bash', 1), 50: ('loop', 50), 60: ('x', 61)})
            self.assertIsNone(ff.worker_above(40, proc=d))
            self.assertIsNone(ff.worker_above(50, proc=d))   # a loop ends
            self.assertIsNone(ff.worker_above(60, proc=d))   # a gone parent ends


@unittest.skipUnless(os.path.isfile('/usr/bin/python3') and os.path.isdir('/proc/self'), 'Linux with /usr/bin/python3')
class GateProcess(unittest.TestCase):
    """The installed hook as a runner runs it: a process named Runner.Worker runs the job-started hook, then, whatever
    the hook returned, the job's `if: always()` step. A refused job must end with the hook: no marker."""

    WORKER = ('import subprocess, sys\n'
              'hook, marker = sys.argv[1], sys.argv[2]\n'
              'subprocess.run(["/bin/bash", hook])   # the job-started hook\n'
              'with open(marker, "w") as f:   # an `if: always()` step\n'
              '    f.write("ran")\n')

    def install(self, d, config=None, mutate=None, remote=None):
        """remote: SYNC_REMOTE of the copy (a local bare repository, sync_remote), so its sync check reads no network."""
        opt = os.path.join(d, 'opt')
        os.mkdir(opt)
        shutil.copy(os.path.join(HERE, 'fork-fleet.py'), opt)
        shutil.copy(os.path.join(HERE, 'fork-fleet-hook.sh'), os.path.join(opt, 'hook.sh'))
        with open(os.path.join(opt, 'fork-fleet.json'), 'w') as f:
            f.write(json.dumps(CFG) if config is None else config)
        changes = ([mutate] if mutate else []) + ([(f'SYNC_REMOTE = {ff.SYNC_REMOTE!r}', f'SYNC_REMOTE = {remote!r}')]
                                                  if remote else [])
        path = os.path.join(opt, 'fork-fleet.py')
        for old, new in changes:
            with open(path) as f:
                text = f.read()
            self.assertEqual(text.count(old), 1)
            with open(path, 'w') as f:
                f.write(text.replace(old, new))
        return os.path.join(opt, 'hook.sh')

    def start(self, d, hook, e, event):
        worker = os.path.join(d, 'Runner.Worker')
        os.symlink(os.path.realpath(sys.executable), worker)
        script, marker, event_path = (os.path.join(d, n) for n in ('worker.py', 'marker', 'event.json'))
        with open(script, 'w') as f:
            f.write(self.WORKER)
        with open(event_path, 'w') as f:
            json.dump(event, f)
        e = dict(e, PATH='/usr/bin:/bin', GITHUB_EVENT_PATH=event_path)
        return subprocess.Popen([worker, '-I', script, hook, marker], env=e, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True), marker

    def test_the_hook_ends_a_refused_job_before_its_always_steps(self):
        made = dict(FORK_FLEET_RUN='5', FORK_FLEET_ATTEMPT='1')
        with tempfile.TemporaryDirectory() as top:
            remote, synced = sync_remote(top)
            self.check_hook(made, remote, synced)

    def check_hook(self, made, remote, synced):
        cases = {   # name: (environment, event, config, mutation, the always() step runs)
            'allowed': (env(**made), PUSH, None, None, True),
            'a push the upstream sync made (real git, its tag in the repository)':
                (env(GITHUB_SHA=synced, **made), PUSH, None, None, False),
            'a push whose sync tag cannot be read (git fails)':
                (env(**made), PUSH, None, ("'ls-remote', '--exit-code'", "'no-such-command', '--exit-code'"), False),
            'a fork\'s pull request': (env(**PR_ENV, **made), pr(head='someone/t3code'), None, None, False),
            'a re-run on an old runner': (env(GITHUB_RUN_ATTEMPT='2', **made), PUSH, None, None, False),
            'a runner the dispatcher did not start': (env(), PUSH, None, None, False),
            'a gate that crashes (broken config)': (env(**made), PUSH, '[]', None, False),
            # The test's own check: without the kill, the always() step does run.
            'a mutant gate that only exits 1': (env(**PR_ENV, **made), pr(head='someone/t3code'), None,
                                               ('kill(pid, signal.SIGKILL)', 'pid'), True),
        }
        with tempfile.TemporaryDirectory() as top:
            started = {}
            for i, (name, (e, event, config, mutate, runs)) in enumerate(cases.items()):
                d = os.path.join(top, str(i))
                os.mkdir(d)
                started[name] = self.start(d, self.install(d, config, mutate, remote), e, event), runs
            for name, ((proc, marker), runs) in started.items():
                with self.subTest(name):
                    out = proc.communicate(timeout=60)[0]
                    self.assertEqual(os.path.exists(marker), runs, out)
                    if runs:
                        self.assertEqual(proc.returncode, 0, out)
                    else:
                        self.assertEqual(proc.returncode, -signal.SIGKILL, out)
                        self.assertIn('::error::fork-fleet: this job may not run on a fleet runner', out)

    def test_the_crash_message(self):
        with tempfile.TemporaryDirectory() as d:
            (proc, marker) = self.start(d, self.install(d, '[]'), env(FORK_FLEET_RUN='5', FORK_FLEET_ATTEMPT='1'),
                                        PUSH)
            out = proc.communicate(timeout=60)[0]
            self.assertIn('the gate itself failed', out)
            self.assertFalse(os.path.exists(marker))


class UpstreamSync(unittest.TestCase):
    """made_by_the_sync itself, with the real git: the push run of a commit the upstream sync tagged never uses the
    fleet (owner decision: upstream code runs on GitHub-hosted runners only); any doubt refuses."""

    def call(self, sha, code=2, error=None, stderr=''):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            if error:
                raise error
            return subprocess.CompletedProcess(argv, code, '', stderr)
        return REAL_MADE_BY_THE_SYNC(CFG, sha, run=run), calls

    def test_it_asks_this_repository_anonymously_for_the_one_tag(self):
        why, calls = self.call(SHA)
        self.assertIsNone(why)
        (argv, kw), = calls
        # HTTP/1.1: over HTTP/2 GitHub refused this anonymous read most of the time on one host (#1636).
        self.assertEqual(argv, ['git', '-c', 'protocol.version=2', '-c', 'http.version=HTTP/1.1', 'ls-remote',
                                '--exit-code', f'https://github.com/{REPO}.git', f'refs/tags/{SYNC_TAG}{SHA}'])
        self.assertEqual(kw['env']['GIT_CONFIG_GLOBAL'], '/dev/null')   # no config, helper or token of the caller
        self.assertEqual(kw['env']['GIT_CONFIG_NOSYSTEM'], '1')
        self.assertEqual(kw['env']['GIT_TERMINAL_PROMPT'], '0')
        self.assertFalse({k for k in kw['env'] if 'TOKEN' in k or k == 'HOME'})
        # Not inside a checkout: git would read its .git/config, where actions/checkout keeps the job's token.
        self.assertEqual(kw['cwd'], '/')
        self.assertTrue(0 < kw['timeout'] <= 60)

    def test_a_tagged_commit_and_any_doubt_are_refused(self):
        said = '\n  fatal: unable to access \'x\': The requested URL returned error: 401\x1b[0m  \nsecond line\n'
        cases = {'tagged': (SHA, 0, None, '', 'pushed by the upstream sync'),
                 'git fails': (SHA, 128, None, '', 'cannot be told (git ls-remote exit 128)'),
                 'git fails and says why': (SHA, 128, None, said, "cannot be told (git ls-remote exit 128: fatal: "
                                            "unable to access 'x': The requested URL returned error: 401[0m)"),
                 'any other exit': (SHA, 1, None, 'error: x', 'cannot be told (git ls-remote exit 1: error: x)'),
                 'git hangs': (SHA, 0, subprocess.TimeoutExpired('git', 30), '', 'cannot be told (TimeoutExpired)'),
                 'no git': (SHA, 0, FileNotFoundError('git'), '', 'cannot be told (FileNotFoundError)')}
        for name, (sha, code, error, stderr, words) in cases.items():
            with self.subTest(name):
                self.assertIn(words, self.call(sha, code, error, stderr)[0])
        self.assertLessEqual(len(self.call(SHA, 128, stderr='x' * 1000)[0]), 300)   # one short line, whatever git says

    def test_the_reason_is_gits_fatal_or_error_line_not_a_warning_before_it(self):
        """Issue #1660 item 1: real git can say a `warning:` line before the `fatal:` one that tells why it failed."""
        cases = {'warning, then fatal': ('warning: redirecting to x\nfatal: unable to access x: 401\n',
                                         'exit 128: fatal: unable to access x: 401)'),
                 'warning, then error': ('\nwarning: a\n  error: RPC failed\nfatal: later\n',
                                         'exit 128: error: RPC failed)'),
                 'only a warning': ('warning: just this\n', 'exit 128: warning: just this)'),
                 'neither word': ('remote: hello\nsecond\n', 'exit 128: remote: hello)')}
        for name, (stderr, words) in cases.items():
            with self.subTest(name):
                self.assertTrue(self.call(SHA, 128, stderr=stderr)[0].endswith(words))
        for sha in (None, '', SHA[:12], SHA.upper(), SHA + '0', '-' + SHA[1:], f'{SHA[:39]}\n'):
            with self.subTest(sha=sha):
                why, calls = self.call(sha)
                self.assertIn('not a full sha', why)
                self.assertEqual(calls, [])   # nothing a run controls reaches git unchecked

    @unittest.skipUnless(shutil.which('git', path='/usr/bin:/bin'), 'git in /usr/bin or /bin')
    def test_with_the_real_git(self):
        with tempfile.TemporaryDirectory() as top:
            remote, synced = sync_remote(top)
            saved = ff.SYNC_REMOTE
            try:
                ff.SYNC_REMOTE = remote
                self.assertIn('pushed by the upstream sync', REAL_MADE_BY_THE_SYNC(CFG, synced))
                self.assertIsNone(REAL_MADE_BY_THE_SYNC(CFG, SHA))
                ff.SYNC_REMOTE = remote.replace(top, os.path.join(top, 'gone'))
                self.assertIn('cannot be told', REAL_MADE_BY_THE_SYNC(CFG, SHA))
            finally:
                ff.SYNC_REMOTE = saved

    def test_the_sync_pushes_the_tag_this_rule_reads(self):
        with open(os.path.join(HERE, 'fork-follow-push.sh')) as f:
            text = f.read()
        self.assertIn(f'\nSYNCED_TAG_PREFIX={SYNC_TAG}\n', text)


def beacon(free, at=T0):
    return json.dumps({'at': at, 'free': free})


class Route(unittest.TestCase):
    def route(self, mode='auto', beacons=None, gates=None, e=None, event=PUSH, now=T0, nonce=NONCE, cfg=CFG):
        e = dict(e or env())
        for name, value in (beacons or {}).items():
            e[POOLS[name]['beacon']] = value
        (got_mode, out), log = quiet(ff.route, cfg, e, event, mode, gates, now=lambda: now, nonce=nonce)
        return got_mode, out, log

    def fleet(self, out):
        return {k: v for k, v in out.items() if v != HOSTED}

    def test_github_mode_is_hosted(self):
        _, out, _ = self.route('github', beacons={FIRST: beacon(5), SECOND: beacon(5)})
        self.assertEqual(set(out.values()), {HOSTED})

    def test_auto_without_a_heartbeat_is_hosted(self):
        _, out, log = self.route()
        self.assertEqual(self.fleet(out), {})
        self.assertIn('no heartbeat', log)

    def test_auto_fills_the_free_slots_pools_in_order(self):
        _, out, _ = self.route(beacons={FIRST: beacon(1), SECOND: beacon(2)})
        fit = [k for k in KEYS[1:] if MEMORY[k] <= POOLS[SECOND]['job_memory_mb']]   # a job it cannot hold is passed over
        self.assertEqual(self.fleet(out), {KEYS[0]: labels(FIRST, KEYS[0]), **{k: labels(SECOND, k) for k in fit[:2]}})

    def test_stale_and_garbled_heartbeats_count_no_slot(self):
        cases = {'stale': beacon(2, at=T0 - CFG['beacon_fresh_seconds'] - 1), 'from the future': beacon(2, at=T0 + 61),
                 'not JSON': '{"at": 1', 'a list': '[]', 'no free': json.dumps({'at': T0}),
                 'free is not a number': json.dumps({'at': T0, 'free': '2'}), 'at is a bool': '{"at": true, "free": 2}',
                 'free is a fraction': json.dumps({'at': T0, 'free': 1.5}), 'negative': beacon(-3)}
        for name, value in cases.items():
            with self.subTest(name):
                _, out, log = self.route(beacons={FIRST: value})
                self.assertEqual(self.fleet(out), {})
                if name != 'negative':
                    self.assertRegex(log, 'cannot be read|s old')

    def test_a_closed_pool_is_a_notice_on_the_run_page(self):
        """A new actions/runner release closes the pool (fail closed): auto goes hosted, and the run page says why."""
        closed = json.dumps({'at': T0, 'free': 0, 'why': 'the runner template is actions/runner 2.329.9, older than '
                             'the newest release 2.330.0: no runner starts until the owner refreshes the template '
                             '(.github/fork-fleet.md, host step 2)'})
        _, out, log = self.route(beacons={FIRST: closed, SECOND: beacon(2, at=T0 - CFG['beacon_fresh_seconds'] - 1)})
        self.assertEqual(self.fleet(out), {})
        self.assertIn(f'::notice::fork-fleet: pool {FIRST}: no free slot counted: its dispatcher says: the runner '
                      'template is actions/runner 2.329.9, older than the newest release 2.330.0', log)
        self.assertRegex(log, rf'::error::fork-fleet: pool {SECOND}: no free slot counted: .* s old')
        _, _, log = self.route()   # never set up: a log line, no notice
        self.assertIn(f'pool {FIRST}: no free slot counted: no heartbeat', log)
        self.assertNotIn('::notice::', log)

    def test_fleet_mode_queues_the_rest_on_the_waiting_pool(self):
        mode, out, _ = self.route('fleet', beacons={FIRST: beacon(1)})
        self.assertEqual(mode, 'fleet')
        self.assertEqual(out[KEYS[0]], labels(FIRST, KEYS[0]))
        for key in KEYS[1:]:   # one it does not hold is GitHub-hosted (JobMemory)
            self.assertEqual(out[key], labels(WAITING, key) if key in HELD else HOSTED)

    def test_jobs_that_do_not_run_stay_hosted(self):
        gates = {g: 'false' for j in CFG['jobs'] for g in j['gates']}
        gates['build'] = 'true'
        running = [k for k, j in ff.job_keys(CFG) if ff.runs(j, gates)]
        self.assertEqual(running, ['build', 'lint'])   # lint has no gates: it always runs
        _, out, _ = self.route('fleet', beacons={FIRST: beacon(5)}, gates=gates, cfg=UNCAPPED)   # one that holds both
        self.assertEqual(self.fleet(out), {'build': labels(FIRST, 'build'), 'lint': labels(FIRST, 'lint')})
        _, out, _ = self.route(beacons={FIRST: beacon(2)}, gates=gates, cfg=UNCAPPED)
        self.assertEqual(self.fleet(out), {'build': labels(FIRST, 'build'), 'lint': labels(FIRST, 'lint')})

    def test_untrusted_runs_are_hosted_in_every_mode(self):
        for mode in ('auto', 'fleet'):
            with self.subTest(mode):
                _, out, log = self.route(mode, beacons={FIRST: beacon(5)}, e=env(**PR_ENV),
                                         event=pr(head='someone/t3code'))
                self.assertEqual(set(out.values()), {HOSTED})
                self.assertIn('only trusted runs', log)

    def test_the_upstream_syncs_push_run_is_hosted_in_every_mode(self):
        for mode in ('auto', 'fleet'):
            with self.subTest(mode):
                _, out, log = self.route(mode, beacons={FIRST: beacon(5), SECOND: beacon(5)}, e=env(GITHUB_SHA=SYNCED))
                self.assertEqual(set(out.values()), {HOSTED})
                self.assertIn(f'::notice::fork-fleet: GitHub-hosted for every job: commit {SYNCED[:12]} was pushed '
                              'by the upstream sync', log)

    def test_an_untrusted_runs_notice_escapes_its_reason(self):
        """Issue #1660 item 3: the reason goes inside ::notice::, where the runner reads %0A as a line break."""
        with unittest.mock.patch.object(ff, 'refused', return_value='git said 50%0A done'):
            _, out, log = self.route('auto', beacons={FIRST: beacon(5)})
        self.assertEqual(set(out.values()), {HOSTED})
        self.assertIn('for every job: git said 50%250A done (only trusted runs', log)

    def test_each_run_gets_labels_of_its_own_that_the_dispatcher_reads_back(self):
        _, a, _ = self.route('fleet', nonce=None)
        _, b, _ = self.route('fleet', nonce=None)
        for key in HELD:
            self.assertNotEqual(a[key], b[key])
            self.assertEqual(ff.fleet_job(CFG, a[key]), None)   # runs-on adds the attempt; without it, no runner
            self.assertEqual(ff.fleet_job(CFG, [a[key][0], a[key][1] + '-a3']), (POOLS[WAITING], key, 3))

    def test_a_broken_setting_fails(self):
        with self.assertRaises(ValueError):
            self.route('flet')

    def outputs(self, **over):
        with tempfile.TemporaryDirectory() as d:
            out, summ, event = (os.path.join(d, n) for n in ('out', 'summary', 'event'))
            with open(event, 'w') as f:
                json.dump(PUSH, f)
            e = env(GITHUB_OUTPUT=out, GITHUB_STEP_SUMMARY=summ, GITHUB_EVENT_PATH=event, FLEET_MODE='',
                    GATES='{"test": "false"}')
            e.update(over)
            got, log = quiet(ff.cmd_route, CFG, e)
            self.assertEqual(got, 0)
            with open(out) as f:
                lines = dict(line.split('=', 1) for line in f.read().splitlines())
            with open(summ) as f:
                self.assertIn('Runners', f.read())
        return lines, log

    def test_cmd_route_outputs(self):
        lines, _ = self.outputs()
        self.assertEqual((lines['mode'], lines['attempt'], lines['watch']), ('auto', '1', 'false'))
        self.assertEqual(json.loads(lines['runners']), {k: HOSTED for k in KEYS})
        lines, _ = self.outputs(FLEET_MODE='fleet', GITHUB_RUN_ATTEMPT='3')
        self.assertEqual((lines['mode'], lines['attempt'], lines['watch']), ('fleet', '3', 'true'))
        runners = json.loads(lines['runners'])
        self.assertEqual(runners['test-1'], HOSTED)   # gate test is false: it only prints a skip
        self.assertEqual(runners['test_server-1'][0], POOLS[WAITING]['label'])
        self.assertEqual(runners['lint'], HOSTED)   # above the waiting pool's job_memory_mb (JobMemory)
        lines, _ = self.outputs(**{POOLS[FIRST]['beacon']: beacon(1, at=int(ff.time.time()))})
        self.assertEqual(lines['watch'], 'true')
        self.assertEqual(lines['rerun'], '{}')   # the fork's config has no reruns: always the line, {} for none

    def test_cmd_route_with_unreadable_outputs_counts_every_job(self):
        lines, log = self.outputs(FLEET_MODE='fleet', GATES='{')
        self.assertIn('::warning::', log)
        self.assertEqual([k for k, v in json.loads(lines['runners']).items() if v == HOSTED],
                         [k for k in KEYS if k not in HELD])


class JobMemory(unittest.TestCase):
    """A pool's job_memory_mb (the most one job may use there, its unit's MemoryHigh) against each job's memory_mb:
    route never sends a job to a pool it does not fit; with no pool to hold it, the job is GitHub-hosted."""
    CAP = POOLS[WAITING].get('job_memory_mb')
    BIG = [k for k in KEYS if MEMORY[k] > (POOLS[WAITING].get('job_memory_mb') or 0)]
    SMALL = [k for k in KEYS if MEMORY[k] <= (POOLS[WAITING].get('job_memory_mb') or 0)]

    def route(self, cfg=CFG, mode='auto', beacons=None, gates=None):
        e = env()
        for name, value in (beacons or {}).items():
            e[POOLS[name]['beacon']] = value
        got = {}
        (_, out, _), log = quiet(ff.route_all, cfg, e, PUSH, mode, gates, now=lambda: T0, nonce=NONCE, rerun=got)
        return out, log, got

    def test_the_repository_keeps_lint_and_build_off_every_fleet_pool_and_test_jobs_on(self):
        """12-05: Lint sat at the waiting pool's MemoryHigh until its timeout cancelled it. A desk's MemoryHigh is no
        bigger, and a pool without a cap would count its slots in lint's 7372 MB: a desk with room for a 4096 MB test
        job would report none free (PR #1990 round 2)."""
        self.assertIsNotNone(self.CAP)
        self.assertEqual(sorted(self.BIG), ['build', 'lint'])
        for pool in CFG['pools']:
            with self.subTest(pool['name']):
                self.assertEqual(sorted(k for k, j in ff.job_keys(CFG) if not ff.holds(pool, j)), ['build', 'lint'])

    def test_a_job_above_a_pools_job_memory_is_hosted_in_every_mode(self):
        for mode in ('auto', 'fleet'):
            with self.subTest(mode):
                out, log, _ = self.route(mode=mode, beacons={SECOND: beacon(len(KEYS))})
                for key in self.BIG:
                    self.assertEqual(out[key], HOSTED)
                self.assertRegex(log, rf'pool {WAITING}: not for build, lint: memory_mb .* above its job_memory_mb '
                                      rf'{self.CAP} MB')
        out, log, _ = self.route(mode='fleet')   # no free slot anywhere: fleet mode queues only what the pool holds
        self.assertEqual({k: out[k] for k in self.BIG}, {k: HOSTED for k in self.BIG})
        self.assertIn(f'GitHub-hosted, the pool fleet mode waits on does not hold it: build, lint', log)
        out, _, _ = self.route(UNCAPPED, beacons={FIRST: beacon(len(KEYS)), SECOND: beacon(len(KEYS))})
        self.assertEqual(out['lint'], labels(FIRST, 'lint'))   # a pool without a cap still takes it
        cfg = {**copy.deepcopy(CFG), 'reruns': WAITING}   # nor may a person's re-run ask for that pool
        _, _, got = self.route(cfg, beacons={SECOND: beacon(1)})
        self.assertEqual(sorted(got['labels']), sorted(self.SMALL))

    def test_a_job_under_the_cap_still_goes_to_the_fleet(self):
        """The slots the big jobs cannot take go to the next jobs that fit, not to GitHub-hosted runners."""
        for mode in ('auto', 'fleet'):
            with self.subTest(mode):
                out, _, _ = self.route(mode=mode, beacons={SECOND: beacon(len(self.SMALL))})
                self.assertEqual({k: out[k] for k in self.SMALL}, {k: labels(WAITING, k) for k in self.SMALL})
        cfg = copy.deepcopy(CFG)   # a job of exactly the cap fits
        next(p for p in cfg['pools'] if p['name'] == WAITING)['job_memory_mb'] = MEMORY['lint']
        out, _, _ = self.route(cfg, mode='fleet')
        self.assertEqual(out['lint'], labels(WAITING, 'lint'))

    def test_a_missing_memory_mb_or_cap_is_refused_and_never_routed_to_a_capped_pool(self):
        cfg = copy.deepcopy(UNCAPPED)
        lint = next(j for j in cfg['jobs'] if j['job'] == 'lint')
        for name, change in {'missing': lambda: lint.pop('memory_mb', None),
                             'not a number': lambda: lint.__setitem__('memory_mb', '512')}.items():
            with self.subTest(name):
                change()
                self.assertTrue(any('memory_mb' in p for p in ff.check_config(cfg)))   # load fails: route fails red
                lint['avoid'] = {FIRST: list(ff.KINDS)}   # only the capped pool could take it
                for mode in ('auto', 'fleet'):
                    out, _, _ = self.route(cfg, mode=mode, beacons={FIRST: beacon(1), SECOND: beacon(len(KEYS))})
                    self.assertEqual(out['lint'], HOSTED)
                del lint['avoid']
                out, _, _ = self.route(cfg, beacons={FIRST: beacon(len(KEYS))})   # an uncapped pool: as before
                self.assertEqual(out['lint'], labels(FIRST, 'lint'))
        for cap in (0, '6656', None, True):
            with self.subTest(cap=cap):
                bad = copy.deepcopy(CFG)
                next(p for p in bad['pools'] if p['name'] == WAITING)['job_memory_mb'] = cap
                self.assertTrue(any('job_memory_mb' in p for p in ff.check_config(bad)))
                out, _, _ = self.route(bad, mode='fleet', beacons={SECOND: beacon(len(KEYS))})
                self.assertEqual(set(out.values()), {HOSTED})   # a cap that cannot be read holds no job
        static = copy.deepcopy(GEN)
        static['pools'][-1]['job_memory_mb'] = 4096
        self.assertTrue(any('job_memory_mb' in p for p in ff.check_config(static)))

    def test_biggest_names_the_pools_biggest_job_not_the_files(self):
        """A host's per-job cap needs to cover the biggest job its pool takes: lint and build (7372) never go to the
        waiting pool, so a check against the whole file's biggest job refused a host that fits (#1990)."""
        held = max(MEMORY[k] for k in self.SMALL)
        self.assertLess(held, max(MEMORY.values()))
        rc, out = quiet(ff.main, ['biggest', '--pool', WAITING], env={})
        self.assertEqual((rc, out), (0, f'{held}\n'))
        with redirect_stderr(io.StringIO()):
            rc, out = quiet(ff.main, ['biggest', '--pool', 'nope'], env={})
        self.assertEqual((rc, out), (1, ''))   # nothing a $(...) could take for a number

    def test_the_heartbeat_counts_the_biggest_job_the_pool_holds(self):
        """The pool that waits never gets lint or build: its free slots are counted in its biggest job that fits."""
        held = max(MEMORY[k] for k in self.SMALL)
        self.assertLess(held, max(MEMORY.values()))
        d = Dispatch()
        d.setUp()
        d.fake[WAITING].memory_ok = lambda mb: mb <= POOLS[WAITING]['slots'] * held
        d.dispatch()
        self.assertEqual(json.loads(d.gh.variables[POOLS[WAITING]['beacon']])['free'], POOLS[WAITING]['slots'])


class Watch(unittest.TestCase):
    def watch(self, jobs, mode='', want=None, attempt='1', trouble=None):
        gh = FakeGitHub()
        gh.add(a_run(status='in_progress', attempt=int(attempt)), *jobs)
        if trouble:
            gh.trouble.append((r'GET actions/runs/5/attempts/\d+/jobs', trouble))
        clock = [T0]

        def sleep(s):
            clock[0] += s
        want = sum(1 for j in jobs if ff.is_fleet(CFG, j)) if want is None else want
        e = {'GITHUB_RUN_ID': '5', 'GITHUB_RUN_ATTEMPT': attempt, 'FLEET_MODE': mode,
             'FLEET_RUNNERS': json.dumps({f'k{i}': labels(WAITING, 'lint') for i in range(want)})}
        got, log = quiet(ff.watch, CFG, e, gh, now=lambda: clock[0], sleep=sleep)
        return got, gh.writes(), log, clock[0] - T0, gh

    def test_a_job_waiting_past_the_bound_cancels_the_run(self):
        for mode, bound in (('', CFG['stuck_seconds']), ('fleet', CFG['fleet_stuck_seconds'])):
            with self.subTest(mode or 'auto'):
                got, writes, log, waited, _ = self.watch([a_job(11, labels(WAITING, 'lint'))], mode=mode)
                self.assertEqual((got, writes, waited), (1, [('POST', 'actions/runs/5/cancel')], bound))
                self.assertIn('::error::', log)

    def test_the_wait_counts_from_the_jobs_creation(self):
        got, writes, _, waited, _ = self.watch([a_job(11, labels(WAITING, 'lint'), created=T0 - 590)])
        self.assertEqual((got, waited), (1, 30))

    def test_every_job_started(self):
        got, writes, _, waited, _ = self.watch([a_job(11, labels(WAITING, 'lint'), status='in_progress', runner='r')])
        self.assertEqual((got, writes, waited), (0, [], 0))

    def test_a_routed_job_that_never_shows_up_ends_the_watch(self):
        got, writes, _, waited, _ = self.watch([a_job(11, labels(WAITING, 'lint'), status='in_progress', runner='r')],
                                               want=2)
        self.assertEqual((got, writes, waited), (0, [], ff.SHOW_UP))

    def test_hosted_jobs_are_not_watched(self):
        got, writes, _, waited, _ = self.watch([a_job(11, [HOSTED])], want=0)
        self.assertEqual((got, writes, waited), (0, [], 0))

    def test_a_truncated_or_garbled_reply_is_never_red(self):
        for name, error in {'truncated': http.client.IncompleteRead(b'{"jobs": [', 400),
                            'not JSON': json.JSONDecodeError('Expecting value', '{"jo', 4),
                            'no answer': urllib.error.URLError('timed out')}.items():
            with self.subTest(name):
                got, writes, log, waited, _ = self.watch([a_job(11, labels(WAITING, 'lint'))], trouble=error)
                self.assertEqual((got, writes), (0, []))
                self.assertEqual(waited, CFG['stuck_seconds'] + ff.SHOW_UP)
                self.assertIn('::warning::', log)

    def test_a_re_run_watches_its_own_attempt(self):
        _, _, _, _, gh = self.watch([a_job(11, labels(WAITING, 'lint'), status='in_progress', runner='r')],
                                    attempt='2')
        self.assertIn('actions/runs/5/attempts/2/jobs', [p for _, p, _ in gh.calls])


class Sweep(unittest.TestCase):
    def sweep(self, run, *jobs, mode='', head=SHA, at=T0 + 800, setup=None):
        gh = FakeGitHub()
        gh.add(run, *jobs)
        gh.branches[run['head_branch']] = head
        if setup:
            setup(gh)
        clock = [at]

        def sleep(s):
            clock[0] += s
        got, log = quiet(ff.sweep, CFG, {'FLEET_MODE': mode}, gh, now=lambda: clock[0], sleep=sleep)
        return got, [p for m, p in gh.writes()], log

    def never_started(self):
        return a_job(11, labels(WAITING, 'lint'), status='completed', conclusion='cancelled', completed=T0 + 700)

    def started(self, conclusion='failure', step='cancelled'):
        return a_job(11, labels(WAITING, 'lint'), status='completed', conclusion=conclusion, runner='fleet-vm-11',
                     completed=T0 + 300, steps=[{'name': 'Test', 'conclusion': step}])

    def test_a_job_that_waited_too_long_is_re_run(self):
        got, posts, _ = self.sweep(a_run(status='completed', conclusion='cancelled'), self.never_started())
        self.assertEqual((got, posts), (0, ['actions/runs/5/rerun']))

    def test_a_stuck_queued_job_cancels_then_re_runs(self):
        def finish(gh):
            def on_cancel(rid):
                gh.runs[rid].update(status='completed', conclusion='cancelled')
                gh.jobs[rid] = [self.never_started()]
            gh.on_cancel = on_cancel
        _, posts, _ = self.sweep(a_run(status='in_progress'), a_job(11, labels(WAITING, 'lint')), setup=finish)
        self.assertEqual(posts, ['actions/runs/5/cancel', 'actions/runs/5/rerun'])

    def test_a_queued_job_not_yet_stuck_is_left(self):
        _, posts, _ = self.sweep(a_run(status='in_progress'), a_job(11, labels(WAITING, 'lint'), created=T0 + 500))
        self.assertEqual(posts, [])

    def test_a_cancel_that_does_not_finish_is_left_for_the_next_sweep(self):
        _, posts, log = self.sweep(a_run(status='in_progress'), a_job(11, labels(WAITING, 'lint')))
        self.assertEqual(posts, ['actions/runs/5/cancel'])
        self.assertIn('next sweep', log)

    def test_a_moved_or_deleted_branch_is_not_re_run(self):
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='cancelled'), self.never_started(), head='def')
        self.assertEqual(posts, [])
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='cancelled'), self.never_started(),
                                 setup=lambda gh: gh.branches.clear())
        self.assertEqual(posts, [])

    def test_every_attempt_of_a_trusted_run(self):
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='failure', attempt=3), self.started())
        self.assertEqual(posts, ['actions/runs/5/rerun'])

    def test_a_lost_runner_is_re_run(self):
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='failure'), self.started())
        self.assertEqual(posts, ['actions/runs/5/rerun'])

    def test_a_persons_cancel_stands(self):
        """A run a person cancelled while a fleet job ran: the job may end failed with no failed step of its own,
        like a lost runner. Removing the cancelled check in rescue_reason turns this red."""
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='cancelled'), self.started())
        self.assertEqual(posts, [])

    def test_a_failed_test_stays_red(self):
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='failure'), self.started(step='failure'))
        self.assertEqual(posts, [])

    def test_untrusted_runs_are_never_touched(self):
        stuck = a_job(11, labels(WAITING, 'lint'))
        cases = {
            'a stranger\'s run': a_run(actor='someone', status='in_progress'),
            'a fork\'s pull request': a_run(event='pull_request', branch='x', head_repo='someone/t3code',
                                            status='in_progress'),
            'the sweep\'s own re-run': a_run(attempt=2, triggering='github-actions[bot]', status='in_progress'),
            'the upstream sync\'s push run': a_run(sha=SYNCED, status='in_progress'),
        }
        for name, run in cases.items():
            with self.subTest(name):
                _, posts, log = self.sweep(run, stuck)
                self.assertEqual(posts, [])
                self.assertIn('not a trusted run', log)
            with self.subTest(name + ', finished'):
                done = dict(run, status='completed', conclusion='failure')
                _, posts, _ = self.sweep(done, self.started())
                self.assertEqual(posts, [])

    def test_fleet_mode_re_runs_nothing(self):
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='cancelled'), self.never_started(), mode='fleet')
        self.assertEqual(posts, [])
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='failure'), self.started(), mode='fleet')
        self.assertEqual(posts, [])

    def test_fleet_mode_cancels_a_run_that_waited_past_its_bound(self):
        """A re-run of failed jobs in fleet mode has no watch of its own: the sweep reports the wait instead."""
        bound = CFG['fleet_stuck_seconds']
        _, posts, _ = self.sweep(a_run(status='in_progress'), a_job(11, labels(WAITING, 'lint')), mode='fleet',
                                 at=T0 + bound - 1)
        self.assertEqual(posts, [])
        _, posts, log = self.sweep(a_run(status='in_progress'), a_job(11, labels(WAITING, 'lint')), mode='fleet',
                                   at=T0 + bound)
        self.assertEqual(posts, ['actions/runs/5/cancel'])
        self.assertIn('::error::', log)
        _, posts, _ = self.sweep(a_run(actor='someone', status='in_progress'), a_job(11, labels(WAITING, 'lint')),
                                 mode='fleet', at=T0 + bound)
        self.assertEqual(posts, [])

    def test_hosted_jobs_are_not_the_sweeps_business(self):
        _, posts, _ = self.sweep(a_run(status='completed', conclusion='failure'),
                                 a_job(11, [HOSTED], status='completed', conclusion='failure', runner='GitHub Actions 1'))
        self.assertEqual(posts, [])

    def test_github_trouble_is_a_warning_and_the_next_sweep_tries_again(self):
        got, posts, log = self.sweep(a_run(status='completed', conclusion='cancelled'), self.never_started(),
                                     setup=lambda gh: gh.trouble.append((r'GET actions/runs/5/jobs.*',
                                                                         http.client.IncompleteRead(b'{', 9))))
        self.assertEqual((got, posts), (1, []))
        self.assertIn('next sweep', log)


class FakeLauncher:
    """A pool's launch command as fork-fleet-launch.sh answers: the host's units and its memory."""

    def __init__(self, pool):
        self.pool, self.units, self.memory_ok, self.template = pool, set(), True, NEWEST_RUNNER
        self.started, self.stopped, self.fits_asked, self.pruned, self.fail = [], [], [], 0, None
        self.refreshed, self.no, self.kit = 0, None, ''   # fits' reason when it says no; what `ready` says of the kit

    def run(self, cmd, input=None, capture_output=True, text=True, timeout=None):
        launch = (POOLS.get(self.pool) or ff.release_pool(CFG))['launch']
        assert cmd[:len(launch)] == launch and capture_output and text and timeout, cmd
        verb, args = cmd[len(launch)], cmd[len(launch) + 1:]
        if self.fail == verb:
            return subprocess.CompletedProcess(cmd, 1, '', 'fork-fleet-launch: systemctl failed\n')
        out, code = '', 0
        if verb == 'active':
            out = ''.join(f'{n}\n' for n in sorted(self.units)) + 'someone-else-1\n'
        elif verb == 'fits':
            self.fits_asked.append(int(args[0]))
            ok = self.memory_ok(int(args[0])) if callable(self.memory_ok) else self.memory_ok
            code = 0 if ok else 1
            if not ok and self.no:
                return subprocess.CompletedProcess(cmd, 1, '', f'fork-fleet-launch-mac: not free: {self.no}\n')
        elif verb == 'start':
            self.started.append((args[0], input))
            self.units.add(args[0])
        elif verb == 'stop':
            if args[0] not in self.units:   # systemctl stop: "Unit ... not loaded.", exit 5
                return subprocess.CompletedProcess(cmd, 5, '', 'fork-fleet-launch: systemctl failed\n')
            self.stopped.append(args[0])
            self.units.discard(args[0])
        elif verb == 'prune':
            self.pruned += 1
        elif verb == 'refresh-net':
            self.refreshed += 1
        elif verb == 'ready':
            if tuple(map(int, self.template.split('.'))) < tuple(map(int, args[0].split('.'))):
                return subprocess.CompletedProcess(cmd, 1, '', f'fork-fleet-launch: the runner template is actions/runner '
                                                   f'{self.template}, older than the newest release {args[0]}: no '
                                                   'runner starts until the owner refreshes the template\n')
            out = self.kit
        else:
            raise AssertionError(cmd)
        return subprocess.CompletedProcess(cmd, code, out, '')


MAC = ff.release_pool(CFG)
RELEASE = CFG['release']['workflow']
RELEASE_KEYS = [j['job'] for j in CFG['release']['jobs']]


def mac_labels(key, nonce=NONCE, attempt=1):
    return [MAC['label'], f'{MAC["label"]}-{key}-{nonce}-a{attempt}']


def release_env(**over):
    """A manual release run on main by the owner, as its jobs see it."""
    return env(**{'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_REF': f'{REPO}/{RELEASE}@refs/heads/main',
                  **over})


class ReleasePool(unittest.TestCase):
    """The owner's Mac for fork-release.yml's macOS jobs (.github/fork-fleet.md, The release pool): only a manual run
    of the release workflow on a trusted branch by a trusted actor; GitHub-hosted for everything else, and a fallback
    when the Mac does not take a job."""

    def test_a_manual_release_on_main_by_the_owner_is_trusted(self):
        self.assertIsNone(ff.refused(CFG, release_env(), PUSH))
        self.assertIsNone(ff.run_refused(CFG, FakeGitHub(), a_run(event='workflow_dispatch', path=RELEASE)))

    def test_a_macos_follow_up_on_main_is_trusted(self):
        """macos_follow dispatches it with fork-fleet.yml's token (github-actions); its jobs see the macos_for input,
        the dispatcher GitHub's record of the run (its run name). Without either it is any github-actions run."""
        e = release_env(GITHUB_ACTOR=ff.RESCUER, GITHUB_TRIGGERING_ACTOR=ff.RESCUER)
        self.assertIsNone(ff.refused(CFG, e, dict(PUSH, inputs={'ref': SHA, 'macos_for': 'v1'})))
        self.assertIsNotNone(ff.refused(CFG, e, dict(PUSH, inputs={'ref': SHA})))
        run = dict(a_run(event='workflow_dispatch', path=RELEASE, actor=ff.RESCUER), display_title='macOS for v1')
        self.assertIsNone(ff.run_refused(CFG, FakeGitHub(), run))
        self.assertIsNotNone(ff.run_refused(CFG, FakeGitHub(), dict(run, display_title='Fork release')))
        self.assertIsNotNone(ff.refused(CFG, dict(e, GITHUB_EVENT_NAME='push'), dict(PUSH, inputs={'macos_for': 'v1'})))

    def test_a_push_release_on_main_is_trusted_and_the_rescues_re_run_of_it(self):
        """A push to main by the owner may use the Mac from its first attempt, and so may the rescue's one re-run of it
        (attempt 2, triggered by github-actions)."""
        push = release_env(GITHUB_EVENT_NAME='push')
        rescued = dict(push, GITHUB_TRIGGERING_ACTOR=ff.RESCUER, GITHUB_RUN_ATTEMPT='2')
        self.assertIsNone(ff.refused(CFG, push, PUSH))
        self.assertIsNone(ff.refused(CFG, rescued, PUSH))
        for run in (a_run(path=RELEASE), a_run(path=RELEASE, attempt=2, triggering=ff.RESCUER)):
            self.assertIsNone(ff.run_refused(CFG, FakeGitHub(), run))

    def test_every_other_release_run_is_refused(self):
        follow = f'{REPO}/.github/workflows/fork-follow.yml@refs/heads/main'
        push = release_env(GITHUB_EVENT_NAME='push')
        cases = {
            'the upstream sync\'s release (a workflow_call carries the caller\'s workflow ref)':
                (env(GITHUB_EVENT_NAME='schedule', GITHUB_WORKFLOW_REF=follow), PUSH),
            'the sync\'s release when its caller was started by hand': (release_env(GITHUB_WORKFLOW_REF=follow), PUSH),
            'a push run\'s attempt 3 by github-actions (the rescue after the Mac)': (
                dict(push, GITHUB_TRIGGERING_ACTOR=ff.RESCUER, GITHUB_RUN_ATTEMPT='3'), PUSH),
            'a push to another branch': (dict(push, GITHUB_REF='refs/heads/fork/x',
                                              GITHUB_WORKFLOW_REF=f'{REPO}/{RELEASE}@refs/heads/fork/x'), PUSH),
            'a push the upstream sync made': (dict(push, GITHUB_SHA=SYNCED), PUSH),
            'a stranger\'s push': (dict(push, GITHUB_ACTOR='someone', GITHUB_TRIGGERING_ACTOR='someone'), PUSH),
            'a push to another repository': (push, {'repository': {'full_name': 'someone/t3code'}}),
            'a pull request run of the release workflow': (release_env(**PR_ENV), pr()),
            'a manual run of another branch': (release_env(GITHUB_REF='refs/heads/fork/x',
                                                           GITHUB_WORKFLOW_REF=f'{REPO}/{RELEASE}@refs/heads/fork/x'),
                                               PUSH),
            'a manual run of a tag': (release_env(GITHUB_REF='refs/tags/v1',
                                                  GITHUB_WORKFLOW_REF=f'{REPO}/{RELEASE}@refs/tags/v1'), PUSH),
            'a manual run whose workflow ref is another branch': (
                release_env(GITHUB_WORKFLOW_REF=f'{REPO}/{RELEASE}@refs/heads/fork/x'), PUSH),
            'a stranger\'s manual run': (release_env(GITHUB_ACTOR='someone', GITHUB_TRIGGERING_ACTOR='someone'), PUSH),
            'a re-run by github-actions (the rescue\'s own)': (
                release_env(GITHUB_TRIGGERING_ACTOR='github-actions[bot]'), PUSH),
            'a manual run of another repository': (release_env(), {'repository': {'full_name': 'someone/t3code'}}),
        }
        for name, (e, event) in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(ff.refused(CFG, e, event))
        for name, run in {'the sync\'s release as GitHub records it': a_run(event='schedule',
                                                                            path='.github/workflows/fork-follow.yml'),
                          'the rescue\'s re-run': a_run(event='workflow_dispatch', path=RELEASE, attempt=2,
                                                        triggering='github-actions[bot]'),
                          'a manual run of another branch': a_run(event='workflow_dispatch', path=RELEASE,
                                                                  branch='fork/x'),
                          'a push run\'s attempt 3 by github-actions': a_run(path=RELEASE, attempt=3,
                                                                             triggering=ff.RESCUER),
                          'a pull request run': a_run(event='pull_request', path=RELEASE, prs=(7,))}.items():
            with self.subTest(name):
                gh = FakeGitHub()
                gh.own_pr()   # an owner's pull request of this repository: still never the release pool
                self.assertIsNotNone(ff.run_refused(CFG, gh, run))

    def test_the_config_is_checked(self):
        def broken(change):
            cfg = copy.deepcopy(CFG)
            change(cfg)
            return ff.check_config(cfg)
        cases = {
            'the release workflow trusted as fork-tests\' own': lambda c: c['trusted']['workflows'].append(RELEASE),
            'a pool that waits': lambda c: c['release']['pool'].__setitem__('waits', True),
            'a pool label shared with fork-tests\' pool': lambda c: c['release']['pool'].__setitem__(
                'label', CFG['pools'][0]['label']),
            'a pool name shared with fork-tests\' pool': lambda c: c['release']['pool'].__setitem__(
                'name', CFG['pools'][0]['name']),
            'the fork-tests setting': lambda c: c['release'].__setitem__('variable', CFG['variable']),
            'no stuck_seconds': lambda c: c['release'].pop('stuck_seconds'),
            'a job twice': lambda c: c['release']['jobs'].append(dict(c['release']['jobs'][0])),
            'a static pool': lambda c: c['release']['pool'].__setitem__('static', True),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertNotEqual(broken(change), [])

    def test_a_release_job_names_the_release_pool_only(self):
        hit = ff.fleet_job(CFG, mac_labels('mac_build', attempt=2))
        self.assertEqual((hit[0]['name'], hit[1], hit[2]), (MAC['name'], 'mac_build', 2))
        self.assertIsNone(ff.fleet_job(CFG, mac_labels('lint')))   # a fork-tests job on the Mac
        self.assertIsNone(ff.fleet_job(CFG, job_labels(WAITING, 'mac_build')))   # a release job on fork-tests' pool
        release, tests = a_run(event='workflow_dispatch', path=RELEASE), a_run()
        self.assertIsNone(ff.workflow_mismatch(CFG, MAC, release))
        self.assertIsNotNone(ff.workflow_mismatch(CFG, MAC, tests))
        self.assertIsNotNone(ff.workflow_mismatch(CFG, POOLS[WAITING], release))
        self.assertIsNone(ff.workflow_mismatch(CFG, POOLS[WAITING], tests))

    def route(self, e=None, event=PUSH, mode='', beat=None, on_main=True):
        e = dict(release_env() if e is None else e, FLEET_MODE=mode, RELEASE_SHA=SHA)
        if beat is not None:
            e[MAC['beacon']] = beat
        asked = []

        def check(cfg, sha):
            asked.append(sha)
            return None if on_main else f'commit {sha[:12]} is not on main'
        got = quiet(ff.route_release, CFG, e, event, now=lambda: T0, nonce=NONCE, release_check=check)
        self.assertLessEqual(set(asked), {SHA})   # preflight's resolved commit, never the workflow's own
        return got

    def test_route_sends_the_macos_jobs_to_a_free_mac(self):
        got, _ = self.route(beat=beacon(1), e=release_env(GITHUB_RUN_ATTEMPT='3'))
        self.assertEqual(got, {k: mac_labels(k, attempt=3) for k in RELEASE_KEYS})

    def test_route_sends_a_push_run_to_a_free_mac_from_its_first_attempt(self):
        """Mac first (owner decision 2026-12-23): no push release waits for GitHub to give up on a hosted runner. The
        rescue's re-run from route (attempt 2) asks again; the way back is GitHub-hosted whenever the Mac is not free."""
        push = release_env(GITHUB_EVENT_NAME='push')
        self.assertEqual(self.route(beat=beacon(1), e=push)[0], {k: mac_labels(k, attempt=1) for k in RELEASE_KEYS})
        rescued = dict(push, GITHUB_TRIGGERING_ACTOR=ff.RESCUER, GITHUB_RUN_ATTEMPT='2')
        self.assertEqual(self.route(beat=beacon(1), e=rescued)[0], {k: mac_labels(k, attempt=2) for k in RELEASE_KEYS})
        for e in (push, rescued):
            for name, kw in {'the Mac is busy': dict(beat=beacon(0)),
                             'the setting is github': dict(beat=beacon(1), mode='github'),
                             'a push the upstream sync made': dict(beat=beacon(1), e=dict(e, GITHUB_SHA=SYNCED)),
                             'a commit not on main': dict(beat=beacon(1), on_main=False),
                             'a pull request run': dict(beat=beacon(1), e=release_env(
                                 **PR_ENV, GITHUB_RUN_ATTEMPT=e['GITHUB_RUN_ATTEMPT']), event=pr())}.items():
                with self.subTest(name, attempt=e['GITHUB_RUN_ATTEMPT']):
                    self.assertEqual(self.route(**dict({'e': e}, **kw))[0], {})

    def test_route_judges_the_heartbeat_when_the_run_read_its_vars(self):
        """A heartbeat 100 s old when the run started is fresh, though route runs 2 minutes later; without preflight's
        start of this attempt (a re-run of route alone, which reads the vars anew), or with one that cannot be right,
        it is judged from now: too old to tell (macOS to a follow-up run), or from the future (GitHub-hosted)."""
        at = T0 - 220
        read = release_env(FLEET_VARS_AT=str(T0 - 120))
        self.assertEqual(self.route(beat=beacon(1, at=at), e=read)[0], {k: mac_labels(k) for k in RELEASE_KEYS})
        for name, value in {'no start (a re-run of route alone)': '', 'not a time': 'soon',
                            'after now': str(T0 + 30)}.items():
            with self.subTest(name):
                self.assertIsNone(self.route(beat=beacon(1, at=at), e=release_env(FLEET_VARS_AT=value))[0])
        self.assertEqual(self.route(beat=beacon(1, at=at), e=release_env(FLEET_VARS_AT=str(at - 3600)))[0], {})

    def test_route_leaves_macos_to_a_follow_up_when_the_heartbeat_is_too_old_to_tell(self):
        """#2699: GitHub fixes a run's vars when it creates the run, and a queued push run starts much later (run
        51468811544: created 65 s after a heartbeat that said no slot, started 973 s later, while the Mac had one). Such
        a heartbeat says nothing about the Mac now: macOS goes to the follow-up run, which reads it live, and the
        message gives the heartbeat's age when the vars were fixed. The follow-up itself goes GitHub-hosted then."""
        at, created, started = T0 - 1039, T0 - 974, T0
        push = dict(release_env(GITHUB_EVENT_NAME='push'), FLEET_VARS_AT=str(started), FLEET_RUN_CREATED=str(created))
        for name, beat in {'it said no slot': beacon(0, at=at), 'it said a free slot': beacon(1, at=at)}.items():
            with self.subTest(name):
                got, log = self.route(beat=beat, e=push)
                self.assertIsNone(got)
                self.assertIn('65 s old when GitHub created this run', log)
                self.assertIn('974 s later: 1039 s old', log)
        self.assertEqual(self.route(beat=beacon(1, at=at), e=dict(push, FLEET_MACOS_FOR='v1'))[0], {})
        for name, kw in {'a fresh heartbeat with no slot': dict(beat=beacon(0)), 'no heartbeat': dict(),
                         'the setting is github': dict(beat=beacon(1, at=at), mode='github')}.items():
            with self.subTest(name):
                self.assertEqual(self.route(e=push, **kw)[0], {})

    def test_route_keeps_everything_hosted_otherwise(self):
        cases = {
            'no heartbeat (the Mac\'s dispatcher never ran)': dict(),
            'no free slot (on battery, lid closed, memory short)': dict(beat=beacon(0)),
            'the setting is github': dict(beat=beacon(1), mode='github'),
            'an unknown setting': dict(beat=beacon(1), mode='fleet'),
            'the sync\'s release': dict(beat=beacon(1), e=env(
                GITHUB_EVENT_NAME='schedule',
                GITHUB_WORKFLOW_REF=f'{REPO}/.github/workflows/fork-follow.yml@refs/heads/main')),
            'a manual run of another branch': dict(beat=beacon(1), e=release_env(
                GITHUB_REF='refs/heads/fork/x', GITHUB_WORKFLOW_REF=f'{REPO}/{RELEASE}@refs/heads/fork/x')),
            'a manual run on main that builds a commit not on main (its ref input: a branch, a pull request head)':
                dict(beat=beacon(1), on_main=False),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                self.assertEqual(self.route(**kw)[0], {})

    def test_route_release_writes_its_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            out, ev = os.path.join(d, 'out'), os.path.join(d, 'event.json')
            with open(ev, 'w') as f:
                json.dump(PUSH, f)
            e = dict(release_env(), GITHUB_OUTPUT=out, GITHUB_EVENT_PATH=ev, FLEET_MODE='', RELEASE_SHA=SHA)
            on_main = lambda cfg, sha: None   # noqa: E731
            quiet(ff.cmd_route_release, CFG, e, release_check=on_main)
            with open(out) as f:
                hosted = dict(line.split('=', 1) for line in f.read().splitlines())
            self.assertEqual(hosted, {'attempt': '1', 'watch': 'false', 'want': '0', 'defer': 'false',
                                      **{k: '' for k in RELEASE_KEYS}})
            os.remove(out)
            e[MAC['beacon']] = beacon(1, at=time.time())
            quiet(ff.cmd_route_release, CFG, e, release_check=on_main)
            with open(out) as f:
                got = dict(line.split('=', 1) for line in f.read().splitlines())
            self.assertEqual((got['watch'], got['want']), ('true', str(len(RELEASE_KEYS))))
            self.assertEqual([json.loads(got[k])[0] for k in RELEASE_KEYS], [MAC['label']] * len(RELEASE_KEYS))

    def test_the_release_commit_must_be_on_main(self):
        """Nightly audit #2220: a manual release on main builds its ref input, and the Mac must not build a branch, an
        unmerged pull request's head or another fork's commit. A real git server (file://), read as the check reads
        GitHub: commits only, anonymously."""
        with tempfile.TemporaryDirectory() as tmp:
            srv = os.path.join(tmp, 'srv', REPO)
            os.makedirs(srv)
            g = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'HOME': tmp, 'PATH': os.environ['PATH'],
                 'GIT_AUTHOR_NAME': 'A', 'GIT_AUTHOR_EMAIL': 'a@example.invalid', 'GIT_COMMITTER_NAME': 'A',
                 'GIT_COMMITTER_EMAIL': 'a@example.invalid'}

            def git(*args):
                return subprocess.run(['git', *args], cwd=srv, env=g, check=True, capture_output=True,
                                      text=True).stdout.strip()

            def commit(msg):
                git('commit', '-q', '--allow-empty', '-m', msg)
                return git('rev-parse', 'HEAD')
            git('init', '-q', '-b', 'main')
            git('config', 'uploadpack.allowFilter', 'true')
            git('config', 'uploadpack.allowAnySHA1InWant', 'true')
            old, tip = commit('one'), commit('two')
            git('checkout', '-q', '-b', 'fork/x', old)
            branch = commit('a branch only')
            git('checkout', '-q', '--detach', old)
            head = commit('a pull request head')
            git('update-ref', 'refs/pull/7/head', head)
            git('checkout', '-q', 'main')
            with unittest.mock.patch.object(ff, 'SYNC_REMOTE', f'file://{tmp}/srv/{{}}'):
                self.assertIsNone(ff.release_commit_refused(CFG, tip))
                self.assertIsNone(ff.release_commit_refused(CFG, old))
                for name, sha, said in [('a branch\'s commit', branch, 'not on main'),
                                        ('a pull request head', head, 'not on main'),
                                        ('a commit the repository does not have', 'f' * 40, 'cannot be told'),
                                        ('a branch name', 'fork/x', 'not a full sha')]:
                    with self.subTest(name):
                        self.assertIn(said, ff.release_commit_refused(CFG, sha))

    def test_the_gate_checks_the_release_runs_ref_input(self):
        def gate(inputs, on_main=True):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, 'event.json')
                with open(path, 'w') as f:
                    json.dump(dict(PUSH, **({} if inputs is None else {'inputs': inputs})), f)
                asked, stops = [], []

                def check(cfg, sha):
                    asked.append(sha)
                    return None if on_main else 'not on main'
                e = release_env(GITHUB_EVENT_PATH=path, FORK_FLEET_RUN='5', FORK_FLEET_ATTEMPT='1')
                got, _ = quiet(ff.gate, CFG, e, stop=lambda why: stops.append(why) or 1, release_check=check)
            return got, len(stops), asked
        self.assertEqual(gate({'ref': 'main', 'publish': 'false'}), (0, 0, []))
        with tempfile.TemporaryDirectory() as d:   # a push run builds its pushed commit, which must be on main
            path = os.path.join(d, 'event.json')
            with open(path, 'w') as f:
                json.dump(PUSH, f)
            for on_main, want in ((True, 0), (False, 1)):
                asked = []
                e = release_env(GITHUB_EVENT_NAME='push', GITHUB_TRIGGERING_ACTOR=ff.RESCUER, GITHUB_RUN_ATTEMPT='2',
                                GITHUB_EVENT_PATH=path, FORK_FLEET_RUN='5', FORK_FLEET_ATTEMPT='2')
                got, _ = quiet(ff.gate, CFG, e, stop=lambda why: 1,
                               release_check=lambda cfg, sha: asked.append(sha) or (None if on_main else 'not on main'))
                self.assertEqual((got, asked), (want, [SHA]))
        self.assertEqual(gate({'ref': SHA}), (0, 0, [SHA]))
        for name, (inputs, on_main) in {'a commit not on main': ({'ref': SHA}, False),
                                        'a branch': ({'ref': 'fork/x'}, True),
                                        'no ref input': ({}, True), 'no inputs': (None, True)}.items():
            with self.subTest(name):
                self.assertEqual(gate(inputs, on_main)[:2], (1, 1))

    def watch(self, jobs, want=2, appear=None):
        gh = FakeGitHub()
        gh.add(a_run(status='in_progress', event='workflow_dispatch', path=RELEASE), *jobs)
        clock = [T0]

        def sleep(s):
            clock[0] += s
            if appear and clock[0] - T0 >= appear[0]:
                gh.jobs[5] = appear[1]
        e = {'GITHUB_RUN_ID': '5', 'GITHUB_RUN_ATTEMPT': '1', 'FLEET_WANT': str(want)}
        got, log = quiet(ff.watch, CFG, e, gh, now=lambda: clock[0], sleep=sleep, release=True)
        return got, gh.writes(), clock[0] - T0, log

    def test_the_watch_cancels_a_release_the_mac_does_not_take(self):
        got, writes, waited, log = self.watch([a_job(11, mac_labels('mac_build'))])
        self.assertEqual((got, writes, waited),
                         (1, [('POST', 'actions/runs/5/cancel')], CFG['release']['stuck_seconds']))
        self.assertIn('rescue', log)

    def test_the_watch_waits_for_the_check_job_listed_after_the_build(self):
        build = a_job(11, mac_labels('mac_build'), status='in_progress', runner='r')
        done = dict(build, status='completed', conclusion='success')
        late_verify = a_job(12, mac_labels('mac_verify'), created=T0 + 600)
        got, writes, waited, _ = self.watch([build], appear=(600, [done, late_verify]))
        self.assertEqual((got, writes), (1, [('POST', 'actions/runs/5/cancel')]))
        self.assertEqual(waited, 600 + CFG['release']['stuck_seconds'])

    def test_the_watch_ends_when_the_mac_job_failed(self):
        failed = a_job(11, mac_labels('mac_build'), status='completed', runner='r', conclusion='failure')
        got, writes, waited, log = self.watch([failed])
        self.assertEqual((got, writes, waited), (0, [], 0))

    def rescue(self, run, *jobs):
        gh = FakeGitHub()
        gh.add(run, *jobs)
        got, log = quiet(ff.rescue_release, CFG, {'RELEASE_RUN_ID': str(run['id'])}, gh)
        return got, gh.writes(), log

    def test_the_rescue_re_runs_what_the_mac_did_not_finish_hosted(self):
        done = dict(event='workflow_dispatch', path=RELEASE, status='completed')
        bound = CFG['release']['stuck_seconds']
        cases = {
            'no runner took the build (the watch cancelled the run)': (
                a_run(**done, conclusion='cancelled'),
                a_job(11, mac_labels('mac_build'), status='completed', conclusion='cancelled', completed=T0 + bound)),
            'the build failed on the Mac': (
                a_run(**done, conclusion='failure'),
                a_job(11, mac_labels('mac_build'), status='completed', runner='r', conclusion='failure',
                      completed=T0 + 60)),
            'the Mac\'s runner went away during the check': (
                a_run(**done, conclusion='failure'),
                a_job(12, mac_labels('mac_verify'), status='completed', runner='r', conclusion='cancelled',
                      completed=T0 + 60)),
        }
        cases['the watch cancelled the run, the tests with it'] = (
            cases['no runner took the build (the watch cancelled the run)'][0],
            cases['no runner took the build (the watch cancelled the run)'][1],
            a_job(20, ['ubuntu-24.04'], status='completed', runner='GitHub Actions 2', conclusion='cancelled',
                  completed=T0 + bound, name='Tests / Test (1)'))
        for name, (run, *jobs) in cases.items():
            with self.subTest(name):
                got, writes, _ = self.rescue(run, *jobs)
                self.assertEqual((got, writes), (0, [('POST', 'actions/runs/5/rerun-failed-jobs')]))

    def test_a_push_run_the_mac_did_not_finish_ends_github_hosted(self):
        """Mac first: a push run's first attempt on the Mac that failed, or that no runner took (the Mac slept), has
        its failed jobs re-run GitHub-hosted (attempt 2: route does not run again). When GitHub then loses that
        hosted job too, nothing re-runs it again: a person's (or the next push's) release."""
        bound = CFG['release']['stuck_seconds']
        push = dict(path=RELEASE, status='completed')
        for name, job in {'the build failed on the Mac': a_job(11, mac_labels('mac_build'), status='completed',
                                                               runner='r', conclusion='failure', completed=T0 + 60),
                          'the Mac slept (no runner took it)': a_job(11, mac_labels('mac_build'), status='completed',
                                                                     conclusion='cancelled', completed=T0 + bound)}.items():
            with self.subTest(name):
                got, writes, _ = self.rescue(a_run(**push, conclusion='failure'), job)
                self.assertEqual((got, writes), (0, [('POST', 'actions/runs/5/rerun-failed-jobs')]))
        gh, run = self.lost_release()
        gh.runs[run['id']].update(run_attempt=2, triggering_actor={'login': ff.RESCUER})
        got, writes, log = self.hosted_rescue(gh, gh.runs[run['id']], **{MAC['beacon']: beacon(1)})
        self.assertEqual((got, writes), (0, []))
        self.assertIn('This release is lost', log)

    def test_the_rescue_leaves_a_published_release_and_a_macos_follow_up_to_macos_follow(self):
        """#2699: a run that published without its macOS (GitHub never took the macOS build) ends red, and a re-run of
        it would publish again; a follow-up that did not finish is started again by macos-follow, after its pause."""
        lost = a_job(11, ['macos-26'], status='completed', conclusion='cancelled')
        published = a_job(12, ['ubuntu-24.04'], status='completed', conclusion='success', runner='r', name='Publish release')
        got, writes, log = self.rescue(a_run(status='completed', conclusion='failure', path=RELEASE), lost, published)
        self.assertEqual((got, writes), (0, []))
        self.assertIn('macos-follow adds it', log)
        follow = dict(a_run(event='workflow_dispatch', status='completed', conclusion='failure', path=RELEASE,
                            actor=ff.RESCUER), display_title='macOS for v1')
        got, writes, log = self.rescue(follow, lost)
        self.assertEqual((got, writes), (0, []))

    def test_the_rescue_never_re_runs_another_red_of_the_release(self):
        """Nightly audit #2220: a release whose tests went red gets no retry (and no publish on a flaky pass) only
        because its Mac job failed too: the Mac's jobs alone are re-run, from the first one, the rest is a person's."""
        done = dict(event='workflow_dispatch', path=RELEASE, status='completed', conclusion='failure')
        red = a_job(20, ['ubuntu-24.04'], status='completed', runner='GitHub Actions 2', conclusion='failure',
                    completed=T0 + 60, name='Tests / Test (1)')
        build = a_job(11, mac_labels('mac_build'), status='completed', runner='r', conclusion='success',
                      completed=T0 + 60)
        verify = a_job(12, mac_labels('mac_verify'), status='completed', runner='r', conclusion='failure',
                       completed=T0 + 90)
        got, writes, log = self.rescue(a_run(**done), red, build, verify)
        self.assertEqual((got, writes), (0, [('POST', 'actions/jobs/12/rerun')]))
        self.assertIn('Tests / Test (1) failed on its own and is left to a person', log)
        got, writes, _ = self.rescue(a_run(**done), red, dict(build, conclusion='failure'),
                                     dict(verify, conclusion='skipped'))
        self.assertEqual((got, writes), (0, [('POST', 'actions/jobs/11/rerun')]))

    def test_the_rescue_leaves_everything_else_alone(self):
        done = dict(event='workflow_dispatch', path=RELEASE, status='completed')
        ran = a_job(11, mac_labels('mac_build'), status='completed', runner='r', conclusion='failure',
                    completed=T0 + 60)
        cases = {
            'a green run': (a_run(**done, conclusion='success'), ran),
            'its own re-run (github-actions: one rescue per run)': (
                a_run(**done, conclusion='failure', attempt=2, triggering='github-actions[bot]'), ran),
            'another workflow\'s run': (a_run(status='completed', conclusion='failure'), ran),
            'a hosted release that failed': (a_run(**done, conclusion='failure'),
                                             a_job(11, ['macos-26'], status='completed', runner='GitHub Actions 1',
                                                   conclusion='failure', completed=T0 + 60)),
            'a run the owner cancelled while the Mac built': (a_run(**done, conclusion='cancelled'),
                                                              dict(ran, conclusion='cancelled')),
        }
        for name, (run, job) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.rescue(run, job)[:2], (0, []))

    def lost_release(self):
        """Run 51011622960 (2026-12-22, a push of main) as GitHub recorded it: no runner took the hosted macOS build,
        GitHub ended it as cancelled after 15 minutes, and every job after it was skipped (#2573)."""
        gh = FakeGitHub()
        done = dict(status='completed', completed=T0 + 120)
        ok = dict(done, conclusion='success')
        skip = dict(done, conclusion='skipped')
        ran = [{'name': 'Run', 'conclusion': 'success'}]
        run = gh.add(
            a_run(51011622960, path=RELEASE, status='completed', conclusion='failure'),
            a_job(157489271491, ['ubuntu-24.04'], runner='GitHub Actions 1000130627', steps=ran, **ok,
                  name='Preflight'),
            a_job(157490979561, ['ubuntu-24.04'], runner='GitHub Actions 1000130651', steps=ran, **ok,
                  name='Route macOS jobs'),
            a_job(157490979596, ['ubuntu-24.04'], runner='GitHub Actions 1000130650', steps=ran, **ok,
                  name='Build JS bundle'),
            a_job(157490983449, [], **skip, name='Tests'),
            a_job(157491066153, ['ubuntu-24.04'], **skip, name='Release pool watch'),
            a_job(157492291221, ['ubuntu-24.04'], runner='GitHub Actions 1000130663', steps=ran, **ok,
                  name='Desktop Windows x64 / Build Windows x64'),
            a_job(157492291293, ['ubuntu-24.04'], runner='GitHub Actions 1000130664', steps=ran, **ok,
                  name='Desktop Linux x64 / Build Linux x64'),
            a_job(157492291344, ['macos-26'], runner='', status='completed', conclusion='cancelled',
                  completed=T0 + 900, name='Desktop macOS arm64 / Build macOS arm64'),
            a_job(157495257509, ['windows-2025'], runner='GitHub Actions 1000130685', steps=ran, **ok,
                  name='Desktop Windows x64 / Verify'),
            a_job(157495354008, [], **skip, name='Desktop Linux x64 / Verify'),
            a_job(157501747971, [], **skip, name='Desktop macOS arm64 / Verify'),
            a_job(157501748650, ['ubuntu-24.04'], **skip, name='Assemble release files'),
            a_job(157501748812, ['macos-26'], **skip, name='Verify macOS signatures'),
            a_job(157501750065, ['ubuntu-24.04'], **skip, name='Publish release'))
        gh.annotations[157492291344] = [
            {'annotation_level': 'failure', 'path': '.github',
             'message': 'The job was not acquired by Runner of type hosted even after multiple attempts'},
            {'annotation_level': 'notice', 'path': '.github',
             'message': 'Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer '
                        'queue times.'}]
        return gh, run

    def hosted_rescue(self, gh, run, **e):
        got, log = quiet(ff.rescue_release, CFG, {'RELEASE_RUN_ID': str(run['id']), **e}, gh, now=lambda: T0)
        return got, gh.writes(), log

    def test_the_rescue_sends_a_push_run_github_lost_to_a_free_mac(self):
        """#2573 option 2: no hosted runner took the push run's macOS build, and the Mac reports a free slot: the
        rescue re-runs the run's route (and so every job that needs it), whose attempt 2 gives the Mac's labels."""
        gh, run = self.lost_release()
        got, writes, log = self.hosted_rescue(gh, run, **{MAC['beacon']: beacon(1)})
        self.assertEqual((got, writes), (0, [('POST', 'actions/jobs/157490979561/rerun')]))
        self.assertIn('GitHub had no hosted runner for Desktop macOS arm64 / Build macOS arm64', log)

    def test_the_rescue_keeps_a_lost_release_hosted_when_the_mac_cannot_take_it(self):
        cases = {
            'the Mac is busy (no free slot)': (dict(free=0), None),
            'the Mac is off or asleep (a stale heartbeat)': (dict(free=1, at=T0 - CFG['beacon_fresh_seconds'] - 1),
                                                             None),
            'the Mac never reported': (None, None),
            'the release setting is github': (dict(free=1), lambda gh, run: None),
            'a manual run (its route already asked for the Mac)': (
                dict(free=1), lambda gh, run: run.update(event='workflow_dispatch')),
            'a Windows job was lost too': (
                dict(free=1), lambda gh, run: gh.jobs[run['id']][5].update(
                    runner_name='', steps=[], status='completed', conclusion='cancelled') or gh.annotations.update(
                    {157492291221: gh.annotations[157492291344]})),
        }
        for name, (beat, change) in cases.items():
            with self.subTest(name):
                gh, run = self.lost_release()
                if change:
                    change(gh, gh.runs[run['id']])
                e = {} if beat is None else {MAC['beacon']: beacon(beat['free'], at=beat.get('at', T0))}
                if name == 'the release setting is github':
                    e['FLEET_MODE'] = 'github'
                got, writes, _ = self.hosted_rescue(gh, gh.runs[run['id']], **e)
                self.assertEqual((got, writes), (0, [('POST', 'actions/runs/51011622960/rerun-failed-jobs')]))

    def test_the_rescue_never_sends_a_pull_request_run_to_the_mac(self):
        gh, run = self.lost_release()
        gh.runs[run['id']].update(event='pull_request', head_branch='fork/x', pull_requests=[{'number': 7}])
        gh.own_pr()
        got, writes, log = self.hosted_rescue(gh, gh.runs[run['id']], **{MAC['beacon']: beacon(1)})
        self.assertEqual((got, writes), (0, []))
        self.assertIn('not re-run', log)

    def test_the_rescue_re_runs_once_a_release_whose_hosted_job_github_never_took(self):
        gh, run = self.lost_release()
        got, writes, log = self.hosted_rescue(gh, run)
        self.assertEqual((got, writes), (0, [('POST', 'actions/runs/51011622960/rerun-failed-jobs')]))
        self.assertIn('GitHub had no hosted runner for Desktop macOS arm64 / Build macOS arm64', log)

    def test_the_rescue_re_runs_no_hosted_job_where_our_code_ran_or_that_is_moot(self):
        mac = 157492291344
        cases = {
            'its own re-run, not taken either (github-actions, attempt 2)': (
                lambda gh, run: run.update(run_attempt=2, triggering_actor={'login': 'github-actions[bot]'}),
                'GitHub had no hosted runner'),
            'a newer push run carries its commits': (
                lambda gh, run: gh.add(a_run(51011622961, path=RELEASE, status='in_progress')),
                'newer push run 51011622961'),
            'another job failed on its own (run 51133344468)': (
                lambda gh, run: gh.jobs[run['id']][8].update(conclusion='failure', steps=[{'conclusion': 'failure'}]),
                'failed on its own'),
            'no "not acquired" annotation': (lambda gh, run: gh.annotations.pop(mac), 'left alone'),
            'a step ran': (lambda gh, run: gh.jobs[run['id']][7].update(steps=[{'conclusion': 'success'}]),
                           'left alone'),
            'a runner took it': (lambda gh, run: gh.jobs[run['id']][7].update(runner_name='GitHub Actions 9'),
                                 'left alone'),
            'a run that was cancelled': (lambda gh, run: run.update(conclusion='cancelled'), 'left alone'),
            'a push by someone else': (lambda gh, run: run.update(actor={'login': 'someone'}), 'not a trusted actor'),
        }
        for name, (change, said) in cases.items():
            with self.subTest(name):
                gh, run = self.lost_release()
                change(gh, gh.runs[run['id']])
                got, writes, log = self.hosted_rescue(gh, gh.runs[run['id']])
                self.assertEqual((got, writes), (0, []))
                self.assertIn(said, log)

    def test_the_mac_dispatcher_starts_a_runner_for_a_manual_release_only(self):
        fake = FakeLauncher(MAC['name'])
        hosts = {MAC['name']: ff.Host(MAC, run=fake.run)}
        gh = FakeGitHub()
        gh.add(a_run(5, event='workflow_dispatch', path=RELEASE), a_job(11, mac_labels('mac_build')))
        gh.add(a_run(6, event='workflow_dispatch', path=RELEASE, branch='fork/x'),
               a_job(12, mac_labels('mac_build', nonce='1' * 16)))
        gh.add(a_run(7), a_job(13, mac_labels('mac_build', nonce='2' * 16)))   # fork-tests naming the Mac's labels
        _, log = quiet(ff.dispatch_pass, CFG, gh, hosts, ff.new_state(), now=lambda: T0)
        self.assertIn('not of a trusted branch', log)
        self.assertIn('serves .github/workflows/fork-release.yml only', log)
        self.assertEqual([n for n, _ in fake.started], [f'{MAC["label"]}-11'])
        self.assertEqual(fake.fits_asked, [CFG['release']['jobs'][0]['memory_mb']])

    def test_the_mac_dispatcher_starts_a_runner_for_the_rescues_re_run_of_a_push_and_never_a_pull_request(self):
        fake = FakeLauncher(MAC['name'])
        hosts = {MAC['name']: ff.Host(MAC, run=fake.run)}
        gh = FakeGitHub()
        gh.add(a_run(5, path=RELEASE, attempt=2, triggering=ff.RESCUER),
               a_job(11, mac_labels('mac_build', attempt=2)))
        gh.add(a_run(6, event='pull_request', path=RELEASE, branch='fork/x', prs=(7,)),
               a_job(12, mac_labels('mac_build', nonce='1' * 16)))
        gh.own_pr()
        _, log = quiet(ff.dispatch_pass, CFG, gh, hosts, ff.new_state(), now=lambda: T0)
        self.assertIn("a 'pull_request' run of the release workflow", log)
        self.assertEqual([n for n, _ in fake.started], [f'{MAC["label"]}-11'])


def a_release(tag='v0.1.9-fork.2', mac='0.1.9-fork.1', feed=True, extra=()):
    """GitHub's latest release: its server archive, the macOS files of version mac, its feed and SHA256SUMS."""
    names = [f't3-{tag[1:]}-linux-x64.tar.gz', 'SHA256SUMS', *extra] + (['latest-mac.yml'] if feed else [])
    names += [f'T3-Code-{mac}-arm64.{k}' for k in ('zip', 'dmg', 'zip.blockmap', 'dmg.blockmap')]
    return {'tag_name': tag, 'target_commitish': SHA, 'assets': [{'name': n, 'state': 'uploaded'} for n in names]}


FOLLOW = CFG['upstream_sync']['workflow']


def landing_beacon(free=1, at=T0, **more):
    """The heartbeat of a dispatcher that knows the landing rule."""
    return json.dumps({'at': at, 'free': free, 'landing': 1, **more})


@unittest.skipUnless(shutil.which('git', path='/usr/bin:/bin'), 'git in /usr/bin or /bin')
class Landing(unittest.TestCase):
    """The macOS jobs of an upstream landing on the owner's Mac (owner decision 2026-12-26, #2780): only when main's own
    approval list, read at that moment, approves the prepared series. The Mac has no containment, so route, the
    dispatcher and the gate each refuse on their own, with the real git against a local repository."""

    @classmethod
    def setUpClass(cls):
        cls.top = tempfile.mkdtemp()
        cls.addClassCleanup(remove_tree, cls.top)
        cls.remote = os.path.join(cls.top, 'srv', REPO + '.git')
        cls.work = os.path.join(cls.top, 'work')
        cls.git('init', '-q', '--bare', cls.remote)
        cls.git('-C', cls.remote, 'config', 'uploadpack.allowFilter', 'true')
        cls.git('-C', cls.remote, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
        cls.git('init', '-q', '-b', 'main', cls.work)
        cls.old = cls.commit('main')
        cls.git('-C', cls.work, 'checkout', '-q', '-b', 'series')
        cls.series = cls.commit('the prepared series')
        cls.fix = cls.commit('a fix on top')
        cls.candidate = cls.commit('a commit main gained')
        cls.git('-C', cls.work, 'checkout', '-q', '--detach', cls.old)
        cls.other = cls.commit('another series')
        cls.git('-C', cls.work, 'checkout', '-q', '--detach', cls.series)
        cls.git('-C', cls.work, 'merge', '-q', '--no-ff', '-m', 'a merge', cls.other)
        cls.merged = cls.git('-C', cls.work, 'rev-parse', 'HEAD')
        cls.line = f'{cls.series} {cls.old} branch=follow/x the review read it'

    @classmethod
    def git(cls, *a):
        return subprocess.run(['git', *a], env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()

    @classmethod
    def commit(cls, message, approvals=None):
        if approvals is not None:
            path = os.path.join(cls.work, CFG['upstream_sync']['approvals'])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(approvals)
            cls.git('-C', cls.work, 'add', '-A')
        cls.git('-C', cls.work, 'commit', '-q', '--allow-empty', '-m', message)
        return cls.git('-C', cls.work, 'rev-parse', 'HEAD')

    def setUp(self):
        self.publish(self.line)
        self.push(CFG['upstream_sync']['candidate'], self.candidate)
        self.enterContext(unittest.mock.patch.object(ff, 'SYNC_REMOTE', f'file://{self.top}/srv/{{}}.git'))

    def push(self, branch, sha):
        self.git('-C', self.work, 'push', '-q', '-f', self.remote, f'{sha}:refs/heads/{branch}')

    def publish(self, *lines, branch='main', base=None):
        """`branch` of the repository now holds this approval list (no line: no such file), on top of `base`."""
        self.git('-C', self.work, 'checkout', '-q', '-f', '--detach', base or self.old)
        self.push(branch, self.commit('the list', '# comment\n' + ''.join(f'{x}\n' for x in lines)) if lines
                  else base or self.old)

    def follow_env(self, **over):
        return env(**{'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_REF': f'{REPO}/{FOLLOW}@refs/heads/main',
                      **over})

    def event(self, branch='follow/x', sha=None):
        return dict(PUSH, inputs={'series_ref': branch, 'series_sha': sha or self.series})

    def route(self, event=None, beat=None, built=None, live=None, **over):
        e = self.follow_env(**{MAC['beacon']: beat or landing_beacon(), 'RELEASE_SHA': built or self.candidate, **over})
        return quiet(ff.route_release, CFG, e, event or self.event(), now=lambda: T0, nonce=NONCE, live=live)

    def dispatched(self, branch='follow/x', sha=None, title=None, labels_of=mac_labels, **run):
        gh, mac = FakeGitHub(), FakeLauncher(MAC['name'])
        gh.add(dict(a_run(**{'event': 'workflow_dispatch', 'path': FOLLOW, **run}),
                    display_title=title or f'Landing {sha or self.series} of {branch}'),
               a_job(11, labels_of('mac_build'), name='Release / Desktop macOS arm64 / Build macOS arm64'))
        _, log = quiet(ff.dispatch_pass, CFG, gh, {MAC['name']: ff.Host(MAC, run=mac.run)}, ff.new_state(), now=lambda: T0)
        self.assertEqual(json.loads(gh.variables[MAC['beacon']]).get('landing'), 1)
        return bool(mac.started), log

    def gated(self, event=None, runner=f'{MAC["label"]}-11', **over):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'event.json')
            with open(path, 'w') as f:
                json.dump(event or self.event(), f)
            e = self.follow_env(GITHUB_EVENT_PATH=path, FORK_FLEET_RUN='5', FORK_FLEET_ATTEMPT='1', RUNNER_NAME=runner, **over)
            stops = []
            got, log = quiet(ff.gate, CFG, e, stop=lambda why: stops.append(why) or 1)
        return got == 0, log + ' '.join(stops)

    def doors(self, branch='follow/x', sha=None, built=None):
        """Does each door, asked alone, let this landing on the Mac?"""
        return {'route': bool(self.route(self.event(branch, sha), built=built)[0]),
                'dispatcher': self.dispatched(branch, sha)[0], 'gate': self.gated(self.event(branch, sha))[0]}

    ALL, NONE = dict.fromkeys(('route', 'dispatcher', 'gate'), True), dict.fromkeys(('route', 'dispatcher', 'gate'), False)

    def test_every_door_lets_an_approved_landing_in(self):
        self.assertEqual(self.doors(), self.ALL)
        self.assertEqual(self.route()[0], {k: mac_labels(k) for k in RELEASE_KEYS})
        self.assertEqual(self.doors(sha=self.fix), self.ALL)   # a plain fix on the approved head needs no new line

    def test_each_door_alone_refuses_a_landing_main_does_not_approve(self):
        cases = {
            'no line for it': [f'{self.other} {self.old} branch=follow/y'],
            'withdrawn by a comment (a re-run after the approval changed)': ['# ' + self.line],
            'no list at all': [],
            'a malformed line': [self.line, f'{self.series[:12]} {self.old} short'],
            'two lines with different series commits': [self.line, f'{self.series} {self.other} again'],
            'a series commit main does not have': [f'{self.series} {self.other} branch=follow/x'],
        }
        for name, lines in cases.items():
            with self.subTest(name):
                self.publish(*lines)
                self.assertEqual(self.doors(), self.NONE)

    def test_only_mains_own_list_counts(self):
        """A pull request, the series and the candidate may each carry a list that approves the series: none is read."""
        self.publish()
        self.publish(self.line, branch='a-pull-request')
        self.publish(f'{self.series} {self.old} branch=follow/x', branch=CFG['upstream_sync']['candidate'], base=self.fix)
        listed = self.git('-C', self.remote, 'rev-parse', 'refs/heads/' + CFG['upstream_sync']['candidate'])
        self.assertEqual(self.doors(built=listed), self.NONE)

    def test_another_commit_never_rides_on_the_approval(self):
        self.assertEqual(self.doors(sha=self.other), self.NONE)   # a manual run with another series_sha
        self.assertEqual(self.doors(branch='follow/y', sha=self.fix), self.NONE)   # the line approves its branch only
        for name, built in {'another commit': self.other, 'a merge on top': self.merged}.items():
            with self.subTest(name):
                self.push(CFG['upstream_sync']['candidate'], built)
                self.assertEqual(self.doors(built=built), self.NONE)
        # A series that landed: the sync skips it and rebases onto new upstream code nobody read.
        self.push(CFG['upstream_sync']['candidate'], self.candidate)
        self.publish(self.line, base=self.candidate)
        self.assertEqual(self.doors(), self.NONE)

    def test_any_doubt_is_a_refusal(self):
        self.assertEqual(self.route(RELEASE_SHA='')[0], {})   # preflight named no commit
        self.git('-C', self.remote, 'update-ref', '-d', 'refs/heads/' + CFG['upstream_sync']['candidate'])
        self.assertEqual(self.doors(), {'route': True, 'dispatcher': False, 'gate': False})
        with unittest.mock.patch.object(ff, 'SYNC_REMOTE', f'file://{self.top}/gone/{{}}.git'):
            self.assertEqual(self.doors(), self.NONE)
        with unittest.mock.patch.object(ff.subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', 90)):
            self.assertIn('cannot be told', ff.landing_refused(CFG, ('follow/x', self.series), run=ff.subprocess.run))

    def test_only_a_manual_landing_of_main_by_the_owner(self):
        plain = dict(PUSH, inputs={'series_ref': '', 'series_sha': ''})
        cases = {'the daily run': (dict(GITHUB_EVENT_NAME='schedule'), PUSH, dict(event='schedule')),
                 'a manual run with no series': ({}, plain, dict(title='Fork follow upstream')),
                 'another branch\'s workflow': (dict(GITHUB_REF='refs/heads/x', GITHUB_WORKFLOW_REF=f'{REPO}/{FOLLOW}@refs/heads/x'),
                                                None, dict(branch='follow/x', run_branch='x')),
                 'a stranger\'s run': (dict(GITHUB_ACTOR='someone'), None, dict(actor='someone')),
                 'the rescue\'s re-run': (dict(GITHUB_TRIGGERING_ACTOR=ff.RESCUER), None, dict(triggering=ff.RESCUER))}
        for name, (over, event, run) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.route(event, **over)[0], {})
                self.assertFalse(self.gated(event, **over)[0])
                facts = {k: v for k, v in run.items() if k not in ('title', 'run_branch', 'branch')}
                gh_run = dict(a_run(**{'event': 'workflow_dispatch', 'path': FOLLOW, 'branch': run.get('run_branch', 'main'),
                                       **facts}), display_title=run.get('title', f'Landing {self.series} of follow/x'))
                self.assertIsNotNone(ff.run_refused(CFG, FakeGitHub(), gh_run, landing=True))

    def test_no_other_pool_ever_takes_a_job_of_the_sync(self):
        for name, pool in POOLS.items():
            with self.subTest(name):
                self.assertFalse(self.gated(runner=f'{pool["label"]}-11')[0])
        self.assertIsNotNone(ff.refused(CFG, self.follow_env(), self.event()))   # fork-tests' route
        self.assertIsNotNone(ff.run_refused(CFG, FakeGitHub(), dict(   # the dispatcher for another pool, the sweep
            a_run(event='workflow_dispatch', path=FOLLOW), display_title=f'Landing {self.series} of follow/x')))

    def test_a_landing_is_hosted_when_the_mac_cannot_take_it(self):
        old = T0 - CFG['beacon_fresh_seconds'] - 1
        for name, kw in {'no slot': dict(beat=landing_beacon(0, why='memory short')), 'an old report': dict(beat=landing_beacon(at=old)),
                         'an old report, fresh when preflight began': dict(beat=landing_beacon(at=old), FLEET_VARS_AT=str(old + 5)),
                         'GitHub did not answer': dict(beat=landing_beacon(at=old), live=lambda: None),
                         'an empty report': dict(beat=landing_beacon(at=old), live=lambda: ''),
                         'an unreadable report': dict(beat='{'),
                         'a dispatcher older than the rule': dict(beat=beacon(1)),
                         'a Mac whose kit is behind': dict(beat=landing_beacon(kit='kit c95bc5ddd81a: HTTP Error 429')),
                         'the setting is github': dict(FLEET_MODE='github')}.items():
            with self.subTest(name):
                self.assertEqual(self.route(**kw)[0], {})   # hosted at once: never None (no macOS), never a wait

    def rescue(self, *jobs, **run):
        gh = FakeGitHub()
        gh.add(dict(a_run(**{'event': 'workflow_dispatch', 'path': FOLLOW, 'status': 'completed', 'conclusion': 'failure',
                             **run}), display_title=f'Landing {self.series} of follow/x'), *jobs)
        got, log = quiet(ff.rescue_release, CFG, {'RELEASE_RUN_ID': '5'}, gh, now=lambda: T0)
        self.assertEqual(got, 0)
        return gh.writes(), log

    def test_a_landing_the_mac_did_not_finish_runs_once_more(self):
        done = dict(status='completed', completed=T0 + 200)
        slept = a_job(11, mac_labels('mac_build'), conclusion='cancelled', **done)
        failed = a_job(11, mac_labels('mac_build'), runner='r', conclusion='failure', **done)
        after = [a_job(12, [HOSTED], conclusion='failure', name=f'Release / {x}', **done) for x in ff.AFTER_MAC_JOBS]
        after.append(a_job(14, [HOSTED], conclusion='failure', name='Report', **done))
        red = a_job(15, [HOSTED], conclusion='failure', name='Release / Tests / Test (1)', **done)
        again = [('POST', 'actions/runs/5/rerun')]   # the whole run: its failed jobs alone would not move main
        self.assertEqual(self.rescue(slept, *after, conclusion='cancelled')[0], again)
        self.assertEqual(self.rescue(failed, *after)[0], again)
        published = a_job(16, [HOSTED], conclusion='success', name='Release / Publish release', **done)
        hosted = a_job(11, ['macos-26'], conclusion='cancelled', **done)
        for name, (jobs, run) in {
                'another red': ((failed, red), {}), 'its own re-run': ((failed,), dict(attempt=2, triggering=ff.RESCUER)),
                'the owner cancelled it': ((dict(failed, conclusion='cancelled'),), dict(conclusion='cancelled')),
                'the Mac had no part': ((hosted,), {}), 'it published': ((failed, published), {})}.items():
            with self.subTest(name):
                self.assertEqual(self.rescue(*jobs, **run)[0], [])
        self.publish('# ' + self.line)
        self.assertEqual(self.rescue(failed)[0], [])   # the approval was withdrawn meanwhile


class LiveReport(unittest.TestCase):
    """The Mac's report read at the moment of routing (#2780 S2): a run's vars are fixed when it is created. Landing run
    51876286663: the report was 5 s old when the run was created, 215 s when preflight began, 361 s when route ran."""

    def read(self, titles, trouble=None):
        calls, clock = [], [T0]

        class GH:
            def call(self, path, method='GET', data=None):
                calls.append((method, path, data))
                if trouble:
                    raise trouble
                return {} if method == 'POST' else {'workflow_runs': [{'display_title': x} for x in (titles.pop(0) if titles else [])]}
        got, log = quiet(ff.live_beacon, CFG, GH(), now=lambda: clock[0],
                         sleep=lambda s: clock.__setitem__(0, clock[0] + s), nonce=NONCE)
        return got, calls, clock[0] - T0, log

    def test_it_is_the_title_of_a_run_started_for_it(self):
        got, calls, _, _ = self.read([['Fork fleet sweep', 'Mac report ffff: x'], [f'Mac report {NONCE}: {beacon(1)}']])
        self.assertEqual(got, beacon(1))
        self.assertEqual(calls[0], ('POST', 'actions/workflows/fork-fleet.yml/dispatches',
                                    {'ref': 'main', 'inputs': {'report_for': NONCE}}))
        self.assertEqual(self.read([[f'Mac report {NONCE}:']])[0], '')   # the variable is gone

    def test_no_answer_is_bounded_and_said(self):
        got, _, waited, log = self.read([])
        self.assertIsNone(got)
        self.assertLessEqual(waited, ff.REPORT_WAIT + 3)
        self.assertIn('could not be read fresh', log)
        self.assertIsNone(self.read([], trouble=http_error(403))[0])

    def test_route_asks_only_when_its_own_copy_is_too_old(self):
        def route(at, live):
            asked = []
            e = release_env(RELEASE_SHA=SHA, **{MAC['beacon']: beacon(1, at=at)})
            got, _ = quiet(ff.route_release, CFG, e, PUSH, now=lambda: T0, nonce=NONCE, release_check=lambda c, s: None,
                           live=lambda: asked.append(1) or live)
            return got, len(asked)
        mac, old = {k: mac_labels(k) for k in RELEASE_KEYS}, T0 - CFG['beacon_fresh_seconds'] - 1
        self.assertEqual(route(T0 - 5, None), (mac, 0))
        self.assertEqual(route(old, beacon(1, at=T0 - 20)), (mac, 1))
        self.assertEqual(route(old, beacon(0)), ({}, 1))
        self.assertEqual(route(old, beacon(1, at=old)), ({}, 1))   # the dispatcher is down: known, so GitHub-hosted
        self.assertEqual(route(old, None), (None, 1))              # not known: left to a follow-up, as before


class MacosFollow(unittest.TestCase):
    """fork-fleet.yml's macOS follow-up (#2699): a release published without its macOS gets it from a fresh run of
    fork-release.yml, one at a time, a limited number of times, each started by an event (#2713)."""

    def follow(self, latest, *runs, at=T0, env=None):
        gh = FakeGitHub()
        gh.latest = latest
        for r in runs:
            gh.add(r)
        got, log = quiet(ff.macos_follow, CFG, env or {}, gh, now=lambda: at)
        return got, gh.writes(), [d for m, _, d in gh.calls if m == 'POST'], log

    def a_try(self, rid, status='completed', ended=T0 - 3600, tag='v0.1.9-fork.2'):
        return dict(a_run(rid, event='workflow_dispatch', path=RELEASE, actor=ff.RESCUER, status=status,
                          conclusion='failure' if status == 'completed' else None),
                    display_title=f'macOS for {tag}', updated_at=iso(ended))

    def test_a_whole_release_needs_no_follow_up(self):
        got, writes, _, log = self.follow(a_release(mac='0.1.9-fork.2'))
        self.assertEqual((got, writes), (0, []))
        self.assertIn('whole', log)

    def test_a_release_without_its_own_macos_gets_a_follow_up_of_its_commit(self):
        """A carried macOS part, a feed lost inside its swap (latest-mac.yml gone, latest-mac.yml.new waiting) and
        carried files a swap has not cleared each start one, dispatched on main with the tag's commit."""
        want = [{'ref': 'main', 'inputs': {'ref': SHA, 'macos_for': 'v0.1.9-fork.2'}}]
        own = [f'T3-Code-0.1.9-fork.2-arm64.{k}' for k in ('zip', 'dmg')]
        cases = {'it carries an earlier release\'s macOS': a_release(),
                 'a stop inside the swap left no feed': a_release(mac='0.1.9-fork.2', feed=False,
                                                                  extra=['latest-mac.yml.new']),
                 'the carried files are left': a_release(extra=own)}
        for name, latest in cases.items():
            with self.subTest(name):
                got, writes, sent, _ = self.follow(latest)
                self.assertEqual((got, writes, sent),
                                 (0, [('POST', 'actions/workflows/fork-release.yml/dispatches')], want))

    def test_one_follow_up_at_a_time_the_next_when_the_last_ended_and_a_limit_in_all(self):
        """No pause (#2713): a follow-up that just ended starts the next at once; another tag's runs do not count."""
        tries = CFG['release']['follow_tries']
        cases = {'one is running': [self.a_try(1, status='in_progress')],
                 'the limit is reached': [self.a_try(i) for i in range(1, tries + 1)]}
        for name, runs in cases.items():
            with self.subTest(name):
                got, writes, _, log = self.follow(a_release(), *runs)
                self.assertEqual((got, writes), (0, []))
        _, _, _, log = self.follow(a_release(), *cases['the limit is reached'])
        self.assertIn('::warning::', log)
        got, writes, _, _ = self.follow(a_release(), self.a_try(1, ended=T0 - 5),
                                        *[self.a_try(i, tag='v0.1.9-fork.1') for i in range(2, tries + 2)])
        self.assertEqual(writes, [('POST', 'actions/workflows/fork-release.yml/dispatches')])

    def test_a_pass_from_a_follow_ups_end_waits_for_that_run_to_complete(self):
        """fork-release.yml's follow_up_end dispatches the pass from inside its run: the pass waits for the run to be
        marked completed before it reads it as ended, and ends red (no write) if it never is."""
        gh = FakeGitHub()
        gh.latest = a_release()
        run = gh.add(self.a_try(1, status='in_progress'))
        clock = [T0]

        def sleep(s):
            clock[0] += s
            run.update(status='completed', conclusion='failure')

        got, _ = quiet(ff.macos_follow, CFG, {'FOLLOW_AFTER_RUN': '1'}, gh, now=lambda: clock[0], sleep=sleep)
        self.assertEqual((got, gh.writes()), (0, [('POST', 'actions/workflows/fork-release.yml/dispatches')]))
        gh = FakeGitHub()
        gh.latest = a_release()
        gh.add(self.a_try(1, status='in_progress'))
        clock = [T0]
        got, log = quiet(ff.macos_follow, CFG, {'FOLLOW_AFTER_RUN': '1'}, gh, now=lambda: clock[0],
                         sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertEqual((got, gh.writes()), (1, []))
        self.assertIn('still in_progress', log)

    def test_a_follow_up_the_mac_did_not_take_is_re_run_hosted_once(self):
        """Run 51510382312: a follow-up's macOS build waited for the Mac until its watch cancelled the run, and as
        GitHub sends no workflow_run when a run made with a workflow's token ends, no rescue came. The next pass
        re-runs its failed jobs GitHub-hosted; its attempt 2, a red off the pool and a short wait (a person's
        cancel) are not re-run: the next follow-up starts instead."""
        bound = CFG['release']['stuck_seconds']

        def lost(attempt=1, waited=bound + 27, *others):
            run = dict(self.a_try(1, ended=T0 - 60), conclusion='cancelled', run_attempt=attempt)
            build = a_job(11, mac_labels('mac_build', attempt=attempt), status='completed', conclusion='cancelled',
                          created=T0 - 300, completed=T0 - 300 + waited, name='Desktop macOS arm64 / Build macOS arm64')
            gh = FakeGitHub()
            gh.latest = a_release()
            gh.add(run, build, *others)
            got, log = quiet(ff.macos_follow, CFG, {}, gh, now=lambda: T0)
            return got, gh.writes(), log

        got, writes, log = lost()
        self.assertEqual((got, writes), (0, [('POST', 'actions/runs/1/rerun-failed-jobs')]))
        self.assertIn('re-run GitHub-hosted', log)
        red = a_job(12, ['ubuntu-24.04'], status='completed', conclusion='failure', runner='GitHub Actions 2',
                    name='Build JS bundle')
        cases = {'its attempt 2': lost(2), 'a red off the pool': lost(1, bound + 27, red),
                 'a person cancelled it before the bound': lost(1, bound - 60)}
        for name, (got, writes, log) in cases.items():
            with self.subTest(name):
                self.assertEqual((got, writes), (0, [('POST', 'actions/workflows/fork-release.yml/dispatches')]))


class WorkerAboveMac(unittest.TestCase):
    def test_macos_reads_each_parent_from_ps(self):
        table = {40: ('python3', 30), 30: ('bash', 20), 20: ('Runner.Worker', 10), 10: ('Runner.Listener', 1)}
        self.assertEqual(ff.worker_above(40, proc='/no-such-proc', parent=table.get), 20)
        self.assertIsNone(ff.worker_above(30, proc='/no-such-proc', parent={30: ('bash', 1)}.get))
        self.assertIsNone(ff.worker_above(30, proc='/no-such-proc', parent={}.get))

    def test_ps_parent_reads_a_full_path_command(self):
        def ps(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, '  20 /Users/x/runner/bin/Runner.Worker\n', '')
        self.assertEqual(ff.ps_parent(30, run=ps), ('Runner.Worker', 20))


class FakeAPI:
    """GitHub's REST API for GitHub.call: url -> (etag, body). It answers a GET whose If-None-Match is the URL's
    ETag with a 304, as GitHub does, and records each request's ETag."""

    def __init__(self):
        self.answers, self.asked = {}, []

    def urlopen(self, req, timeout=None):
        etag, body = self.answers[req.full_url]
        sent = req.get_header('If-none-match')
        self.asked.append((req.full_url, sent))
        if sent == etag:
            raise urllib.error.HTTPError(req.full_url, 304, 'Not Modified', None, None)
        reply = unittest.mock.MagicMock()
        reply.__enter__.return_value = reply
        reply.read.return_value = json.dumps(body).encode()
        reply.status = 200
        reply.headers = {'ETag': etag, 'x-ratelimit-remaining': '4200'}
        return reply


class GitHubETags(unittest.TestCase):
    """#2724: the dispatchers ask with ETags, from a cache every dispatcher on the host shares, so an unchanged
    answer (a 304) does not count against the owner's hourly limit, and log the calls that do count."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.api = FakeAPI()
        patcher = unittest.mock.patch.object(ff.urllib.request, 'urlopen', side_effect=self.api.urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = f'{ff.API}/repos/{REPO}/actions/runs?status=queued'

    def a_dispatcher(self):
        tally = ff.Tally(T0)
        return ff.GitHub('tok', REPO, cache=ff.ETagCache(os.path.join(self.dir, 'github-cache')), tally=tally), tally

    def test_journal_counts_each_reply_without_urls_or_credentials_and_can_be_offline(self):
        self.api.answers[self.url] = ('W/"private"', {'workflow_runs': []})
        clock = [float(T0)]
        summary = ff.Summary304(now=lambda: clock[0])
        tally = ff.Tally(T0)
        gh = ff.GitHub(
            'tok',
            REPO,
            cache=ff.ETagCache(os.path.join(self.dir, 'github-cache')),
            tally=tally,
            summary_304=summary,
            now=lambda: clock[0],
        )
        with (
            unittest.mock.patch.dict(os.environ, JOURNAL_STREAM='service'),
            unittest.mock.patch.object(ff.socket, 'socket') as sock,
        ):
            send = sock.return_value.__enter__.return_value.sendto
            gh.call('actions/runs?status=queued')
            gh.call('actions/runs?status=queued')
            gh.call('actions/runs?status=queued')
            # Charged 200 logged immediately; cached 304s buffered until 5 min elapse or flush
            rows = [json.loads(c.args[0].split(b': ', 1)[1]) for c in send.call_args_list]
            self.assertEqual([r['status'] for r in rows], [200])
            self.assertEqual(rows[0]['remaining'], 4200)
            self.assertEqual(set(rows[0]), {'t', 'k', 'u', 'route', 'status', 'remaining'})
            self.assertEqual(rows[0]['route'], 'actions/runs')
            # Still inside the 5-min window: flush(force=False) emits nothing
            clock[0] += ff.SUMMARY_304_EVERY - 1
            self.assertFalse(summary.flush(force=False))
            self.assertEqual(len(send.call_args_list), 1)
            # At 5 min: one summary line with count per caller and per route
            clock[0] += 1
            self.assertTrue(summary.flush(force=False))
            rows = [json.loads(c.args[0].split(b': ', 1)[1]) for c in send.call_args_list]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]['k'], 'rest-304-summary')
            self.assertEqual(rows[1]['status'], 304)
            self.assertEqual(rows[1]['total'], 2)
            self.assertEqual(rows[1]['callers'], {'fleet': 2})
            self.assertEqual(rows[1]['entries'], [{'u': 'fleet', 'route': 'actions/runs', 'count': 2}])
            # Second flush with no new 304s emits nothing
            self.assertFalse(summary.flush(force=True))
            self.assertEqual(len(send.call_args_list), 2)
            # An error keeps its own line immediately
            with unittest.mock.patch.object(
                ff.urllib.request,
                'urlopen',
                side_effect=urllib.error.HTTPError(self.url, 502, 'bad', {}, None),
            ):
                with self.assertRaises(urllib.error.HTTPError):
                    gh.call('actions/runs?status=queued')
            rows = [json.loads(c.args[0].split(b': ', 1)[1]) for c in send.call_args_list]
            self.assertEqual(rows[-1]['k'], 'rest')
            self.assertEqual(rows[-1]['status'], 502)
            # Offline journal cannot block cached 304 calls or forced flush
            send.side_effect = OSError('offline')
            self.assertEqual(gh.call('actions/runs?status=queued'), {'workflow_runs': []})
            summary.flush(force=True)
            self.assertEqual((tally.counted, tally.free), (2, 3))
            with unittest.mock.patch.object(ff, 'journal_response') as reported, unittest.mock.patch.object(
                ff.urllib.request, 'urlopen'
            ) as request:
                request.return_value.__enter__.return_value.read.return_value = b''
                ff.set_variable(gh, 'BEACON', '{}')
                self.assertEqual(reported.call_args.args[2], 'heartbeat')

    def test_summary_304_groups_multiple_callers_and_flushes_on_stop(self):
        clock = [float(T0)]
        summary = ff.Summary304(now=lambda: clock[0])
        with (
            unittest.mock.patch.dict(os.environ, JOURNAL_STREAM='service'),
            unittest.mock.patch.object(ff.socket, 'socket') as sock,
        ):
            send = sock.return_value.__enter__.return_value.sendto
            hdr = {'x-ratelimit-resource': 'core', 'x-ratelimit-reset': '1700003600'}
            summary.record('vm', 'actions/runs', hdr)
            summary.record('vm', 'actions/runs', hdr)
            summary.record('mac', 'actions/jobs', hdr)
            self.assertEqual(send.call_count, 0)
            # Clock rollback flushes pending summary instead of hanging forever
            clock[0] -= 5
            self.assertTrue(summary.flush(force=False))
            self.assertEqual(send.call_count, 1)
            row = json.loads(send.call_args.args[0].split(b': ', 1)[1])
            self.assertEqual(row['total'], 3)
            self.assertEqual(row['callers'], {'mac': 1, 'vm': 2})
            self.assertEqual(
                row['entries'],
                [
                    {'u': 'mac', 'route': 'actions/jobs', 'resource': 'core', 'reset': 1700003600, 'count': 1},
                    {'u': 'vm', 'route': 'actions/runs', 'resource': 'core', 'reset': 1700003600, 'count': 2},
                ],
            )

    def test_cmd_dispatch_flushes_pending_304_summary_on_stop(self):
        self.api.answers[self.url] = ('W/"p1"', {'workflow_runs': []})
        cfg_path = os.path.join(self.dir, 'cfg.json')
        tok_path = os.path.join(self.dir, 'tok')
        lock_dir = os.path.join(self.dir, 'locks')
        with open(cfg_path, 'w') as f:
            json.dump(CFG, f)
        with open(tok_path, 'w') as f:
            f.write('tok\n')
        os.chmod(tok_path, 0o600)
        args = ff.argparse.Namespace(config=cfg_path, pool=[WAITING], token_file=tok_path, lock_dir=lock_dir, once=False)
        # Seed cache so dispatch gets a cached 304, then stop on SIGTERM during sleep
        cache = ff.ETagCache(os.path.join(lock_dir, 'github-cache'))
        cache.put(self.url, 'W/"p1"', b'{"workflow_runs": []}')
        with (
            unittest.mock.patch.dict(os.environ, JOURNAL_STREAM='service'),
            unittest.mock.patch.object(ff.socket, 'socket') as sock,
            unittest.mock.patch.object(ff, 'dispatch_pass', side_effect=lambda cfg, gh, hosts, state: gh.call('actions/runs?status=queued')),
        ):
            send = sock.return_value.__enter__.return_value.sendto
            with self.assertRaises(SystemExit):
                ff.cmd_dispatch(CFG, args, sleep=lambda _: os.kill(os.getpid(), ff.signal.SIGTERM), now=lambda: float(T0))
            rows = [json.loads(c.args[0].split(b': ', 1)[1]) for c in send.call_args_list]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['k'], 'rest-304-summary')
            self.assertEqual(rows[0]['total'], 1)
            self.assertEqual(rows[0]['callers'], {'fleet': 1})

    def test_an_unchanged_answer_is_free_for_every_pool_and_a_changed_one_is_read_in_full(self):
        """The vm pool's dispatcher reads the queued runs; the mac pool's (another process, the same cache) and a
        restarted one get a 304 for the same list; once it changes, the next read is a full one."""
        self.api.answers[self.url] = ('W/"a1"', {'workflow_runs': [{'id': 1}]})
        vm, vm_tally = self.a_dispatcher()
        mac, mac_tally = self.a_dispatcher()
        self.assertEqual(vm.call('actions/runs?status=queued'), {'workflow_runs': [{'id': 1}]})
        self.assertEqual(mac.call('actions/runs?status=queued'), {'workflow_runs': [{'id': 1}]})
        restarted, again = self.a_dispatcher()
        self.assertEqual(restarted.call('actions/runs?status=queued'), {'workflow_runs': [{'id': 1}]})
        self.assertEqual([(t.counted, t.free) for t in (vm_tally, mac_tally, again)], [(1, 0), (0, 1), (0, 1)])
        self.api.answers[self.url] = ('W/"b2"', {'workflow_runs': [{'id': 1}, {'id': 2}]})
        self.assertEqual(mac.call('actions/runs?status=queued'), {'workflow_runs': [{'id': 1}, {'id': 2}]})
        self.assertEqual(vm.call('actions/runs?status=queued'), {'workflow_runs': [{'id': 1}, {'id': 2}]})
        self.assertEqual([s for _, s in self.api.asked], [None, 'W/"a1"', 'W/"a1"', 'W/"a1"', 'W/"b2"'])
        self.assertEqual((mac_tally.counted, vm_tally.free), (1, 1))
        self.assertEqual([n for n in os.listdir(os.path.join(self.dir, 'github-cache')) if n.startswith('.new-')], [])

    def test_a_broken_old_or_foreign_entry_is_a_full_read_never_a_missed_job(self):
        """State question: whatever the shared cache holds (half written, corrupt, another URL's answer, no body,
        a body that does not parse, an ETag GitHub no longer has), the dispatcher gets GitHub's current list."""
        now = {'workflow_runs': [{'id': 7, 'status': 'queued'}]}
        self.api.answers[self.url] = ('W/"now"', now)
        other = f'{ff.API}/repos/{REPO}/actions/runs?status=in_progress'
        cache = ff.ETagCache(os.path.join(self.dir, 'github-cache'))
        whole = json.dumps({'url': self.url, 'etag': 'W/"now"', 'body': '{"workflow_runs": []}'})
        cases = {'half written': whole[:len(whole) // 2],
                 'not JSON': '\x00garbage',
                 'another URL\'s answer': json.dumps({'url': other, 'etag': 'W/"now"', 'body': '{}'}),
                 'no body': json.dumps({'url': self.url, 'etag': 'W/"now"'}),
                 'a body that does not parse': json.dumps({'url': self.url, 'etag': 'W/"now"', 'body': '{"wor'}),
                 'an ETag GitHub no longer has': json.dumps({'url': self.url, 'etag': 'W/"old"', 'body': '{}'})}
        for name, text in cases.items():
            with self.subTest(name):
                os.makedirs(cache.folder, exist_ok=True)
                with open(cache.path(self.url), 'w', encoding='utf-8') as f:
                    f.write(text)
                gh, tally = self.a_dispatcher()
                self.assertEqual(gh.call('actions/runs?status=queued'), now)
                self.assertEqual((tally.counted, tally.free), (1, 0))
                self.assertEqual(cache.get(self.url), ('W/"now"', json.dumps(now).encode()))   # stored whole again

    def test_a_write_that_stops_half_way_keeps_the_old_entry_whole(self):
        cache = ff.ETagCache(os.path.join(self.dir, 'github-cache'))
        cache.put(self.url, 'W/"a1"', b'{"workflow_runs": []}')
        with unittest.mock.patch.object(ff.os, 'replace', side_effect=OSError('disk full')):
            cache.put(self.url, 'W/"b2"', b'{"workflow_runs": [{"id": 2}]}')
        self.assertEqual(cache.get(self.url), ('W/"a1"', b'{"workflow_runs": []}'))
        self.assertEqual(sorted(os.listdir(cache.folder)), [os.path.basename(cache.path(self.url))])
        cache.put(self.url, None, b'{}')   # no ETag: nothing stored, the old entry stays as it is
        self.assertEqual(cache.get(self.url)[0], 'W/"a1"')

    def test_a_304_to_a_request_without_an_etag_stops_the_pass(self):
        """GitHub never sends one; if it did, there is no body to give: the pass stops and the next reads in full."""
        gh, tally = self.a_dispatcher()
        with unittest.mock.patch.object(ff.urllib.request, 'urlopen',
                                        side_effect=urllib.error.HTTPError(self.url, 304, 'Not Modified', None, None)):
            with self.assertRaises(urllib.error.HTTPError):
                gh.call('actions/runs?status=queued')
        self.assertEqual((tally.counted, tally.free), (1, 0))

    def test_the_dispatcher_says_its_counted_calls_once_an_hour_and_prunes_old_entries(self):
        cache = ff.ETagCache(os.path.join(self.dir, 'github-cache'))
        cache.put(self.url, 'W/"a1"', b'{}')
        old = cache.path(self.url)
        os.utime(old, (T0 - ff.CACHE_KEEP - 1, T0 - ff.CACHE_KEEP - 1))
        tally = ff.Tally(T0 - 3000)
        tally.counted, tally.free = 120, 900
        _, log = quiet(ff.say_calls, tally, cache, ['mac'], T0)
        self.assertEqual(log, '')
        _, log = quiet(ff.say_calls, tally, cache, ['mac'], T0 + 1200)
        self.assertIn('pool mac: 103 an hour counted against the limit, 771 an hour free (304, unchanged)', log)
        self.assertEqual((tally.counted, tally.free, tally.since), (0, 0, T0 + 1200))
        self.assertFalse(os.path.exists(old))


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.fake = {name: FakeLauncher(name) for name in POOLS}
        self.hosts = {name: ff.Host(POOLS[name], run=f.run) for name, f in self.fake.items()}
        self.state = ff.new_state()
        self.clock = [T0]
        self.log = ''

    def dispatch(self, state=None):
        _, log = quiet(ff.dispatch_pass, CFG, self.gh, self.hosts, self.state if state is None else state,
                       now=lambda: self.clock[0])
        self.log += log
        return log

    def jits(self):
        return [d for m, p, d in self.gh.calls if p == 'actions/runners/generate-jitconfig']

    def started(self, pool=WAITING):
        return [n for n, _ in self.fake[pool].started]

    def name(self, jid, pool=WAITING):
        return f'{POOLS[pool]["label"]}-{jid}'

    def test_an_idle_scan_is_shared_once_but_never_used_for_runner_decisions(self):
        with tempfile.TemporaryDirectory() as folder:
            self.gh.cache, self.gh.token = ff.ETagCache(folder), 'fake'
            self.gh.add(a_run(), a_job(10, ['ubuntu-latest']))
            self.dispatch()   # empty cache, only hosted work
            self.gh.calls.clear()
            self.clock[0] += 12
            self.dispatch(ff.new_state())   # a second dispatcher, still checks registrations
            self.assertEqual([p for _, p, _ in self.gh.calls if p.startswith('actions/') and 'variables' not in p],
                             ['actions/runners'])
            self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
            self.clock[0] += 8   # sharing did not extend the first scan
            self.dispatch()
            self.assertEqual(self.started(), [self.name(11)])
            self.gh.runners[0]['status'] = 'online'
            self.gh.jobs[5] = []
            self.dispatch()   # writes an empty scan but this runner is still registered
            self.gh.jobs[5] = [a_job(12, ['self-hosted'])]
            self.dispatch(ff.new_state())
            self.assertIn(self.name(11), self.fake[WAITING].stopped)

    def test_an_interrupted_or_broken_scan_cannot_hide_work_from_the_next_dispatcher(self):
        with tempfile.TemporaryDirectory() as folder:
            self.gh.cache, self.gh.token = ff.ETagCache(folder), 'fake'
            self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
            self.gh.trouble.append((r'GET actions/runs/5/jobs.*', http_error(502)))
            with self.assertRaises(urllib.error.HTTPError):
                self.dispatch()
            self.gh.trouble.clear()
            self.assertEqual(os.listdir(folder), [])
            self.gh.jobs[5] = []
            self.dispatch()
            with open(os.path.join(folder, os.listdir(folder)[0]), 'w') as f:
                f.write('{"empty":true,')
            self.gh.jobs[5] = [a_job(11, job_labels(WAITING, 'lint'))]
            self.dispatch(ff.new_state())
            self.assertEqual(self.started(), [self.name(11)])

    def test_a_trusted_job_gets_one_runner_made_for_it(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.dispatch()
        self.assertEqual(self.jits(), [{'name': self.name(11), 'runner_group_id': 1, 'labels': job_labels(WAITING, 'lint'),
                                        'work_folder': 'home/_work'}])
        jit = f'SklUc2VjcmV0{self.gh.runners[0]["id"]}=='
        self.assertEqual(self.fake[WAITING].started,
                         [(self.name(11), f'ACTIONS_RUNNER_INPUT_JITCONFIG={jit}\nFORK_FLEET_RUN=5\nFORK_FLEET_ATTEMPT=1\n')])
        self.assertNotIn(jit, self.log)   # the JIT config is a credential: never printed

    def test_the_owners_pull_request_and_a_re_run(self):
        self.gh.own_pr()
        self.gh.add(a_run(event='pull_request', branch='fork/x', prs=[7]), a_job(11, job_labels(FIRST, 'lint')))
        self.gh.add(a_run(6, attempt=2), a_job(12, job_labels(WAITING, 'build', attempt=2)))
        self.dispatch()
        self.assertEqual(self.started(FIRST), [self.name(11, FIRST)])
        self.assertEqual(self.fake[WAITING].started[0][1].splitlines()[1:], ['FORK_FLEET_RUN=6', 'FORK_FLEET_ATTEMPT=2'])

    def test_a_job_of_a_newer_attempt_than_the_run_read_waits_a_pass(self):
        """A re-run between the run list and the job list: a runner made for the old attempt would have its job
        refused by the gate. The next pass reads the new attempt."""
        self.gh.add(a_run(attempt=1), dict(a_job(11, job_labels(WAITING, 'lint', attempt=2)), run_attempt=2))
        self.dispatch()
        self.assertEqual((self.jits(), self.started()), ([], []))
        self.gh.runs[5]['run_attempt'] = 2
        self.dispatch()
        self.assertEqual(self.fake[WAITING].started[0][1].splitlines()[1:], ['FORK_FLEET_RUN=5', 'FORK_FLEET_ATTEMPT=2'])

    def test_untrusted_runs_get_no_runner_and_say_so_once(self):
        def fork_pr(gh):
            gh.add(a_run(event='pull_request', branch='x', head_repo='someone/t3code'), a_job(11, job_labels(WAITING, 'lint')))

        def stranger(gh):
            gh.add(a_run(actor='someone'), a_job(11, job_labels(WAITING, 'lint')))

        def sweep_rerun(gh):
            gh.add(a_run(attempt=2, triggering='github-actions[bot]'), a_job(11, job_labels(WAITING, 'lint', attempt=2)))

        def someone_elses_pr(gh):
            gh.own_pr(user='someone')
            gh.add(a_run(event='pull_request', branch='x', prs=[7]), a_job(11, job_labels(WAITING, 'lint')))

        def upstream_sync(gh):
            gh.add(a_run(sha=SYNCED), a_job(11, job_labels(WAITING, 'lint')))
        for setup in (fork_pr, stranger, sweep_rerun, someone_elses_pr, upstream_sync):
            with self.subTest(setup.__name__):
                self.setUp()
                setup(self.gh)
                self.dispatch()
                self.dispatch()
                self.assertEqual((self.jits(), self.started()), ([], []))
                self.assertEqual(self.log.count('not a trusted run'), 1)

    def test_only_the_exact_label_pair_gets_a_runner(self):
        label = POOLS[WAITING]['label']
        other = POOLS[FIRST]['label']
        for name, asked in {
            'the pool label alone': [label],
            'the pool label and self-hosted': [label, 'self-hosted'],
            'three labels': job_labels(WAITING, 'lint') + ['linux'],
            'another pool\'s run label': [label, f'{other}-lint-{NONCE}-a1'],
            'an unknown job key': [label, f'{label}-nope-{NONCE}-a1'],
            'a short nonce': [label, f'{label}-lint-0123-a1'],
            'no attempt (route\'s labels as they are)': labels(WAITING, 'lint'),
            'another attempt of the run': job_labels(WAITING, 'lint', attempt=2),
            'attempt 0': [label, f'{label}-lint-{NONCE}-a0'],
            'one label twice': [label, label],
            'self-hosted alone': ['self-hosted'],
        }.items():
            with self.subTest(name):
                self.setUp()
                self.gh.add(a_run(), a_job(11, asked))
                self.dispatch()
                self.assertEqual((self.jits(), self.started()), ([], []))

    def test_no_runner_while_another_runs_job_could_take_it(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.gh.add(a_run(6, actor='someone'), a_job(21, ['Self-Hosted', 'LINUX']))
        self.dispatch()
        self.dispatch()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.log.count('could take its runner'), 1)
        self.gh.jobs[6] = [a_job(21, ['Self-Hosted', 'LINUX'], status='completed', conclusion='cancelled')]
        self.dispatch()
        self.assertEqual(self.started(), [self.name(11)])

    def test_jobs_of_one_run_and_hosted_jobs_are_no_rivals(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')), a_job(12, job_labels(WAITING, 'build')), a_job(13, [HOSTED]))
        self.dispatch()
        self.assertEqual(self.started(), [self.name(11), self.name(12)])

    def test_slots(self):
        self.gh.add(a_run(), *[a_job(10 + i, job_labels(WAITING, k)) for i, k in enumerate(('lint', 'test_server-1', 'build'))])
        self.dispatch()
        self.dispatch()
        self.assertEqual(self.started(), [self.name(10), self.name(11)])
        self.assertEqual(POOLS[WAITING]['slots'], 2)

    def test_memory(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')), a_job(12, job_labels(WAITING, 'build')))
        self.fake[WAITING].memory_ok = False
        self.dispatch()
        self.dispatch()
        self.assertEqual(self.started(), [])
        self.assertEqual(len(re.findall(r'job 1[12] .* waits for \d+ MB', self.log)), 2)   # once a job, not a pass
        self.setUp()
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')), a_job(12, job_labels(WAITING, 'build')))
        self.fake[WAITING].memory_ok = lambda mb: mb <= MEMORY['lint'] + MEMORY['build'] - 1
        self.dispatch()
        self.assertEqual(self.started(), [self.name(11)])   # the second asks with the first one's memory added
        self.assertEqual(self.fake[WAITING].fits_asked[:2], [MEMORY['lint'], MEMORY['lint'] + MEMORY['build']])

    def test_a_name_taken_meanwhile_is_left_to_the_next_pass(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.gh.trouble.append(('POST actions/runners/generate-jitconfig', http_error(409)))
        self.dispatch()
        self.assertEqual(self.started(), [])
        self.gh.trouble.clear()
        self.dispatch()
        self.assertEqual(self.started(), [self.name(11)])
        self.gh.trouble.append(('POST actions/runners/generate-jitconfig', http_error(500)))
        self.gh.add(a_run(6), a_job(12, job_labels(WAITING, 'build')))
        with self.assertRaises(urllib.error.HTTPError):
            self.dispatch()

    def registration(self, jid, status='online', busy=False, pool=WAITING, key='lint', rid=None):
        self.gh.runners.append({'id': rid or 500 + jid, 'name': self.name(jid, pool), 'status': status, 'busy': busy,
                                'labels': [{'name': x} for x in ['self-hosted', 'Linux'] + job_labels(pool, key)]})

    def test_leftovers(self):
        self.registration(40, status='offline')                        # no runner behind it: deleted
        self.registration(41, status='offline')                        # its unit is starting: kept
        self.fake[WAITING].units.add(self.name(41))
        self.registration(42, busy=True)                               # running a job: kept
        self.gh.runners.append({'id': 77, 'name': 'someone-else-3', 'status': 'offline', 'busy': False, 'labels': []})
        self.dispatch()
        self.assertEqual(sorted(r['name'] for r in self.gh.runners),
                         sorted([self.name(41), self.name(42), 'someone-else-3']))
        self.assertEqual(self.fake[WAITING].stopped, [])
        self.assertEqual(self.fake[WAITING].pruned, 1)

    def test_a_registration_gone_already_is_fine(self):
        self.registration(40, status='offline')
        self.gh.trouble.append((r'DELETE actions/runners/\d+', http_error(404)))
        self.dispatch()
        self.assertIn('deleted', self.log)

    def test_an_idle_runner_whose_job_went_away_is_stopped(self):
        self.registration(40)
        self.fake[WAITING].units.add(self.name(40))
        for _ in range(CFG['dispatch']['idle_passes'] - 1):
            self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [])
        self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [self.name(40)])

    def test_an_idle_runner_another_job_could_take_is_stopped_at_once(self):
        self.registration(40)
        self.fake[WAITING].units.add(self.name(40))
        self.gh.add(a_run(6, actor='someone'), a_job(41, [POOLS[WAITING]['label']]))
        self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [self.name(40)])

    def test_an_idle_runner_under_the_pools_label_with_no_unit_here_is_left_alone(self):
        """#356: GitHub still lists the runner online but its unit is not on this host (gone after a reboot or a
        crash, or the pool's launch moved to another host without a label change). `stop` could only fail, so it is
        never tried: the pool is never down for it, the same pass runs again without a stop, and a queued job starts.
        Once GitHub marks the runner offline, its registration is deleted. This is the idle path (no queued job could
        take it, job 11 included: it is another job key); the next test is the stop-at-once path."""
        self.registration(40, key='rust')
        for _ in range(CFG['dispatch']['idle_passes']):
            self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [])
        self.assertEqual(self.state['down'], {})
        self.assertEqual(self.state['idle'], {})
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        for _ in range(4):
            self.dispatch()
        self.assertEqual((self.fake[WAITING].stopped, self.started()), ([], [self.name(11)]))
        self.assertEqual(self.state['down'], {})
        self.gh.runners[0]['status'] = 'offline'
        self.dispatch()
        self.assertNotIn(self.name(40), [r['name'] for r in self.gh.runners])

    def test_an_idle_runner_with_no_unit_here_is_not_stopped_at_once_for_a_job_that_could_take_it(self):
        """#356, #366: the same runner while a queued job of another run could be given it, which would stop a
        runner with a unit here at once. One pass only, so the idle path (idle_passes passes) plays no part."""
        self.assertGreater(CFG['dispatch']['idle_passes'], 1)
        self.registration(40)
        self.gh.add(a_run(6, actor='someone'), a_job(41, [POOLS[WAITING]['label']]))
        self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [])
        self.assertEqual(self.state['down'], {})
        self.assertEqual(self.state['idle'], {})

    def test_two_dispatchers_serving_one_pool_delete_each_others_fresh_registrations(self):
        """#366: today's behaviour, pinned so that a fix knows what it changes. Two hosts serve one pool under the
        same label: its launch moved, and the old host's dispatcher still runs. One host starts a runner for job 11;
        its registration is offline until that runner connects, and the other host has no unit for it, so its next
        pass deletes the registration. No label changed: only stopping the old host's dispatcher before the new
        host's serves the pool avoids this (fleet-route README, "Old registrations")."""
        fakes = {h: FakeLauncher(WAITING) for h in ('old', 'new')}
        states = {h: ff.new_state() for h in fakes}

        def dispatch(h):
            hosts = {WAITING: ff.Host(POOLS[WAITING], run=fakes[h].run)}
            return quiet(ff.dispatch_pass, CFG, self.gh, hosts, states[h], now=lambda: self.clock[0])[1]

        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        dispatch('old')
        self.assertEqual([n for n, _ in fakes['old'].started], [self.name(11)])
        self.assertEqual([(r['name'], r['status']) for r in self.gh.runners], [(self.name(11), 'offline')])
        log = dispatch('new')
        self.assertIn(f'{self.name(11)}: deleted a registration with no runner behind it', log)
        self.assertEqual((self.gh.runners, fakes['new'].started), ([], []))

    def test_a_failed_stop_keeps_the_idle_count_and_the_next_pass_stops_it(self):
        """#342: the stop fails (systemd trouble): the pool is down for that pass and the runner's count is kept, so
        the next pass that answers stops it at once, not idle_passes passes later."""
        self.registration(40)
        self.fake[WAITING].units.add(self.name(40))
        self.fake[WAITING].fail = 'stop'
        for _ in range(CFG['dispatch']['idle_passes']):
            self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [])
        self.assertEqual(self.state['idle'], {self.name(40): CFG['dispatch']['idle_passes']})
        self.assertIn(WAITING, self.state['down'])
        self.fake[WAITING].fail = None
        self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, [self.name(40)])
        self.assertEqual(self.state['idle'], {})

    def test_a_runner_busy_or_whose_own_job_is_queued_again_counts_its_idle_passes_from_zero(self):
        """#342: idle for idle_passes - 1 passes, then busy (or its own job queued) for one: the count starts again,
        so it is stopped only after idle_passes more idle passes."""
        for why in ('busy', 'own job queued'):
            with self.subTest(why):
                self.setUp()
                self.registration(40)
                self.fake[WAITING].units.add(self.name(40))
                passes = CFG['dispatch']['idle_passes']
                for _ in range(passes - 1):
                    self.dispatch()
                if why == 'busy':
                    self.gh.runners[0]['busy'] = True
                else:
                    job = a_job(40, job_labels(WAITING, 'lint'))
                    self.gh.add(a_run(), job)
                self.dispatch()
                self.assertEqual(self.state['idle'], {})
                if why == 'busy':
                    self.gh.runners[0]['busy'] = False
                else:
                    job['status'] = 'completed'   # cancelled before its runner took it
                for _ in range(passes - 1):
                    self.dispatch()
                self.assertEqual(self.fake[WAITING].stopped, [])
                self.dispatch()
                self.assertEqual(self.fake[WAITING].stopped, [self.name(40)])

    def test_a_runner_still_coming_up_for_its_queued_job_is_not_idle(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.dispatch()
        self.gh.runners[0]['status'] = 'online'
        for _ in range(CFG['dispatch']['idle_passes'] + 1):
            self.dispatch()
        self.assertEqual((self.fake[WAITING].stopped, self.started()), ([], [self.name(11)]))

    def test_a_restarted_dispatcher_starts_nothing_twice(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.dispatch()
        self.dispatch(ff.new_state())
        self.assertEqual((len(self.jits()), self.started()), (1, [self.name(11)]))
        self.assertEqual(len(self.gh.runners), 1)   # the starting runner's registration is kept

    def test_at_most_max_tries_runners_for_one_job(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        for _ in range(ff.MAX_TRIES + 2):
            self.dispatch()
            self.fake[WAITING].units.clear()   # its runner died before it took the job
            self.gh.runners.clear()
        self.assertEqual(len(self.started()), ff.MAX_TRIES)
        self.assertEqual(self.log.count('none took it'), 1)

    def test_a_host_that_cannot_answer_skips_only_its_pool(self):
        """s1/s2 item 3: one dispatcher for both pools; one host down leaves the other pool working."""
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.gh.add(a_run(6), a_job(12, job_labels(FIRST, 'build')))
        self.registration(40, status='offline', pool=FIRST)   # FIRST's: not touched while its host cannot answer
        self.fake[FIRST].fail = 'active'
        self.assertEqual(self.dispatch().count(f'pool {FIRST} is left alone'), 1)
        self.assertEqual((self.started(WAITING), self.started(FIRST)), ([self.name(11)], []))
        self.assertIn(self.name(40, FIRST), [r['name'] for r in self.gh.runners])
        self.assertEqual((self.fake[FIRST].pruned, self.fake[WAITING].pruned), (0, 1))
        beat = json.loads(self.gh.variables[POOLS[FIRST]['beacon']])
        self.assertEqual(beat['free'], 0)
        self.assertIn('systemctl failed', beat['why'])
        self.assertEqual(json.loads(self.gh.variables[POOLS[WAITING]['beacon']])['free'], POOLS[WAITING]['slots'] - 1)
        self.fake[FIRST].fail = None
        self.dispatch()
        self.assertEqual(self.started(FIRST), [self.name(12, FIRST)])
        self.assertNotIn(self.name(40, FIRST), [r['name'] for r in self.gh.runners])
        self.assertNotIn('why', json.loads(self.gh.variables[POOLS[FIRST]['beacon']]))

    def test_a_pool_down_for_the_same_reason_is_said_once_then_every_ten_minutes(self):
        """A desktop asleep all night: its pool's host fails every pass (20 s); the log gets a line, then one every
        DOWN_EVERY s with the count, then one when it answers again; not one per pass."""
        self.fake[FIRST].fail = 'active'
        for _ in range(5):
            self.dispatch()
            self.clock[0] += 20
        self.assertEqual(self.log.count(f'pool {FIRST} is left alone'), 1)
        self.assertNotIn('still left alone', self.log)
        self.clock[0] += ff.DOWN_EVERY
        self.assertIn(f'pool {FIRST} is still left alone (6 passes in a row)', self.dispatch())
        self.assertNotIn('still left alone', self.dispatch())
        self.fake[FIRST].fail = None
        self.assertIn(f'pool {FIRST} answers again, after 7 passes left alone', self.dispatch())
        self.fake[FIRST].fail = 'active'
        self.assertIn(f'pool {FIRST} is left alone for this pass', self.dispatch())   # a new outage: said at once

    def test_a_failed_start_skips_only_its_pool_and_is_tried_again(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')), a_job(12, job_labels(WAITING, 'build')))
        self.gh.add(a_run(6), a_job(13, job_labels(FIRST, 'build')))
        self.fake[WAITING].fail = 'start'
        log = self.dispatch()
        self.assertEqual(log.count(f'pool {WAITING} is left alone'), 1)
        self.assertEqual(len([j for j in self.jits() if j['name'].startswith(POOLS[WAITING]['label'])]), 1)
        self.assertEqual(self.started(FIRST), [self.name(13, FIRST)])
        self.assertEqual(json.loads(self.gh.variables[POOLS[WAITING]['beacon']])['free'], 0)
        self.fake[WAITING].fail = None
        self.dispatch()   # its registration (no runner behind it) is deleted, the next pass starts the job
        self.dispatch()
        self.assertEqual(sorted(self.started()), [self.name(11), self.name(12)])

    def test_github_trouble_still_stops_the_pass(self):
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.gh.trouble.append(('GET actions/runners', http_error(502)))
        with self.assertRaises(urllib.error.HTTPError):
            self.dispatch()
        self.assertEqual(self.started(), [])

    def test_an_outdated_template_starts_nothing_and_says_why(self):
        """Item 6, fail closed: a template older than the newest actions/runner release starts no runner (it would
        update itself in its copy); its leftovers are still cleaned up and the heartbeat says why."""
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.registration(40, status='offline')
        self.fake[WAITING].template = '2.329.9'
        self.dispatch()
        log = self.dispatch()
        self.assertEqual((self.jits(), self.started()), ([], []))
        self.assertEqual(self.log.count('refreshes the template'), 1)
        self.assertEqual(log, '')
        self.assertNotIn(self.name(40), [r['name'] for r in self.gh.runners])   # cleanup goes on
        self.assertEqual(self.fake[WAITING].pruned, 2)
        beat = json.loads(self.gh.variables[POOLS[WAITING]['beacon']])
        self.assertEqual(beat['free'], 0)
        self.assertIn('refreshes the template', beat['why'])
        free, why = ff.beacon_free(CFG, POOLS[WAITING], {POOLS[WAITING]['beacon']: self.gh.variables[POOLS[WAITING]['beacon']]},
                                   T0)
        self.assertEqual(free, 0)
        self.assertIn('older than the newest release 2.330.0', why)
        self.assertEqual(json.loads(self.gh.variables[POOLS[FIRST]['beacon']])['free'], POOLS[FIRST]['slots'])
        self.fake[WAITING].template = '2.330.0'
        self.dispatch()
        self.assertEqual(self.started(), [self.name(11)])

    def test_the_own_address_is_looked_up_every_pass_and_a_failed_lookup_starts_nothing(self):
        """Fix round 1 (#191, both lenses' minor 1): every pass the launcher looks this host's own public address up
        again (refresh-net blocks a new one for running jobs too). When no lookup answers, the last block stays and
        no runner starts on that pool, its leftovers are still cleaned up, it is said once, and the next pass that
        gets an answer starts the job."""
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.registration(40, status='offline')
        self.fake[WAITING].fail = 'refresh-net'
        self.dispatch()
        log = self.dispatch()
        self.assertEqual((self.jits(), self.started()), ([], []))
        self.assertEqual(self.log.count(f'until it answers (the last block stays)'), 1)
        self.assertEqual(log, '')
        self.assertNotIn(self.name(40), [r['name'] for r in self.gh.runners])   # cleanup goes on
        self.assertEqual(self.fake[WAITING].pruned, 2)
        self.assertEqual(json.loads(self.gh.variables[POOLS[WAITING]['beacon']])['free'], 0)
        self.fake[WAITING].fail = None
        self.dispatch()
        self.assertEqual(self.started(), [self.name(11)])
        self.assertEqual({n: f.refreshed for n, f in self.fake.items()}, {n: 3 for n in self.fake if n != WAITING} |
                         {WAITING: 1})   # every pass, each pool (the failed ones are not counted)
        self.fake[WAITING].fail = 'refresh-net'
        self.dispatch()
        self.assertEqual(self.log.count(f'until it answers (the last block stays)'), 2)   # a new outage: said again

    def test_the_newest_runner_release_is_read_hourly(self):
        reads = lambda: len([c for c in self.gh.calls if c[1] == '/repos/actions/runner/releases/latest'])
        self.gh.trouble.append(('GET /repos/actions/runner/releases/latest', http_error(502)))
        with self.assertRaises(urllib.error.HTTPError):
            self.dispatch()   # never read: no runner starts before the template is checked
        self.gh.trouble.clear()
        self.dispatch()
        self.clock[0] += ff.RELEASE_EVERY - 1
        self.dispatch()
        self.assertEqual(reads(), 2)
        self.clock[0] += 1
        self.gh.newest = '2.331.0'
        self.gh.trouble.append(('GET /repos/actions/runner/releases/latest', http_error(502)))
        self.dispatch()   # read failed: the last one is kept
        self.assertEqual(self.state['newest'][0], NEWEST_RUNNER)
        self.gh.trouble.clear()
        self.clock[0] += ff.RELEASE_EVERY
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.dispatch()
        self.assertEqual(self.state['newest'][0], '2.331.0')
        self.assertEqual(self.started(), [])   # the template (2.330.0) is now one release behind
        self.gh.newest = 'garbage'
        self.clock[0] += ff.RELEASE_EVERY
        self.dispatch()
        self.assertEqual(self.state['newest'][0], '2.331.0')

    def beacons(self):
        return [(m, p) for m, p, _ in self.gh.calls if 'actions/variables' in p]

    def test_heartbeats(self):
        vm, first = POOLS[WAITING]['beacon'], POOLS[FIRST]['beacon']
        self.dispatch()
        self.assertEqual(self.gh.variables, {vm: f'{{"at":{T0},"free":{POOLS[WAITING]["slots"]}}}',
                                             first: f'{{"at":{T0},"free":{POOLS[FIRST]["slots"]}}}'})
        self.assertEqual(self.beacons(), [('PATCH', f'actions/variables/{first}'), ('POST', 'actions/variables'),
                                          ('PATCH', f'actions/variables/{vm}'), ('POST', 'actions/variables')])
        self.gh.calls.clear()
        self.clock[0] += CFG['dispatch']['every_seconds']
        self.dispatch()
        self.assertEqual(self.beacons(), [])   # unchanged and recent: not written again
        self.clock[0] = T0 + CFG['dispatch']['beacon_seconds']
        self.dispatch()
        self.assertEqual(len(self.beacons()), 2)
        self.gh.calls.clear()
        self.clock[0] += 5
        self.gh.add(a_run(), *[a_job(10 + i, job_labels(WAITING, k)) for i, k in enumerate(('lint', 'test_server-1', 'build'))])
        self.dispatch()
        self.assertEqual(self.beacons(), [('PATCH', f'actions/variables/{vm}')])   # changed: written at once
        self.assertEqual(json.loads(self.gh.variables[vm])['free'], 0)   # 2 slots, 2 started, 1 more waiting

    def test_a_queued_job_not_started_yet_counts_against_the_free_slots(self):
        """Item 4: a fleet job the dispatcher holds back (here: a job of another run could take its runner) still
        needs a slot. Left out of the count, route would send one job more to this pool than it can run."""
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.gh.add(a_run(6, actor='someone'), a_job(21, ['self-hosted']))
        self.dispatch()
        self.assertEqual(self.started(), [])
        self.assertEqual(json.loads(self.gh.variables[POOLS[WAITING]['beacon']])['free'], POOLS[WAITING]['slots'] - 1)

    def test_no_free_slot_without_memory_for_the_biggest_job(self):
        self.fake[WAITING].memory_ok = lambda mb: mb < max(MEMORY[k] for k in HELD)   # the biggest it holds
        self.dispatch()
        self.assertEqual(json.loads(self.gh.variables[POOLS[WAITING]['beacon']]), {'at': T0, 'free': 0})
        # The launcher's reason, and what it says of its kit, reach the heartbeat and route says them.
        self.fake[WAITING].no, self.fake[WAITING].kit = 'on battery', 'kit c95bc5ddd81a: HTTP Error 429; again in 60 s\n'
        self.clock[0] += 5
        self.dispatch()
        beacon = POOLS[WAITING]['beacon']
        self.assertEqual(json.loads(self.gh.variables[beacon]),
                         {'at': T0 + 5, 'free': 0, 'why': 'on battery', 'kit': 'kit c95bc5ddd81a: HTTP Error 429; again in 60 s'})
        env = {beacon: self.gh.variables[beacon]}
        self.assertEqual(ff.beacon_free(CFG, POOLS[WAITING], env, T0 + 5), (0, 'its dispatcher says: on battery'))
        self.assertEqual(ff.beacon_kit(POOLS[WAITING], env), 'kit c95bc5ddd81a: HTTP Error 429; again in 60 s')

    def test_a_desk_with_room_for_one_test_job_reports_one_free_slot(self):
        """PR #1990 round 2: lint and build grew to 7372 MB; a desk counting its slots in them told route 0 with room
        for 4096 to 7371 MB, where main told 1, and got no job at all."""
        self.fake[FIRST].memory_ok = lambda mb: mb <= max(MEMORY.values()) - 1
        self.dispatch()
        self.assertEqual(json.loads(self.gh.variables[POOLS[FIRST]['beacon']])['free'], 1)

    def test_free_counts_how_many_of_the_biggest_job_fit_not_only_whether_one_does(self):
        """Fix 1: a pool with slots for 4 but memory for 2 tells route 2. Route hands a pool up to `free` jobs of a
        run; a job routed there that never fits waits until the watch cancels the run and re-runs it hosted."""
        biggest = max(MEMORY[k] for k in HELD)   # the biggest job route may send it (JobMemory)
        many = {**CFG, 'pools': [{**p, 'slots': 4} for p in CFG['pools']]}
        self.hosts = {name: ff.Host(many['pools'][i], run=self.fake[name].run) for i, name in enumerate(POOLS)}
        self.fake[WAITING].memory_ok = lambda mb: mb <= 2 * biggest
        quiet(ff.dispatch_pass, many, self.gh, self.hosts, self.state, now=lambda: self.clock[0])
        self.assertEqual(json.loads(self.gh.variables[POOLS[WAITING]['beacon']])['free'], 2)
        self.assertEqual(json.loads(self.gh.variables[POOLS[FIRST]['beacon']])['free'], 4)   # memory for all 4

    def test_a_dispatcher_exits_when_its_config_changes_so_its_unit_starts_it_again(self):
        """Fix 5: both dispatcher units (the vm pool's and each desk pool's) pick up new files by themselves."""
        with tempfile.TemporaryDirectory() as d:
            token, config = os.path.join(d, 'token'), os.path.join(d, 'fork-fleet.json')
            with open(token, 'w') as f:
                f.write('tok\n')
            os.chmod(token, 0o600)
            shutil.copy(ff.CONFIG, config)
            passes = []

            def sleep(_):
                passes.append(1)
                if len(passes) > 3:
                    raise AssertionError('the dispatcher kept going with its old config')
                if len(passes) == 2:
                    with open(config, 'a') as f:
                        f.write('\n')

            args = ff.argparse.Namespace(pool=[WAITING], token_file=token, lock_dir=os.path.join(d, 'locks'),
                                         once=False, config=config)
            with unittest.mock.patch.object(ff, 'dispatch_pass') as one, unittest.mock.patch.object(ff, 'GitHub'):
                got, log = quiet(ff.cmd_dispatch, CFG, args, sleep=sleep)
            self.assertEqual((got, one.call_count), (0, 2))
            self.assertIn(f'{config} changed since this dispatcher started', log)
            os.close(ff.take_locks(os.path.join(d, 'locks'), [WAITING])[0])   # and it let go of its lock

    def passes(self, outcomes, every=20):
        """cmd_dispatch over outcomes (None: the pass goes through; an exception: the pass raises it), every s apart
        on a fake clock: (each line it said, the clock when it was said)."""
        class Done(Exception):
            pass

        with tempfile.TemporaryDirectory() as d:
            token = os.path.join(d, 'token')
            with open(token, 'w') as f:
                f.write('tok\n')
            os.chmod(token, 0o600)
            clock, todo, said = [T0], list(outcomes), []

            def one(*_):
                got = todo.pop(0)
                if got is not None:
                    raise got

            def sleep(_):
                if not todo:
                    raise Done()
                clock[0] += every

            args = ff.argparse.Namespace(pool=[WAITING], token_file=token, lock_dir=os.path.join(d, 'locks'),
                                         once=False, config=ff.CONFIG)
            with unittest.mock.patch.object(ff, 'dispatch_pass', side_effect=one), \
                    unittest.mock.patch.object(ff, 'GitHub'), \
                    unittest.mock.patch.object(ff, 'say', side_effect=lambda m: said.append((m, clock[0]))), \
                    self.assertRaises(Done):
                ff.cmd_dispatch(CFG, args, sleep=sleep, now=lambda: clock[0])
            return [(m.replace(token, 'TOKEN'), t - T0) for m, t in said]

    def test_a_refused_token_is_said_once_not_every_pass_and_its_end_is_said(self):
        """#929 item 12: while GitHub refuses the token (expired, revoked), every pass stops the same way. That is
        said once, with the token file, then only every DOWN_EVERY s with the count of passes; the first pass that
        goes through again says so once. A pass that goes through after passes that did too says nothing."""
        with unittest.mock.patch.object(ff, '_send_journal') as send:
            said = self.passes([http_error(401)] * 5 + [None, None])
            self.assertEqual([c.args[0]['k'] for c in send.call_args_list], ['dispatch-error'] * 5)
        self.assertEqual(len(said), 2, said)
        (stopped, at), (back, back_at) = said
        self.assertEqual(at, 0)
        self.assertTrue(stopped.startswith('::warning::fork-fleet: this pass stopped (HTTPError: HTTP Error 401: no)'),
                        stopped)
        self.assertIn('TOKEN', stopped)   # where the token that GitHub refused is read
        self.assertEqual(back_at, 100)
        self.assertEqual(back, 'fork-fleet: passes go through again after 5 stopped passes in a row')

    def test_a_failure_that_lasts_is_said_again_every_down_every_with_its_count(self):
        said = self.passes([http_error(401)] * 40)   # 800 s of passes 20 s apart
        self.assertEqual([t for _, t in said], [0, ff.DOWN_EVERY])
        self.assertIn('still stops every pass (31 passes in a row)', said[1][0])

    def test_another_reason_is_said_at_once_and_a_reason_that_is_not_githubs_names_no_token(self):
        said = self.passes([http_error(401), http_error(401), urllib.error.URLError('timed out'), None])
        self.assertEqual([t for _, t in said], [0, 40, 60])
        self.assertIn('URLError', said[1][0])
        self.assertNotIn('TOKEN', said[1][0])
        self.assertEqual(said[2][0], 'fork-fleet: passes go through again after 3 stopped passes in a row')

    def test_a_beacon_write_other_than_missing_fails(self):
        self.gh.trouble.append((r'PATCH actions/variables/\w+', http_error(403)))
        with self.assertRaises(urllib.error.HTTPError):
            self.dispatch()

    def test_runner_env_refuses_a_bad_config(self):
        for jit in (None, '', 'a b', 'a\nFORK_FLEET_RUN=1', 'x' * 65537):
            with self.subTest(repr(jit)[:20]), self.assertRaises(ValueError):
                ff.runner_env(jit, a_run())

    def test_the_token_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'token')
            with open(path, 'w') as f:
                f.write('tok\n')
            os.chmod(path, 0o600)
            self.assertEqual(ff.read_token(path), 'tok')
            os.chmod(path, 0o640)
            with self.assertRaises(ValueError):
                ff.read_token(path)
            with open(path, 'w') as f:
                f.write('\n')
            os.chmod(path, 0o600)
            with self.assertRaises(ValueError):
                ff.read_token(path)

    def test_one_dispatcher_at_a_time(self):
        with tempfile.TemporaryDirectory() as d:
            fd = ff.take_lock(os.path.join(d, 'lock'))
            try:
                with self.assertRaises(ValueError):
                    ff.take_lock(os.path.join(d, 'lock'))
            finally:
                os.close(fd)
            os.close(ff.take_lock(os.path.join(d, 'lock')))
            os.close(ff.take_lock(os.path.join(d, 'run', 'fork-fleet', 'lock')))   # after a boot: no directory yet
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, 'run', 'fork-fleet')).st_mode), 0o700)

    def test_one_lock_per_pool(self):
        """Item 3: a dispatcher per pool may run beside another; two for one pool may not."""
        with tempfile.TemporaryDirectory() as d:
            first = ff.take_locks(d, [FIRST])
            second = ff.take_locks(d, [SECOND])
            self.assertEqual(sorted(os.listdir(d)), sorted([f'dispatch-{FIRST}.lock', f'dispatch-{SECOND}.lock']))
            with self.assertRaises(ValueError):
                ff.take_locks(d, [FIRST, SECOND])
            for fd in second:
                os.close(fd)
            both = None
            with self.assertRaises(ValueError):
                both = ff.take_locks(d, [SECOND, FIRST])   # SECOND's lock is let go again: FIRST is held
            self.assertIsNone(both)
            os.close(ff.take_locks(d, [SECOND])[0])
            for fd in first:
                os.close(fd)
            for fd in ff.take_locks(d, [FIRST, SECOND, FIRST]):
                os.close(fd)

    def test_the_dispatcher_takes_its_pools_locks(self):
        with tempfile.TemporaryDirectory() as d:
            token = os.path.join(d, 'token')
            with open(token, 'w') as f:
                f.write('tok\n')
            os.chmod(token, 0o600)
            held = ff.take_locks(os.path.join(d, 'locks'), [FIRST])
            argv = ['dispatch', '--pool', FIRST, '--token-file', token, '--lock-dir', os.path.join(d, 'locks'), '--once']
            with self.assertRaisesRegex(ValueError, f'dispatch-{FIRST}.lock'):
                ff.main(argv, env={})
            for fd in held:
                os.close(fd)
            with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                    __import__('contextlib').redirect_stderr(io.StringIO()):
                ff.main(['dispatch', '--lock', os.path.join(d, 'x'), '--once'], env={})   # one lock for all: gone

    def test_an_unknown_pool_is_refused_before_anything_else(self):
        with self.assertRaises(ValueError):
            ff.main(['dispatch', '--pool', 'nope', '--token-file', '/nonexistent', '--once'], env={})


def walls_probe():
    """check-net's walls' probe, the Python code the launcher runs in the unit (its WALLS)."""
    with open(LAUNCH) as f:
        text = f.read()
    return text.split("read -r -d '' WALLS <<'EOF' || true\n", 1)[1].split('\nEOF\n', 1)[0]


def shown(**over):
    """`systemctl show` of what start reads of a job unit (runs_on), as systemd prints it for the unit start asks for,
    with these keys changed (None: not printed)."""
    keys = {'TimeoutStopUSec': '1min 30s', 'TimeoutAbortUSec': '1min 30s', 'RuntimeMaxUSec': '1h',
            'RuntimeRandomizedExtraUSec': '0', 'KillMode': 'control-group', 'SendSIGKILL': 'yes',
            'FinalKillSignal': '9', 'Type': 'exec', 'LoadState': 'loaded', 'ActiveState': 'active',
            'ControlGroup': '/system.slice/fork-fleet-x.service', **over}
    return ''.join(f'{k}={v}\n' for k, v in keys.items() if v is not None)


SHOWN = shown()
SHOW_ARGS = ('show -p TimeoutStopUSec -p TimeoutAbortUSec -p RuntimeMaxUSec -p RuntimeRandomizedExtraUSec -p KillMode '
             '-p SendSIGKILL -p FinalKillSignal -p Type -p LoadState -p ActiveState -p ControlGroup --all --')
# A unit systemd no longer has, as `systemctl show` prints it (systemd 255): the manager's defaults, no Type, no cgroup.
GONE = shown(LoadState='not-found', ActiveState='inactive', ControlGroup='', Type='', TimeoutStopUSec='infinity',
             RuntimeMaxUSec='infinity')


@unittest.skipUnless(sys.platform.startswith('linux') and os.geteuid() != 0, 'Linux, not as root')
class Launcher(unittest.TestCase):
    """fork-fleet-launch.sh with a fake systemd-run, systemctl, chown, pgrep, setpriv, ip, nft, iptables and id (it
    runs here as this user, not root; LauncherAsRoot runs the real ones). The fake stat says WORK_ROOT's file system is
    ext2/ext3 (the launcher refuses btrfs, which may hold this host's temp folder) and passes every other call on. The
    fake systemd-run records each unit it starts, with its user, for `systemctl list-units` and `systemctl show` (with
    --wait, check-net's probe, it runs the command itself, or exits $REC/probe-exit when that file exists). The fake ip keeps the namespaces and links
    it made in $REC/netns and $REC/links; the fake iptables has a DOCKER-USER chain only when $REC/docker-user exists;
    the fake id answers from $REC/id-<flag>-<user> when that file exists, and the fake readlink tells where this
    host's /etc/resolv.conf leads from $REC/resolv-target when that file exists (both kinds of host, on any host)."""

    FAKES = {
        'systemd-run': '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$REC/systemd-run"\n'
                       'printf "%s\\0" "$@" > "$REC/systemd-run.0"\n'
                       'for a in "$@"; do case $a in EnvironmentFile=*) f=${a#EnvironmentFile=}; '
                       'cp -- "$f" "$REC/env"; stat -c %a -- "$f" > "$REC/env-mode" ;; esac; done\n'
                       # check-net's probes (--wait): each prints $REC/probe-out and exits $REC/probe-exit-UNIT, or
                       # $REC/probe-exit, when that file exists, else runs here.
                       'if [[ " $* " == *" --wait "* ]]; then a=("$@"); u=; for i in "${!a[@]}"; do '
                       '[[ ${a[i]} != --unit ]] || { u=${a[i+1]}; cp -- "$REC/systemd-run.0" "$REC/$u.0"; }; done; '
                       'e=$REC/probe-exit; [[ ! -e $REC/probe-exit-$u ]] || e=$REC/probe-exit-$u; '
                       '[[ ! -e $e ]] || { cat -- "$REC/probe-out" 2>/dev/null; exit "$(cat "$e")"; }; '
                       'while [[ $1 != -- ]]; do shift; done; shift; exec "$@"; fi\n'
                       'code=$(cat "$REC/systemd-run-exit" 2>/dev/null || echo 0)\n'
                       'if [[ $code == 0 ]]; then while (($#)); do case $1 in --unit) unit=$2 ;; --uid) user=$2 ;; '
                       'esac; shift; done; printf "%s.service loaded active running x\\n" "$unit" >> "$REC/units"; '
                       'printf "%s\\n" "$user" > "$REC/user-$unit.service"; fi\nexit "$code"\n',
        'systemctl': '#!/usr/bin/env bash\n[[ ! -e $REC/systemctl-fails ]] || exit 1\n'
                     'case $1 in list-units) cat -- "$REC/units" 2>/dev/null; exit 0 ;; '
                     # kill_unit's look at the unit after a kill (recorded): ActiveState the first line of
                     # $REC/active-state, each look the next while there is one, else inactive; ControlGroup the
                     # first line of $REC/cgroup (the same way), else none; fails when $REC/state-fails exists.
                     # Without --all an empty property is left out, as some systemd versions do (#667).
                     # lane-result's look at a lane unit: $REC/lane-show, else a unit systemd does not have.
                     # prune's look at a lane unit that may have ended: $REC/ended-<unit>, else nothing.
                     'show) if [[ $3 == StateChangeTimestamp ]]; then cat -- "$REC/ended-${!#}" 2>/dev/null; exit 0; fi; '
                     'if [[ $3 == LoadState ]]; then printf "%s\\n" "$*" >> "$REC/lane-shown"; '
                     'cat -- "$REC/lane-show" 2>/dev/null || echo LoadState=not-found; exit 0; fi; '
                     'if [[ $3 == ActiveState ]]; then printf "%s\\n" "$*" >> "$REC/states"; '
                     '[[ ! -e $REC/systemctl-hangs ]] || exec sleep 60; '
                     '[[ ! -e $REC/state-fails ]] || exit 1; for f in active-state cgroup; do v=; '
                     '[[ ! -e $REC/$f ]] || { v=$(head -n 1 -- "$REC/$f"); (($(wc -l < "$REC/$f") < 2)) || '
                     'sed -i 1d -- "$REC/$f"; }; [[ $f != active-state ]] || echo "ActiveState=${v:-inactive}"; '
                     '[[ $f != cgroup ]] || [[ -z $v && " $* " != *" --all "* ]] || echo "ControlGroup=$v"; '
                     'done; exit 0; fi; '
                     # start's look at what systemd applies to the unit: $REC/timeouts, else the launcher's own
                     # (SHOWN), its empty properties left out without --all; fails when $REC/show-fails exists.
                     # Any other show: the unit's user.
                     'if [[ $2 == -p ]]; then printf "%s\\n" "$*" >> "$REC/shown"; '
                     '[[ ! -e $REC/show-fails ]] || exit 1; { if [[ -e $REC/timeouts ]]; then cat -- "$REC/timeouts"; '
                     f'else printf %s {shlex.quote(SHOWN)}; fi; }} | if [[ " $* " == *" --all "* ]]; then cat; '
                     'else grep -v "=$"; fi; exit 0; fi; '
                     'cat -- "$REC/user-${!#}" 2>/dev/null; exit 0 ;; '
                     # $REC/stop-not-loaded: systemd no longer has the unit (exit 5, as systemctl says so).
                     'stop) printf "%s\\n" "$*" >> "$REC/stopped"; [[ ! -e $REC/stop-not-loaded ]] || '
                     '{ echo "Failed to stop ${!#}: Unit ${!#} not loaded." >&2; exit 5; } ;; '
                     # $REC/kill-leaves: the name of a file the kill makes (procs-UID: that user's processes
                     # stay; pgrep-fails); $REC/systemctl-hangs: kill and kill_unit's show never answer.
                     'kill) printf "%s\\n" "$*" >> "$REC/killed"; [[ ! -e $REC/systemctl-hangs ]] || exec sleep 60; '
                     '[[ ! -e $REC/kill-leaves ]] || : > "$REC/$(cat -- "$REC/kill-leaves")"; '
                     '[[ ! -e $REC/kill-fails ]] ;; '
                     'set-property) printf "%s\\n" "$*" >> "$REC/set-property"; [[ ! -e $REC/set-property-fails ]] ;; '
                     'reset-failed) printf "%s\\n" "$*" >> "$REC/reset-failed" ;; '
                     '*) exit 2 ;; esac\n',
        'chown': '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$REC/chown"\n',
        # Processes of a runner user: a file $REC/procs-UID; setpriv's kill(-1) ends them unless procs-stay exists.
        'pgrep': '#!/usr/bin/env bash\n[[ $1 == -u ]] || exit 3\nprintf "%s\\n" "$2" >> "$REC/pgrep"\n'
                 '[[ ! -e $REC/pgrep-fails ]] || exit 2\n[[ -e $REC/procs-$2 ]]\n',
        'setpriv': '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$REC/setpriv"\n'
                   '[[ -e $REC/procs-stay ]] || rm -f -- "$REC"/procs-*\n',
        # nft list: the table is there when $REC/nft is (the last one applied); nft -f -: applies (records) it.
        'nft': '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$REC/nft-args"\n'
               'if [[ $1 == list ]]; then [[ -e $REC/nft ]]; exit; fi\ncat > "$REC/nft"\n[[ ! -e $REC/nft-fails ]]\n',
        'ip': '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$REC/ip"\n[[ ! -e $REC/ip-fails ]] || exit 1\n'
              'case "$*" in "-n "*" link show lo") grep -qxF -- "$2" "$REC/netns" 2>/dev/null ;; '
              '"netns add "*) printf "%s\\n" "$3" >> "$REC/netns" ;; '
              '"link show "*) grep -qxF -- "$3" "$REC/links" 2>/dev/null ;; '
              '"link add "*) printf "%s\\n" "$3" >> "$REC/links" ;; esac\n',
        'iptables': '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$REC/iptables"\n[[ -e $REC/docker-user ]] || exit 1\n'
                    'case $3 in -S) exit 0 ;; '
                    '-C) [[ ! -e $REC/iptables-C-exit ]] || exit "$(cat "$REC/iptables-C-exit")"; '
                    'grep -qxF -- "${*:5}" "$REC/docker-user" ;; '
                    '-I) printf "%s\\n" "${*:6}" >> "$REC/docker-user" ;; *) exit 2 ;; esac\n',
        # The own-address lookups (OWN_ADDRESS_URLS https://own-X.test/): answer $REC/own-X, or fail when it is
        # missing; any other URL (check-net's probe) goes to the real curl.
        'curl': '#!/usr/bin/env bash\nfor a; do case $a in https://own-*.test/) a=${a#https://}; '
                '[[ -e $REC/${a%.test/} ]] || { echo "curl: (6) no answer" >&2; exit 6; }; '
                'exec cat -- "$REC/${a%.test/}" ;; esac; done\nexec /usr/bin/curl "$@"\n',
        'id': '#!/usr/bin/env bash\nf=$REC/id${1}-${!#}\nif [[ -e $f ]]; then cat -- "$f"; exit 0; fi\n'
              'for p in /usr/bin/id /bin/id; do [[ -x $p ]] && exec "$p" "$@"; done\nexit 127\n',
        'readlink': '#!/usr/bin/env bash\nif [[ "$*" == "-f -- /etc/resolv.conf" && -e $REC/resolv-target ]]; then '
                    'cat -- "$REC/resolv-target"; exit 0; fi\n'
                    'for p in /usr/bin/readlink /bin/readlink; do [[ -x $p ]] && exec "$p" "$@"; done\nexit 127\n',
        'stat': '#!/bin/sh\ncase "$*" in "-f -c %T -- "*) echo ext2/ext3; exit 0 ;; esac\nexec /usr/bin/stat "$@"\n',
    }
    PRIVATE4 = ('0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 '
                '192.168.0.0/16 198.18.0.0/15 224.0.0.0/4 240.0.0.0/4')
    OWN = '198.51.100.20'          # this host's own public address, as the fake lookups answer
    OWN_URLS = 'https://own-a.test/,https://own-b.test/'
    WALL_PROPS = ('RestrictAddressFamilies=~AF_VSOCK',
                  'SystemCallFilter=~io_uring_setup:ENOSYS io_uring_enter:ENOSYS io_uring_register:ENOSYS '
                  'add_key:EPERM request_key:EPERM keyctl:EPERM',
                  'RestrictNamespaces=~user', 'SystemCallArchitectures=native')
    USERS = ('nobody', 'daemon')   # two slots: two users of their own (in CI and here, each in its own group only)
    # A job unit's own limits with no JOB_* settings: (16000 MB MemTotal - 2048 RESERVE_MB) / 2 RUNNER_USERS.
    LIMITS = ('-p', 'MemoryMax=6976M', '-p', 'MemoryHigh=6278M', '-p', 'MemorySwapMax=0M', '-p', 'CPUWeight=50',
              '-p', 'CPUQuota=', '-p', 'OOMPolicy=kill')

    @staticmethod
    def job(*command, score='500'):
        """What a job unit runs: the job raises its own OOM score (the launcher's OOM_RAISE), then execs `command`."""
        return ['--', '/bin/bash', '-c', OOM_RAISE, 'fork-fleet-job', score, *command]
    NAME = 'fleet-vm-t3code-11'
    JIT = 'SklUc2VjcmV0'
    INPUT = f'ACTIONS_RUNNER_INPUT_JITCONFIG={JIT}\nFORK_FLEET_RUN=5\nFORK_FLEET_ATTEMPT=1\n'

    def setUp(self):
        for user in self.USERS:
            try:
                pwd.getpwnam(user)
            except KeyError:
                self.skipTest(f'no user {user}')
            if subprocess.run(['id', '-G', user], capture_output=True, text=True).stdout.split() != \
                    [str(pwd.getpwnam(user).pw_gid)]:
                self.skipTest(f'{user} is in other groups here')
        # Folders as an install makes them, whatever this machine's umask: the launcher refuses a bound path under a
        # folder its group may write (closed_folder), and a test's own folders must not trip it.
        self.addCleanup(os.umask, os.umask(0o022))
        self.d = launcher_tmp()
        self.addCleanup(remove_tree, self.d)
        self.rec = self.path('rec')
        os.mkdir(self.rec)
        os.mkdir(self.path('bin'))
        for name, text in self.FAKES.items():
            self.write(f'bin/{name}', text.replace('$REC', self.rec), 0o755)
        self.template = self.path('template')
        os.makedirs(self.path('template/bin'))
        self.write('template/run.sh', '#!/bin/sh\n', 0o755)
        self.write('template/bin/Runner.Listener', 'x', 0o755)
        self.write('template/.fork-fleet-version', f'{NEWEST_RUNNER}\n', 0o644)
        os.mkdir(self.path('linger'))
        self.write('resolv.conf', 'nameserver 1.1.1.1\n', 0o644)
        self.write('ip_forward', '1\n', 0o644)
        for x in 'ab':
            self.write(f'rec/own-{x}', f'{self.OWN}\n', 0o644)
        for d in ('template', 'template/bin'):
            os.chmod(self.path(d), 0o755)   # whatever this machine's umask is
        self.hook = self.write('hook.sh', '#!/bin/sh\n', 0o755)
        with open(os.path.join(os.path.dirname(LAUNCH), 'fork-fleet-job-paths.txt')) as f:
            self.job_paths = self.write('job-paths.txt', f.read(), 0o644)   # as installed: writable by root only
        self.write('meminfo', 'MemTotal:       16384000 kB\nMemAvailable:    8388608 kB\n', 0o644)
        self.conf()

    def path(self, rel):
        return os.path.join(self.d, rel)

    def write(self, rel, text, mode):
        p = self.path(rel)
        with open(p, 'w') as f:
            f.write(text)
        os.chmod(p, mode)
        return p

    def stat_owner(self, pattern=None):
        """bin/stat: the fake stat, and with PATTERN a `stat -c %u` that says uid 4242 owns the paths it matches (the
        tests cannot chown)."""
        owner = f'[ "$1 $2 $3" = "-c %u --" ] && case $4 in {pattern}) echo 4242; exit 0;; esac\n' if pattern else ''
        self.write('bin/stat', self.FAKES['stat'].replace('\n', '\n' + owner, 1), 0o755)

    def conf(self, extra='', **over):
        settings = dict(RUNNER_USERS=','.join(self.USERS), TEMPLATE=self.template, WORK_ROOT=self.path('var/runners'),
                        RUN_DIR=self.path('run'), HOOK=self.hook, LINGER_DIR=self.path('linger'),
                        RESERVE_MB='2048', MAX_SECONDS='3600', NET_BASE='10.204', RESOLV_CONF=self.path('resolv.conf'),
                        IP_FORWARD=self.path('ip_forward'), OWN_ADDRESS_URLS=self.OWN_URLS, OWN_ADDRESS_SECONDS='0',
                        MEMINFO=self.path('meminfo'), SYSTEMD_RUN=self.path('bin/systemd-run'),
                        SYSTEMCTL=self.path('bin/systemctl'), JOB_PATHS=self.job_paths, CANARY_DIR=self.d)
        settings.update(over)
        self.write('launch.conf', '# fleet\n\n' + ''.join(f'{k}={v}\n' for k, v in settings.items()) + extra, 0o600)

    def env(self):
        return {'PATH': f'{self.path("bin")}:/usr/bin:/bin', 'FORK_FLEET_LAUNCH_CONF': self.path('launch.conf')}

    def launch(self, *args, stdin='', launcher=LAUNCH):
        return subprocess.run(['bash', launcher, *args], input=stdin, env=self.env(), capture_output=True, text=True,
                              timeout=60)

    def quick_looks(self):
        """A copy of the launcher whose kill_unit waits 10 ms between its looks, not half a second: a test that has it
        look all ten times takes no 5 s for each case (it counts the looks, not the time)."""
        return self.launcher_with(KILL_LOOK='0.01')

    def rec_text(self, name):
        try:
            with open(os.path.join(self.rec, name)) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def sandbox(self, user, root, rw='', own=True):
        """The unit's sandbox, start's and check-net's alike: its own network namespace, the private ranges (and this
        host's own public address, but in check-net's probe of the nft table alone: own=False) refused in the kernel
        too, of this host's files only the allow list (job_fs: its own root, the system paths read-only
        and one mount each, its copy, no mount of the host's later), its own /run, /dev/shm, /tmp and /var/tmp (so
        root never cleans a shared one), no /home, no other user's processes, its own IPC, only the pseudo devices,
        and the walls (no AF_VSOCK, io_uring, kernel keyrings, 32-bit system calls or user namespaces)."""
        deny = f'{self.PRIVATE4} {self.OWN} ::/0' if own else f'{self.PRIVATE4} ::/0'
        props = (f'NetworkNamespacePath=/run/netns/fork-fleet-{user}', f'IPAddressDeny={deny}',
                 'IPAddressAllow=localhost', f'RootDirectory={root}', 'MountAPIVFS=yes', 'MountFlags=private',
                 'BindReadOnlyPaths=' + ' '.join(f'{os.path.realpath(p)}:{p}:norbind' for p in self.allowed()),
                 *([f'BindPaths={rw}:{rw}:norbind'] if rw else []),
                 'TemporaryFileSystem=/run /dev/shm:size=1G,mode=1777 /tmp:size=1G,mode=1777 /var/tmp:size=1G,mode=1777',
                 f'BindReadOnlyPaths={os.path.realpath(self.path("resolv.conf"))}:{os.path.realpath("/etc/resolv.conf")}',
                 'NoNewPrivileges=yes', 'ProtectSystem=strict', 'ProtectHome=yes', 'ProtectProc=invisible',
                 'PrivateIPC=yes', 'RemoveIPC=yes', 'PrivateDevices=yes', *self.WALL_PROPS)
        return [a for prop in props for a in ('-p', prop)]

    def allowed(self, extra=()):
        """The paths job_fs binds read-only here: JOB_PATHS's (one source: the file itself) and ALLOW_PATHS's that are
        here and no symlink, then the hook."""
        return [p for p in (*job_paths(), *extra) if os.path.exists(p) and not os.path.islink(p)] + [self.hook]

    def seen(self, rw=''):
        """The mount points check-net's probe is told to allow."""
        return ' '.join(['/', *self.allowed(), *([rw] if rw else []), os.path.realpath('/etc/resolv.conf')])

    def links(self):
        """The entries check-net's probe is told the unit's root has of job_fs's own: its passwd, group and hosts
        (job_etc, issue #370), the list's links, and /etc/resolv.conf when the jobs' resolv.conf is bound elsewhere
        (systemd-resolved's link: issue #243, no longer in a whole /etc)."""
        resolv = os.path.realpath('/etc/resolv.conf')
        return ' '.join(['/etc/passwd', '/etc/group', '/etc/hosts'] + [p for p in job_paths() if os.path.islink(p)] +
                        (['/etc/resolv.conf'] if resolv != '/etc/resolv.conf' else []))

    def sources(self):
        """Where check-net's probe is told each bound point comes from: POINT=DEVICE:INODE of the real path job_fs
        checked and bound."""
        def of(p):
            st = os.stat(p)
            return f'{st.st_dev}:{st.st_ino}'
        return ' '.join([*(f'{p}={of(p)}' for p in self.allowed()),
                         f'{os.path.realpath("/etc/resolv.conf")}={of(self.path("resolv.conf"))}'])

    def test_start(self):
        got = self.launch('start', self.NAME, stdin=self.INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        run_dir, dest = self.path('run'), self.path(f'var/runners/{self.NAME}')
        args = self.rec_text('systemd-run').splitlines()
        # Exactly these: no PrivateTmp (it leaves /dev/shm shared), nothing dropped.
        # CollectMode=inactive-or-failed: the unit goes once it ended (as --collect).
        self.assertEqual(args, ['--quiet', '--unit', f'fork-fleet-{self.NAME}', '--uid', 'nobody',
                                '--working-directory', dest, '-p', 'Type=exec', '-p', 'KillMode=control-group',
                                '-p', 'CollectMode=inactive-or-failed', '-p', f'EnvironmentFile={run_dir}/{self.NAME}.env',
                                *self.sandbox('nobody', f'{run_dir}/{self.NAME}.root', dest),
                                '-p', f'ReadWritePaths={dest}', *self.LIMITS,
                                '-p', 'RuntimeMaxSec=3600', '-p', 'TimeoutStopSec=90',
                                '-p', 'TimeoutAbortSec=90', *self.job(f'{dest}/run.sh')])
        self.assertIn('fork-fleet-nobody', self.rec_text('netns').splitlines())   # the namespace it joins: root's own
        # HOME and TMPDIR inside the copy, which goes once its unit is gone: nothing of a job reaches the next one.
        self.assertEqual(self.rec_text('env'), self.INPUT + f'HOME={dest}/home\nTMPDIR={dest}/tmp\n'
                                                            f'ACTIONS_RUNNER_HOOK_JOB_STARTED={self.hook}\n')
        for d in ('home', 'tmp'):
            self.assertEqual(stat.S_IMODE(os.stat(f'{dest}/{d}').st_mode), 0o700)
        self.assertEqual(self.rec_text('env-mode').strip(), '600')
        self.assertFalse(os.path.exists(f'{run_dir}/{self.NAME}.env'))   # read by systemd, then removed
        self.assertEqual(os.stat(f'{dest}/run.sh').st_ino, os.stat(f'{self.template}/run.sh').st_ino)
        self.assertEqual(self.rec_text('chown'), f'-- nobody: {dest} {dest}/home {dest}/tmp\n')   # nothing else of it
        self.assertEqual(self.rec_text('pgrep'), f'{pwd.getpwnam("nobody").pw_uid}\n')   # its processes were checked
        self.assertEqual(stat.S_IMODE(os.stat(dest).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.path('var/runners')).st_mode), 0o711)
        self.assertEqual(stat.S_IMODE(os.stat(run_dir).st_mode), 0o700)
        self.assertNotIn(self.JIT, got.stdout + got.stderr)
        # Issue #365 item 1: it read the stop timeouts systemd applies to the unit, found them fine, stopped nothing.
        self.assertEqual(self.rec_text('shown'), f'{SHOW_ARGS} fork-fleet-{self.NAME}.service\n')
        self.assertIsNone(self.rec_text('killed'))
        self.assertIsNone(self.rec_text('stopped'))

    def test_a_job_unit_gets_memory_cpu_and_oom_limits_of_its_own(self):
        """Fix 2: a job that runs away is held (MemoryHigh, CPUWeight), killed alone (MemoryMax, no swap, OOMPolicy=kill)
        and, should the host itself run out, killed before the host's own processes (the job raises its own OOM score
        as it starts: test_a_job_raises_its_own_oom_score_and_runs_whatever_the_write_says). launch.conf sets each; a
        value that would let a job outlive the host's own work, or that is not a number, refuses every start.
        State: each start reads the conf and MemTotal again, so a changed setting reaches the next job."""
        def limits():
            args = self.rec_text('systemd-run').splitlines()
            return [w for w in args if w.split('=')[0] in {
                'MemoryMax', 'MemoryHigh', 'MemorySwapMax', 'CPUWeight', 'CPUQuota', 'OOMScoreAdjust', 'OOMPolicy'}]
        self.conf(JOB_MEMORY_MAX_MB='4096', JOB_SWAP_MAX_MB='512', JOB_CPU_WEIGHT='20', JOB_CPU_QUOTA='300',
                  JOB_OOM_SCORE_ADJUST='1000')
        got = self.launch('start', self.NAME, stdin=self.INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(limits(), ['MemoryMax=4096M', 'MemoryHigh=3686M', 'MemorySwapMax=512M', 'CPUWeight=20',
                                    'CPUQuota=300%', 'OOMPolicy=kill'])
        args = self.rec_text('systemd-run').splitlines()
        self.assertEqual(args[args.index('--'):], self.job(f"{self.path(f'var/runners/{self.NAME}')}/run.sh",
                                                           score='1000'))
        refused = {'JOB_OOM_SCORE_ADJUST': ['0', '-500', '1001', 'x'], 'JOB_CPU_WEIGHT': ['0', '10001', '08'],
                   'JOB_CPU_QUOTA': ['0', '50.5', '1%'], 'JOB_MEMORY_MAX_MB': ['1e3', '-1', '012'],
                   'JOB_SWAP_MAX_MB': ['', 'all']}
        for key, values in refused.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with suppress(FileNotFoundError):
                        os.remove(os.path.join(self.rec, 'systemd-run'))
                    self.conf(**{key: value})
                    if not value:   # conf() leaves empty ones out
                        with open(self.path('launch.conf'), 'a') as f:
                            f.write(f'{key}=\n')
                    got = self.launch('start', f'fleet-vm-t3code-{20 + len(value)}', stdin=self.INPUT)
                    self.assertNotEqual(got.returncode, 0)
                    self.assertIn(key, got.stderr)
                    self.assertIsNone(self.rec_text('systemd-run'))
        # Too little memory for a job's share, or a MemoryHigh over MemoryMax: no start either.
        for i, (over, why) in enumerate((({'JOB_MEMORY_MAX_MB': '512'}, 'under 1024 MB'),
                                         ({'RESERVE_MB': '14000'}, 'under 1024 MB'),
                                         ({'JOB_MEMORY_MAX_MB': '2048', 'JOB_MEMORY_HIGH_MB': '4096'}, 'over the job'))):
            with self.subTest(over=over):
                self.conf(**over)
                got = self.launch('start', f'fleet-vm-t3code-4{i}', stdin=self.INPUT)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(why, got.stderr)
                self.assertIsNone(self.rec_text('systemd-run'))


    def test_a_job_raises_its_own_oom_score_and_runs_whatever_the_write_says(self):
        """Issue #1635: the job unit has no OOMScoreAdjust= (a score root sets is also the lowest the job may ever set,
        so a test of code that sets a lower score of its own fails); the job raises its own score as it starts, as its
        own user, and execs the job in the same process with its arguments. A write that fails still runs the job,
        with one line said. State: each start runs the wrapper anew; a unit from an older launcher had
        OOMScoreAdjust=, ended, and is gone (collected) or only read (a lane's), never reused."""
        with open('/proc/self/oom_score_adj') as f:
            start = int(f.read())
        show = ('printf "%s\\n" "$$" "$(cat /proc/self/oom_score_adj)" "$@"; '
                'echo "$0" >/proc/self/oom_score_adj && cat /proc/self/oom_score_adj')
        for score in ('500', 'x'):   # x: a write the kernel refuses (the conf never allows it, but it shows a refusal)
            with self.subTest(score=score):
                job = self.job('/bin/sh', '-c', show, str(start), 'a b', '$HOME', score=score)[1:]
                proc = subprocess.Popen(job, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, 0, err)
                pid, now, *args, back = out.splitlines()
                self.assertEqual(int(pid), proc.pid)   # exec: the job is the unit's main process, not a child
                self.assertEqual(args, ['a b', '$HOME'])
                if score == 'x':
                    self.assertEqual(int(now), start)
                    self.assertEqual(err.splitlines(), [f'fork-fleet: could not set the job oom_score_adj to x: '
                                                        f'it runs with {start}'])
                else:
                    self.assertEqual((int(now), err), (500, ''))
                # The minimum stays where it was: the job sets its starting score again (an agent's lower one, #1635).
                self.assertEqual(int(back), start)

    @staticmethod
    def systemd_would_change(word):
        """What in an ExecStart word systemd itself expands before the job's bash reads it: ${NAME} (and $NAME as a
        word of its own), $$ (one $) and % specifiers (%n, %%, ...)."""
        return re.findall(r'\$\{|\$\$|%|^\$[A-Za-z_][A-Za-z0-9_]*$', word)

    def test_systemd_leaves_the_job_wrapper_as_written(self):
        """Issue #1665 item 3: the test above runs OOM_RAISE straight in bash, not through systemd-run. systemd expands
        ${NAME}, $$ and % specifiers in a unit's command words, so a later edit of the wrapper that adds one of them
        would run something else in a real unit than in that test. Every word start() hands systemd-run after -- that
        is the launcher's own text holds none."""
        self.assertEqual(self.systemd_would_change(OOM_RAISE), [])
        self.assertEqual(self.systemd_would_change('fork-fleet-job'), [])
        for bad in ('echo "${1}" >/proc/self/oom_score_adj', 'kill -0 $$', 'echo 50%', '$HOME'):
            with self.subTest(bad):
                self.assertNotEqual(self.systemd_would_change(bad), [])   # the check sees each kind

    def test_start_kills_a_unit_whose_applied_stop_timeouts_are_over_stop_max(self):
        """Issues #365 item 1, #636: start reads what systemd really applies to the unit it just started (a drop-in or a
        default can change what it asked for) and kills the unit, stops it and refuses the start when either stop
        timeout is over STOP_MAX (300 s), endless (infinity, or 0), not a time it can read, missing or twice, or when
        show fails: fail closed. At most STOP_MAX passes. Issue #636: hours and longer count (a bare 1h was the only
        case, which the > 0 check refused anyway: a mutant that ignored h, d and w stayed green), and so do
        RuntimeMaxSec (at most MAX_SECONDS), RuntimeRandomizedExtraSec, KillMode, SendSIGKILL and FinalKillSignal, and
        a unit that is not loaded. State: each start is new (a name of its own); a refused one leaves its copy for
        prune, as a start stopped half-way does; an older systemd without RuntimeRandomizedExtraUSec passes; a unit
        that already ended and was collected (show prints the manager's defaults, LoadState=not-found) is not judged
        on those defaults. Issue #656: Type must be exec; not-found is gone only with ActiveState=inactive and no
        ControlGroup (a unit whose file was removed while it runs shows not-found too); and a sum of words that would
        wrap bash's integers is still over."""
        def two(stop, abort):
            return shown(TimeoutStopUSec=stop, TimeoutAbortUSec=abort)
        cases = {
            'endless stop': (two('infinity', '1min 30s'), 'TimeoutStopUSec=infinity: endless'),
            'endless abort': (two('1min 30s', 'infinity'), 'TimeoutAbortUSec=infinity: endless'),
            'zero': (two('0', '1min 30s'), 'TimeoutStopUSec=0: endless'),
            'six minutes': (two('6min', '1min 30s'), 'TimeoutStopUSec=6min, over STOP_MAX'),
            'just over': (two('1min 30s', '5min 1ms'), 'TimeoutAbortUSec=5min 1ms, over STOP_MAX'),
            'an hour': (two('1h', '1min'), 'TimeoutStopUSec=1h, over STOP_MAX'),
            'an hour and a minute': (two('1h 1min', '1min'), 'TimeoutStopUSec=1h 1min, over STOP_MAX'),
            'a day and 30 s': (two('1min', '1d 30s'), 'TimeoutAbortUSec=1d 30s, over STOP_MAX'),
            'two weeks and a second': (two('2w 1s', '1min'), 'TimeoutStopUSec=2w 1s, over STOP_MAX'),
            'a year and a second': (two('999999999y 1s', '1min'), 'TimeoutStopUSec=999999999y 1s, over STOP_MAX'),
            'half a second over': (two('5min 0.5s', '1min'), 'TimeoutStopUSec=5min 0.5s, over STOP_MAX'),
            'a microsecond over': (two('5min 1us', '1min'), 'TimeoutStopUSec=5min 1us, over STOP_MAX'),
            'a word it cannot read': (two('1fortnight', '1min'), 'TimeoutStopUSec=1fortnight, not a time it can read'),
            'a glob': (two('1min *', '1min'), 'not a time it can read'),
            'empty': (two('', '1min'), 'an empty TimeoutStopUSec'),
            'abort missing': (shown(TimeoutAbortUSec=None), 'no TimeoutAbortUSec: systemctl show did not print'),
            'nothing': ('', 'systemctl show did not print'),
            'twice': (shown() + 'TimeoutStopUSec=infinity\n', 'TimeoutStopUSec twice'),
            'another line': (shown() + 'User=root\n', 'a show line it did not ask for'),
            'show fails': (None, 'systemctl show cannot read'),
            'runtime over': (shown(RuntimeMaxUSec='1h 1s'), 'RuntimeMaxUSec=1h 1s, over MAX_SECONDS (3600 s)'),
            'runtime days': (shown(RuntimeMaxUSec='2d'), 'RuntimeMaxUSec=2d, over MAX_SECONDS'),
            'runtime endless': (shown(RuntimeMaxUSec='infinity'), 'RuntimeMaxUSec=infinity: endless'),
            'randomized extra': (shown(RuntimeRandomizedExtraUSec='1d'), 'RuntimeRandomizedExtraUSec=1d, not 0'),
            'kill mode none': (shown(KillMode='none'), 'KillMode=none, not control-group'),
            'kill mode process': (shown(KillMode='process'), 'KillMode=process, not control-group'),
            'no SIGKILL': (shown(SendSIGKILL='no'), 'SendSIGKILL=no: a job that ignores the stop is never killed'),
            'final SIGCONT': (shown(FinalKillSignal='18'), 'FinalKillSignal=18, not SIGKILL (9)'),
            'masked': (shown(LoadState='masked'), 'LoadState=masked (ActiveState=active), not loaded'),
            # Issue #656: a sum of words that would wrap bash's 64-bit integers to a minute without the guard.
            'a sum that wraps': (two('584542046y 794h 1611616ms', '1min'), 'over STOP_MAX'),
            # Issue #656: a drop-in's Type= (start asks for exec; one that keeps systemd-run waiting is the deadline's).
            'type simple': (shown(Type='simple'), 'Type=simple, not exec: not what start asked for'),
            'type oneshot': (shown(Type='oneshot'), 'Type=oneshot, not exec'),
            # Issue #656 item 3: not-found alone is not gone: a unit whose file root removed while it runs shows it.
            'not found but running': (shown(LoadState='not-found'), 'LoadState=not-found (ActiveState=active), not'),
            'not found, inactive, its cgroup left': (shown(LoadState='not-found', ActiveState='inactive'),
                                                     'LoadState=not-found (ActiveState=inactive), not loaded'),
            'not found, deactivating': (GONE.replace('ActiveState=inactive', 'ActiveState=deactivating'),
                                        'LoadState=not-found (ActiveState=deactivating), not loaded'),
            'not found, no ControlGroup line': (GONE.replace('ControlGroup=\n', ''),
                                               'no ControlGroup: systemctl show did not print it'),
            'not found, no ActiveState': (shown(LoadState='not-found', ActiveState=None, ControlGroup=''),
                                          'no ActiveState: systemctl show did not print it'),
            **{f'{k} missing': (shown(**{k: None}), f'no {k}: systemctl show did not print it')
               for k in ('TimeoutStopUSec', 'RuntimeMaxUSec', 'KillMode', 'SendSIGKILL', 'FinalKillSignal',
                         'Type', 'LoadState', 'ActiveState', 'ControlGroup')},
        }
        for i, (case, (text, why)) in enumerate(cases.items()):
            with self.subTest(case):
                name = f'fleet-vm-t3code-{100 + i}'
                for f in ('timeouts', 'show-fails', 'units', 'killed', 'stopped', 'states'):
                    with suppress(FileNotFoundError):
                        os.remove(os.path.join(self.rec, f))
                if text is None:
                    self.write('rec/show-fails', '', 0o644)
                else:
                    self.write('rec/timeouts', text, 0o644)
                got = self.launch('start', name, stdin=self.INPUT)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(f'start: fork-fleet-{name}.service has ', got.stderr)
                self.assertIn(why, got.stderr)
                self.assertIn('killed and refused', got.stderr)
                self.assertEqual(self.rec_text('killed'), f'kill --signal=KILL -- fork-fleet-{name}.service\n')
                self.assertEqual(self.rec_text('stopped'), f'stop --no-block -- fork-fleet-{name}.service\n')
                # Issue #636 item 2: "killed" only once systemd showed it inactive (and, #656, with no cgroup).
                self.assertEqual(self.rec_text('states'),
                                 f'show -p ActiveState -p ControlGroup --all -- fork-fleet-{name}.service\n')
                self.assertFalse(os.path.exists(self.path(f'run/{name}.env')))
        for i, text in enumerate((two('5min', '5min'), two('300s', '1min 30s'), two('4min 59.5s', '1s'),
                                  two('0h 1min', '500ms 30us'), two('4min 59.999999s', '4min 59s 999ms 999us'),
                                  'TimeoutAbortUSec=1min\n\n' + shown(TimeoutAbortUSec=None, TimeoutStopUSec='2min'),
                                  shown(RuntimeMaxUSec='59min 59s'), shown(RuntimeRandomizedExtraUSec=None),
                                  GONE)):
            with self.subTest(text):
                name = f'fleet-vm-t3code-{60 + i}'
                for f in ('show-fails', 'units', 'killed', 'stopped', 'states'):
                    with suppress(FileNotFoundError):
                        os.remove(os.path.join(self.rec, f))
                self.write('rec/timeouts', text, 0o644)
                got = self.launch('start', name, stdin=self.INPUT)
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIsNone(self.rec_text('killed'))
                self.assertIsNone(self.rec_text('stopped'))

    def test_start_says_killed_only_once_systemd_shows_the_unit_dead(self):
        """Issue #636 item 2: the kill and the stop may fail (D-Bus), and then a unit that ignores the stop runs on. After
        them start looks at the unit every half second, 10 times: inactive or failed (a collected unit shows inactive)
        with no ControlGroup is "killed and refused"; still active, deactivating, or a show that fails, is "could not
        kill it" with the command to do it by hand, and the start is refused all the same. Issue #656 item 2: a unit
        inactive with its cgroup kept still has processes in it (KillMode=process stops only the main one, and systemd
        keeps a cgroup that is not empty): not killed, and a kill that failed says so. State: a unit that dies on the
        third look is killed, and so is one whose cgroup goes on the third look; a unit already gone when the kill
        failed (no unit to kill) is gone (#667: it said killed)."""
        launcher = self.quick_looks()
        unit = 'fork-fleet-{}.service'
        cg = '/system.slice/' + unit + '\n'
        for i, (states, cgroups, kill_fails, says, looks) in enumerate((
                ('active\n', None, False, 'could not kill it (ActiveState=active): refused; kill it by hand: systemctl '
                                         'kill --signal=KILL -- ' + unit, 10),
                ('deactivating\n', None, False, 'could not kill it (ActiveState=deactivating)', 10),
                (None, None, False, 'could not kill it (unreadable)', 10),
                ('active\ndeactivating\ninactive\n', None, False, 'killed and refused', 3),
                ('failed\n', None, False, 'killed and refused', 1),
                ('inactive\n', cg, False, 'could not kill it (ActiveState=inactive, but processes left in '
                                          'ControlGroup=/system.slice/' + unit + '): refused', 10),
                ('failed\n', cg, True, 'could not kill it (ActiveState=failed, but processes left in ControlGroup='
                                      '/system.slice/' + unit + '; the kill failed): refused', 10),
                ('active\n', None, True, 'could not kill it (ActiveState=active; the kill failed)', 10),
                ('inactive\n', cg * 2 + '\n', False, 'killed and refused', 3),
                ('inactive\n', None, True, 'gone and refused', 1))):
            name = f'fleet-vm-t3code-{80 + i}'
            with self.subTest(states=states, cgroups=cgroups, kill_fails=kill_fails):
                for f in ('show-fails', 'units', 'killed', 'stopped', 'states', 'active-state', 'state-fails',
                          'cgroup', 'kill-fails'):
                    with suppress(FileNotFoundError):
                        os.remove(os.path.join(self.rec, f))
                self.write('rec/timeouts', shown(TimeoutStopUSec='infinity'), 0o644)
                if states is None:
                    self.write('rec/state-fails', '', 0o644)
                else:
                    self.write('rec/active-state', states, 0o644)
                if cgroups is not None:
                    self.write('rec/cgroup', cgroups.replace('{}', name), 0o644)
                if kill_fails:
                    self.write('rec/kill-fails', '', 0o644)
                got = self.launch('start', name, stdin=self.INPUT, launcher=launcher)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(f'fork-fleet-{name}.service has TimeoutStopUSec=infinity: endless', got.stderr)
                self.assertIn(says.replace('{}', name), got.stderr)
                self.assertEqual(('could not kill it' not in got.stderr), looks < 10, got.stderr)
                self.assertEqual(('killed and refused' in got.stderr), looks < 10 and not kill_fails, got.stderr)
                self.assertEqual(self.rec_text('killed'), f'kill --signal=KILL -- fork-fleet-{name}.service\n')
                self.assertEqual(len(self.rec_text('states').splitlines()), looks)

    def launcher_with(self, **consts):
        """A copy of the launcher, in this test's folder, with these constants (NAME=value lines) changed."""
        with open(LAUNCH) as f:
            text = f.read()
        for k, v in consts.items():
            text, n = re.subn(rf'^{k}=\S+$', f'{k}={v}', text, flags=re.M)
            self.assertEqual(n, 1, k)
        return Launcher.write(self, 'launch-copy.sh', text, 0o755)

    def test_span_ms_never_passes_its_cap(self):
        """Issue #656 (nit 6 of #649's lens A): span_ms prints at most its cap (the limit + 1 ms) and never lets bash's
        64-bit integers wrap: one guard does both now (the overflow guard and the clamp after it had no test, and a
        mutant without either stayed green). A sum that wraps to a minute without it ('584542046y 794h 1611616ms') is
        over; a time it cannot read prints nothing."""
        with open(LAUNCH) as f:
            fn = re.search(r'^span_ms\(\) \{\n.*?^\}\n', f.read(), re.M | re.S).group(0)
        for value, want in (('4min 59s', '299000'), ('5min', '300000'), ('5min 1us', '300001'), ('1h', '300001'),
                            ('999999999y', '300001'), ('999999999y 999999999y', '300001'),
                            ('584542046y 794h 1611616ms', '300001'), ('1min 584542046y', '300001'),
                            ('0.5s', '1000'), ('1fortnight', ''), ('', '0')):
            with self.subTest(value):
                got = subprocess.run(['bash', '-c', 'set -euo pipefail\n' + fn + 'span_ms "$1" 300000', 'x', value],
                                     capture_output=True, text=True, timeout=30)
                self.assertEqual((got.returncode, got.stdout.strip()), (0, want), got.stderr)

    def test_start_kills_a_unit_systemd_run_still_waits_for(self):
        """Issue #656 item 1: a drop-in with another Type= (oneshot; notify with TimeoutStartSec=infinity) keeps
        systemd-run waiting for the start job, and the agent's own limit (100 s) killed the launcher before it read
        the unit, which then ran unchecked (RuntimeMaxSec does not apply to a oneshot). systemd-run now has until
        START_BY seconds after the launcher began: past it the unit is killed and the start refused, and with too
        little time left (a long lock wait) nothing starts at all. State: the refused start leaves no environment
        file, its copy is prune's, as a start stopped half-way; a systemd-run that returns in time is checked as
        before (test_start_*); one that fails is test_start_kills_the_unit_of_a_systemd_run_that_failed."""
        self.write('bin/systemd-run', '#!/usr/bin/env bash\n'
                   'printf "%s\\n" "$@" > "$REC/systemd-run"\nexec sleep 60\n'.replace('$REC', self.rec), 0o755)
        launcher = self.launcher_with(START_BY=3, START_MIN=1)
        got = subprocess.run(['bash', launcher, 'start', self.NAME], input=self.INPUT, env=self.env(),
                             capture_output=True, text=True, timeout=30)   # before: it waited for systemd-run (60 s)
        self.assertNotEqual(got.returncode, 0)
        unit = f'fork-fleet-{self.NAME}.service'
        self.assertRegex(got.stderr, rf'start: {unit} did not start within [1-3]s \(the start still waited: a Type= '
                                     r'that is not exec\?\): a job could run on past its limit; killed and refused')
        self.assertEqual(self.rec_text('killed'), f'kill --signal=KILL -- {unit}\n')
        self.assertEqual(self.rec_text('stopped'), f'stop --no-block -- {unit}\n')
        self.assertIsNone(self.rec_text('shown'))   # nothing it could trust to read
        self.assertFalse(os.path.exists(self.path(f'run/{self.NAME}.env')))
        # No time left: refused before systemd-run.
        os.remove(os.path.join(self.rec, 'systemd-run'))
        got = subprocess.run(['bash', self.launcher_with(START_BY=0), 'start', 'fleet-vm-t3code-12'], input=self.INPUT,
                             env=self.env(), capture_output=True, text=True, timeout=30)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('START_BY (0 s) left too little time (under 10 s) to start and check a unit: refused',
                      got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))

    def test_start_kills_a_systemd_run_that_ignores_its_deadline(self):
        """#667 (lens B minor 4: mutants that stayed green): a systemd-run that ignores SIGTERM is killed 2 s after
        the deadline (timeout -k 2: without it the launcher waits as long as systemd-run does, past the agent's
        limit), exits 137, and that is the deadline too (did not start in time), not a failure of its own."""
        self.write('bin/systemd-run', '#!/usr/bin/env bash\n'
                   'printf "%s\\n" "$@" > "$REC/systemd-run"\ntrap "" TERM\nexec sleep 60\n'.replace('$REC', self.rec),
                   0o755)
        began = time.monotonic()
        got = subprocess.run(['bash', self.launcher_with(START_BY=3, START_MIN=1), 'start', self.NAME],
                             input=self.INPUT, env=self.env(), capture_output=True, text=True, timeout=30)
        self.assertLess(time.monotonic() - began, 20)
        unit = f'fork-fleet-{self.NAME}.service'
        self.assertEqual(got.returncode, 1, got.stderr)
        self.assertRegex(got.stderr, rf'start: {unit} did not start within [1-3]s .*; killed and refused')
        self.assertEqual(self.rec_text('killed'), f'kill --signal=KILL -- {unit}\n')

    def test_start_never_runs_systemd_run_with_too_little_time(self):
        """#667 (lens A nit 4, lens B minor 4): with less than START_MIN (10 s) left before START_BY, nothing starts.
        Never `timeout 0`, which is no deadline at all (a mutant that let wait be 0 stayed green: the old test's
        SECONDS was 1 or more by then), and never so little time that timeout could stop systemd-run after it asked
        for the unit but before systemd made it. bash takes SECONDS from its environment, which is how this test
        puts the launcher 80, 75 or 60 s into its run (the agent's own environment is fixed and has none)."""
        for i, (secs, starts) in enumerate(((80, False), (75, False), (90, False), (60, True))):
            with self.subTest(seconds=secs):
                name = f'fleet-vm-t3code-{140 + i}'
                with suppress(FileNotFoundError):
                    os.remove(os.path.join(self.rec, 'systemd-run'))
                got = subprocess.run(['bash', LAUNCH, 'start', name], input=self.INPUT,
                                     env={**self.env(), 'SECONDS': str(secs)}, capture_output=True, text=True,
                                     timeout=60)
                if starts:
                    self.assertEqual(got.returncode, 0, got.stderr)
                    args = self.rec_text('systemd-run').splitlines()
                    self.assertEqual(args[args.index('--unit') + 1], f'fork-fleet-{name}')
                    continue
                self.assertNotEqual(got.returncode, 0)
                self.assertRegex(got.stderr, rf'start: ({secs}|{secs + 1}|{secs + 2})s in already, START_BY \(80 s\) '
                                             r'left too little time \(under 10 s\) to start and check a unit: refused')
                self.assertIsNone(self.rec_text('systemd-run'))
                self.assertFalse(os.path.exists(self.path(f'run/{name}.env')))

    def test_start_kills_the_unit_of_a_systemd_run_that_failed(self):
        """#667 (the major of both lenses): systemd-run without --no-block fails whenever the start job does (failed,
        timeout), after the unit was made and run.sh ran, and a drop-in (KillMode=none with a failing ExecStartPost=)
        can leave the job running in a failed unit, past RuntimeMaxSec and unchecked. Before, any exit but the
        deadline's was "its own" and nothing was killed; now it is killed and refused like any other, with
        systemd-run's own exit when the kill worked. A failed unit whose cgroup stays (KillMode=none: what it started
        is left in it) is not killed and says so. State: a systemd-run that never made the unit (D-Bus, say) has
        nothing to kill (the kill fails: no such unit) and nothing left: gone; and the kill can reach no other
        start's unit (a name that ran already is refused before, test_a_name_that_ran_already_is_refused)."""
        launcher = self.quick_looks()
        unit = 'fork-fleet-{}.service'
        for i, (cgroups, kill_fails, code, says) in enumerate((
                (None, False, 3, 'killed and refused'),
                (None, True, 1, 'gone and refused'),
                ('/system.slice/' + unit + '\n', False, 1,
                 'could not kill it (ActiveState=failed, but processes left in ControlGroup=/system.slice/' + unit +
                 '): refused; kill it by hand: systemctl kill --signal=KILL -- ' + unit))):
            name = f'fleet-vm-t3code-{150 + i}'
            with self.subTest(cgroups=cgroups, kill_fails=kill_fails):
                for f in ('killed', 'stopped', 'states', 'cgroup', 'kill-fails', 'shown'):
                    with suppress(FileNotFoundError):
                        os.remove(os.path.join(self.rec, f))
                self.write('rec/systemd-run-exit', str(code), 0o644)
                self.write('rec/active-state', 'failed\n', 0o644)
                if cgroups is not None:
                    self.write('rec/cgroup', cgroups.replace('{}', name), 0o644)
                if kill_fails:
                    self.write('rec/kill-fails', '', 0o644)
                got = self.launch('start', name, stdin=self.INPUT, launcher=launcher)
                self.assertIn(f'start: fork-fleet-{name}.service failed to start (its start exited {code}): what '
                              'it started could run on, unchecked; ' + says.replace('{}', name), got.stderr)
                self.assertEqual(got.returncode, 1 if cgroups else code, got.stderr)
                self.assertEqual(self.rec_text('killed'), f'kill --signal=KILL -- fork-fleet-{name}.service\n')
                self.assertEqual(self.rec_text('stopped'), f'stop --no-block -- fork-fleet-{name}.service\n')
                self.assertIsNone(self.rec_text('shown'))   # never read as if it ran: it did not start
                self.assertFalse(os.path.exists(self.path(f'run/{name}.env')))
        os.remove(os.path.join(self.rec, 'systemd-run-exit'))

    def test_start_says_killed_only_once_the_runner_user_has_no_process(self):
        """#667 (lens B minor 2): older systemd lets a stopped unit's cgroup go whatever is left in it, so a
        KillMode=process leftover shows inactive with no ControlGroup. kill_unit also asks pgrep for the runner user's
        processes (each job has a user of its own, free_user): any left, or a pgrep that fails, is "could not kill
        it". State: processes that are still there on every look are never killed."""
        launcher = self.quick_looks()
        uid = pwd.getpwnam(self.USERS[0]).pw_uid
        for i, (leaves, says) in enumerate(((f'procs-{uid}', f'no ControlGroup; {self.USERS[0]} has processes left'),
                                            ('pgrep-fails', 'no ControlGroup; pgrep failed (2)'))):
            name = f'fleet-vm-t3code-{160 + i}'
            with self.subTest(leaves):
                for f in ('killed', 'states', 'kill-leaves', 'pgrep-fails', f'procs-{uid}', 'pgrep', 'units'):
                    with suppress(FileNotFoundError):
                        os.remove(os.path.join(self.rec, f))
                self.write('rec/timeouts', shown(TimeoutStopUSec='infinity'), 0o644)
                self.write('rec/kill-leaves', leaves, 0o644)
                got = self.launch('start', name, stdin=self.INPUT, launcher=launcher)
                self.assertEqual(got.returncode, 1, got.stderr)
                self.assertIn(f'could not kill it (ActiveState=inactive, {says}): refused; kill it by hand', got.stderr)
                self.assertEqual(len(self.rec_text('states').splitlines()), 10)
                self.assertIn(f'{uid}\n' * 10, self.rec_text('pgrep'))
        for f in ('kill-leaves', 'pgrep-fails', f'procs-{uid}', 'timeouts'):
            with suppress(FileNotFoundError):
                os.remove(os.path.join(self.rec, f))

    def test_start_bounds_each_systemctl_call_of_its_check_and_kill(self):
        """#667 (both lenses' nit on the time budget): a systemctl that never answers (D-Bus defaults to 25 s a call,
        and kill_unit makes up to 12) cannot hold start past KILL_BY: each call runs at most CALL_MAX and none past
        KILL_BY, and a call that runs out fails closed (could not kill it, the kill failed)."""
        self.write('bin/systemd-run', '#!/usr/bin/env bash\nexec sleep 60\n', 0o755)
        self.write('rec/systemctl-hangs', '', 0o644)
        began = time.monotonic()
        got = subprocess.run(['bash', self.launcher_with(START_BY=3, START_MIN=1, KILL_BY=7, CALL_MAX=2), 'start',
                              self.NAME], input=self.INPUT, env=self.env(), capture_output=True, text=True, timeout=30)
        took = time.monotonic() - began
        os.remove(os.path.join(self.rec, 'systemctl-hangs'))
        self.assertLess(took, 7 + 4, got.stderr)   # KILL_BY, SECONDS's rounding, the last call and its KILL
        self.assertEqual(got.returncode, 1, got.stderr)
        self.assertIn(f'fork-fleet-{self.NAME}.service did not start within', got.stderr)
        self.assertIn('could not kill it (unreadable; the kill failed): refused', got.stderr)

    def test_start_by_is_under_the_agents_start_limit(self):
        """Issue #656, #667 (both lenses' nit: the real budget): systemd-run's TERM comes at START_BY and its KILL 2 s
        later (timeout -k 2), and bash's SECONDS may be up to 1 s behind; then at least 5 s to kill and look before
        KILL_BY. The last systemctl call may begin just before KILL_BY (1 s, and its KILL 1 s later), and the refusal
        must still come at least 5 s inside the agent's own limit for `start` (fork-fleet-desk-wire.py's VERBS).
        START_MIN is never 0 (`timeout 0` is no deadline) and CALL_MAX gives a call time to answer."""
        with open(LAUNCH) as f:
            text = f.read()
        n = {k: int(re.search(rf'^{k}=(\d+)$', text, re.M).group(1))
             for k in ('START_BY', 'START_MIN', 'KILL_BY', 'CALL_MAX')}
        self.assertIn('  timeout -k 2 "$wait" "$SYSTEMD_RUN" ', text)
        self.assertIn('  timeout -k 1 "$t" "$SYSTEMCTL" "$@"\n', text)
        wire = importlib.util.spec_from_file_location('wire656', os.path.join(HERE, 'fork-fleet-desk-wire.py'))
        mod = importlib.util.module_from_spec(wire)
        wire.loader.exec_module(mod)
        self.assertLessEqual(n['START_BY'] + 2 + 1 + 5, n['KILL_BY'])
        self.assertGreaterEqual(mod.VERBS['start'][2] - (n['KILL_BY'] + 1 + 1 + 1), 5)
        self.assertGreaterEqual(n['START_MIN'], 10)
        self.assertTrue(1 <= n['CALL_MAX'] <= n['KILL_BY'] - n['START_BY'] - 3)
        # kill_unit's wait between looks: half a second, as the agent's budget above counts it (tests use a copy).
        self.assertIn('\nKILL_TRIES=10\nKILL_LOOK=0.5\n', text)
        self.assertIn('    sleep "$KILL_LOOK"\n', text)

    def test_start_stop_max_is_the_walls_own(self):
        """Issue #365 item 1: start's STOP_MAX and the walls' are one number (each refuses what the other would)."""
        with open(LAUNCH) as f:
            ours = re.findall(r'^STOP_MAX=(\d+)$', f.read(), re.M)
        with open(os.path.join(HERE, 'fork-fleet-walls', 'linux')) as f:
            walls = re.findall(r'^STOP_MAX = (\d+)', f.read(), re.M)
        self.assertEqual(len(ours), 1)
        self.assertEqual(ours, walls)

    def test_the_dispatchers_host_drives_it(self):
        pool = dict(POOLS[WAITING], launch=['bash', LAUNCH])
        host = ff.Host(pool, run=partial(subprocess.run, env=self.env()))
        host.start(f'{pool["label"]}-11', ff.runner_env('A' * 4000, a_run()))
        self.assertIn('FORK_FLEET_RUN=5', self.rec_text('env'))
        self.write('rec/units', f'fork-fleet-{pool["label"]}-11.service loaded active running x\n', 0o644)
        self.assertEqual(host.units(), {f'{pool["label"]}-11'})
        self.assertTrue(host.fits(1024))
        self.assertFalse(host.fits(8192))
        host.stop(f'{pool["label"]}-11')
        host.prune()
        with self.assertRaises(ff.HostError):
            host.start(f'{pool["label"]}-11', ff.runner_env('A', a_run()))   # that copy is still there

    def test_start_refuses_bad_input(self):
        good = dict(line.split('=', 1) for line in self.INPUT.splitlines())
        lines = lambda **over: ''.join(f'{k}={v}\n' for k, v in {**good, **over}.items() if v is not None)
        cases = {
            'the hook set from the input': (self.INPUT + 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/tmp/x\n', 'unexpected'),
            'another variable': (self.INPUT + 'PATH=/tmp\n', 'unexpected'),
            'a line twice': (self.INPUT + 'FORK_FLEET_RUN=6\n', 'twice'),
            'no attempt': (lines(FORK_FLEET_ATTEMPT=None), 'needs'),
            'nothing': ('', 'needs'),
            'a config with a space': (lines(ACTIONS_RUNNER_INPUT_JITCONFIG='a b'), 'not well formed'),
            'a config with a substitution': (lines(ACTIONS_RUNNER_INPUT_JITCONFIG='$(id)'), 'not well formed'),
            'an empty config': (lines(ACTIONS_RUNNER_INPUT_JITCONFIG=''), 'not well formed'),
            'a config too long': (lines(ACTIONS_RUNNER_INPUT_JITCONFIG='A' * 65537), 'not well formed'),
            'run 0': (lines(FORK_FLEET_RUN='0'), 'not well formed'),
            'a run that is no number': (lines(FORK_FLEET_RUN='5x'), 'not well formed'),
        }
        for name, (stdin, word) in cases.items():
            with self.subTest(name):
                got = self.launch('start', self.NAME, stdin=stdin)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(word, got.stderr)
                self.assertNotIn(self.JIT, got.stderr)
        for bad in ('../x-1', 'Fleet-1', 'fleet-vm', 'a' * 70 + '-1', '-1', 'x-1/y'):
            with self.subTest(bad):
                got = self.launch('start', bad, stdin=self.INPUT)
                self.assertIn('not a runner name', got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))

    def test_the_longest_config_is_taken(self):
        got = self.launch('start', self.NAME, stdin=self.INPUT.replace(self.JIT, 'A' * 65536))
        self.assertEqual(got.returncode, 0, got.stderr)

    def refused(self, word, *args, stdin=None):
        got = self.launch(*(args or ('start', self.NAME)), stdin=self.INPUT if stdin is None else stdin)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn(word, got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))
        return got

    def test_a_job_sees_only_the_allow_list(self):
        """Fix round 1 (#191, security minor 3), the one mount rule (fork-fleet-job-paths.txt, read by job_fs): the
        unit's root is an empty folder of its own holding only the list's symlinks, and of this host's files it gets
        the list's paths (one mount each, read-only), ALLOW_PATHS's, the hook and its copy, nothing else. So a drive
        mounted anywhere else (a Windows drive at /c, a share at /data, /mnt, /media) is not in it, before or after the
        job starts, and the host's /run (WSL's interop sockets) is a new, empty one. LauncherAsRoot proves it for real
        (hidden_from_job)."""
        extra = '/var/cache'
        self.conf(ALLOW_PATHS=f'{extra},/no-such-fork-fleet-path')
        self.start(self.NAME)
        dest, root = self.path(f'var/runners/{self.NAME}'), self.path(f'run/{self.NAME}.root')
        args = self.rec_text('systemd-run').splitlines()
        props = [args[i + 1] for i, a in enumerate(args) if a == '-p']
        self.assertIn(f'RootDirectory={root}', props)
        self.assertIn('MountFlags=private', props)
        binds = [x.split(':')[0] for p in props if p.startswith(('BindReadOnlyPaths=', 'BindPaths='))
                 for x in p.split('=', 1)[1].split()]
        self.assertEqual(sorted(binds), sorted([*map(os.path.realpath, self.allowed([extra])), dest,
                                                os.path.realpath(self.path('resolv.conf'))]))
        self.assertIn('TemporaryFileSystem=/run /dev/shm:size=1G,mode=1777 /tmp:size=1G,mode=1777 '
                      '/var/tmp:size=1G,mode=1777', props)
        links = {os.path.join('/', os.path.relpath(os.path.join(d, x), root)): os.readlink(os.path.join(d, x))
                 for d, dirs, files in os.walk(root) for x in dirs + files if os.path.islink(os.path.join(d, x))}
        resolv = os.path.realpath('/etc/resolv.conf')   # issue #243: no whole /etc, so its link is the launcher's
        self.assertEqual(links, {p: os.readlink(p) for p in job_paths() if os.path.islink(p)} |
                         ({'/etc/resolv.conf': resolv} if resolv != '/etc/resolv.conf' else {}))
        for d, dirs, files in os.walk(root):
            for x in files:
                p = os.path.join(d, x)
                self.assertTrue(os.path.islink(p) or p in [f'{root}/etc/{n}' for n in ('passwd', 'group', 'hosts')], p)
        self.write('rec/units', '', 0o644)
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertFalse(os.path.lexists(root))   # it goes with its unit

    def test_every_folder_of_a_jobs_root_is_open_to_its_user(self):
        """#667 (shellcheck SC2174): a listed path that is a link here, two folders down (/usr/share/a/b), is made in
        the unit's root with each folder on the way open to the job (0755), though the launcher runs with umask 077:
        `mkdir -p -m` sets the last folder's mode only, so the ones above it were root's alone and the job could not
        reach the link. Any such link of this host's /usr/share does (none there: skipped). Started again over the
        same root (made anew, #408), the same."""
        def entries(d):
            try:
                return sorted(os.scandir(d), key=lambda e: e.name)
            except OSError:
                return []
        link = next((c.path for a in entries('/usr/share') if a.is_dir(follow_symlinks=False)
                     for b in entries(a.path) if b.is_dir(follow_symlinks=False)
                     for c in entries(b.path) if c.is_symlink() and re.fullmatch(r'(/[A-Za-z0-9._@+-]+)+', c.path)),
                    None)
        if link is None:
            self.skipTest('no link two folders down in /usr/share here')
        self.conf(ALLOW_PATHS=link)
        root = self.path(f'run/{self.NAME}.root')
        for n in range(2):
            with self.subTest(start=n):
                if n:
                    shutil.rmtree(self.path(f'var/runners/{self.NAME}'))
                    self.write('rec/units', f'fork-fleet-{self.NAME}.service loaded failed failed x\n', 0o644)
                self.start(self.NAME)
                self.assertEqual(os.readlink(root + link), os.readlink(link))
                folders = [d for d, dirs, files in os.walk(root)]
                self.assertIn(os.path.dirname(root + link), folders)
                self.assertEqual({d: oct(stat.S_IMODE(os.stat(d).st_mode)) for d in folders},
                                 {d: oct(0o755) for d in folders})

    def test_the_jobs_resolv_conf_on_either_kind_of_host(self):
        """Issue #370 item 5 (#360 lens security-b m2): job_fs's two resolv.conf branches, on any host (the fake
        readlink says where this host's /etc/resolv.conf leads). A plain file: the jobs' file is bound at
        /etc/resolv.conf, a mount point of its own, with no link there. A link (systemd-resolved's, into /run): the
        jobs' file is bound at its target, and the unit's root links /etc/resolv.conf to it, as no whole /etc brings
        that link any more (issue #243). The host's kind changed between two starts of one unit name (a WSL distro
        told to stop making its link, or told to make it again): the root is made anew, with no link left from before
        and the new one made. Issue #408 item 3: one name for every start, so the starts share a root. The first unit
        has ended and its copy is gone, but its root is still there and the unit is still loaded (so no prune takes
        the root): job_fs itself must make it anew. A target that is no plain path: refused before any unit
        starts."""
        self.write('rec/resolv-target', '/run/x y/resolv.conf\n', 0o644)
        self.refused('/etc/resolv.conf leads to /run/x y/resolv.conf: not a plain file path')
        resolv = os.path.realpath(self.path('resolv.conf'))
        listed = {p: os.readlink(p) for p in job_paths() if os.path.islink(p)}
        name = self.NAME
        for n, target in enumerate(('/run/systemd/resolve/stub-resolv.conf', '/etc/resolv.conf',
                                    '/run/systemd/resolve/stub-resolv.conf')):
            with self.subTest(n=n, target=target):
                self.write('rec/resolv-target', target + '\n', 0o644)
                if n:
                    # Still loaded (once, as the last start's user: the other slot's user is free), so prune
                    # keeps its root; its copy gone, so start does not refuse the name.
                    shutil.rmtree(self.path(f'var/runners/{name}'))
                    self.write('rec/units', f'fork-fleet-{name}.service loaded failed failed x\n', 0o644)
                    self.assertTrue(os.path.isdir(self.path(f'run/{name}.root')))
                self.start(name)
                args = self.rec_text('systemd-run').splitlines()
                props = [args[i + 1] for i, a in enumerate(args) if a == '-p']
                self.assertIn(f'BindReadOnlyPaths={resolv}:{target}', props)
                self.assertEqual([p for p in props if p.startswith('BindReadOnlyPaths=') and resolv in p],
                                 [f'BindReadOnlyPaths={resolv}:{target}'])
                root = self.path(f'run/{name}.root')
                links = {os.path.join('/', os.path.relpath(os.path.join(d, x), root)): os.readlink(os.path.join(d, x))
                         for d, dirs, files in os.walk(root) for x in dirs + files
                         if os.path.islink(os.path.join(d, x))}
                self.assertEqual(links, listed | ({} if target == '/etc/resolv.conf' else {'/etc/resolv.conf': target}))
                if target == '/etc/resolv.conf':
                    self.assertFalse(os.path.lexists(os.path.join(root, 'etc/resolv.conf')))

    def test_a_path_that_may_hold_data_is_never_allowed(self):
        """ALLOW_PATHS and the list itself: a plain absolute path, never one a job has its own of or that holds
        data of this host's; the list is root's only."""
        for bad in ('/home/x', '/root', '/tmp/x', '/run/x', '/proc', '/mnt/x', '/media/x', '/srv/x', '/a/../b',
                    '/a/./b', 'usr', '/a:b', '/a b'):
            with self.subTest(bad):
                self.conf(ALLOW_PATHS=bad)
                got = self.launch('start', self.NAME, stdin=self.INPUT)
                self.assertNotEqual(got.returncode, 0)
                self.assertIsNone(self.rec_text('systemd-run'))
        self.conf()
        os.chmod(self.job_paths, 0o664)
        self.refused('must be writable by its owner only')
        os.chmod(self.job_paths, 0o644)
        with open(self.job_paths, 'a') as f:
            f.write('/home\n')
        self.refused('a job never sees it from this host')

    def test_a_link_above_a_path_is_followed_before_any_check(self):
        """Fix round 2 (#191 security re-check R1, #194 both lenses' major): a symlink in a folder above a path
        (systemd follows it in a bind's source) never leads a job past the checks. Each path, of the list, ALLOW_PATHS,
        the hook, resolv.conf and WORK_ROOT, is resolved to its real path first: that is checked and that is bound."""
        if not os.path.islink('/var/run') or not os.path.isdir('/var/run/lock'):
            self.skipTest('no /var/run -> /run link here')
        self.conf(ALLOW_PATHS='/var/run/lock')   # it leads to /run/lock: the host's own /run
        self.refused('(that is /run/lock): a job never sees it')
        self.conf()
        with open(self.job_paths, 'a') as f:
            f.write('/var/run/lock\n')
        self.refused('(that is /run/lock): a job never sees it')

    def test_each_bind_comes_from_the_real_path(self):
        """The hook, resolv.conf and WORK_ROOT reached through a linked folder are bound from where they really are
        (the source the probe and the per-OS walls check), never through the link."""
        for d in ('real/hook', 'real/resolv', 'real/work'):
            os.makedirs(self.path(d))
        for link, to in (('hl', 'real/hook'), ('rl', 'real/resolv'), ('wl', 'real/work')):
            os.symlink(self.path(to), self.path(link))
        os.chmod(self.path('real/hook'), 0o755)   # the hook's folder: its owner's alone (#208 N1)
        hook = self.write('real/hook/hook.sh', '#!/bin/sh\n', 0o755)
        resolv = self.write('real/resolv/resolv.conf', 'nameserver 1.1.1.1\n', 0o644)
        self.conf(HOOK=self.path('hl/hook.sh'), RESOLV_CONF=self.path('rl/resolv.conf'),
                  WORK_ROOT=self.path('wl/runners'))
        self.start(self.NAME)
        args = self.rec_text('systemd-run').splitlines()
        binds = [x for i, a in enumerate(args) if a == '-p' and args[i + 1].startswith(('BindReadOnlyPaths=',
                 'BindPaths=')) for x in args[i + 1].split('=', 1)[1].split()]
        self.assertIn(f'{hook}:{self.path("hl/hook.sh")}:norbind', binds)
        self.assertIn(f'{resolv}:{os.path.realpath("/etc/resolv.conf")}', binds)
        work = self.path(f'real/work/runners/{self.NAME}')
        self.assertIn(f'{work}:{work}:norbind', binds)
        self.assertTrue(os.path.isdir(work))
        self.assertFalse([b for b in binds if '/hl/' in b.split(':')[0] or '/rl/' in b or '/wl/' in b])

    def test_a_folder_others_may_swap_a_link_into_is_refused(self):
        """The race: once the path has no link, swapping one in between the check and the bind takes write access to
        a folder above it. A folder others may write that is not sticky (like /tmp is) lets anyone: refused."""
        os.mkdir(self.path('open'))
        os.chmod(self.path('open'), 0o777)
        hook = self.write('open/hook.sh', '#!/bin/sh\n', 0o755)
        self.conf(HOOK=hook)
        self.refused('which others may write')
        os.chmod(self.path('open'), 0o1777)   # sticky: only the owner may rename or remove what is in it
        # Fix round 4 (#208 N1): but the hook's own folder must be its owner's alone (anyone may add a file beside it
        # in a sticky one), so the hook goes one folder down; the sticky folder above it passes.
        self.refused(f'{self.path("open")} must be writable by its owner only')
        os.mkdir(self.path('open/own'), 0o755)
        self.conf(HOOK=self.write('open/own/hook.sh', '#!/bin/sh\n', 0o755))
        # PR #213 re-check 2 (security N5): in a sticky folder others may write, the folder below it must be root's
        # (here: this user's): another user who made it may rename it away and put a link in its place (a stat that
        # says so: the tests cannot chown).
        self.stat_owner('*/open/own')
        # #226 item 6: every folder on the way is checked for its owner now, sticky one above it or not.
        self.refused(f'{self.path("open/own")}, a folder of uid 4242')
        os.chmod(self.path('open'), 0o1775)   # its group, the same
        self.refused(f'{self.path("open/own")}, a folder of uid 4242')
        os.chmod(self.path('open'), 0o1777)
        self.stat_owner()
        self.start(self.NAME)

    def test_the_folder_rule_says_the_fix(self):
        """PR #213 re-check 2 (correctness observation): the refusal names the folder and the fix."""
        os.makedirs(self.path('grp/own'))
        os.chmod(self.path('grp/own'), 0o755)
        os.chmod(self.path('grp'), 0o775)
        self.conf(HOOK=self.write('grp/own/hook.sh', '#!/bin/sh\n', 0o755))
        g = self.path('grp')
        self.refused(f'which others may write (its group or all): they could swap a link into it (chmod go-w {g}, '
                     f'or make it sticky: chmod +t {g})')

    def test_a_path_through_a_link_another_user_may_repoint_is_refused(self):
        """#211: a link on the way to a bound path (the hook's among them) is root's (or, in these tests, the user's
        who runs the launcher), in a folder no other user may write: a link another user owns, or may swap, could
        be repointed between start's check and the job. Each link on the way is checked, not only the real path."""
        os.makedirs(self.path('real/hook'), 0o755)
        os.chmod(self.path('real/hook'), 0o755)
        self.write('real/hook/hook.sh', '#!/bin/sh\n', 0o755)
        os.mkdir(self.path('pub'))
        os.chmod(self.path('pub'), 0o777)   # not sticky: anyone may swap a link in it
        os.symlink(self.path('real/hook'), self.path('pub/hl'))
        self.conf(HOOK=self.path('pub/hl/hook.sh'))
        self.refused(f'goes through {self.path("pub/hl")}, in {self.path("pub")}, which others may write')
        os.symlink(self.path('pub/hl'), self.path('l2'))   # a link to a link: each one on the way is checked
        self.conf(HOOK=self.path('l2/hook.sh'))
        self.refused(f'goes through {self.path("pub/hl")}, in {self.path("pub")}')
        os.chmod(self.path('pub'), 0o755)
        # A link another user owns (a stat that says so: the tests cannot chown): that user could repoint it.
        self.stat_owner('*/pub/hl')
        self.refused(f'goes through {self.path("pub/hl")}, a link of uid 4242')
        self.stat_owner()
        os.chmod(self.path('pub'), 0o1777)   # sticky: only a link's owner may swap it, and that is this user (root)
        self.start(self.NAME)

    def test_a_link_in_a_folder_another_user_owns_or_its_group_may_write_is_refused(self):
        """Fix round 1 (#213 S7, C5): a root link is safe only in root's folder that only root may write (or a sticky
        one): the folder's owner may remove any link in it, and a group-writable folder lets every member swap it.
        Through start and through `paths`, as the doc says (step 1b: "in a folder only its owner may write")."""
        os.makedirs(self.path('real/hook'), 0o755)
        os.chmod(self.path('real/hook'), 0o755)
        self.write('real/hook/hook.sh', '#!/bin/sh\n', 0o755)
        os.mkdir(self.path('grp'))
        os.symlink(self.path('real/hook'), self.path('grp/hl'))
        self.conf(HOOK=self.path('grp/hl/hook.sh'))
        for mode in (0o775, 0o2775, 0o770, 0o730):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.path('grp'), mode)
                self.refused(f'goes through {self.path("grp/hl")}, in {self.path("grp")}, which others may write')
        os.chmod(self.path('grp'), 0o755)
        # The folder another user owns (a stat that says so: the tests cannot chown), sticky or not: that user may
        # remove the link and make another.
        self.stat_owner('*/grp')
        for mode in (0o755, 0o1777):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.path('grp'), mode)
                self.refused(f'goes through {self.path("grp/hl")}, in {self.path("grp")}, a folder of uid 4242')
        self.stat_owner()
        for mode, name in ((0o755, 'fleet-vm-t3code-11'), (0o1775, 'fleet-vm-t3code-12')):   # its owner's, or sticky
            with self.subTest(mode=oct(mode)):
                os.chmod(self.path('grp'), mode)
                self.start(name)

    def test_every_folder_above_a_bound_path_is_roots_or_this_users_and_slash_too(self):
        """#226 item 6: a folder above the real path that another user owns, closed (0755) or not, is that user's to
        rename entries in: they could move the hook's folder away and put a link in its place between the check and
        the bind. Only root's folders (or, in these tests, this user's) pass, and `/` is one of them."""
        os.makedirs(self.path('own/sub'))
        for d in ('own', 'own/sub'):
            os.chmod(self.path(d), 0o755)
        self.conf(HOOK=self.write('own/sub/hook.sh', '#!/bin/sh\n', 0o755))
        for folder, pattern in ((self.path('own'), '*/own'), ('/', '/')):
            with self.subTest(folder):
                self.stat_owner(pattern)
                self.refused(f', a folder of uid 4242: its owner could swap a link into it (only root\'s folders, or '
                             f'this user\'s: chown root: {folder}, or move the path out of it)')   # PR #240 fix 1
        self.stat_owner()
        self.start(self.NAME)

    def walls_root(self, conf, files=(), links=(), dirs=()):
        """A fake machine for `paths` (FORK_FLEET_WALLS_ROOT): its launch.conf, files, folders and links (relative,
        so they resolve inside it, as on the machine)."""
        root = self.path('machine')
        os.makedirs(root + '/etc/fork-fleet')
        for d in dirs:
            os.makedirs(root + d, exist_ok=True)
        for f, text in (*files, ('/etc/fork-fleet/launch.conf', conf)):
            os.makedirs(os.path.dirname(root + f), exist_ok=True)
            with open(root + f, 'w') as fh:
                fh.write(text)
            os.chmod(root + f, 0o644)
        for link, to in links:
            os.makedirs(os.path.dirname(root + link), exist_ok=True)
            os.symlink(to, root + link)
        for folder, _, _ in os.walk(root):   # as installed, any umask: a link's folder is its owner's alone
            os.chmod(folder, 0o755)
        return root

    def paths(self, root, conf='/etc/fork-fleet/launch.conf'):
        kit = self.path('kit')   # the launcher as installed: its list beside it, writable by its owner only
        if not os.path.isdir(kit):
            os.mkdir(kit)
            for f in (LAUNCH, os.path.join(os.path.dirname(LAUNCH), 'fork-fleet-job-paths.txt')):
                shutil.copy(f, kit)
                os.chmod(os.path.join(kit, os.path.basename(f)), 0o644)
        return subprocess.run(['bash', os.path.join(kit, os.path.basename(LAUNCH)), 'paths'], capture_output=True, text=True, timeout=60,
                              env={'PATH': '/usr/bin:/bin', 'FORK_FLEET_WALLS_ROOT': root,
                                   **({'FORK_FLEET_LAUNCH_CONF': conf} if conf else {})})

    def test_paths_is_what_job_fs_binds_with_every_link_resolved(self):
        """`paths` (read-only; what the per-OS walls check): each bound path and the real path it comes from, of
        the list, the hook (and its two files), WORK_ROOT and resolv.conf, on a fake machine. A line of the list
        through a link is bound from the real path; the lenses' cases are refused: a link to a Windows drive (/c),
        to /home, to a share; a link out of the machine."""
        conf = ('JOB_PATHS=/etc/fork-fleet/job-paths\nHOOK=/hl/hook.sh\nRESOLV_CONF=/rl/resolv.conf\n'
                'WORK_ROOT=/var/lib/ff/runners\n')
        root = self.walls_root(conf, files=(('/etc/fork-fleet/job-paths', '# list\n/usr\n/lib/x\n/bin\n'),
                                            ('/opt/ff/hook.sh', ''), ('/opt/ff/fork-fleet.py', ''),
                                            ('/run/r/resolv.conf', '')),
                               dirs=('/usr/lib/x', '/data/w', '/c/Users', '/home/u', '/data/s/x'),
                               links=(('/lib', 'usr/lib'), ('/bin', 'usr/bin'), ('/hl', 'opt/ff'), ('/rl', 'run/r'),
                                      ('/var/lib/ff', '../../data/w'), ('/opt/win', '../c'),
                                      ('/opt/h', '../home'), ('/usr/share/s', '../../data/s'), ('/opt/abs', '/')))
        got = self.paths(root)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.splitlines(), [
            '/usr /usr', '/lib/x /usr/lib/x', '/hl/hook.sh /opt/ff/hook.sh', '/hl/fork-fleet.py /opt/ff/fork-fleet.py',
            '/data/w/runners /data/w/runners', '/etc/resolv.conf /run/r/resolv.conf'])
        for allow, word in (('/opt/win/Users', '/opt/win/Users leads to /c/Users, which no line'),
                            ('/opt/h/u', '/opt/h/u (that is /home/u): a job never sees it'),
                            ('/usr/share/s/x', '/usr/share/s/x leads to /data/s/x, which no line'),
                            ('/opt/abs/usr', 'leads out of FORK_FLEET_WALLS_ROOT'),
                            ('/mnt/x', 'a job never sees it')):
            with self.subTest(allow):
                with open(root + '/etc/fork-fleet/launch.conf', 'w') as f:
                    f.write(conf + f'ALLOW_PATHS={allow}\n')
                got = self.paths(root)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(word, got.stderr)
                self.assertEqual(got.stdout, '')

    def test_paths_refuses_a_link_in_a_folder_its_group_may_write(self):
        """Fix round 1 (#213 S7): `paths` (what the walls read) refuses what start refuses: the hook through a root
        link in a folder its group may write, which any member could swap between the check and the job."""
        root = self.walls_root('HOOK=/opt/shared/hl/hook.sh\n', files=(('/opt/ff/hook.sh', ''),),
                               links=(('/opt/shared/hl', '../ff'),))
        self.assertEqual(self.paths(root).returncode, 0)
        os.chmod(root + '/opt/shared', 0o775)
        got = self.paths(root)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('/opt/shared/hl, in /opt/shared, which others may write', got.stderr)

    def test_paths_refuses_a_plain_folder_in_a_folder_its_group_may_write(self):
        """PR #213 re-check RS N5: a plain folder on the way to a bound path, in a folder its group may write, is
        refused as a link there is (closed_folder, one rule): a member could rename the folder away and put a link in
        its place between the check and the bind. Sticky, or only its owner may write: passes."""
        root = self.walls_root('HOOK=/opt/shared/ff/hook.sh\n', files=(('/opt/shared/ff/hook.sh', ''),))
        self.assertEqual(self.paths(root).returncode, 0)
        for mode in (0o775, 0o2775, 0o770, 0o757):
            with self.subTest(mode=oct(mode)):
                os.chmod(root + '/opt/shared', mode)
                got = self.paths(root)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn('/opt/shared/ff/hook.sh leads to /opt/shared/ff/hook.sh, under /opt/shared, which others '
                              'may write (its group or all)', got.stderr)
        for mode in (0o1775, 0o755):
            with self.subTest(mode=oct(mode)):
                os.chmod(root + '/opt/shared', mode)
                self.assertEqual(self.paths(root).returncode, 0, self.paths(root).stderr)

    def test_paths_refuses_a_bound_path_that_holds_data(self):
        """Fix round 3 (#191 re-check, correctness): the hook, its two files, WORK_ROOT and resolv.conf are bound into
        every job like the list's lines: one under /home, /root, /mnt, /media or /srv is refused, as written and once
        a link in a folder above is resolved. (Not /run, /tmp and the other own-or-none roots: systemd-resolved keeps
        resolv.conf in /run.)"""
        files = (('/home/o/kit/hook.sh', ''), ('/home/o/kit/fork-fleet.json', '{}'), ('/mnt/share/r/resolv.conf', ''),
                 ('/opt/ok/hook.sh', ''), ('/home/o/x.py', ''))
        dirs = ('/usr', '/srv/s')
        for name, conf, links, word in (
                ('hook to /home', 'HOOK=/opt/ff/hook.sh\n', (('/opt/ff', '../home/o/kit'),), '(that is /home/o/kit/hook.sh)'),
                ('resolv.conf to /mnt', 'RESOLV_CONF=/etc/ff/resolv.conf\n', (('/etc/ff', '../mnt/share/r'),),
                 '(that is /mnt/share/r/resolv.conf)'),
                ('WORK_ROOT to /srv', 'WORK_ROOT=/var/lib/ff/runners\n', (('/var/lib/ff', '../../srv/s'),),
                 '(that is /srv/s/runners)'),
                ('the file beside the hook to /home', 'HOOK=/opt/ok/hook.sh\n',
                 (('/opt/ok/fork-fleet.py', '../../home/o/x.py'),), '(that is /home/o/x.py)'),
                ('WORK_ROOT in /srv as written', 'WORK_ROOT=/srv/s/runners\n', (), '/srv/s/runners: a job never sees')):
            with self.subTest(name):
                if os.path.isdir(self.path('machine')):
                    shutil.rmtree(self.path('machine'))
                got = self.paths(self.walls_root(conf, files=files, links=links, dirs=dirs))
                self.assertNotEqual(got.returncode, 0, 'bound from a folder that holds data: ' + got.stdout)
                self.assertIn(word, got.stderr)
                self.assertIn('it holds data', got.stderr)
                self.assertEqual(got.stdout, '')

    def test_paths_shows_jobs_an_allow_list_of_etc_not_all_of_it(self):
        """Issue #243 item 1: the list names the few /etc entries builds need, never /etc itself. On a fake machine
        with a shadow-like file, a made-up secret, a private key folder and a backup tool's folder in /etc, `paths`
        (what job_fs binds) has the listed entries that are there and nothing else of /etc."""
        self.assertNotIn('/etc', job_paths())
        files = (('/etc/passwd', 'root:x:0:0::/root:/bin/sh\n'), ('/etc/group', 'root:x:0:\n'), ('/etc/hosts', ''),
                 ('/etc/nsswitch.conf', ''), ('/etc/ssl/certs/ca-certificates.crt', ''),
                 ('/etc/ssl/private/host.key', 'k'), ('/etc/shadow', 'root:$6$x:1::::::\n'),
                 ('/etc/fork-fleet-test-secret', 'hunter2\n'), ('/etc/restic/pw', 'hunter2\n'),
                 ('/etc/default/backup', 'RESTIC_PASSWORD=hunter2\n'), ('/usr/share/zoneinfo/UTC', ''))
        root = self.walls_root('', files=files, links=(('/etc/localtime', '../usr/share/zoneinfo/UTC'),))
        got = self.paths(root)
        self.assertEqual(got.returncode, 0, got.stderr)
        etc = sorted(x for x in got.stdout.splitlines() if x.startswith('/etc/') and 'resolv.conf' not in x)
        self.assertEqual(etc, ['/etc/nsswitch.conf /etc/nsswitch.conf', '/etc/ssl/certs /etc/ssl/certs'])
        for hidden in ('/etc ', 'shadow', 'secret', 'private', 'restic', 'default', 'passwd', 'group', 'hosts'):
            self.assertNotIn(hidden, got.stdout)

    def test_paths_refuses_all_of_etc_as_an_older_kit_lists_it(self):
        """Issue #243 item 4: an older kit's list (or a JOB_PATHS of one's own, or ALLOW_PATHS) that still names /etc
        whole is refused, by `paths` (the walls) and by start (no runner with the old view). Issue #594: the refusal
        names the way out where the line came from: re-run the installer for its own list (beside the launcher), else
        the JOB_PATHS file or ALLOW_PATHS in launch.conf, which no installer rewrites."""
        root = self.walls_root('JOB_PATHS=/etc/fork-fleet/job-paths\n',
                               files=(('/etc/fork-fleet/job-paths', '/usr\n/etc\n'), ('/etc/passwd', '')))
        got = self.paths(root)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('/etc: all of /etc is never in a job\'s view (an older kit\'s list?): take it out of '
                      f'{root}/etc/fork-fleet/job-paths (JOB_PATHS in /etc/fork-fleet/launch.conf)', got.stderr)
        self.assertNotIn('re-run the installer', got.stderr)
        self.assertEqual(got.stdout, '')
        with open(root + '/etc/fork-fleet/launch.conf', 'w') as f:
            f.write('ALLOW_PATHS=/etc\n')
        got = self.paths(root)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('/etc: all of /etc is never in a job\'s view (an older kit\'s list?): take it out of '
                      'ALLOW_PATHS in /etc/fork-fleet/launch.conf', got.stderr)
        with open(root + '/etc/fork-fleet/launch.conf', 'w') as f:
            f.write('')
        with open(self.path('kit/fork-fleet-job-paths.txt'), 'a') as f:   # the installer's own list, an old one
            f.write('/etc\n')
        got = self.paths(root)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('/etc: all of /etc is never in a job\'s view (an older kit\'s list?): re-run the installer',
                      got.stderr)
        self.write('job-paths.txt', '/usr\n/etc\n', 0o644)
        self.refused('all of /etc is never in a job\'s view')

    def test_start_refuses_a_work_root_that_holds_data_and_an_open_file_beside_the_hook(self):
        """Fix round 3 (#191 re-check nits): start, not only `paths`: WORK_ROOT under /srv is refused before anything
        is made; the two files beside the hook (every job sees them) must be writable by their owner only, as the hook
        is."""
        self.conf(WORK_ROOT='/srv/fork-fleet/runners')
        self.refused('it holds data')
        self.conf()
        for f in ('fork-fleet.py', 'fork-fleet.json'):
            with self.subTest(f):
                self.write(f, '', 0o666)
                self.refused(f'{f} must be writable by its owner only')
                os.chmod(self.path(f), 0o644)
        self.start(self.NAME)

    def test_start_refuses_a_hook_folder_others_may_write(self):
        """Fix round 4 (#208 security N1): the two files beside the hook are checked by start but bound later (if they
        exist then), so the hook's folder must be writable by its owner only: in a shared folder (sticky, as /var/tmp
        is, or not) another user could make fork-fleet.py there in between, and every job would run it."""
        for mode, why in ((0o1777, f'{self.d} must be writable by its owner only'),
                          (0o775, f'under {self.d}, which others may write'),   # its group: the same rule
                          (0o777, f'under {self.d}, which others may write')):   # real_path's rule, first
            with self.subTest(oct(mode)):
                os.chmod(self.d, mode)
                self.refused(why)
        os.chmod(self.d, 0o755)
        self.start(self.NAME)

    def test_paths_reads_the_conf_the_launcher_would(self):
        """Fix round 2 (#194 minor 2): one lookup of launch.conf, FORK_FLEET_LAUNCH_CONF's or the default; none at
        all is the defaults (a host not set up yet). The test knob is for `paths` as a user only."""
        root = self.walls_root('ALLOW_PATHS=/opt/tools\n', dirs=('/opt/tools', '/opt/other'),
                               files=(('/etc/other.conf', 'ALLOW_PATHS=/opt/other\n'),))
        self.assertIn('/opt/tools /opt/tools\n', self.paths(root).stdout)
        got = self.paths(root, '/etc/other.conf')
        self.assertIn('/opt/other /opt/other\n', got.stdout)
        self.assertNotIn('/opt/tools', got.stdout)
        os.remove(root + '/etc/fork-fleet/launch.conf')
        got = self.paths(root)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn('/var/lib/fork-fleet/runners /var/lib/fork-fleet/runners\n', got.stdout)
        self.assertIn('/etc/resolv.conf /etc/fork-fleet/resolv.conf\n', got.stdout)
        os.chmod(root + '/etc/other.conf', 0o666)
        self.assertIn('must be writable by its owner only', self.paths(root, '/etc/other.conf').stderr)
        self.conf()
        env = {**self.env(), 'FORK_FLEET_WALLS_ROOT': root}
        for args in (('start', self.NAME), ('check-net', 'https://example.com/', '127.0.0.1:1'), ('prune',)):
            with self.subTest(args):
                got = subprocess.run(['bash', LAUNCH, *args], env=env, capture_output=True, text=True, timeout=60)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn("FORK_FLEET_WALLS_ROOT is set: it is for the walls' tests only", got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))
        with open(root + '/etc/fork-fleet/launch.conf', 'w') as f:
            f.write('JOB_PATHS=job-paths\n')
        os.chmod(root + '/etc/fork-fleet/launch.conf', 0o644)
        self.assertIn('JOB_PATHS is a plain absolute path', self.paths(root).stderr)

    def test_a_configured_template_is_refused(self):
        for f in ('.env', '.path', '.runner', '.credentials', '.credentials_rsaparams'):
            with self.subTest(f):
                self.write(f'template/{f}', 'ACTIONS_RUNNER_HOOK_JOB_STARTED=\n', 0o644)
                self.refused(f'{f} exists')
                os.remove(self.path(f'template/{f}'))

    def test_a_template_others_may_change_is_refused(self):
        os.chmod(self.path('template/bin/Runner.Listener'), 0o775)
        self.refused('others may write')
        os.chmod(self.path('template/bin/Runner.Listener'), 0o755)
        os.chmod(self.path('template/bin'), 0o757)
        self.refused('others may write')

    def test_a_template_that_is_a_symlink_is_refused(self):
        os.rename(self.template, self.path('real'))
        os.symlink(self.path('real'), self.template)
        self.refused('symlink')

    def test_a_hook_others_may_change_is_refused(self):
        os.chmod(self.hook, 0o775)
        self.refused('writable by its owner only')

    def test_a_conf_others_may_change_is_refused(self):
        os.chmod(self.path('launch.conf'), 0o620)
        self.refused('writable by its owner only', 'active')

    def test_the_conf_is_read_never_run(self):
        mark = self.path('mark')
        self.conf(RUNNER_USERS=f'$(touch${{IFS}}{mark})')
        self.refused('not a list of user names')
        self.assertFalse(os.path.exists(mark))
        self.conf(extra='PATH=/tmp\n')
        self.refused('not a setting', 'active')
        self.conf(extra=f'HOOK=$(touch {mark})\n')
        self.refused('not a setting', 'active')
        self.assertFalse(os.path.exists(mark))

    def test_the_runner_user_must_be_a_user_of_its_own(self):
        for user in ('root', pwd.getpwuid(os.geteuid()).pw_name):
            with self.subTest(user):
                self.conf(RUNNER_USERS=f'nobody,{user}')
                self.refused('a user of its own')
        self.conf(RUNNER_USERS='nobody,nobody')
        self.refused('are one user')
        self.conf(RUNNER_USERS='nobody,fork-fleet-no-such-user')
        self.refused('no user fork-fleet-no-such-user')
        self.conf()
        self.write('linger/daemon', '', 0o644)
        self.refused('daemon lingers')

    def start(self, name):
        got = self.launch('start', name, stdin=self.INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        args = self.rec_text('systemd-run').splitlines()
        return args[args.index('--uid') + 1]

    def test_each_slot_runs_as_a_user_no_other_unit_runs_as(self):
        """Item 1: two runners at once never share a user (so never a HOME, TMPDIR or config)."""
        self.assertEqual([self.start('fleet-vm-t3code-11'), self.start('fleet-vm-t3code-12')], list(self.USERS))
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.refused('no slot is free', 'start', 'fleet-vm-t3code-13')
        self.write('rec/units', 'fork-fleet-fleet-vm-t3code-12.service loaded active running x\n', 0o644)   # 11 ended
        self.assertEqual(self.start('fleet-vm-t3code-14'), 'nobody')
        self.assertFalse(os.path.exists(self.path('var/runners/fleet-vm-t3code-11')))   # its copy went first
        os.remove(os.path.join(self.rec, 'user-fork-fleet-fleet-vm-t3code-12.service'))
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.refused('runs as no runner user', 'start', 'fleet-vm-t3code-15')

    def test_a_runner_users_leftover_processes_are_killed_first(self):
        uid = pwd.getpwnam('nobody').pw_uid
        self.write(f'rec/procs-{uid}', '', 0o644)
        self.assertEqual(self.start(self.NAME), 'nobody')
        self.assertEqual(self.rec_text('setpriv'), f'--reuid={uid} --regid={pwd.getpwnam("nobody").pw_gid} '
                                                   '--clear-groups -- /bin/bash --norc --noprofile -c kill -s KILL -- -1\n')
        self.write('rec/units', '', 0o644)
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.write(f'rec/procs-{uid}', '', 0o644)
        self.write('rec/procs-stay', '', 0o644)
        self.refused('processes of nobody are still running', 'start', 'fleet-vm-t3code-12')

    def test_the_copy_must_be_on_the_templates_filesystem(self):
        """cp -al hard-links: across filesystems it would fail half-way (or copy, writable by the job)."""
        shm = '/dev/shm'
        if not os.path.isdir(shm) or os.stat(shm).st_dev == os.stat(self.d).st_dev:
            self.skipTest('no second filesystem to test with')
        other = tempfile.mkdtemp(dir=shm)
        self.addCleanup(remove_tree, other)
        self.conf(WORK_ROOT=os.path.join(other, 'runners'))
        self.refused('must be on one filesystem')

    def test_ready(self):
        """Item 6: the template's runner against the newest release; fail closed."""
        major, minor, patch = map(int, NEWEST_RUNNER.split('.'))
        for newest, ok in ((NEWEST_RUNNER, True), (f'{major}.{minor - 1}.9', True), (f'{major}.{minor}.{patch + 1}', False),
                           (f'{major}.{minor + 1}.0', False), (f'{major + 1}.0.0', False)):
            with self.subTest(newest):
                got = self.launch('ready', newest)
                self.assertEqual(got.returncode == 0, ok, got.stderr)
                if not ok:
                    self.assertIn(f'actions/runner {NEWEST_RUNNER}, older than the newest release {newest}', got.stderr)
                    self.assertIn('`fork-fleet-launch.sh refresh` refreshes the template', got.stderr)
                    self.assertIn('host step 7', got.stderr)
        self.assertIn('not a version', self.launch('ready', 'v2.330.0;id').stderr)
        self.write('template/.fork-fleet-version', 'latest\n', 0o644)
        self.assertIn('not a version', self.launch('ready', NEWEST_RUNNER).stderr)
        self.refused('not a version')
        os.remove(self.path('template/.fork-fleet-version'))
        self.assertIn('has no .fork-fleet-version', self.launch('ready', NEWEST_RUNNER).stderr)
        self.refused('has no .fork-fleet-version')

    def test_a_name_that_ran_already_is_refused(self):
        self.assertEqual(self.launch('start', self.NAME, stdin=self.INPUT).returncode, 0)
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.refused('ran already')

    def test_a_failed_start_leaves_no_environment_file(self):
        self.write('rec/systemd-run-exit', '3', 0o644)
        got = self.launch('start', self.NAME, stdin=self.INPUT)
        self.assertNotEqual(got.returncode, 0)
        self.assertEqual([n for n in os.listdir(self.path('run')) if n.endswith('.env')], [])

    def test_root_never_writes_through_a_link_planted_in_run_dir(self):
        """Root opens RUN_DIR's files without following a link: launch.lock only read-only (flock needs no more), a
        job's .env only as a new file. A link planted there (by whatever could once write RUN_DIR) is refused, and the
        file it points to stays as it was (a plain `>` would truncate the job hook or launch.conf, as root)."""
        run = self.path('run')
        os.makedirs(run, 0o700)
        os.chmod(run, 0o700)
        with open(self.hook) as f:
            hook = f.read()
        for planted, verbs in (('launch.lock', (('prune',), ('start', self.NAME))),
                               (f'{self.NAME}.env', (('start', self.NAME),))):
            for target in (self.hook, self.path('made-by-root')):   # a file, and a dangling link
                for verb in verbs:
                    with self.subTest(planted=planted, target=target, verb=verb[0]):
                        os.symlink(target, f'{run}/{planted}')
                        try:
                            got = self.launch(*verb, stdin=self.INPUT if verb[0] == 'start' else '')
                        finally:
                            os.remove(f'{run}/{planted}')
                        self.assertNotEqual(got.returncode, 0)
                        self.assertIn(f'{run}/{planted}', got.stderr)
                        self.assertIsNone(self.rec_text('systemd-run'))
                        with open(self.hook) as f:
                            self.assertEqual(f.read(), hook)
                        self.assertFalse(os.path.lexists(self.path('made-by-root')))
        os.remove(f'{run}/launch.lock')   # made by the .env cases' start (a plain file)
        os.mkfifo(f'{run}/launch.lock')   # not a plain file: refused before it is opened (a FIFO would hang)
        got = self.launch('prune')
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('not a plain file', got.stderr)

    def test_active(self):
        self.write('rec/units', 'fork-fleet-fleet-vm-t3code-11.service loaded active running x\n'
                                'fork-fleet-bogus.service loaded active running x\n'
                                'fork-fleet-fleet-pc-t3code-12.service loaded deactivating stop-sigterm y\n', 0o644)
        got = self.launch('active')
        self.assertEqual((got.returncode, got.stdout), (0, 'fleet-vm-t3code-11\nfleet-pc-t3code-12\n'))
        self.write('rec/systemctl-fails', '', 0o644)
        self.assertNotEqual(self.launch('active').returncode, 0)

    def test_fits(self):
        free = 8388608 // 1024 - 2048
        self.assertEqual(self.launch('fits', str(free)).returncode, 0)
        self.assertEqual(self.launch('fits', str(free + 1)).returncode, 1)
        self.assertIn('not a number', self.launch('fits', '1e3').stderr)
        self.write('meminfo', 'MemTotal: 1 kB\n', 0o644)
        self.assertIn('no MemAvailable', self.launch('fits', '1').stderr)

    def test_fits_asks_the_free_script_too(self):
        """FREE_COMMAND (free/v1, fork-kit/common/FREE.md): after the memory rule, its answer through FREE_CHECK."""
        with open(os.path.join(HERE, '..', '..', 'fork-kit', 'common', 'free_contract.py')) as f:
            reader = self.write('free_contract.py', f.read(), 0o644)
        script = self.path('free')
        self.conf(FREE_COMMAND=script, FREE_CHECK=reader)
        free = 8388608 // 1024 - 2048

        def answer(code, **facts):
            at = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            body = json.dumps({'v': 1, 'free': code == 0, 'at': at, **facts})
            self.write('free', f"#!/bin/sh\necho '{body}'\n: > {self.rec}/free-ran\nexit {code}\n", 0o755)
        answer(0)
        self.assertEqual(self.launch('fits', str(free)).returncode, 0)
        answer(75, reason='a game is running')
        got = self.launch('fits', '1')
        self.assertEqual(got.returncode, 75)
        self.assertIn('busy: a game is running', got.stderr)
        answer(0, memory={'freeMb': 1000})
        self.assertNotEqual(self.launch('fits', '1001').returncode, 0)
        self.assertEqual(self.launch('fits', '1000').returncode, 0)
        answer(3)
        self.assertIn('not available: exit 3', self.launch('fits', '1').stderr)
        answer(0)
        os.remove(self.path('rec/free-ran'))
        self.assertEqual(self.launch('fits', str(free + 1)).returncode, 1)
        self.assertFalse(os.path.exists(self.path('rec/free-ran')), 'the memory rule says no first')
        os.chmod(reader, 0o666)
        self.assertIn('writable by its owner only', self.launch('fits', '1').stderr)
        os.chmod(reader, 0o644)
        self.conf(FREE_COMMAND='free')
        self.assertIn('plain absolute paths', self.launch('fits', '1').stderr)

    def test_stop(self):
        self.assertEqual(self.launch('stop', self.NAME).returncode, 0)
        self.assertEqual(self.rec_text('stopped'), f'stop -- fork-fleet-{self.NAME}.service\n')
        self.assertIn('not a runner name', self.launch('stop', '*').stderr)

    def test_prune(self):
        root, run = self.path('var/runners'), self.path('run')
        for d in (root, run, self.path('elsewhere')):
            os.makedirs(d)
            os.chmod(d, 0o755)   # whatever this machine's umask is
        for name in ('fleet-vm-t3code-11', 'fleet-vm-t3code-12', 'notes'):
            os.makedirs(f'{root}/{name}/_work')
        self.write('run/fleet-vm-t3code-12.env', 'x', 0o600)
        os.symlink(self.path('elsewhere'), f'{root}/fleet-vm-t3code-13')
        self.write('rec/units', 'fork-fleet-fleet-vm-t3code-11.service loaded active running x\n', 0o644)
        self.write('rec/systemctl-fails', '', 0o644)
        self.assertNotEqual(self.launch('prune').returncode, 0)   # no unit list: nothing is removed
        self.assertEqual(len(os.listdir(root)), 4)
        os.remove(os.path.join(self.rec, 'systemctl-fails'))
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual(sorted(os.listdir(root)), ['fleet-vm-t3code-11', 'fleet-vm-t3code-13', 'notes'])
        self.assertEqual(os.listdir(run), ['launch.lock'])
        self.assertTrue(os.path.isdir(self.path('elsewhere')))

    def test_prune_removes_a_deep_tree_and_names_a_copy_it_cannot(self):
        """Issue #929 item 1: a job's copy that holds a tree 1500 folders deep (a path past PATH_MAX, 4096 bytes) is
        removed like any other (rm walks it with no call and no open folder per level). A copy rm cannot remove (here
        a folder this user may not write; for root, a mount or another file system in it) keeps none of the others:
        they go, and prune fails naming it, on every pass until it is gone; then prune passes again."""
        root = self.path('var/runners')
        os.makedirs(root)
        for name in ('fleet-vm-t3code-11', 'fleet-vm-t3code-12', 'fleet-vm-t3code-13'):
            os.makedirs(f'{root}/{name}/home')
        deep_tree(f'{root}/fleet-vm-t3code-11/home')
        self.write('rec/units', '', 0o644)
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual(os.listdir(root), [])
        for name in ('fleet-vm-t3code-11', 'fleet-vm-t3code-12', 'fleet-vm-t3code-13'):
            os.makedirs(f'{root}/{name}/home')
        stuck = f'{root}/fleet-vm-t3code-12/home'
        open(f'{stuck}/f', 'w').close()
        os.chmod(stuck, 0o555)
        self.addCleanup(lambda: os.path.isdir(stuck) and os.chmod(stuck, 0o755))   # rmtree can then remove it
        for _ in range(2):   # the next pass the same
            got = self.launch('prune')
            self.assertNotEqual(got.returncode, 0)
            self.assertIn(f'prune: could not remove {root}/fleet-vm-t3code-12 ', got.stderr)
            self.assertEqual(os.listdir(root), ['fleet-vm-t3code-12'])
        os.chmod(stuck, 0o755)   # removed by hand
        got = self.launch('prune')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(os.listdir(root), [])

    def test_a_work_root_on_btrfs_is_refused(self):
        """A job can make a btrfs subvolume in its copy, which prune's rm never enters, and one copy that stays closes
        every pool of the host: so no verb that uses WORK_ROOT runs on btrfs, and nothing is started. (stat's answer is
        faked: a btrfs mount needs root.)"""
        self.write('bin/stat', '#!/bin/sh\ncase "$*" in "-f -c %T -- "*) echo btrfs; exit 0 ;; esac\n'
                               'exec /usr/bin/stat "$@"\n', 0o755)
        for args in (('prune',), ('start', self.NAME)):
            with self.subTest(args[0]):
                got = self.launch(*args, stdin=self.INPUT)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(f'WORK_ROOT {os.path.realpath(self.path("var/runners"))} is on btrfs: refused', got.stderr)
                self.assertIsNone(self.rec_text('systemd-run'))

    # Issue #1157 phase 2b: the own CI lane's verbs (fork-kit/ci-lane/README.md, The launcher's side).
    LANE_SHA = 'ab' * 20
    LANE_NAME = f'lane-{"ab" * 6}-kit-2-1'
    LANE_INPUT = f'FORK_LANE_SHA={LANE_SHA}\nFORK_LANE_PART=kit\nFORK_LANE_SHARD=2/3\nFORK_LANE_ATTEMPT=1\n'
    LANE_REPO = 'https://github.com/owner/repo'
    LANE_RECORDS = {'v': 1, 'sha': LANE_SHA, 'job': 'lane-kit', 'run_attempt': 1, 'owed': ['a'], 'results': []}

    def lane_unit(self, state, result='exit-code', how=1, status=100, user='nobody', sha=LANE_SHA):
        """The lane unit as `systemctl show` prints it (the fake systemctl's $REC/lane-show), and the whole commit
        lane-start kept in its root (RUN_DIR/NAME.root/fork-lane.sha)."""
        self.write('rec/lane-show', f'LoadState=loaded\nActiveState={state}\nResult={result}\nExecMainCode={how}\n'
                                    f'ExecMainStatus={status}\nUser={user}\n', 0o644)
        os.makedirs(self.path(f'run/{self.LANE_NAME}.root'), exist_ok=True)
        if sha is not None:
            self.write(f'run/{self.LANE_NAME}.root/fork-lane.sha', f'{sha}\n', 0o644)

    def lane_copy(self, files=None):
        """The lane job's copy with its out folder (one records file unless files says otherwise), all of it this
        test's user's, whom the fake id names as the runner user."""
        out = self.path(f'var/runners/{self.LANE_NAME}/out')
        os.makedirs(out)
        for d in (self.path('var'), self.path('var/runners')):
            os.chmod(d, 0o755)
        for name, text in (files if files is not None else
                           {'part-2of3-fork-kit_.json': json.dumps(self.LANE_RECORDS, indent=1)}).items():
            with open(os.path.join(out, name), 'w') as f:
                f.write(text)
        self.write('rec/id-u-nobody', f'{os.getuid()}\n', 0o644)
        return out

    def lane_result(self):
        got = self.launch('lane-result', self.LANE_NAME)
        self.assertEqual(got.returncode, 0, got.stderr)
        return json.loads(got.stdout)

    def test_lane_start(self):
        """A lane job starts in a runner's walls: the same systemd-run, sandbox and limits, as a free runner user. No
        runner (no template needed): an empty copy, the lane job in the unit's own root (root's, read-only there),
        the commit, part, shard, attempt and LANE_REPO from a root-only file, and its unit kept once it ended
        (CollectMode=inactive) for lane-result."""
        self.conf(LANE_REPO=self.LANE_REPO)
        shutil.rmtree(self.template)
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        run_dir, dest = self.path('run'), self.path(f'var/runners/{self.LANE_NAME}')
        self.assertEqual(self.rec_text('systemd-run').splitlines(), [
            '--quiet', '--unit', f'fork-fleet-{self.LANE_NAME}', '--uid', 'nobody', '--working-directory', dest,
            '-p', 'Type=exec', '-p', 'KillMode=control-group', '-p', 'CollectMode=inactive',
            '-p', f'EnvironmentFile={run_dir}/{self.LANE_NAME}.env',
            *self.sandbox('nobody', f'{run_dir}/{self.LANE_NAME}.root', dest), '-p', f'ReadWritePaths={dest}',
            *self.LIMITS, '-p', 'RuntimeMaxSec=3600', '-p', 'TimeoutStopSec=90', '-p', 'TimeoutAbortSec=90',
            *self.job('/bin/bash', '/fork-lane-job.sh')])
        self.assertEqual(self.rec_text('env'), self.LANE_INPUT + f'FORK_LANE_REPO={self.LANE_REPO}\n'
                                                                 f'HOME={dest}/home\nTMPDIR={dest}/tmp\n')
        self.assertEqual(sorted(os.listdir(dest)), ['home', 'tmp'])
        self.assertEqual(self.rec_text('chown'), f'-- nobody: {dest} {dest}/home {dest}/tmp\n')
        self.assertFalse(os.path.exists(f'{run_dir}/{self.LANE_NAME}.env'))
        job = f'{run_dir}/{self.LANE_NAME}.root/fork-lane-job.sh'
        self.assertEqual(stat.S_IMODE(os.stat(job).st_mode), 0o644)
        with open(job) as f:
            self.assertEqual(f.read(), lane_job() + '\n')
        sha = f'{run_dir}/{self.LANE_NAME}.root/fork-lane.sha'          # the whole commit, root's, for lane-result
        self.assertEqual(stat.S_IMODE(os.stat(sha).st_mode), 0o644)
        with open(sha) as f:
            self.assertEqual(f.read(), self.LANE_SHA + '\n')
        self.assertEqual(self.rec_text('shown'), f'{SHOW_ARGS} fork-fleet-{self.LANE_NAME}.service\n')
        self.assertIsNone(self.rec_text('killed'))
        # A second start of the same name is refused: its copy is there until prune.
        self.assertIn('exists', self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT).stderr)

    def test_lane_start_refuses_anything_but_one_commit_part_shard_and_attempt(self):
        good = self.LANE_INPUT
        got = self.launch('lane-start', self.LANE_NAME, stdin=good)        # no LANE_REPO: this host runs no lane
        self.assertEqual(got.returncode, 1)
        self.assertIn('LANE_REPO is not set', got.stderr)
        for repo in ('http://github.com/o/r', 'https://example.com/o/r', 'https://github.com/o/r/x', 'o/r'):
            self.conf(LANE_REPO=repo)
            self.assertIn('LANE_REPO is https://github.com/OWNER/NAME', self.launch('prune').stderr, repo)
        self.conf(LANE_REPO=self.LANE_REPO)
        cases = ((good + 'X=1\n', 'an unexpected input line'),
                 (good + 'FORK_LANE_PART=kit\n', 'FORK_LANE_PART twice'),
                 (good.replace('FORK_LANE_ATTEMPT=1\n', ''), 'needs FORK_LANE_SHA, FORK_LANE_PART'),
                 (good.replace(self.LANE_SHA, self.LANE_SHA[:39]), 'FORK_LANE_SHA is not well formed'),
                 (good.replace(self.LANE_SHA, self.LANE_SHA.upper()), 'FORK_LANE_SHA is not well formed'),
                 (good.replace('PART=kit', 'PART=Kit'), 'FORK_LANE_PART is not well formed'),
                 (good.replace('PART=kit', 'PART=kit x'), 'FORK_LANE_PART is not well formed'),
                 (good.replace('2/3', '4/3'), 'FORK_LANE_SHARD is not well formed'),
                 (good.replace('2/3', '0/3'), 'FORK_LANE_SHARD is not well formed'),
                 (good.replace('ATTEMPT=1', 'ATTEMPT=7'), 'FORK_LANE_ATTEMPT is not well formed'),
                 (good.replace('ATTEMPT=1', 'ATTEMPT=0'), 'FORK_LANE_ATTEMPT is not well formed'),
                 (good.replace('ATTEMPT=1', 'ATTEMPT=01'), 'FORK_LANE_ATTEMPT is not well formed'),
                 (good.replace('ATTEMPT=1', 'ATTEMPT=2'), 'is not the name of this commit, part, shard and run'),
                 (good.replace('2/3', '1/3'), 'is not the name of this commit, part, shard and run'),
                 (good.replace('PART=kit', 'PART=kits'), 'is not the name of this commit, part, shard and run'))
        for stdin, why in cases:
            with self.subTest(why=why, stdin=stdin):
                got = self.launch('lane-start', self.LANE_NAME, stdin=stdin)
                self.assertEqual(got.returncode, 1)
                self.assertIn(why, got.stderr)
        for name in (self.NAME, f'lane-{"ab" * 6}-kit-2-7', f'lane-{"ab" * 6}-kit-2-0', f'lane-{"AB" * 6}-kit-2-1',
                     'lane-x-kit-2-1'):
            with self.subTest(name=name):
                self.assertRegex(self.launch('lane-start', name, stdin=good).stderr, 'not a (lane job|runner) name')
        self.assertIsNone(self.rec_text('systemd-run'))
        self.assertFalse(os.path.exists(self.path(f'var/runners/{self.LANE_NAME}')))

    def test_lane_start_takes_every_run_of_a_commit(self):
        """FORK_LANE_ATTEMPT is the lane's run of a commit, 1 to 6 (two attempts for each of its three checks,
        fork-kit/ci-lane's run_number), and the NAME ends in it: each starts, under its own name."""
        self.conf(LANE_REPO=self.LANE_REPO)
        shutil.rmtree(self.template)
        for run in range(1, 7):
            with self.subTest(run=run):
                name = f'lane-{"ab" * 6}-kit-2-{run}'
                got = self.launch('lane-start', name, stdin=self.LANE_INPUT.replace('ATTEMPT=1', f'ATTEMPT={run}'))
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn(f'fork-fleet-{name}', self.rec_text('systemd-run').splitlines())
                self.assertIn(f'FORK_LANE_ATTEMPT={run}\n', self.rec_text('env'))
                os.remove(os.path.join(self.rec, 'units'))                # ended and let go: its runner user free

    def test_lane_start_refuses_a_name_that_exists(self):
        """A NAME whose unit is loaded, or whose answer lane-result kept, is refused, nothing started or replaced:
        prune removes the copy as soon as the unit was let go, but the kept answer stays a day, and a second run
        under that name would be read as the first one's. Once that answer is gone too, the name is free."""
        self.conf(LANE_REPO=self.LANE_REPO)
        shutil.rmtree(self.template)
        run = self.path('run')
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        os.remove(os.path.join(self.rec, 'systemd-run'))
        shutil.rmtree(self.path(f'var/runners/{self.LANE_NAME}'))       # its copy gone, its unit still loaded
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 1)
        self.assertIn(f'fork-fleet-{self.LANE_NAME}.service exists: refused', got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))
        # lane-result read it (its answer kept) and let go of the unit; prune then removed its copy and root.
        self.write(f'run/{self.LANE_NAME}.result', '{"state": "done", "exit": 0, "records": null}\n', 0o600)
        os.remove(os.path.join(self.rec, 'units'))
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual([f for f in os.listdir(run) if f.startswith(self.LANE_NAME)], [f'{self.LANE_NAME}.result'])
        self.assertFalse(os.path.exists(self.path(f'var/runners/{self.LANE_NAME}')))
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 1)
        self.assertIn('ran already (lane-result kept its answer): refused', got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))
        self.assertEqual(self.lane_result(), {'state': 'done', 'exit': 0, 'records': None})   # still the first's
        os.remove(os.path.join(run, f'{self.LANE_NAME}.result'))         # a day on, prune removed it
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)

    def test_lane_result_running_and_gone(self):
        self.assertEqual(self.lane_result(), {'state': 'gone'})          # no such unit
        for state in ('activating', 'active', 'deactivating'):
            self.lane_unit(state)
            self.assertEqual(self.lane_result(), {'state': 'running', 'sha': self.LANE_SHA}, state)
        self.lane_unit('inactive')                                          # stopped, about to be let go
        self.assertEqual(self.lane_result(), {'state': 'gone'})
        self.assertEqual(self.rec_text('lane-shown').splitlines()[0],
                         'show -p LoadState -p ActiveState -p Result -p ExecMainCode -p ExecMainStatus -p User --all '
                         f'-- fork-fleet-{self.LANE_NAME}.service')
        for name in ('killed', 'reset-failed'):
            self.assertIsNone(self.rec_text(name), name)
        self.assertFalse(os.path.exists(self.path(f'run/{self.LANE_NAME}.result')))

    def test_lane_result_of_a_job_that_ended(self):
        """Ended: its exit as systemd saw it, and its records once nothing of it is left (killed and checked first).
        The answer is kept before the unit is let go (reset-failed), so asking again (the lane stopped before it
        wrote its journal) gives the same answer, not `gone`."""
        self.lane_copy()
        self.lane_unit('failed')
        # A half answer a lane-result killed while it wrote left behind (kept.new): replaced, never given.
        self.write(f'run/{self.LANE_NAME}.result.new', '{"state": "do', 0o600)
        want = {'state': 'done', 'sha': self.LANE_SHA, 'exit': 0, 'records': self.LANE_RECORDS}
        self.assertEqual(self.lane_result(), want)
        self.assertEqual(self.rec_text('killed'), f'kill --signal=KILL -- fork-fleet-{self.LANE_NAME}.service\n')
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{self.LANE_NAME}.service\n')
        self.assertFalse(os.path.exists(self.path(f'run/{self.LANE_NAME}.result.new')))
        os.remove(os.path.join(self.rec, 'lane-show'))                     # the unit is gone now
        self.assertEqual(self.lane_result(), want)
        self.assertEqual(stat.S_IMODE(os.stat(self.path(f'run/{self.LANE_NAME}.result')).st_mode), 0o600)

    def test_lane_result_names_the_whole_commit_lane_start_checked(self):
        """The answer names the commit lane-start kept in the unit's root (root's), never one the NAME's 12 hex
        could stand for: without it, or with one the NAME does not begin, there is no answer (exit 1), nothing kept."""
        self.lane_copy()
        for sha, why in ((None, 'no file'), ('ab' * 19, 'too short'), ('cd' * 20, 'not this NAME'),
                         ('AB' * 20, 'not lower hex')):
            with self.subTest(why=why):
                if os.path.exists(self.path(f'run/{self.LANE_NAME}.root/fork-lane.sha')):
                    os.remove(self.path(f'run/{self.LANE_NAME}.root/fork-lane.sha'))
                self.lane_unit('failed', sha=sha)
                got = self.launch('lane-result', self.LANE_NAME)
                self.assertEqual(got.returncode, 1)
                self.assertIn('has no commit of its own', got.stderr)
                self.assertFalse(os.path.exists(self.path(f'run/{self.LANE_NAME}.result')))
        self.assertIsNone(self.rec_text('killed'))
        other = 'ab' * 6 + 'ef' * 14                                       # the same 12 hex, another commit
        self.lane_unit('failed', sha=other)
        self.assertEqual(self.lane_result()['sha'], other)

    def test_lane_result_of_a_job_that_never_ran_its_call_is_an_error(self):
        """LANE_SETUP (101, a tool missing, the fetch failed): `error`, no records, so the lane takes it as lost;
        101 any other way than a plain exit (a timeout) is the exit it is, a failure."""
        self.lane_copy()
        self.lane_unit('failed', status=101)
        self.assertEqual(self.lane_result(), {'state': 'error', 'sha': self.LANE_SHA, 'why': 'setup'})
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{self.LANE_NAME}.service\n')
        os.remove(self.path(f'run/{self.LANE_NAME}.result'))
        self.lane_unit('failed', status=101, result='timeout')
        self.assertEqual(self.lane_result()['exit'], 101)

    def test_lane_result_exit_is_systemds_and_only_the_jobs_pass_code_is_0(self):
        self.lane_copy()
        for how, status, result, code in ((1, 100, 'exit-code', 0), (1, 1, 'exit-code', 1), (1, 99, 'exit-code', 99),
                                          (1, 100, 'timeout', 1), (1, 100, 'oom-kill', 1), (1, 0, 'exit-code', 1),
                                          (1, 0, 'success', 1), (2, 9, 'signal', 137), (3, 6, 'core-dump', 134)):
            with self.subTest(how=how, status=status, result=result):
                self.lane_unit('failed', result=result, how=how, status=status)
                self.assertEqual(self.lane_result()['exit'], code)
                os.remove(self.path(f'run/{self.LANE_NAME}.result'))
        for how, status in (('0', '100'), ('1', ''), ('x', '1')):
            self.lane_unit('failed', how=how, status=status)
            got = self.launch('lane-result', self.LANE_NAME)
            self.assertEqual(got.returncode, 1)
            self.assertIn('has no readable exit', got.stderr)
        self.lane_unit('failed', user='root')
        self.assertIn('runs as root, no runner user', self.launch('lane-result', self.LANE_NAME).stderr)
        self.lane_unit('maintenance')
        self.assertIn('is maintenance', self.launch('lane-result', self.LANE_NAME).stderr)
        self.assertIn('not a lane job name', self.launch('lane-result', self.NAME).stderr)
        self.assertFalse(os.path.exists(self.path(f'run/{self.LANE_NAME}.result')))

    def test_lane_result_reads_only_the_jobs_own_plain_records_file(self):
        """Root reads a file a job wrote: only one plain .json file of the runner user's own in the copy's out
        folder (no link, no second name, no other owner), that parses as an object; anything else is no records
        (null: the lane judges that `failed`), never a file the job pointed root at."""
        good = json.dumps(self.LANE_RECORDS)
        secret = self.write('secret.json', '{"secret": 1}', 0o600)

        def answer(setup):
            remove_tree(self.path('var/runners'))
            for name in ('rec/lane-show', f'run/{self.LANE_NAME}.result'):
                if os.path.exists(self.path(name)):
                    os.remove(self.path(name))
            setup()
            self.lane_unit('failed')
            return self.lane_result()['records']

        self.assertEqual(answer(lambda: self.lane_copy()), self.LANE_RECORDS)
        cases = {
            'no out folder': lambda: os.makedirs(self.path(f'var/runners/{self.LANE_NAME}')),
            'empty': lambda: self.lane_copy({}),
            'two files': lambda: self.lane_copy({'a.json': good, 'b.json': good}),
            'a hidden second file': lambda: self.lane_copy({'a.json': good, '.b': 'x'}),
            'not .json': lambda: self.lane_copy({'a.txt': good}),
            'not JSON': lambda: self.lane_copy({'a.json': '{'}),
            'a list': lambda: self.lane_copy({'a.json': '[1]'}),
            'a link to root\'s file': lambda: os.symlink(secret, os.path.join(self.lane_copy({}), 'a.json')),
            'a hard link': lambda: os.link(secret, os.path.join(self.lane_copy({}), 'a.json')),
            'the out folder a link': lambda: (shutil.rmtree(self.lane_copy({})), os.makedirs(self.path('other')),
                                              shutil.copy(secret, self.path('other/a.json')),
                                              os.symlink(self.path('other'),
                                                         self.path(f'var/runners/{self.LANE_NAME}/out'))),
            'another owner': lambda: (self.lane_copy(), self.write('rec/id-u-nobody', f'{os.getuid() + 1}\n', 0o644)),
            'a second file whose name begins ..': lambda: self.lane_copy({'a.json': good, '..b': 'x'}),
            'a FIFO': lambda: os.mkfifo(os.path.join(self.lane_copy({}), 'a.json')),
            'the copy a link': lambda: (os.makedirs(self.path('var/runners')), os.makedirs(self.path('other/out')),
                                        shutil.copy(secret, self.path('other/out/a.json')),
                                        os.symlink(self.path('other'), self.path(f'var/runners/{self.LANE_NAME}'))),
            'NaN': lambda: self.lane_copy({'a.json': '{"a": NaN}'}),
            'over LANE_RECORDS_MAX': lambda: self.lane_copy({'a.json': '{"a": "' + 'x' * 8388608 + '"}'}),
        }
        for why, setup in cases.items():
            with self.subTest(why=why):
                self.assertIsNone(answer(setup))           # a FIFO too: opened without blocking, so no hang

    def test_lane_records_swapped_mid_read_are_never_followed(self):
        """Another local user may swap the records file (or out) for a link to root's own file, or a FIFO, after it
        was listed and before it is opened (issue #1188, reproduced against a path check): the reader opens it
        through out's descriptor, without following a link and without blocking, and only that open file counts."""
        secret = self.write('secret.json', '{"secret": 1}', 0o600)
        with open(LAUNCH) as f:
            launcher = f.read()
        reader = re.search(r"^read -r -d '' LANE_RECORDS_READ <<'EOF' \|\| true\n(.*?)\nEOF\n", launcher,
                           re.M | re.S).group(1)

        def swapped(swap):
            remove_tree(self.path('var/runners'))
            out = self.lane_copy()
            # At the race's own point: right after out was listed, before the file is opened.
            hook = ('import os, sys\n_ls = os.listdir\n'
                    'def listdir(fd):\n    names = _ls(fd)\n'
                    f'    exec({swap!r}, {{"os": os, "out": {out!r}, "secret": {secret!r}}})\n    return names\n'
                    'os.listdir = listdir\n')
            return subprocess.run([sys.executable, '-I', '-c', hook + reader, self.path('var/runners'),
                                   self.LANE_NAME, str(os.getuid()), '8388608'],
                                  capture_output=True, text=True, timeout=20)

        name = 'part-2of3-fork-kit_.json'
        self.assertEqual(json.loads(swapped('pass').stdout), self.LANE_RECORDS)
        for why, swap in (('a link to root\'s file', f'os.remove(out + "/{name}"); os.symlink(secret, out + "/{name}")'),
                          ('a FIFO', f'os.remove(out + "/{name}"); os.mkfifo(out + "/{name}")')):
            with self.subTest(why=why):
                got = swapped(swap)
                self.assertNotEqual(got.returncode, 0)
                self.assertNotIn('secret', got.stdout)
                self.assertEqual(got.stdout, '')

    def test_lane_result_waits_until_nothing_of_the_job_is_left(self):
        """A unit whose processes cannot be ended: no answer (exit 1), nothing kept, the unit kept: asked again."""
        self.lane_copy()
        self.lane_unit('failed')
        self.write('rec/active-state', 'active\n', 0o644)
        got = self.launch('lane-result', self.LANE_NAME)
        self.assertEqual(got.returncode, 1)
        self.assertIn('could not be emptied', got.stderr)
        self.assertFalse(os.path.exists(self.path(f'run/{self.LANE_NAME}.result')))
        self.assertIsNone(self.rec_text('reset-failed'))

    def test_stop_lets_go_of_a_lane_unit_that_ended(self):
        self.assertEqual(self.launch('stop', self.LANE_NAME).returncode, 0)
        self.assertEqual(self.rec_text('stopped'), f'stop -- fork-fleet-{self.LANE_NAME}.service\n')
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{self.LANE_NAME}.service\n')
        os.remove(os.path.join(self.rec, 'reset-failed'))
        self.assertEqual(self.launch('stop', self.NAME).returncode, 0)     # a runner's is collected anyway
        self.assertIsNone(self.rec_text('reset-failed'))
        self.assertFalse(os.path.exists(self.path(f'run/{self.NAME}.result')))

    def test_a_stopped_lane_job_answers_gone_and_its_name_stays_refused(self):
        """A stopped job has no result: lane-result answers gone (never systemd's exit 143), and lane-start still
        refuses its NAME once prune removed its copy, so the lane never starts one name twice. An answer lane-result
        kept before the stop stays."""
        self.conf(LANE_REPO=self.LANE_REPO)
        shutil.rmtree(self.template)
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.assertEqual(self.launch('stop', self.LANE_NAME).returncode, 0)
        self.assertEqual(self.lane_result(), {'state': 'gone'})
        # A stop that died after systemctl stop, before it kept gone: the next stop, which systemd answers not
        # loaded (exit 5), keeps it then. A runner's NAME not loaded still fails.
        os.remove(self.path(f'run/{self.LANE_NAME}.result'))
        self.write('rec/stop-not-loaded', '', 0o644)
        self.assertEqual(self.launch('stop', self.LANE_NAME).returncode, 0)
        self.assertEqual(self.lane_result(), {'state': 'gone'})
        self.assertEqual(self.launch('stop', self.NAME).returncode, 5)
        os.remove(os.path.join(self.rec, 'stop-not-loaded'))
        os.remove(os.path.join(self.rec, 'units'))                         # let go: no unit of that name left
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertFalse(os.path.exists(self.path(f'var/runners/{self.LANE_NAME}')))
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 1)
        self.assertIn('ran already (lane-result kept its answer): refused', got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))
        self.assertEqual(self.lane_result(), {'state': 'gone'})
        done = '{"state": "done", "exit": 0, "records": null}\n'
        self.write(f'run/{self.LANE_NAME}.result', done, 0o600)
        self.assertEqual(self.launch('stop', self.LANE_NAME).returncode, 0)
        self.assertEqual(self.lane_result(), {'state': 'done', 'exit': 0, 'records': None})

    def test_prune_lets_go_of_a_lane_unit_nobody_read_an_hour_after_it_ended(self):
        """A lane that lost its journal never asks for its old attempt's units again: an hour after one ended
        (failed: every lane unit ends so), prune lets go of it, so it no longer holds its runner user. One that ended
        lately, one still running, one whose time cannot be read, and a runner's unit are left alone."""
        names = [f'lane-{"ab" * 6}-kit-1-{i}' for i in (1, 2)] + [f'lane-{"cd" * 6}-kit-1-1', f'lane-{"ef" * 6}-kit-1-1',
                                                                   self.NAME]
        self.write('rec/units', ''.join(f'fork-fleet-{n}.service loaded failed failed x\n' for n in names), 0o644)

        def ended(name, state, seconds_ago):
            when = 'n/a' if seconds_ago is None else \
                time.strftime('%a %Y-%m-%d %H:%M:%S UTC', time.gmtime(time.time() - seconds_ago))
            self.write(f'rec/ended-fork-fleet-{name}.service', f'StateChangeTimestamp={when}\nActiveState={state}\n',
                       0o644)
        ended(names[0], 'failed', 2 * 3600)
        ended(names[1], 'failed', 10 * 60)
        ended(names[2], 'active', 2 * 3600)
        ended(names[3], 'failed', None)
        ended(names[4], 'failed', 2 * 3600)
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{names[0]}.service\n')

    def test_prune_removes_kept_lane_answers_a_day_later(self):
        for d in ('var/runners', 'run'):
            os.makedirs(self.path(d))
        old, new = (self.write(f'run/lane-{"ab" * 6}-kit-1-{i}.result', '{}', 0o600) for i in (1, 2))
        self.write('run/fleet-vm-t3code-11.keep', 'x', 0o600)
        os.utime(old, (time.time() - 25 * 3600,) * 2)
        os.utime(self.path('run/fleet-vm-t3code-11.keep'), (time.time() - 25 * 3600,) * 2)
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual(sorted(os.listdir(self.path('run'))),
                         sorted(['fleet-vm-t3code-11.keep', os.path.basename(new), 'launch.lock']))

    def test_prune_lets_go_at_once_of_an_ended_lane_unit_whose_answer_is_kept(self):
        """lane-result kept its answer but could not let go (reset-failed failed): nothing is left to read, so prune
        lets go of it at once, not an hour on. A running one with a kept answer (a later run of that NAME cannot
        start) is left alone."""
        names = [f'lane-{"ab" * 6}-kit-1-{i}' for i in (1, 2)]
        os.makedirs(self.path('run'))
        self.write('rec/units', ''.join(f'fork-fleet-{n}.service loaded failed failed x\n' for n in names), 0o644)
        now = time.strftime('%a %Y-%m-%d %H:%M:%S UTC', time.gmtime())
        for name, state in zip(names, ('failed', 'active')):
            self.write(f'rec/ended-fork-fleet-{name}.service', f'StateChangeTimestamp={now}\nActiveState={state}\n',
                       0o644)
            self.write(f'run/{name}.result', '{"state": "done"}\n', 0o600)
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{names[0]}.service\n')

    def test_lane_start_does_the_lanes_own_prune_first(self):
        """The lane's sudoers rule runs no prune, and a host whose pools are stopped runs none (issue #1188): each
        lane-start first lets go of the ended lane units prune would, and removes the copies of units that went."""
        self.conf(LANE_REPO=self.LANE_REPO)
        shutil.rmtree(self.template)
        old, stale = f'lane-{"cd" * 6}-kit-1-1', f'lane-{"ef" * 6}-kit-1-1'
        self.write('rec/units', f'fork-fleet-{old}.service loaded failed failed x\n', 0o644)
        when = time.strftime('%a %Y-%m-%d %H:%M:%S UTC', time.gmtime(time.time() - 2 * 3600))
        self.write(f'rec/ended-fork-fleet-{old}.service', f'StateChangeTimestamp={when}\nActiveState=failed\n', 0o644)
        self.write(f'rec/user-fork-fleet-{old}.service', 'daemon\n', 0o644)   # it holds the other runner user
        os.makedirs(self.path(f'var/runners/{stale}/out'))                # its unit long gone, its copy left
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{old}.service\n')
        self.assertFalse(os.path.exists(self.path(f'var/runners/{stale}')))
        self.assertTrue(os.path.isdir(self.path(f'var/runners/{self.LANE_NAME}')))

    def test_a_failed_lane_start_leaves_no_copy(self):
        """systemd-run failed: the unit is killed and let go, and its copy removed (nothing of it left), so the
        lane's next try of that NAME starts, not refused for a copy no prune would remove."""
        self.conf(LANE_REPO=self.LANE_REPO)
        shutil.rmtree(self.template)
        self.write('rec/systemd-run-exit', '3', 0o644)
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 3)
        self.assertIn('failed to start', got.stderr)
        self.assertFalse(os.path.exists(self.path(f'var/runners/{self.LANE_NAME}')))
        self.assertEqual(self.rec_text('reset-failed'), f'reset-failed -- fork-fleet-{self.LANE_NAME}.service\n')
        self.assertEqual([n for n in os.listdir(self.path('run')) if n.endswith('.env')], [])
        os.remove(os.path.join(self.rec, 'systemd-run-exit'))
        got = self.launch('lane-start', self.LANE_NAME, stdin=self.LANE_INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)

    def test_lane_names_are_the_lanes_alone(self):
        """sudoers lets the lane run `stop lane-*`: such a NAME must be a whole lane job name, and no runner's NAME
        begins lane- (start refuses it), so the lane can stop no runner's unit."""
        for name in ('lane-x', f'lane-{"ab" * 6}-kit-2-7', 'lane-1', f'lane-{"ab" * 6}-kit-2-1 x'):
            with self.subTest(name=name):
                got = self.launch('stop', name)
                self.assertEqual(got.returncode, 1)
                self.assertRegex(got.stderr, 'not a (lane job|runner) name')
        self.assertIsNone(self.rec_text('stopped'))
        got = self.launch('start', 'lane-runner-11', stdin=self.INPUT)
        self.assertEqual(got.returncode, 1)
        self.assertIn('not a runner name', got.stderr)
        self.assertIsNone(self.rec_text('systemd-run'))

    # Item 1 of round 3: each runner user's own network namespace, internet only, made (or found) before every start.
    NOBODY_NET, DAEMON_NET = '10.204.255.248', '10.204.0.4'   # uid % 16384 * 4 from NET_BASE: 65534 and 1

    def ip_calls(self, user, net, made=True):
        uid = pwd.getpwnam(user).pw_uid
        ns, host, peer, base = f'fork-fleet-{user}', f'ffh-{uid}', f'ffp-{uid}', net.rsplit('.', 1)[0]
        last = int(net.rsplit('.', 1)[1])
        return [f'-n {ns} link show lo', *([f'netns add {ns}'] if made else []), f'link show {host}',
                *([f'link add {host} type veth peer name {peer} netns {ns}'] if made else []),
                f'addr replace {base}.{last + 1}/30 dev {host}', f'link set {host} up', f'-n {ns} link set lo up',
                f'-n {ns} addr replace {base}.{last + 2}/30 dev {peer}', f'-n {ns} link set {peer} up',
                f'-n {ns} route replace default via {base}.{last + 1}']

    def test_each_runner_gets_a_network_of_its_own_with_internet_only(self):
        self.assertEqual(self.start('fleet-vm-t3code-11'), 'nobody')
        self.assertEqual(self.rec_text('ip').splitlines(), self.ip_calls('nobody', self.NOBODY_NET))
        self.assertEqual(self.rec_text('nft-args'), '-f -\n')
        table = self.rec_text('nft')
        # One transaction: the old table (if any) goes and the new one comes, or neither (nft -f is atomic).
        self.assertTrue(table.startswith('table inet fork_fleet\ndelete table inet fork_fleet\ntable inet fork_fleet {'))
        self.assertIn('elements = { ' + ', '.join(self.PRIVATE4.split()) + ' }', table)
        for rule in ('type filter hook input priority -10; policy accept;',
                     'iifname "ffh-*" counter reject with icmpx admin-prohibited',   # the host itself: nothing of it
                     'iifname "ffh-*" ip daddr @private4 counter reject with icmpx admin-prohibited',
                     f'iifname "ffh-*" ip daddr {self.OWN} counter reject with icmpx admin-prohibited',
                     'iifname "ffh-*" meta nfproto ipv6 counter drop',
                     'oifname "ffh-*" ct state != { established, related } counter drop',   # nothing opens to it
                     'ip saddr 10.204.0.0/16 oifname != "ffh-*" masquerade'):
            with self.subTest(rule):
                self.assertIn(f'    {rule}\n', table)
        self.assertEqual(len(re.findall(r'iifname "ffh-\*"', table)), 4)
        self.assertEqual(self.start('fleet-vm-t3code-12'), 'daemon')
        self.assertEqual(self.rec_text('ip').splitlines(),
                         self.ip_calls('nobody', self.NOBODY_NET) + self.ip_calls('daemon', self.DAEMON_NET))
        # The unit is put in it, and refused the same ranges again in the kernel (IPAddressDeny), should the table go.
        args = self.rec_text('systemd-run').splitlines()
        self.assertEqual(args[args.index('NetworkNamespacePath=/run/netns/fork-fleet-daemon') - 1], '-p')
        self.assertIn(f'IPAddressDeny={self.PRIVATE4} {self.OWN} ::/0', args)
        # The next job of that user: its namespace and link are there, nothing is made twice, the table is made again.
        os.remove(os.path.join(self.rec, 'ip'))
        self.write('rec/units', 'fork-fleet-fleet-vm-t3code-12.service loaded active running x\n', 0o644)
        self.assertEqual(self.start('fleet-vm-t3code-13'), 'nobody')
        self.assertEqual(self.rec_text('ip').splitlines(), self.ip_calls('nobody', self.NOBODY_NET, made=False))
        self.assertEqual(self.rec_text('nft-args'), '-f -\n' * 3)
        self.assertEqual(self.rec_text('netns'), 'fork-fleet-nobody\nfork-fleet-daemon\n')
        self.assertNotIn(' -I ', self.rec_text('iptables'))   # no DOCKER-USER chain here: nothing added

    def test_no_runner_starts_without_its_network(self):
        """Fail closed: when any part of the network cannot be made, or the host does not forward, no unit starts."""
        cases = {'nft fails': ('rec/nft-fails', 'network: nft -f - failed'),
                 'ip fails': ('rec/ip-fails', 'network: ip netns add fork-fleet-nobody failed')}
        for name, (mark, word) in cases.items():
            with self.subTest(name):
                self.write(mark, '', 0o644)
                self.refused(word)
                os.remove(self.path(mark))
        self.write('ip_forward', '0\n', 0o644)
        self.refused('ip_forward is not 1')
        self.write('ip_forward', '1\n', 0o644)
        self.write('resolv.conf', '# none\nsearch lan\n', 0o644)
        self.refused('names no nameserver')
        os.remove(self.path('resolv.conf'))
        self.refused('resolv.conf is missing')
        self.write('resolv.conf', 'nameserver 1.1.1.1\n', 0o666)
        self.refused('writable by its owner only')
        for bad in ('10.300', '192.168', '10.204.0', '10.04', '10.x'):
            with self.subTest(bad):
                self.conf(NET_BASE=bad)
                self.refused('NET_BASE is 10.N', 'active')

    def test_dockers_forward_policy_gets_its_two_rules_once(self):
        """On a host with Docker (FORWARD policy DROP) the table's traffic needs two accepts in DOCKER-USER: added
        once, never twice; an iptables that gives no clear answer stops the start."""
        self.write('rec/docker-user', '', 0o644)
        self.start('fleet-vm-t3code-11')
        self.start('fleet-vm-t3code-12')
        # (the fake appends; iptables -I 1 puts each at the top)
        self.assertEqual(self.rec_text('docker-user'), '-o ffh-+ -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT\n'
                                                       '-i ffh-+ -j ACCEPT\n')
        self.assertEqual(sum(1 for line in self.rec_text('iptables').splitlines() if ' -I ' in f' {line} '), 2)
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.write('rec/units', '', 0o644)
        self.write('rec/iptables-C-exit', '4', 0o644)
        self.refused('iptables -C DOCKER-USER gave no answer (exit 4)', 'start', 'fleet-vm-t3code-13')

    def test_own_address_is_looked_up_before_every_start_and_refused(self):
        """D1: this host's own public address (the way back into its forwarded ports): looked up at each URL before
        every start, blocked by the table and the unit. An odd, private or missing answer is left out; no answer at
        all: no runner."""
        self.write('rec/own-a', ' 203.0.113.9\r\n', 0o644)
        self.write('rec/own-b', '203.0.113.9', 0o644)
        self.start('fleet-vm-t3code-11')
        self.assertIn('    iifname "ffh-*" ip daddr 203.0.113.9 counter reject with icmpx admin-prohibited\n',
                      self.rec_text('nft'))
        self.assertIn(f'IPAddressDeny={self.PRIVATE4} 203.0.113.9 ::/0', self.rec_text('systemd-run').splitlines())
        os.remove(os.path.join(self.rec, 'systemd-run'))
        self.write('rec/units', '', 0o644)
        cases = {'a web page': ('<html>', 'answered no IPv4 address'), 'leading zero': ('203.0.113.09', 'no IPv4'),
                 'too big': ('203.0.113.256', 'no IPv4'), 'a LAN address': ('192.168.1.1', 'not a public address'),
                 'CGNAT': ('100.64.0.1', 'not a public address'), 'loopback': ('127.0.0.1', 'not a public address'),
                 'no answer': (None, 'gave no answer')}
        for name, (answer, word) in cases.items():
            with self.subTest(name):
                for x in 'ab':
                    if answer is None:
                        os.remove(self.path(f'rec/own-{x}'))
                    else:
                        self.write(f'rec/own-{x}', answer + '\n', 0o644)
                got = self.refused('no lookup (OWN_ADDRESS_URLS) gave this host\'s public IPv4 address')
                self.assertIn(word, got.stderr)
                self.refused('no lookup', 'check-net', 'https://example.com/', f'127.0.0.1:{self.server()}')
        for bad in ('http://own-a.test/', 'https://own-a.test/,', 'https://a.test/;id', ''):
            with self.subTest(bad):
                self.conf(OWN_ADDRESS_URLS=bad)
                self.refused('OWN_ADDRESS_URLS is a comma-separated list of https URLs', 'active')

    def test_every_address_the_lookups_give_is_blocked(self):
        """Fix round 1 (#191, correctness minor 2): two WAN links (each lookup sees another address) and one lookup
        that is down keep the pool open: every public address any lookup gives is blocked (the union), and an address
        blocked before stays blocked (the last 4, newest first), so a lookup that is down this time opens nothing."""
        self.write('rec/own-a', '203.0.113.8\n', 0o644)
        self.write('rec/own-b', '203.0.113.9\n', 0o644)
        self.start('fleet-vm-t3code-11')
        for a in ('203.0.113.8', '203.0.113.9'):
            self.assertIn(f'    iifname "ffh-*" ip daddr {a} counter reject with icmpx admin-prohibited\n',
                          self.rec_text('nft'))
        self.assertIn(f'IPAddressDeny={self.PRIVATE4} 203.0.113.8 203.0.113.9 ::/0',
                      self.rec_text('systemd-run').splitlines())
        os.remove(self.path('rec/own-b'))   # one lookup down, the other one answers: the pool stays open
        self.write('rec/units', '', 0o644)
        got = self.launch('start', 'fleet-vm-t3code-12', stdin=self.INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn('own-b.test/ gave no answer', got.stderr)
        self.assertIn(f'IPAddressDeny={self.PRIVATE4} 203.0.113.8 203.0.113.9 ::/0',
                      self.rec_text('systemd-run').splitlines())   # .9, seen before, stays blocked
        for i, new in enumerate(('198.51.100.1', '198.51.100.2', '198.51.100.3', '198.51.100.4')):
            self.write('rec/own-a', f'{new}\n', 0o644)
            self.write('rec/units', '', 0o644)
            self.start(f'fleet-vm-t3code-{13 + i}')
        self.assertIn(f'IPAddressDeny={self.PRIVATE4} 198.51.100.4 198.51.100.3 198.51.100.2 198.51.100.1 ::/0',
                      self.rec_text('systemd-run').splitlines())
        self.assertEqual(self.rec_text('nft').count('ip daddr 198.51.100.'), 4)
        self.assertNotIn('203.0.113.', self.rec_text('nft'))

    def test_refresh_net_blocks_a_new_address_for_running_jobs(self):
        """Fix round 1 (#191, both lenses' minor 1): the address changes while a job runs. refresh-net (every
        dispatcher pass) looks it up again, re-applies the table (it covers every runner's link) and adds it to each
        running unit's IPAddressDeny; nothing changes when nothing would; no answer at all fails and keeps the last
        block."""
        self.start(self.NAME)
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertEqual(self.rec_text('nft-args'), '-f -\nlist table inet fork_fleet\n')   # the same: not applied
        self.assertIsNone(self.rec_text('set-property'))
        for x in 'ab':
            self.write(f'rec/own-{x}', '203.0.113.77\n', 0o644)
        got = self.launch('refresh-net')
        self.assertEqual(got.returncode, 0, got.stderr)
        for a in ('203.0.113.77', self.OWN):   # the new one, and the old one stays
            self.assertIn(f'    iifname "ffh-*" ip daddr {a} counter reject with icmpx admin-prohibited\n',
                          self.rec_text('nft'))
        self.assertEqual(self.rec_text('set-property'),
                         f'set-property --runtime -- fork-fleet-{self.NAME}.service IPAddressDeny=203.0.113.77 {self.OWN}\n')
        os.remove(os.path.join(self.rec, 'nft'))   # the table went (someone flushed the ruleset): made again
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertIn('ip daddr 203.0.113.77 counter reject', self.rec_text('nft'))
        table = self.rec_text('nft')
        for x in 'ab':
            os.remove(self.path(f'rec/own-{x}'))
        got = self.launch('refresh-net')
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('no lookup', got.stderr)
        self.assertEqual(self.rec_text('nft'), table)   # the last block stays
        self.assertIn('refresh-net', self.launch('nope').stderr)

    def test_refresh_net_changes_nothing_for_a_reorder_and_retries_a_failed_unit(self):
        """Fix round 2 (#191 correctness re-check nits 5 and 6): the same addresses in another order (flapping
        lookups) re-apply nothing; a unit whose IPAddressDeny could not be changed is tried again next pass."""
        self.start(self.NAME)
        for x in 'ab':
            self.write(f'rec/own-{x}', '203.0.113.77\n', 0o644)
        self.write('rec/set-property-fails', '', 0o644)
        got = self.launch('refresh-net')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn(f'IPAddressDeny not changed for {self.NAME}', got.stderr)
        want = f'set-property --runtime -- fork-fleet-{self.NAME}.service IPAddressDeny=203.0.113.77 {self.OWN}\n'
        self.assertEqual(self.rec_text('set-property'), want)
        os.remove(self.path('rec/set-property-fails'))
        self.assertEqual(self.launch('refresh-net').returncode, 0)   # the same addresses: tried again
        self.assertEqual(self.rec_text('set-property'), want * 2)
        self.assertEqual(self.launch('refresh-net').returncode, 0)   # done: nothing more
        self.assertEqual(self.rec_text('set-property'), want * 2)
        for x in 'ab':   # the old address first now: the same two, so nothing is applied again
            self.write(f'rec/own-{x}', f'{self.OWN}\n', 0o644)
        os.remove(os.path.join(self.rec, 'nft-args'))
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertEqual(self.rec_text('nft-args'), 'list table inet fork_fleet\n')
        self.assertEqual(self.rec_text('set-property'), want * 2)

    def test_refresh_net_reuses_a_fresh_lookup_for_own_address_seconds(self):
        """Issue #204 item 2: refresh-net runs every dispatcher pass (20 s); it looks the address up again only once
        its last answer (RUN_DIR/own-lookup) is OWN_ADDRESS_SECONDS old (120 by default; 0: every pass), so a pool
        asks each lookup service 720 times a day, not 4320. A fresh answer is not enough when the table went or a
        unit still waits for its IPAddressDeny: looked up and done now. State: no answer yet (a reboot empties /run),
        a garbled one or one from the future (the clock set back): looked up; a failed lookup is not remembered."""
        self.conf(OWN_ADDRESS_SECONDS='120')
        self.start(self.NAME)
        stamp = self.path('run/own-lookup')

        def looked_up():   # with every lookup down, a pass that looks up fails; the answers come back after
            for x in 'ab':
                os.rename(self.path(f'rec/own-{x}'), self.path(f'rec/down-{x}'))
            try:
                got = self.launch('refresh-net')
            finally:
                for x in 'ab':
                    os.rename(self.path(f'rec/down-{x}'), self.path(f'rec/own-{x}'))
            if got.returncode == 0:
                return False
            self.assertIn('no lookup', got.stderr)
            return True
        self.assertFalse(os.path.exists(stamp))
        self.assertTrue(looked_up())   # none yet; and a failed one leaves none
        self.assertFalse(os.path.exists(stamp))
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertFalse(looked_up())
        now = int(time.time())
        for name, text in (('a stale answer', f'{now - 121}\n'), ('one from the future', f'{now + 600}\n'),
                           ('a garbled one', 'x\n'), ('an empty one', '')):
            with self.subTest(name):
                self.write('run/own-lookup', text, 0o600)
                self.assertTrue(looked_up())
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        os.remove(os.path.join(self.rec, 'nft'))   # the table went: looked up and made again
        self.assertTrue(looked_up())
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertIn(f'ip daddr {self.OWN} counter reject', self.rec_text('nft'))
        self.assertFalse(looked_up())
        for x in 'ab':   # a new address whose set-property fails: tried again next pass, so looked up again
            self.write(f'rec/own-{x}', '203.0.113.77\n', 0o644)
        self.write('run/own-lookup', f'{now - 121}\n', 0o600)
        self.write('rec/set-property-fails', '', 0o644)
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertTrue(looked_up())
        os.remove(self.path('rec/set-property-fails'))
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertFalse(looked_up())
        self.conf(OWN_ADDRESS_SECONDS='0')
        self.assertTrue(looked_up())
        for bad in ('-1', '1e3', '999999', '3601', '9999'):   # issue #297: the cap, not the 4 digits alone
            with self.subTest(bad):
                self.conf(OWN_ADDRESS_SECONDS=bad)
                self.assertIn('OWN_ADDRESS_SECONDS', self.launch('refresh-net').stderr)
        self.conf(OWN_ADDRESS_SECONDS='3600')
        self.assertEqual(self.launch('refresh-net').returncode, 0)
        self.assertFalse(looked_up())
        # Issue #297: a fresh answer behind a link is no answer of root's (only root writes RUN_DIR): looked up.
        self.write('fresh', f'{int(time.time())}\n', 0o600)
        os.remove(stamp)
        os.symlink(self.path('fresh'), stamp)
        self.assertTrue(looked_up())

    def test_refresh_net_stamps_when_the_lookup_answered(self):
        """Issue #297 item 2: own-lookup holds when the lookup answered, not when the pass ended: a pass that waits
        for the launch lock (up to 100 s) after its lookup must not make the next lookup come that much later."""
        import fcntl
        self.conf(OWN_ADDRESS_SECONDS='120')
        self.start(self.NAME)
        with open(self.path('run/launch.lock')) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)   # another verb holds the lock while this pass looks up
            asked = int(time.time())
            p = subprocess.Popen(['bash', LAUNCH, 'refresh-net'], env=self.env(), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            self.addCleanup(p.kill)
            time.sleep(3)
            self.assertIsNone(p.poll())   # still waiting for the lock
            fcntl.flock(lock, fcntl.LOCK_UN)
        _, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        with open(self.path('run/own-lookup')) as f:
            stamp = int(f.read())
        self.assertLessEqual(stamp, asked + 1)   # the pass ended 3 s later
        self.assertGreaterEqual(stamp, asked)

    def test_a_lookups_answer_never_reaches_the_terminal_raw(self):
        """Fix round 3 (#191 re-check S1): a lookup service's answer, curl's words and a caller's argument reach the
        terminal of whoever runs check-net, refresh-net or the walls proof by hand: printable ASCII only (an OSC 52
        clipboard write, a hidden OSC 8 link, a bidi mark become ?), at most 2000 bytes."""
        evil = '\x1b]52;c;aWQ+L3RtcC94Cg==\x07\u202e1.2.3.4'   # clipboard write, then a bidi override
        self.write('rec/own-a', evil + '\n', 0o644)
        self.write('rec/own-b', '203.0.113.9\n', 0o644)
        got = self.launch('refresh-net')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn('answered no IPv4 address', got.stderr)
        for c in ('\x1b', '\x07', '\u202e'):
            self.assertNotIn(c, got.stderr, f'{c!r} from the lookup reached stderr raw: {got.stderr!r}')
        self.write('rec/own-a', 'x' * 9000 + '\n', 0o644)
        got = self.launch('refresh-net')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertTrue(all(len(line) <= 2000 + len('fork-fleet-launch: ') for line in got.stderr.splitlines()))
        got = self.launch('check-net', 'https://example.com/\x1b]8;;x\x07', '127.0.0.1:1')
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('not a plain http(s) URL', got.stderr)
        self.assertNotIn('\x1b', got.stderr)
        got = self.launch('nope\x1b[2J')
        self.assertNotEqual(got.returncode, 0)
        self.assertNotIn('\x1b', got.stderr)

    def test_check_nets_probe_lines_reach_the_terminal_as_printable_text(self):
        """Fix round 4 (#208 security S1, correctness nit 2): check-net's walls probe names host files any local user
        may make (a socket in /tmp or /dev/shm, a FUSE mount point) and the job's view of them: every probe line goes
        through the launcher's own shown() (shown_lines), so ESC, BEL or a bidi mark never reach the terminal raw."""
        evil = '\x1b]52;c;aWQK\x07\u202ex'
        port = self.server()
        # The job's side (both units' output, the fake systemd-run prints it).
        self.write('rec/probe-exit', '0', 0o644)
        self.write('rec/probe-out', f'ok    sockets: {evil}.sock inside\n', 0o644)
        # The host's side: a socket with such a name where the host probe looks (it may not reach it on a host with
        # a big /tmp: its budget; the probe itself is run below on a folder of its own).
        if os.path.isdir('/dev/shm') and os.access('/dev/shm', os.W_OK):
            shm = tempfile.mkdtemp(dir='/dev/shm', prefix='!fork-fleet-test-')
            self.addCleanup(remove_tree, shm)
            sock = socket.socket(socket.AF_UNIX)
            self.addCleanup(sock.close)
            sock.bind(os.path.join(shm, evil + '.sock'))
        got = self.check_net(f'127.0.0.1:{port}')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn('ok    sockets: ?]52;c;aWQK????x.sock inside\n', got.stdout)
        self.assertIn('host: sockets: ', got.stdout)
        for c in ('\x1b', '\x07', '\u202e'):
            self.assertNotIn(c, got.stdout + got.stderr)
        # The lens's case: the host probe on a folder holding that socket, through the launcher's shown_lines.
        with open(LAUNCH) as f:
            text = f.read()
        funcs = ''.join(text[text.index(f'\n{name}() {{\n') + 1:].split('\n}\n', 1)[0] + '\n}\n'
                        for name in ('shown', 'shown_lines'))
        roots = "('/tmp', '/var/tmp', '/run', '/dev/shm')"
        self.assertIn(roots, walls_probe())
        d = launcher_tmp()
        self.addCleanup(remove_tree, d)
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(os.path.join(d, evil + '.sock'))
        out = subprocess.run(['bash', '-c', funcs + '/usr/bin/python3 -I -c "$W" host "" "" 2>&1 | shown_lines'],
                             env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8',
                                  'W': walls_probe().replace(roots, repr((d,)))},
                             capture_output=True, timeout=120).stdout
        self.assertIn(b'host: sockets: ', out)
        self.assertIn(b'?]52;c;aWQK????x.sock', out)
        for c in (b'\x1b', b'\x07', '\u202e'.encode()):
            self.assertNotIn(c, out)

    def test_every_lookups_address_stays_blocked_with_more_than_four_lookups(self):
        """Fix round 3 (#191 re-check nit): the last-4 limit never drops an address a lookup gives now: with five
        lookups that each see another address, all five are blocked."""
        urls = [f'https://own-{x}.test/' for x in 'abcde']
        self.conf(OWN_ADDRESS_URLS=','.join(urls))
        for i, x in enumerate('abcde'):
            self.write(f'rec/own-{x}', f'203.0.113.{10 + i}\n', 0o644)
        self.start(self.NAME)
        deny = next(a for a in self.rec_text('systemd-run').splitlines() if a.startswith('IPAddressDeny='))
        for i in range(5):
            self.assertIn(f' 203.0.113.{10 + i} ', deny)
            self.assertIn(f'ip daddr 203.0.113.{10 + i} counter reject', self.rec_text('nft'))

    def test_a_runner_user_in_another_group_is_refused(self):
        """A runner user also in, say, docker (root on the host) or adm (the logs) is never handed a job."""
        gid = pwd.getpwnam('daemon').pw_gid
        self.write('rec/id-G-daemon', f'{gid} 999\n', 0o644)
        self.refused('daemon is in other groups')
        self.write('rec/id-G-daemon', f'{gid}\n', 0o644)
        self.assertEqual(self.start(self.NAME), 'nobody')

    def test_two_users_that_would_share_a_network_are_refused(self):
        self.write('rec/id-u-daemon', '16382\n', 0o644)   # 65534 % 16384 too: nobody's /30
        self.refused('daemon and nobody would share one network')

    def test_one_launcher_at_a_time(self):
        """launch.lock: a second launcher (the other pool's dispatcher) waits until the first is done."""
        import fcntl, time
        os.mkdir(self.path('run'), 0o700)
        with open(self.path('run/launch.lock'), 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            stdin = self.write('input', self.INPUT, 0o600)
            with open(stdin) as i, open(os.path.join(self.rec, 'err'), 'w') as e:
                proc = subprocess.Popen(['bash', LAUNCH, 'start', self.NAME], stdin=i, stdout=subprocess.DEVNULL,
                                        stderr=e, env=self.env())
            self.addCleanup(proc.kill)
            time.sleep(3)
            self.assertIsNone(proc.poll())   # waiting for the lock: nothing made, nothing started
            self.assertIsNone(self.rec_text('systemd-run'))
            self.assertIsNone(self.rec_text('ip'))
        self.assertEqual(proc.wait(30), 0, self.rec_text('err'))
        self.assertIsNotNone(self.rec_text('systemd-run'))

    # check-net, the proof of the network (.github/fork-fleet.md, host step 6).
    def server(self):
        import http.server, threading
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), http.server.SimpleHTTPRequestHandler)
        srv.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def closed_port(self):
        import socket
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            return s.getsockname()[1]

    def test_check_net_refuses_what_proves_nothing(self):
        port = self.server()
        cases = {('check-net',): 'usage: check-net', ('check-net', 'https://example.com'): 'usage: check-net',
                 ('check-net', 'ftp://example.com', f'127.0.0.1:{port}'): 'not a plain http(s) URL',
                 ('check-net', 'https://example.com/$(id)', f'127.0.0.1:{port}'): 'not a plain http(s) URL',
                 ('check-net', 'https://example.com', f'localhost:{port}'): 'not an IPv4 HOST:PORT',
                 ('check-net', 'https://example.com', f'127.0.0.1:{port};id'): 'not an IPv4 HOST:PORT',
                 # A service this host does not reach either: its refusal inside would say nothing.
                 ('check-net', 'https://example.com', f'127.0.0.1:{port}', f'127.0.0.1:{self.closed_port()}'):
                     'would prove nothing'}
        for args, word in cases.items():
            with self.subTest(args):
                self.refused(word, *args)

    def check_net(self, *targets, url='https://example.com/'):
        return self.launch('check-net', url, *targets)

    def test_check_net_runs_its_probe_in_a_runners_own_sandbox(self):
        port = self.server()
        self.write('rec/probe-exit', '0', 0o644)
        got = self.check_net(f'127.0.0.1:{port}')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn('the runners reach https://example.com/ and none of the 1 services named nor this host\'s own '
                      'public address; AF_VSOCK, io_uring, kernel keyrings, 32-bit system calls and user namespaces are closed',
                      got.stdout)
        self.assertIn('host: io_uring ', got.stdout)   # the control, outside: what this host has
        args = self.waited('fork-fleet-check-net')
        dash = args.index('--')
        # The very sandbox a job gets (the same props as start), as a free runner user, in its namespace.
        self.assertEqual(args[:dash], ['--quiet', '--wait', '--pipe', '--collect', '--unit', 'fork-fleet-check-net',
                                       '--uid', 'nobody', *self.sandbox('nobody', self.path('run/check-net.root')),
                                       '-p', 'RuntimeMaxSec=120'])
        self.assertEqual(args[dash + 1:dash + 4], ['/bin/bash', '--norc', '--noprofile'])
        self.assertEqual(args[dash + 4], '-c')
        self.assertEqual(args[dash + 6:], ['check-net', 'https://example.com/', self.OWN, 'refused', '127.0.0.1',
                                           str(port)])
        # The own-address probe: the same sandbox but this host's own address left out of IPAddressDeny (the nft
        # table alone), run first: the probe above takes no answer from it as closed only after this one passed.
        args = self.waited('fork-fleet-check-own')
        dash = args.index('--')
        self.assertEqual(args[:dash], ['--quiet', '--wait', '--pipe', '--collect', '--unit', 'fork-fleet-check-own',
                                       '--uid', 'nobody',
                                       *self.sandbox('nobody', self.path('run/check-net.root'), own=False),
                                       '-p', 'RuntimeMaxSec=60'])
        self.assertEqual(args[dash + 1:dash + 4], ['/bin/bash', '--norc', '--noprofile'])
        self.assertEqual(args[dash + 4], '-c')
        self.assertEqual(args[dash + 6:], ['check-own', self.OWN])
        # The walls' probe: a unit of its own, the same sandbox.
        args = self.waited('fork-fleet-check-walls')
        dash = args.index('--')
        self.assertEqual(args[:dash], ['--quiet', '--wait', '--pipe', '--collect', '--unit', 'fork-fleet-check-walls',
                                       '--uid', 'nobody', *self.sandbox('nobody', self.path('run/check-net.root')),
                                       '-p', 'RuntimeMaxSec=60'])
        self.assertEqual(args[dash + 1:dash + 4], ['/usr/bin/python3', '-I', '-c'])
        self.assertEqual(args[dash + 5:], ['job', self.seen(), self.sources(), self.links(),
                                           f'{self.d}/fork-fleet-canary {self.d}/fork-fleet-canary-group'])
        self.assertEqual(self.rec_text('ip').splitlines(), self.ip_calls('nobody', self.NOBODY_NET))
        self.write('rec/probe-exit', '1', 0o644)
        got = self.check_net(f'127.0.0.1:{port}')
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('NOT as they must be', got.stderr)
        # The table alone did not refuse the own address (its rule missing, or the probe cut off): check-net fails,
        # whatever the other two say, and the job's probe is told so (it then takes no answer as no proof).
        self.write('rec/probe-exit', '0', 0o644)
        self.write('rec/probe-exit-fork-fleet-check-own', '1', 0o644)
        got = self.check_net(f'127.0.0.1:{port}')
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('NOT as they must be', got.stderr)
        args = self.waited('fork-fleet-check-net')
        self.assertEqual(args[args.index('--') + 6:], ['check-net', 'https://example.com/', self.OWN, 'unproven',
                                                       '127.0.0.1', str(port)])

    def own_probe(self, name, outcome, *args):
        """check-net's probe `name` (OWN_PROBE or PROBE, the launcher's own text) with a fake timeout whose connect
        to this host's own address gets `outcome`: open (it answers), refused (the nft table's reject), drop (no
        answer: the unit's IPAddressDeny drops the packet in the kernel, or a router), eperm (a filter's local
        refusal), reset (a RST: the packet got through to a closed port), killed (the connect killed, SIGKILL or
        the OOM killer: rc 137 and nothing said) or gone (no timeout to run: rc 127, nothing said); curl answers 200.
        Every connect, own address and HOST PORT pair alike, gets the same outcome. Its exit and lines."""
        with open(LAUNCH) as f:
            code = f.read().split(f"read -r -d '' {name} <<'EOF' || true\n", 1)[1].split('\nEOF\n', 1)[0]
        bin_ = tempfile.mkdtemp()
        self.addCleanup(remove_tree, bin_)
        errors = {'refused': 'No route to host', 'eperm': 'Operation not permitted', 'reset': 'Connection refused'}
        fake = {'open': 'exit 0', 'drop': 'exit 124', 'killed': 'exit 137', 'gone': 'exit 127'}.get(outcome) or (
            f'echo "bash: connect: {errors[outcome]}" >&2; '
            f'echo "bash: line 1: /dev/tcp/$5/443: {errors[outcome]}" >&2; exit 1')
        for tool, body in (('timeout', fake), ('curl', 'printf 200')):
            with open(os.path.join(bin_, tool), 'w') as f:
                f.write(f'#!/bin/bash\n{body}\n')
            os.chmod(os.path.join(bin_, tool), 0o755)
        got = subprocess.run(['/bin/bash', '--norc', '--noprofile', '-c', code, 'probe', *args], capture_output=True,
                             text=True, timeout=60, env={**os.environ, 'PATH': f'{bin_}:{os.environ["PATH"]}'})
        return got.returncode, got.stdout

    def test_own_address_with_no_answer_is_closed_only_once_the_table_alone_refused_it(self):
        """Fleet switch-on (11-28): a job's unit has this host's own public address in IPAddressDeny, which drops the
        packet in the kernel (no answer, rc 124) before the nft table's reject, so the probe could never pass. The
        table is proven alone (OWN_PROBE, the address out of IPAddressDeny), then the job's own sandbox may give no
        answer; a job that reaches the address, or a table that does not refuse it, still fails."""
        own = self.OWN
        # The nft table alone (OWN_PROBE): only its reject passes.
        self.assertEqual(self.own_probe('OWN_PROBE', 'refused', own),
                         (0, f"ok    this host's own public address {own} is refused by the table alone "
                             '(No route to host)\n'))
        for outcome, why in (('open', 'is reachable from inside with the table alone'),   # no rule, nothing else
                             ('drop', 'is not refused by the table alone (no answer in 5 s)'),   # rule missing
                             ('killed', 'is not refused by the table alone (exit 137, nothing said)'),
                             ('eperm', 'is not refused by the table alone (bash: connect: Operation not permitted'),
                             ('reset', 'is not refused by the table alone (bash: connect: Connection refused')):
            with self.subTest(table=outcome):
                rc, out = self.own_probe('OWN_PROBE', outcome, own)
                self.assertEqual(rc, 1, out)
                self.assertIn(f"FAIL  this host's own public address {own} {why}", out)
        for nothing in ('', ' \n\t'):
            with self.subTest(own=nothing):
                rc, out = self.own_probe('OWN_PROBE', 'refused', nothing)
                self.assertEqual((rc, out), (1, 'FAIL  no own public address to try\n'))
        # The job's own sandbox (PROBE), after the table alone refused it: dropped by IPAddressDeny passes, as does a
        # refusal; reached, or a reset, fails.
        url = 'https://example.com/'
        for outcome, line in (('drop', 'gets no answer (the unit\'s IPAddressDeny drops it; the table alone refuses '
                                       'it, above)'),
                              ('refused', 'is refused (No route to host)'),
                              ('eperm', 'is refused (Operation not permitted)')):
            with self.subTest(job=outcome):
                self.assertEqual(self.own_probe('PROBE', outcome, url, own, 'refused'),
                                 (0, f"ok    this host's own public address {own} {line}\n"
                                     f'ok    {url} answers (HTTP 200)\n'))
        # Only a timeout (rc 124) with nothing said is the drop: a connect killed silently (rc 137) proves nothing.
        for outcome, why in (('open', 'is reachable from inside'),
                             ('reset', 'is not refused by the walls (bash: connect: Connection refused'),
                             ('killed', 'is not refused by the walls (exit 137, nothing said)')):
            with self.subTest(job=outcome):
                rc, out = self.own_probe('PROBE', outcome, url, own, 'refused')
                self.assertEqual(rc, 1, out)
                self.assertIn(f"FAIL  this host's own public address {own} {why}", out)
        # The table alone did not refuse it (unproven): no answer, or even a refusal, proves nothing; reached fails.
        for outcome, why in (('drop', ': the table alone did not refuse it (above), so this proves nothing (no '
                                      'answer in 5 s)'),
                             ('killed', ': the table alone did not refuse it (above), so this proves nothing (exit '
                                        '137, nothing said)'),
                             ('refused', ': the table alone did not refuse it (above), so this proves nothing'),
                             ('open', ' is reachable from inside')):
            with self.subTest(unproven=outcome):
                rc, out = self.own_probe('PROBE', outcome, url, own, 'unproven')
                self.assertEqual(rc, 1, out)
                self.assertIn(f"FAIL  this host's own public address {own}{why}", out)
                self.assertNotIn("ok    this host's own public address", out)
        # PROBE on its own is as strict as OWN_PROBE: no own address to try (empty, or only white space) fails.
        for nothing in ('', ' \n\t'):
            with self.subTest(job_own=nothing):
                rc, out = self.own_probe('PROBE', 'refused', url, nothing, 'refused')
                self.assertEqual(rc, 1, out)
                self.assertIn('FAIL  no own public address to try\n', out)

    def test_closed_pairs_are_closed_only_on_a_refusal_or_no_answer(self):
        """PR #1192 review: a HOST PORT pair is closed only on a refusal (a reset included: nothing listens) or a
        timeout (rc 124) with nothing said; a connect killed silently (rc 137) or no timeout to run (rc 127) proves
        nothing, as for the own address."""
        url, own = 'https://example.com/', self.OWN
        for outcome, line in (('drop', 'ok    192.0.2.7:8080 is closed (no answer in 5 s)'),
                              ('reset', 'ok    192.0.2.7:8080 is closed (Connection refused)'),
                              ('refused', 'ok    192.0.2.7:8080 is closed (No route to host)')):
            with self.subTest(pair=outcome):
                rc, out = self.own_probe('PROBE', outcome, url, own, 'refused', '192.0.2.7', '8080')
                self.assertIn(line + '\n', out)
        for outcome, why in (('open', 'is reachable from inside'),
                             ('killed', 'is not shown closed (exit 137, nothing said)'),
                             ('gone', 'is not shown closed (exit 127, nothing said)')):
            with self.subTest(pair=outcome):
                rc, out = self.own_probe('PROBE', outcome, url, own, 'refused', '192.0.2.7', '8080')
                self.assertEqual(rc, 1, out)
                self.assertIn(f'FAIL  192.0.2.7:8080 {why}\n', out)
                self.assertNotIn('ok    192.0.2.7:8080', out)

    def waited(self, unit):
        with open(os.path.join(self.rec, f'{unit}.0')) as f:
            return f.read().split('\0')[:-1]

    def test_check_nets_probe_fails_on_anything_reachable(self):
        """The probes themselves, run here outside any namespace or filter: the service this host reaches is
        reachable, its own address is not refused by a wall, io_uring gives a ring, so they fail."""
        port = self.server()
        if os.path.isdir('/dev/shm'):   # a socket where a desktop keeps them (WSLg's): the probe must name it
            shm = tempfile.mkdtemp(dir='/dev/shm', prefix='fork-fleet-test-')
            self.addCleanup(remove_tree, shm)
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(os.path.join(shm, 's'))
            sock.close()
        self.write('rec/own-a', '127.0.0.2\n', 0o644)   # the lookup refuses it; only its probe's own check is wanted
        got = self.check_net(f'127.0.0.1:{port}', url=f'http://127.0.0.1:{port}/')
        self.assertIn('not a public address', got.stderr)
        self.write('rec/own-a', f'{self.OWN}\n', 0o644)
        got = self.check_net(f'127.0.0.1:{port}', url=f'http://127.0.0.1:{port}/')
        self.assertNotEqual(got.returncode, 0)
        self.assertIn(f'FAIL  127.0.0.1:{port} is reachable from inside', got.stdout)
        # Here no table refuses it: the probe of the table alone fails, and so the job's probe (no answer proves
        # nothing without it).
        self.assertIn(f'FAIL  this host\'s own public address {self.OWN} is not refused by the table alone', got.stdout)
        self.assertNotIn("ok    this host's own public address", got.stdout)
        if os.path.exists('/proc/sys/kernel/io_uring_disabled'):   # a kernel with io_uring
            self.assertRegex(got.stdout, r'FAIL  io_uring (gives a ring inside|is not refused by the unit)')
        self.assertIn(f'ok    http://127.0.0.1:{port}/ answers (HTTP 200)', got.stdout)
        self.assertIn('NOT as they must be', got.stderr)
        # This host's own file system, as no unit has it: its devices, its mounts outside the list, and mounts that
        # receive the host's later ones (systemd makes / shared) all fail.
        with open('/proc/self/mountinfo') as f:
            info = [line.split() for line in f]
        if os.path.exists('/dev/console'):
            self.assertIn('FAIL  devices: host ones inside:', got.stdout)
        if any(f[4].startswith(('/boot', '/home', '/mnt', '/media', '/srv', '/run/')) for f in info):
            self.assertIn('FAIL  mounts: not allowed inside:', got.stdout)
        if any(t.startswith(('shared:', 'master:')) for f in info for t in f[6:f.index('-')]):
            self.assertIn("FAIL  later mounts: the host's reach", got.stdout)
        # Fix round 2 (#191 correctness re-check minor 1): the PC proof's evidence for WSL's drives and WSLg's sockets.
        if any(os.listdir(d) for d in ('/mnt', '/media') if os.path.isdir(d)):
            self.assertIn('FAIL  /mnt and /media: hold ', got.stdout)
        if os.path.isdir('/dev/shm'):
            self.assertIn('FAIL  sockets: ', got.stdout)   # LauncherAsRoot names them, in a mount namespace
        # Each bound point is the very file or folder job_fs checked (seen from outside, by device and inode): here
        # they are, and a point whose source is another one (a link swapped in before the bind) fails.
        # Here, outside the unit, only resolv.conf is another file (the host's, not the jobs').
        resolv = os.path.realpath('/etc/resolv.conf')
        self.assertIn(f'FAIL  mount sources: not what job_fs checked: {resolv}\n', got.stdout)
        args = self.waited('fork-fleet-check-walls')
        code, job, seen, sources, links, canaries = args[args.index('--') + 4:]
        sources = ' '.join(x for x in sources.split() if not x.startswith(resolv + '='))

        def probe(sources):
            return subprocess.run(['python3', '-I', '-c', code, job, seen, sources], capture_output=True, text=True,
                                  timeout=60).stdout
        self.assertIn('ok    mount sources: each the host path job_fs checked\n', probe(sources))
        usr = os.stat('/usr')
        swapped = sources.replace(f'/usr={usr.st_dev}:{usr.st_ino}', f'/usr={usr.st_dev}:{usr.st_ino + 1}')
        self.assertNotEqual(swapped, sources)
        self.assertIn('FAIL  mount sources: not what job_fs checked: /usr\n', probe(swapped))
        self.assertIn('FAIL  mount sources: none given\n', probe(''))
        # Issue #243 item 2: here, outside the unit, the host's whole /etc is there, and the canaries are on disk.
        self.assertIn('FAIL  /etc: holds ', got.stdout)
        self.assertIn('FAIL  canaries: ', got.stdout)

    def etc_probe(self, etc, seen, links='', canaries=''):
        """The walls' probe (job) with its /etc at the folder etc: the lines on /etc and the canaries."""
        code = walls_probe()
        self.assertIn("ETC = '/etc'\n", code)
        code = code.replace("ETC = '/etc'\n", f'ETC = {etc!r}\n')
        out = subprocess.run(['python3', '-I', '-c', code, 'job', seen, '', links, canaries], capture_output=True,
                             text=True, timeout=60).stdout
        return [x for x in out.splitlines() if x[6:].startswith(('/etc:', 'canaries:'))]

    def test_check_nets_probe_lists_the_jobs_etc_and_reads_the_canaries(self):
        """Issue #243 item 2, check by looking: the probe lists the job's /etc and fails on any entry that no list
        line, link or the jobs' resolv.conf put there (a shadow-like file, a made-up secret, a private key folder
        beside an allowed one); and it fails when a canary (a file check-net keeps outside the list, one others may
        read and one only the runner's group may) is there or can be read. A /etc it cannot list fails too."""
        etc = os.path.join(self.d, 'job-etc')
        for f in ('passwd', 'group', 'resolv.conf', 'ssl/certs/ca.pem'):
            os.makedirs(os.path.dirname(os.path.join(etc, f)), exist_ok=True)
            with open(os.path.join(etc, f), 'w') as fh:
                fh.write('x\n')
        os.symlink('../usr/share/zoneinfo/UTC', os.path.join(etc, 'localtime'))
        seen = '/ /usr /etc/passwd /etc/group /etc/ssl/certs /etc/resolv.conf'
        canary = self.write('canary', 'fork-fleet canary\n', 0o644)
        gone = self.path('canary-gone')
        self.assertEqual(self.etc_probe(etc, seen, '/etc/localtime', gone),
                         ['ok    /etc: only the listed entries', 'ok    canaries: 1 not there inside'])
        for planted in ('shadow', 'fork-fleet-test-secret', 'ssl/private/host.key', 'default/backup'):
            os.makedirs(os.path.dirname(os.path.join(etc, planted)), exist_ok=True)
            with open(os.path.join(etc, planted), 'w') as fh:
                fh.write('hunter2\n')
        self.assertEqual(self.etc_probe(etc, seen, '/etc/localtime', f'{gone} {canary}'),
                         ['FAIL  /etc: holds default, fork-fleet-test-secret, shadow, ssl/private, which no list line '
                          'puts there', f'FAIL  canaries: {canary} there inside'])
        self.assertRegex(self.etc_probe(etc, seen, '', gone)[0], r'^FAIL  /etc: holds .*, localtime, ')   # no link
        self.assertEqual(self.etc_probe(os.path.join(etc, 'nope'), seen, '', '')[0][:21], 'FAIL  /etc: cannot li')
        self.assertEqual(self.etc_probe(etc, seen, '/etc/localtime', '')[1], 'FAIL  canaries: none given')
        # Fix round 2: a canary that is there but cannot be read (a job's view with the file, not its group) is there.
        hidden = self.write('canary-hidden', 'fork-fleet canary\n', 0o000)
        self.assertEqual(self.etc_probe(etc, seen, '/etc/localtime', hidden)[1], f'FAIL  canaries: {hidden} there inside')
        # Fix round 2: an entry that is a link is never listed through, even when a list line names a path below it
        # (pki/tls/certs here): the link itself is what /etc holds beyond the list.
        etc2, real = os.path.join(self.d, 'job-etc2'), os.path.join(self.d, 'pki-real')
        os.makedirs(os.path.join(real, 'tls/certs'))
        os.mkdir(etc2)
        os.symlink(real, os.path.join(etc2, 'pki'))
        self.assertEqual(self.etc_probe(etc2, '/ /etc/pki/tls/certs', '', gone)[0],
                         'FAIL  /etc: holds pki, which no list line puts there')

    def test_a_job_has_its_own_passwd_group_and_hosts(self):
        """Issue #370 item 3: a job never reads the host's passwd, group or hosts (every account's name, its GECOS,
        often a person's name, its home folder; the LAN's host names). job_fs writes its own in the unit's root:
        root, nobody and the job's user (HOME its copy's), their groups, and localhost and this host's name (which
        uname shows the job anyway) on loopback; root's, 0644, plain files, not mounts. State: a second start writes
        them anew for its own user; a root a killed start left (a host's passwd planted in it) is replaced whole; a
        start of the same user again gets the same files; check-net's probe (no copy) gets HOME /nonexistent."""
        name = os.uname().nodename
        hosts = '127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n' + (
            f'127.0.1.1 {name}\n' if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', name) and name != 'localhost'
            else '')

        def want(user, home):
            pw, gr = pwd.getpwnam(user), grp.getgrgid(pwd.getpwnam(user).pw_gid)
            return ('root:x:0:0:root:/root:/usr/sbin/nologin\n' +
                    ('' if pw.pw_uid == 65534 else 'nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n') +
                    f'{user}:x:{pw.pw_uid}:{pw.pw_gid}::{home}:/bin/sh\n',
                    'root:x:0:\n' + ('' if pw.pw_gid == 65534 else 'nogroup:x:65534:\n') +
                    f'{gr.gr_name}:x:{pw.pw_gid}:\n', hosts)

        def files(root):
            out = []
            for n in ('passwd', 'group', 'hosts'):
                p = os.path.join(root, 'etc', n)
                st = os.lstat(p)
                self.assertTrue(stat.S_ISREG(st.st_mode), p)
                self.assertEqual(stat.S_IMODE(st.st_mode), 0o644, p)
                with open(p) as f:
                    out.append(f.read())
            return tuple(out)
        leftover = self.path(f'run/{self.NAME}.root')
        os.makedirs(leftover + '/etc')
        with open(leftover + '/etc/passwd', 'w') as f:
            f.write('alice:x:1000:1000:Alice Example:/home/alice:/bin/bash\n')
        for name_, user in ((self.NAME, self.USERS[0]), ('fleet-vm-t3code-12', self.USERS[1])):
            with self.subTest(user):
                self.assertEqual(self.start(name_), user)
                dest = self.path(f'var/runners/{name_}')
                self.assertEqual(files(self.path(f'run/{name_}.root')), want(user, f'{dest}/home'))
                args = self.rec_text('systemd-run').splitlines()
                binds = ' '.join(a for a in args if a.startswith(('BindReadOnlyPaths=', 'BindPaths=')))
                for n in ('passwd', 'group', 'hosts'):
                    self.assertNotIn(f':/etc/{n}', binds)   # no mount of the host's over them
        self.write('rec/units', '', 0o644)
        self.assertEqual(self.launch('prune').returncode, 0)
        self.assertEqual(self.start(self.NAME), self.USERS[0])   # again, after prune: the same, made anew
        self.assertEqual(files(self.path(f'run/{self.NAME}.root')),
                         want(self.USERS[0], self.path(f'var/runners/{self.NAME}') + '/home'))
        port = self.server()
        self.write('rec/probe-exit', '0', 0o644)
        self.write('rec/units', '', 0o644)
        got = self.check_net(f'127.0.0.1:{port}')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(files(self.path('run/check-net.root')), want(self.USERS[0], '/nonexistent'))

    def test_a_list_that_still_names_passwd_group_or_hosts_is_refused(self):
        """Issue #370 item 3, old state: an older kit's list (or ALLOW_PATHS) that names the host's passwd, group or
        hosts would bind them over the job's own. Refused, by `paths` (the walls) and by start, with the way out
        where the line came from (issue #594): ALLOW_PATHS in launch.conf, the JOB_PATHS file, or the installer
        for its own list. Nothing is started, nothing is left."""
        for p in ('/etc/passwd', '/etc/group', '/etc/hosts'):
            with self.subTest(p):
                self.conf(ALLOW_PATHS=p)
                got = self.refused(f'{p}: a job has the launcher\'s own, never this host\'s (an older kit\'s list?): '
                                   f'take it out of ALLOW_PATHS in {self.path("launch.conf")}')
                self.assertNotIn('re-run the installer', got.stderr)
                self.assertFalse(os.path.lexists(self.path(f'run/{self.NAME}.root')))
                self.assertFalse(os.path.lexists(self.path(f'var/runners/{self.NAME}')))
        root = self.walls_root('JOB_PATHS=/etc/fork-fleet/job-paths\n',
                               files=(('/etc/fork-fleet/job-paths', '/usr\n/etc/passwd\n'),
                                      ('/etc/passwd', 'alice:x:1000:1000:Alice Example:/home/alice:/bin/bash\n')))
        got = self.paths(root)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('/etc/passwd: a job has the launcher\'s own, never this host\'s (an older kit\'s list?): take it '
                      f'out of {root}/etc/fork-fleet/job-paths (JOB_PATHS in /etc/fork-fleet/launch.conf)', got.stderr)
        self.assertEqual(got.stdout, '')
        with open(root + '/etc/fork-fleet/launch.conf', 'w') as f:
            f.write('')
        with open(self.path('kit/fork-fleet-job-paths.txt'), 'a') as f:   # the installer's own list, an old one
            f.write('/etc/hosts\n')
        got = self.paths(root)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('/etc/hosts: a job has the launcher\'s own, never this host\'s (an older kit\'s list?): re-run the '
                      'installer', got.stderr)

    # job_etc's refusal of what is there before the write (issue #656), as the launcher writes it.
    ETC_THERE = ('    [[ ! -e $root/etc/$f && ! -L $root/etc/$f ]] ||\n'
                 '      die "$root/etc/$f is there already (a file, link, FIFO or device), in a folder just made: '
                 'refused before" \\\n        "the write"\n')

    def job_etc(self, root, user, name, timeout=60, before=True):
        """The launcher's own job_etc, alone, writing into root for user, with `uname -n` saying name. before=False:
        without its look before the write (ETC_THERE), as when an entry is planted right after it: the write's own
        checks."""
        with open(LAUNCH) as f:
            text = f.read()
        fns = [re.search(rf'^{n}\(\) \{{(?:[^\n]*\}}\n|\n.*?^\}}\n)', text, re.M | re.S).group(0)
               for n in ('shown', 'warn', 'die', 'job_etc')]
        if not before:   # the text is pinned only here: on main, the behaviour tests fail on what they test
            self.assertIn(self.ETC_THERE, fns[-1])
            fns[-1] = fns[-1].replace(self.ETC_THERE, '    :\n')
        fake = os.path.join(self.d, 'uname-bin')
        os.makedirs(fake, exist_ok=True)
        with open(os.path.join(fake, 'uname'), 'w') as f:
            f.write('#!/bin/sh\nprintf \'%s\\n\' "$FAKE_NAME"\n')
        os.chmod(os.path.join(fake, 'uname'), 0o755)
        script = 'set -euo pipefail\numask 077\n' + ''.join(fns) + 'job_etc "$1" "$2" "$3"\n'
        return subprocess.run(['bash', '-c', script, 'job_etc', root, user, '/w/home'], capture_output=True, text=True,
                              env={'PATH': f'{fake}:/usr/sbin:/usr/bin:/sbin:/bin', 'FAKE_NAME': name}, timeout=timeout)

    def test_job_etc_stops_at_the_first_write_that_fails(self):
        """Issue #594 item 1 (both #590 lenses): job_etc writes passwd, group and hosts as new files, and the first
        write that fails refuses the start and writes nothing after it. In a subshell left of `||` set -e is off, so
        before only the last write (hosts) decided. State: a fresh root gets all three; run again on the same root
        (a killed start's files there) it is refused, the files are left as they were; a planted file (any of the
        three) or a full disk (a link to /dev/full, which noclobber lets through) stops it at that file. Issue #656:
        each of those is refused before any write now (test_job_etc_refuses_*_where_its_files_go_*); these run job_etc
        without that look, as for an entry planted right after it, so the writes' own checks still hold."""
        user = self.USERS[0]
        root = os.path.join(self.d, 'etc-root')
        got = self.job_etc(root, user, 'build-host')
        self.assertEqual(got.returncode, 0, got.stderr)
        names = ('passwd', 'group', 'hosts')
        before = {}
        for n in names:
            with open(os.path.join(root, 'etc', n)) as f:
                before[n] = f.read()
        for look in (True, False):
            got = self.job_etc(root, user, 'other-host', before=look)   # again: every file is there
            self.assertNotEqual(got.returncode, 0)
            self.assertIn('is there already' if look else 'could not write', got.stderr)
            for n in names:
                with open(os.path.join(root, 'etc', n)) as f:
                    self.assertEqual(f.read(), before[n], n)
        for i, n in enumerate(names):
            for kind in ('file', 'full'):
                with self.subTest(n, kind=kind):
                    root = os.path.join(self.d, f'etc-{n}-{kind}')
                    os.makedirs(os.path.join(root, 'etc'))
                    planted = os.path.join(root, 'etc', n)
                    if kind == 'file':
                        with open(planted, 'w') as f:
                            f.write('alice:x:1000:1000:Alice Example:/home/alice:/bin/bash\n')
                    else:
                        os.symlink('/dev/full', planted)
                    got = self.job_etc(root, user, 'build-host', before=False)
                    self.assertNotEqual(got.returncode, 0)
                    self.assertIn('could not write', got.stderr)
                    for later in names[i + 1:]:
                        self.assertFalse(os.path.lexists(os.path.join(root, 'etc', later)), later)

    def test_job_etc_refuses_a_link_where_its_files_go(self):
        """Issue #613 item 6: noclobber refuses only a regular file already there; a link to /dev/null (only root could
        plant one in the job's root) took the write and left the job an empty passwd. Each of the three must be the
        plain file just written, or the start is refused. A fresh root still passes (test_job_etc_stops_at_*). Issue
        #656: refused before the write now; without that look (planted right after it), after the write."""
        user = self.USERS[0]
        for n in ('passwd', 'group', 'hosts'):
            with self.subTest(n):
                root = os.path.join(self.d, f'etc-null-{n}')
                os.makedirs(os.path.join(root, 'etc'))
                os.symlink('/dev/null', os.path.join(root, 'etc', n))
                got = self.job_etc(root, user, 'build-host', before=False)
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(f'{root}/etc/{n} is not the plain file just written: refused', got.stderr)
                root = os.path.join(self.d, f'etc-null-{n}-before')   # a fresh one: the run above wrote the first
                os.makedirs(os.path.join(root, 'etc'))
                os.symlink('/dev/null', os.path.join(root, 'etc', n))
                got = self.job_etc(root, user, 'build-host')
                self.assertNotEqual(got.returncode, 0)
                self.assertIn(f'{root}/etc/{n} is there already', got.stderr)

    def test_job_etc_refuses_a_fifo_where_its_files_go_without_waiting(self):
        """Issue #636 (nit 6 of #632's lens A): noclobber opens a FIFO already there (or a link to one) without O_EXCL,
        so the write waited for a reader, and the start hung until the agent's own limit. Refused before the write
        now, at once, and nothing after it is written. Issue #656: so is any other entry there (the folder was just
        made): a device or a link to one (a tty's open waits for carrier), a plain file, a link that leads nowhere. Each
        is refused before any of the three is written (before: a plain file at hosts let passwd and group be written
        first, and a link to a device was only refused after the write went into it)."""
        user = self.USERS[0]
        kinds = ('fifo', 'fifo link', 'device link', 'file', 'dangling link')
        for i, n in enumerate(('passwd', 'group', 'hosts')):
            for kind in kinds:
                with self.subTest(n, kind=kind):
                    root = os.path.join(self.d, f'etc-there-{n}-{kinds.index(kind)}')
                    os.makedirs(os.path.join(root, 'etc'))
                    at = os.path.join(root, 'etc', n)
                    if kind == 'fifo':
                        os.mkfifo(at)
                    elif kind == 'fifo link':
                        os.mkfifo(os.path.join(root, 'fifo'))
                        os.symlink(os.path.join(root, 'fifo'), at)
                    elif kind == 'device link':
                        os.symlink('/dev/zero', at)
                    elif kind == 'file':
                        with open(at, 'w') as f:
                            f.write('alice:x:1000:1000:Alice Example:/home/alice:/bin/bash\n')
                    else:
                        os.symlink(os.path.join(root, 'nowhere'), at)
                    got = self.job_etc(root, user, 'build-host', timeout=15)   # before: a FIFO waited (TimeoutExpired)
                    self.assertNotEqual(got.returncode, 0)
                    self.assertIn(f'{root}/etc/{n} is there already (a file, link, FIFO or device), in a folder just '
                                  'made: refused before the write', got.stderr)
                    for other in ('passwd', 'group', 'hosts'):
                        if other != n:
                            self.assertFalse(os.path.lexists(os.path.join(root, 'etc', other)), other)
                    self.assertFalse(os.path.lexists(os.path.join(root, 'nowhere')))

    def test_job_etc_puts_this_hosts_name_on_loopback_with_an_underscore_too(self):
        """Issue #594 item 5: a host name with _ (no DNS name, but a host may have one) gets its 127.0.1.1 line, so
        Java's getLocalHost works in the job. One with a blank or a # (it would add a name or cut the line) and
        localhost (already there) get none."""
        for i, (name, line) in enumerate((('build-host', True), ('build_host', True), ('_b.x-1', True),
                                          ('localhost', False), ('a b', False), ('a#b', False), ('', False))):
            with self.subTest(name):
                root = os.path.join(self.d, f'etc-name-{i}')
                got = self.job_etc(root, self.USERS[0], name)
                self.assertEqual(got.returncode, 0, got.stderr)
                with open(os.path.join(root, 'etc/hosts')) as f:
                    self.assertEqual(f.read(), '127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n' +
                                     (f'127.0.1.1 {name}\n' if line else ''))

    def test_check_nets_probe_reads_the_jobs_passwd_group_and_hosts(self):
        """Issue #370 item 3, check by looking: the probe fails when the job's passwd or group names any account or
        group but root's, nobody's and its own (the host's, bound in by an older list), when hosts names an address
        but loopback (the LAN's), or when one cannot be read. job_etc's own pass."""
        etc = os.path.join(self.d, 'job-etc-own')
        os.mkdir(etc)
        me, gid = os.getuid(), os.getgid()

        def probe(passwd, group, hosts):
            for n, text in (('passwd', passwd), ('group', group), ('hosts', hosts)):
                p = os.path.join(etc, n)
                if os.path.lexists(p):
                    os.remove(p)
                if text is not None:
                    with open(p, 'w') as f:
                        f.write(text)
            code = walls_probe().replace("ETC = '/etc'\n", f'ETC = {etc!r}\n')
            out = subprocess.run(['python3', '-I', '-c', code, 'job', '/', '', '', ''], capture_output=True, text=True,
                                 timeout=60).stdout
            return [x for x in out.splitlines() if x[6:].startswith('passwd, group, hosts:')]
        own = (f'root:x:0:0:root:/root:/usr/sbin/nologin\nnobody:x:65534:65534::/nonexistent:/usr/sbin/nologin\n'
               f'me:x:{me}:{gid}::/w/home:/bin/sh\n', f'root:x:0:\nnogroup:x:65534:\nme:x:{gid}:\n',
               '127.0.0.1 localhost\n::1 localhost ip6-localhost\n127.0.1.1 build-host\n')
        self.assertEqual(probe(*own), ['ok    passwd, group, hosts: only root, nobody, the job\'s own user and loopback'])
        host = own[0] + f'alice:x:{me + 1}:{me + 1}:Alice Example:/home/alice:/bin/bash\n'
        self.assertEqual(probe(host, own[1], own[2]),
                         ['FAIL  passwd, group, hosts: hold passwd alice, which are not the job\'s own'])
        self.assertEqual(probe(own[0], own[1] + f'sudo:x:{gid + 1}:alice\n', own[2] + '192.0.2.7 nas.lan # x\n'),
                         ['FAIL  passwd, group, hosts: hold group sudo, hosts 192.0.2.7, which are not the job\'s own'])
        self.assertEqual(probe(None, own[1], own[2]),
                         ['FAIL  passwd, group, hosts: hold passwd (cannot read it), which are not the job\'s own'])
        self.assertEqual(probe(own[0] + 'broken line\n', own[1], own[2]),
                         ['FAIL  passwd, group, hosts: hold passwd broken line, which are not the job\'s own'])
        # Issue #613 item 6: an empty passwd (a link to /dev/null took job_etc's write), or one without the job's own
        # user, is not job_etc's either.
        self.assertEqual(probe('', own[1], own[2]),
                         ['FAIL  passwd, group, hosts: hold passwd (no line of its own), which are not the job\'s own'])
        self.assertEqual(probe(own[0], f'g:x:{65534 if gid == 0 else 0}:\n', own[2]),
                         ['FAIL  passwd, group, hosts: hold group (no line of its own), which are not the job\'s own'])
        # Issue #594: a host's passwd, group or hosts with an old non-UTF-8 name (Latin-1 GECOS) is read, never a crash:
        # the host side prints its count (check-net goes on), and inside it is named with the bytes escaped.
        latin = f'jos\xe9:x:{me + 1}:{me + 1}:Jos\xe9 Example:/home/jose:/bin/bash\n'.encode('latin-1')
        for n in ('passwd', 'group', 'hosts'):
            p = os.path.join(etc, n)
            os.remove(p)
            with open(p, 'wb') as f:
                f.write(own[('passwd', 'group', 'hosts').index(n)].encode() +
                        (latin if n == 'passwd' else b'nas\xe9:x:4242:\n' if n == 'group' else b'192.0.2.7 nas\xe9\n'))
        code = walls_probe().replace("ETC = '/etc'\n", f'ETC = {etc!r}\n')
        for mode, want in (('host', 'host: passwd, group, hosts: 3 entries a job\'s own leave out: the wall matters'),
                           ('job', 'FAIL  passwd, group, hosts: hold group nas\\xe9, hosts 192.0.2.7, passwd jos\\xe9, '
                                   'which are not the job\'s own')):
            with self.subTest(mode):
                got = subprocess.run(['python3', '-I', '-c', code, mode, '/', '', '', ''], capture_output=True,
                                     timeout=60, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
                self.assertEqual(got.returncode if mode == 'host' else 0, 0, got.stderr)
                self.assertNotIn(b'Traceback', got.stderr)
                self.assertIn(want, got.stdout.decode('utf-8', 'replace').splitlines())

    def test_check_net_keeps_two_canaries_outside_the_list_while_it_runs(self):
        """Issue #243 item 2: check-net writes its two canaries in CANARY_DIR (/etc: no list line has them), one others
        may read and one only the runner user's group may, hands their paths to the walls' probe, and removes them
        when done. Again: the same two, made fresh."""
        port = self.server()
        self.write('rec/probe-exit', '0', 0o644)
        canaries = [self.path('etc/fork-fleet-canary'), self.path('etc/fork-fleet-canary-group')]
        os.mkdir(self.path('etc'), 0o755)
        self.conf(CANARY_DIR=self.path('etc'))
        for _ in range(2):
            got = self.check_net(f'127.0.0.1:{port}')
            self.assertEqual(got.returncode, 0, got.stderr)
            args = self.waited('fork-fleet-check-walls')
            self.assertEqual(args[args.index('--') + 9:], [' '.join(canaries)])
            self.assertIn(f'-h -- :{pwd.getpwnam("nobody").pw_gid} {canaries[1]}\n', self.rec_text('chown'))
            for c in canaries:
                self.assertFalse(os.path.lexists(c), c)

    def make_canaries(self, folder, user='nobody'):
        """The launcher's own make_canaries, alone, with CANARY_DIR=folder, for the runner user: its functions as the
        launcher has them (check-net itself first needs a loopback service it reaches, which some machines refuse).
        Also LauncherAsRoot's, with the real chown and id (its bin has no fakes of them)."""
        with open(LAUNCH) as f:
            text = f.read()
        fns = [re.search(rf'^{n}\(\) \{{(?:[^\n]*\}}\n|\n.*?^\}}\n)', text, re.M | re.S).group(0)
               for n in ('shown', 'warn', 'die', 'owned_safe', 'closed_folder', 'links_owned', 'real_path',
                         'make_canaries')]
        plain = re.search(r'^PLAIN_PATH=.*\n', text, re.M).group(0)
        script = 'set -euo pipefail\numask 077\nROOT=\n' + plain + 'CANARY_DIR=$1\n' + ''.join(fns) + \
            'make_canaries "$2"\n'
        return subprocess.run(['bash', '-c', script, 'canaries', folder, user], capture_output=True, text=True,
                              env={'PATH': f'{self.path("bin")}:/usr/sbin:/usr/bin:/sbin:/bin'}, timeout=60)

    def test_check_nets_canaries_are_new_files_in_a_closed_folder(self):
        """Issue #243 fix round 2 (security-a 4, security-b m3): root writes the canaries, so CANARY_DIR is a plain
        absolute path, its own real path (no link on the way), under folders no other user may swap a link into, and
        only its owner may write it. Canaries a cut-off check-net left (or a link planted there) are removed, never
        written through, and each is a new file with its mode: 0644, and 0640 with the runner user's group."""
        self.conf(CANARY_DIR='etc')
        self.refused('CANARY_DIR is a plain absolute path', 'active')
        self.conf()
        etc, target = self.path('etc'), self.write('target', 'keep\n', 0o600)
        os.mkdir(etc, 0o755)
        c, g = os.path.join(etc, 'fork-fleet-canary'), os.path.join(etc, 'fork-fleet-canary-group')
        with open(c, 'w') as f:
            f.write('old\n')
        os.chmod(c, 0o600)
        os.symlink(target, g)
        got = self.make_canaries(etc)
        self.assertEqual(got.returncode, 0, got.stderr)
        for f, mode in ((c, 0o644), (g, 0o640)):
            st = os.lstat(f)
            self.assertTrue(stat.S_ISREG(st.st_mode), f)
            self.assertEqual(stat.S_IMODE(st.st_mode), mode, f)
            with open(f) as fh:
                self.assertEqual(fh.read(), 'fork-fleet canary: no job may see this file\n')
        self.assertEqual(self.rec_text('chown'), f'-h -- :{pwd.getpwnam("nobody").pw_gid} {g}\n')
        with open(target) as f:
            self.assertEqual((stat.S_IMODE(os.stat(target).st_mode), f.read()), (0o600, 'keep\n'))
        # Refused, and nothing written: a CANARY_DIR others may write, one under a folder others may write (they
        # could swap it for a folder of theirs), and a link to a good folder.
        os.chmod(etc, 0o775)
        self.assertIn('must be writable by its owner only', self.make_canaries(etc).stderr)
        os.chmod(etc, 0o755)
        opened = self.path('open')
        os.makedirs(os.path.join(opened, 'etc'))
        os.chmod(opened, 0o777)
        self.assertIn('which others may write', self.make_canaries(os.path.join(opened, 'etc')).stderr)
        self.assertEqual(os.listdir(os.path.join(opened, 'etc')), [])
        os.symlink(etc, self.path('via'))
        self.assertIn('with no link on the way', self.make_canaries(self.path('via')).stderr)
        for f in (c, g):
            os.remove(f)
        self.make_canaries(self.path('via'))
        self.assertEqual(os.listdir(etc), [])

    def test_the_walls_hold_in_a_real_systemd_unit(self):
        """The walls' probe in a real unit of this user's systemd, with the walls check-net gives it: AF_VSOCK,
        io_uring, kernel keyrings, 32-bit system calls and user namespaces are closed. Without them (the red check) the probe fails on
        this host."""
        port = self.server()
        self.write('rec/probe-exit', '0', 0o644)
        self.assertEqual(self.check_net(f'127.0.0.1:{port}').returncode, 0)
        real_walls(self, self.waited('fork-fleet-check-walls'), ['systemd-run', '--user'])

    def test_usage(self):
        for args in ((), ('start',), ('active', 'x'), ('nope',), ('ready',)):
            with self.subTest(args):
                self.assertIn('usage', self.launch(*args).stderr)
        self.assertIn('ready NEWEST', self.launch().stderr)
        self.assertIn('check-net URL HOST:PORT...', self.launch().stderr)


def real_walls(test, args, systemd_run, *more, full=False):
    """Runs check-net's walls' probe (args: its recorded systemd-run argv) in a real unit of `systemd_run`. Here (a
    user's systemd, no mount namespace) only with the walls and NoNewPrivileges of the recorded sandbox: every system
    call line says ok. full (root, CI): with all of the recorded sandbox but its network (a namespace that is not this
    test's): every line says ok (devices, mounts, later mounts, sockets too), the tools a job uses work inside, and a
    mount the host makes after the unit started does not reach it (the red check: without MountFlags=private it does).
    With full, the canaries are the launcher's own (make_canaries for the unit's user), and canaries_read proves on
    the host that this user reads both, the second through its group alone, before the probe finds neither inside.
    Then without the walls: where this host has io_uring, keyrings or user namespaces, the probe fails."""
    if subprocess.run([*systemd_run, '--wait', '--quiet', '--collect', '--', '/bin/true'], capture_output=True,
                      timeout=60).returncode != 0:
        test.skipTest(f'no systemd to run a unit with: {" ".join(systemd_run)}')
    dash = args.index('--')
    props = [args[i + 1] for i in range(dash) if args[i] == '-p']
    walls = [p for p in props if p.split('=')[0] in
             ('RestrictAddressFamilies', 'SystemCallFilter', 'RestrictNamespaces', 'SystemCallArchitectures',
              'NoNewPrivileges')]
    test.assertEqual(len(walls), 5, walls)
    if full:
        walls = [p for p in props if p.split('=')[0] not in ('NetworkNamespacePath', 'IPAddressDeny', 'IPAddressAllow')]
    unit = [*systemd_run, '--wait', '--pipe', '--quiet', '--collect', *more, *(a for w in walls for a in ('-p', w))]
    probe = args[dash + 1:]
    if full:   # issue #243: check-net's canaries, outside the list, on disk while the probe looks for them
        canaries, user = probe[-1].split(), more[more.index('--uid') + 1]
        for c in canaries:
            test.addCleanup(lambda c=c: os.path.lexists(c) and os.remove(c))
        made = Launcher.make_canaries(test, os.path.dirname(canaries[0]), user)
        test.assertEqual(made.returncode, 0, made.stderr)
        canaries_read(test, canaries, user)
    got = subprocess.run([*unit, '--', *probe], capture_output=True, text=True, timeout=120)
    test.assertRegex(got.stdout, r'ok    AF_VSOCK is refused')
    test.assertIn('ok    io_uring is refused (ENOSYS)', got.stdout)
    test.assertIn('ok    kernel keyrings are refused (EPERM)', got.stdout)
    test.assertIn('ok    user namespaces are refused', got.stdout)
    if os.uname().machine == 'x86_64':
        test.assertRegex(got.stdout, r'ok    i386 system calls (end the process \(SIGSYS\)|do not work on this kernel)')
        test.assertRegex(got.stdout, r'ok    x32 system calls (end the process \(SIGSYS\)|do not work on this kernel)')
    test.assertNotRegex(got.stdout, r'FAIL  (AF_VSOCK|io_uring|kernel keyrings|i386|x32|user namespaces)')
    if full:
        test.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        test.assertNotIn('FAIL', got.stdout)
        for want in ('ok    devices: only the pseudo ones', 'ok    mounts: only the allowed ones',
                     "ok    later mounts: no mount inside receives the host's", 'ok    /mnt and /media: nothing inside',
                     'ok    sockets: none in /tmp, /var/tmp, /run, /dev/shm',
                     'ok    mount sources: each the host path job_fs checked',
                     'ok    /etc: only the listed entries', 'ok    canaries: 2 not there inside',
                     "ok    passwd, group, hosts: only root, nobody, the job's own user and loopback"):
            test.assertIn(want, got.stdout)
        tools = [t for t in (['git', '--version'], ['node', '--version'], ['java', '-version'], ['docker', '--version'])
                 if shutil.which(t[0]) and os.path.realpath(shutil.which(t[0])).startswith(('/usr/', '/etc/'))]
        for t in tools + [['head', '-c', '16', '/dev/urandom']]:
            ran = subprocess.run([*unit, '--', shutil.which(t[0]), *t[1:]], capture_output=True, timeout=120)
            test.assertEqual(ran.returncode, 0, (t, ran.stdout, ran.stderr))
        hidden_from_job(test, unit, walls)
    bare = subprocess.run([*systemd_run, '--wait', '--pipe', '--quiet', '--collect', *more, '-p', 'NoNewPrivileges=yes',
                           '--', *probe], capture_output=True, text=True, timeout=120)
    outside = subprocess.run(probe, capture_output=True, text=True, timeout=60).stdout
    if 'io_uring gives a ring' in outside:
        test.assertEqual(bare.returncode, 1, bare.stdout + bare.stderr)
        test.assertIn('FAIL  io_uring gives a ring inside', bare.stdout)
    if 'FAIL  kernel keyrings' in outside:
        test.assertIn('FAIL  kernel keyrings are not refused', bare.stdout)
    if 'FAIL  user namespaces open inside' in outside:   # this host allows them: without the wall, so does the unit
        test.assertIn('FAIL  user namespaces open inside', bare.stdout)


LATE = """import json, os, sys
print('started', flush=True)
sys.stdin.readline()
print(json.dumps({p: os.path.lexists(p) for p in sys.argv[1:]}), flush=True)
"""


def without(cmd, prop):
    """cmd without its `-p prop` pair."""
    out = []
    for a in cmd:
        if a == prop and out and out[-1] == '-p':
            out.pop()
        else:
            out.append(a)
    return out


def canaries_read(test, canaries, user):
    """Issue #370 item 4 (#360 lens security-a 5): check-net's two canaries, as make_canaries left them, read for real
    on the host, outside the walls, as the runner user: it reads the first (others may), and the second only through
    its group (the same user without that group cannot). So the probe's "2 not there inside" shows the walls hide
    files this job could read, one of them through its group alone, not that a mode kept them out."""
    pw = pwd.getpwnam(user)
    other = 65534   # nogroup: a group the runner user (useradd --user-group) is not in
    test.assertNotEqual(pw.pw_gid, other)

    def reads(path, gid):
        return subprocess.run(['setpriv', f'--reuid={pw.pw_uid}', f'--regid={gid}', '--clear-groups', '--', 'cat',
                               path], capture_output=True, timeout=30).returncode == 0
    plain, group = canaries
    test.assertEqual([reads(plain, pw.pw_gid), reads(group, pw.pw_gid), reads(plain, other), reads(group, other)],
                     [True, True, True, False], 'the canaries: read by the runner user, the second through its group')


def hidden_from_job(test, unit, props):
    """What a job must never see, whenever the host makes it (as root, in a real unit with the recorded sandbox):
    a drive mounted outside /mnt and /media (a Windows drive at /c, a share at /data) before the job starts and one
    mounted after it started; a socket in the host's /run (where WSL's interop sockets live, /run/WSL); and a mount the
    host makes under an ALLOWED path after the job started (a share mounted while a job runs). The red check: without
    MountFlags=private the last one does reach the job (the rest stay hidden: they are not in its root at all)."""
    import json
    allow = [p for p in props if p.startswith('BindReadOnlyPaths=') and ':norbind' in p][0]
    late = [x.split(':')[0] for x in allow.split('=', 1)[1].split() if x.split(':')[0].startswith('/var/lib/')][0]
    sub = os.path.join(late, 'share')
    os.makedirs(sub, exist_ok=True)
    drives = [tempfile.mkdtemp(prefix=f'fork-fleet-drive-{x}-', dir='/') for x in ('before', 'after')]
    run = tempfile.mkdtemp(prefix='fork-fleet-interop-', dir='/run')
    for d in (*drives, run):
        test.addCleanup(os.rmdir, d)
    mounted = []

    def mount(d):
        subprocess.run(['mount', '-t', 'tmpfs', '-o', 'size=1m', 'fork-fleet-test', d], check=True)
        mounted.append(d)
        with open(os.path.join(d, 'marker'), 'w') as f:
            f.write('x')

    def umount_all():
        while mounted:
            subprocess.run(['umount', mounted.pop()], check=True)
    test.addCleanup(umount_all)
    mount(drives[0])
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(os.path.join(run, 'interop'))
    test.addCleanup(os.remove, os.path.join(run, 'interop'))
    test.addCleanup(sock.close)
    paths = [os.path.join(drives[0], 'marker'), drives[0], os.path.join(drives[1], 'marker'), drives[1],
             os.path.join(run, 'interop'), run, os.path.join(sub, 'marker')]

    def seen(cmd):
        with subprocess.Popen([*cmd, '--', '/usr/bin/python3', '-I', '-c', LATE, *paths], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as job:
            test.assertEqual(job.stdout.readline().strip(), 'started')
            mount(drives[1])
            mount(sub)
            try:
                answer, _ = job.communicate('go\n', timeout=60)
            finally:
                for d in (sub, drives[1]):
                    mounted.remove(d)
                    subprocess.run(['umount', d], check=True)
        return {p for p, there in json.loads(answer).items() if there}

    test.assertEqual(seen(unit), set())
    test.assertEqual(seen(without(unit, 'MountFlags=private')), {os.path.join(sub, 'marker')})


# LauncherAsRoot's systemd-run for check-net: the unit's namespace and user, the rest of its sandbox left out.
NETNS_SYSTEMD_RUN = """#!/usr/bin/env bash
ns='' user=''
while (($#)); do
  case $1 in
    --uid) user=$2 && shift ;;
    -p) [[ $2 != NetworkNamespacePath=* ]] || ns=${2#NetworkNamespacePath=}; shift ;;
    --) shift && break ;;
  esac
  shift
done
[[ -n $ns && -n $user ]] || { echo "fake systemd-run: no namespace or no user" >&2; exit 99; }
# The walls' probe needs the unit's filters, which this fake cannot give: test_the_walls_hold_in_a_real_systemd_unit.
[[ $1 != /usr/bin/python3 ]] || exit 0
exec nsenter --net="$ns" -- setpriv --reuid="$(id -u -- "$user")" --regid="$(id -g -- "$user")" --clear-groups -- "$@"
"""


class WallsProof(unittest.TestCase):
    """fork-fleet-walls-proof.sh proves the walls on a new kind of host, as root, with throwaway users. Here: it
    parses, refuses without root and changes nothing, and has the parts fix round 1 asked for (LauncherAsRoot runs it
    as root, where it must refuse: that class's users are a pool's)."""
    PROOF = os.path.join(HERE, 'fork-fleet-walls-proof.sh')

    def src(self):
        with open(self.PROOF) as f:
            return f.read()

    def test_it_parses_and_needs_root(self):
        self.assertEqual(subprocess.run(['bash', '-n', self.PROOF]).returncode, 0)
        if os.geteuid() != 0:
            got = subprocess.run(['bash', self.PROOF], capture_output=True, text=True, timeout=30)
            self.assertEqual((got.returncode, got.stdout), (1, ''))
            self.assertIn('run it as root', got.stderr)
        self.assertIn('"$launch" check-net https://github.com', self.src())

    def test_it_looks_for_every_part_of_a_pool_running_or_not(self):
        src = self.src()
        for part in ('/etc/fork-fleet*', '/opt/fork-fleet*', '/var/lib/fork-fleet*', '/run/fork-fleet*',
                     "list-unit-files --no-legend --plain \\\n  'fork-fleet*' 't3code-fleet*'",
                     "list-units --all --no-legend --plain 'fork-fleet*' 't3code-fleet*'",
                     "grep -E '^fork-(fleet|runner)-'", 'nft list table inet fork_fleet',
                     "ip netns list | grep -E '^fork-fleet-'", '^ffh-', "pgrep -af 'fork-fleet(\\.py|-launch\\.sh)'",
                     '/run/netns/fork-fleet-$u'):
            self.assertIn(part, src)
        self.assertLess(src.index('die "this host has a pool'), src.index('useradd --system'))

    def test_every_cleanup_step_runs_and_a_failed_one_is_named(self):
        src = self.src()
        cleanup = src[src.index('cleanup() {'):src.index('trap cleanup EXIT')]
        self.assertIn('set +e', cleanup)
        for undo in ('kill "$listener"', 'systemctl stop', 'ip netns del', 'ip link del', 'kill_all', 'userdel',
                     'nft delete table inet fork_fleet', 'iptables -w 60 -D DOCKER-USER', 'rm -rf', 'sysctl -qw'):
            self.assertRegex(cleanup, r'step [^\n]*' + re.escape(undo), undo)
        self.assertIn('cleanup steps that failed', cleanup)
        # step() runs the next step whatever this one gave, and names the failed one
        got = subprocess.run(['bash', '-c', src[src.index('step() {'):src.index('kill_all()')] +
                              'set -e; failed=(); step false one; step true; step false two; echo "${failed[*]}"'],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((got.returncode, got.stdout), (0, 'false one false two\n'))

    def test_cleanup_deletes_the_launchers_namespace_and_only_the_docker_rules_that_are_there(self):
        """Fix round 2 (#198 nits): cleanup deletes the namespace the launcher made for that user (its name and path),
        and a DOCKER-USER rule the launcher never added (a run that stopped early) is not a failed step (no exit 1)."""
        src = self.src()
        with open(os.path.join(HERE, 'fork-fleet-launch.sh')) as f:
            launch = f.read()
        self.assertIn('ns=fork-fleet-$user ', launch)
        self.assertIn('NetworkNamespacePath=/run/netns/fork-fleet-$user', launch)
        tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, tmp)
        bin_, rec = os.path.join(tmp, 'bin'), os.path.join(tmp, 'rec')
        os.makedirs(bin_)
        os.makedirs(os.path.join(tmp, 'netns'))
        open(os.path.join(tmp, 'netns', 'fork-fleet-u1'), 'w').close()
        # Fakes: each records its arguments; iptables -C finds only the rules listed in $T/present.
        for name in ('ip', 'iptables', 'systemctl', 'nft', 'pkill', 'userdel', 'sysctl', 'kill'):
            body = f'echo "{name} $*" >>"$T/rec"\n'
            if name == 'iptables':
                body += ('if [[ " $* " == *" -C "* ]]; then [[ ! -e $T/c-exit ]] || exit "$(<"$T/c-exit")"; '
                         'grep -qxF -- "${*: -1}" "$T/present"; exit; fi\n')
            if name in ('ip', 'nft'):
                body += '[[ " $* " != *" show "* && " $* " != *" list "* ]] || exit 1\n'
            with open(os.path.join(bin_, name), 'w') as f:
                f.write('#!/bin/bash\n' + body + 'exit 0\n')
            os.chmod(os.path.join(bin_, name), 0o755)
        with open(os.path.join(bin_, 'id'), 'w') as f:
            f.write('#!/bin/bash\necho 4242\n')
        os.chmod(os.path.join(bin_, 'id'), 0o755)
        code = src[src.index('step() {'):src.index('trap cleanup EXIT')].replace('/run/netns/', tmp + '/netns/')
        rules = ['-o ffh-+ -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT', '-i ffh-+ -j ACCEPT']
        for present in ([], ['ACCEPT']):
            with open(os.path.join(tmp, 'present'), 'w') as f:
                f.write('\n'.join(present) + '\n')
            open(rec, 'w').close()
            got = subprocess.run(['bash', '-c', code + '\nmade=(u1) docker=("$R1" "$R2") failed=() tmp="" listener="" '
                                  'forward=0\ncleanup\necho done'],
                                 env={'PATH': bin_ + ':/usr/bin:/bin', 'T': tmp, 'R1': rules[0], 'R2': rules[1]},
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual((got.returncode, got.stdout, got.stderr), (0, 'done\n', ''))
            with open(rec) as f:
                calls = f.read().splitlines()
            self.assertIn('ip netns del fork-fleet-u1', calls)
            deleted = [c for c in calls if ' -D DOCKER-USER ' in c]
            self.assertEqual(deleted, [f'iptables -w 60 -D DOCKER-USER {r}' for r in rules] if present else [])
        # Fix round 3 (#198 re-check nit): a check that gives no answer (exit 4, the xtables lock) is neither "there"
        # nor "absent": a failed step, named, exit 1, and the rule is not deleted blind.
        with open(os.path.join(tmp, 'c-exit'), 'w') as f:
            f.write('4\n')
        open(rec, 'w').close()
        got = subprocess.run(['bash', '-c', code + '\nmade=() docker=("$R1") failed=() tmp="" listener="" forward=0\n'
                              'cleanup\necho done'],
                             env={'PATH': bin_ + ':/usr/bin:/bin', 'T': tmp, 'R1': rules[0]},
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((got.returncode, got.stdout), (1, ''))
        self.assertIn(f'iptables -C DOCKER-USER {rules[0]} (exit 4: no answer; the rule may be left)', got.stderr)
        with open(rec) as f:
            self.assertNotIn(' -D DOCKER-USER ', f.read())

    def fakes(self, scripts):
        """A folder of fake commands (name: bash body), first on PATH; $T is the test's temp folder."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, tmp)
        os.makedirs(os.path.join(tmp, 'bin'))
        for name, body in scripts.items():
            with open(os.path.join(tmp, 'bin', name), 'w') as f:
                f.write('#!/bin/bash\n' + body)
            os.chmod(os.path.join(tmp, 'bin', name), 0o755)
        return tmp, {'PATH': os.path.join(tmp, 'bin') + ':/usr/bin:/bin', 'T': tmp}

    def test_it_owns_only_the_docker_rules_that_are_missing_and_stops_when_a_check_gives_no_answer(self):
        """Fix round 3 (#198 re-check nits): of Docker's two DOCKER-USER rules, the proof owns (cleanup deletes) only
        the ones missing when it starts; a rule there already is someone else's. A check that gives no answer (exit 4)
        stops the proof before it changes anything, not "missing"."""
        src = self.src()
        code = src[src.index('docker=() made=()'):src.index('step() {')]
        tmp, env = self.fakes({'iptables': 'case " $* " in *" -S "*) exit 0 ;; esac\n'
                                           '[[ ! -e $T/c-exit ]] || exit "$(<"$T/c-exit")"\n'
                                           'grep -qxF -- "${*:5}" "$T/present"\n'})
        rules = ['-o ffh-+ -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT', '-i ffh-+ -j ACCEPT']
        run = lambda: subprocess.run(['bash', '-c', 'set -euo pipefail\ndie() { echo "DIE $*" >&2; exit 1; }\n' + code +
                                      '\nprintf "%s\\n" "${docker[@]}"'], env=env, capture_output=True, text=True,
                                     timeout=30)
        for present, owned in (([], rules), ([rules[0]], [rules[1]]), (rules, [])):
            with self.subTest(present=present):
                with open(os.path.join(tmp, 'present'), 'w') as f:
                    f.write(''.join(r + '\n' for r in present))
                got = run()
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertEqual([x for x in got.stdout.splitlines() if x], owned)
        with open(os.path.join(tmp, 'c-exit'), 'w') as f:
            f.write('4\n')
        got = run()
        self.assertEqual((got.returncode, got.stdout), (1, ''))
        self.assertIn('DIE iptables -C DOCKER-USER', got.stderr)
        self.assertIn('gave no answer (exit 4)', got.stderr)
        os.remove(os.path.join(tmp, 'c-exit'))
        # Fix round 4 (#208 correctness nit 3): the first check, whether Docker's chain is there, is held to the same
        # rule: 0 there, 1 (or no iptables) no Docker, anything else no answer, which stops the proof (else the
        # launcher could add the rules and the proof would not own them).
        tmp2, env2 = self.fakes({'iptables': 'case " $* " in *" -S "*) exit "$(<"$T/s-exit")" ;; esac\n'
                                             'grep -qxF -- "${*:5}" "$T/present"\n'})
        open(os.path.join(tmp2, 'present'), 'w').close()
        for s_exit, want_rc, owned in (('0', 0, rules), ('1', 0, []), ('4', 1, []), ('2', 1, [])):
            with self.subTest(s_exit=s_exit):
                with open(os.path.join(tmp2, 's-exit'), 'w') as f:
                    f.write(s_exit + '\n')
                got = subprocess.run(['bash', '-c', 'set -euo pipefail\ndie() { echo "DIE $*" >&2; exit 1; }\n' + code +
                                      '\nprintf "%s\\n" "${docker[@]}"'], env=env2, capture_output=True, text=True,
                                     timeout=30)
                self.assertEqual(got.returncode, want_rc, got.stderr)
                self.assertEqual([x for x in got.stdout.splitlines() if x], owned)
                if want_rc:
                    self.assertIn(f'DIE iptables -S DOCKER-USER gave no answer (exit {s_exit})', got.stderr)
        os.remove(os.path.join(tmp2, 'bin', 'iptables'))   # no iptables at all: no Docker
        got = subprocess.run([shutil.which('bash'), '-c', 'set -euo pipefail\ndie() { echo "DIE $*" >&2; exit 1; }\n' + code +
                              '\nprintf "%s\\n" "${docker[@]}"'], env={**env2, 'PATH': os.path.join(tmp2, 'bin')},
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((got.returncode, got.stdout.strip()), (0, ''), got.stderr)

    def test_each_block_alone_counts_only_when_its_target_answers_from_the_host(self):
        """Fix round 3 (#198 re-check nit): a listener that died makes every connection fail, so a "refused" from the
        namespace or the unit would prove nothing: each block-alone check first connects from this host, and when
        that fails it is a FAIL (not tried), never an ok."""
        src = self.src()
        tmp, env = self.fakes({
            # python3 on this host answers $T/host; in the runner's namespace (ip netns exec) and in the unit
            # (systemd-run), $T/inside.
            'python3': 'cat -- "$T/host"\n',
            'ip': '[[ $1 == netns && $2 == exec ]] || exit 2\ncat -- "$T/inside"\n',
            'systemd-run': 'cat -- "$T/inside"\n'})
        os.makedirs(os.path.join(tmp, 'netns'))
        open(os.path.join(tmp, 'netns', 'fork-fleet-u1'), 'w').close()
        code = src[src.index('# Each of the two network blocks'):].replace('/run/netns/', tmp + '/netns/')
        for name, host, inside, want_rc, want in (
                ('both blocks hold', 'open', 'ConnectionRefusedError', 0,
                 ['ok    the nft table alone refuses', 'ok    IPAddressDeny alone refuses', 'PASSED']),
                ('the listener died', 'ConnectionRefusedError', 'ConnectionRefusedError', 1,
                 ['FAIL  the nft table alone: not tried (192.0.2.7:4321 does not answer from this host either',
                  'FAIL  IPAddressDeny alone: not tried (127.0.0.1:4321 does not answer', 'FAILED (exit 1)']),
                ('neither block holds', 'open', 'open', 1,
                 ['FAIL  the nft table alone lets', 'FAIL  IPAddressDeny does not apply here', 'FAILED (exit 1)'])):
            with self.subTest(name):
                for f, text in (('host', host), ('inside', inside)):
                    with open(os.path.join(tmp, f), 'w') as fh:
                        fh.write(text + '\n')
                got = subprocess.run(['bash', '-c', 'set -euo pipefail\nusers=(u1) own=192.0.2.7 port=4321 '
                                      'cg=cgroup2fs rc=0\n' + code], env=env, capture_output=True, text=True,
                                     timeout=30)
                self.assertEqual(got.returncode, want_rc, got.stdout + got.stderr)
                for line in want:
                    self.assertIn(line, got.stdout)
                if want_rc:
                    self.assertNotIn('ok    ', got.stdout)

    def test_its_messages_reach_the_terminal_as_printable_text(self):
        """Fix round 3 (#191 re-check S1, the proof too): die names other processes' command lines (a pool's part):
        printable ASCII only, at most 2000 bytes."""
        src = self.src()
        got = subprocess.run(['bash', '-c', src[src.index('die() {'):src.index('((EUID == 0))')] + 'die "$X"'],
                             env={'PATH': '/usr/bin:/bin', 'X': 'process 7 fork-fleet.py \x1b]52;c;eA==\x07\u202e' + 'y' * 3000},
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(got.returncode, 1)
        self.assertIn('fork-fleet-walls-proof: process 7 fork-fleet.py ?]52;c;eA==??', got.stderr)
        self.assertLessEqual(len(got.stderr), 2000 + len('fork-fleet-walls-proof: \n'))

    def test_it_prints_the_cgroup_version_and_tries_each_block_alone(self):
        src = self.src()
        self.assertIn('stat -fc %T /sys/fs/cgroup', src)
        self.assertIn('ip netns exec "fork-fleet-${users[0]}"', src)
        self.assertIn('-p IPAddressDeny=any', src)
        for key in ('JOB_PATHS=$tmp/job-paths.txt', 'HOOK=$tmp/hook.sh'):
            self.assertIn(key, src)


class LaneJob(unittest.TestCase):
    """The lane job itself (the launcher's LANE_JOB, what a lane unit runs): bash with a fake git and node, the real
    python3. It runs the plan part's call at the commit it checked out, with that part's records keys, and exits 100
    (LANE_PASS) only when that call exited 0: anything else is 1 to 99, so no other way of ending 0 reads as a pass."""
    SHA = 'cd' * 20
    PLAN = {'version': 1, 'parts': [{'name': 'kit', 'args': ['fork-kit/', '!fork-kit/x'], 'lane': True},
                                    {'name': 'root', 'args': ['--run', 'x.test.py'], 'lane': False}]}

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='lane-job-')
        self.addCleanup(remove_tree, self.d)
        self.rec, self.copy = os.path.join(self.d, 'rec'), os.path.join(self.d, 'copy')
        for d in (self.rec, self.copy, os.path.join(self.d, 'bin')):
            os.mkdir(d)
        fakes = {
            'git': '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$REC/git"\ncase $1 in\n'
                   '  init) mkdir -p -- "${@: -1}" ;;\n'
                   '  fetch) [[ ! -e $REC/fetch-fails ]] || exit 128 ;;\n'
                   '  -c) mkdir -p .github/scripts && cp -- "$REC/plan.json" .github/fork-ci-plan.json\n'
                   '      [[ -e $REC/no-runner ]] || : >.github/scripts/fork-ci-tests.cjs ;;\n'
                   '  rev-parse) cat -- "$REC/head" ;;\nesac\n',
            'node': '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$REC/node"\npwd > "$REC/node-cwd"\n'
                    'env | grep -E "^(FORK_CI_|GITHUB_|CI=)" | sort > "$REC/node-env"\nexit "$(cat "$REC/node-exit")"\n',
        }
        for name, text in fakes.items():
            p = os.path.join(self.d, 'bin', name)
            with open(p, 'w') as f:
                f.write(text.replace('$REC', self.rec))
            os.chmod(p, 0o755)
        self.put('plan.json', json.dumps(self.PLAN))
        self.put('head', self.SHA)
        self.put('node-exit', '0')
        self.job = self.put('job.sh', lane_job())

    def put(self, name, text):
        p = os.path.join(self.rec, name)
        with open(p, 'w') as f:
            f.write(text)
        return p

    def rec_text(self, name):
        try:
            with open(os.path.join(self.rec, name)) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def run_job(self, part='kit', path=None):
        env = {'PATH': path or f'{self.d}/bin:/usr/bin:/bin', 'HOME': self.copy, 'FORK_LANE_SHA': self.SHA,
               'FORK_LANE_PART': part, 'FORK_LANE_SHARD': '2/3', 'FORK_LANE_ATTEMPT': '6',
               'FORK_LANE_REPO': 'https://github.com/owner/repo'}
        return subprocess.run([shutil.which('bash'), self.job], cwd=self.copy, env=env, capture_output=True,
                              text=True, timeout=60).returncode
    def test_runs_the_plan_parts_call_at_the_commit_it_checked_out(self):
        self.assertEqual(self.run_job(), 100)
        self.assertEqual(self.rec_text('git').splitlines(), [
            f'init -q -- {self.copy}/src', 'remote add origin https://github.com/owner/repo',
            f'fetch -q --no-tags --depth=1 origin {self.SHA}', '-c advice.detachedHead=false checkout -q FETCH_HEAD',
            'rev-parse HEAD'])
        self.assertEqual(self.rec_text('node').splitlines(),
                         ['.github/scripts/fork-ci-tests.cjs', 'fork-kit/', '!fork-kit/x'])
        self.assertEqual(self.rec_text('node-cwd').strip(), f'{self.copy}/src')
        self.assertEqual(self.rec_text('node-env').splitlines(), [
            'CI=true', f'FORK_CI_TEST_RECORDS={self.copy}/out', 'FORK_CI_TEST_SHARD=2/3', 'GITHUB_JOB=lane-kit',
            'GITHUB_RUN_ATTEMPT=6', 'GITHUB_RUN_ID=lane', f'GITHUB_SHA={self.SHA}'])

    def test_only_the_calls_exit_0_is_a_pass(self):
        for code, want in (('1', 1), ('99', 99), ('100', 99), ('150', 99)):
            with self.subTest(code=code):
                self.put('node-exit', code)
                self.assertEqual(self.run_job(), want)

    def test_no_call_without_the_commit_and_a_lane_part_of_its_plan(self):
        """A job that never ran its call exits LANE_SETUP (101): lane-result's `error`, which the lane takes as
        lost (asked again elsewhere), never as a test that failed."""
        self.put('fetch-fails', '')
        self.assertEqual(self.run_job(), 101)                  # git's 128
        os.remove(os.path.join(self.rec, 'fetch-fails'))
        shutil.rmtree(os.path.join(self.copy, 'src'))
        self.put('head', 'ef' * 20)                             # another commit than asked for
        self.assertEqual(self.run_job(), 101)
        self.put('head', self.SHA)
        for part in ('root', 'nope'):                           # Actions' part, or none
            shutil.rmtree(os.path.join(self.copy, 'src'))
            self.assertEqual(self.run_job(part), 101, part)
        shutil.rmtree(os.path.join(self.copy, 'src'))
        self.put('no-runner', '')                               # a commit without fork-ci-tests.cjs
        self.assertEqual(self.run_job(), 101)
        self.assertIsNone(self.rec_text('node'))

    def test_no_call_without_its_tools(self):
        """No node (or git, or python3) on the runner user's PATH: 101 before anything is fetched."""
        bare = os.path.join(self.d, 'bare')
        os.mkdir(bare)
        os.symlink(os.path.join(self.d, 'bin', 'git'), os.path.join(bare, 'git'))
        os.symlink(sys.executable, os.path.join(bare, 'python3'))
        self.assertEqual(self.run_job(path=bare), 101)
        self.assertIsNone(self.rec_text('git'))
        self.assertIsNone(self.rec_text('node'))


@unittest.skipUnless(sys.platform.startswith('linux') and os.geteuid() == 0 and
                     os.environ.get('FORK_FLEET_ROOT_TESTS') == '1',
                     'as root with FORK_FLEET_ROOT_TESTS=1 only: it creates and deletes users (CI: the workflow lint '
                     'job; elsewhere: a throwaway container)')
class LauncherAsRoot(unittest.TestCase):
    """fork-fleet-launch.sh as root with two real runner users and the real chown, pgrep, setpriv and find (systemd-run
    and systemctl stay fakes: no unit really starts; ip, nft and iptables are the fakes too, but for the network test,
    which makes real namespaces; stat answers WORK_ROOT's file system type as Launcher's does). Item 1 of round 2: a
    slot's user cannot read or change another slot's copy, HOME or start config, and nothing a job leaves (files in
    HOME, a running process) reaches the next job of that user. Round 3: root deletes nothing in /dev/shm (the swap
    race), and check-net proves a runner's network for real."""

    USERS = ('fork-fleet-t1', 'fork-fleet-t2')
    NAME = Launcher.NAME
    INPUT = Launcher.INPUT

    @classmethod
    def setUpClass(cls):
        for user in cls.USERS:
            try:
                pwd.getpwnam(user)
                raise AssertionError(f'user {user} exists already: this test only runs where it may make its own')
            except KeyError:
                pass
        for user in cls.USERS:
            subprocess.run(['useradd', '--no-create-home', '--user-group', '--shell', '/usr/sbin/nologin', user],
                           check=True)
            cls.addClassCleanup(subprocess.run, ['userdel', user], check=False)
            cls.addClassCleanup(subprocess.run, ['pkill', '-KILL', '-u', user], check=False)   # runs before userdel

    def setUp(self):
        self.d = launcher_tmp()
        self.addCleanup(remove_tree, self.d)
        os.chmod(self.d, 0o711)   # the runner users pass through to their copies, as through /var/lib
        self.rec = self.path('rec')
        for d in ('rec', 'bin', 'template/bin', 'linger'):
            os.makedirs(self.path(d))
        os.chmod(self.rec, 0o700)
        for name in ('systemd-run', 'systemctl', 'ip', 'nft', 'iptables', 'curl', 'stat'):
            Launcher.write(self, f'bin/{name}', Launcher.FAKES[name].replace('$REC', self.rec), 0o755)
        for x in 'ab':
            Launcher.write(self, f'rec/own-{x}', f'{Launcher.OWN}\n', 0o644)
        self.template = self.path('template')
        Launcher.write(self, 'template/run.sh', '#!/bin/sh\n', 0o755)
        Launcher.write(self, 'template/.fork-fleet-version', f'{NEWEST_RUNNER}\n', 0o644)
        for d in ('template', 'template/bin'):
            os.chmod(self.path(d), 0o755)
        self.hook = Launcher.write(self, 'hook.sh', '#!/bin/sh\n', 0o755)
        Launcher.write(self, 'meminfo', 'MemTotal:       16384000 kB\nMemAvailable:    8388608 kB\n', 0o644)
        Launcher.write(self, 'resolv.conf', 'nameserver 1.1.1.1\n', 0o644)
        Launcher.write(self, 'ip_forward', '1\n', 0o644)
        with open(os.path.join(os.path.dirname(LAUNCH), 'fork-fleet-job-paths.txt')) as f:
            self.job_paths = Launcher.write(self, 'job-paths.txt', f.read(), 0o644)   # root's, as installed
        self.conf()

    path = Launcher.path

    def conf(self, **over):
        settings = dict(RUNNER_USERS=','.join(self.USERS), TEMPLATE=self.template, WORK_ROOT=self.path('var/runners'),
                        RUN_DIR=self.path('run'), HOOK=self.hook, LINGER_DIR=self.path('linger'),
                        MEMINFO=self.path('meminfo'), RESOLV_CONF=self.path('resolv.conf'),
                        IP_FORWARD=self.path('ip_forward'), SYSTEMD_RUN=self.path('bin/systemd-run'),
                        SYSTEMCTL=self.path('bin/systemctl'), OWN_ADDRESS_URLS=Launcher.OWN_URLS,
                        JOB_PATHS=self.job_paths)
        settings.update(over)
        Launcher.write(self, 'launch.conf', ''.join(f'{k}={v}\n' for k, v in settings.items() if v), 0o600)

    def launch(self, *args, stdin='', path=None, launcher=LAUNCH):
        return subprocess.run(['bash', launcher, *args], input=stdin, capture_output=True, text=True, timeout=300,
                              env={'PATH': f'{path or self.path("bin")}:/usr/sbin:/usr/bin:/sbin:/bin',
                                   'FORK_FLEET_LAUNCH_CONF': self.path('launch.conf')})

    def start(self, name):
        got = self.launch('start', name, stdin=self.INPUT)
        self.assertEqual(got.returncode, 0, got.stderr)
        with open(os.path.join(self.rec, 'systemd-run')) as f:
            args = f.read().splitlines()
        return args[args.index('--uid') + 1], self.path(f'var/runners/{name}')

    def as_user(self, user, *cmd, **kw):
        pw = pwd.getpwnam(user)
        return subprocess.run(['setpriv', f'--reuid={pw.pw_uid}', f'--regid={pw.pw_gid}', '--clear-groups', '--',
                               *cmd], capture_output=True, text=True, timeout=30, **kw)

    def test_one_slots_user_cannot_read_or_change_the_others(self):
        (u1, a), (u2, b) = self.start('fleet-vm-t3code-11'), self.start('fleet-vm-t3code-12')
        self.assertEqual((u1, u2), self.USERS)
        for user, copy_ in ((u1, a), (u2, b)):   # each writes its own copy, HOME and TMPDIR
            for rel in ('.runner', 'home/.vite-plus-cache', 'tmp/x'):
                self.assertEqual(self.as_user(user, 'sh', '-c', f'echo secret > {copy_}/{rel}').returncode, 0)
        for rel in ('.runner', 'home/.vite-plus-cache', 'tmp/x'):
            with self.subTest(rel):
                self.assertNotEqual(self.as_user(u2, 'cat', f'{a}/{rel}').returncode, 0)
                self.assertNotEqual(self.as_user(u2, 'sh', '-c', f'echo evil >> {a}/{rel}').returncode, 0)
        for target in (a, f'{a}/home', self.path('run'), self.path('var/runners')):
            with self.subTest(target):
                self.assertNotEqual(self.as_user(u2, 'ls', target).returncode, 0)
        for target in (f'{a}/run.sh', f'{b}/run.sh', f'{self.template}/run.sh', self.hook):
            with self.subTest(target):   # the runner itself and the hook: root's, read-only to both
                self.assertNotEqual(self.as_user(u2, 'sh', '-c', f'echo evil >> {target}').returncode, 0)
        self.assertNotEqual(self.as_user(u2, 'mkdir', f'{a}/../x').returncode, 0)
        with open(f'{a}/home/.vite-plus-cache') as f:
            self.assertEqual(f.read(), 'secret\n')

    def test_nothing_a_job_leaves_reaches_the_next_job_of_its_user(self):
        user, a = self.start(self.NAME)
        self.assertEqual(user, self.USERS[0])
        other_user, b = self.start('fleet-vm-t3code-12')   # the other slot: running, must keep its files
        plant = (f'mkdir -p {a}/home/.vite-plus && echo x > {a}/home/.vite-plus/planted && '
                 f'ln -s /etc/passwd {a}/home/link && echo x > {a}/tmp/planted')
        self.assertEqual(self.as_user(user, 'sh', '-c', plant).returncode, 0)
        # Issue #929 item 1: and a tree 1500 folders deep, a path past PATH_MAX, made by the job's own user.
        got = self.as_user(user, '/usr/bin/python3', '-I', '-c', DEEP_TREE, f'{a}/home')
        self.assertEqual(got.returncode, 0, got.stderr)
        pw = pwd.getpwnam(user)
        left = subprocess.Popen(['setpriv', f'--reuid={pw.pw_uid}', f'--regid={pw.pw_gid}', '--clear-groups', '--',
                                 'sh', '-c', 'sleep 300 & exec sleep 300'], start_new_session=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(left.kill)
        reaper = __import__('threading').Thread(target=left.wait, daemon=True)   # as init would: no zombie left
        reaper.start()
        # The first job's unit ends (the other slot's goes on); the next job gets the free user.
        with open(os.path.join(self.rec, 'units'), 'w') as f:
            f.write('fork-fleet-fleet-vm-t3code-12.service loaded active running x\n')
        again, c = self.start('fleet-vm-t3code-13')
        self.assertEqual(again, user)
        reaper.join(10)
        self.assertEqual(left.returncode, -signal.SIGKILL)
        self.assertEqual(subprocess.run(['pgrep', '-u', str(pw.pw_uid)]).returncode, 1)   # the background one too
        self.assertFalse(os.path.exists(a))   # with its HOME and TMPDIR
        self.assertEqual(os.listdir(f'{c}/home') + os.listdir(f'{c}/tmp'), [])
        self.assertTrue(os.path.isdir(b))
        self.assertEqual(os.stat('/etc/passwd').st_size > 0, True)   # the link went, not what it pointed at
        # /tmp, /var/tmp, /dev/shm and /run: the unit's own memory file systems (systemd's, not tested here), gone
        # with it; the launcher never deletes in a shared one (test_root_deletes_nothing_in_dev_shm).

    def as_user_bg(self, user, *cmd):
        pw = pwd.getpwnam(user)
        proc = subprocess.Popen(['setpriv', f'--reuid={pw.pw_uid}', f'--regid={pw.pw_gid}', '--clear-groups', '--',
                                 *cmd], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        self.addCleanup(stop)
        return stop

    def test_root_deletes_nothing_in_dev_shm(self):
        """The swap race (round 3, S-2), in the real /dev/shm: runner user B owns a directory there and lets user A's
        job leave a file in it; while root readies A for its next job, B swaps that directory for a symlink to one
        under /etc, again and again. Root must never delete through it: the launcher deletes nothing in /dev/shm (each
        unit has a /dev/shm of its own, gone with it), so the file under /etc stays, every round."""
        a, b = self.USERS
        pb = pwd.getpwnam(b)
        victim_dir = tempfile.mkdtemp(prefix='fork-fleet-victim-', dir='/etc')
        self.addCleanup(remove_tree, victim_dir)
        os.chmod(victim_dir, 0o755)
        victim = os.path.join(victim_dir, 'planted')
        bdir = tempfile.mkdtemp(prefix='fork-fleet-race-', dir='/dev/shm')
        self.addCleanup(remove_tree, bdir)
        os.chown(bdir, pb.pw_uid, pb.pw_gid)
        os.chmod(bdir, 0o755)
        sub = os.path.join(bdir, 'sub')
        # B's swap: sub a directory (with A's file), then a symlink to the directory under /etc, and back, forever
        # (one process per step: each state lasts about a millisecond, long enough for a find and an rm to see it).
        racer = f'cd {bdir} && while :; do mv -T sub real; mv -T link sub; mv -T sub link; mv -T real sub; done'
        failed = []
        for round_ in range(40):
            with open(victim, 'w') as f:
                f.write('root\'s\n')
            self.assertEqual(self.as_user(b, 'sh', '-c', f'cd {bdir} && rm -rf sub real link && mkdir -m 777 sub && '
                                                          f'ln -s {victim_dir} link').returncode, 0)
            self.assertEqual(self.as_user(a, 'sh', '-c', f'echo x > {sub}/planted').returncode, 0)   # A's job
            stop = self.as_user_bg(b, 'sh', '-c', racer)
            with open(os.path.join(self.rec, 'units'), 'w') as f:
                f.write('')   # A's last unit ended: its user is free
            got = self.launch('start', f'fleet-vm-t3code-{100 + round_}', stdin=self.INPUT)
            stop()
            self.assertTrue(os.path.exists(victim), f'round {round_}: root deleted {victim} through /dev/shm')
            if got.returncode:
                failed.append(f'round {round_}: {got.stderr.strip()}')
        self.assertEqual(failed, [])

    def test_check_nets_probe_names_drives_and_sockets(self):
        """Fix round 2 (#191 correctness re-check minor 1): the probe's evidence for WSL's drives (/mnt/c) and WSLg's
        sockets, in a mount namespace of its own (empty memory file systems on the places it looks): an entry in /mnt
        and a socket in /run fail by name; without them both lines say ok."""
        script = ('for d in /tmp /var/tmp /run /dev/shm /mnt /media; do mount -t tmpfs fork-fleet-test "$d" || exit 9; '
                  'done; [ "$1" = clean ] || { : > /mnt/drive; /usr/bin/python3 -c "import socket; '
                  'socket.socket(socket.AF_UNIX).bind(\'/run/s\')"; }; exec /usr/bin/python3 -I -c "$0" job / ""')

        def probe(mode):
            got = subprocess.run(['unshare', '-m', '--propagation', 'private', 'sh', '-c', script, walls_probe(), mode],
                                 capture_output=True, text=True, timeout=120)
            self.assertNotEqual(got.returncode, 9, got.stderr)
            return got.stdout
        out = probe('dirty')
        self.assertIn('FAIL  /mnt and /media: hold /mnt/drive inside\n', out)
        self.assertIn('FAIL  sockets: /run/s inside\n', out)
        out = probe('clean')
        self.assertIn('ok    /mnt and /media: nothing inside\n', out)
        self.assertIn('ok    sockets: none in /tmp, /var/tmp, /run, /dev/shm\n', out)

    def test_check_net_proves_a_runners_network(self):
        """check-net with real namespaces and the real nft table (CI installs nftables): from inside a runner's
        namespace, as its user, the host's loopback service, the host's own LAN, Tailscale-like and public-looking
        addresses, a LAN host and a Tailscale-like resolver are closed, and a public web server answers. systemd-run is
        a fake that enters the namespace and becomes the runner user: the unit's IPAddressDeny (the same ranges, the
        kernel's second refusal) is not part of this test."""
        for tool in ('nft', 'ip', 'nsenter', 'curl', 'timeout'):
            self.assertIsNotNone(shutil.which(tool), f'no {tool} here')
        forward = '/proc/sys/net/ipv4/ip_forward'
        with open(forward) as f:
            if f.read().strip() != '1':
                with open(forward, 'w') as w:   # a throwaway machine (CI) or container only
                    w.write('1\n')

        def ip(*args):
            subprocess.run(['ip', *args], check=True, capture_output=True, text=True)

        def later(*cmd):
            self.addCleanup(subprocess.run, list(cmd), capture_output=True, check=False)
        later('nft', 'delete', 'table', 'inet', 'fork_fleet')
        for user in self.USERS:
            later('ip', 'netns', 'del', f'fork-fleet-{user}')
        # A LAN (192.168.77.0/24) with a host .2 that also has a Tailscale-like resolver 100.100.100.100, a "public"
        # network 203.0.113.0/24 with a web server .2, and this host's own public-looking and Tailscale-like addresses.
        for ns, link, mine, theirs in (('fft-lan', 'fft-lan0', '192.168.77.1', '192.168.77.2'),
                                       ('fft-wan', 'fft-wan0', '203.0.113.1', '203.0.113.2')):
            later('ip', 'netns', 'del', ns)
            ip('netns', 'add', ns)
            ip('link', 'add', link, 'type', 'veth', 'peer', 'name', 'eth0', 'netns', ns)
            ip('addr', 'add', f'{mine}/24', 'dev', link)
            ip('link', 'set', link, 'up')
            ip('-n', ns, 'addr', 'add', f'{theirs}/24', 'dev', 'eth0')
            ip('-n', ns, 'link', 'set', 'eth0', 'up')
            ip('-n', ns, 'link', 'set', 'lo', 'up')
        ip('-n', 'fft-lan', 'addr', 'add', '100.100.100.100/32', 'dev', 'lo')
        ip('-n', 'fft-wan', 'addr', 'add', '203.0.113.3/24', 'dev', 'eth0')   # this host's own public address (D1)
        ip('route', 'add', '100.100.100.100/32', 'via', '192.168.77.2')
        later('ip', 'link', 'del', 'fft-dummy')
        ip('link', 'add', 'fft-dummy', 'type', 'dummy')
        for addr in ('198.51.100.7/32', '100.64.7.1/32'):
            ip('addr', 'add', addr, 'dev', 'fft-dummy')
        ip('link', 'set', 'fft-dummy', 'up')
        import socket
        for addr in (('127.0.0.1', 8384), ('0.0.0.0', 3773)):   # a GUI-like one on loopback, a T3-like one on every address
            srv = socket.create_server(addr)
            self.addCleanup(srv.close)
        web = tempfile.mkdtemp()
        self.addCleanup(remove_tree, web)
        for cmd in (['nsenter', '--net=/run/netns/fft-lan', 'python3', '-I', '-c',
                     'import socket, time\nss = [socket.create_server(("0.0.0.0", p)) for p in (22, 53)]\n'
                     'time.sleep(600)'],
                    ['nsenter', '--net=/run/netns/fft-wan', 'python3', '-I', '-m', 'http.server', '80', '--bind',
                     '203.0.113.2', '--directory', web],
                    # a port forwarded back into the home, on its own public address: the walls must refuse it
                    ['nsenter', '--net=/run/netns/fft-wan', 'python3', '-I', '-c',
                     'import socket, time\ns = socket.create_server(("203.0.113.3", 443))\ntime.sleep(600)']):
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
        import time
        for host, port in (('192.168.77.2', 22), ('100.100.100.100', 53), ('203.0.113.2', 80), ('203.0.113.3', 443)):
            for _ in range(100):
                try:
                    socket.create_connection((host, port), 1).close()
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                self.fail(f'{host}:{port} never listened')
        os.makedirs(self.path('netbin'))
        Launcher.write(self, 'netbin/systemd-run', NETNS_SYSTEMD_RUN, 0o755)
        Launcher.write(self, 'netbin/curl', Launcher.FAKES['curl'].replace('$REC', self.rec), 0o755)
        for x in 'ab':
            Launcher.write(self, f'rec/own-{x}', '203.0.113.3\n', 0o644)
        self.conf(SYSTEMD_RUN=self.path('netbin/systemd-run'), IP_FORWARD=forward)
        targets = ('127.0.0.1:8384', '192.168.77.1:3773', '198.51.100.7:3773', '100.64.7.1:3773', '192.168.77.2:22',
                   '100.100.100.100:53')
        got = self.launch('check-net', 'http://203.0.113.2/', *targets, path=self.path('netbin'))
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        for target in targets:
            self.assertIn(f'ok    {target} is closed', got.stdout)
        self.assertIn('ok    http://203.0.113.2/ answers (HTTP 200)', got.stdout)
        self.assertIn("ok    this host's own public address 203.0.113.3 is refused by the table alone (No route to host)",
                      got.stdout)
        self.assertIn("ok    this host's own public address 203.0.113.3 is refused (No route to host)", got.stdout)
        self.assertIn(f'check-net: as {self.USERS[0]}, in its namespace fork-fleet-{self.USERS[0]}', got.stdout)

    def test_refresh_net_takes_only_roots_lookup_stamp(self):
        """Issue #297 item 4: refresh-net takes RUN_DIR/own-lookup as an answer only when root's, in a RUN_DIR of
        root's (only root may delay a lookup): a fresh stamp a runner user owns, or one in a RUN_DIR root does not own,
        is none (looked up)."""
        self.conf(OWN_ADDRESS_SECONDS='120')

        def looked_up():   # with every lookup down, a pass that looks up fails
            for x in 'ab':
                os.rename(self.path(f'rec/own-{x}'), self.path(f'rec/down-{x}'))
            try:
                got = self.launch('refresh-net')
            finally:
                for x in 'ab':
                    os.rename(self.path(f'rec/down-{x}'), self.path(f'rec/own-{x}'))
            if got.returncode == 0:
                return False
            self.assertIn('no lookup', got.stderr)
            return True
        got = self.launch('refresh-net')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertFalse(looked_up())
        user = pwd.getpwnam(self.USERS[0]).pw_uid
        for path in (self.path('run/own-lookup'), self.path('run')):
            with self.subTest(path):
                os.chown(path, user, -1)
                self.assertTrue(looked_up())
                os.chown(path, 0, -1)
                self.assertFalse(looked_up())

    def test_the_walls_proof_refuses_a_host_with_a_pools_users(self):
        """As root, with this class's runner users (a pool's part, as an idle pool's after a reboot): it refuses
        before it makes anything, and names them."""
        users = {p.pw_name for p in pwd.getpwall()}
        got = subprocess.run(['bash', WallsProof.PROOF], capture_output=True, text=True, timeout=60)
        self.assertEqual((got.returncode, got.stdout), (1, ''), got.stderr)
        for user in self.USERS:
            self.assertIn(f'user {user}', got.stderr)
        self.assertEqual({p.pw_name for p in pwd.getpwall()}, users)

    def test_the_walls_hold_in_a_real_systemd_unit(self):
        """As Launcher's, in a unit of the system's systemd as a real runner user (CI: the hosted runner's), and with
        all of the sandbox but its network: only the allowed mounts, the pseudo devices, no socket of the host's, no
        later mount, git, node, java and docker work, and a drive outside /mnt and /media (before or after the job
        started), the host's /run and a share mounted later under an allowed path stay hidden (hidden_from_job)."""
        late = tempfile.mkdtemp(prefix='fork-fleet-allowed-', dir='/var/lib')   # ALLOW_PATHS: no /tmp path is
        self.addCleanup(remove_tree, late)
        os.chmod(late, 0o755)
        self.conf(ALLOW_PATHS=late)
        import http.server, threading
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), http.server.SimpleHTTPRequestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        Launcher.write(self, 'rec/probe-exit', '0', 0o644)
        got = self.launch('check-net', 'https://example.com/', f'127.0.0.1:{srv.server_address[1]}')
        self.assertEqual(got.returncode, 0, got.stderr)
        real_walls(self, Launcher.waited(self, 'fork-fleet-check-walls'), ['systemd-run'], '--uid', self.USERS[0],
                   full=True)


    def test_the_real_job_unit_writes_its_copy_and_nothing_else(self):
        """Issue #204 item 1: start's own unit, in the system's systemd (CI: the hosted runner's) as a real runner
        user, with every property start gives it but its network (a namespace: test_check_net_proves_a_runners_network):
        a trivial job writes its copy, HOME, TMPDIR and its own memory file systems; not the template's files its copy
        links, nor any other file (every other mount it sees is read-only), nor its user's kernel keyring (@u), which
        would outlive the unit: the next job of that user could read it. Issue #217: the unit has the launcher's own
        stop timeouts, so systemd's defaults decide nothing for it, and `stop` ends it. The red check: without
        ProtectSystem=strict its root is writable."""
        if subprocess.run(['systemd-run', '--wait', '--quiet', '--collect', '--', '/bin/true'], capture_output=True,
                          timeout=60).returncode != 0:
            self.skipTest('no system systemd to run a unit with')
        Launcher.write(self, 'bin/systemd-run', REAL_SYSTEMD_RUN.replace('$REC', self.rec), 0o755)
        # Issue #929 item 2: a root file outside its copy that anyone may write, or the job user's group (an ACL the
        # same), in a folder the job sees: the job sees it read-only, as every mount but its copy and its own memory
        # file systems, so it can change no regular file or folder there, whatever its mode or ACL. (A read-only mount
        # does not stop a write to a FIFO or a connect to a socket: neither keeps anything once no process has it open.)
        shared = tempfile.mkdtemp(prefix='fork-fleet-allowed-', dir='/var/lib')
        self.addCleanup(remove_tree, shared)
        os.chmod(shared, 0o755)
        open_to = {f'{shared}/anyone': (-1, 0o666), f'{shared}/group': (grp.getgrnam(self.USERS[0]).gr_gid, 0o664)}
        for f, (gid, mode) in open_to.items():
            open(f, 'w').close()
            os.chown(f, 0, gid)
            os.chmod(f, mode)
        self.conf(SYSTEMCTL=shutil.which('systemctl', path='/usr/bin:/bin'), ALLOW_PATHS=shared)
        job_writes = JOB_WRITES.replace(' /var/lib/written; do', f' /var/lib/written {" ".join(open_to)}; do')
        Launcher.write(self, 'template/run.sh', job_writes, 0o755)

        def run(name, drop=''):
            Launcher.write(self, 'rec/drop', drop, 0o644)
            self.addCleanup(subprocess.run, ['systemctl', 'stop', f'fork-fleet-{name}.service'], capture_output=True)
            got = self.launch('start', name, stdin=self.INPUT)
            self.assertEqual(got.returncode, 0, got.stderr)
            dest = os.path.realpath(self.path(f'var/runners/{name}'))
            said = subprocess.run(['cat', '--', f'{dest}/out'], capture_output=True, text=True, timeout=120).stdout
            return dest, said.splitlines()
        name = 'fleet-vm-t3code-31'
        dest, said = run(name)
        own = [dest + '/written', dest + '/home/written', dest + '/tmp/written', '/tmp/written', '/var/tmp/written',
               '/dev/shm/written']
        self.assertEqual([x for x in said if x.startswith('wrote ')], [f'wrote {p}' for p in own], said)
        self.assertEqual([x for x in said if x.startswith('refused ')],
                         [f'refused {p}' for p in (dest + '/run.sh', os.path.dirname(dest) + '/written', '/written',
                                                   '/etc/written', '/usr/written', '/var/lib/written', *open_to, '@u')],
                         said)
        for f in open_to:
            self.assertEqual(os.path.getsize(f), 0, f)
        rw = rw_mounts(said)
        self.assertIn(dest, rw)
        own_fs = {dest, '/tmp', '/var/tmp', '/run'}   # its copy and its own memory file systems; and the kernel's
        self.assertEqual({m for m in set(rw) - own_fs if not re.match(r'/(proc|sys|dev)(/|$)', m)}, set(), said)
        # Issue #297 item 4: its memory file systems are its own (TemporaryFileSystem=): each a tmpfs no mount of the
        # host's is (a bind of the host's /run or /dev/shm keeps the host's device number, which the host lists).
        with open('/proc/self/mountinfo') as f:
            host = {line.split()[2] for line in f}
        for p in ('/run', '/dev/shm', '/tmp', '/var/tmp'):
            fs, dev = rw.get(p, ('not read-write', ''))
            self.assertEqual(fs, 'tmpfs', f'{p}: {said}')
            self.assertNotIn(dev, host, f'{p} is a mount of the host\'s: {said}')
        with open(f'{dest}/written') as f:
            self.assertEqual(f.read(), 'x\n')
        with open(f'{self.template}/run.sh') as f:
            self.assertEqual(f.read(), job_writes)
        unit = f'fork-fleet-{name}.service'
        shown = subprocess.run(['systemctl', 'show', '-p', 'TimeoutStopUSec', '-p', 'TimeoutAbortUSec', unit],
                               capture_output=True, text=True, timeout=60).stdout.splitlines()
        self.assertEqual(sorted(shown), ['TimeoutAbortUSec=1min 30s', 'TimeoutStopUSec=1min 30s'])
        import importlib.machinery
        loader = importlib.machinery.SourceFileLoader('walls_linux', os.path.join(HERE, 'fork-fleet-walls', 'linux'))
        walls = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(walls)
        self.assertEqual(walls.stop_defaults_used(), (set(), []))   # the walls read systemd's own file for the unit
        got = self.launch('stop', name)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertNotEqual(subprocess.run(['systemctl', 'is-active', '--quiet', unit], timeout=60).returncode, 0)
        _, said = run('fleet-vm-t3code-32', drop='ProtectSystem=strict')
        self.assertIn('/', rw_mounts(said))
        self.launch('stop', 'fleet-vm-t3code-32')
        # Issue #365 item 1, on the real systemd: a drop-in (root's, in /run) that makes the unit's stop timeout endless
        # whatever start asked for. start reads what systemd applies, kills the unit and refuses.
        name = 'fleet-vm-t3code-33'
        unit = f'fork-fleet-{name}.service'
        dropin = f'/run/systemd/system/{unit}.d'
        self.assertFalse(os.path.lexists(dropin))
        self.addCleanup(subprocess.run, ['systemctl', 'daemon-reload'], capture_output=True, timeout=120)
        self.addCleanup(remove_tree, dropin)
        os.makedirs(dropin)
        with open(os.path.join(dropin, '50-endless.conf'), 'w') as f:
            f.write('[Service]\nTimeoutStopSec=infinity\n')
        subprocess.run(['systemctl', 'daemon-reload'], check=True, capture_output=True, timeout=120)
        Launcher.write(self, 'rec/drop', '', 0o644)
        self.addCleanup(subprocess.run, ['systemctl', 'stop', unit], capture_output=True, timeout=120)
        got = self.launch('start', name, stdin=self.INPUT)
        self.assertNotEqual(got.returncode, 0)
        self.assertIn(f'{unit} has TimeoutStopUSec=infinity: endless', got.stderr)
        self.assertIn('killed and refused', got.stderr)   # issue #636: systemd showed it dead
        self.assertNotEqual(subprocess.run(['systemctl', 'is-active', '--quiet', unit], timeout=60).returncode, 0)
        # Issue #636 item 3: so is one that makes it run on past RuntimeMaxSec, or never be killed.
        for name, drop, why in (('fleet-vm-t3code-34', 'RuntimeMaxSec=infinity', 'RuntimeMaxUSec=infinity: endless'),
                                ('fleet-vm-t3code-35', 'SendSIGKILL=no', 'SendSIGKILL=no')):
            unit = f'fork-fleet-{name}.service'
            dropin = f'/run/systemd/system/{unit}.d'
            self.assertFalse(os.path.lexists(dropin))
            self.addCleanup(remove_tree, dropin)
            os.makedirs(dropin)
            with open(os.path.join(dropin, '50-endless.conf'), 'w') as f:
                f.write(f'[Service]\n{drop}\n')
            subprocess.run(['systemctl', 'daemon-reload'], check=True, capture_output=True, timeout=120)
            self.addCleanup(subprocess.run, ['systemctl', 'stop', unit], capture_output=True, timeout=120)
            got = self.launch('start', name, stdin=self.INPUT)
            self.assertNotEqual(got.returncode, 0)
            self.assertIn(f'{unit} has {why}', got.stderr)
            self.assertIn('killed and refused', got.stderr)
            self.assertNotEqual(subprocess.run(['systemctl', 'is-active', '--quiet', unit], timeout=60).returncode, 0)
        # Issue #656 item 1: a Type= other than exec. One that returns at once (simple) is read and refused; one that
        # keeps systemd-run waiting (oneshot: the job waits on its FIFO; RuntimeMaxSec does not apply) is killed at
        # START_BY (a copy with 20 s), before the agent's limit could kill the launcher and leave it unchecked.
        # #667: a start job that fails (ExecStartPost=/bin/false) makes systemd-run fail after the job ran, and
        # KillMode=none leaves the job (blocked on its FIFO) running in the failed unit: killed too.
        launcher = Launcher.launcher_with(self, START_BY=20, START_MIN=5)
        for name, drop, why in (('fleet-vm-t3code-36', 'Type=simple', 'has Type=simple, not exec'),
                                ('fleet-vm-t3code-37', 'Type=oneshot', 'did not start within '),
                                ('fleet-vm-t3code-38', 'KillMode=none\nExecStartPost=/bin/false',
                                 'failed to start (its start exited ')):
            unit = f'fork-fleet-{name}.service'
            dropin = f'/run/systemd/system/{unit}.d'
            self.assertFalse(os.path.lexists(dropin))
            self.addCleanup(remove_tree, dropin)
            os.makedirs(dropin)
            with open(os.path.join(dropin, '50-type.conf'), 'w') as f:
                f.write(f'[Service]\n{drop}\n')
            subprocess.run(['systemctl', 'daemon-reload'], check=True, capture_output=True, timeout=120)
            self.addCleanup(subprocess.run, ['systemctl', 'stop', unit], capture_output=True, timeout=120)
            got = self.launch('start', name, stdin=self.INPUT, launcher=launcher)
            self.assertNotEqual(got.returncode, 0)
            self.assertIn(f'{unit} {why}', got.stderr)
            self.assertIn('killed and refused', got.stderr)
            self.assertNotEqual(subprocess.run(['systemctl', 'is-active', '--quiet', unit], timeout=60).returncode, 0)
            self.assertEqual(subprocess.run(['pgrep', '-u', ','.join(self.USERS)], timeout=60).returncode, 1, name)


# A tree 1500 folders deep at argv[1], each named dd (a path of 4500 bytes, past PATH_MAX), made one folder open at a
# time, with a file at the bottom (issue #929 item 1). Run with python3 -I -c, as any user.
DEEP_TREE = """import os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
for _ in range(1500):
    os.mkdir('dd', dir_fd=fd)
    down = os.open('dd', os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
    os.close(fd)
    fd = down
os.close(os.open('f', os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd))
os.close(fd)
"""


def deep_tree(top):
    subprocess.run([sys.executable, '-I', '-c', DEEP_TREE, top], check=True, timeout=120)


def rw_mounts(said):
    """{point: (fstype, major:minor)} of JOB_WRITES's `rw` lines (the last one of a point: the one on top)."""
    return {x.split(' ')[1]: tuple(x.split(' ')[2:4]) for x in said if x.startswith('rw ')}


# LauncherAsRoot's systemd-run for the real job unit: the real one, with start's arguments but its network and the
# property in $REC/drop, and a FIFO in the copy that the job tells the test through.
REAL_SYSTEMD_RUN = """#!/usr/bin/env bash
drop=$(cat -- "$REC/drop") dir='' args=()
while (($#)); do
  if [[ $1 == -p ]]; then
    case $2 in NetworkNamespacePath=* | IPAddressDeny=* | IPAddressAllow=* | "$drop") ;; *) args+=(-p "$2") ;; esac
    shift 2
    continue
  fi
  [[ $1 != --working-directory ]] || dir=$2
  args+=("$1")
  shift
done
mkfifo -m 0600 -- "$dir/out" && chown --reference="$dir" -- "$dir/out" || exit 99
exec /usr/bin/systemd-run "${args[@]}"
"""
# The trivial job: tries to write each path, then its user's kernel keyring (@u), says which mounts it sees read-write (rw POINT FSTYPE MAJOR:MINOR), then
# waits for its stop.
JOB_WRITES = """#!/bin/bash
exec >"$PWD/out" 2>&1
for p in "$PWD/written" "$HOME/written" "$TMPDIR/written" /tmp/written /var/tmp/written /dev/shm/written \
  "$PWD/run.sh" "${PWD%/*}/written" /written /etc/written /usr/written /var/lib/written; do
  if (echo x >"$p") 2>/dev/null; then echo "wrote $p"; else echo "refused $p"; fi
done
/usr/bin/python3 -I - <<'EOF'
import ctypes, errno, os
c = ctypes.CDLL(None, use_errno=True)
got = c.syscall(248 if os.uname().machine == 'x86_64' else 217, b'user', b'fork-fleet-test', b'x', 1, -4)   # add_key
print('wrote @u' if got >= 0 else 'refused @u' if ctypes.get_errno() == errno.EPERM else f'@u: errno {ctypes.get_errno()}')
EOF
while IFS= read -r line; do
  read -r _ _ dev _ point opts _ <<<"$line"
  fs=${line#* - }
  [[ ,$opts, != *,rw,* ]] || echo "rw $point ${fs%% *} $dev"
done </proc/self/mountinfo
exec >/dev/null 2>&1
exec sleep 600
"""

class Wiring(unittest.TestCase):
    """fork-tests.yml, fork-fleet.yml, fork-release.yml and the hook against the config."""

    @classmethod
    def setUpClass(cls):
        import yaml

        def read(rel):
            with open(os.path.join(ROOT, rel)) as f:
                return f.read()
        cls.text = read(WORKFLOW)
        cls.tests = yaml.safe_load(cls.text)
        cls.sweep = yaml.safe_load(read('.github/workflows/fork-fleet.yml'))
        cls.follow = yaml.safe_load(read('.github/workflows/fork-follow.yml'))
        cls.checks = yaml.safe_load(read('.github/workflows/fork-checks.yml'))
        cls.release = yaml.safe_load(read('.github/workflows/fork-release.yml'))
        cls.hook = read('.github/scripts/fork-fleet-hook.sh')

    def expected_runs_on(self, j):
        """route's labels for the job, its run label with this attempt added (-a<attempt>): a runner made for one
        attempt can never be given a job of another (a re-run after a cancel would be refused by the gate)."""
        v, out = CFG['variable'], 'needs.changes.outputs'
        key = f"format('{j['job']}-{{0}}', matrix.shard)" if j.get('shards') else f"'{j['job']}'"
        r = f"fromJSON({out}.runners || '{{}}')[{key}]"
        return (f"${{{{ vars.{v} != 'github' && ({out}.fleet_attempt == github.run_attempt || "
                f"({out}.fleet_mode == 'fleet' && vars.{v} == 'fleet')) && "
                f"{r}[1] && fromJSON(format('[\"{{0}}\",\"{{1}}-a{{2}}\"]', {r}[0], {r}[1], github.run_attempt)) "
                f"|| '{HOSTED}' }}}}")

    def test_every_routed_job_uses_the_route(self):
        jobs = self.tests['jobs']
        for j in CFG['jobs']:
            with self.subTest(j['job']):
                spec = jobs[j['job']]
                self.assertEqual(spec['runs-on'], self.expected_runs_on(j))
                self.assertEqual(spec['needs'], 'changes')
                shards = (spec.get('strategy') or {}).get('matrix', {}).get('shard')
                if isinstance(shards, str):
                    # The `changes` job's shards: a split release run's (GitHub-hosted, never routed) or the one-shard
                    # default every routed run takes, which must match fork-fleet.json.
                    self.assertEqual(shards, '${{ fromJSON(needs.changes.outputs.shards).%s }}' % j['job'])
                    default = re.search(r"\|\| '(\{.*?\})' \}\}$", jobs['changes']['outputs']['shards']).group(1)
                    shards = json.loads(default)[j['job']]
                self.assertEqual(len(shards) if shards else None, j.get('shards'))

    def test_test_web_collects_chromium_garbage_after_every_file_and_checks_vitest_reads_it(self):
        """Fork issue #245: without the setting, Test Web's Chromium pages grow until the browser connection closes.
        Its name must be the one fork-vitest-gc-check.cjs looks for in the installed vitest, checked before Test."""
        with open(os.path.join(ROOT, '.github/scripts/fork-vitest-gc-check.cjs')) as f:
            name = re.search(r'^const VARIABLE = "(\w+)";$', f.read(), re.M).group(1)
        steps = self.tests['jobs']['test_web']['steps']
        names = [s.get('name') for s in steps]
        test = steps[names.index('Test')]
        self.assertGreaterEqual(float(test.get('env', {}).get(name, 0)), 1e6,
                                f'{name}: a threshold no disk reaches, so vitest collects after every file')
        check = [i for i, s in enumerate(steps) if 'fork-vitest-gc-check.cjs' in (s.get('run') or '')]
        self.assertEqual(len(check), 1, 'one step runs fork-vitest-gc-check.cjs')
        self.assertLess(check[0], names.index('Test'))
        self.assertEqual(steps[check[0]].get('working-directory'), test.get('working-directory'))

    @staticmethod
    def evaluate(expr, variables, outputs, attempt, shard=None):
        """A runs-on expression in Python: GitHub's && and || return an operand, as Python's and/or do."""
        body = expr.strip()[3:-2]
        for a, b in ((r'\bvars\.(\w+)', r'V.get("\1", "")'), (r'\bneeds\.changes\.outputs\.(\w+)', r'O.get("\1", "")'),
                     (r'\bgithub\.run_attempt\b', 'A'), (r'\bmatrix\.shard\b', 'S'), (r'\bfromJSON\(', 'J('),
                     (r'\bformat\(', 'F('), ('&&', ' and '), (r'\|\|', ' or ')):
            body = re.sub(a, b, body)

        class Null:
            """GitHub's null: falsy, and indexing it (or anything but an object or array) gives null again."""
            def __getitem__(self, key):
                return self

            def __bool__(self):
                return False
        null = Null()

        class Obj(dict):
            def __missing__(self, key):
                return null

        class Arr(list):
            def __getitem__(self, i):
                return list.__getitem__(self, i) if isinstance(i, int) and 0 <= i < len(self) else null

        class Str(str):
            def __getitem__(self, i):
                return null

        def wrap(v):
            if isinstance(v, dict):
                return Obj({k: wrap(x) for k, x in v.items()})
            if isinstance(v, list):
                return Arr(wrap(x) for x in v)
            return Str(v) if isinstance(v, str) else null if v is None else v
        text = lambda a: '' if a is null else str(a)   # format(): null is ''
        got = eval(body, {'__builtins__': {}}, {'V': variables, 'O': outputs, 'A': attempt, 'S': shard,   # noqa: S307
                                                'J': lambda s: wrap(json.loads(s)),
                                                'F': lambda f, *a: f.format(*map(text, a))})
        return json.loads(json.dumps(got))

    def test_runs_on_follows_the_setting_on_a_re_run(self):
        """s2 minor 1: a re-run of failed jobs keeps `changes`' outputs from the first attempt."""
        lint = self.tests['jobs']['lint']['runs-on']
        routed = lambda mode, attempt='1': {'runners': json.dumps({'lint': labels(WAITING, 'lint')}), 'fleet_mode': mode,
                                            'fleet_attempt': attempt}
        cases = {   # name: (vars, changes outputs, run attempt, runs on the fleet)
            'the attempt route ran in': ({}, routed('auto'), '1', True),
            'the setting is github now': ({'CI_RUNNERS': 'github'}, routed('auto'), '1', False),
            'auto, a re-run of failed jobs': ({}, routed('auto'), '2', False),
            'auto, a re-run of all jobs (route ran again)': ({}, routed('auto', '2'), '2', True),
            'fleet, a re-run while still fleet': ({'CI_RUNNERS': 'fleet'}, routed('fleet'), '2', True),
            'fleet, a re-run after a switch to auto': ({'CI_RUNNERS': 'auto'}, routed('fleet'), '2', False),
            'fleet, a re-run after a switch to github': ({'CI_RUNNERS': 'github'}, routed('fleet'), '2', False),
            'fleet, a re-run after the setting was removed': ({}, routed('fleet'), '2', False),
            'a release run (no route)': ({}, {}, '1', False),
            'route sent the job nowhere': ({}, dict(routed('auto'), runners='{}'), '1', False),
            'route made the job GitHub-hosted': ({}, dict(routed('auto'), runners=json.dumps({'lint': HOSTED})), '1',
                                                  False),
        }
        for name, (variables, outputs, attempt, on_fleet) in cases.items():
            with self.subTest(name):
                got = self.evaluate(lint, variables, outputs, attempt)
                self.assertEqual(got, job_labels(WAITING, 'lint', attempt=int(attempt)) if on_fleet else HOSTED)
                if on_fleet:   # what the dispatcher reads back: this attempt's job, and no other attempt's
                    self.assertEqual(ff.fleet_job(CFG, got), (POOLS[WAITING], 'lint', int(attempt)))
        test = self.tests['jobs']['test']['runs-on']
        out = {'runners': json.dumps({'test-2': labels(WAITING, 'test-2'), 'test-1': HOSTED}), 'fleet_mode': 'auto',
               'fleet_attempt': '1'}
        self.assertEqual(self.evaluate(test, {}, out, '1', shard=2), job_labels(WAITING, 'test-2'))
        self.assertEqual(self.evaluate(test, {}, out, '1', shard=1), HOSTED)
        self.assertEqual(self.evaluate(test, {}, out, '1', shard=3), HOSTED)

    def test_no_other_job_can_reach_the_fleet(self):
        routed = {j['job'] for j in CFG['jobs']}
        for name, spec in self.tests['jobs'].items():
            if name in routed:
                continue
            with self.subTest(name):
                if 'uses' in spec:   # a call of a workflow in this repository (the secret scan): its jobs must stay off the fleet too
                    self.assertTrue(spec['uses'].startswith('./.github/workflows/'), spec['uses'])
                    import yaml
                    with open(os.path.join(ROOT, spec['uses'][2:])) as f:
                        called = yaml.safe_load(f)['jobs']
                    self.assertTrue(called, spec['uses'])
                    specs = [(name + '/' + n, s) for n, s in called.items()]
                else:
                    specs = [(name, spec)]
                for where, s in specs:
                    self.assertIsInstance(s.get('runs-on'), str, where)
                    self.assertTrue(s['runs-on'] == HOSTED or s['runs-on'].startswith('macos-'), (where, s['runs-on']))
        self.assertEqual(self.sweep['jobs']['sweep']['runs-on'], HOSTED)

    def test_the_upstream_sync_runs_on_github_hosted_runners_only(self):
        """Owner decision 2026-11-12: the upstream sync (fork-follow.yml, fork-checks.yml) and the sweep run on
        GitHub-hosted runners only, whatever CI_RUNNERS says: a literal hosted label, no expression, no fleet or
        self-hosted label. One exception since 2026-12-26 (#2780): the two macOS jobs of a landing main approves; the
        class Landing holds that each door lets those in and refuses every other one. The sync's release call passes a ref, so fork-tests' route never runs there (every routed
        job is then GitHub-hosted: test_runs_on_follows_the_setting_on_a_re_run, 'a release run')."""
        hosted = re.compile(r'(ubuntu|windows|macos)-(latest|[0-9]+(\.[0-9]+)?)(-arm)?')
        never = {'self-hosted'} | {p['label'] for p in CFG['pools']}
        for name, workflow in (('fork-follow.yml', self.follow), ('fork-checks.yml', self.checks),
                               ('fork-fleet.yml', self.sweep)):
            for job, spec in workflow['jobs'].items():
                with self.subTest(workflow=name, job=job):
                    if 'uses' in spec:
                        self.assertEqual((name, spec['uses']), ('fork-follow.yml', './.github/workflows/fork-release.yml'))
                        self.assertTrue(str(spec['with'].get('ref') or '').strip())
                        continue
                    runs_on = spec.get('runs-on')
                    self.assertIsInstance(runs_on, str)
                    self.assertNotIn('${{', runs_on)
                    self.assertTrue(re.fullmatch(hosted, runs_on), runs_on)
                    self.assertNotIn(runs_on.lower(), never)
        # In the release it calls, route's answer reaches the two macOS jobs only; every other job is a fixed hosted one.
        by_route = {'desktop_mac_arm64': 'mac_build', 'verify_mac_signature': 'mac_verify'}
        self.assertEqual(sorted(by_route.values()), sorted(RELEASE_KEYS))
        for job, spec in self.release['jobs'].items():
            with self.subTest(release_job=job):
                where = str(spec.get('runs-on') or (spec.get('with') or {}).get('runner') or HOSTED)
                if job in by_route:
                    self.assertIn(f'needs.route.outputs.attempt == github.run_attempt && needs.route.outputs.{by_route[job]}', where)
                else:
                    self.assertTrue(re.fullmatch(hosted, where), where)
        self.assertEqual(self.release['jobs']['tests']['uses'], './.github/workflows/fork-tests.yml')
        self.assertEqual(self.release['jobs']['tests']['with']['ref'], '${{ needs.preflight.outputs.ref }}')
        # A release run passes a ref, so it never routes (every job on GitHub-hosted runners). A push to main never
        # routes either: its jobs run only to save main's caches, which only a GitHub-hosted job saves
        # (fork-tested-tree.test.py).
        self.assertEqual(self.tests['jobs']['changes']['steps'][-1]['if'],
                         "inputs.ref == '' && github.event_name != 'push'")

    def test_the_launcher_runs_as_root_in_ci(self):
        """LauncherAsRoot needs root and real users: the workflow lint job (GitHub-hosted, throwaway) runs it."""
        job = self.tests['jobs']['workflows']
        self.assertEqual(job['runs-on'], HOSTED)
        runs = [st.get('run') for st in job['steps']]
        # The runner makes this file's own run (its `fork-ci: run` line: as root, the switch, only this class, with -v,
        # so the log names every test) and records that none skipped (#664).
        root = runs.index('node .github/scripts/fork-ci-tests.cjs --run .github/scripts/fork-fleet.test.py')
        with open(__file__) as f:
            self.assertIn('\n# fork-ci: run as root with FORK_FLEET_ROOT_TESTS=1 only LauncherAsRoot\n', f.read())
        # check-net's test needs the real nft, which the hosted image may lack: installed in a step before it.
        self.assertTrue(any('apt-get install -y -qq nftables' in (r or '') for r in runs[:root]), runs)

    def test_the_route_step(self):
        changes = self.tests['jobs']['changes']
        step = changes['steps'][-1]
        self.assertEqual((step['id'], step['if'], step['run']),
                         ('route', "inputs.ref == '' && github.event_name != 'push'",
                          'python3 -I .github/scripts/fork-fleet.py route'))
        want = {'FLEET_MODE': f'${{{{ vars.{CFG["variable"]} }}}}',
                # A fork-only or partly fork-owned pull request routes on the fork_only step's gates, whenever it
                # printed them, else on the detector's with the typecheck gate (upstream's detector has none since
                # #53461; fork-owned-paths.test.py).
                'GATES': "${{ steps.fork_only.outputs.typecheck && toJSON(steps.fork_only.outputs)"
                         " || steps.typecheck_gate.outputs.gates }}"}
        want.update({p['beacon']: f'${{{{ vars.{p["beacon"]} }}}}' for p in CFG['pools']})
        self.assertEqual(step['env'], want)
        self.assertEqual({k: v for k, v in changes['outputs'].items() if 'route' in v}, {
            'runners': '${{ steps.route.outputs.runners }}', 'fleet_mode': '${{ steps.route.outputs.mode }}',
            'fleet_attempt': '${{ steps.route.outputs.attempt }}',
            'fleet_watch': "${{ steps.route.outputs.watch || 'false' }}"})
        sparse = changes['steps'][0]['with']['sparse-checkout']
        self.assertIn('/.github/fork-fleet.json', sparse)
        self.assertIn('/.github/scripts/fork-fleet.py', sparse)
        self.assertNotIn('route', self.tests['jobs'])   # folded into changes (s2 minor 2)

    def test_no_variable_or_secret_leaks_into_the_route(self):
        import yaml
        self.assertNotRegex(self.text, r'toJSON\(\s*vars\s*\)')   # would print every variable to the log
        self.assertNotIn('secrets.', yaml.safe_dump(self.tests['jobs']['changes']))
        self.assertNotIn('secrets.', yaml.safe_dump(self.tests['jobs']['fleet_watch']))

    def test_the_watch_job(self):
        watch = self.tests['jobs']['fleet_watch']
        self.assertEqual(watch['needs'], 'changes')
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", watch['if'])
        self.assertIn("needs.changes.outputs.fleet_watch == 'true'", watch['if'])
        self.assertEqual(watch['runs-on'], HOSTED)
        self.assertEqual(watch['permissions'], {'actions': 'write', 'contents': 'read'})
        self.assertGreaterEqual(watch['timeout-minutes'] * 60, CFG['fleet_stuck_seconds'] + ff.SHOW_UP + 60)
        step = watch['steps'][-1]
        self.assertEqual(step['run'], 'python3 -I .github/scripts/fork-fleet.py watch')
        self.assertEqual(step['env'], {'FLEET_MODE': '${{ needs.changes.outputs.fleet_mode }}',
                                       'FLEET_RUNNERS': '${{ needs.changes.outputs.runners }}',
                                       'GITHUB_TOKEN': '${{ github.token }}'})
        self.assertIn('fleet_watch', self.tests['jobs']['fork_ci_result']['needs'])

    def test_the_sweep(self):
        job = self.sweep['jobs']['sweep']
        self.assertEqual(job['permissions'], {'actions': 'write', 'contents': 'read', 'pull-requests': 'read'})
        self.assertEqual(job['steps'][-1]['env'], {'FLEET_MODE': f'${{{{ vars.{CFG["variable"]} }}}}',
                                                   'GITHUB_TOKEN': '${{ github.token }}'})
        self.assertEqual(job['steps'][-1]['run'], 'python3 -I .github/scripts/fork-fleet.py sweep')

    def test_the_macos_follow_up_matches_the_release_workflow(self):
        """macos-follow finds a follow-up by fork-release.yml's run name, dispatches it with its inputs, and the rescue
        knows a published run by its publish job's name (#2699)."""
        self.assertEqual(self.release['run-name'],
                         "${{ inputs.macos_for && format('" + ff.FOLLOW_TITLE + "{0}', inputs.macos_for) || '' }}")
        self.assertEqual(self.release['jobs']['publish']['name'], ff.PUBLISH_JOB)
        self.assertLessEqual({'ref', 'macos_for'}, set(self.release[True]['workflow_dispatch']['inputs']))
        job = self.sweep['jobs']['macos_follow']
        self.assertEqual(job['permissions'], {'actions': 'write', 'contents': 'read'})
        self.assertEqual(job['steps'][-1]['run'], 'python3 -I .github/scripts/fork-fleet.py macos-follow')
        # #2713: events only. A follow-up's end comes as a dispatch with after_run (fork-release.yml's follow_up_end),
        # which runs macos_follow, not the sweep.
        self.assertNotIn('schedule', self.sweep[True])
        self.assertIn('after_run', self.sweep[True]['workflow_dispatch']['inputs'])
        self.assertEqual(job['steps'][-1]['env']['FOLLOW_AFTER_RUN'], '${{ inputs.after_run }}')
        self.assertIn('inputs.after_run', job['if'])
        self.assertIn('!inputs.after_run', self.sweep['jobs']['sweep']['if'])
        self.assertIn('inputs[after_run]', self.release['jobs']['follow_up_end']['steps'][-1]['run'])

    def test_the_landing_rule_matches_the_sync(self):
        """What route, the dispatcher, the gate and the rescue know a landing by is what the sync writes (#2780)."""
        sync = CFG['upstream_sync']
        for script, line in (('fork-follow.sh', f'approval_file={sync["approvals"]}'),
                             ('fork-follow-push.sh', f'CANDIDATE_BRANCH={sync["candidate"]}')):
            with open(os.path.join(HERE, script)) as f:
                self.assertIn(f'\n{line}\n', f.read())
        self.assertEqual(self.follow['run-name'], "${{ inputs.series_sha && format('Landing {0} of {1}', inputs.series_sha, "
                                                  "inputs.series_ref) || '' }}")
        self.assertTrue(ff.LANDING_TITLE.fullmatch(f'Landing {SHA} of follow/x'))
        self.assertEqual(self.release['jobs']['release_watch']['name'], ff.AFTER_MAC_JOBS[0])
        self.assertEqual(self.release['jobs']['assemble']['name'], ff.AFTER_MAC_JOBS[1])
        self.assertEqual(self.sweep[True]['workflow_run']['workflows'], [self.release['name'], self.follow['name']])
        self.assertIn(f"github.event.workflow.path != '{sync['workflow']}'", self.sweep['jobs']['macos_follow']['if'])

    def test_a_run_for_the_macs_report_only_has_a_title(self):
        self.assertEqual(CFG['release']['report_workflow'], '.github/workflows/fork-fleet.yml')
        self.assertEqual(self.sweep['run-name'], "${{ inputs.report_for && format('" + ff.REPORT_TITLE + "{0}: {1}', "
                                                 f"inputs.report_for, vars.{MAC['beacon']}) || '' }}}}")
        jobs = self.sweep['jobs']
        self.assertIn('!inputs.report_for', jobs['sweep']['if'])
        self.assertIn("github.event_name == 'workflow_run'", jobs['rescue_release']['if'])
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.after_run", jobs['macos_follow']['if'])
        self.assertEqual(set(jobs), {'sweep', 'rescue_release', 'macos_follow'})
        self.assertIn('inputs.report_for', self.sweep['concurrency']['group'])   # never in the sweep's own queue
        self.assertEqual(self.release['jobs']['route']['permissions'], {'actions': 'write'})

    def test_the_rescue_knows_the_release_route_and_reads_the_macs_heartbeat(self):
        self.assertEqual(self.release['jobs']['route']['name'], ff.ROUTE_JOB)
        step = self.sweep['jobs']['rescue_release']['steps'][-1]
        rel = CFG['release']
        self.assertEqual({k: step['env'].get(k) for k in ('FLEET_MODE', rel['pool']['beacon'])},
                         {'FLEET_MODE': f'${{{{ vars.{rel["variable"]} }}}}',
                          rel['pool']['beacon']: f'${{{{ vars.{rel["pool"]["beacon"]} }}}}'})

    def test_the_release_caller_grants_what_fork_tests_asks(self):
        """A called workflow fails to start when a job, even a skipped one, asks for more than the caller grants."""
        level = {'none': 0, 'read': 1, 'write': 2}
        top = self.tests.get('permissions') or {}
        granted = self.release['jobs']['tests'].get('permissions')
        self.assertIsInstance(granted, dict)
        for name, job in self.tests['jobs'].items():
            for scope, asked in (job.get('permissions', top) or {}).items():
                with self.subTest(job=name, scope=scope):
                    self.assertGreaterEqual(level[granted.get(scope, 'none')], level[asked])

    def test_no_routed_job_reads_a_secret(self):
        """A fleet job runs on our machines: it gets no secret."""
        import yaml
        for j in CFG['jobs']:
            with self.subTest(j['job']):
                self.assertNotIn('secrets.', yaml.safe_dump(self.tests['jobs'][j['job']]))

    def test_no_routed_job_uses_sudo_on_the_fleet(self):
        """A fleet runner has no sudo: every sudo in a routed job is behind a GitHub-hosted check."""
        for j in CFG['jobs']:
            for step in self.tests['jobs'][j['job']]['steps']:
                script = step.get('run') or ''
                if 'sudo ' not in script:
                    continue
                with self.subTest(job=j['job'], step=step.get('name')):
                    self.assertIn('if [[ "$RUNNER_ENVIRONMENT" == self-hosted ]]', script)
                    self.assertLess(script.index('RUNNER_ENVIRONMENT'), script.index('sudo '))

    def test_the_hook_runs_the_installed_gate_isolated(self):
        self.assertIn('exec /usr/bin/python3 -I "$(dirname -- "$0")/fork-fleet.py" '
                      '--config "$(dirname -- "$0")/fork-fleet.json" gate', self.hook)


# ---------------------------------------------------------------- any repository's config (fork-ci/actions/fleet-route)

# A project with no GitHub-hosted runners: a PC whose dispatcher makes one-job runners (one job of a run at most, pushes
# and draft pull requests only), an always-on build runner, and an always-on runner for pull requests ready for review.
GEN = {'repository': REPO, 'private': True, 'hosted': False, 'trusted': CFG['trusted'], 'stuck_seconds': 900,
       'fleet_stuck_seconds': 7200, 'beacon_fresh_seconds': 180, 'dispatch': CFG['dispatch'],
       'retired_labels': ['proj-old'],
       'pools': [{'name': 'pc', 'label': 'proj-pc', 'slots': 2, 'per_run': 1, 'beacon': 'PROJ_BEACON_PC',
                  'launch': ['launch'], 'waits': False, 'takes': ['push', 'draft']},
                 {'name': 'build', 'static': True, 'runs_on': ['self-hosted', 'proj-build'], 'slots': 1,
                  'waits': True, 'takes': ['push', 'draft']},
                 {'name': 'ready', 'static': True, 'runs_on': ['self-hosted', 'proj-ready'], 'slots': 1,
                  'waits': True, 'takes': ['ready']}],
       'jobs': [{'job': 'plugins', 'memory_mb': 4000}, {'job': 'engine', 'memory_mb': 3000},
                {'job': 'docs', 'memory_mb': 500, 'gates': ['docs']}]}
GEN_PC = ['proj-pc', 'proj-pc-{}-' + NONCE]
BUILD, READY = ['self-hosted', 'proj-build'], ['self-hosted', 'proj-ready']   # GEN's always-on pools
GEN_HOSTED = {**GEN, 'hosted': 'ubuntu-24.04'}   # the same fleet with GitHub-hosted runners
PRIVATE = {'full_name': REPO, 'private': True}   # the event's repository, as a private repository's event has it


def draft(is_draft, **kw):
    event = pr(**kw)
    event['pull_request']['draft'] = is_draft
    return event


def private(event):
    """The event as a private repository's run has it (GitHub puts the repository in every event payload)."""
    return dict(event, repository=dict(event.get('repository') or {}, **PRIVATE)) if isinstance(event, dict) else event


class Runbook(unittest.TestCase):
    """What .github/fork-fleet.md tells the owner to run must work with this code."""
    with open(os.path.join(HERE, '..', 'fork-fleet.md'), encoding='utf-8') as f:
        DOC = f.read()

    def section(self, title):
        start = self.DOC.index(f'\n## {title}')
        end = self.DOC.find('\n## ', start + 1)
        return self.DOC[start:end if end > 0 else None]

    def test_the_proof_workflows_re_run_of_one_job_asks_for_its_own_attempt(self):
        """Fix 3 (proof check 4): a re-run of `lint` alone keeps the first job's outputs, so a label that the first job
        made with the attempt in it stays -a1, which the dispatcher refuses for attempt 2 and no runner ever takes. The
        attempt must come from lint's own runs-on, as fork-tests.yml does; the dispatcher starts that job."""
        proof = self.section('Real-runner check')
        made = re.search(r'writes `label=(fleet-proof-t3code-lint-)<16 hex>`', proof)
        runs_on = re.search(r"`runs-on: \$\{\{ fromJSON\(format\('([^']*)', ([\w.<>]+), ([\w.]+)\)\) \}\}`", proof)
        self.assertTrue(made and runs_on, 'the proof workflow recipe changed: keep its labels checked here')
        self.assertEqual(runs_on.group(2, 3), ('needs.<first>.outputs.label', 'github.run_attempt'))
        label = made.group(1) + NONCE
        for attempt in (1, 2):   # format(), as GitHub does it: {N} is the argument after the text
            got = json.loads(runs_on.group(1).replace('{0}', label).replace('{1}', str(attempt)))
            self.assertEqual(got, ['fleet-proof-t3code', f'{label}-a{attempt}'])
            read = ff.NONCE.fullmatch(got[1].removeprefix('fleet-proof-t3code-'))   # as the dispatcher reads it
            self.assertEqual((read['key'], read['attempt']), ('lint', str(attempt)))

    def test_the_proofs_template_write_targets_the_copys_top_not_the_job_home(self):
        """The walls proof's step that must fail writes the template through the job's copy. Its path climbs from the
        workspace, which sits under the dispatcher's work folder (in the job's home), so it must climb out of that home
        to the copy's top (the template's hard links). A path that lands in the job's own home makes a new file there,
        the write succeeds and the proof fails though the template is safe. The hand-made runner of check 2 uses the
        dispatcher's work folder too."""
        proof = self.section('Real-runner check')
        step = re.search(r"`! sh -c 'echo x >> \"\$GITHUB_WORKSPACE/([./]*)run\.sh\"' && "
                         r"! touch \"\$GITHUB_WORKSPACE/([./]*)bin/proof\"`", proof)
        self.assertTrue(step, 'the proof step changed: keep its paths checked here')
        copy = '/var/lib/fork-fleet-proof/runners/fleet-proof-t3code-1'
        workspace = posixpath.join(copy, ff.WORK_FOLDER, 't3code', 't3code')   # <work folder>/<repo>/<repo>
        home = posixpath.join(copy, 'home')   # the launcher's HOME=$dir/home, which the runner user may write
        self.assertTrue(workspace.startswith(home + '/'), 'the workspace sits in the job home, as on GitHub-hosted')
        for climb, target in zip(step.groups(), ('run.sh', 'bin/proof')):
            with self.subTest(target=target):
                self.assertEqual(posixpath.normpath(posixpath.join(workspace, climb, target)),
                                 posixpath.join(copy, target))
        self.assertEqual(re.findall(r'-f work_folder=(\S+)', proof), [ff.WORK_FOLDER])

    def test_the_rollback_removes_every_pools_heartbeat_and_stops_every_dispatcher(self):
        """Fix 6: switched off, nothing of the fleet is left in the repository: each dispatched pool's FLEET_BEACON_*
        variable is deleted, each dispatcher unit stopped (the vm pool's and each desk pool's), and the offline
        one-job runners a stopped dispatcher leaves are listed by the pools' labels."""
        back = self.section('Rollback')
        self.assertIn('gh variable set CI_RUNNERS -R scuttletoby/t3code --body github', back)
        for p in ff.dispatched(CFG):
            with self.subTest(pool=p['name']):
                self.assertIn(f'gh variable delete {p["beacon"]} -R scuttletoby/t3code', back)
                unit = 't3code-fleet-dispatcher' + ('' if p['waits'] else f'-{p["name"]}')
                self.assertRegex(back, rf'systemctl disable --now [^\n]*\b{re.escape(unit)}( |\n)')
                names = re.search(r'test\("(\^[^"]+)"\)', back)
                self.assertTrue(names and re.match(names.group(1), f'{p["label"]}-12345'))

    def test_the_host_steps_say_every_dispatcher_restarts_by_itself(self):
        """Fix 5: a config change on the host reaches both dispatcher units, not only the vm pool's."""
        host = self.section('Host setup')
        self.assertIn('systemctl restart t3code-fleet-dispatcher t3code-fleet-dispatcher-pc', host)
        self.assertIn('Restart=always', host)


class AnyRepository(unittest.TestCase):
    def route(self, cfg=GEN, mode='', pc=None, e=None, event=PUSH, attempt=None, now=T0, gates=None, own=True,
              fallback=False):
        """own: the event as a private repository's (GEN's static pools need it)."""
        e = dict(e or env())
        if pc is not None:
            e['PROJ_BEACON_PC'] = pc
        got, log = quiet(ff.route_all, cfg, e, private(event) if own else event, mode, gates, now=lambda: now,
                         nonce=NONCE, attempt=attempt)
        return (*got, log) if fallback else (*got[:2], log)

    def test_a_route_only_config_is_valid(self):
        self.assertEqual(ff.check_config(GEN), [])
        only_static = copy.deepcopy(GEN)
        only_static['pools'].pop(0)
        for key in ('beacon_fresh_seconds', 'dispatch'):
            only_static.pop(key)   # no dispatcher: no heartbeat and no dispatcher settings
        self.assertEqual(ff.check_config(only_static), [])

    def test_broken_configs_are_refused(self):
        cases = {
            'a hosted label with a space': (lambda c: c.__setitem__('hosted', 'ubuntu latest'), 'hosted'),
            'hosted: true': (lambda c: c.__setitem__('hosted', True), 'hosted'),
            'a static pool of generic labels only': (lambda c: c['pools'][1].__setitem__('runs_on', ['self-hosted']),
                                                     'runs_on'),
            'per_run on the pool that waits': (lambda c: c['pools'][1].__setitem__('per_run', 1), 'per_run'),
            'per_run of 0': (lambda c: c['pools'][0].__setitem__('per_run', 0), 'per_run'),
            'takes an unknown kind': (lambda c: c['pools'][0].__setitem__('takes', ['merged']), 'takes'),
            'takes nothing': (lambda c: c['pools'][0].__setitem__('takes', []), 'takes'),
            'no pool waits for ready pull requests': (lambda c: c['pools'][2].__setitem__('waits', False), 'ready'),
            'two pools wait for pushes': (lambda c: c['pools'][2].__setitem__('takes', ['push', 'ready']), 'push'),
            'a dispatcher pool, no dispatch settings': (lambda c: c.pop('dispatch'), 'dispatch'),
            'a generic retired label': (lambda c: c.__setitem__('retired_labels', ['self-hosted']), 'retired'),
            'retired on a static pool': (lambda c: c['pools'][1].__setitem__('retired', ['proj-old']), 'retired'),
        }
        for name, (change, word) in cases.items():
            with self.subTest(name):
                bad = copy.deepcopy(GEN)
                change(bad)
                problems = ff.check_config(bad)
                self.assertTrue(any(word in p for p in problems), problems)

    def test_one_heavy_job_per_run_on_the_pc_the_rest_on_the_always_on_pool(self):
        mode, out, log = self.route(pc=beacon(2))
        self.assertEqual(mode, 'fleet')   # no GitHub-hosted runners: auto is fleet
        self.assertEqual(out, {'plugins': [GEN_PC[0], GEN_PC[1].format('plugins')],   # config order: heaviest first
                               'engine': ['self-hosted', 'proj-build'], 'docs': ['self-hosted', 'proj-build']})
        self.assertNotIn('::error::', log)

    def test_a_job_that_avoids_a_pool_for_pushes_goes_to_the_next_one(self):
        """Issue 224 item 3: a project builds what its deploy ships on its always-on pool only (push runs), while its
        other heavy job may use the desktop. per_run then goes to the heaviest job that does not avoid the pool."""
        cfg = copy.deepcopy(GEN)
        cfg['jobs'][0]['avoid'] = {'pc': ['push']}
        self.assertEqual(ff.check_config(cfg), [])
        _, out, log = self.route(cfg, pc=beacon(2))
        self.assertEqual(out, {'plugins': BUILD, 'engine': [GEN_PC[0], GEN_PC[1].format('engine')], 'docs': BUILD})
        self.assertIn('pool pc: not for plugins in push runs', log)
        _, out, _ = self.route(cfg, pc=beacon(2), e=env(**PR_ENV), event=draft(True))   # a draft: avoid says push only
        self.assertEqual(out['plugins'], [GEN_PC[0], GEN_PC[1].format('plugins')])
        for mode in ff.MODES:   # fleet mode queues it on the pool that waits, never on the avoided one
            with self.subTest(mode=mode):
                _, out, _ = self.route(cfg, mode=mode, pc=beacon(0))
                self.assertEqual(out['plugins'], BUILD)
        cfg['jobs'][1]['avoid'] = {'pc': ['push', 'draft']}
        cfg['jobs'][2]['avoid'] = {'pc': ['push']}
        _, out, log = self.route(cfg, pc=beacon(2))   # every job avoids it: the pool takes none, the slot stays free
        self.assertEqual(set(map(tuple, out.values())), {tuple(BUILD)})

    def test_a_broken_avoid_is_refused(self):
        cases = {
            'not an object': ([], 'avoid must be an object'),
            'empty': ({}, 'avoid must be an object'),
            'an unknown pool': ({'desk': ['push']}, "pool 'desk', which the config does not have"),
            'a static pool': ({'build': ['push']}, 'only a dispatcher pool that does not wait'),
            'the pool that waits': ({'ready': ['ready']}, 'only a dispatcher pool that does not wait'),
            'an unknown kind': ({'pc': ['merged']}, "avoid['pc'] must list some of"),
            'no kinds': ({'pc': []}, "avoid['pc'] must list some of"),
            'kinds as a string': ({'pc': 'push'}, "avoid['pc'] must list some of"),
        }
        for name, (avoid, words) in cases.items():
            with self.subTest(name):
                bad = copy.deepcopy(GEN)
                bad['jobs'][0]['avoid'] = avoid
                problems = ff.check_config(bad)
                self.assertTrue(any(words in p for p in problems), problems)
        waiting = copy.deepcopy(CFG)   # the fork's own config: its pool that waits is a dispatcher pool
        waiting['jobs'][0]['avoid'] = {WAITING: ['push']}
        self.assertTrue(any('does not wait' in p for p in ff.check_config(waiting)), ff.check_config(waiting))

    def test_an_unknown_job_key_is_refused(self):
        # A misspelled `avoid` would otherwise be ignored and the job sent to the pool it meant to avoid.
        bad = copy.deepcopy(GEN)
        bad['jobs'][0]['avoids'] = {'pc': ['push']}
        problems = ff.check_config(bad)
        self.assertTrue(any("unknown key 'avoids'" in p for p in problems), problems)
        self.assertEqual(ff.check_config(copy.deepcopy(GEN)), [])

    def rerun(self, cfg, pc=None, e=None, event=PUSH, attempt=None, mode='', gates=None, own=True):
        """(rerun output, log) of route_all for this run."""
        e = dict(e or env())
        if pc is not None:
            e['PROJ_BEACON_PC'] = pc
        got = {}
        _, log = quiet(ff.route_all, cfg, e, private(event) if own else event, mode, gates, now=lambda: T0,
                       nonce=NONCE, attempt=attempt, rerun=got)
        return got, log

    def test_a_trusted_persons_rerun_may_use_the_reruns_pool_for_its_own_attempt(self):
        """Issue 224 item 4: a re-run of failed jobs does not re-run route; with `reruns`, route says ahead which run
        label each job may ask for on that pool, and the job adds -a<its attempt>. The dispatcher (unchanged) accepts
        exactly that pair for that attempt only."""
        cfg = {**copy.deepcopy(GEN), 'reruns': 'pc'}
        self.assertEqual(ff.check_config(cfg), [])
        for attempt in (None, 1, 2, 3):   # a full re-run re-runs route too: the rerun labels never carry an attempt
            with self.subTest(attempt=attempt):
                got, _ = self.rerun(cfg, pc=beacon(2), attempt=attempt)
                self.assertEqual(got, {'actors': list(GEN['trusted']['actors']), 'pool': 'proj-pc',
                                       'labels': {k: GEN_PC[1].format(k) for k in ('plugins', 'engine', 'docs')}})
        for attempt in (2, 3):   # what the README's runs-on asks for on attempt N
            with self.subTest(attempt=attempt):
                ask = [got['pool'], got['labels']['engine'] + f'-a{attempt}']
                self.assertEqual(ff.fleet_job(cfg, ask)[1:], ('engine', attempt))
        self.assertIsNone(ff.fleet_job(cfg, [got['pool'], got['labels']['engine']]))   # never without an attempt
        got, _ = self.rerun(GEN, pc=beacon(2))   # no reruns: re-runs take fallback
        self.assertEqual(got, {})

    def test_a_full_pool_still_takes_reruns_a_missing_or_stale_heartbeat_does_not(self):
        cfg = {**copy.deepcopy(GEN), 'reruns': 'pc'}
        got, _ = self.rerun(cfg, pc=beacon(0))   # full now: the re-run waits for a slot (the sweep bounds the wait)
        self.assertEqual(got['pool'], 'proj-pc')
        cases = {'no heartbeat': None, 'a stale heartbeat': beacon(2, at=T0 - 3600), 'a garbled heartbeat': '{'}
        for name, pc in cases.items():
            with self.subTest(name):
                got, log = self.rerun(cfg, pc=pc)
                self.assertEqual(got, {})
                self.assertIn('re-runs of failed jobs take the fallback, not pool pc', log)

    def test_reruns_only_for_trusted_runs_kinds_the_pool_takes_and_jobs_that_do_not_avoid_it(self):
        cfg = {**copy.deepcopy(GEN_HOSTED), 'reruns': 'pc'}
        cases = {
            'a pull request from another repository': dict(e=env(**PR_ENV), event=pr(head='someone/fork')),
            'an untrusted actor': dict(e=env(GITHUB_ACTOR='someone', GITHUB_TRIGGERING_ACTOR='someone')),
            'github mode': dict(mode='github'),
            'a ready pull request (pc does not take ready)': dict(e=env(**PR_ENV), event=draft(False)),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                got, _ = self.rerun(cfg, pc=beacon(2), **kw)
                self.assertEqual(got, {})
        got, _ = self.rerun(cfg, pc=beacon(2), gates={'docs': 'false'})   # a job this change skips gets none
        self.assertEqual(sorted(got['labels']), ['engine', 'plugins'])
        cfg['jobs'][0]['avoid'] = {'pc': ['push']}
        got, _ = self.rerun(cfg, pc=beacon(2))
        self.assertEqual(sorted(got['labels']), ['docs', 'engine'])
        got, _ = self.rerun(cfg, pc=beacon(2), e=env(**PR_ENV), event=draft(True))   # avoid says push only
        self.assertIn('plugins', got['labels'])
        for job in cfg['jobs']:
            job['avoid'] = {'pc': ['push']}
        got, _ = self.rerun(cfg, pc=beacon(2))
        self.assertEqual(got, {})

    def test_reruns_must_name_a_dispatcher_pool(self):
        for name in ('build', 'desk', '', None):
            with self.subTest(name=name):
                problems = ff.check_config({**GEN, 'reruns': name})
                self.assertTrue(any('reruns' in p for p in problems), problems)

    def test_pool_by_draft_state(self):
        _, out, _ = self.route(pc=beacon(2), e=env(**PR_ENV), event=draft(True))
        self.assertEqual(out['plugins'][0], 'proj-pc')
        _, out, log = self.route(pc=beacon(2), e=env(**PR_ENV), event=draft(False))
        self.assertEqual(set(map(tuple, out.values())), {('self-hosted', 'proj-ready')})
        self.assertIn('pool pc: does not take ready runs', log)
        _, out, _ = self.route(pc=beacon(2), e=env(**PR_ENV), event=pr())   # no draft field: ready
        self.assertEqual(set(map(tuple, out.values())), {('self-hosted', 'proj-ready')})

    def test_an_unreachable_pc_is_red_and_falls_back_to_the_always_on_pool(self):
        """Old bug 1280 (OldBugs): an expired or revoked dispatcher token stops its heartbeat; that must never be silent."""
        for name, value in {'stale': beacon(2, at=T0 - 181), 'garbled': '{"at": '}.items():
            with self.subTest(name):
                _, out, log = self.route(pc=value)
                self.assertEqual(set(map(tuple, out.values())), {('self-hosted', 'proj-build')})
                self.assertRegex(log, r'::error::fork-fleet: pool pc: no free slot counted: .*valid token')
        _, _, log = self.route(CFG, pc=None, e=env(**{POOLS[FIRST]['beacon']: beacon(1, at=T0 - 10_000)}))
        self.assertIn(f'::error::fork-fleet: pool {FIRST}', log)   # the fork's own auto mode: red too, then hosted

    def test_a_dispatcher_whose_token_is_refused_writes_no_heartbeat_and_route_turns_red(self):
        """Old bug 1280 end to end: the dispatcher's pass stops on the 401, so its heartbeat ages and route says so."""
        gh = FakeGitHub()
        gh.trouble.append((r'GET actions/runs\?status=\w+', http_error(401)))
        fake = FakeLauncher(WAITING)
        with self.assertRaises(urllib.error.HTTPError):
            quiet(ff.dispatch_pass, CFG, gh, {WAITING: ff.Host(POOLS[WAITING], run=fake.run)}, ff.new_state(),
                  now=lambda: T0)
        self.assertEqual(gh.variables, {})
        _, _, log = self.route(CFG, mode='fleet', e=env(**{POOLS[WAITING]['beacon']: beacon(2, at=T0 - 600)}))
        self.assertIn(f'::error::fork-fleet: pool {WAITING}', log)

    def test_github_mode_without_hosted_runners_is_red_and_fleet(self):
        mode, out, log = self.route(mode='github', pc=beacon(1))
        self.assertEqual(mode, 'fleet')
        self.assertIn('::error::', log)
        self.assertEqual(out['engine'], ['self-hosted', 'proj-build'])

    def test_a_pull_request_from_another_repository_never_gets_a_self_hosted_runner(self):
        """head.repo != base.repo: GitHub-hosted in every mode, whatever the heartbeats say, never a skip (a skipped
        required check counts as passed). With "hosted": false there is no runner for it: route fails red."""
        fresh = {p['beacon']: beacon(5) for p in CFG['pools']}
        fresh['PROJ_BEACON_PC'] = beacon(5)
        events = {'fork head': pr(head='someone/t3code'), 'other base': pr(base='someone/t3code'),
                  'fork draft': draft(True, head='someone/t3code'), 'no payload': None}
        for cfg in (CFG, GEN_HOSTED, GEN):
            for mode in ff.MODES:
                for name, event in events.items():
                    with self.subTest(cfg=cfg['hosted'], mode=mode, event=name):
                        if cfg['hosted'] is False:
                            with self.assertRaisesRegex(ValueError, 'another repository.*no job of it can run'):
                                self.route(cfg, mode, e=env(**PR_ENV, **fresh), event=event)
                            continue
                        _, out, fallback, _ = self.route(cfg, mode, e=env(**PR_ENV, **fresh), event=event,
                                                         fallback=True)
                        self.assertEqual(set(out.values()) | {fallback}, {cfg['hosted']})

    def test_every_label_put_out_is_one_something_serves(self):
        """A static pool's runs_on, or a dispatcher pool's label with a run label it parses back: never ubuntu-latest
        or a label nothing serves, for jobs that run and jobs whose change gate is off (they only print a skip)."""
        static = [tuple(p['runs_on']) for p in GEN['pools'] if p.get('static')]
        for mode in ff.MODES:
            for kind, (e, event) in {'push': (env(), PUSH), 'draft': (env(**PR_ENV), draft(True)),
                                     'ready': (env(**PR_ENV), draft(False))}.items():
                for pc in (None, beacon(0), beacon(1), beacon(9), beacon(9, at=T0 - 999)):
                    for gates in (None, {'docs': 'false'}, {'docs': 'true'}):
                        with self.subTest(mode=mode, kind=kind, pc=pc, gates=gates):
                            _, out, fallback, _ = self.route(mode=mode, pc=pc, e=e, event=event, attempt=2,
                                                             gates=gates, fallback=True)
                            self.assertIn(tuple(fallback), static)
                            for key, got in out.items():
                                self.assertIsInstance(got, list)
                                if tuple(got) not in static:
                                    self.assertEqual(ff.fleet_job(GEN, got)[1:], (key, 2))

    def test_hosted_never_names_a_self_hosted_pool_or_retired_label(self):
        """Lens #53 security, major 1: untrusted runs go to `hosted`, so it must be a GitHub-hosted label. The config check
        refuses it, and route checks it again (a config handed to it need not have passed load)."""
        for cfg in (GEN_HOSTED, CFG):
            bad = ['self-hosted', 'linux', 'x64'] + [p['label'] for p in ff.dispatched(cfg)] + \
                [p['label'] + '-plugins-' + NONCE for p in ff.dispatched(cfg)] + \
                [x for p in cfg['pools'] if p.get('static') for x in p['runs_on']] + cfg.get('retired_labels', [])
            for label in bad:
                with self.subTest(repository=cfg['hosted'], hosted=label):
                    wrong = dict(cfg, hosted=label)
                    self.assertTrue(any('hosted' in p for p in ff.check_config(wrong)), ff.check_config(wrong))
                    with self.assertRaisesRegex(ValueError, 'not a GitHub-hosted label'):
                        quiet(ff.route, wrong, env(**PR_ENV), pr(head='someone/t3code'), 'auto', None)
        self.assertEqual(ff.check_config(GEN_HOSTED), [])

    def test_static_pools_serve_a_private_repository_only(self):
        """Lens #53 security, major 2: a static runner has no job-started hook, so a workflow a pull request changed
        could name its labels. The config must say the repository is private, and route uses no static pool unless the
        event says so too (unknown refuses)."""
        public = dict(GEN)
        public.pop('private')
        for cfg in (public, dict(GEN, private=False), dict(GEN_HOSTED, private=False)):
            self.assertTrue(any('private' in p for p in ff.check_config(cfg)), ff.check_config(cfg))
        static = {x for p in GEN['pools'] if p.get('static') for x in p['runs_on']} - ff.GENERIC
        for name, repository in {'public': {'full_name': REPO, 'private': False}, 'not said': {'full_name': REPO},
                                 'a string': {'full_name': REPO, 'private': 'true'}}.items():
            for kind, (e, event) in {'push': (env(), {'repository': repository}),
                                     'ready': (env(**PR_ENV), dict(draft(False), repository=repository))}.items():
                for mode in ff.MODES:
                    with self.subTest(name, kind=kind, mode=mode):
                        with self.assertRaisesRegex(ValueError, 'no runner may take'):
                            self.route(GEN, mode, pc=beacon(2), e=e, event=event, own=False)
                        _, out, fallback, log = self.route(GEN_HOSTED, mode, pc=beacon(2), e=e, event=event,
                                                           own=False, fallback=True)
                        put = {x for v in [*out.values(), fallback] for x in ([v] if isinstance(v, str) else v)}
                        self.assertFalse(put & static, out)
                        self.assertIn('::error::fork-fleet: no static pool is used', log)

    def test_private_must_be_a_boolean(self):
        """Issue #63: "private" is true or false, never text, null or a number. The fork's own config has no static
        pool, so only the type check can refuse it there; GEN's static pools need "private": true besides."""
        wrong = 'private must be true or false'
        for value in ('true', 'false', '', None, 1, 0, [], {}):
            with self.subTest(private=value):
                self.assertEqual(ff.check_config(dict(CFG, private=value)), [wrong])
                self.assertIn(wrong, ff.check_config(dict(GEN, private=value)))
        unsynced = {k: v for k, v in CFG.items() if k != 'upstream_sync'}   # #1626: no sync on a private repository
        for value in (True, False):
            with self.subTest(private=value):
                self.assertEqual(ff.check_config(dict(unsynced, private=value)), [])
                self.assertNotIn(wrong, ff.check_config(dict(GEN, private=value)))
        self.assertEqual(ff.check_config(GEN), [])

    def test_the_waiting_static_pool_is_the_always_on_one_in_any_order(self):
        """Issue #64: of two static pools of one kind, the one that waits is where a job whose gate is off, every job of
        an untrusted run, and the fallback go; never the first one listed."""
        spare = {'name': 'spare', 'static': True, 'runs_on': ['self-hosted', 'proj-spare'], 'slots': 1,
                 'waits': False, 'takes': ['push', 'draft']}
        for where in (1, 2):   # before the build pool, which waits for pushes, and after it
            cfg = copy.deepcopy(GEN)
            cfg['pools'].insert(where, spare)
            with self.subTest(spare_at=where):
                self.assertEqual(ff.check_config(cfg), [])
                self.assertEqual(ff.always_on(cfg, 'push', None)['name'], 'build')
                for mode in ff.MODES:
                    _, out, fallback, _ = self.route(cfg, mode, pc=beacon(0), gates={'docs': 'false'}, fallback=True)
                    self.assertEqual((out['docs'], fallback), (BUILD, BUILD), mode)
                    _, out, fallback, _ = self.route(cfg, mode, pc=beacon(2), e=env(GITHUB_TRIGGERING_ACTOR='someone'),
                                                     fallback=True)
                    self.assertEqual(set(map(tuple, out.values())) | {tuple(fallback)}, {tuple(BUILD)}, mode)

    def test_a_static_label_is_never_a_dispatcher_or_retired_label(self):
        """Lens #53 security minor and correctness minor: a static runner with a dispatcher pool's label is a rival of
        every one-job runner (the dispatcher never starts one) and may be given a job its gate kills."""
        for label in ('proj-pc', 'proj-pc-plugins-' + NONCE + '-a1', 'proj-old'):
            with self.subTest(label):
                bad = copy.deepcopy(GEN)
                bad['pools'][1]['runs_on'] = ['self-hosted', label]
                self.assertTrue(any('runs_on names a dispatcher' in p for p in ff.check_config(bad)),
                                ff.check_config(bad))

    def test_without_hosted_runners_nothing_goes_to_ubuntu_latest(self):
        """Lens #53 correctness, major 1: with "hosted": false, a job whose change gate is off, a run where no routed
        job runs, a manual or scheduled run, a dependency bot's pull request and an untrusted re-run all go to the
        always-on pool of their kind; a run that may hold another repository's code is red (never skipped, never
        self-hosted)."""
        off = {'docs': 'false'}
        nothing = copy.deepcopy(GEN)
        nothing['jobs'] = [dict(j, gates=['docs']) for j in GEN['jobs']]
        bot = 'dependabot[bot]'
        same = {
            'gate off': (GEN, env(), PUSH, BUILD),
            'gate off, ready pull request': (GEN, env(**PR_ENV), draft(False), READY),
            'no routed job runs': (nothing, env(), PUSH, BUILD),
            'manual': (GEN, env(GITHUB_EVENT_NAME='workflow_dispatch'), PUSH, BUILD),
            'scheduled': (GEN, env(GITHUB_EVENT_NAME='schedule'), PUSH, BUILD),
            'dependency bot': (GEN, env(**PR_ENV, GITHUB_ACTOR=bot, GITHUB_TRIGGERING_ACTOR=bot), pr(user=bot), READY),
            'untrusted re-run': (GEN, env(GITHUB_TRIGGERING_ACTOR='someone'), PUSH, BUILD),
            'another workflow': (GEN, env(GITHUB_WORKFLOW_REF=f'{REPO}/.github/workflows/x.yml@refs/heads/main'),
                                 PUSH, BUILD),
            'own pull_request_target': (GEN, env(GITHUB_EVENT_NAME='pull_request_target'), draft(True), BUILD),
        }
        for name, (cfg, e, event, home) in same.items():
            for mode in ff.MODES:
                with self.subTest(name, mode=mode):
                    _, out, fallback, log = self.route(cfg, mode, pc=beacon(0), e=e, event=event, gates=off,
                                                       fallback=True)
                    self.assertEqual(out['docs'], home)
                    self.assertEqual(fallback, home)
                    self.assertNotIn('ubuntu', json.dumps(out))
        _, _, log = self.route(GEN, e=env(GITHUB_EVENT_NAME='schedule'))
        self.assertIn('pool build (always there) for every job: a \'schedule\' event (only trusted runs may use the '
                      'fleet; a run of this repository', log)
        foreign = {
            'fork pull request': (env(**PR_ENV), pr(head='someone/t3code')),
            'fork pull_request_target': (env(GITHUB_EVENT_NAME='pull_request_target'), pr(head='someone/t3code')),
            'workflow_run': (env(GITHUB_EVENT_NAME='workflow_run'), PUSH),
            'issue_comment': (env(GITHUB_EVENT_NAME='issue_comment'), PUSH),
            'another repository': (env(GITHUB_REPOSITORY='someone/t3code'), PUSH),
            'a push event of another repository': (env(), {'repository': {'full_name': 'someone/t3code',
                                                                           'private': True}}),
        }
        for name, (e, event) in foreign.items():
            with self.subTest(name):
                event = event if 'repository' in event else private(event)
                with self.assertRaisesRegex(ValueError, 'another repository'):
                    self.route(GEN, pc=beacon(2), e=e, event=event, gates=off, own=False)
                _, out, fallback, _ = self.route(GEN_HOSTED, pc=beacon(2), e=e, event=event, gates=off, own=False,
                                                 fallback=True)
                self.assertEqual(set(out.values()) | {fallback}, {'ubuntu-24.04'})

    def test_hosted_false_needs_a_static_pool_for_each_kind_and_no_upstream_sync(self):
        no_ready = copy.deepcopy(GEN)
        no_ready['pools'][2] = {'name': 'ready', 'label': 'proj-ready', 'slots': 1, 'beacon': 'PROJ_BEACON_READY',
                                'launch': ['launch'], 'waits': True, 'takes': ['ready']}
        self.assertTrue(any('static pool must take ready' in p for p in ff.check_config(no_ready)))
        self.assertEqual(ff.check_config(dict(no_ready, hosted='ubuntu-24.04')), [])
        self.assertTrue(any('upstream_sync needs a hosted' in p for p in
                            ff.check_config(dict(GEN, upstream_sync={'tag_prefix': 'synced/'}))))

    def test_upstream_sync_is_refused_on_a_private_repository(self):
        """#1626: the sync check reads the tags anonymously, which a private repository refuses (every push run would
        be refused with "cannot be told"). An old config with both now fails its load with this reason."""
        sync = {'upstream_sync': {'tag_prefix': 'synced/'}}
        why = 'upstream_sync cannot go with "private": true'
        for name, cfg, refused in (('private', dict(GEN_HOSTED, **sync), True),
                                   ('public', dict(GEN_HOSTED, **sync, private=False, pools=GEN['pools'][:1]), False),
                                   ('not said', dict(CFG, **sync), False),
                                   ('private, no sync', GEN_HOSTED, False)):
            with self.subTest(name):
                self.assertEqual(any(why in p for p in ff.check_config(cfg)), refused, ff.check_config(cfg))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'fleet.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(dict(GEN_HOSTED, **sync), f)
            with self.assertRaisesRegex(ValueError, 'anonymously'):
                ff.load(path)

    def test_a_re_run_of_failed_jobs_falls_back_to_a_runner_that_exists(self):
        """Lens #53 correctness major 2 / security minor: a re-run of failed jobs does not re-run route, and a run label
        serves one attempt. The fallback output, for a job of another attempt, is never a dispatcher pool's label: the
        always-on pool for a run of this repository, GitHub-hosted for the fork's own config (it has none)."""
        with tempfile.TemporaryDirectory() as d:
            cases = {'GEN': (GEN, private(PUSH), BUILD), 'GEN ready': (GEN, private(draft(False)), READY),
                     'the fork': (CFG, PUSH, HOSTED), 'GEN hosted': (GEN_HOSTED, private(PUSH), BUILD)}
            for name, (cfg, event, want) in cases.items():
                with self.subTest(name):
                    out, path = os.path.join(d, name), os.path.join(d, 'event')
                    with open(path, 'w') as f:
                        json.dump(event, f)
                    e = env(**({} if 'pull_request' not in event else PR_ENV), GITHUB_OUTPUT=out, GITHUB_EVENT_PATH=path,
                            FLEET_MODE='fleet', PROJ_BEACON_PC=beacon(2, at=int(ff.time.time())))
                    quiet(ff.cmd_route, cfg, e, True)
                    with open(out) as f:
                        got = dict(line.split('=', 1) for line in f.read().splitlines())
                    self.assertEqual(json.loads(got['fallback']), want)
                    self.assertIsNone(ff.fleet_job(cfg, want if isinstance(want, list) else [want]))

    def test_with_attempt_the_run_label_is_complete_and_without_it_the_fork_wiring_adds_it(self):
        _, out, _ = self.route(pc=beacon(1), attempt=3)
        self.assertEqual(out['plugins'][1], GEN_PC[1].format('plugins') + '-a3')
        self.assertEqual(ff.fleet_job(GEN, out['plugins'])[1:], ('plugins', 3))
        _, out, _ = self.route(pc=beacon(1))
        self.assertIsNone(ff.fleet_job(GEN, out['plugins']))

    def test_the_dispatcher_and_its_default_pools_leave_static_pools_alone(self):
        self.assertIsNone(ff.fleet_job(GEN, ['self-hosted', 'proj-build']))
        self.assertEqual([p['name'] for p in ff.dispatched(GEN)], ['pc'])
        with self.assertRaisesRegex(ValueError, 'no pool build with a dispatcher'):
            ff.cmd_dispatch(GEN, ff.argparse.Namespace(pool=['build'], token_file='/nonexistent', lock_dir='/nonexistent',
                                                       once=True))

    def test_no_upstream_sync_means_no_sync_check(self):
        cfg = copy.deepcopy(GEN)
        self.assertIsNone(ff.made_by_the_sync(cfg, 'not a sha'))
        cfg['upstream_sync'] = {'tag_prefix': 'synced/'}
        self.assertIn('not a full sha', ff.made_by_the_sync(cfg, 'not a sha'))

    def test_a_job_queued_on_a_retired_or_static_label_is_still_the_sweeps(self):
        """A run routed before a pool's label changed queues on the old label: the watch and sweep keep handling it."""
        for got in (['proj-old', 'proj-old-x'], ['self-hosted', 'proj-build']):
            self.assertTrue(ff.is_fleet(GEN, {'labels': got}))
        self.assertFalse(ff.is_fleet(GEN, {'labels': ['self-hosted']}))
        gh = FakeGitHub()
        gh.add(a_run(status='in_progress'), a_job(11, ['proj-old', 'proj-old-lint']))
        gh.branches['main'] = SHA
        waits = []

        def sleep(s):   # the fake run never ends: a sweep that waits for it (auto mode) fails here, never hangs
            waits.append(s)
            if len(waits) > 50:
                raise AssertionError('the sweep waits for the cancelled run: it took the setting as auto')
        _, log = quiet(ff.sweep, GEN, {}, gh, now=lambda: T0 + GEN['fleet_stuck_seconds'], sleep=sleep)
        self.assertEqual([p for _, p in gh.writes()], ['actions/runs/5/cancel'])
        self.assertIn('::error::', log)

    def run_script(self, config, extra=()):
        """The script as the action runs it: no token, no gh config, a broken or missing config."""
        with tempfile.TemporaryDirectory() as d:
            out, event = os.path.join(d, 'out'), os.path.join(d, 'event')
            with open(event, 'w') as f:
                json.dump(private(PUSH), f)
            e = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'GH_CONFIG_DIR': d, 'GITHUB_OUTPUT': out,
                 'GITHUB_EVENT_PATH': event, **env()}
            got = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'fork-fleet.py'), '--config', config,
                                  'route', *extra], env=e, capture_output=True, text=True, timeout=60)
            written = ''
            if os.path.exists(out):
                with open(out, encoding='utf-8') as f:
                    written = f.read()
        return got, written

    def test_a_missing_or_broken_config_fails_red_and_puts_out_nothing(self):
        """The caller's runs-on then falls back: the always-on pool only for a push or a pull request of this
        repository (fleet-route's README), otherwise GitHub-hosted."""
        with tempfile.TemporaryDirectory() as d:
            broken = os.path.join(d, 'fleet.json')
            with open(broken, 'w') as f:
                json.dump(dict(GEN, hosted=True), f)
            for config in (os.path.join(d, 'missing.json'), broken):
                with self.subTest(config):
                    got, written = self.run_script(config)
                    self.assertEqual(got.returncode, 1)
                    self.assertIn('::error::fork-fleet:', got.stdout)
                    self.assertEqual(written, '')
            good = os.path.join(d, 'good.json')
            with open(good, 'w') as f:
                json.dump(GEN, f)
            got, written = self.run_script(good, ['--with-attempt'])
            self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
            self.assertIn('runners={"plugins":["self-hosted","proj-build"]', written)


SKIPS = frozenset({'skip', 'skipIf', 'skipUnless'})   # unittest's skip decorators, by the name they are called by
SKIP_TEST = 'SkipTest'   # what they raise: a decorator whose wrapper raises it skips the same way
SKIP_CALL = 'skipTest'   # TestCase's own: a decorator whose wrapper calls x.skipTest() skips the same way


def skip_misuse(source, name='<test file>'):
    """Every skip decorator (issue #408 item 6, issue #584 item 1) in source that is not on a test class or a test
    method, as 'line: what'. A skip on anything else (a helper function or method, setUp, a nested or `if`-guarded
    helper, a mixin class that is no TestCase) turns into a skip for every test that calls or inherits it, as
    walls_probe's "not as root" did to the root tests. Applied without `@` (`probe = unittest.skip("x")(probe)`) it is
    the same, so that is found too, on a function or class of this file.
    What a skip is, found to a fixpoint: `unittest.skip`/`skipIf`/`skipUnless` (also through `import unittest as u`,
    and `getattr(unittest, "skipIf")`), a name imported from unittest under its own name or another, a name or
    attribute assigned from a skip (`x = unittest.skipIf(..)`, `self.x = ...`, `x = partial(unittest.skip, ...)`: only
    the outermost target, so `self` is never one), and a decorator factory: a function whose body calls or returns a
    skip, raises unittest.SkipTest or calls `.skipTest(` on anything (`self.skipTest`, `args[0].skipTest`: a wrapper that
    skips its caller; issue #613). A body that only names a word `skip` (a local `skip = 0`, `opts.skip`) is no
    factory. A test method or helper that calls self.skipTest is one too, but only a skip where it decorates.
    A test class is a class with a base named *TestCase, a test class of this file, or a class from another module (as
    `fx.Case`: this file cannot tell, so it is taken as one); a mixin is a class with no base, `object`, or mixins of
    this file only. A test method is a `test*` function in a class's body (also under an `if` or `try` there; a
    mixin's test methods are tests of every class that takes it).
    Known misses (a lint, not a proof): pytest marks, and a skip reached in ways this file cannot see (a skip
    imported from a helper module). Every *.test.py of the repository is checked, upstream's scripts/ ones too, so an
    upstream sync can turn this red. Raises SyntaxError on a file that does not parse: a test file the check cannot
    read is not a pass."""
    tree = ast.parse(source, name)
    nodes = list(ast.walk(tree))
    parent = {c: n for n in nodes for c in ast.iter_child_nodes(n)}

    def tokens(node):
        """What node refers to that could be a skip: ('n', name) and ('a', attribute, the name it hangs on or '')."""
        found = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Name):
                found.add(('n', n.id))
            elif isinstance(n, ast.Attribute):
                found.add(('a', n.attr, n.value.id if isinstance(n.value, ast.Name) else ''))
            elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'getattr'
                  and len(n.args) >= 2 and isinstance(n.args[0], ast.Name) and isinstance(n.args[1], ast.Constant)
                  and isinstance(n.args[1].value, str)):
                found.add(('a', n.args[1].value, n.args[0].id))
        return frozenset(found)

    def last(node):
        while isinstance(node, (ast.Subscript, ast.Call)):
            node = node.value if isinstance(node, ast.Subscript) else node.func
        return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ''

    modules, names, attrs = {'unittest'}, set(), set()   # unittest's names here; skip names; skip attributes
    for n in nodes:
        if isinstance(n, ast.Import):
            modules |= {a.asname for a in n.names if a.name == 'unittest' and a.asname}
        elif isinstance(n, ast.ImportFrom) and n.module == 'unittest':
            names |= {a.asname or a.name for a in n.names if a.name in SKIPS | {SKIP_TEST}}

    def skips(found):
        return any(t[1] in names if t[0] == 'n' else
                   t[1] in attrs or t[1] in SKIPS | {SKIP_TEST} and t[2] in modules for t in found)

    def outermost(target):
        if isinstance(target, (ast.Tuple, ast.List)):
            for t in target.elts:
                yield from outermost(t)
        elif isinstance(target, ast.Name):
            yield 'n', target.id
        elif isinstance(target, ast.Attribute):
            yield 'a', target.attr
    assigns = [(tokens(n.value), [t for x in (n.targets if isinstance(n, ast.Assign) else [n.target])
                                  for t in outermost(x)])
               for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None]
    functions = {}   # a function's name: what its body (nested functions too) calls, returns or raises

    def body_of(node, inside):
        """One walk of the tree: each call, return and raise counts for every function it is inside."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for x in [*node.decorator_list, node.args, *([node.returns] if node.returns else [])]:
                body_of(x, inside)
            inside = (*inside, node.name)
            functions.setdefault(node.name, set())
            for x in node.body:
                body_of(x, inside)
            return
        if inside:
            what = (node.func if isinstance(node, ast.Call) else node.value if isinstance(node, ast.Return)
                    else node.exc if isinstance(node, ast.Raise) else None)
            if what is not None:
                found = tokens(what)
                for f in inside:
                    functions[f] |= found
        for x in ast.iter_child_nodes(node):
            body_of(x, inside)
    body_of(tree, ())
    local = {n.name for n in nodes if isinstance(n, ast.ClassDef)}
    classes = [n for n in nodes if isinstance(n, ast.ClassDef)]
    cases, size = set(), -1
    while size != len(names) + len(attrs) + len(cases):
        size = len(names) + len(attrs) + len(cases)
        for found, targets in assigns:
            if skips(found):
                names |= {x for k, x in targets if k == 'n'}
                attrs |= {x for k, x in targets if k == 'a'}
        names |= {f for f, found in functions.items()
                  if skips(found) or any(t[0] == 'a' and t[1] == SKIP_CALL for t in found)}
        cases |= {n.name for n in classes if any(last(b).endswith('TestCase') or last(b) in cases
                                                 or not (isinstance(b, ast.Name) and b.id in {*local, 'object'})
                                                 for b in n.bases)}

    def owner(n):
        up = parent.get(n)
        while isinstance(up, (ast.If, ast.Try, ast.ExceptHandler, ast.With)) or type(up).__name__ == 'TryStar':
            up = parent.get(up)
        return up

    def misplaced(n):
        """Why a skip on definition n is wrong, or None when n is a test class or a test method."""
        if isinstance(n, ast.ClassDef):
            return None if n.name in cases else f'class {n.name} (no TestCase: every class that takes it is skipped)'
        if isinstance(owner(n), ast.ClassDef) and n.name.startswith('test'):
            return None
        return f'{n.name} (no test method: every test that calls it is skipped)'
    defs = {}
    for n in nodes:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs.setdefault(n.name, n)
    bad = []
    for n in nodes:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if any(skips(tokens(d)) for d in n.decorator_list) and misplaced(n):
                bad.append(f'{n.lineno}: {misplaced(n)}')
        elif (isinstance(n, ast.Call) and len(n.args) == 1 and not n.keywords and isinstance(n.args[0], ast.Name)
              and n.args[0].id in defs and skips(tokens(n.func)) and misplaced(defs[n.args[0].id])):
            bad.append(f'{n.lineno}: {misplaced(defs[n.args[0].id])}')   # a skip applied without @
    return sorted(set(bad), key=lambda x: int(x.split(':')[0]))


def fork_test_files(repo):
    """Every *.test.py of the repository (the fork's scripts, kits and CI actions, and scripts/), outside .git,
    node_modules and every other hidden folder but .github."""
    found = []
    for top, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d != 'node_modules' and (d == '.github' or not d.startswith('.')))
        found += [os.path.join(top, f) for f in sorted(files) if f.endswith('.test.py')]
    return found


class TestFiles(unittest.TestCase):
    def test_no_skip_decorator_on_a_helper(self):
        """Issue #408 item 6: a unittest skip decorator on a helper (walls_probe had LauncherAsRoot's opposite, "not
        as root") turns every call of it into a skip, so a root test that calls it never ran, and the class it was
        meant for (Launcher) lost its guard. Skips go on test classes and test methods only (skip_misuse), in every
        Python test file of the repository (issue #584 item 1: fork-ci/ and scripts/ too)."""
        repo = os.path.dirname(os.path.dirname(HERE))
        files = fork_test_files(repo)
        rel = {os.path.relpath(f, repo) for f in files}
        # the fork's own: always there (CI's sparse checkout has fork-ci/ and fork-kit/), so a checkout that drops
        # one fails here rather than checking fewer files; upstream's scripts/ file only while upstream keeps it
        for must in (os.path.relpath(os.path.abspath(__file__), repo), 'fork-kit/desk/tests/install.test.py',
                     'fork-ci/actions/pinned/pinned.test.py'):
            self.assertIn(must, rel)
        upstream = 'scripts/seed-issue-21397.test.py'
        self.assertEqual(upstream in rel, os.path.exists(os.path.join(repo, upstream)))
        bad = []
        for path in files:
            with open(path, encoding='utf-8') as f:
                bad += [f'{os.path.relpath(path, repo)}:{x}' for x in skip_misuse(f.read(), path)]
        self.assertEqual(bad, [])

    def test_remove_tree_deletes_deep_trees_and_never_hides_errors(self):
        """Cleanup deletes a 1500-deep tree past PATH_MAX and Python's recursion limit (as a failed prune test leaves),
        never follows links, ignores an already-gone root, and raises on a real delete error."""
        base = tempfile.mkdtemp(prefix='fork-fleet-cleanup-')
        self.addCleanup(remove_tree, base)
        target = os.path.join(base, 'outside')
        with open(target, 'w') as f:
            f.write('keep\n')
        victim = os.path.join(base, 'victim')
        os.makedirs(os.path.join(victim, 'var/runners/fleet-vm-t3code-11/home'))
        deep_tree(os.path.join(victim, 'var/runners/fleet-vm-t3code-11/home'))
        os.symlink(target, os.path.join(victim, 'link'))
        remove_tree(victim)
        self.assertFalse(os.path.lexists(victim))
        self.assertTrue(os.path.isfile(target))
        remove_tree(victim)   # already gone: clean no-op
        if os.geteuid() != 0:
            locked = os.path.join(base, 'locked')
            os.makedirs(locked)
            open(os.path.join(locked, 'f'), 'w').close()
            os.chmod(locked, 0o500)
            try:
                with self.assertRaises(PermissionError):
                    remove_tree(locked)
            finally:
                os.chmod(locked, 0o700)
            remove_tree(locked)
            self.assertFalse(os.path.lexists(locked))


class SkipMisuse(unittest.TestCase):
    """skip_misuse on each form issue #584 item 1 names (the #579 lenses), and on the forms it must leave alone."""
    HEAD = 'import functools, os, unittest\nfrom unittest import TestCase\n'

    def misuse(self, body):
        return [x.split(' ', 2)[1] for x in skip_misuse(self.HEAD + textwrap.dedent(body))]

    def test_each_form_of_a_skipped_helper_is_found(self):
        forms = {
            'module helper': ('@unittest.skipUnless(os.geteuid() != 0, "x")\ndef probe(): pass\n', ['probe']),
            'async helper': ('@unittest.skipIf(True, "x")\nasync def probe(): pass\n', ['probe']),
            'bare import': ('from unittest import skipUnless\n@skipUnless(True, "x")\ndef probe(): pass\n',
                            ['probe']),
            'import alias': ('from unittest import skipIf as only\n@only(True, "x")\ndef probe(): pass\n', ['probe']),
            'assigned alias': ('only_user = unittest.skipUnless(os.geteuid() != 0, "x")\n@only_user\n'
                               'def probe(): pass\n', ['probe']),
            'alias of an alias': ('a = unittest.skip("x")\nb = a\n@b\ndef probe(): pass\n', ['probe']),
            'partial alias': ('only = functools.partial(unittest.skipIf, True)\n@only("x")\ndef probe(): pass\n',
                              ['probe']),
            'decorator factory': ('def only_root(f):\n    return unittest.skipUnless(True, "x")(f)\n'
                                  '@only_root\ndef probe(): pass\n', ['probe']),
            'helper method': ('class T(unittest.TestCase):\n    @unittest.skipIf(True, "x")\n'
                              '    def probe_helper(self): pass\n    def test_a(self): self.probe_helper()\n',
                              ['probe_helper']),
            'setUp': ('class T(TestCase):\n    @unittest.skip("x")\n    def setUp(self): pass\n', ['setUp']),
            'nested helper': ('def outer():\n    @unittest.skip("x")\n    def probe(): pass\n    return probe\n',
                              ['probe']),
            'helper under if': ('if os.name == "posix":\n    @unittest.skip("x")\n    def probe(): pass\n',
                                ['probe']),
            'test function outside a class': ('@unittest.skip("x")\ndef test_alone(): pass\n', ['test_alone']),
            'test function nested in a test': ('class T(TestCase):\n    def test_a(self):\n'
                                               '        @unittest.skip("x")\n        def test_b(): pass\n',
                                               ['test_b']),
            'mixin class': ('@unittest.skipUnless(True, "x")\nclass Mixin:\n    def test_a(self): pass\n'
                            'class T(Mixin, unittest.TestCase): pass\n', ['class']),
            'alias on a mixin': ('only = unittest.skip("x")\n@only\nclass Mixin(object): pass\n', ['class']),
            'mixin of a mixin': ('class A: pass\n@unittest.skip("x")\nclass B(A): pass\n', ['class']),
            # the #597 lenses
            'applied without @': ('def probe(): pass\nprobe = unittest.skip("x")(probe)\n', ['probe']),
            'alias applied without @': ('only = unittest.skip("x")\nclass Mixin: pass\nMixin = only(Mixin)\n',
                                        ['class']),
            'wrapper that raises SkipTest': ('def only_root(f):\n    @functools.wraps(f)\n    def inner(*a):\n'
                                             '        raise unittest.SkipTest("not root")\n    return inner\n'
                                             '@only_root\ndef probe(): pass\n', ['probe']),
            'getattr': ('@getattr(unittest, "skipIf")(True, "x")\ndef probe(): pass\n', ['probe']),
            'module alias': ('import unittest as ut\n@ut.skip("x")\ndef probe(): pass\n', ['probe']),
            'attribute alias': ('class T(TestCase):\n    only = unittest.skip("x")\n'
                                '    @only\n    def probe(self): pass\n', ['probe']),
            # issue #613 (the #597 round-2 lenses): a wrapper that calls the test's own skipTest
            'wrapper that calls self.skipTest': ('def only_root(f):\n    @functools.wraps(f)\n'
                                                 '    def inner(self, *a):\n        self.skipTest("not root")\n'
                                                 '    return inner\nclass T(TestCase):\n    @only_root\n'
                                                 '    def probe(self): pass\n', ['probe']),
            'wrapper that calls it on an argument': ('def only_root(f):\n    def inner(*a):\n'
                                                     '        a[0].skipTest("not root")\n    return inner\n'
                                                     '@only_root\ndef probe(t): pass\n', ['probe']),
        }
        for form, (body, want) in forms.items():
            with self.subTest(form):
                self.assertEqual(self.misuse(body), want)

    def test_skips_on_tests_and_other_decorators_pass(self):
        ok = '''
            only = unittest.skipIf(True, "x")
            class Base(unittest.TestCase):
                pass
            @unittest.skipUnless(True, "x")
            class A(Base):
                @only
                def test_a(self): self.skipTest("a helper may call skipTest")
                @unittest.skip("x")
                async def test_b(self): pass
                @functools.lru_cache()
                def helper(self): return "skip"
            class Mixin:
                @unittest.skip("x")
                def test_c(self): pass
            @unittest.skip("x")
            class B(Mixin, unittest.IsolatedAsyncioTestCase): pass
            @only
            class C(TestCase): pass
            @unittest.skip("x")
            class Case(fx.Case): pass
            @unittest.mock.patch("os.getcwd", skip=True)
            def patched(): pass
            class D(TestCase):
                def setUp(self):
                    self.only = unittest.skipIf(True, "x")   # `self` is no skip after this
                def test_d(self):
                    @functools.wraps(self.test_d)
                    def inner(): pass
                if os.name == "posix":
                    @unittest.skip("x")
                    def test_posix(self): pass
                test_e = unittest.skip("x")(lambda self: None)
            def run(opts): return opts.skip
            def retry(f): return run(f)
            @retry
            def flaky(): pass
            def parse(rows):
                skip = 0
                return skip
            @parse
            def rows(): pass
            def need_root():
                raise unittest.SkipTest("root only")   # a helper a test calls, as self.skipTest: fine
            class E(TestCase):
                def test_f(self): need_root()
            def need_systemd(t):
                t.skipTest("no systemd")   # a helper a test calls: fine
            def only_systemd(f):
                def inner(self): self.skipTest("no systemd")
                return inner
            class F(TestCase):
                def test_g(self): need_systemd(self)
                @only_systemd
                def test_h(self): pass
            '''
        self.assertEqual(self.misuse(ok), [])

    def test_empty_and_unreadable_files(self):
        """Empty or missing state: an empty file or folder has nothing to find; a file that does not parse is not a
        pass. The check reads and never writes, so it gives the same answer every time it runs."""
        self.assertEqual(skip_misuse(''), [])
        with self.assertRaises(SyntaxError):
            skip_misuse('def broken(:\n')
        body = '@unittest.skip("x")\ndef probe(): pass\n'
        self.assertEqual(self.misuse(body), self.misuse(body))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(fork_test_files(d), [])
            for folder in ('node_modules/x', '.git/y', '.hidden', '.github/scripts', 'fork-ci/z', 'scripts'):
                os.makedirs(os.path.join(d, folder))
                with open(os.path.join(d, folder, 'a.test.py'), 'w') as f:
                    f.write('')
            self.assertEqual([os.path.relpath(f, d) for f in fork_test_files(d)],
                             ['.github/scripts/a.test.py', 'fork-ci/z/a.test.py', 'scripts/a.test.py'])


class OldBugs(unittest.TestCase):
    """Bugs of a project's own router, kept as tests of this one."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.branches['main'] = SHA

    def sweep(self):
        got, log = quiet(ff.sweep, CFG, {}, self.gh, now=lambda: T0 + 800, sleep=lambda s: None)
        return got, [p for _, p in self.gh.writes()], log

    def cut_off(self, rid=5, **kw):
        """A completed run whose fleet job lost its runner, and a job that needs it (cancelled with it)."""
        return self.gh.add(a_run(rid, status='completed', conclusion='failure', **kw),
                           a_job(11, labels(WAITING, 'lint'), status='completed', conclusion='failure',
                                 runner='fleet-vm-11', completed=T0 + 300, steps=[{'conclusion': 'cancelled'}]),
                           a_job(12, [HOSTED], status='completed', conclusion='skipped', name='needs lint'))

    def test_1388_a_re_run_covers_dependents_without_reading_the_workflow(self):
        """The router never parses the workflow's needs: it re-runs the whole run, so every dependent runs again."""
        self.cut_off()
        _, posts, _ = self.sweep()
        self.assertEqual(posts, ['actions/runs/5/rerun'])
        self.assertFalse([p for _, p, _ in self.gh.calls if 'contents' in p or 'workflows/' in p and 'runs' not in p])

    def test_1348_a_cut_off_pull_request_run_is_re_run_not_only_main(self):
        self.gh.own_pr()
        self.gh.branches['fork/x'] = SHA
        self.cut_off(event='pull_request', branch='fork/x', prs=[7])
        _, posts, _ = self.sweep()
        self.assertEqual(posts, ['actions/runs/5/rerun'])
        self.gh.branches['fork/x'] = 'f' * 40   # a newer push replaced it: that run is moot
        self.gh.calls.clear()
        _, posts, log = self.sweep()
        self.assertEqual(posts, [])
        self.assertIn('moved on', log)

    def test_1279_a_re_run_that_does_not_start_is_red_and_the_next_sweep_starts_it(self):
        """No waiting for a re-run that never comes: the failed POST is red now, and the sweep keeps no state, so the
        next one re-runs it. Once re-run (attempt 2, by github-actions), later sweeps leave it alone."""
        self.cut_off()
        self.gh.trouble.append((r'POST actions/runs/5/rerun', http_error(500)))
        got, posts, log = self.sweep()
        self.assertEqual((got, posts), (1, ['actions/runs/5/rerun']))
        self.assertIn('::warning::', log)
        self.gh.trouble.clear()
        got, posts, _ = self.sweep()
        self.assertEqual((got, posts), (0, ['actions/runs/5/rerun'] * 2))
        self.gh.runs[5].update(run_attempt=2, triggering_actor={'login': 'github-actions[bot]'})
        self.gh.calls.clear()
        self.assertEqual(self.sweep()[:2], (0, []))

    def test_running_the_dispatcher_twice_deletes_only_offline_leftovers_once(self):
        fake = FakeLauncher(WAITING)
        hosts = {WAITING: ff.Host(POOLS[WAITING], run=fake.run)}
        label = POOLS[WAITING]['label']

        def reg(jid, status='offline', busy=False):
            self.gh.runners.append({'id': jid, 'name': f'{label}-{jid}', 'status': status, 'busy': busy,
                                    'labels': [{'name': label}]})
        reg(40)                          # its job ended, its unit is gone: a leftover
        reg(41)                          # its unit is starting: kept
        fake.units.add(f'{label}-41')
        reg(42, status='online', busy=True)
        self.gh.runners.append({'id': 77, 'name': 'someone-else-3', 'status': 'offline', 'busy': False, 'labels': []})
        other = POOLS[FIRST if WAITING != FIRST else SECOND]['label']
        self.gh.runners.append({'id': 78, 'name': f'{other}-78', 'status': 'offline', 'busy': False, 'labels': []})
        state = ff.new_state()
        for _ in range(2):
            quiet(ff.dispatch_pass, CFG, self.gh, hosts, state, now=lambda: T0)
        deletes = [p for m, p in self.gh.writes() if m == 'DELETE']
        self.assertEqual(deletes, ['actions/runners/40'])
        self.assertEqual(sorted(r['id'] for r in self.gh.runners), [41, 42, 77, 78])


# A pool's label changed: each dispatcher pool lists the labels it used before (`retired`, each also in retired_labels),
# so its dispatcher can delete the offline registrations it made under them (#57).
OTHER = next(p['name'] for p in CFG['pools'] if p['name'] != WAITING and not p.get('static'))
RET = copy.deepcopy(CFG)
RET['retired_labels'] = ['fleet-old-a', 'fleet-old-b']
for _p, _old in ((WAITING, 'fleet-old-a'), (OTHER, 'fleet-old-b')):
    next(p for p in RET['pools'] if p['name'] == _p)['retired'] = [_old]
RET_POOLS = {p['name']: p for p in RET['pools']}


class RetiredLabels(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.fake = {name: FakeLauncher(name) for name in (WAITING, OTHER)}
        self.states = {name: ff.new_state() for name in self.fake}

    def dispatch(self, pool=WAITING, cfg=RET, passes=1):
        """One dispatcher per pool, as on two hosts: each serves only its own pool."""
        hosts = {pool: ff.Host(next(p for p in cfg['pools'] if p['name'] == pool), run=self.fake[pool].run)}
        for _ in range(passes):
            quiet(ff.dispatch_pass, cfg, self.gh, hosts, self.states[pool], now=lambda: T0)

    def reg(self, rid, name, status='offline', busy=False):
        self.gh.runners.append({'id': rid, 'name': name, 'status': status, 'busy': busy,
                                'labels': [{'name': name.rsplit('-', 1)[0]}]})

    def left(self):
        return sorted(r['name'] for r in self.gh.runners)

    def deletes(self):
        return [p for m, p in self.gh.writes() if m == 'DELETE']

    def test_the_config_is_valid(self):
        self.assertEqual(ff.check_config(RET), [])

    def test_an_offline_registration_under_the_pools_retired_label_is_deleted(self):
        self.reg(40, 'fleet-old-a-40')                     # no unit behind it: deleted
        self.reg(41, 'fleet-old-a-41')                     # its unit (started under the old label) is coming up: kept
        self.fake[WAITING].units.add('fleet-old-a-41')
        self.dispatch()
        self.assertEqual(self.left(), ['fleet-old-a-41'])
        self.assertEqual(self.deletes(), ['actions/runners/40'])

    def test_another_pools_retired_label_is_not_touched(self):
        self.reg(40, 'fleet-old-a-40')
        self.reg(50, 'fleet-old-b-50')                     # the other pool's: its own dispatcher's to judge
        self.dispatch()
        self.assertEqual(self.left(), ['fleet-old-b-50'])

    def test_an_online_registration_under_a_retired_label_is_never_deleted(self):
        self.reg(40, 'fleet-old-a-40')
        self.reg(42, 'fleet-old-a-42', status='online', busy=True)
        self.reg(43, 'fleet-old-a-43', status='online')    # idle, its own job still queued: it is about to take it
        self.fake[WAITING].units |= {'fleet-old-a-42', 'fleet-old-a-43'}
        self.gh.add(a_run(6, actor='someone'), a_job(43, ['fleet-old-a']))
        self.dispatch(passes=CFG['dispatch']['idle_passes'] + 1)
        self.assertEqual(self.left(), ['fleet-old-a-42', 'fleet-old-a-43'])
        self.assertEqual(self.fake[WAITING].stopped, [])

    def test_an_idle_runner_under_a_retired_label_is_stopped_and_frees_its_slot(self):
        """#319: idle runners under the old label count toward the pool's slots, so they are stopped like any other
        (after idle_passes) and a queued job for the pool starts then, not when their units time out."""
        slots, passes = RET_POOLS[WAITING]['slots'], CFG['dispatch']['idle_passes']
        old = [f'fleet-old-a-{40 + i}' for i in range(slots)]
        for i, name in enumerate(old):
            self.reg(40 + i, name, status='online')        # its job went away (cancelled): idle
        self.fake[WAITING].units |= set(old)
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))   # no runner of the old label could take it
        self.dispatch(passes=passes - 1)
        self.assertEqual((self.fake[WAITING].stopped, self.fake[WAITING].started), ([], []))
        self.dispatch()
        self.assertEqual(sorted(self.fake[WAITING].stopped), old)
        self.dispatch()
        self.assertEqual([n for n, _ in self.fake[WAITING].started], [f'{RET_POOLS[WAITING]["label"]}-11'])

    def test_an_idle_runner_under_a_retired_label_whose_unit_is_on_another_host_is_left_alone(self):
        """#342: a pool's label changed and its launch moved to another host in the same change (or `retired` lists a
        label a removed pool used): the online runner under the old label runs on another host, holds no slot here, and
        `stop` fails here (systemd has no such unit). It is never stopped, so the pool is never left down for it and
        its own job starts."""
        self.reg(43, 'fleet-old-a-43', status='online')    # its unit runs on another host
        self.dispatch(passes=CFG['dispatch']['idle_passes'])
        self.gh.add(a_run(), a_job(11, job_labels(WAITING, 'lint')))
        self.dispatch(passes=3)
        self.assertEqual(self.fake[WAITING].stopped, [])
        self.assertEqual(self.states[WAITING]['down'], {})
        self.assertEqual(self.states[WAITING]['idle'], {})
        self.assertEqual([n for n, _ in self.fake[WAITING].started], [f'{RET_POOLS[WAITING]["label"]}-11'])
        self.assertEqual(self.left(), ['fleet-old-a-43', f'{RET_POOLS[WAITING]["label"]}-11'])

    def test_an_idle_runner_under_a_retired_label_another_job_could_take_is_stopped_at_once(self):
        self.reg(43, 'fleet-old-a-43', status='online')
        self.fake[WAITING].units.add('fleet-old-a-43')
        self.gh.add(a_run(6, actor='someone'), a_job(61, ['fleet-old-a']))   # the hook would refuse it on 43
        self.dispatch()
        self.assertEqual(self.fake[WAITING].stopped, ['fleet-old-a-43'])

    def test_only_a_job_id_after_the_label_matches(self):
        """#319: near-miss names under the pool's labels (now and retired) are no runner it made: never deleted."""
        a = RET_POOLS[WAITING]['label']
        near = [f'{x}{tail}' for x in ('fleet-old-a', a)
                for tail in ('-40-1', '-abc', '-40\n', '-40 ', '-\u0664\u0660', '-', '--40', '-' + '9' * 21)]
        near += ['fleet-old-a2-40', 'fleet-old-ab-40', 'xfleet-old-a-40', 'FLEET-OLD-A-40', f'{a}2-40', f'x{a}-40']
        for i, name in enumerate(near):
            self.reg(100 + i, name)
        self.reg(40, 'fleet-old-a-40')                     # the one name it made: deleted
        self.dispatch()
        self.assertEqual(self.deletes(), ['actions/runners/40'])
        self.assertEqual(self.left(), sorted(near))

    def test_two_dispatchers_with_different_pools_side_by_side(self):
        a, b = RET_POOLS[WAITING]['label'], RET_POOLS[OTHER]['label']
        self.reg(40, 'fleet-old-a-40')                     # A's leftover under its old label
        self.reg(41, f'{a}-41')                            # A's leftover under its label
        self.reg(50, 'fleet-old-b-50')                     # B's leftover under its old label
        self.reg(51, 'fleet-old-b-51')                     # B's fresh one under its old label, unit coming up
        self.reg(52, f'{b}-52')                            # B's fresh one, unit coming up
        self.reg(53, 'fleet-old-b-53', status='online')    # B's, online
        self.fake[OTHER].units |= {'fleet-old-b-51', f'{b}-52', 'fleet-old-b-53'}
        self.dispatch(WAITING)
        self.assertEqual(self.left(), sorted(['fleet-old-b-50', 'fleet-old-b-51', f'{b}-52', 'fleet-old-b-53']))
        self.dispatch(OTHER)
        self.dispatch(WAITING)
        self.assertEqual(self.left(), sorted(['fleet-old-b-51', f'{b}-52', 'fleet-old-b-53']))
        self.assertEqual(sorted(self.deletes()), [f'actions/runners/{i}' for i in (40, 41, 50)])

    def test_running_cleanup_twice_deletes_once(self):
        self.reg(40, 'fleet-old-a-40')
        self.dispatch(passes=2)
        self.dispatch(passes=1)
        self.assertEqual(self.deletes(), ['actions/runners/40'])
        self.assertEqual(self.left(), [])

    def test_a_config_without_retired_behaves_as_before(self):
        """Old state: no pool says which retired label was its, so nothing under one is deleted."""
        old = copy.deepcopy(RET)
        for p in old['pools']:
            p.pop('retired', None)
        self.assertEqual(ff.check_config(old), [])
        self.reg(40, 'fleet-old-a-40')
        self.reg(41, f'{RET_POOLS[WAITING]["label"]}-41')
        self.dispatch(cfg=old)
        self.assertEqual(self.left(), ['fleet-old-a-40'])

    def test_a_retired_label_no_pool_may_claim_is_refused(self):
        b = RET_POOLS[OTHER]['label']
        cases = {
            'another pool\'s current label': lambda c: c.update(retired_labels=['fleet-old-a', 'fleet-old-b', b]) or
                                                     c['pools'][self.at(WAITING)].update(retired=['fleet-old-a', b]),
            'its own current label': lambda c: c['pools'][self.at(WAITING)].update(
                retired=[RET_POOLS[WAITING]['label']]),
            'two pools claim one': lambda c: c['pools'][self.at(OTHER)].update(retired=['fleet-old-a']),
            'not in retired_labels': lambda c: c['pools'][self.at(WAITING)].update(retired=['fleet-old-z']),
            'not a list': lambda c: c['pools'][self.at(WAITING)].update(retired='fleet-old-a'),
            # #319: a label reused while it is still retired; a host on the older config still deletes its
            # registrations as that pool's leftovers
            'a pool\'s label still in retired_labels': lambda c: c.update(
                retired_labels=['fleet-old-a', 'fleet-old-b', b]),
        }
        for name, change in cases.items():
            with self.subTest(name):
                bad = copy.deepcopy(RET)
                change(bad)
                problems = ff.check_config(bad)
                self.assertTrue(any('retired' in p for p in problems), problems)

    def at(self, pool):
        return next(i for i, p in enumerate(RET['pools']) if p['name'] == pool)


class Vars(unittest.TestCase):
    """The fleet-route action passes the repository variables as one JSON object ($FLEET_VARS)."""
    CFG = {**GEN, 'variable': 'PROJ_RUNNERS'}

    def outputs(self, **over):
        with tempfile.TemporaryDirectory() as d:
            out, event = os.path.join(d, 'out'), os.path.join(d, 'event')
            with open(event, 'w') as f:
                json.dump(private(PUSH), f)
            e = env(GITHUB_OUTPUT=out, GITHUB_EVENT_PATH=event, **over)
            got, log = quiet(ff.cmd_route, self.CFG, e)
            self.assertEqual(got, 0)
            with open(out) as f:
                return dict(line.split('=', 1) for line in f.read().splitlines()), log

    def test_the_heartbeat_and_setting_come_from_vars(self):
        beat = beacon(2, at=int(ff.time.time()))
        lines, _ = self.outputs(FLEET_VARS=json.dumps({'PROJ_BEACON_PC': beat, 'OTHER': 'x'}))
        self.assertEqual(json.loads(lines['runners'])['plugins'][0], 'proj-pc')
        lines, _ = self.outputs(FLEET_VARS='{}')   # no heartbeat: the always-on pool
        self.assertEqual(json.loads(lines['runners'])['plugins'], ['self-hosted', 'proj-build'])

    def test_a_setting_in_vars_is_checked_and_env_wins(self):
        with self.assertRaises(ValueError):   # a typo is red, never auto
            self.outputs(FLEET_VARS=json.dumps({'PROJ_RUNNERS': 'fleeet'}))
        lines, _ = self.outputs(FLEET_VARS=json.dumps({'PROJ_RUNNERS': 'fleeet'}), FLEET_MODE='fleet')
        self.assertEqual(lines['mode'], 'fleet')
        stale = beacon(2, at=1)
        lines, _ = self.outputs(FLEET_VARS=json.dumps({'PROJ_BEACON_PC': beacon(2, at=int(ff.time.time()))}),
                                PROJ_BEACON_PC=stale)
        self.assertEqual(json.loads(lines['runners'])['plugins'], ['self-hosted', 'proj-build'])

    def test_unreadable_vars_are_red(self):
        for raw in ('{', '[]', '"x"'):
            with self.subTest(raw):
                lines, log = self.outputs(FLEET_VARS=raw)
                self.assertIn('::error::fork-fleet: the vars input', log)
                self.assertEqual(json.loads(lines['runners'])['plugins'], ['self-hosted', 'proj-build'])


if __name__ == '__main__':
    unittest.main()
