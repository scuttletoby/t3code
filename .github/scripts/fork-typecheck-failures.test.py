#!/usr/bin/env python3
"""Tests of fork-typecheck-failures.py: vp's summary is fixed text, and the reruns are a fake that records each task.
Nothing runs vp. Run: python3 <this>."""
import importlib.util, io, os, sys, unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('fork_typecheck_failures',
                                               os.path.join(HERE, 'fork-typecheck-failures.py'))
ftf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ftf)

# The end of `vp run --last-details` after the #1149 run, colored as on CI: evals failed, vp stopped three others.
SUMMARY = '\n'.join([
    '\x1b[1mStatistics:\x1b[0m   30 tasks • 0 cache hits • 1 cache miss • 4 failed',
    '  [1] @t3tools/contracts#typecheck: ~/packages/contracts$ effect-tsgo tsrs --noEmit \x1b[32m✓\x1b[0m',
    '      → Cache disabled in task configuration',
    '  [27] \x1b[1m@t3tools/evals#typecheck\x1b[0m: ~/evals$ effect-tsgo tsrs --noEmit \x1b[31m✗ (exit code: 2)\x1b[0m',
    '  [28] @t3tools/provider-opencode#typecheck: ~/packages/provider-opencode$ effect-tsgo tsrs --noEmit '
    '✗ (exit code: 137)',
    '  [29] @t3tools/scripts#typecheck: ~/scripts$ effect-tsgo tsrs --noEmit ✗ (exit code: 137)',
    '  [30] @t3tools/marketing#typecheck: ~/apps/marketing$ astro check ✗ (exit code: 137)',
])


def run(summary):
    reruns, out = [], io.StringIO()
    ftf.report(summary, reruns.append, out)
    return reruns, out.getvalue()


class Failures(unittest.TestCase):
    def test_names_each_failed_task_and_its_exit_code(self):
        # Does the script find the failed tasks in vp's colored summary, and only those?
        self.assertEqual(ftf.failed_tasks(SUMMARY), [
            ('@t3tools/evals#typecheck', 2), ('@t3tools/provider-opencode#typecheck', 137),
            ('@t3tools/scripts#typecheck', 137), ('@t3tools/marketing#typecheck', 137)])

    def test_reruns_only_the_task_that_failed_on_its_own(self):
        # Does it rerun the task whose errors were lost, and not the ones vp stopped?
        reruns, out = run(SUMMARY)
        self.assertEqual(reruns, ['@t3tools/evals#typecheck'])
        self.assertIn('@t3tools/evals#typecheck: exit code 2', out)
        self.assertIn('@t3tools/scripts#typecheck: exit code 137', out)
        self.assertIn('stopped by a signal', out)

    def test_prints_the_summary_when_it_names_no_failed_task(self):
        # When vp failed before any task (a config error), does the log still say something?
        reruns, out = run('vp: no such task\n')
        self.assertEqual(reruns, [])
        self.assertIn('no failed task', out)
        self.assertIn('vp: no such task', out)


if __name__ == '__main__':
    unittest.main()
