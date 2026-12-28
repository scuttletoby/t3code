#!/usr/bin/env python3
"""Tests of #862 S6, red main: fork-main-red.py names the merge that turned main's post-merge check red, tells a
flake from a clash, files one issue per clash and closes it on the next verified push. Against a fake GitHub API and
throwaway git repositories whose test files really run (the bisect's own checkout). Plus the jobs' wiring in
fork-tests.yml. Run: python3 <this>."""
import importlib.util, json, os, pathlib, subprocess, sys, tempfile, unittest

import yaml

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORKFLOW = ROOT / '.github/workflows/fork-tests.yml'
spec = importlib.util.spec_from_file_location('fork_main_red', HERE / 'fork-main-red.py')
mr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr)

GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
BASE_ENV = {k: v for k, v in os.environ.items() if not k.startswith(('GITHUB_', 'GIT_', 'GH_'))}
REPO = 'o/r'
RUN_ID = 900
TEST = 'tools/x.test.py'
# A test file that passes while value.txt says ok.
TEST_CODE = ("import pathlib, sys\n"
             "sys.exit(0 if (pathlib.Path(__file__).parent / 'value.txt').read_text().strip() == 'ok' else 1)\n")


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, env={**BASE_ENV, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


class Repo:
    def __init__(self, path):
        self.path = path
        git(path, 'init', '-q', '-b', 'main')

    def commit(self, subject, files):
        for name, text in files.items():
            (self.path / name).parent.mkdir(parents=True, exist_ok=True)
            (self.path / name).write_text(text)
        git(self.path, 'add', '-A')
        git(self.path, 'commit', '-q', '-m', subject)
        return git(self.path, 'rev-parse', 'HEAD')

    def rev_parse(self, *args):
        return git(self.path, *args)


def run(rid, head, conclusion='success'):
    return {'id': rid, 'event': 'push', 'head_sha': head, 'status': 'completed', 'conclusion': conclusion,
            'path': '.github/workflows/fork-tests.yml', 'head_repository': {'full_name': REPO},
            'run_started_at': f'2026-12-22T10:{rid % 60:02d}:00Z', 'html_url': f'https://github.com/{REPO}/actions/runs/{rid}'}


def verified_job(passed=True):
    return {'name': 'fork-ci-result', 'conclusion': 'success',
            'steps': [{'name': 'Main verified', 'conclusion': 'success' if passed else 'skipped'}]}


class Fake:
    """GitHub's API: the run list and job lists, this run's jobs and their annotations, and the issues."""

    def __init__(self, runs=(), jobs=None, annotations=None, issues=None):
        self.runs, self.jobs, self.annotations = list(runs), jobs or {}, annotations or {}
        self.issues = list(issues or [])
        self.calls = []

    def get(self, path):
        return self.call('GET', path)

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == 'GET' and path.startswith('actions/workflows/fork-tests.yml/runs?'):
            return {'workflow_runs': self.runs}
        if method == 'GET' and path.startswith('actions/runs/'):
            rid = int(path.split('/')[2])
            return {'jobs': self.jobs.get(rid, [])}
        if method == 'GET' and path.startswith('check-runs/'):
            return self.annotations.get(int(path.split('/')[1]), [])
        if method == 'GET' and path.startswith('issues?'):
            return [i for i in self.issues if i['state'] == 'open']
        if method == 'POST' and path == 'issues':
            issue = {'number': 100 + len(self.issues), 'state': 'open', 'user': {'login': mr.BOT}, **body}
            self.issues.append(issue)
            return issue
        if method == 'POST' and path.endswith('/comments'):
            return {}
        if method == 'PATCH' and path.startswith('issues/'):
            n = int(path.split('/')[1])
            next(i for i in self.issues if i['number'] == n).update(body)
            return {}
        raise AssertionError(f'unexpected API call {method} {path}')

    def made(self, method, prefix=''):
        return [(p, b) for m, p, b in self.calls if m == method and p.startswith(prefix)]


def red_job(jid, name='Fork tooling tests'):
    return {'id': jid, 'name': name, 'conclusion': 'failure'}


class Range(unittest.TestCase):
    """L green, then three merges; the 2nd breaks the test; this push (the 3rd) is red."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(pathlib.Path(self.tmp.name))
        r = self.repo
        self.L = r.commit('base (#10)', {TEST: TEST_CODE, 'tools/value.txt': 'ok\n', 'a.txt': '0'})
        self.m1 = r.commit('feat: one (#11)', {'a.txt': '1'})
        self.m2 = r.commit('feat: two @someone `x` (#12)', {'tools/value.txt': 'bad\n'})
        self.m3 = r.commit('feat: three (#13)', {'a.txt': '3'})
        self.env = {'RUN_ID': str(RUN_ID), 'RUN_ATTEMPT': '1', 'SHA': self.m3, 'GITHUB_REPOSITORY': REPO}
        self.api = Fake(runs=[run(RUN_ID, self.m3, 'failure'), run(801, self.L)],
                        jobs={801: [verified_job()], RUN_ID: [red_job(7), red_job(8, 'fork-ci-result')]},
                        annotations={
                            7: [{'annotation_level': 'failure', 'path': TEST, 'title': '',
                                 'message': f'{TEST} failed (exit 1): Value.test_ok'},
                                {'annotation_level': 'failure', 'path': '.github', 'message': 'Process completed'}],
                            8: [{'annotation_level': 'failure', 'path': 'other/y.test.py', 'message': 'follower'}]})

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self):
        return mr.find(self.env, self.api, '', rev_parse=self.repo.rev_parse)

    def checkout(self):
        return mr.Checkout(str(self.repo.path), '', BASE_ENV)

    def test_three_merges_the_second_breaks_the_file_names_the_second(self):
        plan = self.plan()
        self.assertEqual(plan['files'], {TEST: ['Value.test_ok']})   # the follower job's annotation is left out
        self.assertEqual([m['sha'] for m in plan['merges']], [self.m1, self.m2, self.m3])
        verdict = mr.bisect(plan, self.checkout().run)
        self.assertEqual(verdict['kind'], 'clash')
        self.assertEqual(verdict['culprit'], {'sha': self.m2, 'pr': 12, 'title': 'feat: two @someone `x`'})
        self.assertEqual(verdict['files'], [TEST])
        verdict['other'] = mr.other_side(verdict, self.repo.rev_parse)
        self.assertEqual([m['sha'] for m in verdict['other'][TEST]], [self.L])
        # One issue, by its exact title; run again, nothing new.
        env = {'RESULT': 'failure', 'VERDICT': json.dumps(verdict)}
        mr.issues(env, self.api, {})
        mr.issues(env, self.api, {})
        made = self.api.made('POST', 'issues')
        self.assertEqual([b['title'] for _, b in made], [f'Main red: {TEST} since #12'])
        body = made[0][1]['body']
        self.assertIn(f'<!-- fork-main-red culprit={self.m2} pr=12 -->', body)
        self.assertIn("`feat: two @someone 'x'`", body)   # a title is data: in a code span, no mention, no break-out

    def test_a_break_the_verified_commit_never_ran_names_the_merge_before_it(self):
        # The verified run ran only its own change's tests (#3105): a break older than it is still found, by running.
        m4 = self.repo.commit('feat: four (#14)', {'a.txt': '4'})
        self.api.runs = [run(802, self.m3)]
        self.api.jobs[802] = [verified_job()]
        plan = mr.find({**self.env, 'SHA': m4}, self.api, '', rev_parse=self.repo.rev_parse)
        self.assertEqual([m['sha'] for m in plan['merges']], [m4])
        verdict = mr.bisect(plan, self.checkout().run)
        self.assertEqual((verdict['kind'], verdict['culprit']['sha']), ('clash', self.m2))
        self.assertIn('did not run', mr.red_body(verdict, TEST))

    def test_a_file_red_on_every_commit_read_names_no_culprit(self):
        verdict = mr.bisect(self.plan(), lambda sha, files: {f: (1, '') for f in files})
        self.assertEqual(verdict['kind'], 'none')
        self.assertIsNone(mr.valid_verdict(verdict))

    def test_a_file_that_passes_on_the_second_try_is_a_flake_with_no_culprit_issue(self):
        plan = {**self.plan(), 'merges': [{'sha': self.m1, 'pr': 11, 'title': 'feat: one'}]}
        verdict = mr.bisect(plan, self.checkout().run)
        self.assertEqual(verdict['kind'], 'flake')
        mr.issues({'RESULT': 'failure', 'VERDICT': json.dumps(verdict)}, self.api, {})
        self.assertEqual([b['title'] for _, b in self.api.made('POST', 'issues')], [f'Main flake: {TEST}'])
        self.api.issues.clear()
        self.api.calls.clear()
        mr.issues({'RESULT': 'failure', 'VERDICT': json.dumps(verdict)}, self.api, {TEST: 1678})
        self.assertEqual(self.api.made('POST', 'issues'), [])   # a listed flake has its issue already

    def test_a_red_run_with_no_failing_test_file_names_no_culprit(self):
        self.api.annotations = {7: [{'annotation_level': 'failure', 'path': '.github', 'message': 'build failed'}]}
        plan = self.plan()
        self.assertEqual((plan['files'], plan['merges']), ({}, []))
        verdict = mr.bisect(plan, lambda sha, files: self.fail('ran a test'))
        self.assertEqual(verdict['kind'], 'none')
        self.assertIsNone(mr.valid_verdict(verdict))
        mr.issues({'RESULT': 'failure', 'VERDICT': json.dumps(verdict)}, self.api, {})
        self.assertEqual(self.api.made('POST'), [])

    def test_a_failed_fork_test_record_is_a_failing_file(self):
        self.api.annotations = {}
        with tempfile.TemporaryDirectory() as d:
            leg = pathlib.Path(d, 'fork-test-records-tooling_tests-0-1')
            leg.mkdir()
            rows = [{'key': TEST, 'test': TEST, 'status': 1, 'failed': 1},
                    {'key': 'tools/ok.test.py', 'test': 'tools/ok.test.py', 'status': 0, 'failed': 0}]
            (leg / 'part.json').write_text(json.dumps({'v': 1, 'run_id': str(RUN_ID), 'run_attempt': 1, 'results': rows}))
            (leg / 'old.json').write_text(json.dumps({'v': 1, 'run_id': str(RUN_ID), 'run_attempt': 2, 'results': [
                {'test': 'tools/later.test.py', 'status': 1}]}))
            plan = mr.find(self.env, self.api, d, rev_parse=self.repo.rev_parse)
        self.assertEqual(list(plan['files']), [TEST])

    def test_no_verified_commit_names_no_culprit(self):
        self.api.jobs[801] = [verified_job(passed=False)]
        plan = self.plan()
        self.assertEqual(plan['merges'], [])
        self.assertEqual(mr.bisect(plan, lambda sha, files: self.fail('ran a test'))['kind'], 'none')

    def test_the_next_verified_push_closes_the_open_main_red_issue(self):
        marker = mr.MARKER.format(sha=self.m2, pr=12)
        self.api.issues = [
            {'number': 5, 'state': 'open', 'title': f'Main red: {TEST} since #12', 'body': f'x\n{marker}'},
            {'number': 6, 'state': 'open', 'title': 'Main red: by hand', 'body': 'no marker'},
            {'number': 7, 'state': 'open', 'title': f'Main flake: {TEST}', 'body': mr.FLAKE_MARKER}]
        url = f'https://github.com/{REPO}/actions/runs/950'
        mr.issues({'RESULT': 'success', 'VERIFIED': 'since', 'RUN_URL': url, 'SHA': self.m3}, self.api, {})
        self.assertEqual({i['number']: i['state'] for i in self.api.issues}, {5: 'closed', 6: 'open', 7: 'open'})
        comments = self.api.made('POST', 'issues/5/comments')
        self.assertEqual(len(comments), 1)
        self.assertIn(url, comments[0][1]['body'])
        self.api.calls.clear()
        mr.issues({'RESULT': 'success', 'VERIFIED': '', 'RUN_URL': url}, self.api, {})   # not a verified push run
        self.assertEqual(self.api.made('PATCH'), [])

    def test_a_verdict_that_is_not_the_bisects_shape_files_nothing(self):
        for bad in ({'kind': 'clash', 'culprit': {'sha': 'x', 'pr': 1, 'title': 't'}, 'files': [TEST]},
                    {'kind': 'clash', 'culprit': {'sha': self.m2, 'pr': 1, 'title': 't'}, 'files': ['a b; rm']},
                    {'kind': 'other'}, 'not json'):
            mr.issues({'RESULT': 'failure', 'VERDICT': bad if isinstance(bad, str) else json.dumps(bad)}, self.api, {})
        self.assertEqual(self.api.made('POST'), [])


class Wiring(unittest.TestCase):
    def setUp(self):
        self.jobs = yaml.safe_load(WORKFLOW.read_text())['jobs']

    def test_the_jobs_run_on_a_red_push_to_main_only_and_only_the_issue_job_writes(self):
        red, issue = self.jobs['main_red'], self.jobs['main_red_issue']
        self.assertIn("needs.fork_ci_result.result == 'failure'", red['if'])
        for job in (red, issue):
            self.assertIn("github.repository_id == '1455037189'", job['if'])
            self.assertIn('(always() && ', job['if'])
            self.assertIn("needs.changes.outputs.main_verify != ''", job['if'])   # a push to main, never a release
        self.assertEqual(red['permissions'], {'actions': 'read', 'checks': 'read', 'contents': 'read'})
        self.assertEqual(issue['permissions'], {'issues': 'write'})
        bisect = next(s for s in red['steps'] if s.get('id') == 'bisect')
        self.assertFalse([k for k in bisect.get('env', {}) if 'TOKEN' in k])
        checkout = issue['steps'][0]
        self.assertEqual(checkout['with']['sparse-checkout'].split(),
                         ['/.github/scripts/fork-main-red.py', '/.github/fork-known-flakes.json'])
        self.assertEqual([s.get('run', '').strip() for s in issue['steps'][1:]],
                         ['python3 -I .github/scripts/fork-main-red.py issues'])


if __name__ == '__main__':
    unittest.main()
