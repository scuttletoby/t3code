#!/usr/bin/env python3
"""frame_time.py and its action: a scene's p99 frame time against its baseline from the same machine and its budget;
a missing, short or uncomparable scene never passes, and files from two machines or in a bad format judge nothing.
Run: python3 fork-ci/actions/frame-time/frame_time.test.py
"""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, unittest

import yaml

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
ACTION = os.path.join(HERE, 'action.yml')
sys.path.insert(0, HERE)
import frame_time as F  # noqa: E402

MACHINE = {'id': 'gpu-box', 'gpu': 'GPU 1', 'driver': '555.1'}


def frames(p99_ms, n=1000, fast=5.0):
    """n frames whose nearest-rank p99 is p99_ms: the slowest 1 % are p99_ms, the rest `fast`."""
    slow = n - (99 * n + 99) // 100 + 1
    return [fast] * (n - slow) + [p99_ms] * slow


class Files(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', self.d]))

    def p(self, name):
        return os.path.join(self.d, name)

    def write(self, name, data):
        with open(self.p(name), 'w', encoding='utf-8') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return self.p(name)

    def run_file(self, name, scenes, machine=MACHINE):
        # 'run' (ignored by the format) keeps two runs with the same frames from being the same file content
        return self.write(name, {'version': 1, 'run': name, 'machine': machine,
                                 'scenes': {k: {'frame_ms': v} for k, v in scenes.items()}})

    def config(self, scenes=None, **keys):
        return self.write('config.json', {'version': 1, 'scenes': scenes or {'forest': {}}, **keys})

    def gate(self, base, res, config=None, extra=()):
        out = io.StringIO()
        args = ['--config', config or self.config(), '--github-output', self.p('gh-out')]
        args += [x for b in ([base] if isinstance(base, str) else base) for x in ('--baseline', b)]
        args += [x for r in ([res] if isinstance(res, str) else res) for x in ('--results', r)]
        with contextlib.redirect_stdout(out):
            code = F.main(args + list(extra))
        with open(self.p('gh-out'), encoding='utf-8') as f:
            outputs = dict(line.split('=', 1) for line in f.read().splitlines())
        return code, out.getvalue(), outputs


class P99(unittest.TestCase):
    def test_nearest_rank_without_interpolation(self):
        self.assertEqual(F.p99(list(range(1, 101))), 99)
        self.assertEqual(F.p99(list(range(1, 1001))), 990)
        self.assertEqual(F.p99([3.0, 1.0, 2.0]), 3.0)
        self.assertEqual(F.p99(frames(7.25)), 7.25)
        self.assertEqual(F.p99(frames(7.25, n=1234)), 7.25)


class Gate(Files):
    def test_the_same_frame_times_pass(self):
        code, text, out = self.gate(self.run_file('b.json', {'forest': frames(7.0)}),
                                    self.run_file('r.json', {'forest': frames(7.0)}))
        self.assertEqual(code, 0, text)
        self.assertEqual(out['result'], 'pass')
        self.assertIn('| forest | 7.00 ms | 7.00 ms | +0.0% | ok |', text)

    def test_slower_past_both_margins_fails(self):
        code, text, out = self.gate(self.run_file('b.json', {'forest': frames(7.0)}),
                                    self.run_file('r.json', {'forest': frames(7.5)}))
        self.assertEqual(code, 1, text)
        self.assertEqual(out['result'], 'fail')
        self.assertIn('forest: slower (+0.50 ms, allowed 0.21 ms)', out['reason'])
        self.assertIn('| **slower** |', text)

    def test_slower_within_the_percent_or_the_noise_floor_passes(self):
        base = self.run_file('b.json', {'forest': frames(7.0)})
        self.assertEqual(self.gate(base, self.run_file('r.json', {'forest': frames(7.2)}))[0], 0)   # 2.9 % < 3 %
        cfg = self.config(max_slower_pct=0, min_slower_ms=0.5)
        self.assertEqual(self.gate(base, self.run_file('r.json', {'forest': frames(7.5)}), cfg)[0], 0)  # 0.5 ms
        self.assertEqual(self.gate(base, self.run_file('r.json', {'forest': frames(7.51)}), cfg)[0], 1)

    def test_faster_is_marked_and_passes(self):
        code, text, _ = self.gate(self.run_file('b.json', {'forest': frames(7.0)}),
                                  self.run_file('r.json', {'forest': frames(6.0)}))
        self.assertEqual(code, 0, text)
        self.assertIn('| faster |', text)

    def test_over_its_budget_fails_even_when_no_slower(self):
        cfg = self.config({'forest': {'budget_ms': 6.94}})
        code, text, out = self.gate(self.run_file('b.json', {'forest': frames(7.0)}),
                                    self.run_file('r.json', {'forest': frames(7.0)}), cfg)
        self.assertEqual(code, 1, text)
        self.assertIn('forest: over-budget (p99 7.00 ms is over the budget 6.94 ms)', out['reason'])
        # the top-level budget is every scene's, a scene's own wins
        cfg = self.config({'forest': {}, 'city': {'budget_ms': 9}}, budget_ms=6.94)
        code, _, out = self.gate(self.run_file('b.json', {'forest': frames(6), 'city': frames(8)}),
                                 self.run_file('r.json', {'forest': frames(6), 'city': frames(8)}), cfg)
        self.assertEqual(code, 0, out)

    def test_a_scene_not_in_the_results_or_too_short_never_passes(self):
        base = self.run_file('b.json', {'forest': frames(7.0), 'city': frames(7.0)})
        cfg = self.config({'forest': {}, 'city': {}})
        code, _, out = self.gate(base, self.run_file('r.json', {'forest': frames(7.0)}), cfg)
        self.assertEqual(code, 1)
        self.assertIn('city: not-measured (not in the results)', out['reason'])
        code, _, out = self.gate(base, self.run_file('r.json', {'forest': frames(7.0), 'city': frames(7.0, n=999)}),
                                 cfg)
        self.assertEqual(code, 1)
        self.assertIn('city: not-measured (999 frames after warmup, needs 1000)', out['reason'])

    def test_a_budget_only_scene_without_a_baseline_is_judged_by_its_budget_and_says_so(self):
        base = self.run_file('b.json', {'forest': frames(7.0)})
        res = self.run_file('r.json', {'forest': frames(7.0), 'new': frames(6.0)})
        code, text, out = self.gate(base, res, self.config({'forest': {}, 'new': {'budget_ms': 6.94,
                                                                                  'budget_only': True}}))
        self.assertEqual(code, 0, text)
        self.assertIn('not in the baseline: budget-only in the config, judged by its budget 6.94 ms only', text)
        code, _, out = self.gate(base, res, self.config({'forest': {}, 'new': {'budget_ms': 5.5,
                                                                               'budget_only': True}}))
        self.assertEqual(code, 1)
        self.assertIn('new: over-budget', out['reason'])
        # budget-only does not skip a usable baseline: a slower scene still fails
        code, _, out = self.gate(self.run_file('b2.json', {'forest': frames(7.0), 'new': frames(5.0)}), res,
                                 self.config({'forest': {}, 'new': {'budget_ms': 6.94, 'budget_only': True}}))
        self.assertEqual(code, 1)
        self.assertIn('new: slower', out['reason'])

    def test_runs_are_pooled_and_each_runs_warmup_dropped(self):
        # two runs of 600 frames, each starting with 100 slow warmup frames: 1000 frames once those are dropped
        run = [50.0] * 100 + frames(7.0, n=500)
        base = [self.run_file('b1.json', {'forest': run}), self.run_file('b2.json', {'forest': run})]
        res = [self.run_file('r1.json', {'forest': run}), self.run_file('r2.json', {'forest': run})]
        self.assertEqual(self.gate(base, res, self.config(warmup_frames=100))[0], 0)
        code, _, out = self.gate(base, res, self.config(warmup_frames=99))
        self.assertEqual(code, 0, out)   # the same slow frames on both sides
        self.assertEqual(self.gate(base, res[:1], self.config(warmup_frames=100))[0], 1)   # 500 frames: too few

    def test_a_scene_measured_but_not_configured_is_listed_not_judged(self):
        code, text, _ = self.gate(self.run_file('b.json', {'forest': frames(7.0)}),
                                  self.run_file('r.json', {'forest': frames(7.0), 'extra': frames(99.0)}))
        self.assertEqual(code, 0, text)
        self.assertIn('Measured but not in the config (not judged): extra', text)

    def test_summary_and_out_get_the_table(self):
        code, _, _ = self.gate(self.run_file('b.json', {'forest': frames(7.0)}),
                               self.run_file('r.json', {'forest': frames(7.0)}),
                               extra=['--summary', self.p('summary.md'), '--out', self.p('report.md')])
        self.assertEqual(code, 0)
        for name in ('summary.md', 'report.md'):
            with open(self.p(name), encoding='utf-8') as f:
                text = f.read()
            self.assertIn('| forest | 7.00 ms |', text)
            self.assertIn('Machine: driver `555.1`, gpu `GPU 1`, id `gpu-box`', text)


class Unjudged(Files):
    def assertUnjudged(self, base, res, config=None, word=''):
        code, text, out = self.gate(base, res, config)
        self.assertEqual(code, 2, text)
        self.assertEqual(out['result'], 'error')
        self.assertIn(word, out['reason'])
        self.assertNotIn('## Frame time', text)   # no table: nothing was judged

    def test_two_machines_judge_nothing(self):
        other = {**MACHINE, 'driver': '556.0'}
        base = self.run_file('b.json', {'forest': frames(7.0)})
        self.assertUnjudged(base, self.run_file('r.json', {'forest': frames(7.0)}, other),
                            word='different machines (driver: 555.1 vs 556.0)')
        self.assertUnjudged([base, self.run_file('b2.json', {'forest': frames(7.0)}, other)],
                            self.run_file('r.json', {'forest': frames(7.0)}), word='another machine')
        self.assertUnjudged(base, self.run_file('r.json', {'forest': frames(7.0)}, {'gpu': 'GPU 1'}),
                            word='names no machine')

    def test_bad_run_files_judge_nothing(self):
        good = self.run_file('b.json', {'forest': frames(7.0)})
        for data, word in [('{"version": 1, "machine": {"id": "x"}, "scenes": {"forest": {"frame_ms": [NaN]}}}',
                            'NaN is not a number'),
                           ({'version': 1, 'machine': MACHINE, 'scenes': {'forest': {'frame_ms': [1, -2]}}},
                            'frame_ms must be a list of numbers above 0'),
                           ({'version': 1, 'machine': MACHINE, 'scenes': {'forest': {'frame_ms': [True]}}},
                            'frame_ms must be'),
                           ({'version': 1, 'machine': MACHINE, 'scenes': {'a|b': {'frame_ms': [1]}}},
                            'is not letters'),
                           ({'version': 1, 'machine': {'id': 'x|y'}, 'scenes': {}}, 'short line of text'),
                           ({'version': 2, 'machine': MACHINE, 'scenes': {}}, 'not a frame-time file'),
                           ('not json', 'unreadable')]:
            with self.subTest(word=word):
                self.assertUnjudged(good, self.write('r.json', data), word=word)
        self.assertUnjudged(good, self.p('missing.json'), word='is missing')

    def test_a_short_or_missing_baseline_scene_judges_nothing_even_within_its_budget(self):
        # the lens repro: base 50 frames at 2 ms, change 1000 at 5 ms (+150 %), budget 10 ms
        cfg = self.config({'a': {}}, budget_ms=10)
        res = self.run_file('r.json', {'a': [5.0] * 1000})
        self.assertUnjudged(self.run_file('b.json', {'a': [2.0] * 50}), res, cfg,
                            word='a: the baseline has 50 frames after warmup, needs 1000')
        self.assertUnjudged(self.run_file('b.json', {}), res, cfg, word='a: not in the baseline')
        # without a budget too, and every such scene is named
        cfg = self.config({'a': {}, 'b': {}, 'c': {}})
        self.assertUnjudged(self.run_file('b.json', {'b': frames(7.0)}),
                            self.run_file('r.json', {'a': frames(7.0), 'b': frames(7.0), 'c': frames(7.0)}), cfg,
                            word='a: not in the baseline; c: not in the baseline')

    def test_a_number_too_big_for_a_float_judges_nothing(self):
        good = self.run_file('b.json', {'forest': frames(7.0)})
        huge = '1' + '0' * 400
        self.assertUnjudged(good, self.write('r.json', '{"version": 1, "machine": {"id": "x"}, "scenes": '
                                                       '{"forest": {"frame_ms": [%s]}}}' % huge),
                            word='frame_ms must be a list of numbers above 0')
        self.assertUnjudged(good, good, self.write('config.json', '{"version": 1, "scenes": {"forest": {}}, '
                                                                  '"budget_ms": %s}' % huge), word='budget_ms')

    def test_the_same_file_twice_judges_nothing(self):
        b = self.run_file('b.json', {'forest': frames(7.0)})
        r = self.run_file('r.json', {'forest': frames(7.5)})
        copy = self.p('b-copy.json')
        shutil.copyfile(b, copy)
        link = self.p('b-link.json')
        os.symlink(b, link)
        for base, res, word in [([b, b], r, 'given twice'), ([b, link], r, 'given twice'),
                                ([b, copy], r, 'the same content'), (b, [r, r], 'given twice'),
                                (b, b, 'given twice'), (b, copy, 'the same content'),
                                ([b, os.path.join(self.d, '.', 'b.json')], r, 'given twice')]:
            with self.subTest(base=base, res=res):
                self.assertUnjudged(base, res, word=word)

    def test_bad_arguments_write_result_error(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = F.main(['--config', self.config(), '--results', self.run_file('r.json', {'forest': frames(7)}),
                           '--github-output', self.p('gh-out')])
        self.assertEqual(code, 2)
        with open(self.p('gh-out'), encoding='utf-8') as f:
            outputs = dict(line.split('=', 1) for line in f.read().splitlines())
        self.assertEqual(outputs['result'], 'error')
        self.assertIn('--baseline', outputs['reason'])

    def test_a_bad_config_judges_nothing(self):
        b = self.run_file('b.json', {'forest': frames(7.0)})
        r = self.run_file('r.json', {'forest': frames(7.0)})
        for cfg, word in [({'version': 1, 'scenes': {'forest': {}}, 'tolerance': 3}, 'does not know: tolerance'),
                          ({'scenes': {'forest': {}}}, 'version must be 1'),
                          ({'version': 1, 'scenes': {}}, 'at least one scene'),
                          ({'version': 1, 'scenes': {'forest': {'budget': 7}}}, 'must be an object with only'),
                          ({'version': 1, 'scenes': {'forest': {'budget_ms': 0}}}, 'above 0'),
                          ({'version': 1, 'scenes': {'forest': {}}, 'min_samples': 50}, 'at least 100'),
                          ({'version': 1, 'scenes': {'forest': {}}, 'max_slower_pct': -1}, '0 to 100'),
                          ({'version': 1, 'scenes': {'forest': {}}, 'warmup_frames': 1.5}, 'warmup_frames'),
                          ({'version': 1, 'scenes': {'forest': {'budget_only': True}}}, 'budget_only needs a budget_ms'),
                          ({'version': 1, 'scenes': {'forest': {'budget_ms': 7, 'budget_only': 1}}},
                           'budget_only must be true or false')]:
            with self.subTest(word=word):
                self.assertUnjudged(b, r, self.write('config.json', cfg), word=word)


class Step(Files):
    def run_step(self, **inputs):
        with open(ACTION, encoding='utf-8') as f:
            (step,) = yaml.safe_load(f)['runs']['steps']
        env = {k: v for k, v in os.environ.items() if not k.startswith(('GITHUB_', 'PYTHON'))}
        env.update(GITHUB_ACTION_PATH=HERE, GITHUB_STEP_SUMMARY=self.p('summary.md'), GITHUB_OUTPUT=self.p('gh-out'),
                   CONFIG=self.config(), OUT='',
                   BASELINE=self.run_file('b.json', {'forest': frames(7.0)}) + '\n',
                   RESULTS=f'{self.run_file("r1.json", {"forest": frames(7.0, n=500)})}\n\n'
                           f'{self.run_file("r2.json", {"forest": frames(7.0, n=500)})}\n')
        env.update(inputs)
        return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step['run']], env=env,
                              capture_output=True, text=True, cwd=self.d)

    def test_the_step_execs_the_script_with_inputs_by_env_only(self):
        with open(ACTION, encoding='utf-8') as f:
            action = yaml.safe_load(f)
        (step,) = action['runs']['steps']
        self.assertIn('exec python3 -I "$GITHUB_ACTION_PATH/frame_time.py"', step['run'])
        self.assertNotIn('${{', step['run'])
        self.assertEqual(step['id'], 'judge')
        self.assertEqual(set(action['outputs']), {'result', 'reason'})

    def test_the_step_pools_every_results_line_and_writes_the_outputs(self):
        r = self.run_step(OUT=self.p('report.md'))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.p('gh-out'), encoding='utf-8') as f:
            self.assertIn('result=pass\n', f.read())
        with open(self.p('summary.md'), encoding='utf-8') as f:
            self.assertIn('| forest | 7.00 ms | 7.00 ms |', f.read())
        self.assertTrue(os.path.exists(self.p('report.md')))

    def test_the_step_fails_on_a_slower_change(self):
        r = self.run_step(RESULTS=self.run_file('r.json', {'forest': frames(8.0)}))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('::error::frame-time: forest: slower', r.stdout)


    def test_the_step_with_every_baseline_line_blank_writes_result_error(self):
        r = self.run_step(BASELINE='\n\n')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        with open(self.p('gh-out'), encoding='utf-8') as f:
            self.assertIn('result=error\n', f.read())

if __name__ == '__main__':
    unittest.main()
