"""issue-labels' step: the command and inputs it hands the label tool, its exit status kept, the job summary, an
unknown command refused before anything runs, and the tool's path from this folder (a release commit holds both).

  python3 -I -B fork-ci/actions/issue-labels/issue_labels.test.py
"""
import os, subprocess, sys, tempfile, unittest

import yaml

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
ACTION = os.path.join(HERE, 'action.yml')

FAKE_TOOL = '''import json, os, sys
with open(os.environ['ARGS_OUT'], 'w') as f:
    json.dump(sys.argv[1:], f)
print('tool output')
sys.exit(int(os.environ.get('TOOL_EXIT', '0')))
'''


def step():
    with open(ACTION, encoding='utf-8') as f:
        action = yaml.safe_load(f)
    [only] = action['runs']['steps']
    return action, only


class Step(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'fork-ci', 'actions', 'issue-labels')
        os.makedirs(self.path)
        tool = os.path.join(self.tmp.name, 'fork-kit', 'labels')
        os.makedirs(tool)
        with open(os.path.join(tool, 'labels.py'), 'w') as f:
            f.write(FAKE_TOOL)
        self.summary = os.path.join(self.tmp.name, 'summary.md')
        self.args = os.path.join(self.tmp.name, 'args.json')

    def run_step(self, tool_exit=0, **inputs):
        action, only = step()
        values = {k: v.get('default', '') for k, v in action['inputs'].items()}
        values.update(repo='owner/repo', token='t', **inputs)
        env = {'PATH': os.environ['PATH'], 'GITHUB_ACTION_PATH': self.path, 'GITHUB_STEP_SUMMARY': self.summary,
               'ARGS_OUT': self.args, 'TOOL_EXIT': str(tool_exit)}
        for name, expr in only['env'].items():
            env[name] = values[expr.removeprefix('${{ inputs.').removesuffix(' }}')]
        r = subprocess.run(['bash', '-e', '-c', only['run']], env=env, capture_output=True, text=True,
                           cwd=self.tmp.name)
        argv = None
        if os.path.exists(self.args):
            import json
            with open(self.args) as f:
                argv = json.load(f)
            os.remove(self.args)
        return r, argv

    def test_status_dry_run_by_default_and_apply_writes(self):
        r, argv = self.run_step(command='status')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(argv, ['--config', '.t3code/issues.json', 'status', '--repo', 'owner/repo'])
        r, argv = self.run_step(command='status', apply='true')
        self.assertEqual(argv[-1], '--apply')
        with open(self.summary) as f:
            self.assertIn('### issue-labels: status\n```\ntool output\n```\n', f.read())

    def test_stale_passes_the_hours(self):
        _, argv = self.run_step(command='stale', hours='12', apply='yes')   # only "true" writes
        self.assertEqual(argv[2:], ['stale', '--repo', 'owner/repo', '--hours', '12'])

    def test_sync_and_a_refusal_fails_the_step(self):
        r, argv = self.run_step(tool_exit=1, command='sync', config='other.json')
        self.assertEqual(r.returncode, 1)
        self.assertEqual(argv, ['--config', 'other.json', 'sync', '--repo', 'owner/repo'])
        with open(self.summary) as f:
            self.assertTrue(f.read().endswith('```\n'))   # the summary's block is closed also on failure

    def test_an_unknown_command_runs_nothing(self):
        for bad in ('claim', 'relabel', 'status; true', ''):
            r, argv = self.run_step(command=bad)
            self.assertEqual((r.returncode, argv), (1, None))
            self.assertIn('is not status, stale or sync', r.stdout)

    def test_the_tool_path_is_the_kit_in_this_repository(self):
        _, only = step()
        self.assertIn('"$GITHUB_ACTION_PATH/../../../fork-kit/labels/labels.py"', only['run'])
        self.assertTrue(os.path.isfile(os.path.join(HERE, '..', '..', '..', 'fork-kit', 'labels', 'labels.py')))


if __name__ == '__main__':
    unittest.main()
