#!/usr/bin/env python3
"""The deploy action (deploy.py and action.yml): the flow runs build, migrate, install, smoke and tag in order; a failed
migrate, install or smoke test always runs the rollback; a failed build changes nothing; a failed rollback, or a run
killed half-way, leaves the rollback pending and the next run (or recover) runs it before anything new; a timeout or a
signal stops the step's whole process group; two deploys never run at once; and bad config or a journal it cannot read
runs nothing. Real processes in a temporary folder: the adapter steps write a fake live system (app, schema) and a log.
Run: python3 fork-ci/actions/deploy/deploy.test.py
"""
import fcntl, json, os, shutil, signal, stat, subprocess, sys, tempfile, time, unittest

import yaml

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, 'deploy.py')
ACTION = os.path.join(HERE, 'action.yml')
sys.path.insert(0, HERE)
import deploy  # noqa: E402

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

# A service a step starts: it leaves the step's session and drops its DEPLOY_STEP_ID, so it is not the step's. It takes
# a moment to get there (a real one loads before it detaches), and until then it is still the step's: a step that ended
# before would leave it as its own process, which deploy stops. So the service writes $CTL/service.pid only once it has
# detached (from its own shell, after setsid and env), and the step waits for that file before it goes on.
SERVICE = ('rm -f "$CTL/service.pid";'
           ' ( sleep 0.3; exec setsid env -u DEPLOY_STEP_ID sh -c'
           ' \'echo $$ > "$CTL/service.pid.new" && mv "$CTL/service.pid.new" "$CTL/service.pid"; exec sleep 30\''
           ' ) </dev/null >/dev/null 2>&1 &'
           ' i=0; while [ ! -s "$CTL/service.pid" ]; do i=$((i + 1)); [ "$i" -lt 500 ] || exit 1; sleep 0.02; done')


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

    def kill9(self, proc):
        proc.kill()   # SIGKILL: no handler runs; only the journal says what was going on
        proc.wait()
        proc.stdout.close()

    def read_ctl(self, name):
        with open(os.path.join(self.ctl, name)) as f:
            return f.read().strip()

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        with open(f'/proc/{pid}/stat') as f:   # a zombie is gone too
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'

    def write_journal(self, data):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, 'deploy.json'), 'w') as f:
            json.dump(data, f)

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


    def test_a_failed_redeploy_of_the_live_version_goes_back_to_the_good_one_before_never_to_itself(self):
        self.deploy('v1')
        self.deploy('v2')
        self.reset_log()
        self.ctl_file('fail-smoke')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertIn('rolled back to v1', out['reason'])
        self.assertIn('rollback v2 prev=v1 reason=smoke of v2 failed: smoke exited 1', self.full_lines())
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        j = self.journal()
        self.assertEqual((j['last_good'], j['good_before'], j['pending_rollback']), ('v1', None, None))

    def test_a_failed_redeploy_of_the_only_good_version_goes_back_to_nothing(self):
        self.deploy('v1')
        self.reset_log()
        self.ctl_file('fail-smoke')
        p, out = self.deploy('v1')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertIn('rolled back to nothing (no version before v1 passed its smoke test)', out['reason'])
        self.assertIn('rollback v1 prev= reason=smoke of v1 failed: smoke exited 1', self.full_lines())
        self.assertEqual(self.live_state(), (None, None))
        self.assertIsNone(self.journal()['last_good'])


class StoppedHalfWay(Base):
    def test_a_run_killed_during_its_smoke_test_is_rolled_back_by_the_next_run_first(self):
        self.deploy('v1')
        self.reset_log()
        self.ctl_file('hang-smoke')
        proc = self.start('v2')
        self.wait_for('smoke-started', proc)
        self.kill9(proc)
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
        self.kill9(proc)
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
        self.kill9(proc)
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
        self.kill9(proc)
        self.ctl_clear('hang-tag')
        self.ctl_file('go')
        self.reset_log()
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'nothing'))
        self.assertIn('stopped while it tagged v1; its smoke test had passed', p.stdout)
        self.assertEqual(self.lines(), [])
        self.assertEqual(self.journal()['last_good'], 'v1')
        self.assertIsNone(self.journal()['run'])


# A step child that ignores SIGTERM and keeps writing $DEPLOY_VERSION to the live app until it is SIGKILLed (or the
# test's folder is gone). Its pid is in $CTL/child.pid.
WRITER = ('sh -c \'trap "" TERM; echo $$ > "$CTL/child.pid"; touch "$CTL/$DEPLOY_STEP-started";'
          ' while [ -d "$CTL" ]; do echo "$DEPLOY_VERSION" > "$LIVE/app"; sleep 0.05; done\'')
# The rollback logs whether that child still ran when the rollback started.
CHECKED_ROLLBACK = ('if [ -e "$CTL/child.pid" ] && kill -0 "$(cat "$CTL/child.pid")" 2>/dev/null'
                    ' && [ "$(cut -d" " -f3 "/proc/$(cat "$CTL/child.pid")/stat")" != Z ]; then'
                    ' echo "child alive at rollback" >> "$LOG"; fi; ' + STEPS['rollback'])


class ProcessGroups(Base):
    """A step is over only when its whole process group is gone, and nothing (no rollback, no next step) starts
    before that: a timeout, processes left behind, and a run SIGKILLed with its step still running."""

    def test_a_timed_out_steps_child_that_finishes_on_sigterm_ends_before_the_rollback_starts(self):
        # The child takes 1.5 s to finish after SIGTERM (a migration finishing its transaction), within the grace.
        child = ('sh -c \'trap "echo child got TERM >> \\"$LOG\\"" TERM; echo $$ > "$CTL/child.pid";'
                 ' sleep 1.5 & wait; sleep 1.5; echo "$DEPLOY_VERSION" > "$LIVE/app"; echo child wrote >> "$LOG"\'')
        self.config({**STEPS, 'install': f'{LOGLINE}; echo "$DEPLOY_VERSION" > "$LIVE/app"; [ "$DEPLOY_VERSION" = v1 ]'
                     f' || {child}', 'rollback': CHECKED_ROLLBACK}, timeouts={'install': 1})
        self.deploy('v1')
        self.reset_log()
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertIn('install ran over its timeout of 1 s and was stopped', out['reason'])
        lines = self.full_lines()
        self.assertNotIn('child alive at rollback', lines)
        self.assertLess(lines.index('child wrote'), [i for i, l in enumerate(lines) if l.startswith('rollback')][0])
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_timed_out_steps_child_that_ignores_sigterm_is_killed_before_the_rollback_starts(self):
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" || {WRITER}',
                     'rollback': CHECKED_ROLLBACK}, timeouts={'install': 1})
        self.deploy('v1')
        t0 = time.monotonic()
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertGreater(time.monotonic() - t0, 1 + 2 - 0.5)   # the timeout, then the grace before SIGKILL
        self.assertNotIn('child alive at rollback', self.full_lines())
        self.assertFalse(self.alive(int(self.read_ctl('child.pid'))))
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_step_that_leaves_a_process_in_its_group_fails_and_the_process_is_stopped(self):
        self.config({**STEPS, 'smoke': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] || {{ sleep 30 & echo $! > '
                     '"$CTL/left.pid"; }'})
        self.deploy('v1')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertIn('smoke exited 0 and left processes running (in its session, or with its DEPLOY_STEP_ID); they'
                      ' were stopped', out['reason'])
        self.assertFalse(self.alive(int(self.read_ctl('left.pid'))))
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_run_sigkilled_with_its_step_still_running_is_stopped_by_recover_before_the_rollback(self):
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" || {WRITER}',
                     'rollback': CHECKED_ROLLBACK})
        self.deploy('v1')
        proc = self.start('v2')
        self.wait_for('install-started', proc)
        self.kill9(proc)
        child = int(self.read_ctl('child.pid'))
        self.assertTrue(self.alive(child))   # the step outlived the run that started it
        p, out = self.deploy(None, 'recover')   # at once, as an `if: cancelled()` step would
        self.assertEqual((p.returncode, out['result'], out['version']), (0, 'rolled-back', 'v2'), p.stdout)
        self.assertIn("an earlier run's install of v2 was still running; its processes were stopped", p.stdout)
        self.assertNotIn('child alive at rollback', self.full_lines())
        self.assertFalse(self.alive(child))
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        j = self.journal()
        self.assertEqual((j['last_good'], j['pending_rollback'], j['run']), ('v1', None, None))

    def test_a_run_sigkilled_during_its_rollback_is_stopped_by_the_next_run_before_it_rolls_back_again(self):
        self.config({**STEPS, 'rollback': f'{LOGLINE}; [ -e "$CTL/child.pid" ] || {WRITER}; {STEPS["rollback"]}'})
        self.deploy('v1')
        self.ctl_file('fail-smoke')
        proc = self.start('v2')
        self.wait_for('rollback-started', proc)
        self.kill9(proc)
        child = int(self.read_ctl('child.pid'))
        self.ctl_clear('fail-smoke')
        p, out = self.deploy('v3')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertIn("an earlier run's rollback of v2 was still running", p.stdout)
        self.assertFalse(self.alive(child))
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v3', 'v3'))

    def recorded(self, sid, start, **more):
        pending = {'version': 'v2', 'to': 'v1', 'reason': 'a run was stopped during install of v2'}
        session = {'sid': sid, 'id': '0' * 32, 'boot': deploy.boot_id(), 'ns': deploy.pid_namespace(), 'start': start}
        session.update(more)
        data = {'version': 1, 'last_good': 'v1', 'good_before': None, 'pending_rollback': pending,
                'run': {'version': 'v2', 'step': 'install', 'since': 0, 'session': session}}
        self.write_journal(data)
        return data

    def test_a_session_the_journal_names_that_cannot_be_confirmed_stops_every_run_and_says_the_way_out(self):
        # The session's leader is gone and its one process left does not carry the step's id (a cleared environment).
        sh = subprocess.Popen(['sh', '-c', 'sleep 60 >/dev/null 2>&1 & echo $!'], start_new_session=True,
                              stdout=subprocess.PIPE, text=True)
        left = int(sh.communicate()[0])
        self.addCleanup(lambda: self.alive(left) and os.kill(left, signal.SIGKILL))
        data = self.recorded(sh.pid, 12345)
        for _ in range(2):   # the same on every run until a person acts
            p, out = self.deploy(None, 'recover')
            self.assertEqual((p.returncode, out['result']), (73, 'step-running'), p.stdout)
            self.assertIn('its leader is gone and none of them carries', out['reason'])
            self.assertIn('when they are not, set "run" to null in the journal; then run again', out['reason'])
            self.assertEqual(self.lines(), [])
            self.assertEqual(self.journal(), data)
            self.assertTrue(self.alive(left))   # not ours to stop
        data['run'] = None   # the documented way out, once a person has checked
        self.write_journal(data)
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'), p.stdout)
        self.assertTrue(self.alive(left))

    def test_a_recorded_session_id_reused_by_another_process_is_not_the_step(self):
        other = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        start = deploy.Procs.info(other.pid)[3]
        self.recorded(other.pid, start + 1)   # the number is the step's session id, the start time is not its leader's
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'), p.stdout)
        self.assertNotIn('was still running', p.stdout)
        self.assertIsNone(other.poll())

    def test_a_session_recorded_in_another_boot_or_pid_namespace_is_ignored(self):
        other = subprocess.Popen(['sh', '-c', 'sleep 60 & wait'], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        for where in ({'boot': 'another-boot'}, {'ns': 'pid:[1]'}):
            with self.subTest(where):
                self.recorded(other.pid, 0, **where)
                p, out = self.deploy(None, 'recover')
                self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'), p.stdout)
                self.assertIsNone(other.poll())

    def test_a_signal_stops_a_steps_child_that_ignores_sigterm_too(self):
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" || {WRITER}'})
        self.deploy('v1')
        proc = self.start('v2')
        self.wait_for('install-started', proc)
        proc.send_signal(signal.SIGINT)
        output, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 128 + signal.SIGINT, output)
        self.assertFalse(self.alive(int(self.read_ctl('child.pid'))))
        self.assertEqual(self.journal()['pending_rollback']['version'], 'v2')

    def test_a_step_never_runs_when_its_group_cannot_be_recorded(self):
        def started(group):
            raise RuntimeError('the journal write failed')
        runner = deploy.ShellRunner()
        with self.assertRaises(RuntimeError):
            runner.run('install', 'touch "$CTL/ran"', self.env, None, started)
        time.sleep(0.2)
        self.assertFalse(os.path.exists(os.path.join(self.ctl, 'ran')))
        self.assertIsNone(runner.child)


class Sessions(Base):
    """A step's processes are its session's and every process that carries its DEPLOY_STEP_ID, not only its process
    group: GNU `timeout` and `set -m` move work to a new group, and a setsid'd helper to a new session."""

    def test_work_under_gnu_timeout_in_a_timed_out_step_is_stopped_before_the_rollback(self):
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" ||'
                     f' {{ timeout 30 {WRITER}; true; }}', 'rollback': CHECKED_ROLLBACK}, timeouts={'install': 1})
        self.deploy('v1')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertNotIn('child alive at rollback', self.full_lines())
        self.assertFalse(self.alive(int(self.read_ctl('child.pid'))))
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_work_under_gnu_timeout_of_a_sigkilled_run_is_stopped_by_recover_before_the_rollback(self):
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" ||'
                     f' {{ timeout 30 {WRITER}; echo installed; }}', 'rollback': CHECKED_ROLLBACK})
        self.deploy('v1')
        proc = self.start('v2')
        self.wait_for('install-started', proc)
        self.kill9(proc)
        child = int(self.read_ctl('child.pid'))
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'), p.stdout)
        self.assertIn("an earlier run's install of v2 was still running; its processes were stopped", p.stdout)
        self.assertNotIn('child alive at rollback', self.full_lines())
        self.assertFalse(self.alive(child))
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_process_a_step_leaves_in_another_group_of_its_session_fails_the_step_and_is_stopped(self):
        for left in ('(timeout 30 sleep 30 & echo $! > "$CTL/left.pid")',
                     'set -m; sleep 30 & echo $! > "$CTL/left.pid"',
                     # in another group and without the id: still the step's, by its session
                     'set -m; env -u DEPLOY_STEP_ID sleep 30 & echo $! > "$CTL/left.pid"'):
            with self.subTest(left):
                self.config({**STEPS, 'smoke': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] || {{ {left}; true; }}'})
                self.deploy('v1')
                p, out = self.deploy('v2')
                self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
                self.assertIn('left processes running (in its session', out['reason'])
                self.assertFalse(self.alive(int(self.read_ctl('left.pid'))))

    def test_a_setsid_helper_that_keeps_the_step_id_is_stopped_before_the_rollback(self):
        helper = ('setsid sh -c \'echo $$ > "$CTL/child.pid"; sleep 2; echo "$DEPLOY_VERSION" > "$LIVE/schema"\''
                  ' </dev/null >/dev/null 2>&1 &')
        self.config({**STEPS, 'migrate': f'{LOGLINE}; echo "$DEPLOY_VERSION" > "$LIVE/schema";'
                     f' [ "$DEPLOY_VERSION" = v1 ] || {{ {helper} sleep 30; }}'}, timeouts={'migrate': 1})
        self.deploy('v1')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result']), (1, 'rolled-back'), p.stdout)
        self.assertFalse(self.alive(int(self.read_ctl('child.pid'))))
        time.sleep(2.5)   # past the helper's own write
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_setsid_helper_of_a_sigkilled_run_is_stopped_by_recover_after_its_leader_is_gone(self):
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" ||'
                     f' {{ echo $$ > "$CTL/leader.pid"; setsid {WRITER} </dev/null >/dev/null 2>&1 & sleep 60; }}',
                     'rollback': CHECKED_ROLLBACK})
        self.deploy('v1')
        proc = self.start('v2')
        self.wait_for('install-started', proc)
        self.kill9(proc)
        os.killpg(int(self.read_ctl('leader.pid')), signal.SIGKILL)   # the step's own session ends; the helper runs on
        child = int(self.read_ctl('child.pid'))
        self.assertTrue(self.alive(child))
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'), p.stdout)
        self.assertIn('its processes were stopped', p.stdout)
        self.assertNotIn('child alive at rollback', self.full_lines())
        self.assertFalse(self.alive(child))
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_killed_runs_step_whose_leader_cleared_its_environment_is_confirmed_by_its_start_time(self):
        clear = (f'exec env -i sh -c \'trap "" TERM; touch {self.ctl}/install-started; while [ -d {self.ctl} ]; do'
                 f' echo v2 > {self.live}/app; sleep 0.05; done\'')
        self.config({**STEPS, 'install': f'{LOGLINE}; [ "$DEPLOY_VERSION" = v1 ] && echo v1 > "$LIVE/app" || {clear}'})
        self.deploy('v1')
        proc = self.start('v2')
        self.wait_for('install-started', proc)
        self.kill9(proc)
        p, out = self.deploy(None, 'recover')
        self.assertEqual((p.returncode, out['result']), (0, 'rolled-back'), p.stdout)
        self.assertIn('its processes were stopped', p.stdout)
        time.sleep(0.3)
        self.assertEqual(self.live_state(), ('v1', 'v1'))

    def test_a_service_started_without_the_step_id_is_not_the_steps(self):
        self.config({**STEPS, 'install': f'{STEPS["install"]}; {SERVICE}'})
        p, out = self.deploy('v1')
        pid = int(self.read_ctl('service.pid'))
        self.addCleanup(lambda: self.alive(pid) and os.kill(pid, signal.SIGKILL))
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertTrue(self.alive(pid))


class JournalWrites(Base):
    def setUp(self):
        super().setUp()
        if os.geteuid() == 0:
            self.skipTest('root writes to a read-only folder')
        # The step makes the state folder read-only (a full disk) before it fails, when $CTL/ro-<step> exists.
        ro = 'if [ -e "$CTL/ro-$DEPLOY_STEP" ]; then chmod a-w "$DEPLOY_STATE_DIR"; fi'
        self.ro_install = f'{LOGLINE}; echo "$DEPLOY_VERSION" > "$LIVE/app"; {ro}; {FAIL}'
        self.config({**STEPS, 'install': self.ro_install})
        self.addCleanup(lambda: os.path.isdir(self.state) and os.chmod(self.state, 0o755))

    def test_a_failed_journal_write_after_a_failed_install_still_rolls_back_in_that_run(self):
        self.deploy('v1')
        self.reset_log()
        self.ctl_file('ro-install')
        self.ctl_file('fail-install')
        p, out = self.deploy('v2')
        self.assertEqual((p.returncode, out['result'], out['version']), (74, 'journal-failed', 'v2'),
                         p.stdout + p.stderr)
        self.assertNotIn('Traceback', p.stderr)
        self.assertIn('cannot be written', out['reason'])
        self.assertIn('the rollback of v2 to v1 passed; the journal still says it is pending', out['reason'])
        self.assertEqual(self.lines(), ['build v2', 'migrate v2', 'install v2', 'rollback v2'])
        self.assertEqual(self.live_state(), ('v1', 'v1'))
        os.chmod(self.state, 0o755)
        self.ctl_clear('ro-install')
        self.ctl_clear('fail-install')
        self.reset_log()
        p, out = self.deploy('v3')   # the journal still had it pending: run again first (safe to run twice)
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertEqual(self.lines()[:2], ['rollback v2', 'build v3'])

    def test_a_rollback_run_while_the_journal_cannot_be_written_holds_the_lock_when_its_run_is_killed(self):
        self.deploy('v1')
        self.ctl_file('ro-install')
        self.ctl_file('fail-install')
        self.ctl_file('hang-rollback')
        proc = self.start('v2')
        self.wait_for('rollback-started', proc)
        self.kill9(proc)
        p, out = self.deploy('v3')   # the killed run's rollback still runs, unrecorded: it holds the lock
        self.assertEqual((p.returncode, out['result']), (75, 'busy'), p.stdout)
        self.ctl_file('go')
        lock = os.open(os.path.join(self.state, 'deploy.lock'), os.O_RDWR)
        self.addCleanup(os.close, lock)
        end = time.monotonic() + 20
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                self.assertLess(time.monotonic(), end, 'the rollback never let the lock go')
                time.sleep(0.05)
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.chmod(self.state, 0o755)
        for name in ('ro-install', 'fail-install', 'hang-rollback'):
            self.ctl_clear(name)
        p, out = self.deploy('v3')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)
        self.assertEqual(self.live_state(), ('v3', 'v3'))

    def test_a_service_a_rollback_starts_while_the_journal_cannot_be_written_never_holds_the_lock(self):
        service = f'{SERVICE}; {{ readlink /proc/$$/fd/* || true; }} > "$CTL/rollback-fds"'
        self.config({**STEPS, 'install': self.ro_install, 'rollback': f'{STEPS["rollback"]}; {service}'})
        self.deploy('v1')
        self.ctl_file('ro-install')
        self.ctl_file('fail-install')
        p, out = self.deploy('v2')
        pid = int(self.read_ctl('service.pid'))
        self.addCleanup(lambda: self.alive(pid) and os.kill(pid, signal.SIGKILL))
        self.assertEqual((p.returncode, out['result']), (74, 'journal-failed'), p.stdout)
        self.assertNotIn('deploy.lock', self.read_ctl('rollback-fds'))   # the command itself never gets the lock
        os.chmod(self.state, 0o755)
        self.ctl_clear('ro-install')
        self.ctl_clear('fail-install')
        p, out = self.deploy('v3')
        self.assertEqual((p.returncode, out['result']), (0, 'deployed'), p.stdout)   # not busy
        self.assertTrue(self.alive(pid))   # and the service was not touched
        again = int(self.read_ctl('service.pid'))   # the rollback ran again first and started its own
        self.addCleanup(lambda: self.alive(again) and os.kill(again, signal.SIGKILL))

    def test_a_journal_write_fsyncs_the_folder_after_the_rename(self):
        os.makedirs(self.state)
        calls = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            calls.append('folder' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file')
            return real_fsync(fd)

        def replace(a, b):
            calls.append('rename')
            return real_replace(a, b)

        os.fsync, os.replace = fsync, replace
        try:
            deploy.Store(self.state).save(deploy.empty_journal())
        finally:
            os.fsync, os.replace = real_fsync, real_replace
        self.assertEqual(calls, ['file', 'rename', 'folder'])

    def test_a_temp_file_a_killed_write_left_is_removed(self):
        os.makedirs(self.state)
        left = os.path.join(self.state, '.deploy.abc123')
        open(left, 'w').close()
        p, out = self.deploy('v1')
        self.assertEqual(out['result'], 'deployed', p.stdout)
        self.assertFalse(os.path.exists(left))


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
                 'a version of true': '{"version": true}',
                 'a pending rollback with no target': '{"version": 1, "pending_rollback": {"version": "v2"}}',
                 'a run with a bad session': '{"version": 1, "run": {"step": "install", "session": {"sid": "1"}}}',
                 'a run with an unknown record': '{"version": 1, "run": {"step": "install", "group": {"pgid": 9}}}',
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
            'a version of true': {'version': True, 'steps': STEPS},
            'a version of "1"': {'version': '1', 'steps': STEPS},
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

    def test_a_signal_while_the_result_is_written_does_not_cut_it_short(self):
        driver = ('import os, signal, sys; sys.path.insert(0, sys.argv[1]); import deploy;'
                  ' real = deploy.write_outputs\n'
                  'def write(res):\n    os.kill(os.getpid(), signal.SIGTERM); real(res)\n'
                  'deploy.write_outputs = write; sys.exit(deploy.main(sys.argv[2:]))')
        out = os.path.join(self.tmp, 'out')
        argv = self.args('run', 'v1', '--github-output')[4:]
        p = subprocess.run([sys.executable, '-I', '-B', '-c', driver, HERE] + argv,
                           env=dict(self.env, GITHUB_OUTPUT=out), capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(out) as f:
            self.assertEqual(f.read().splitlines()[0], 'result=deployed')

    def test_a_bad_mode_runs_nothing(self):
        p, out, _ = self.step(version='v1', mode='deploy')
        self.assertEqual(p.returncode, 2)
        self.assertIn("mode must be 'run' or 'recover'", p.stdout)
        self.assertEqual(self.lines(), [])


if __name__ == '__main__':
    unittest.main()
