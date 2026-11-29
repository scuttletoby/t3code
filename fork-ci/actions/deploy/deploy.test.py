#!/usr/bin/env python3
"""The deploy action (deploy.py and action.yml): the flow runs build, migrate, install, smoke and tag in order; a failed
migrate, install or smoke test always runs the rollback; a failed build changes nothing; a failed rollback, or a run
killed half-way, leaves the rollback pending and the next run (or recover) runs it before anything new; a timeout or a
signal stops the step's whole process group; two deploys never run at once; and bad config or a journal it cannot read
runs nothing. Real processes in a temporary folder: the adapter steps write a fake live system (app, schema) and a log.
Run: python3 fork-ci/actions/deploy/deploy.test.py
"""
import fcntl, json, os, shutil, signal, subprocess, sys, tempfile, time, unittest

import yaml

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, 'deploy.py')
ACTION = os.path.join(HERE, 'action.yml')

# Each step logs itself and its env, writes the fake live system and fails when $CTL/fail-<step> exists. A step whose
# $CTL/hang-<step> exists marks $CTL/<step>-started and waits for $CTL/go (and stops if the test's folder is gone).
HANG = ('if [ -e "$CTL/hang-$DEPLOY_STEP" ]; then touch "$CTL/$DEPLOY_STEP-started";'
        ' while [ ! -e "$CTL/go" ]; do [ -d "$CTL" ] || exit 3; sleep 0.02; done; fi')
LOGLINE = 'echo "$DEPLOY_STEP $DEPLOY_VERSION prev=$DEPLOY_PREVIOUS reason=$DEPLOY_REASON" >> "$LOG"'
FAIL = 'test ! -e "$CTL/fail-$DEPLOY_STEP"'
STEPS = {
    'build': f'{LOGLINE}; {HANG}; {FAIL}',
    'migrate': f'{LOGLINE}; echo "$DEPLOY_VERSION" > "$LIVE/schema"; {HANG}; {FAIL}',
    'install': f'{LOGLINE}; echo "$DEPLOY_VERSION" > "$LIVE/app"; {HANG}; {FAIL}',
    'smoke': f'{LOGLINE}; {HANG}; {FAIL}; [ "$(cat "$LIVE/app")" = "$DEPLOY_VERSION" ]',
    'rollback': (f'{LOGLINE}; {HANG}; {FAIL}; if [ -n "$DEPLOY_PREVIOUS" ]; then'
                 ' echo "$DEPLOY_PREVIOUS" > "$LIVE/app"; echo "$DEPLOY_PREVIOUS" > "$LIVE/schema";'
                 ' else rm -f "$LIVE/app" "$LIVE/schema"; fi'),
    'tag': f'{LOGLINE}; {HANG}; {FAIL}',
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='deploy-test-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ctl, self.live, self.state = (os.path.join(self.tmp, d) for d in ('ctl', 'live', 'state'))
        for d in (self.ctl, self.live):
            os.mkdir(d)
        self.log = os.path.join(self.tmp, 'log')
        self.env = dict(os.environ, CTL=self.ctl, LIVE=self.live, LOG=self.log, FORK_CI_DEPLOY_KILL_GRACE='2')
        self.config(STEPS)

    def config(self, steps, **extra):
        self.config_path = os.path.join(self.tmp, 'deploy.json')
        with open(self.config_path, 'w') as f:
            json.dump({'version': 1, 'steps': steps, **extra}, f)

    def args(self, verb='run', version='v1', *more):
        a = [sys.executable, '-I', '-B', TOOL, verb, '--config', self.config_path, '--state-dir', self.state]
        if verb == 'run' and version is not None:
            a += ['--version', version]
        return a + list(more)

    def deploy(self, version='v1', verb='run', *more):
        out = os.path.join(self.tmp, 'out')
        open(out, 'w').close()
        p = subprocess.run(self.args(verb, version, '--github-output', *more), env=dict(self.env, GITHUB_OUTPUT=out),
                           capture_output=True, text=True, timeout=60)
        with open(out) as f:
            outputs = dict(line.rstrip('\n').split('=', 1) for line in f if '=' in line)
        return p, outputs

    def start(self, version='v1', verb='run'):
        return subprocess.Popen(self.args(verb, version), env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)

    def wait_for(self, name, proc, seconds=20):
        path = os.path.join(self.ctl, name)
        end = time.monotonic() + seconds
        while not os.path.exists(path):
            if proc.poll() is not None:
                self.fail(f'the deploy ended before {name}: {proc.stdout.read()}')
            if time.monotonic() > end:
                self.fail(f'{name} never appeared')
            time.sleep(0.02)

    def ctl_file(self, name):
        open(os.path.join(self.ctl, name), 'w').close()

    def ctl_clear(self, name):
        os.unlink(os.path.join(self.ctl, name))

    def lines(self):
        try:
            with open(self.log) as f:
                return [line.split(' prev=')[0] for line in f.read().splitlines()]
        except FileNotFoundError:
            return []

    def full_lines(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def reset_log(self):
        if os.path.exists(self.log):
            os.unlink(self.log)

    def live_state(self):
        def read(name):
            try:
                with open(os.path.join(self.live, name)) as f:
                    return f.read().strip()
            except FileNotFoundError:
                return None
        return read('app'), read('schema')

    def journal(self):
        with open(os.path.join(self.state, 'deploy.json')) as f:
            return json.load(f)


class TheFlow(Base):
    def test_a_deploy_runs_every_step_in_order_and_records_the_version(self):
        p, out = self.deploy('v1')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.lines(), ['build v1', 'migrate v1', 'install v1', 'smoke v1', 'tag v1'])
        self.assertEqual(out, {'result': 'deployed', 'version': 'v1', 'reason': 'v1 is live and passed its smoke test'})
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        j = self.journal()
        self.assertEqual((j['last_good'], j['pending_rollback'], j['run']), ('v1', None, None))

    def test_every_step_of_the_next_deploy_is_told_the_version_before_it(self):
        self.deploy('v1')
        self.reset_log()
        p, out = self.deploy('v2')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(self.full_lines(), [f'{s} v2 prev=v1 reason=' for s in ('build', 'migrate', 'install',
                                                                                 'smoke', 'tag')])

    def test_the_same_version_again_deploys_again(self):
        self.deploy('v1')
        self.reset_log()
        p, out = self.deploy('v1')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'))
        self.assertEqual(self.lines(), ['build v1', 'migrate v1', 'install v1', 'smoke v1', 'tag v1'])

    def test_migrate_and_tag_are_optional(self):
        self.config({k: v for k, v in STEPS.items() if k not in ('migrate', 'tag')})
        p, out = self.deploy('v1')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertEqual(self.lines(), ['build v1', 'install v1', 'smoke v1'])


class Failures(Base):
    def test_a_failed_smoke_test_always_rolls_back_to_the_last_good_version(self):
        self.deploy('v1')
        self.reset_log()
        self.ctl_file('fail-smoke')
        p, out = self.deploy('v2')
        self.assertEqual(p.returncode, 1)
        self.assertEqual(out['result'], 'rolled-back')
        self.assertIn('smoke exited 1; rolled back to v1', out['reason'])
        self.assertEqual(self.lines(), ['build v2', 'migrate v2', 'install v2', 'smoke v2', 'rollback v2'])
        self.assertIn('rollback v2 prev=v1 reason=smoke of v2 failed: smoke exited 1', self.full_lines())
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        j = self.journal()
        self.assertEqual((j['last_good'], j['pending_rollback'], j['run']), ('v1', None, None))
        self.assertIn('::error::deploy: rolled-back:', p.stdout)

    def test_a_failed_migrate_or_install_rolls_back_too(self):
        for step in ('migrate', 'install'):
            with self.subTest(step=step):
                shutil.rmtree(self.state, True)
                self.deploy('v1')
                self.reset_log()
                self.ctl_file(f'fail-{step}')
                p, out = self.deploy('v2')
                self.ctl_clear(f'fail-{step}')
                self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'))
                self.assertEqual(self.lines()[-1], 'rollback v2')
                self.assertNotIn('smoke v2', self.lines())
                self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_first_deploy_that_fails_rolls_back_to_nothing(self):
        self.ctl_file('fail-smoke')
        p, out = self.deploy('v1')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'))
        self.assertIn('rolled back to nothing (first deploy)', out['reason'])
        self.assertIn('rollback v1 prev= reason=smoke of v1 failed: smoke exited 1', self.full_lines())
        self.assertEqual(self.live_state(), (None, None))
        self.assertIsNone(self.journal()['last_good'])

    def test_a_failed_build_changes_nothing_and_rolls_nothing_back(self):
        self.deploy('v1')
        self.reset_log()
        self.ctl_file('fail-build')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'build-failed'))
        self.assertEqual(self.lines(), ['build v2'])
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        self.assertIsNone(self.journal()['pending_rollback'])

    def test_a_failed_tag_keeps_the_version_that_passed_its_smoke_test(self):
        self.deploy('v1')
        self.ctl_file('fail-tag')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'tag-failed'))
        self.assertIn('v2 passed its smoke test and stays live', out['reason'])
        self.assertNotIn('rollback v2', self.lines())
        self.assertEqual(self.live_state(), ('v2', 'v2'))
        self.assertEqual(self.journal()['last_good'], 'v2')

    def test_a_failed_rollback_is_tried_again_first_and_nothing_new_starts_until_it_passes(self):
        self.deploy('v1')
        self.ctl_file('fail-smoke')
        self.ctl_file('fail-rollback')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rollback-failed'))
        self.assertIn('the next run tries the rollback again first', out['reason'])
        self.assertEqual(self.journal()['pending_rollback']['version'], 'v2')
        self.ctl_clear('fail-smoke')
        self.reset_log()
        p, out = self.deploy('v3')   # the rollback still fails: v3 is never built
        self.assertEqual((p.returncode, out['result'], out['version']), (1, 'rollback-failed', 'v2'))
        self.assertEqual(self.lines(), ['rollback v2'])
        self.ctl_clear('fail-rollback')
        self.reset_log()
        p, out = self.deploy('v3')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertEqual(self.lines(), ['rollback v2', 'build v3', 'migrate v3', 'install v3', 'smoke v3', 'tag v3'])
        self.assertIn('rollback v2 prev=v1 reason=smoke of v2 failed: smoke exited 1; the rollback failed: rollback'
                      ' exited 1', self.full_lines())

    def test_a_step_over_its_timeout_is_stopped_and_rolled_back(self):
        self.config(STEPS, timeouts={'smoke': 1})
        self.deploy('v1')
        self.ctl_file('hang-smoke')
        t0 = time.monotonic()
        p, out = self.deploy('v2')
        self.assertLess(time.monotonic() - t0, 15)
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'))
        self.assertIn('smoke ran over its timeout of 1 s and was stopped', out['reason'])
        self.assertEqual(self.live_state(), ('v1', 'v1'))


class StoppedHalfWay(Base):
    def test_a_run_killed_during_its_smoke_test_is_rolled_back_by_the_next_run_first(self):
        self.deploy('v1')
        self.reset_log()
        self.ctl_file('hang-smoke')
        proc = self.start('v2')
        self.wait_for('smoke-started', proc)
        proc.kill()   # SIGKILL: no handler runs; only the journal says what was going on
        proc.wait()
        self.ctl_clear('hang-smoke')
        self.ctl_file('go')   # lets the orphaned smoke step end
        self.assertEqual(self.live_state(), ('v2', 'v2'))
        self.assertEqual(self.journal()['pending_rollback']['version'], 'v2')
        p, out = self.deploy('v3')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertEqual(self.lines()[4:], ['rollback v2', 'build v3', 'migrate v3', 'install v3', 'smoke v3',
                                            'tag v3'])
        self.assertIn('rollback v2 prev=v1 reason=a run was stopped during smoke of v2', self.full_lines())

    def test_a_run_killed_during_its_build_leaves_nothing_to_roll_back(self):
        self.deploy('v1')
        self.ctl_file('hang-build')
        proc = self.start('v2')
        self.wait_for('build-started', proc)
        proc.kill()
        proc.wait()
        self.ctl_clear('hang-build')
        self.ctl_file('go')
        self.assertIsNone(self.journal()['pending_rollback'])
        self.reset_log()
        p, out = self.deploy('v2', 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'nothing'))
        self.assertEqual(self.lines(), [])

    def test_recover_runs_only_the_pending_rollback(self):
        self.deploy('v1')
        self.ctl_file('hang-install')
        proc = self.start('v2')
        self.wait_for('install-started', proc)
        proc.kill()
        proc.wait()
        self.ctl_clear('hang-install')
        self.ctl_file('go')
        self.reset_log()
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result'], out['version']), (0, 'rolled-back', 'v2'), p.stdout)
        self.assertEqual(self.lines(), ['rollback v2'])
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'nothing'))
        self.assertEqual(self.lines(), ['rollback v2'])

    def test_a_signal_stops_the_steps_whole_group_and_leaves_the_rollback_pending(self):
        self.deploy('v1')
        self.ctl_file('hang-smoke')
        proc = self.start('v2')
        self.wait_for('smoke-started', proc)
        proc.send_signal(signal.SIGTERM)
        output, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 128 + signal.SIGTERM, output)
        self.assertIn('deploy: interrupted: signal 15 stopped the run', output)
        # The smoke step's bash was stopped with its group, not left running: no process has the hang loop.
        ps = subprocess.run(['pgrep', '-f', f'{self.ctl}/go'], capture_output=True, text=True)
        self.assertEqual(ps.stdout.strip(), '')
        self.assertEqual(self.journal()['pending_rollback']['version'], 'v2')
        self.ctl_clear('hang-smoke')
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'))
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_run_killed_while_it_tagged_keeps_the_version_and_says_so(self):
        self.ctl_file('hang-tag')
        proc = self.start('v1')
        self.wait_for('tag-started', proc)
        proc.kill()
        proc.wait()
        self.ctl_clear('hang-tag')
        self.ctl_file('go')
        self.reset_log()
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'nothing'))
        self.assertIn('stopped while it tagged v1; its smoke test had passed', p.stdout)
        self.assertEqual(self.lines(), [])
        self.assertEqual(self.journal()['last_good'], 'v1')
        self.assertIsNone(self.journal()['run'])


class Refusals(Base):
    def test_a_second_deploy_while_one_runs_runs_nothing(self):
        os.makedirs(self.state)
        fd = os.open(os.path.join(self.state, 'deploy.lock'), os.O_RDWR | os.O_CREAT)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        p, out = self.deploy('v1')
        self.assertEqual((p.returncode, out['result']), (75, 'busy'))
        self.assertEqual(self.lines(), [])

    def test_a_journal_it_cannot_read_runs_nothing_and_is_left_as_it_is(self):
        cases = {'empty': '', 'broken': '{"version": 1,', 'newer': '{"version": 2, "last_good": "v1"}',
                 'no version': '{"last_good": "v1"}', 'bad pending': '{"version": 1, "pending_rollback": "v2"}',
                 'a list': '[1]'}
        os.makedirs(self.state)
        for name, text in cases.items():
            with self.subTest(name):
                path = os.path.join(self.state, 'deploy.json')
                with open(path, 'w') as f:
                    f.write(text)
                for verb in ('run', 'recover'):
                    p, out = self.deploy('v1', verb)
                    self.assertEqual((p.returncode, out['result']), (71, 'bad-state'), p.stdout)
                    self.assertIn('nothing ran', out['reason'])
                    with open(path) as f:
                        self.assertEqual(f.read(), text)
                self.assertEqual(self.lines(), [])

    def test_bad_config_or_inputs_run_nothing(self):
        bad = {
            'an unknown key (a newer config)': {'version': 1, 'steps': STEPS, 'max_minutes': 5},
            'a newer version': {'version': 2, 'steps': STEPS},
            'no rollback': {'version': 1, 'steps': {k: v for k, v in STEPS.items() if k != 'rollback'}},
            'an unknown step': {'version': 1, 'steps': {**STEPS, 'notify': 'true'}},
            'an empty command': {'version': 1, 'steps': {**STEPS, 'smoke': ' '}},
            'a timeout of 0': {'version': 1, 'steps': STEPS, 'timeouts': {'smoke': 0}},
            'a timeout that is not whole': {'version': 1, 'steps': STEPS, 'timeouts': {'smoke': 1.5}},
            'a timeout for no step': {'version': 1, 'steps': STEPS, 'timeouts': {'notify': 5}},
        }
        for name, config in bad.items():
            with self.subTest(name):
                with open(self.config_path, 'w') as f:
                    json.dump(config, f)
                p, out = self.deploy('v1')
                self.assertEqual((p.returncode, out['result']), (2, 'bad-input'), p.stdout)
        self.config(STEPS)
        for version in ('', '-v1', 'v 1', 'v1;rm', 'x' * 129):
            with self.subTest(version=version):
                p, out = self.deploy(version)
                self.assertEqual((p.returncode, out['result']), (2, 'bad-input'))
        p = subprocess.run(self.args('recover') + ['--version', 'v1'], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(self.lines(), [])
        self.assertFalse(os.path.exists(os.path.join(self.state, 'deploy.json')))


class TheAction(Base):
    def step(self, **inputs):
        with open(ACTION, encoding='utf-8') as f:
            action = yaml.safe_load(f)
        (step,) = action['runs']['steps']
        out = os.path.join(self.tmp, 'out')
        open(out, 'w').close()
        env = dict(self.env, GITHUB_ACTION_PATH=HERE, GITHUB_OUTPUT=out, CONFIG=self.config_path,
                   STATE_DIR=self.state, VERSION=inputs.get('version', ''), MODE=inputs.get('mode', 'run'))
        p = subprocess.run(['bash', '-eo', 'pipefail', '-c', step['run']], env=env, capture_output=True, text=True,
                           timeout=60)
        with open(out) as f:
            outputs = dict(line.rstrip('\n').split('=', 1) for line in f if '=' in line)
        return p, outputs, action

    def test_the_step_passes_its_inputs_and_writes_its_outputs(self):
        p, out, action = self.step(version='v1')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout + p.stderr)
        self.assertEqual(set(action['inputs']), {'config', 'state-dir', 'version', 'mode'})
        self.assertEqual(set(action['outputs']), {'result', 'version', 'reason'})
        (step,) = action['runs']['steps']
        self.assertIn('exec python3 -I -B "$GITHUB_ACTION_PATH/deploy.py"', step['run'])
        for name in ('config', 'state-dir', 'version', 'mode'):
            self.assertIn(f'inputs.{name}', ' '.join(step['env'].values()))
        p, out, _ = self.step(mode='recover')
        self.assertEqual((p.returncode, out['result']), (0, 'nothing'), p.stdout + p.stderr)

    def test_a_bad_mode_runs_nothing(self):
        p, out, _ = self.step(version='v1', mode='deploy')
        self.assertEqual(p.returncode, 2)
        self.assertIn("mode must be 'run' or 'recover'", p.stdout)
        self.assertEqual(self.lines(), [])


if __name__ == '__main__':
    unittest.main()
