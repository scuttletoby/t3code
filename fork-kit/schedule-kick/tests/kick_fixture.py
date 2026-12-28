"""Shared by the schedule-kick tests: where the code is loaded from, a fake GitHub, and RedCheck.

RedCheck copies lib/ to a temporary folder, breaks one text in one module, and runs one named test of a test file
against that copy (in a child Python, SCHEDULE_KICK_TEST_LIB naming the copy). The test must then fail."""
import datetime, json, os, shutil, subprocess, sys, tempfile, urllib.parse, zlib

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB_ENV = 'SCHEDULE_KICK_TEST_LIB'
LIB = os.environ.get(LIB_ENV) or os.path.join(KIT, 'lib')
sys.path.insert(0, LIB)
COMMON = os.path.join(os.path.dirname(KIT), 'common')
sys.path.insert(1, COMMON)     # common/hosted_jobs.py (heads.py's run cap)

from schedulekick import cron, github, heads, keepon, kick  # noqa: E402,F401
import hosted_jobs  # noqa: E402

hosted_jobs.COUNT_TTL_S = 0     # every pass counts again here (common/tests/hosted_jobs.test.py tests the cache)

UTC = datetime.timezone.utc


def at(text):
    return datetime.datetime.fromisoformat(text).replace(tzinfo=UTC)


DEFAULT_POLICY = {'allowed_actions': 'all', 'sha_pinning_required': False}    # GitHub's for a new repository


class FakeApi:
    """GitHub's run list and dispatch for some workflows. GitHub has its own clock (`github_now`): a run a
    dispatch makes is created then, whatever the host's clock says."""

    def __init__(self, github_now):
        self.github_now = github_now
        self.runs = {}              # (repo, workflow) -> [(created ISO, event, branch)]
        self.calls = []
        self.fail = {}              # 'list' | 'dispatch' -> ApiError to raise
        self.fail_ref = {}          # branch -> ApiError a dispatch on that branch raises (one head's refusal)
        self.ignore_filter = False  # answer every run, as if GitHub ignored `created`
        self.remaining = None
        self.reset = None           # x-ratelimit-reset of the last answer (epoch seconds)
        self.after_dispatch = None  # called after a dispatch is made (a stop half-way)
        self.blocked = False        # GitHub blocks Actions on every repository: each dispatch gets the 422
        self.branches = set()       # (repo, branch) that exist for branch_exists (the keep-on probe's branch)
        self.probe_answer = None    # an ApiError the keep-on probe gets instead of GitHub's usual "No ref found"
        self.probed = []            # (repo, workflow, ref) dispatches called with probe=True

    def add_run(self, repo, workflow, created, event='schedule', branch='main'):
        self.runs.setdefault((repo, workflow), []).append((created, event, branch))

    def runs_since(self, repo, workflow, ref, since, event=None):
        """GitHub's answer filtered by time only (and `event` when asked): the caller picks the runs that count."""
        self.calls.append(('list', repo, workflow, github.iso(since)))
        if 'list' in self.fail:
            raise self.fail['list']
        found = sorted(self.runs.get((repo, workflow), []), reverse=True)
        return [{'created': c, 'event': e, 'branch': b} for c, e, b in found
                if (self.ignore_filter or c >= github.iso(since)) and event in (None, e)][:github.LIST_LIMIT]

    def get_json(self, repo, path):
        """heads.py's run cap (common/hosted_jobs.py): the runs list of every workflow ('count') and a run's jobs
        ('jobs'). Each run here has one finished job on a GitHub-hosted runner, started when the run was created."""
        base, query = path.split('?', 1)
        q = urllib.parse.parse_qs(query)
        rows = sorted(((c, w, e, b, n) for (r, w), runs in self.runs.items() if r == repo
                       for n, (c, e, b) in enumerate(runs)), reverse=True)
        ids = {zlib.crc32(repr(row[1:] + row[:1]).encode()): row for row in rows}
        if base.endswith('/jobs'):
            self.calls.append(('jobs', repo, path))
            row = ids[int(base.split('/')[-2])]
            return {'total_count': 1, 'jobs': [{'id': 1, 'status': 'completed', 'conclusion': 'success',
                                                'runner_group_name': 'GitHub Actions', 'started_at': row[0]}]}
        self.calls.append(('count', repo, path))
        if 'count' in self.fail:
            raise self.fail['count']
        since, size, page = q['created'][0].removeprefix('>='), int(q['per_page'][0]), int(q['page'][0])
        found = [{'id': i, 'created_at': row[0], 'status': 'completed', 'conclusion': 'success', 'run_attempt': 1}
                 for i, row in ids.items() if row[0] >= since]
        return {'total_count': len(found), 'workflow_runs': found[(page - 1) * size:page * size]}

    def dispatch(self, repo, workflow, ref, inputs, probe=False):
        self.calls.append(('dispatch', repo, workflow, ref, dict(inputs)))
        if probe:
            self.probed.append((repo, workflow, ref))
        if self.blocked:
            raise github.ApiError(f'POST /repos/{repo}/actions/workflows/{workflow}/dispatches: HTTP 422 Actions has '
                                  'been disabled for this repository.', status=422)
        if ref == keepon.PROBE_REF and self.probe_answer is not None:
            raise self.probe_answer
        if ref == keepon.PROBE_REF and (repo, ref) not in self.branches:   # no such branch: no run
            raise github.ApiError(f'POST /repos/{repo}/actions/workflows/{workflow}/dispatches: HTTP 422 No ref '
                                  f'found for: {ref}', status=422)
        if 'dispatch' in self.fail:
            raise self.fail['dispatch']
        if ref in self.fail_ref:
            raise self.fail_ref[ref]
        self.add_run(repo, workflow, github.iso(self.github_now), 'workflow_dispatch', ref)
        if self.after_dispatch:
            self.after_dispatch()

    # heads.py: one GraphQL answer a pass (set `answer`, or a function of the call), and keepon.py's two calls
    answer = None
    workflow_rows = None            # repo -> [{'id', 'path', 'state'}]
    actions_on = None               # repo -> is Actions on for it (missing: yes)
    etag_ignores_state = False      # an ETag that does not change with a workflow's state (GitHub's does)
    policies = None                 # repo -> its Actions policy (missing: DEFAULT_POLICY)
    keeps_policy = False            # GitHub keeps the policy when Actions is turned on without one

    def graphql(self, repo, query, variables):
        self.calls.append(('graphql', repo, dict(variables)))
        if 'graphql' in self.fail:
            raise self.fail['graphql']
        return self.answer(self) if callable(self.answer) else self.answer

    def workflows(self, repo, etag=None):
        """GitHub's list with its ETag (a hash of the rows); the same ETag asked again is a 304: (None, etag)."""
        self.calls.append(('workflows', repo, etag))
        if 'workflows' in self.fail:
            raise self.fail['workflows']
        found = [dict(r) for r in (self.workflow_rows or {}).get(repo, [])]
        hashed = [{k: v for k, v in r.items() if k != 'state'} for r in found] if self.etag_ignores_state else found
        now = 'W/"%08x"' % (zlib.crc32(json.dumps(hashed, sort_keys=True).encode()))
        return (None, etag) if etag == now else (found, now)

    def branch_exists(self, repo, branch):
        self.calls.append(('branch', repo, branch))
        return (repo, branch) in self.branches

    def enable(self, repo, workflow_id):
        self.calls.append(('enable', repo, workflow_id))
        if 'enable' in self.fail:
            raise self.fail['enable']
        for r in (self.workflow_rows or {}).get(repo, []):
            if r['id'] == workflow_id:
                r['state'] = 'active'

    def latest_run(self, repo):
        """The created time of the repository's newest run of any workflow, or None."""
        self.calls.append(('latest', repo))
        if 'latest' in self.fail:
            raise self.fail['latest']
        found = [c for (r, _), rows in self.runs.items() if r == repo for c, _, _ in rows]
        return max(found) if found else None

    def actions_enabled(self, repo, etag=None):
        """(on, etag, policy) as github.py answers; the same ETag asked again is a 304: (None, etag, None)."""
        self.calls.append(('actions_enabled', repo, etag))
        if 'actions_enabled' in self.fail:
            raise self.fail['actions_enabled']
        on = (self.actions_on or {}).get(repo, True)
        policy = dict((self.policies or {}).get(repo, DEFAULT_POLICY))
        now = 'W/"actions-%s-%08x"' % (on, zlib.crc32(json.dumps(policy, sort_keys=True).encode()))
        return (None, etag, None) if etag == now else (on, now, policy)

    def turn_actions_on(self, repo, policy=None):
        """GitHub's PUT: what is not sent is GitHub's default again (`keeps_policy`: GitHub keeps the old one)."""
        self.calls.append(('turn_actions_on', repo, policy))
        if 'turn_actions_on' in self.fail:
            raise self.fail['turn_actions_on']
        self.actions_on[repo] = True
        self.policies = self.policies or {}
        if not self.keeps_policy:
            self.policies[repo] = dict(DEFAULT_POLICY, **(policy or {}))

    def dispatches(self):
        return [c for c in self.calls if c[0] == 'dispatch']

    def lists(self):
        return [c for c in self.calls if c[0] == 'list']


def red_check(case, test_file, mutations):
    """mutations: {rule: (module, text, broken text, 'Class.test_name')}."""
    for rule, (module, text, broken, test) in mutations.items():
        with case.subTest(rule=rule):
            tmp = tempfile.mkdtemp(prefix='schedule-kick-red-')
            try:
                lib = os.path.join(tmp, 'lib')
                shutil.copytree(os.path.join(KIT, 'lib'), lib, ignore=shutil.ignore_patterns('__pycache__'))
                path = os.path.join(lib, 'schedulekick', f'{module}.py')
                with open(path, encoding='utf-8') as f:
                    source = f.read()
                case.assertEqual(source.count(text), 1, f'{rule}: the text is not in {module}.py exactly once')
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(source.replace(text, broken))
                r = subprocess.run([sys.executable, '-I', '-B', test_file, test], capture_output=True, text=True,
                                   timeout=300, env=dict(os.environ, **{LIB_ENV: lib}), stdin=subprocess.DEVNULL)
                case.assertIn('Ran 1 test', r.stderr, f'{rule}: {test} did not run:\n{r.stderr[-800:]}')
                case.assertNotEqual(r.returncode, 0, f'{test} still passes with {rule!r} broken')
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
