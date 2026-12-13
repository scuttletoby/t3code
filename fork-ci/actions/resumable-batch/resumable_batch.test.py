#!/usr/bin/env python3
"""resumable_batch.py and its action, run as the real process on synthetic batches: a batch stopped anywhere and
resumed reports the same bytes as one that never stopped, only missing cases run again, and stale, unknown and
surviving cases are never mixed. Run: python3 fork-ci/actions/resumable-batch/resumable_batch.test.py
"""
import fcntl, hashlib, json, os, shutil, signal, subprocess, sys, tempfile, unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, 'resumable_batch.py')
VERSIONS = ('source', 'tests', 'inputs', 'runtime', 'tool', 'rubric')
LINUX = os.path.isdir('/proc/self/fdinfo')   # elsewhere the tool cannot see who holds a lock, and only waits

# The batch's command. `do.json` (read by nothing but this) says how a case goes; a case it does not name is killed.
# ran.log gets one line per case it was asked for.
CHECK = r'''
import json, os, signal, subprocess, sys
part, do = os.environ['BATCH_PART'], json.load(open('do.json'))
cases = json.load(open(os.environ['BATCH_CASES']))
open('ran.log', 'a').write(''.join(f'{part}/{c}\n' for c in cases))
open(os.environ['TMPDIR'] + '/left', 'w').write('x')
out = {}
for c in cases:
    how = do.get(f'{part}/{c}', 'killed')
    if how in ('SIGKILL', 'SIGTERM'):      # the batch tool itself is stopped while this part is half done
        del do[f'{part}/{c}']
        json.dump(do, open('do.json', 'w'))
        os.kill(os.getppid(), getattr(signal, how))
        if how == 'SIGTERM':
            signal.pause()
        sys.exit(1)
    if how.startswith('plant a bug'):      # 'plant a bug[, SIGKILL or SIGTERM to the tool][, put it back when ended]'
        source = open('source.txt').read()
        def put_back(*_):
            open('source.txt', 'w').write(source)
            sys.exit(1)
        if 'put it back' in how:
            signal.signal(signal.SIGTERM, put_back)
        open('source.txt', 'w').write('a planted bug')
        open('left.pid', 'w').write(str(os.getpid()))
        for fd in (1, 2):
            os.dup2(os.open(os.devnull, os.O_WRONLY), fd)
        for name in ('SIGKILL', 'SIGTERM'):
            if name in how:
                os.kill(os.getppid(), getattr(signal, name))
        while True:                        # it hangs: only a signal ends it
            signal.pause()
    if how == 'leave a process':
        p = subprocess.Popen(['sleep', '60'], start_new_session=True, close_fds=False, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        open('left.pid', 'w').write(str(p.pid))
        how = 'killed'
    if how == 'exit 3':
        sys.exit(3)
    if how == 'hang':
        signal.pause()
    if how.startswith('edit the '):
        open(how.removeprefix('edit the ') + '.txt', 'a').write('edited')
    if how == 'fill the scratch':
        open(os.environ['TMPDIR'] + '/big', 'wb').write(b'x' * (3 << 20))
    if how == 'lock a folder':
        os.mkdir(os.environ['TMPDIR'] + '/ro')
        open(os.environ['TMPDIR'] + '/ro/f', 'w').close()
        os.chmod(os.environ['TMPDIR'] + '/ro', 0o500)
    if how == 'no outcome':
        continue
    if how == 'not asked':
        c = 'other'
    out[c] = {'outcome': how}
    if how == 'a long story':
        out[c] = {'outcome': 'killed', 'what': '\u00e9' * (12 << 20)}
text = json.dumps({'cases': out}, ensure_ascii=False)
open(os.environ['BATCH_RESULT'], 'w', encoding='utf-8').write('{' if 'not json' in do.values() else text)
'''
# Another run that is alive: it holds argv[1] until its stdin is closed.
HOLD = 'import fcntl, os, sys; fcntl.flock(os.open(sys.argv[1], 0), 2); print(flush=True); sys.stdin.read()'
DO = {'p1/b': 'survived', 'p3/a': 'survived'}
CASES = [f'p{n}/{c}' for n in (1, 2, 3) for c in 'ab']


class Batch(unittest.TestCase):
    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', self.top]))
        self.new('work')

    def new(self, name):
        """A fresh batch folder of three parts with two cases each, and nothing stored."""
        self.d = os.path.join(self.top, name)
        os.makedirs(self.d)
        for v in VERSIONS:
            self.write(f'{v}.txt', f'{v} 1\n')
        self.state = 'state'
        self.write('check.py', CHECK)
        self.write('do.json', DO)
        self.config = {
            'version': 1, 'run': [sys.executable, 'check.py'],
            'key': {v: {'files': [f'{v}.txt']} for v in VERSIONS} | {'runtime': {'command': ['cat', 'runtime.txt']}},
            'outcomes': {'killed': 'settled', 'survived': 'surviving'}, 'scratch_mb': 2,
            'parts': [{'id': f'p{n}', 'cases': ['a', 'b']} for n in (1, 2, 3)]}

    def p(self, *names):
        return os.path.join(self.d, *names)

    def write(self, name, data):
        with open(self.p(name), 'w', encoding='utf-8') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def read(self, name):
        with open(self.p(name), encoding='utf-8') as f:
            return f.read()

    def tool(self, mode='run', *extra):
        """(exit code, the report or None, the cases it ran, stderr). An earlier run's report is always in its place."""
        self.write('batch.json', self.config)
        self.write('ran.log', '')
        self.write('report.json', {'complete': True, 'of': 'an earlier run'})
        r = subprocess.run([sys.executable, '-I', TOOL, mode, '--config=batch.json', f'--state={self.state}',
                            '--report=report.json', '--github-output=out', *extra], cwd=self.d, text=True,
                           capture_output=True, env={**os.environ, 'RUNNER_TEMP': self.top})
        report = json.loads(self.read('report.json')) if os.path.exists(self.p('report.json')) else None
        return r.returncode, report, self.read('ran.log').split(), r.stderr

    def scratch(self):
        """The run folders left in the scratch root."""
        base = os.path.join(self.top, f'resumable-batch-{os.getuid()}')
        return sorted(n for n in os.listdir(base) if n.startswith('run-')) if os.path.isdir(base) else []

    def wait_for_the_killed_runs_command(self):
        fd = os.open(self.d, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        finally:
            os.close(fd)

    def group(self, report, name):
        return [f'{r["part"]}/{r["case"]}' for r in report[name]]

    def stored(self, part):
        return self.p('state', f'part-{hashlib.sha256(part.encode()).hexdigest()[:32]}.json')


class Resume(Batch):
    def test_a_batch_stopped_at_any_case_and_resumed_reports_the_same_bytes_as_one_that_never_stopped(self):
        code, report, ran, _ = self.tool()
        self.assertEqual((code, ran), (0, CASES))
        self.assertEqual(report['totals'], {'settled': 4, 'surviving': 2, 'stale': 0, 'unknown': 0})
        self.assertEqual(self.group(report, 'surviving'), ['p1/b', 'p3/a'])
        whole = self.read('report.json')
        for how, exit_code in (('SIGTERM', 128 + signal.SIGTERM), ('SIGKILL', -signal.SIGKILL)):
            for i, case in enumerate(CASES):
                with self.subTest(how=how, case=case):
                    self.new(f'{how}-{i}')
                    self.write('do.json', {**DO, case: how})
                    code, report, _, err = self.tool()
                    self.assertEqual(code, exit_code, err)
                    finished = CASES[:i - i % 2]   # the parts before the one that was stopped
                    if how == 'SIGTERM':
                        self.assertEqual(self.group(report, 'unknown'), CASES[len(finished):])
                        self.assertEqual(self.scratch(), [])
                    else:
                        self.wait_for_the_killed_runs_command()
                    self.write('do.json', DO)
                    code, _, ran, err = self.tool()
                    self.assertEqual((code, ran), (0, CASES[len(finished):]), err)
                    self.assertEqual(self.read('report.json'), whole)
                    self.assertEqual(self.tool()[2], [], 'a third run has nothing left to do')
                    self.assertEqual(self.read('report.json'), whole)

    def test_a_resume_never_works_beside_a_killed_runs_hanging_command_also_with_the_state_in_a_new_folder(self):
        self.tool()
        whole, source = self.read('report.json'), self.read('source.txt')
        for state in ('state', 'brought'):
            for end in ('', ', put it back when ended'):
                with self.subTest(state=state, end=end):
                    for name in ('state', 'brought'):
                        shutil.rmtree(self.p(name), ignore_errors=True)
                    self.state = 'state'
                    self.write('do.json', {**DO, 'p2/a': f'plant a bug, SIGKILL{end}'})
                    self.assertEqual(self.tool()[0], -signal.SIGKILL)
                    self.write('do.json', DO)
                    self.assertEqual(self.read('source.txt'), 'a planted bug')
                    if state != 'state':
                        shutil.copytree(self.p('state'), self.p(state))
                        self.state = state
                    if not LINUX:
                        self.assertEqual(self.tool()[:3], (75, None, []))
                        os.kill(int(self.read('left.pid')), signal.SIGTERM)
                        self.wait_for_the_killed_runs_command()
                    if not end:
                        code, report, ran, err = self.tool()
                        self.assertEqual((code, report, ran), (2, None, []), err)
                        self.assertIn('source.txt', err)
                        self.write('source.txt', source)
                    code, _, ran, err = self.tool()
                    self.assertEqual((code, ran), (0, CASES[2:]), err)
                    self.assertEqual(self.read('report.json'), whole)

    def test_an_edit_that_a_stopped_command_left_is_never_reported_complete(self):
        self.tool()
        whole, source = self.read('report.json'), self.read('source.txt')
        self.config['part_minutes'] = 0.02
        for how, stopped in (('plant a bug, SIGTERM', 128 + signal.SIGTERM), ('plant a bug', 1)):
            with self.subTest(how):
                shutil.rmtree(self.p('state'))
                self.write('do.json', {**DO, 'p3/b': how})
                code, report, _, _ = self.tool()
                self.assertEqual((code, report['complete']), (stopped, False))
                self.assertIn('source changed while it ran', report['unknown'][0]['why'])
                self.write('do.json', DO)
                for mode in ('run', 'status', 'run'):
                    self.assertEqual(self.tool(mode)[:3], (2, None, []))
                self.write('source.txt', source)
                self.assertEqual(self.tool()[::2][0], 0)
                self.assertEqual(self.read('report.json'), whole)

    def test_a_checkout_that_is_at_a_commit_again_is_run_whatever_a_stopped_command_left(self):
        def git(*args):
            subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], cwd=self.d,
                           check=True, capture_output=True)
        git('init')
        git('add', *(f'{v}.txt' for v in VERSIONS))
        git('commit', '-m', 'one')
        self.write('do.json', {**DO, 'p2/a': 'plant a bug, SIGTERM'})
        self.tool()
        self.write('do.json', DO)
        self.assertEqual(self.tool()[:3], (2, None, []))
        self.write('source.txt', 'source 2')
        self.assertEqual(self.tool()[:3], (2, None, []), 'neither as it was nor as in the commit')
        git('commit', '-am', 'two')
        self.assertEqual(self.tool()[::2], (0, CASES))

    def test_a_killed_runs_command_that_edits_after_the_next_checkout_is_refused(self):
        """A kept workspace: after a SIGKILL, actions/checkout cleans, resets or moves the files while the killed run's
        command is still alive, and that command edits them again before the resume ends it."""
        def git(*args):
            subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], cwd=self.d,
                           check=True, capture_output=True)
        self.state = os.path.join(self.top, 'kept-state')   # where git clean does not reach
        self.write('batch.json', self.config)
        git('init')
        git('add', '.')
        git('commit', '-m', 'one')
        for how, new_commit in (('plant a bug, SIGKILL', False),
                                ('plant a bug, SIGKILL, put it back when ended', True)):
            with self.subTest(how):
                shutil.rmtree(self.state, ignore_errors=True)
                self.write('do.json', {**DO, 'p2/a': how})
                self.assertEqual(self.tool()[0], -signal.SIGKILL)
                git('clean', '-ffdx')
                git('reset', '--hard')
                if new_commit:   # the checkout moves to a commit with another source; the command's SIGTERM puts back
                    self.write('source.txt', 'source B\n')   # the old commit's text, which the mark has
                    git('commit', '-am', 'two')
                else:            # the command plants its next bug in the files the checkout reset
                    self.write('source.txt', 'a planted bug')
                if not LINUX:
                    os.kill(int(self.read('left.pid')), signal.SIGTERM)
                    self.wait_for_the_killed_runs_command()
                code, report, ran, err = self.tool()
                self.assertEqual((code, report, ran), (2, None, []), err)
                self.assertIn('source.txt', err)
                git('checkout', '--', 'source.txt')
                self.assertEqual(self.tool()[0], 0)

    def test_a_result_that_is_stored_larger_than_the_limit_of_a_result_is_kept(self):
        self.config['scratch_mb'] = 100
        self.write('do.json', {**DO, 'p2/a': 'a long story'})
        self.assertEqual(self.tool()[::2], (0, CASES))
        self.assertGreater(os.path.getsize(self.stored('p2')), 64 << 20)
        self.assertEqual(self.tool()[::2], (0, []))

    def test_only_the_cases_without_an_outcome_are_asked_again(self):
        self.write('do.json', {**DO, 'p1/a': 'timed out', 'p2/b': 'no outcome'})
        code, report, _, _ = self.tool()
        self.assertEqual(code, 1)
        self.assertEqual(self.group(report, 'unknown'), ['p1/a', 'p2/b'])
        self.write('do.json', DO)
        code, report, ran, _ = self.tool()
        self.assertEqual((code, ran), (0, ['p1/a', 'p2/b']))
        self.assertEqual(report['totals'], {'settled': 4, 'surviving': 2, 'stale': 0, 'unknown': 0})

    def test_a_stored_file_that_is_cut_empty_or_of_another_format_costs_only_its_own_part(self):
        self.tool()
        whole, good = self.read('report.json'), self.read(self.stored('p2'))
        for name, text in [('cut', good[:len(good) // 2]), ('empty', ''), ('a list', '[]'),
                           ('older format', good.replace('batch/1', 'batch/0')),
                           ('another part', good.replace('"p2"', '"p3"')), ('odd cases', good.replace('"killed"', '7'))]:
            with self.subTest(name):
                self.write(self.stored('p2'), text)
                code, report, ran, _ = self.tool('status')
                self.assertEqual((code, ran, self.group(report, 'unknown')), (1, [], ['p2/a', 'p2/b']))
                self.assertEqual(self.tool()[2], ['p2/a', 'p2/b'])
                self.assertEqual(self.read('report.json'), whole)

    def test_a_spent_time_budget_starts_no_new_part(self):
        code, report, ran, _ = self.tool('run', '--stop-after=0.000001')
        self.assertEqual((code, ran, report['totals']['unknown']), (1, [], 6))

    def test_a_second_run_on_the_same_state_or_checkout_starts_nothing(self):
        os.mkdir(self.p('state'))
        self.write(os.path.join('state', '.lock'), '')
        for held in (self.p('state', '.lock'), self.d):
            with self.subTest(held):
                with subprocess.Popen([sys.executable, '-c', HOLD, held], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      start_new_session=True) as other:
                    other.stdout.readline()
                    self.assertEqual(self.tool()[:3], (75, None, []))
                    self.assertIsNone(other.poll(), 'a run that is alive is left alone')
        self.assertEqual(self.tool()[0], 0)

    def test_a_process_that_outlives_a_finished_run_holds_nothing_and_is_left_alone(self):
        self.write('do.json', {**DO, 'p3/b': 'leave a process'})
        self.assertEqual(self.tool()[0], 0)
        pid = int(self.read('left.pid'))
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        for held in (self.p('state', '.lock'), self.d):
            fd = os.open(held, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
        self.write('source.txt', 'source 2')
        self.write('do.json', DO)
        self.assertEqual(self.tool()[::2], (0, CASES))
        os.kill(pid, 0)


class Keys(Batch):
    def test_each_version_makes_old_results_stale_by_name_and_they_are_not_counted(self):
        self.tool()
        for v in VERSIONS + ('run',):
            with self.subTest(v):
                if v == 'run':
                    self.config['run'].append('--other')
                else:
                    self.write(f'{v}.txt', f'{v} 2\n')
                code, report, ran, _ = self.tool('status')
                self.assertEqual((code, ran), (1, []))
                self.assertEqual(report['totals'], {'settled': 0, 'surviving': 0, 'stale': 6, 'unknown': 0})
                self.assertEqual({tuple(r['changed']) for r in report['stale']}, {(v,)})
                self.assertEqual(self.tool()[2], CASES)

    def test_a_parts_own_version_leaves_the_other_parts_current(self):
        self.write('p2.txt', 'one')
        self.config['parts'][1]['key'] = {'inputs': {'files': ['p2.txt']}}
        self.tool()
        self.write('p2.txt', 'two')
        self.write('do.json', {**DO, 'p2/a': 'exit 3'})
        _, report, ran, _ = self.tool()   # its run fails: still stale, the others still counted
        self.assertEqual(ran, ['p2/a', 'p2/b'])
        self.assertEqual(report['totals'], {'settled': 2, 'surviving': 2, 'stale': 2, 'unknown': 0})
        self.write('p2.txt', 'one')
        self.assertEqual(self.tool()[::2][1], [], 'a change that was taken back makes the results current again')

    def test_cases_added_to_a_part_run_alone_and_removed_ones_are_not_counted(self):
        self.tool()
        self.config['parts'][0]['cases'] = ['b', 'new']
        code, report, ran, _ = self.tool()
        self.assertEqual((code, ran, report['cases']), (0, ['p1/new'], 6))

    def test_a_part_that_changes_its_own_versions_is_not_stored_and_stops_the_parts_after_it(self):
        for v in ('source', 'runtime'):   # one is read from a file, the other from a command
            with self.subTest(v):
                shutil.rmtree(self.p('state'), ignore_errors=True)
                self.write('do.json', {**DO, 'p2/a': f'edit the {v}'})
                code, report, ran, _ = self.tool()
                self.assertEqual((code, ran), (1, CASES[:4]))
                self.assertEqual([r['why'] for r in report['unknown']],
                                 [f'{v} changed while it ran'] * 2 + [f'not run: {v} changed since this run began'] * 2)
                self.assertFalse(os.path.exists(self.stored('p2')))
                self.assertEqual(self.tool()[:3], (2, None, []), 'the next run needs it put back')
                self.write(f'{v}.txt', f'{v} 1\n')


class Refused(Batch):
    def test_a_part_without_a_usable_result_is_unknown_with_the_reason_and_the_others_go_on(self):
        self.config['part_minutes'] = 0.01
        for how, why in [('exit 3', 'the command ended with 3'), ('not asked', 'not asked for'),
                         ('not json', 'unusable'), ('hang', 'longer than'), ('fill the scratch', 'more than 2 MB')]:
            with self.subTest(how):
                shutil.rmtree(self.p('state'), ignore_errors=True)
                self.config['parts'] = [{'id': 'p1', 'cases': ['a', 'b']}, {'id': 'p2', 'cases': ['a', 'b']}]
                self.write('do.json', {'p1/a': how})
                _, report, ran, _ = self.tool()
                self.assertIn(why, report['unknown'][0]['why'])
                self.assertEqual(self.group(report, 'unknown')[:2], ['p1/a', 'p1/b'])
                self.assertIn('p2/a', ran)
                self.assertEqual(self.scratch(), [])

    def test_a_bad_config_or_state_runs_nothing(self):
        good = json.dumps(self.config)
        for change, word in [({'version': 2}, 'version must be 1'), ({'extra': 1}, 'unknown keys'),
                             ({'run': []}, 'run must be'), ({'outcomes': {'killed': 'good'}}, 'outcomes'),
                             ({'scratch_mb': 0}, 'scratch_mb'), ({'parts': []}, 'at least one part'),
                             ({'parts': [{'id': 'x', 'cases': []}]}, 'at least one'),
                             ({'parts': [{'id': 'x', 'cases': ['a', 'a']}]}, 'different ids'),
                             ({'parts': [{'id': 'x', 'cases': ['a']}] * 2}, 'two parts'),
                             ({'key': {'source': {'value': '1'}}}, 'must name exactly'),
                             ({'key': {v: {'value': '1'} for v in VERSIONS} | {'tool': {'files': ['gone/**']}}},
                              'no file matches'),
                             ({'key': {v: {'value': '1'} for v in VERSIONS} | {'tool': {'files': ['../x']}}}, 'leaves'),
                             ({'key': {v: {'value': '1'} for v in VERSIONS} | {'tool': {'command': ['false']}}},
                              'exit 1')]:
            with self.subTest(word):
                self.config = json.loads(good) | change
                code, report, ran, err = self.tool()
                self.assertEqual((code, report, ran), (2, None, []))
                self.assertIn(word, err)
        self.config = json.loads(good)
        self.assertEqual(self.tool('run', '--stop-after=soon')[:3], (2, None, []))
        shutil.rmtree(self.p('state'))
        self.write('state', 'a file where the folder should be')
        self.assertEqual(self.tool()[:3], (2, None, []))


class Scratch(Batch):
    def test_a_killed_runs_scratch_is_removed_by_the_next_run_and_a_live_runs_is_kept(self):
        self.write('do.json', {'p1/a': 'lock a folder', 'p1/b': 'SIGKILL'})
        self.tool()
        self.wait_for_the_killed_runs_command()
        (dead,) = self.scratch()
        self.write('do.json', DO)
        base = os.path.join(self.top, f'resumable-batch-{os.getuid()}')
        os.makedirs(os.path.join(base, 'run-live'))
        os.makedirs(os.path.join(base, 'run-cut-short'))   # killed before it had a lock
        with open(os.path.join(base, 'run-live', 'lock'), 'w') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.tool()[0], 0)
            self.assertEqual(self.scratch(), ['run-live'], dead)


class Example(unittest.TestCase):
    """The examples run through the action's own steps, in a copy that is a git checkout."""

    def step(self, name):
        with open(os.path.join(HERE, 'action.yml'), encoding='utf-8') as f:
            action = yaml.safe_load(f)
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        # A checkout, as actions/checkout leaves it: the action's first step refuses to run git without one.
        work = shutil.copytree(os.path.join(HERE, 'examples', name), os.path.join(top, 'work'))
        subprocess.run(['git', 'init', '-q', work], check=True, stdin=subprocess.DEVNULL)
        values = {'config': 'batch.json', 'state': 'state', 'report': 'report.json'}
        for step in action['runs']['steps']:
            self.assertNotIn('${{', step['run'])
            env = {k: values.get(v.removeprefix('${{ inputs.').removesuffix(' }}'),
                                 action['inputs'][v.removeprefix('${{ inputs.').removesuffix(' }}')].get('default', ''))
                   for k, v in step.get('env', {}).items()}
            r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step['run']], cwd=work,
                               text=True, capture_output=True,
                               env={**os.environ, **env, 'GITHUB_ACTION_PATH': HERE, 'RUNNER_TEMP': top,
                                    'GITHUB_WORKSPACE': work,  # a step runs in the workspace; the check needs it there
                                    'GITHUB_OUTPUT': f'{top}/out', 'GITHUB_STEP_SUMMARY': f'{top}/sum'})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(f'{top}/out', encoding='utf-8') as f:
            out = dict(x.split('=', 1) for x in f.read().splitlines())
        self.assertEqual(set(out), set(action['outputs']))
        with open(f'{top}/sum', encoding='utf-8') as f:
            return out, f.read()

    def test_each_example_is_complete_and_names_what_survived(self):
        for name, settled, survived in [('mutation', '4', ['`price` `ten-left-out`']),
                                        ('review', '3', ['`a` `a3`: `too hard: notwithstanding`', '`b` `b2`: `13 words`'])]:
            with self.subTest(name):
                out, text = self.step(name)
                self.assertEqual(out, {'complete': 'true', 'settled': settled, 'surviving': str(len(survived)),
                                       'stale': '0', 'unknown': '0'})
                for s in survived:
                    self.assertIn(s, text)


if __name__ == '__main__':
    unittest.main()
