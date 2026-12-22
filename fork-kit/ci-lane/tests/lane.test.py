"""ci-lane's tick on a fake GitHub and a fake launcher (no network, no root, no systemd): what a check may claim,
who may run, retries and leases, superseded and returning heads, and the state question (runs again, stopped
half-way, old, restored or empty state). RedCheck breaks each guard of the verdict in turn and shows a test then
fails.

  python3 -I -B fork-kit/ci-lane/tests/lane.test.py
"""
import copy, datetime, json, os, sys, tempfile, unittest
from unittest import mock

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
sys.dont_write_bytecode = True
from cilane import cli, lane, plan as plans  # noqa: E402
from cilane.github import ApiError  # noqa: E402

REPO, APP, USER = 'o/r', 77, 'lane'
MAIN, PR1, PR2, OUT = 'a' * 40, 'b' * 40, 'c' * 40, 'd' * 40
T0 = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
WF = '.github/workflows/fork-tests.yml'
PLAN = json.dumps({'version': 1, 'workflow': WF, 'parts': [
    {'name': 'workflows', 'job': 'workflows', 'check': 'W', 'step': 'S', 'args': ['!fork-kit/'], 'lane': True},
    {'name': 'kit', 'job': 'kit_tests', 'check': 'Kit {shard}', 'step': 'K', 'args': ['fork-kit/'], 'shards': 2,
     'lane': True},
    {'name': 'root', 'job': 'r', 'check': 'R', 'step': 'R', 'args': ['--run', 'x'], 'lane': False,
     'why': 'runs as root'}]})
ARGS = {'workflows': ['!fork-kit/'], 'kit': ['fork-kit/']}
SYNC = 'fork-follow/synced/'
TRUST = json.dumps({'repository': REPO, 'trusted': {'workflows': [WF], 'actors': ['owner'],
                                                    'push_branches': ['main']},
                    'upstream_sync': {'tag_prefix': SYNC}})
CFG = {'version': 1, 'repo': REPO, 'mode': 'shadow', 'checkName': 'fork-ci-own', 'appId': APP,
       'auth': {'ghAs': '/usr/local/bin/gh-as'}, 'launch': ['/usr/bin/sudo', '-n', '/x/launch'],
       'maxJobs': 8, 'leaseMinutes': 40, 'explained': {}}


def empty():
    return {'version': cli.JOURNAL, 'heads': {}, 'history': []}


def pr(number, sha, branch, cross=False, repo=REPO, author='owner'):
    return {'number': number, 'isCrossRepository': cross, 'headRefName': branch, 'headRefOid': sha,
            'headRepository': {'nameWithOwner': repo}, 'author': {'login': author}}


def run(sha, event='pull_request', actor='owner', triggering=None, branch='one', repo=REPO, path=WF, rid=1):
    """An Actions run of the commit, as GitHub lists it: who started it, from where."""
    return {'id': rid, 'head_sha': sha, 'event': event, 'path': path, 'status': 'completed',
            'actor': {'login': actor}, 'triggering_actor': {'login': triggering or actor}, 'head_branch': branch,
            'head_repository': {'full_name': repo}, 'repository': {'full_name': REPO}}


class FakeGitHub:
    def __init__(self):
        self.tip = MAIN
        self.prs = [pr(1, PR1, 'one')]
        self.total = None
        self.plans = {}             # sha -> text (default PLAN)
        self.queue = {}             # sha -> .github/fork-pr-queue.json text (default: none at the commit)
        self.trust = TRUST          # .github/fork-fleet.json at the tip
        self.runs = {}              # sha -> Actions runs (default: one trusted run of the head)
        self.tags = set()
        self.checks = {}            # id -> check run
        self.calls = []
        self.fail = set()           # method names that raise
        self.limited = set()        # method names that raise a rate limit

    def _maybe(self, what):
        self.calls.append(what)
        if what in self.limited:
            raise ApiError(f'{what}: API rate limit exceeded (HTTP 403)', rate_limited=True, status=403)
        if what in self.fail:
            raise ApiError(f'{what}: HTTP 502', status=502)

    def graphql(self, query, variables):
        self._maybe('graphql')
        return {'repository': {'nameWithOwner': REPO,
                               'defaultBranchRef': {'name': 'main', 'target': {'oid': self.tip}},
                               'pullRequests': {'totalCount': self.total or len(self.prs), 'nodes': self.prs}}}

    def file_at(self, path, sha):
        if path == lane.TRUST_PATH:
            self._maybe('trust')
            return self.trust
        if path == lane.QUEUE_PATH:
            self._maybe('queue')
            return self.queue.get(sha)
        self._maybe('file_at')
        return self.plans.get(sha, PLAN)

    def actions_runs(self, sha):
        self._maybe('actions_runs')
        if sha in self.runs:
            return copy.deepcopy(self.runs[sha])
        return [run(sha, 'push', branch='main')] if sha == self.tip else [run(sha)]

    def run_jobs(self, run_id):
        self._maybe('run_jobs')
        return []

    def ref_exists(self, ref):
        self._maybe('ref_exists')
        return ref in self.tags

    def our_checks(self, sha, name, app_id):
        self._maybe('our_checks')
        return [copy.deepcopy(c) for c in self.checks.values() if c['head_sha'] == sha and c['name'] == name
                and c['app']['id'] == app_id]

    def check(self, cid, app_id):
        self._maybe('check')
        if self.checks[cid]['app']['id'] != app_id:
            raise ApiError('not ours')
        return copy.deepcopy(self.checks[cid])

    def create_check(self, body):
        self._maybe('create_check')
        cid = len(self.checks) + 1
        self.checks[cid] = {'id': cid, 'app': {'id': APP}, **body}
        return cid

    def update_check(self, cid, body):
        self._maybe('update_check')
        self.checks[cid].update(body)

    def checks_of(self, sha):
        return [c for _, c in sorted(self.checks.items()) if c['head_sha'] == sha]

    def check_of(self, sha):
        got = self.checks_of(sha)
        return got[-1] if got else None


def result(key, **over):
    return {'key': key, 'status': 0, 'tests': 3, 'skipped': 0, 'skipped_tests': [], 'allowed': [], 'failed': 0,
            **over}


def records(commit, part, shard, of, run_no, **over):
    rec = {'v': 1, 'sha': commit, 'job': f'lane-{part}', 'run_attempt': run_no,
           'call': {'parts': list(ARGS.get(part, ['x/'])), 'shard': f'{shard}/{of}'},
           'owed': ['t1', 't2'], 'results': [result('t1'), result('t2')]}
    rec.update(over)
    return rec


class FakeLauncher:
    """The launcher's lane verbs; like the real one, lane-start refuses a NAME that exists (a stopped one too), and
    lane-result answers `gone` for a unit it stopped."""

    def __init__(self):
        self.units = {}             # name -> {'sha', 'part', 'shard', 'of', 'run', 'result'}
        self.started, self.stopped, self.refused = [], [], []
        self.refuse = False
        self.order = None           # the GitHub fake's call list, to see what came first

    def start(self, name, sha, job, run_no):
        if self.refuse:
            raise lane.LaunchError(f'lane-start {name}: exit 1: no free runner user')
        if name in self.units:       # the launcher refuses a NAME whose unit exists (running or done)
            self.refused.append(name)
            raise lane.LaunchError(f'lane-start {name}: exit 1: a unit of this name exists')
        if self.order is not None:
            self.order.append(f'start {name}')
        self.started.append(name)
        self.units[name] = {'sha': sha, 'part': job.part, 'shard': job.shard, 'of': job.of, 'run': run_no,
                            'result': {'state': 'running'}}

    def result(self, name):
        """Like the launcher: every answer but gone names the whole commit lane-start ran (unless a test set one)."""
        if name not in self.units:
            return {'state': 'gone'}
        return {'sha': self.units[name]['sha'], **copy.deepcopy(self.units[name]['result'])}

    def stop(self, name):
        self.stopped.append(name)
        if name in self.units and self.units[name]['result']['state'] == 'running':
            self.units[name]['result'] = {'state': 'gone'}      # the contract: a stopped unit has no result

    def pass_all(self, **over):
        for u in self.units.values():
            if u['result']['state'] == 'running':
                u['result'] = {'state': 'done', 'exit': 0,
                               'records': records(u['sha'], u['part'], u['shard'], u['of'], u['run'], **over)}

    def finish(self, name, res):
        self.units[name]['result'] = res


class Case(unittest.TestCase):
    def setUp(self):
        self.gh, self.launcher = FakeGitHub(), FakeLauncher()
        self.launcher.order = self.gh.calls
        self.state = empty()
        self.now, self.lines, self.saved = T0, [], []
        self.cfg = copy.deepcopy(CFG)

    def tick(self, minutes=1):
        self.now += datetime.timedelta(minutes=minutes)
        return lane.Lane(self.cfg, self.gh, self.launcher, self.state, self.now, self.lines.append,
                         save=lambda: self.saved.append(copy.deepcopy(self.state))).tick()

    def conclusion(self, sha):
        c = self.gh.check_of(sha)
        return c and (c.get('conclusion') or c.get('status'))

    def units_of(self, sha):
        return sorted(n for n in self.launcher.started if n.startswith(f'lane-{sha[:12]}-'))

    def unit(self, sha, part, run_no):
        return f'lane-{sha[:12]}-{part}-{run_no}'


class Runs(Case):
    def test_a_new_head_gets_its_check_in_progress_before_any_job(self):
        self.assertEqual(self.tick(), 0)
        for sha in (MAIN, PR1):
            self.assertEqual(self.conclusion(sha), 'in_progress')
            self.assertEqual(self.gh.check_of(sha)['external_id'], f'ci-lane:{sha}:1')
        first_start = next(i for i, c in enumerate(self.gh.calls) if c.startswith('start '))
        self.assertEqual(self.gh.calls[:first_start].count('create_check'), 2)
        self.assertEqual(self.units_of(MAIN), [f'lane-{MAIN[:12]}-kit-1-1', f'lane-{MAIN[:12]}-kit-2-1',
                                               f'lane-{MAIN[:12]}-workflows-1-1'])

    def test_all_parts_passed_is_success_and_the_head_moves_to_history(self):
        self.tick()
        self.launcher.pass_all()
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.conclusion(MAIN), 'success')
        self.assertIn('`root` | | on Actions', self.gh.check_of(MAIN)['output']['summary'])
        self.assertEqual(self.state['heads'], {})
        self.assertEqual([h['sha'] for h in self.state['history']], [MAIN, PR1])

    def test_a_real_failure_is_failure_and_is_not_retried(self):
        self.tick()
        self.launcher.finish(f'lane-{PR1[:12]}-kit-2-1', {'state': 'done', 'exit': 1, 'records': None})
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')
        self.assertEqual(len(self.units_of(PR1)), 3)

    def test_a_failure_is_posted_at_once_while_the_other_parts_run(self):
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-2', 1), {'state': 'done', 'exit': 1})
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')
        self.assertIn(PR1, self.state['heads'])          # still open: the others run on, for the parity report
        self.launcher.pass_all()
        self.tick()
        self.assertEqual((self.conclusion(PR1), self.state['history'][-1]['conclusion']), ('failure', 'failure'))

    def test_max_jobs_and_the_default_branch_first(self):
        self.cfg['maxJobs'] = 2
        self.tick()
        self.assertEqual(len(self.launcher.started), 2)
        self.assertTrue(all(n.startswith(f'lane-{MAIN[:12]}') for n in self.launcher.started))
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(len(self.launcher.started), 4)

    def test_cross_repo_pull_requests_are_never_run(self):
        self.gh.prs = [pr(2, OUT, 'x', cross=True, repo='else/r'), pr(3, PR2, 'y', cross=False, repo='else/r')]
        self.tick()
        self.assertIsNone(self.gh.check_of(OUT))
        self.assertIsNone(self.gh.check_of(PR2))
        self.assertEqual(self.units_of(OUT) + self.units_of(PR2), [])

    def test_no_plan_file_at_the_commit_is_neutral_and_runs_nothing(self):
        self.gh.plans[PR1] = None
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'neutral')
        self.assertIn('no .github/fork-ci-plan.json', self.gh.check_of(PR1)['output']['title'])
        self.assertEqual(self.units_of(PR1), [])

    def test_a_plan_it_cannot_read_is_neutral(self):
        for i, text in enumerate((PLAN.replace('"version": 1', '"version": 2'),
                                  PLAN.replace('"version": 1', '"version": true'),
                                  PLAN.replace('"args": ["fork-kit/"]', '"args": ["--run", "fork-kit/x"]'))):
            with self.subTest(i=i):
                sha = f'{i + 1:040x}'
                self.gh.prs = [pr(10 + i, sha, f'b{i}')]
                self.gh.plans[sha] = text
                self.tick()
                self.assertEqual(self.conclusion(sha), 'neutral')
                self.assertEqual(self.units_of(sha), [])

    def test_a_check_name_that_is_a_required_check_of_the_commit_posts_nothing(self):   # #1157
        renamed = json.dumps({'required_checks': ['ci-verdict', 'gate'], 'head_check': 'gate'})
        for name, queue, refused in (('fork-ci-result', None, True), ('head_check', '{}', True),
                                     ('ci-verdict', renamed, True), ('gate', renamed, True),
                                     ('fork-ci-result', renamed, False), ('fork-ci-own', '{', True)):
            with self.subTest(name=name, queue=queue):
                self.setUp()
                self.cfg['checkName'], self.gh.queue[PR1] = name, queue
                self.tick()
                self.assertEqual((self.gh.check_of(PR1) is None, PR1 in self.state['refused']),
                                 (refused, refused))

    def test_a_check_name_that_is_an_actions_check_of_the_plan_runs_nothing(self):
        self.cfg['checkName'] = 'Kit 2'
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'neutral')
        self.assertIn('Actions check of the plan', self.gh.check_of(PR1)['output']['title'])
        self.assertEqual(self.launcher.started, [])


class Trust(Case):
    """Only what the fleet's trust rule (.github/fork-fleet.json at the default branch) lets run is run."""

    def assertNeverRun(self, sha, ticks=3):
        for _ in range(ticks):
            self.tick(minutes=lane.WITNESS_MINUTES)
        self.assertEqual(self.gh.checks_of(sha), [])
        self.assertEqual(self.units_of(sha), [])

    def test_a_pull_request_opened_by_another_login_is_never_run(self):
        self.gh.prs = [pr(2, PR2, 'two', author='mallory')]
        self.assertNeverRun(PR2)
        self.assertEqual(self.conclusion(MAIN), 'in_progress')

    def test_a_head_pushed_or_run_by_another_login_is_refused(self):
        for what, runs in {'actor': [run(PR2, actor='mallory')],
                           'triggering actor': [run(PR2), run(PR2, triggering='mallory', rid=2)],
                           'another repository': [run(PR2, repo='else/r')]}.items():
            with self.subTest(what):
                self.setUp()
                self.gh.prs = [pr(2, PR2, 'two')]
                self.gh.runs[PR2] = runs
                self.assertNeverRun(PR2)
                self.assertTrue(any(line.startswith(f'REFUSED {PR2[:12]}') for line in self.lines))
                self.assertEqual(self.gh.calls.count('actions_runs'), 2)    # MAIN and PR2 once: kept refused

    def test_a_push_to_another_branch_or_by_the_upstream_sync_is_refused(self):
        self.gh.runs[MAIN] = [run(MAIN, 'push', branch='dev')]
        self.assertNeverRun(MAIN)
        self.setUp()
        self.gh.tags.add(f'tags/{SYNC}{MAIN}')
        self.assertNeverRun(MAIN)
        self.assertIn('upstream sync', self.state['refused'][MAIN])
        self.assertEqual(self.conclusion(PR1), 'in_progress')

    def test_no_run_to_show_who_pushed_it_waits_then_runs(self):
        self.gh.runs[PR1] = [run(PR1, path='.github/workflows/other.yml', actor='mallory')]   # not the trusted one
        self.tick()
        self.assertEqual(self.gh.checks_of(PR1), [])
        asked = self.gh.calls.count('actions_runs')
        self.tick()
        self.assertEqual(self.gh.calls.count('actions_runs'), asked)        # asked again only after a while
        del self.gh.runs[PR1]
        self.tick(minutes=lane.WITNESS_MINUTES)
        self.assertEqual(self.conclusion(PR1), 'in_progress')
        self.assertEqual(self.state['waiting'], {})

    def test_a_trust_rule_it_cannot_read_plans_and_stops_nothing(self):
        self.tick()
        for bad in (None, '{', json.dumps({**json.loads(TRUST), 'repository': 'else/r'}),
                    json.dumps({'repository': REPO, 'trusted': {'actors': ['owner']}})):
            with self.subTest(bad=bad):
                self.gh.trust, self.gh.tip = bad, f'{len(self.gh.calls):040x}'     # read again at a new tip
                self.gh.prs = [pr(2, PR2, 'two')]
                self.assertGreater(self.tick(), 0)
                self.assertEqual(self.gh.checks_of(PR2) + self.gh.checks_of(self.gh.tip), [])
                self.assertEqual(sorted(self.state['heads']), [MAIN, PR1])     # nothing superseded either
                self.assertEqual(self.launcher.stopped, [])

    def test_the_trust_rule_is_read_once_per_tip(self):
        for _ in range(3):
            self.tick()
        self.assertEqual(self.gh.calls.count('trust'), 1)
        self.gh.tip = PR2
        self.tick()
        self.assertEqual(self.gh.calls.count('trust'), 2)


class Verdict(Case):
    """No green without a complete record of this very run."""

    def run_with(self, **over):
        self.tick()
        self.launcher.pass_all(**over)
        self.tick()
        return self.conclusion(PR1)

    def test_a_complete_record_passes(self):
        self.assertEqual(self.run_with(), 'success')

    def test_records_of_another_commit(self):
        self.assertEqual(self.run_with(sha=MAIN), 'failure')

    def test_records_of_another_attempt(self):
        self.assertEqual(self.run_with(run_attempt=2), 'failure')

    def test_records_of_another_part(self):
        self.assertEqual(self.run_with(job='lane-other'), 'failure')

    def test_records_of_another_shard(self):
        self.assertEqual(self.run_with(call={'parts': ['fork-kit/'], 'shard': '1/1'}), 'failure')

    def test_records_of_a_narrower_call(self):
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-1', 1), {'state': 'done', 'exit': 0, 'records': records(
            PR1, 'kit', 1, 2, 1, call={'parts': ['fork-kit/gh-apps/'], 'shard': '1/2'})})   # the right shard
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')

    def test_an_owed_test_without_a_result(self):
        self.assertEqual(self.run_with(results=[result('t1')]), 'failure')

    def test_a_failed_result_even_with_exit_0(self):
        self.assertEqual(self.run_with(results=[result('t1'), result('t2', status=1)]), 'failure')

    def test_nothing_owed(self):
        self.assertEqual(self.run_with(owed=[], results=[]), 'failure')

    def test_exit_0_without_records(self):
        self.tick()
        for u in self.launcher.units.values():
            u['result'] = {'state': 'done', 'exit': 0}
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')

    def test_judge_alone(self):
        job = plans.Job('kit', 1, 2, 'Kit {shard}', 'K', ['fork-kit/'])
        ok = {'state': 'done', 'sha': PR1, 'exit': 0, 'records': records(PR1, 'kit', 1, 2, 1)}
        self.assertEqual(lane.judge({**ok, 'sha': PR1[:12] + 'e' * 28}, PR1, job, 1)[0], 'failed')  # another commit
        self.assertEqual(lane.judge({k: v for k, v in ok.items() if k != 'sha'}, PR1, job, 1)[0], 'failed')
        self.assertEqual(lane.judge(ok, PR1, job, 1)[0], 'passed')
        self.assertEqual(lane.judge(ok, PR1, job, 2)[0], 'failed')
        self.assertEqual(lane.judge({**ok, 'exit': 3}, PR1, job, 1), ('failed', 'exit 3'))

    def test_only_a_complete_record_of_this_run_passes(self):
        """fork-ci-tests.cjs's recordProblems, every field, exact types: anything else is failed, never a crash."""
        job = plans.Job('kit', 1, 2, 'Kit {shard}', 'K', ['fork-kit/'])

        def got(**over):
            return {'state': 'done', 'sha': PR1, 'exit': 0, 'records': records(PR1, 'kit', 1, 2, 1, **over)}

        def one(**over):
            return got(results=[result('t1', **over), result('t2')])

        skip = {'tests': 3, 'skipped': 1, 'skipped_tests': ['a'], 'allowed': ['a']}
        self.assertEqual(lane.judge(one(**skip), PR1, job, 1)[0], 'passed')          # a declared skip
        self.assertEqual(lane.judge(one(skipped_tests=None, allowed=None, failed=None), PR1, job, 1)[0], 'passed')
        bad = {
            'a narrower call': got(call={'parts': ['fork-kit/gh-apps/'], 'shard': '1/2'}),
            'a --run call': got(call={'run': 'x.test.py'}),
            'call parts not words': got(call={'parts': [1], 'shard': '1/2'}),
            'call with more': got(call={'parts': ['fork-kit/'], 'shard': '1/2', 'run': 'x'}),
            'v true': got(v=True),
            'run_attempt true': got(run_attempt=True),
            'sha not a string': got(sha=None),
            'status false': one(status=False),
            'status missing': one(status=None),
            'tests null': one(tests=None),
            'tests not a number': one(tests='3'),
            'nothing ran': one(tests=2, skipped=2, skipped_tests=['a', 'b'], allowed=['a', 'b']),
            'skipped true': one(skipped=True, skipped_tests=['a'], allowed=['a']),
            'failed 5': one(failed=5),
            'failed true': one(failed=True),
            'a skip it does not declare': one(skipped=1, skipped_tests=['a'], allowed=[]),
            'a declared skip that ran': one(allowed=['a']),
            'a skip without a name': one(skipped=1, skipped_tests=[], allowed=['a']),
            'two skips of one name': one(skipped=2, skipped_tests=['a', 'a'], allowed=['a']),
            'skip names not words': one(skipped=1, skipped_tests=[['a']], allowed=[['a']]),
            'owed null': got(owed=[None], results=[{'status': 0}]),
            'owed twice': got(owed=['t1', 't1', 't2']),
            'a result without a key': got(results=[{**result('t1'), 'key': None}, result('t2')]),
            'an unhashable key': got(results=[{**result('t1'), 'key': []}, result('t2')]),
            'unhashable owed': got(owed=[[]], results=[]),
            'a result twice': got(results=[result('t1'), result('t1'), result('t2')]),
            'a result not owed': got(results=[result('t1'), result('t2'), result('t3')]),
            'a result not an object': got(results=[result('t1'), result('t2'), 'x']),
            'results not a list': got(results={'t1': result('t1')}),
            'records not an object': {'state': 'done', 'sha': PR1, 'exit': 0, 'records': []},
            'exit true': {**got(), 'exit': True},
        }
        for what, answer in bad.items():
            with self.subTest(what):
                self.assertEqual(lane.judge(answer, PR1, job, 1)[0], 'failed')

    def test_records_that_crash_a_reader_never_wedge_the_lane(self):
        self.tick()
        self.launcher.finish(self.unit(PR1, 'workflows-1', 1), {'state': 'done', 'exit': 0, 'records': records(
            PR1, 'workflows', 1, 1, 1, owed=[[]], results=[{'key': [], 'status': 0}])})
        self.tick()
        self.assertEqual(self.state['heads'][PR1]['jobs']['workflows:1']['state'], 'failed')
        self.assertEqual(self.conclusion(PR1), 'failure')
        self.gh.prs = []
        self.tick()                                       # the lane goes on: the closed PR is cancelled
        self.assertNotIn(PR1, self.state['heads'])


class Lost(Case):
    def test_a_unit_gone_without_a_result_gets_one_retry_then_actions_counts(self):
        self.tick()
        name = f'lane-{PR1[:12]}-workflows-1-1'
        del self.launcher.units[name]                   # the machine died: no unit, no result
        self.tick()
        retry = f'lane-{PR1[:12]}-workflows-1-2'
        self.assertIn(retry, self.launcher.started)     # attempt 2, under a name of its own
        del self.launcher.units[retry]
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'neutral')     # never success
        self.assertIn('Actions counts', self.gh.check_of(PR1)['output']['title'])
        self.assertTrue(any(line.startswith('ALERT') for line in self.lines))
        self.assertEqual(len(self.units_of(PR1)), 4)          # one retry, no more

    def test_a_lost_retry_does_not_hide_a_real_failure(self):
        self.tick()
        del self.launcher.units[f'lane-{PR1[:12]}-workflows-1-1']
        self.tick()
        del self.launcher.units[f'lane-{PR1[:12]}-workflows-1-2']
        self.launcher.finish(f'lane-{PR1[:12]}-kit-1-1', {'state': 'done', 'exit': 1})
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')

    def test_the_lease_runs_out_the_unit_is_stopped_and_retried(self):
        self.tick()
        self.tick(minutes=39)
        self.assertEqual(self.launcher.stopped, [])
        self.tick(minutes=1)
        self.assertIn(f'lane-{PR1[:12]}-kit-1-1', self.launcher.stopped)
        self.assertIn(f'lane-{PR1[:12]}-kit-1-2', self.launcher.started)

    def test_a_lease_it_cannot_read_is_out(self):
        self.tick()
        self.state['heads'][PR1]['jobs']['kit:1']['lease'] = 'soon'
        self.tick()
        self.assertIn(self.unit(PR1, 'kit-1', 1), self.launcher.stopped)
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)

    def test_a_stop_that_fails_is_an_error(self):
        self.tick()
        with mock.patch.object(self.launcher, 'stop', side_effect=lane.LaunchError('stop: exit 1')):
            self.assertGreater(self.tick(minutes=40), 0)
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)

    def test_a_launcher_that_cannot_answer_waits_for_the_lease(self):
        self.tick()
        broken = mock.patch.object(self.launcher, 'result', side_effect=lane.LaunchError('lane-result: exit 1'))
        with broken:
            self.assertGreater(self.tick(), 0)
            self.assertEqual(self.launcher.stopped, [])
            self.tick(minutes=40)
        self.assertEqual(len(self.launcher.stopped), 6)

    def test_a_job_whose_setup_failed_is_lost_not_failed(self):
        """lane-result's `error` (no checkout, a tool missing: no test ran): lost, one retry, never a failure."""
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-1', 1), {'state': 'error', 'why': 'setup'})
        self.tick()
        job = self.state['heads'][PR1]['jobs']['kit:1']
        self.assertEqual((job['attempt'], job['state']), (2, 'running'))
        self.assertIn('its setup failed', job['why'])
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')

    def test_a_unit_of_another_commit_with_the_same_12_hex_is_never_this_jobs(self):
        """The NAME holds 12 hex of the commit: an answer that names another whole commit is not this job's, even a
        pass; it is lost (its retry runs under a name of its own), never judged."""
        self.tick()
        name = self.unit(PR1, 'kit-1', 1)
        other = PR1[:12] + 'e' * 28
        self.launcher.finish(name, {'state': 'done', 'sha': other, 'exit': 0,
                                    'records': records(other, 'kit', 1, 2, 1)})
        self.tick()
        job = self.state['heads'][PR1]['jobs']['kit:1']
        self.assertEqual(job['attempt'], 2)
        self.assertIn('another commit', job['why'])
        self.assertTrue(any(line.startswith('LOST ') for line in self.lines))

    def test_a_start_refused_three_times_is_lost(self):
        self.launcher.refuse = True
        for _ in range(3):
            self.assertGreater(self.tick(), 0)
        job = self.state['heads'][PR1]['jobs']['kit:1']
        self.assertEqual((job['attempt'], job['state']), (2, 'queued'))
        for _ in range(3):
            self.tick()
        self.assertEqual(self.conclusion(PR1), 'neutral')


class Superseded(Case):
    def test_a_new_push_stops_the_old_heads_jobs_and_cancels_its_check(self):
        self.tick()
        self.gh.prs = [pr(1, PR2, 'one')]
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'cancelled')
        self.assertEqual(sorted(self.launcher.stopped), self.units_of(PR1))
        self.assertNotIn(PR1, self.state['heads'])
        self.assertEqual(self.conclusion(PR2), 'in_progress')

    def test_a_head_outside_an_incomplete_list_is_left_alone(self):
        self.tick()
        self.gh.prs, self.gh.total = [pr(2, PR2, 'two')], 150      # PR 1 fell off the first 100
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'in_progress')
        self.assertEqual(self.launcher.stopped, [])

    def test_no_heads_answer_supersedes_nothing(self):
        self.tick()
        self.gh.fail.add('graphql')
        self.assertGreater(self.tick(), 0)
        self.assertEqual(self.launcher.stopped, [])
        self.assertEqual(sorted(self.state['heads']), [MAIN, PR1])

    def test_a_reopened_pull_request_at_the_same_head_runs_again(self):
        self.tick()
        self.gh.prs = []                                   # closed: cancelled
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'cancelled')
        self.gh.prs = [pr(1, PR1, 'one')]                  # reopened on the same commit
        self.tick()
        old, new = self.gh.checks_of(PR1)
        self.assertEqual((old['conclusion'], new['status']), ('cancelled', 'in_progress'))
        self.assertEqual(new['external_id'], f'ci-lane:{PR1}:2')
        self.assertIn(self.unit(PR1, 'kit-1', 3), self.launcher.started)        # runs of its own: 3 and 4
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))

    def test_a_cancel_github_refused_then_the_head_is_back_is_not_stuck(self):
        self.tick()
        self.gh.prs = []
        self.gh.fail.add('update_check')
        self.assertGreater(self.tick(), 0)
        self.assertEqual(self.conclusion(PR1), 'in_progress')
        self.gh.prs = [pr(1, PR1, 'one')]
        self.gh.fail.clear()
        self.tick()
        old, new = self.gh.checks_of(PR1)
        self.assertEqual((old['conclusion'], new['status']), ('cancelled', 'in_progress'))
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')
        self.assertEqual(self.state['heads'], {})

    def test_a_cancel_refused_again_and_again_is_let_go(self):
        self.tick()
        self.gh.prs = []
        self.gh.fail.add('update_check')
        for _ in range(lane.CANCEL_TRIES):
            self.tick()
        self.assertNotIn(PR1, self.state['heads'])
        self.assertTrue(any('could not be cancelled' in line for line in self.lines))

    def test_a_posted_failure_stays_a_failure_when_the_head_goes(self):
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-1', 1), {'state': 'done', 'exit': 1})
        self.tick()
        self.gh.prs = []
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')
        self.assertNotIn(PR1, self.state['heads'])

    def test_a_head_cancelled_over_and_over_stops_coming_back(self):
        self.tick()
        for _ in range(lane.GENERATIONS):
            self.gh.prs = []
            self.tick()
            self.gh.prs = [pr(1, PR1, 'one')]
            self.tick()
        self.assertEqual(len(self.gh.checks_of(PR1)), lane.GENERATIONS)
        self.assertEqual({c['conclusion'] for c in self.gh.checks_of(PR1)}, {'cancelled'})
        self.assertNotIn(PR1, self.state['heads'])
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))


class State(Case):
    """Runs again, stops half-way, old, restored or empty state."""

    def test_runs_again_changes_nothing(self):
        self.tick()
        before = (copy.deepcopy(self.gh.checks), list(self.launcher.started))
        self.tick()
        self.assertEqual((self.gh.checks, self.launcher.started), before)

    def test_a_finished_head_is_not_run_again(self):
        self.tick()
        self.launcher.pass_all()
        self.tick()
        started = list(self.launcher.started)
        self.tick()
        self.assertEqual(self.launcher.started, started)
        self.assertEqual(len(self.gh.checks), 2)

    def test_stopped_after_a_start_before_the_journal_the_unit_is_adopted(self):
        """The launcher started the jobs, then the tick stopped before it wrote its journal: next tick each start is
        refused (the unit is there), and the lane takes that unit as its own, since its name is this commit, part,
        shard and attempt and only this lane starts lane units. Each job runs once, is never lost for it, and its
        result counts."""
        self.launcher.refuse = True
        self.tick()                                        # checks posted, jobs queued
        journal = copy.deepcopy(self.state)
        self.launcher.refuse = False
        self.tick()                                        # started...
        started = list(self.launcher.started)
        self.assertEqual(len(started), 6)
        self.state.clear()
        self.state.update(journal)                         # ...but that tick's journal was never written
        self.tick()
        self.assertEqual(self.launcher.started, started)   # nothing started twice
        jobs = [j for h in self.state['heads'].values() for j in h['jobs'].values()]
        self.assertEqual(sorted(j['name'] for j in jobs), sorted(started))
        self.assertTrue(all(j['state'] == 'running' and j['attempt'] == 1 for j in jobs))
        self.assertTrue(any(line.startswith('ADOPTED ') for line in self.lines))
        self.launcher.pass_all()
        self.tick()
        self.assertEqual((self.conclusion(MAIN), self.conclusion(PR1)), ('success', 'success'))

    def test_a_refused_start_whose_unit_ran_another_commit_is_not_adopted(self):
        """Refused, and the unit of that NAME ran another commit with the same 12 hex: not this job's, so the
        refusal counts; one whose setup failed is this job's all the same (adopted, then lost)."""
        self.launcher.refuse = True
        self.tick()
        self.launcher.refuse = False
        name = self.unit(PR1, 'kit-1', 1)
        self.launcher.units[name] = {'sha': PR1[:12] + 'e' * 28, 'part': 'kit', 'shard': 1, 'of': 2, 'run': 1,
                                     'result': {'state': 'running'}}
        self.tick()
        job = self.state['heads'][PR1]['jobs']['kit:1']
        self.assertEqual((job['state'], job['tries']), ('queued', 2))   # this refusal counted, as the first did
        self.launcher.units[name]['sha'] = PR1
        self.launcher.units[name]['result'] = {'state': 'error', 'why': 'setup'}
        self.tick()
        self.assertTrue(any(line.startswith(f'ADOPTED {PR1[:12]} kit:1') for line in self.lines))

    def test_a_refused_start_whose_unit_is_not_there_still_counts(self):
        """Refused and no unit of that name (no free runner user): a try, as before; the lookup never adopts."""
        self.launcher.refuse = True
        self.tick()
        job = self.state['heads'][PR1]['jobs']['kit:1']
        self.assertEqual((job['state'], job['tries']), ('queued', 1))

    def test_empty_journal_with_a_completed_check_runs_nothing(self):
        self.tick()
        self.launcher.pass_all()
        self.tick()
        self.state = empty()
        started = list(self.launcher.started)
        self.tick()
        self.assertEqual(self.launcher.started, started)
        self.assertEqual(self.conclusion(MAIN), 'success')
        self.assertEqual(len(self.gh.checks), 2)

    def test_adopted_heads_are_kept_to_the_history_size(self):
        self.tick()
        self.launcher.pass_all()
        self.tick()
        self.state = empty()
        with mock.patch.object(lane, 'HISTORY', 1):
            self.tick()
        self.assertEqual(len(self.state['history']), 1)

    def test_stopped_after_the_check_was_posted_the_head_runs_once_more_as_the_retry(self):
        self.launcher.refuse = True
        self.tick()                                       # the checks are posted; then the journal is lost
        self.launcher.refuse = False
        self.state = empty()
        self.tick()
        self.assertEqual(len(self.gh.checks), 2)           # the same check, not a second one
        self.assertTrue(all(n.endswith('-2') for n in self.launcher.started))
        for name in list(self.launcher.units):
            if name.startswith(f'lane-{PR1[:12]}-kit-1'):
                del self.launcher.units[name]
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'neutral')  # a lost retry: no third run, Actions counts

    def test_a_lost_journal_never_hides_a_real_failure(self):
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-1', 1), {'state': 'done', 'exit': 1})
        self.tick()                                       # failure posted; the other parts still run
        self.state = empty()
        self.tick()
        self.launcher.pass_all()
        for _ in range(3):
            self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')
        self.assertEqual(len(self.gh.checks_of(PR1)), 1)

    def test_a_failure_not_yet_posted_survives_a_lost_journal(self):
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-1', 1), {'state': 'done', 'exit': 1})
        self.state = empty()                              # lost before a tick read it
        started = list(self.launcher.started)
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')
        self.assertEqual(self.launcher.started, started)  # the running units are found again, none restarted
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'failure')

    def test_a_lost_journal_reads_a_failed_setup_as_lost_and_another_commit_as_none(self):
        """Rebuilt after a lost journal: attempt 1's `error` gives the one retry, attempt 2's gives Actions; a unit
        of another commit (the same 12 hex) is no unit of this job: the retry."""
        self.tick()
        self.launcher.finish(self.unit(PR1, 'kit-1', 1), {'state': 'error', 'why': 'setup'})
        self.launcher.finish(self.unit(PR1, 'kit-2', 1), {'state': 'done', 'sha': PR1[:12] + 'e' * 28, 'exit': 1})
        self.state = empty()
        self.tick()
        jobs = self.state['heads'][PR1]['jobs']
        for key in ('kit:1', 'kit:2'):
            with self.subTest(key=key):
                self.assertEqual(jobs[key]['attempt'], 2)
                self.assertNotEqual(jobs[key]['state'], 'failed')
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)
        self.assertNotEqual(self.conclusion(PR1), 'failure')
        self.launcher.finish(self.unit(PR1, 'kit-1', 2), {'state': 'error', 'why': 'setup'})
        self.state = empty()
        self.tick()
        self.assertEqual(self.state['heads'][PR1]['jobs']['kit:1']['state'], 'fallback')

    def test_a_lost_journal_with_retries_running_starts_no_name_twice(self):
        self.tick()
        del self.launcher.units[self.unit(PR1, 'workflows-1', 1)]
        self.tick()
        self.assertIn(self.unit(PR1, 'workflows-1', 2), self.launcher.started)
        self.state = empty()
        self.tick()
        self.assertEqual(self.launcher.refused, [])
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))
        jobs = self.state['heads'][PR1]['jobs']
        self.assertEqual((jobs['workflows:1']['attempt'], jobs['workflows:1']['state']), (2, 'running'))
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')

    def test_a_restored_journal_never_turns_a_posted_failure_into_success(self):
        self.tick()
        for name in self.units_of(MAIN):
            self.launcher.finish(name, {'state': 'done', 'exit': 1})
        before = copy.deepcopy(self.state)
        self.tick()
        self.assertEqual(self.conclusion(MAIN), 'failure')
        self.state = before                               # a journal from before that tick, its units pruned
        for name in self.units_of(MAIN):
            del self.launcher.units[name]
        self.tick()
        self.tick()
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(MAIN), 'failure')
        self.assertTrue(any(line.startswith(f'KEPT {MAIN[:12]}') for line in self.lines))
        entry = next(e for e in self.state['history'] if e['sha'] == MAIN)
        self.assertEqual((entry['conclusion'], entry['actions']), ('failure', 'none'))

    def test_a_tick_killed_after_a_start_starts_no_name_twice(self):
        self.tick()
        planned = next(s for s in self.saved if PR1 in s['heads'] and all(
            j['state'] == 'queued' for j in s['heads'][PR1]['jobs'].values()))
        self.state = copy.deepcopy(planned)              # killed before the starts were written
        for _ in range(lane.START_TRIES + 1):
            self.tick()
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))
        self.assertTrue(self.launcher.refused)           # the launcher refused the names that exist
        jobs = self.state['heads'][PR1]['jobs'].values()
        self.assertEqual({(j['attempt'], j['state'], j['tries']) for j in jobs}, {(1, 'running', 0)})  # adopted
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')  # attempt 1's own complete records

    def test_the_journal_is_saved_after_each_start_and_each_verdict(self):
        self.tick()
        self.assertGreaterEqual(len(self.saved), 2 + 6)  # two heads planned, six starts
        self.launcher.pass_all()
        self.tick()
        self.assertTrue(any(s['history'] and s['history'][-1]['sha'] == MAIN for s in self.saved))

    def test_a_check_that_cannot_be_posted_starts_nothing(self):
        self.gh.fail.add('create_check')
        self.assertGreater(self.tick(), 0)
        self.assertEqual(self.launcher.started, [])
        self.assertEqual(self.state['heads'], {})
        self.gh.fail.clear()
        self.tick()
        self.assertEqual(len(self.launcher.started), 6)

    def test_a_verdict_that_cannot_be_posted_is_posted_on_the_next_tick(self):
        self.tick()
        self.launcher.pass_all()
        self.gh.fail.add('update_check')
        self.tick()
        self.assertIn(PR1, self.state['heads'])
        self.gh.fail.clear()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')

    def test_a_rate_limit_stops_every_later_call_of_the_tick(self):
        self.tick()
        self.gh.prs.append(pr(2, PR2, 'two'))
        self.gh.limited.add('actions_runs')
        self.gh.calls.clear()
        self.assertGreater(self.tick(), 0)
        self.assertEqual(self.gh.calls.count('actions_runs'), 1)
        self.launcher.pass_all()
        self.gh.calls.clear()
        self.gh.limited = {'graphql'}
        self.tick()
        self.assertEqual(self.gh.calls[-1], 'graphql')     # the verdicts went first; nothing after the limit

    def test_E_lease_out_then_journal_lost_before_the_retry_starts_gets_the_retry(self):
        self.tick()
        self.launcher.refuse = True                       # no free runner user
        self.tick(minutes=40)                             # leases out: attempt 1 stopped, attempt 2 refused
        self.assertIn(self.unit(PR1, 'kit-1', 1), self.launcher.stopped)
        self.assertNotIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)
        self.launcher.refuse = False
        self.state = empty()                              # journal lost
        self.tick()                                       # rebuilt from the in_progress check
        self.assertEqual(self.conclusion(PR1), 'in_progress')
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)     # the one retry, as with the journal
        self.launcher.pass_all()
        self.tick()
        self.assertEqual((self.conclusion(MAIN), self.conclusion(PR1)), ('success', 'success'))
        self.assertFalse(any(line.startswith('FAILED') for line in self.lines))
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))

    def test_F_cancel_let_go_then_reopened_at_the_same_commit_is_not_judged_on_its_stopped_units(self):
        self.tick()
        self.gh.prs = []                                  # closed: its jobs are stopped
        self.gh.fail.add('update_check')
        for _ in range(lane.CANCEL_TRIES):
            self.tick()
        self.assertNotIn(PR1, self.state['heads'])        # let go, its check still in progress
        self.assertIn(self.unit(PR1, 'kit-1', 1), self.launcher.stopped)
        self.gh.fail.clear()
        self.gh.prs = [pr(1, PR1, 'one')]                 # reopened at the same commit
        self.tick()
        self.assertEqual(len(self.gh.checks_of(PR1)), 1)  # the same check, rebuilt
        self.assertEqual(self.conclusion(PR1), 'in_progress')
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.started)
        self.launcher.pass_all()
        self.tick()
        self.assertEqual(self.conclusion(PR1), 'success')
        self.assertFalse(any(line.startswith(f'FAILED {PR1[:12]}') for line in self.lines))
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))

    def test_a_stopped_retry_then_a_lost_journal_falls_back_to_actions(self):
        self.tick()
        self.tick(minutes=40)                             # attempt 1 out: stopped, attempt 2 started
        self.launcher.pass_all()
        self.launcher.finish(self.unit(PR1, 'kit-1', 2), {'state': 'running'})      # only PR1's kit:1 hangs
        self.gh.fail.add('update_check')
        self.tick(minutes=40)                             # attempt 2 out too: stopped; the verdict is refused
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.stopped)
        self.gh.fail.clear()
        self.state = empty()                              # journal lost
        for _ in range(lane.START_TRIES + 1):
            self.tick()
        self.assertEqual(self.conclusion(PR1), 'neutral')  # never failure, never success; Actions counts
        self.assertIn(self.unit(PR1, 'kit-1', 2), self.launcher.refused)
        self.assertEqual(len(self.launcher.started), len(set(self.launcher.started)))

    def test_broken_or_old_journal_files_are_read_as_empty(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'state.json')
            for text in ('{', '[]', '{"version": 0, "heads": {}, "history": []}',
                         '{"version": 1, "heads": {}, "history": []}', '{"version": true, "heads": {}, "history": []}'):
                with open(path, 'w') as f:
                    f.write(text)
                lines = []
                self.assertEqual(cli.read_state(d, lines.append), empty())
                self.assertIn('rebuild', lines[0])
            cli.write_state(d, self.state)
            self.assertEqual(cli.read_state(d, print), self.state)
            self.assertFalse(os.path.exists(path + '.tmp'))


class Command(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(__import__('shutil').rmtree, self.dir)
        self.config = os.path.join(self.dir, 'config.json')
        self.write(CFG)
        self.apps = os.path.join(self.dir, 'gh-apps')
        os.makedirs(os.path.join(self.apps, 'apps'))
        self.host({'version': 1, 'agent_users': [USER]}, ci={'app_id': APP, 'installation_id': 1, 'repo': REPO})

    def write(self, cfg):
        with open(self.config, 'w') as f:
            json.dump(cfg, f)

    def host(self, config=None, **apps):
        if config is not None:
            with open(os.path.join(self.apps, 'config.json'), 'w') as f:
                json.dump(config, f)
        for name, app in apps.items():
            with open(os.path.join(self.apps, 'apps', f'{name}.json'), 'w') as f:
                f.write(app if isinstance(app, str) else json.dumps(app))

    def run_main(self, *args, gh=None, launcher=None, now=T0):
        lines = []
        code = cli.main([*args, '--config', self.config, '--state-dir', os.path.join(self.dir, 's')],
                        gh=gh, launcher=launcher, now=now, log=lines.append, gh_apps=self.apps, user=USER)
        return code, lines

    def test_bad_configs_are_refused(self):
        for bad in ({'repo': 'nope'}, {'mode': 'own'}, {'appId': 0}, {'auth': {'ghAs': 'gh-as'}},
                    {'launch': ['sudo']}, {'maxJobs': 0}, {'leaseMinutes': 999}, {'extra': 1},
                    {'checkName': 'a\nb'},
                    {'version': True}):
            with self.subTest(bad=bad):
                self.write({**CFG, **bad})
                self.assertEqual(self.run_main('tick')[0], 2)

    def test_a_host_that_others_share_is_refused(self):
        for what, change in {
                'another agent user': lambda: self.host({'version': 1, 'agent_users': [USER, 'agent']}),
                'a second app for the repo': lambda: self.host(other={'app_id': 5, 'repo': REPO}),
                'another app id': lambda: self.host(ci={'app_id': APP + 1, 'repo': REPO}),
                'a broken app file': lambda: self.host(other='{'),
                'no gh-apps': lambda: __import__('shutil').rmtree(self.apps)}.items():
            with self.subTest(what):
                self.setUp()
                change()
                gh = FakeGitHub()
                code, lines = self.run_main('tick', gh=gh, launcher=FakeLauncher())
                self.assertEqual((code, gh.calls), (2, []))
                self.assertTrue(lines[-1].startswith('ERROR host'))
        self.setUp()
        self.host(other={'app_id': 5, 'repo': 'o/else'})        # an app for another repository is no matter
        self.assertEqual(self.run_main('tick', gh=FakeGitHub(), launcher=FakeLauncher())[0], 0)

    def test_mode_off_runs_nothing(self):
        self.write({**CFG, 'mode': 'off'})
        gh = FakeGitHub()
        code, lines = self.run_main('tick', gh=gh, launcher=FakeLauncher())
        self.assertEqual((code, gh.calls), (0, []))

    def test_a_tick_writes_the_journal_and_status_shows_its_rows(self):
        gh, launcher = FakeGitHub(), FakeLauncher()
        self.assertEqual(self.run_main('tick', gh=gh, launcher=launcher)[0], 0)
        with open(os.path.join(self.dir, 's', 'state.json')) as f:
            self.assertEqual(json.load(f)['version'], cli.JOURNAL)
        with mock.patch('builtins.print') as out:
            self.assertEqual(cli.main(['status', '--json', '--state-dir', os.path.join(self.dir, 's')]), 0)
        rows = json.loads(out.call_args[0][0])
        self.assertEqual(len(rows), 6)
        self.assertEqual({r['state'] for r in rows}, {'running'})

    def test_a_rate_limited_tick_reads_no_parity(self):
        gh, launcher = FakeGitHub(), FakeLauncher()
        self.run_main('tick', gh=gh, launcher=launcher)
        launcher.pass_all()
        self.run_main('tick', gh=gh, launcher=launcher, now=T0 + datetime.timedelta(minutes=1))
        gh.calls.clear()
        gh.limited.add('graphql')
        code, lines = self.run_main('tick', gh=gh, launcher=launcher, now=T0 + datetime.timedelta(minutes=30))
        self.assertEqual((code, gh.calls), (1, ['graphql']))
        self.assertIn('no parity reads', lines[-1])

    def test_a_second_tick_while_one_holds_the_lock_does_nothing(self):
        import fcntl
        os.makedirs(os.path.join(self.dir, 's'))
        with open(os.path.join(self.dir, 's', 'lock'), 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            gh = FakeGitHub()
            code, lines = self.run_main('tick', gh=gh, launcher=FakeLauncher())
        self.assertEqual((code, gh.calls), (0, []))
        self.assertIn('another tick', lines[0])


class RedCheck(unittest.TestCase):
    """Each guard of the verdict, broken in turn: some test then fails."""

    def fails(self, target, replacement, tests, where=lane):
        with mock.patch.object(where, target, replacement):
            suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(t, sys.modules[__name__])
                                       for t in tests)
            res = unittest.TestResult()
            suite.run(res)
        self.assertTrue(res.failures or res.errors, f'{target} broken, yet {tests} pass')

    def test_a_judge_that_trusts_exit_0(self):
        self.fails('judge', lambda res, *a: ('passed', '') if res['exit'] == 0 else ('failed', ''),
                   ['Verdict.test_records_of_another_commit', 'Verdict.test_exit_0_without_records'])

    def test_a_verdict_that_counts_fallback_as_pass(self):
        real = lane.verdict
        self.fails('verdict', lambda head: ('success', 'x') if real(head)[0] == 'neutral' else real(head),
                   ['Lost.test_a_unit_gone_without_a_result_gets_one_retry_then_actions_counts'])

    def test_a_lose_that_retries_for_ever(self):
        def lose(job, why, log, sha):
            job.update(attempt=job['attempt'] + 1, state='queued', name=None, tries=0)
        self.fails('lose', lose, ['Lost.test_a_unit_gone_without_a_result_gets_one_retry_then_actions_counts'])

    def test_a_record_check_that_trusts_the_status(self):
        self.fails('record_problems', lambda r: [] if r.get('status') == 0 else ['x'],
                   ['Verdict.test_only_a_complete_record_of_this_run_passes'])

    def test_a_witness_that_trusts_everyone(self):
        self.fails('witness', lambda self, sha, h, trust: None,
                   ['Trust.test_a_head_pushed_or_run_by_another_login_is_refused',
                    'Trust.test_a_push_to_another_branch_or_by_the_upstream_sync_is_refused'], where=lane.Lane)

    def test_a_snapshot_that_trusts_every_author(self):
        real = lane.snapshot
        self.fails('snapshot', lambda data, repo, actors: real(data, repo, ['owner', 'mallory']),
                   ['Trust.test_a_pull_request_opened_by_another_login_is_never_run'])

    def test_a_complete_that_overwrites_what_github_has(self):
        def complete(self, head, conclusion, title):
            self.gh.update_check(head['check'], {'status': 'completed', 'conclusion': conclusion})
            return conclusion
        self.fails('complete', complete, ['State.test_a_restored_journal_never_turns_a_posted_failure_into_success',
                                          'Superseded.test_a_posted_failure_stays_a_failure_when_the_head_goes'],
                   where=lane.Lane)


if __name__ == '__main__':
    unittest.main()
