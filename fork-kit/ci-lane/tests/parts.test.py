"""ci-lane's pieces at their edges: the plan reader's refusals, the gh-as client and the launcher contract (the argv
and stdin it sends, what it accepts back), each on a fake subprocess. No network, no root.

  python3 -I -B fork-kit/ci-lane/tests/parts.test.py
"""
import json, os, subprocess, sys, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
sys.dont_write_bytecode = True
from cilane import lane, plan as plans  # noqa: E402
from cilane.github import ApiError, GhAs  # noqa: E402

PART = {'name': 'kit', 'job': 'kit_tests', 'check': 'Kit {shard}', 'step': 'K', 'args': ['fork-kit/'],
        'shards': 2, 'lane': True}


def plan_text(*parts, **top):
    return json.dumps({'version': 1, 'workflow': '.github/workflows/fork-tests.yml', 'parts': list(parts), **top})


class Plan(unittest.TestCase):
    def test_a_good_plan(self):
        p = plans.parse(plan_text(PART, {**PART, 'name': 'w', 'check': 'W', 'shards': 1},
                                  {**PART, 'name': 'r', 'check': 'R', 'shards': 1, 'lane': False, 'why': 'root'}))
        self.assertEqual([j.key for j in p.jobs], ['kit:1', 'kit:2', 'w:1'])
        self.assertEqual([j.actions_check for j in p.jobs], ['Kit 1', 'Kit 2', 'W'])
        self.assertEqual(p.left, [('r', 'root')])
        self.assertEqual([j.args for j in p.jobs], [('fork-kit/',)] * 3)
        self.assertEqual(p.checks, {'Kit 1', 'Kit 2', 'W', 'R'})     # the Actions checks, those left too

    def test_a_run_call_may_stay_on_actions(self):
        p = plans.parse(plan_text(PART, {**PART, 'name': 'r', 'check': 'R', 'shards': 1, 'args': ['--run', 'x'],
                                         'lane': False, 'why': 'a --run call'}))
        self.assertEqual(p.left, [('r', 'a --run call')])

    def test_refused(self):
        bad = {
            'not JSON': '{',
            'version 2': plan_text(PART).replace('"version": 1', '"version": 2'),
            'version true': plan_text(PART).replace('"version": 1', '"version": true'),
            'a --run call on the lane': plan_text({**PART, 'args': ['--run', 'x.test.py'], 'shards': 1,
                                                   'check': 'Kit'}),
            'an option on the lane': plan_text({**PART, 'args': ['-x', 'fork-kit/']}),
            'an unknown top key': plan_text(PART, extra=1),
            'no parts': plan_text(),
            'an unknown part key': plan_text({**PART, 'env': 'x'}),
            'a name twice': plan_text(PART, PART),
            'a bad name': plan_text({**PART, 'name': 'Kit'}),
            'args not words': plan_text({**PART, 'args': ['a b']}),
            'no args': plan_text({**PART, 'args': []}),
            'shards 0': plan_text({**PART, 'shards': 0}),
            'shards and no {shard}': plan_text({**PART, 'check': 'Kit'}),
            '{shard} and no shards': plan_text({**PART, 'shards': 1}),
            'lane not a bool': plan_text({**PART, 'lane': 1}),
            'left without why': plan_text({**PART, 'lane': False}),
            'too large': plan_text({**PART, 'why': 'x' * 70000}),
        }
        for what, text in bad.items():
            with self.subTest(what), self.assertRaises(plans.PlanError):
                plans.parse(text)


class Recorder:
    def __init__(self, code=0, out='', err=''):
        self.code, self.out, self.err, self.calls = code, out, err, []

    def __call__(self, args, **kw):
        self.calls.append((args, kw))
        return subprocess.CompletedProcess(args, self.code, self.out, self.err)


class Client(unittest.TestCase):
    def test_calls_gh_as_for_the_one_repository_with_the_body_on_stdin(self):
        run = Recorder(out='{"id": 7}')
        gh = GhAs('/usr/local/bin/gh-as', '/home/lane', 'o/r', run=run)
        self.assertEqual(gh.create_check({'name': 'x'}), 7)
        args, kw = run.calls[0]
        self.assertEqual(args, ['/usr/local/bin/gh-as', '--repo', 'o/r', 'gh', 'api', '--method', 'POST',
                                'repos/o/r/check-runs', '--input', '-'])
        self.assertEqual(json.loads(kw['input']), {'name': 'x'})
        self.assertEqual(kw['env'], {'PATH': '/usr/bin:/bin', 'HOME': '/home/lane', 'LANG': 'C.UTF-8'})

    def test_errors_say_their_status_and_rate_limits(self):
        gh = GhAs('/g', '/h', 'o/r', run=Recorder(1, err='gh: API rate limit exceeded (HTTP 403)'))
        with self.assertRaises(ApiError) as e:
            gh.api('GET', 'x')
        self.assertTrue(e.exception.rate_limited)
        self.assertEqual(e.exception.status, 403)

    def test_a_missing_plan_file_is_none_and_other_errors_raise(self):
        self.assertIsNone(GhAs('/g', '/h', 'o/r', run=Recorder(1, err='Not Found (HTTP 404)')).file_at('p', 'a' * 40))
        with self.assertRaises(ApiError):
            GhAs('/g', '/h', 'o/r', run=Recorder(1, err='(HTTP 500)')).file_at('p', 'a' * 40)
        got = GhAs('/g', '/h', 'o/r', run=Recorder(out='{"encoding": "base64", "content": "aGk="}'))
        self.assertEqual(got.file_at('p', 'a' * 40), 'hi')

    def test_only_our_apps_checks_of_that_name_and_commit(self):
        sha = 'a' * 40
        runs = [{'id': 1, 'name': 'n', 'head_sha': sha, 'app': {'id': 5}},
                {'id': 2, 'name': 'n', 'head_sha': sha, 'app': {'id': 6}},      # another App: never ours
                {'id': 3, 'name': 'm', 'head_sha': sha, 'app': {'id': 5}},
                {'id': 4, 'name': 'n', 'head_sha': 'b' * 40, 'app': {'id': 5}}]
        gh = GhAs('/g', '/h', 'o/r', run=Recorder(out=json.dumps({'check_runs': runs})))
        self.assertEqual([r['id'] for r in gh.our_checks(sha, 'n', 5)], [1])

    def test_one_check_run_only_when_it_is_our_apps(self):
        ok = GhAs('/g', '/h', 'o/r', run=Recorder(out='{"id": 7, "app": {"id": 5}, "status": "completed"}'))
        self.assertEqual(ok.check(7, 5)['status'], 'completed')
        for out in ('{"id": 7, "app": {"id": 6}}', '{"id": 8, "app": {"id": 5}}', '[]'):
            with self.subTest(out=out), self.assertRaises(ApiError):
                GhAs('/g', '/h', 'o/r', run=Recorder(out=out)).check(7, 5)

    def test_a_ref_is_there_or_not(self):
        run = Recorder(out='{"ref": "refs/tags/fork-follow/synced/abc"}')
        self.assertTrue(GhAs('/g', '/h', 'o/r', run=run).ref_exists('tags/fork-follow/synced/abc'))
        self.assertEqual(run.calls[0][0][-1], 'repos/o/r/git/ref/tags/fork-follow/synced/abc')
        self.assertFalse(GhAs('/g', '/h', 'o/r', run=Recorder(1, err='Not Found (HTTP 404)')).ref_exists('tags/x'))
        for run in (Recorder(1, err='(HTTP 500)'), Recorder(out='{"ref": "refs/tags/xy"}')):
            with self.subTest(), self.assertRaises(ApiError):
                GhAs('/g', '/h', 'o/r', run=run).ref_exists('tags/x')

    def test_graphql_errors_raise(self):
        with self.assertRaises(ApiError):
            GhAs('/g', '/h', 'o/r', run=Recorder(out='{"errors": [{"message": "x"}]}')).graphql('q', {})


class Launcher(unittest.TestCase):
    JOB = plans.Job('kit', 2, 3, 'Kit {shard}', 'K', ['fork-kit/'])

    def test_start_sends_the_head_part_shard_and_attempt_on_stdin(self):
        run = Recorder()
        lane.Launcher(['/usr/bin/sudo', '-n', '/l'], run=run).start('lane-x-kit-2-1', 'a' * 40, self.JOB, 1)
        lane.Launcher(['/l'], run=run).start('lane-x-kit-2-6', 'a' * 40, self.JOB, 6)
        self.assertIn('FORK_LANE_ATTEMPT=6\n', run.calls[1][1]['input'])     # the run: check 3, attempt 2
        args, kw = run.calls[0]
        self.assertEqual(args, ['/usr/bin/sudo', '-n', '/l', 'lane-start', 'lane-x-kit-2-1'])
        self.assertEqual(kw['input'], f'FORK_LANE_SHA={"a" * 40}\nFORK_LANE_PART=kit\nFORK_LANE_SHARD=2/3\n'
                                      'FORK_LANE_ATTEMPT=1\n')

    def test_result_takes_the_launchers_answers_and_needs_their_commit(self):
        sha = 'a' * 40
        for out in (f'{{"state": "running", "sha": "{sha}"}}', '{"state": "gone"}',
                    f'{{"state": "error", "sha": "{sha}", "why": "setup"}}',
                    f'{{"state": "done", "sha": "{sha}", "exit": 0, "records": null}}'):
            with self.subTest(out=out):
                self.assertEqual(lane.Launcher(['/l'], run=Recorder(out=out)).result('n'), json.loads(out))
        for out, why in (('{"state": "running"}', 'no commit'), ('{"state": "done", "exit": 0}', 'no commit'),
                         (f'{{"state": "error", "sha": 1}}', 'no commit'), ('{"state": "lost"}', 'no state'),
                         (f'{{"state": "done", "sha": "{sha}"}}', 'without an exit')):
            with self.subTest(out=out), self.assertRaisesRegex(lane.LaunchError, why):
                lane.Launcher(['/l'], run=Recorder(out=out)).result('n')

    def test_the_unit_name_fits_the_launchers_rule(self):
        import re
        name = lane.unit_name('a' * 40, plans.Job('a' * 24, 10, 10, 'x {shard}', 's', ['x/']),
                              lane.run_number(lane.GENERATIONS, 2))
        self.assertRegex(name, re.compile(r'^[a-z0-9][a-z0-9-]{0,62}-[0-9]{1,20}$'))
        self.assertTrue(name.endswith('-10-6'))
        runs = [lane.run_number(g, a) for g in range(1, lane.GENERATIONS + 1) for a in (1, 2)]
        self.assertEqual(runs, list(range(1, 7)))         # no two runs of a commit share a name

    def test_the_launcher_has_the_lane_verbs_and_takes_what_this_lane_sends(self):
        """The launcher's side (.github/scripts/fork-fleet-launch.sh): its lane-start and lane-result verbs, its part
        rule the plan's, and every name and stdin line this lane makes one it accepts. A launcher without them (the
        base of #1157 phase 2b) fails here."""
        import re
        with open(os.path.join(KIT, '..', '..', '.github', 'scripts', 'fork-fleet-launch.sh'), encoding='utf-8') as f:
            text = f.read()
        case = text[text.index('case "${1-}:$#" in'):]
        self.assertRegex(case, r'\n  lane-start:2\) launch_job "\$2" lane ;;\n')
        self.assertRegex(case, r'\n  lane-result:2\) lane_result "\$2" ;;\n')

        def shell(name):
            return re.compile(re.search(rf"^{name}='\^(.*)\$'$", text, re.M).group(1))
        part, name_rule = shell('LANE_PART'), shell('LANE_NAME')
        self.assertEqual(part.pattern, plans.PART_NAME.pattern)
        runs = [lane.run_number(g, a) for g in range(1, lane.GENERATIONS + 1) for a in (1, 2)]
        attempt_rule = re.compile(re.search(r'FORK_LANE_SHARD\).*\n *\*\) \[\[ \$value =~ (\^.*\$) \]\] ;;',
                                            text).group(1))
        for job in (plans.Job('a' * 24, 10, 10, 'x {shard}', 's', ['x/']), self.JOB):
            for run in runs:                              # every run of a commit: a name and an attempt it takes
                with self.subTest(job=job.part, run=run):
                    self.assertRegex(lane.unit_name('0123456789abcdef' * 2 + '01234567', job, run), name_rule)
                    self.assertRegex(str(run), attempt_rule)
        run = Recorder()
        lane.Launcher(['/l'], run=run).start('n', 'a' * 40, self.JOB, 2)
        keys = re.search(r'\[\[ \$line =~ \^\((FORK_LANE_[A-Z_|]+)\)=\(\.\*\)\$ \]\]', text).group(1).split('|')
        self.assertEqual([line.split('=')[0] for line in run.calls[0][1]['input'].splitlines()], keys)

    def test_result_answers(self):
        sha = '"sha": "' + 'a' * 40 + '"'
        ok = lane.Launcher(['/l'], run=Recorder(out='{"state": "done", ' + sha + ', "exit": 0, "records": {}}'))
        self.assertEqual(ok.result('n')['exit'], 0)
        for out in ('', 'x', '{"state": "maybe"}', '{"state": "done", ' + sha + '}',
                    '{"state": "done", ' + sha + ', "exit": "0"}'):
            with self.subTest(out=out), self.assertRaises(lane.LaunchError):
                lane.Launcher(['/l'], run=Recorder(out=out)).result('n')
        with self.assertRaises(lane.LaunchError):
            lane.Launcher(['/l'], run=Recorder(1, err='die')).result('n')


if __name__ == '__main__':
    unittest.main()
