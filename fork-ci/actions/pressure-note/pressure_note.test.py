"""pressure-note (action.yml, pressure_note.sh). Questions: does start then end leave the numbers in the log and,
for a job that did not succeed, the one notice the re-run decision reads? Does every failure (bad phase, bad time
limit, a release without the script, a probe that hangs) end as a warning with exit 0? Does every warning start with
the words fork-ci-rerun.py reads as "the probe may have left no note" (its PROBE_WARNS), so a note another step printed
is refused, and is the default time limit the re-run's probe_limit_seconds? Does action.yml pass its inputs, and does a
release commit carry the script the action runs?"""
import calendar, importlib.util, json, os, re, subprocess, sys, tempfile, time, unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
WRAPPER = os.path.join(HERE, 'pressure_note.sh')
_spec = importlib.util.spec_from_file_location('fork_ci_rerun', os.path.join(ROOT, '.github', 'scripts', 'fork-ci-rerun.py'))
cr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cr)
CFG = cr.load()   # .github/fork-ci-rerun.json, the re-run decision's own config
WARNING = '::warning::'


def run(phase, action_path=HERE, status='', limit='30', temp=None):
    env = {'PATH': os.environ['PATH'], 'GITHUB_ACTION_PATH': action_path, 'PHASE': phase,
           'JOB_STATUS': status, 'TIME_LIMIT': limit, 'RUNNER_TEMP': temp or tempfile.mkdtemp()}
    return subprocess.run(['bash', WRAPPER], env=env, capture_output=True, text=True, timeout=60)


def warnings(out):
    """Each ::warning:: line's message as GitHub keeps it (the workflow-command escaping undone)."""
    return [line[len(WARNING):].replace('%0A', '\n').replace('%0D', '\r').replace('%25', '%')
            for line in out.stdout.splitlines() if line.startswith(WARNING)]


def action_default(name):
    with open(os.path.join(HERE, 'action.yml'), encoding='utf-8') as f:
        m = re.search(rf'^  {re.escape(name)}:\n(?:    .*\n|      .*\n)*?    default: "([^"]*)"$', f.read(), re.M)
    return m and m.group(1)


T0 = calendar.timegm(time.strptime('2026-11-01T10:00:00Z', '%Y-%m-%dT%H:%M:%SZ'))


def step(name, at, took):
    iso = lambda t: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(T0 + t))
    return {'name': name, 'status': 'completed', 'conclusion': 'success', 'started_at': iso(at),
            'completed_at': iso(at + took)}


def failed_job(end_took):
    """A failed job with the two probe steps (start at 5 s, the end step at 100 s): its note window is 91-100 s."""
    return {'name': 'Test (1)', 'conclusion': 'failure', 'status': 'completed',
            'steps': [step('Checkout', 0, 5), step(CFG['probe_start_step'], 5, 1),
                      dict(step('Test', 6, 94), conclusion='failure'), step(CFG['probe_end_step'], 100, end_took)]}


# A note a step of the PR's code printed (any step can print a workflow command), its seconds inside the window.
FORGED = {'title': cr.NOTE_TITLE, 'annotation_level': 'notice', 'path': '.github',
          'message': cr.NOTE_HEAD + json.dumps({'status': 'failure', 'seconds': 95, 'host': {'full_share': 50.0},
                                                'cgroups': []})}


def as_annotations(out):
    return [{'title': '', 'annotation_level': 'warning', 'path': '.github', 'message': m} for m in warnings(out)]


class PressureNote(unittest.TestCase):
    def test_start_then_end_of_a_failed_job_leaves_the_notice(self):
        temp = tempfile.mkdtemp()
        self.assertEqual(run('start', temp=temp).returncode, 0)
        out = run('end', status='failure', temp=temp)
        self.assertEqual(out.returncode, 0)
        self.assertIn('fork-ci-pressure: job failure', out.stdout + out.stderr)
        self.assertRegex(out.stdout + out.stderr, r'::notice title=fork-ci-pressure::fork-ci-pressure v1 \{')

    def test_a_job_that_succeeded_gets_the_log_line_and_no_notice(self):
        temp = tempfile.mkdtemp()
        run('start', temp=temp)
        out = run('end', status='success', temp=temp)
        self.assertEqual(out.returncode, 0)
        self.assertIn('fork-ci-pressure: job success', out.stdout + out.stderr)
        self.assertNotIn('::notice', out.stdout + out.stderr)

    def test_a_bad_phase_or_time_limit_is_a_warning_never_a_failure(self):
        out = run('middle')
        self.assertEqual(out.returncode, 0)
        self.assertIn('::warning::fork-ci-pressure: phase must be start or end', out.stdout)
        for limit in ('soon', '', '0', '00', '000', ' 0', '0 ', '-1', '1.5'):
            with self.subTest(limit=limit):
                temp = tempfile.mkdtemp()
                began = time.monotonic()
                out = run('start', action_path=self.fake_release('import time\ntime.sleep(30)\n'), limit=limit,
                          temp=temp)
                self.assertLess(time.monotonic() - began, 15)   # refused, not run without a limit (`timeout 0`)
                self.assertEqual(out.returncode, 0)
                self.assertEqual(warnings(out), [f"{cr.PROBE_WARNS} time-limit '{limit}' is not a whole number of "
                                                 'seconds above 0; no numbers'])
        out = run('start', limit='040', temp=tempfile.mkdtemp())   # leading zeros are still 40 s
        self.assertEqual((out.returncode, warnings(out)), (0, []))

    def fake_release(self, script_text):
        root = tempfile.mkdtemp()
        action = os.path.join(root, 'fork-ci', 'actions', 'pressure-note')
        os.makedirs(action)
        if script_text is not None:
            os.makedirs(os.path.join(root, '.github', 'scripts'))
            with open(os.path.join(root, '.github', 'scripts', 'fork-ci-pressure.py'), 'w') as f:
                f.write(script_text)
        return action

    def test_a_release_without_the_script_is_a_warning(self):
        out = run('start', action_path=self.fake_release(None))
        self.assertEqual(out.returncode, 0)
        self.assertIn('fork-ci-pressure.py is not in this release', out.stdout)

    def test_a_probe_that_hangs_is_stopped_at_the_time_limit(self):
        began = time.monotonic()
        out = run('start', action_path=self.fake_release('import time\ntime.sleep(30)\n'), limit='1')
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(out.returncode, 0)
        self.assertIn('::warning::fork-ci-pressure: start stopped (exit 124)', out.stdout)

    def test_a_probe_that_fails_is_a_warning(self):
        out = run('end', action_path=self.fake_release('raise SystemExit(3)\n'))
        self.assertEqual(out.returncode, 0)
        self.assertIn('end stopped (exit 3)', out.stdout)

    def every_warning(self):
        """(label, output) for each way the action warns."""
        return [('bad phase', run('middle')), ('bad time limit', run('start', limit='0')),
                ('no script', run('start', action_path=self.fake_release(None))),
                ('probe hangs', run('end', action_path=self.fake_release('import time\ntime.sleep(30)\n'), limit='1')),
                ('probe fails', run('end', action_path=self.fake_release('raise SystemExit(3)\n')))]

    def test_every_warning_starts_with_the_words_the_rerun_reads(self):
        """fork-ci-rerun.py reads no note of a job whose probe warned, by PROBE_WARNS (one source: its constant). Each
        way the action warns, and every warning line in the wrapper's text, starts with it."""
        for label, out in self.every_warning():
            with self.subTest(label):
                self.assertEqual(out.returncode, 0)
                self.assertTrue(warnings(out))
                for w in warnings(out):
                    self.assertTrue(w.startswith(cr.PROBE_WARNS), w)
        with open(WRAPPER, encoding='utf-8') as f:
            text = f.read()
        self.assertEqual(re.findall(r'::warning::(\S*)', text), [cr.PROBE_WARNS])   # one warn(), with the prefix
        self.assertEqual(len(re.findall(r'^\s*(?:echo|printf)\b', text, re.M)), 1)   # nothing prints but warn()

    def test_a_stopped_or_failed_probe_with_a_forged_note_is_refused(self):
        """The case of the review (#1123): a step prints a pressure note, then the end probe hangs or fails and leaves
        none, in an end step shorter than probe_limit_seconds. The job's annotations as GitHub keeps them, read by the
        real note_of: refused, because the action's warning carries the probe's words. Old code (pressure-note:): the
        forged note was read as the job's own."""
        job = failed_job(end_took=2)
        self.assertEqual(cr.note_of(CFG, job, [FORGED])[1], None)   # alone, the forged note fits: the warning decides
        for label, out in self.every_warning():
            with self.subTest(label):
                for annotations in ([FORGED] + as_annotations(out), as_annotations(out) + [FORGED]):
                    note, why = cr.note_of(CFG, job, annotations)
                    self.assertIsNone(note)
                    self.assertIn('the probe warned', why)

    def test_the_default_time_limit_is_the_reruns_probe_limit(self):
        """One value: a probe stopped at the action's default makes the end step take that long, and the re-run reads
        no note of an end step that took probe_limit_seconds or more. A default below it would let a stopped probe's
        end step pass the step-time check."""
        default = action_default('time-limit')
        self.assertEqual(default, str(CFG['probe_limit_seconds']))
        note, why = cr.note_of(CFG, failed_job(end_took=int(default)), [FORGED])
        self.assertIsNone(note)
        self.assertIn("probe's limit", why)

    def test_inputs_are_escaped_in_the_warning(self):
        """A phase with %, CR or LF stays one warning line: it cannot end the line and print a command of its own."""
        out = run('x%0A\r\n::notice title=fork-ci-pressure::fork-ci-pressure v1 {}')
        self.assertEqual(out.returncode, 0)
        self.assertEqual([l for l in out.stdout.splitlines() if l.startswith('::')],
                         [f'{WARNING}{cr.PROBE_WARNS} phase must be start or end, not '
                          "'x%250A%0D%0A::notice title=fork-ci-pressure::fork-ci-pressure v1 {}'; no numbers"])
        out = run('start', limit='9%\n::notice::x')
        self.assertEqual(len([l for l in out.stdout.splitlines() if l.startswith('::')]), 1)
        self.assertIn("'9%25%0A::notice::x'", out.stdout)

    def test_action_yml_passes_its_inputs_to_the_wrapper(self):
        with open(os.path.join(HERE, 'action.yml'), encoding='utf-8') as f:
            text = f.read()
        for line in ('PHASE: ${{ inputs.phase }}', 'JOB_STATUS: ${{ inputs.job-status }}',
                     'TIME_LIMIT: ${{ inputs.time-limit }}', 'run: exec bash "$GITHUB_ACTION_PATH/pressure_note.sh"'):
            self.assertIn(line, text)
        self.assertTrue(re.search(r'^  using: composite$', text, re.M))

    def test_a_release_commit_carries_the_script_the_action_runs(self):
        with open(os.path.join(ROOT, '.github', 'fork-ci-release.json'), encoding='utf-8') as f:
            paths = json.load(f)['paths']
        self.assertIn('fork-ci', paths)
        self.assertIn('.github/scripts/fork-ci-pressure.py', paths)
        self.assertTrue(os.path.isfile(os.path.join(HERE, '..', '..', '..', '.github', 'scripts', 'fork-ci-pressure.py')))


if __name__ == '__main__':
    unittest.main()
