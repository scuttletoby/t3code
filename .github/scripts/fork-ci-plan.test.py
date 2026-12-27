#!/usr/bin/env python3
"""The plan file (.github/fork-ci-plan.json) and Fork tests (.github/workflows/fork-tests.yml) name the same parts.

The plan file is what the own CI lane (fork-kit/ci-lane, issue #1157 phase 2) runs: each part is one
`node .github/scripts/fork-ci-tests.cjs ARGS` call of fork-tests.yml, with the job, the job's check name and the
step it is in, and its shards. One plan, two runners: a call added, changed, moved or resharded in the workflow
without the plan (or the other way round) fails here, so the lane can never run a different set of tests than
Actions and still be compared with it. The lane reads the plan at the commit it tests, through the kit's own
reader, which must accept this file too. Nothing else may change what a call runs either: a call step has only a
name, its env (the records folder, the shard where the job is sharded, and the `changes` job's tooling selection,
#1390: on a pull request run Actions may run only the tests the change can affect, the lane runs them all, so a
narrowed run is never a false pass of the lane's) and the call; the job and the workflow
set no env, defaults, container or services; words before the call (VAR=value) are only for a part the lane leaves
to Actions. Run: python3 <this>.
"""
import copy, json, os, re, shlex, sys, unittest

import yaml

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PLAN = os.path.join(ROOT, '.github', 'fork-ci-plan.json')
sys.path.insert(0, os.path.join(ROOT, 'fork-kit', 'ci-lane', 'lib'))
from cilane import plan as kit_plan  # noqa: E402

CALL = 'node .github/scripts/fork-ci-tests.cjs'
SCRIPT = 'fork-ci-tests.cjs'
SHARD_ENV = '${{ matrix.shard }}/${{ strategy.job-total }}'
RECORDS_ENV = '${{ runner.temp }}/fork-test-records'
SELECT_ENV = '${{ needs.changes.outputs.tooling }}'
SPLIT_ENV = '${{ needs.changes.outputs.split }}'
CALL_ENV = {'FORK_CI_TEST_SPLIT', 'FORK_CI_TEST_RECORDS', 'FORK_CI_TEST_SHARD', 'FORK_CI_TEST_SELECT'}
STEP_KEYS = {'name', 'env', 'run'}
CALLER_KEYS = ('env', 'defaults', 'container', 'services')     # what would change every call of a job or workflow


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def workflow_calls(text):
    """Every fork-ci-tests.cjs call of the workflow: (job, check, step, args, shards, words before it). A call this
    reading cannot take apart (two in one step, any other spelling of the call, one after words that are not
    VAR=value, a step or env key that is not the call's own) is an error, never skipped: a call the test does not see
    would be a call the plan can miss."""
    data = yaml.safe_load(text)
    for key in ('env', 'defaults'):
        if key in data:
            raise ValueError(f'the workflow sets {key}: it would change every call')
    calls = []
    for key, job in data['jobs'].items():
        name = job.get('name', key)
        matrix = ((job.get('strategy') or {}).get('matrix') or {})
        shards = matrix.get('shard')
        for step in job.get('steps') or []:
            run = step.get('run')
            if not isinstance(run, str) or SCRIPT not in run:
                continue
            where = f'{key}: step {step.get("name")!r}'
            if run.count(SCRIPT) != 1 or run.count(CALL) != 1 or '\n' in run.strip():
                raise ValueError(f'{where}: a fork-ci-tests.cjs call this test cannot read')
            before, after = run.strip().split(CALL)
            if not re.fullmatch(r'(?:[A-Z_][A-Z0-9_]*=(?:"[^"]*"|[^\s"]*) +)*', before):
                raise ValueError(f'{where}: words before the call that are not VAR=value')
            if not after.startswith(' ') and after:
                raise ValueError(f'{where}: a fork-ci-tests.cjs call this test cannot read')
            if set(step) - STEP_KEYS:
                raise ValueError(f'{where}: {sorted(set(step) - STEP_KEYS)} on a call step')
            for caller in CALLER_KEYS:
                if caller in job:
                    raise ValueError(f'{key}: the job sets {caller}: it would change its calls')
            env = step.get('env') or {}
            if not isinstance(env, dict) or set(env) - CALL_ENV:
                raise ValueError(f'{where}: env other than the records folder, the shard and the tooling selection')
            if env.get('FORK_CI_TEST_RECORDS') != RECORDS_ENV:
                raise ValueError(f'{where}: FORK_CI_TEST_RECORDS is not {RECORDS_ENV}')
            if 'FORK_CI_TEST_SELECT' in env and env['FORK_CI_TEST_SELECT'] != SELECT_ENV:
                raise ValueError(f'{where}: FORK_CI_TEST_SELECT is not {SELECT_ENV}')
            args = shlex.split(after)
            if env.get('FORK_CI_TEST_SPLIT') != (None if args[:1] == ['--run'] else SPLIT_ENV):
                raise ValueError(f'{where}: only ordinary calls take the shared split')
            sharded = env.get('FORK_CI_TEST_SHARD')
            if sharded is not None and sharded != SHARD_ENV:
                raise ValueError(f'{key}: FORK_CI_TEST_SHARD is not {SHARD_ENV}')
            if sharded is not None and not isinstance(shards, list):
                raise ValueError(f'{key}: FORK_CI_TEST_SHARD without a matrix of shards')
            count = len(shards) if sharded is not None else 1
            if sharded is not None and shards != list(range(1, count + 1)):
                raise ValueError(f'{key}: the shard matrix is not 1..N')
            check = name.replace('${{ matrix.shard }}', '{shard}') if sharded is not None else name
            calls.append((key, check, step.get('name'), tuple(args), count, before.strip()))
    return calls


def plan_calls(plan):
    return [(p['job'], p['check'], p['step'], tuple(p['args']), p.get('shards', 1)) for p in plan['parts']]


def differences(plan, text):
    """What one side has and the other has not, as two sorted lists (empty, empty: the same). A call with words
    before it (VAR=value) is the same as its plan part only when the lane leaves that part to Actions: the lane runs
    the call without them."""
    lane = {c for c, p in zip(plan_calls(plan), plan['parts']) if p.get('lane')}
    ours, calls = set(plan_calls(plan)), workflow_calls(text)
    theirs = {c[:5] for c in calls if not (c[5] and c[:5] in lane)}
    return sorted(ours - theirs), sorted(theirs - ours)


class Same(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads(read(PLAN))
        self.text = read(os.path.join(ROOT, self.plan['workflow']))

    def test_the_plan_and_the_workflow_name_the_same_calls(self):
        self.assertEqual(differences(self.plan, self.text), ([], []))

    def test_each_call_is_in_the_plan_once(self):
        calls = plan_calls(self.plan)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual(len(calls), len(workflow_calls(self.text)))

    def test_the_kit_reads_the_plan(self):
        got = kit_plan.parse(read(PLAN))
        self.assertTrue(got.jobs)
        names = [p['name'] for p in self.plan['parts'] if p['lane']]
        self.assertEqual(sorted({j.part for j in got.jobs}), sorted(names))

    def test_every_part_the_lane_leaves_says_why(self):
        for p in self.plan['parts']:
            if not p['lane']:
                self.assertTrue(p.get('why'), p['name'])


class RedCheck(unittest.TestCase):
    """Each change on one side only is seen."""

    def setUp(self):
        self.plan = json.loads(read(PLAN))
        self.text = read(os.path.join(ROOT, self.plan['workflow']))

    def assertDiffers(self, plan, text):
        self.assertNotEqual(differences(plan, text), ([], []))

    def test_a_new_call_in_the_workflow(self):
        at = "        run: node .github/scripts/fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls\n"
        self.assertEqual(self.text.count(at), 1)
        extra = at + ("      - name: More\n        env:\n          FORK_CI_TEST_RECORDS: ${{ runner.temp }}/fork-test-records\n"
                      "        run: node .github/scripts/fork-ci-tests.cjs --run x.test.py\n")
        self.assertDiffers(self.plan, self.text.replace(at, extra))

    def test_changed_args_in_the_workflow(self):
        at = 'fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls'
        self.assertEqual(self.text.count(at), 1)
        self.assertDiffers(self.plan, self.text.replace(at, 'fork-ci-tests.cjs fork-kit/ fork-ci/'))

    def test_another_shard_count(self):
        # The kit job sharded in the workflow alone: its name, matrix and shard env, but not the plan.
        sharded = (self.text
                   .replace('    name: Fork tooling tests\n', '    name: Fork tooling tests ${{ matrix.shard }}\n')
                   .replace('    timeout-minutes: 120\n    steps:\n      # The same files as in `workflows`',
                            '    timeout-minutes: 120\n    strategy:\n      matrix:\n        shard: [1, 2]\n'
                            '    steps:\n      # The same files as in `workflows`')
                   .replace('      - name: Fork kit, action and fleet walls tests\n        env:\n',
                            '      - name: Fork kit, action and fleet walls tests\n        env:\n'
                            '          FORK_CI_TEST_SHARD: ${{ matrix.shard }}/${{ strategy.job-total }}\n'))
        self.assertEqual(len(workflow_calls(sharded)), len(workflow_calls(self.text)))
        self.assertDiffers(self.plan, sharded)

    def test_a_renamed_step_or_job(self):
        self.assertDiffers(self.plan, self.text.replace('- name: Fork kit, action and fleet walls tests\n', '- name: Kit tests\n'))
        self.assertDiffers(self.plan, self.text.replace('    name: Fork tooling tests\n', '    name: Kit\n'))

    def test_a_part_only_in_the_plan(self):
        plan = copy.deepcopy(self.plan)
        plan['parts'].append({**plan['parts'][0], 'name': 'extra', 'args': ['extra/']})
        self.assertDiffers(plan, self.text)

    def test_a_call_this_test_cannot_read_is_an_error(self):
        at = "        run: node .github/scripts/fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls\n"
        for run in ('        run: node .github/scripts/fork-ci-tests.cjs a/ && '
                    'node .github/scripts/fork-ci-tests.cjs b/\n',
                    '        run: cd x && node .github/scripts/fork-ci-tests.cjs fork-kit/\n',
                    '        run: |\n          true\n          node .github/scripts/fork-ci-tests.cjs fork-kit/\n'):
            with self.subTest(run=run), self.assertRaises(ValueError):
                workflow_calls(self.text.replace(at, run))

    def test_another_spelling_of_the_call_is_an_error(self):
        at = "        run: node .github/scripts/fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls\n"
        for run in ('node ./.github/scripts/fork-ci-tests.cjs fork-kit/', 'node  .github/scripts/fork-ci-tests.cjs fork-kit/',
                    'node --no-warnings .github/scripts/fork-ci-tests.cjs fork-kit/',
                    'node .github/scripts/fork-ci-tests.cjsx fork-kit/'):
            with self.subTest(run=run), self.assertRaises(ValueError):
                workflow_calls(self.text.replace(at, f'        run: {run}\n'))

    def test_a_setting_that_changes_the_call_is_an_error(self):
        at = "      - name: Fork kit, action and fleet walls tests\n        env:\n"
        self.assertEqual(self.text.count(at), 1)
        for extra in ("        working-directory: fork-kit\n", "        if: false\n", "        shell: sh\n"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                workflow_calls(self.text.replace(at, "      - name: Fork kit, action and fleet walls tests\n" + extra + "        env:\n"))
        with self.assertRaises(ValueError):
            workflow_calls(self.text.replace(at, at + "          NODE_OPTIONS: --inspect\n"))
        split = '          FORK_CI_TEST_SPLIT: ' + SPLIT_ENV + '\n'
        self.assertEqual(self.text.count(split), 2)
        with self.assertRaises(ValueError):
            workflow_calls(self.text.replace(split, '', 1))
        rec = "          FORK_CI_TEST_RECORDS: ${{ runner.temp }}/fork-test-records\n"
        call = "        run: node .github/scripts/fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls\n"
        sel = "          FORK_CI_TEST_SELECT: ${{ needs.changes.outputs.tooling }}\n"
        self.assertEqual(self.text.count(rec + sel + call), 1)
        with self.assertRaises(ValueError):
            workflow_calls(self.text.replace(rec + sel + call, rec.replace('fork-test-records', 'elsewhere') + sel + call))
        # The tooling selection may only be the `changes` job's: any other value, or a literal list, is an error.
        for other in ('all', '["x.test.py"]', '${{ vars.FORK_CI_TEST_SELECT }}'):
            with self.subTest(select=other), self.assertRaises(ValueError):
                workflow_calls(self.text.replace(rec + sel + call, rec + f"          FORK_CI_TEST_SELECT: '{other}'\n" + call))
        # Without it the call is still read: the selection is optional (a release run has every test).
        self.assertEqual(len(workflow_calls(self.text.replace(rec + sel + call, rec + call))), len(workflow_calls(self.text)))

    def test_env_or_defaults_of_the_job_or_the_workflow_is_an_error(self):
        at = "    name: Fork tooling tests\n"
        self.assertEqual(self.text.count(at), 1)
        for extra in ("    env:\n      CI: x\n", "    defaults:\n      run:\n        shell: sh\n",
                      "    container: node:24\n", "    services:\n      db:\n        image: x\n"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                workflow_calls(self.text.replace(at, at + extra))
        for extra in ("env:\n  CI: x\n", "defaults:\n  run:\n    shell: sh\n"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                workflow_calls(self.text.replace("\njobs:\n", f"\n{extra}jobs:\n", 1))

    def test_words_before_a_lane_call(self):
        at = "        run: node .github/scripts/fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls\n"
        self.assertDiffers(self.plan, self.text.replace(at, at.replace('run: node', 'run: CI=1 node')))
        heavy = 'XDG_RUNTIME_DIR="/run/user/$(id -u)" node .github/scripts/fork-ci-tests.cjs --run fork-kit/heavy'
        self.assertEqual(self.text.count(heavy), 1)       # a part left to Actions may have them
        plan = copy.deepcopy(self.plan)
        next(p for p in plan['parts'] if p['name'] == 'heavy')['lane'] = True
        self.assertDiffers(plan, self.text)


if __name__ == '__main__':
    unittest.main()
