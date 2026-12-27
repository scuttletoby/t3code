"""trace_check.py: every tracked file a test touches under strace must pick that test when it alone changes.
Run: python3 -B fork-ci/actions/test-select/trace-check.test.py (the end-to-end tests skip without strace).
"""
import contextlib, importlib.util, io, json, os, re, shlex, shutil, signal, subprocess, sys, tempfile, textwrap, time
import unittest
from unittest import mock

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_spec = importlib.util.spec_from_file_location('trace_check_api', os.path.join(HERE, 'trace_check.py'))
TC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(TC)
ACTION = os.path.join(HERE, 'trace', 'action.yml')
ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
       'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def log(text):
    return io.StringIO(textwrap.dedent(text).lstrip('\n'))


class Touched(unittest.TestCase):
    """The strace log parser: only calls that succeeded, each path resolved the way the kernel did."""

    def test_open_relative_to_the_start_folder(self):
        got = TC.touched(log('''
            100 openat(AT_FDCWD, "a/b.txt", O_RDONLY|O_CLOEXEC) = 3</r/a/b.txt>
        '''), '/r')
        self.assertEqual(got, {'/r/a/b.txt': 'reads'})

    def test_failed_calls_count_not(self):
        got = TC.touched(log('''
            100 openat(AT_FDCWD, "gone.txt", O_RDONLY) = -1 ENOENT (No such file or directory)
            100 newfstatat(AT_FDCWD, "also.txt", 0x7ffd, 0) = -1 ENOENT (No such file or directory)
        '''), '/r')
        self.assertEqual(got, {})

    def test_chdir_moves_the_base_of_later_paths(self):
        got = TC.touched(log('''
            100 chdir("data") = 0
            100 openat(AT_FDCWD, "x.txt", O_RDONLY) = 3
        '''), '/r')
        self.assertEqual(got, {'/r/data/x.txt': 'reads'})

    def test_fchdir_by_its_folder(self):
        got = TC.touched(log('''
            100 fchdir(4</r/deep/er>) = 0
            100 openat(AT_FDCWD, "x.txt", O_RDONLY) = 3
        '''), '/r')
        self.assertEqual(got, {'/r/deep/er/x.txt': 'reads'})

    def test_a_child_starts_in_its_parents_folder(self):   # and a later chdir of the parent does not move it
        got = TC.touched(log('''
            100 chdir("sub") = 0
            100 clone(child_stack=NULL, flags=CLONE_CHILD_SETTID|SIGCHLD) = 101
            100 chdir("/elsewhere") = 0
            101 execve("./tool.sh", ["./tool.sh"], 0x7ffd /* 3 vars */) = 0
        '''), '/r')
        self.assertEqual(got['/r/sub/tool.sh'], 'runs')

    def test_unfinished_and_resumed_lines_join(self):
        got = TC.touched(log('''
            100 openat(AT_FDCWD, "slow.txt", O_RDONLY <unfinished ...>
            101 openat(AT_FDCWD, "other.txt", O_RDONLY) = 3
            100 <... openat resumed>) = 4
        '''), '/r')
        self.assertEqual(sorted(got), ['/r/other.txt', '/r/slow.txt'])

    def test_a_folder_descriptor_is_the_base(self):
        got = TC.touched(log('''
            100 openat(5</r/pkg>, "mod.py", O_RDONLY) = 3
        '''), '/r')
        self.assertEqual(got, {'/r/pkg/mod.py': 'reads'})

    def test_escaped_names(self):
        got = TC.touched(log(r'''
            100 openat(AT_FDCWD, "caf\303\251 \"q\".txt", O_RDONLY) = 3
        '''), '/r')
        self.assertEqual(got, {'/r/café "q".txt': 'reads'})

    def test_the_opened_file_as_resolved(self):   # -y: through a link, the target is touched too
        got = TC.touched(log('''
            100 openat(AT_FDCWD, "link.txt", O_RDONLY) = 3</r/real.txt>
        '''), '/r')
        self.assertEqual(got, {'/r/link.txt': 'reads', '/r/real.txt': 'reads'})

    def test_stat_checks_and_a_read_wins(self):
        got = TC.touched(log('''
            100 newfstatat(AT_FDCWD, "a.txt", {st_mode=S_IFREG|0644, st_size=1, ...}, 0) = 0
            100 access("b.txt", R_OK) = 0
            100 openat(AT_FDCWD, "a.txt", O_RDONLY) = 3
            100 newfstatat(AT_FDCWD, "a.txt", {st_mode=S_IFREG|0644, st_size=1, ...}, 0) = 0
        '''), '/r')
        self.assertEqual(got, {'/r/a.txt': 'reads', '/r/b.txt': 'checks'})


class Repo(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix='trace-check-'))
        self.addCleanup(shutil.rmtree, self.d, True)

    def write(self, files):
        for path, text in files.items():
            full = os.path.join(self.d, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, 'w') as f:
                f.write(text)

    def commit(self):
        for a in (['init', '-q', '-b', 'main'], ['add', '-A'], ['commit', '-qm', 'x']):
            subprocess.run(['git', *a], cwd=self.d, check=True, capture_output=True, env={**os.environ, **ENV})

    def check(self, config, **kw):
        self.write({'.github/test-select.json': json.dumps(config)})
        self.commit()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = TC.main(['--root', self.d, '--jobs', '1', *kw.get('args', [])])
        return rc, out.getvalue()


HIDDEN = '''\
import json, os, subprocess, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
name = json.load(open(os.path.join(ROOT, 'data', 'index.json')))['file']   # a name from data
os.chdir(os.path.join(ROOT, 'data'))
subprocess.run(['cat', name], check=True, stdout=subprocess.DEVNULL)    # read by a child, from another folder
'''


class Picks(Repo):
    """picks(): the same decision test-select makes for a pull request that changes one file."""

    def setUp(self):
        super().setUp()
        self.write({'tests/test_a.py': 'import os\nopen(os.path.join(os.path.dirname(__file__), "in.txt"))\n',
                    'tests/in.txt': '', 'tests/test_b.py': 'import subprocess\nsubprocess.run(["git", "ls-files"])\n',
                    'other.txt': '', 'tests/_help.py': '', 'tools/alone.py': '',
                    'tests/test_c.py': 'import sys\nsys.path.insert(0, sys.argv[0])\nimport alone\n'})
        self.commit()
        files = set(subprocess.run(['git', 'ls-files'], cwd=self.d, capture_output=True, text=True).stdout.split())
        self.graph = TC.ts.Graph(TC.ts.Repo(self.d, files), [])

    def picks(self, test, rel, always_run=(), rules=()):
        return TC.picks('c.json', list(rules), dict.fromkeys(always_run, 'why'), self.graph, test, rel)

    def test_an_input(self):
        self.assertEqual(self.picks('tests/test_a.py', 'tests/in.txt'), 'takes it in')
        self.assertIsNone(self.picks('tests/test_a.py', 'other.txt'))

    def test_always_all(self):
        self.assertEqual(self.picks('tests/test_a.py', 'tests/_help.py', rules=[('tests/_*.py', 'helper')]),
                         'every test (helper)')

    def test_always_run(self):
        self.assertEqual(self.picks('tests/test_a.py', 'other.txt', always_run=['tests/test_a.py']), 'always_run')

    def test_a_test_test_select_always_picks(self):
        self.assertEqual(self.picks('tests/test_b.py', 'other.txt'), 'always')

    def test_a_test_whose_inputs_run_every_test(self):   # reported, never a crash of the whole check
        self.assertRegex(self.picks('tests/test_c.py', 'other.txt'), r'^every test \(.*import alone')


@unittest.skipUnless(shutil.which('strace'), 'strace is not installed here (the trace tests need it)')
class EndToEnd(Repo):
    """A real strace run of real tests."""

    def setUp(self):
        super().setUp()
        self.write({'tests/test_hidden.py': HIDDEN, 'data/index.json': '{"file": "hidden.txt"}',
                    'data/hidden.txt': 'x\n',
                    'tests/test_seen.py': 'import os\nopen(os.path.join(os.path.dirname(__file__), "seen.txt"))\n',
                    'tests/seen.txt': ''})

    def test_a_file_read_by_a_name_from_data_is_a_miss(self):
        rc, out = self.check({'tests': ['tests/test_*.py']})
        self.assertEqual(rc, 1, out)
        self.assertIn('miss: tests/test_hidden.py reads data/hidden.txt;', out)
        self.assertNotIn('test_seen.py reads', out)   # its input is named in its code: picked, no miss
        self.assertNotIn('data/index.json', out.split('miss:', 1)[1])   # named in its code: picked
        self.assertIn('trace-check: 2 tests, 1 misses, 0 not traced', out)
        rc, out = self.check({'tests': ['tests/test_*.py'], 'inputs': [   # a declaration that misses it
            {'test': 'tests/test_hidden.py', 'reads': ['data/*.md'], 'why': 'wrong'}]})
        self.assertEqual(rc, 1, out)
        self.assertIn('miss: tests/test_hidden.py reads data/hidden.txt;', out)

    def test_always_run_covers_it(self):
        rc, out = self.check({'tests': ['tests/test_*.py'],
                              'always_run': [{'glob': 'tests/test_hidden.py', 'why': 'reads names from data'}]})
        self.assertEqual(rc, 0, out)
        self.assertIn('trace-check: 2 tests, 0 misses, 0 not traced', out)

    def test_an_included_fragment_runs_every_test(self):   # as in decide(): a read of a fragment is never a miss
        self.write({'data/index.json': '{"file": "../kits/a/test-select.json"}',
                    'kits/a/test-select.json': json.dumps({'tests': ['tests/test_hidden.py']})})
        rc, out = self.check({'tests': [], 'include': ['kits/*/test-select.json']})
        self.assertEqual(rc, 0, out)
        self.assertIn('trace-check: 1 tests, 0 misses, 0 not traced', out)

    def test_only(self):
        rc, out = self.check({'tests': ['tests/test_*.py']}, args=['--only', 'tests/test_seen.py'])
        self.assertEqual(rc, 0, out)
        self.assertIn('trace-check: 1 tests, 0 misses', out)

    def test_a_failing_test_is_not_checked(self):   # what it never reached, it never touched: never clean
        for code in ('import os\nopen(os.path.join(os.path.dirname(__file__), "seen.txt"))\nraise SystemExit(3)\n',
                     'import missing_module_xyz\nopen("data/hidden.txt")\n'):
            with self.subTest(code):
                self.write({'tests/test_seen.py': code})
                rc, out = self.check({'tests': ['tests/test_seen.py']})
                self.assertEqual(rc, 1, out)
                self.assertIn('tests/test_seen.py: not checked: the test failed under the trace (exit ', out)
                self.assertIn('trace-check: 1 tests, 0 misses, 1 not traced or not checked', out)

    def test_a_skipped_test_is_not_checked(self):   # unittest's skips: a runner without what the test needs
        self.write({'tests/test_seen.py': 'import unittest\nclass T(unittest.TestCase):\n'
                    '    @unittest.skip("no gh here")\n    def test_x(self):\n        open("data/hidden.txt")\n'
                    'unittest.main()\n'})
        rc, out = self.check({'tests': ['tests/test_seen.py']})
        self.assertEqual(rc, 1, out)
        self.assertIn('tests/test_seen.py: not checked: 1 skipped under the trace', out)

    def test_only_that_matches_no_test_fails(self):   # a check of nothing never passes
        rc, out = self.check({'tests': ['tests/test_*.py']}, args=['--only', 'nope/*.py'])
        self.assertEqual(rc, 1, out)
        self.assertIn('trace-check: no test to trace', out)

    def test_declared_inputs_cover_it(self):   # the config's inputs: what the test reads that the code does not show
        rc, out = self.check({'tests': ['tests/test_*.py'], 'inputs': [
            {'test': 'tests/test_hidden.py', 'reads': ['data/*.txt'], 'why': 'reads names from data'}]})
        self.assertEqual(rc, 0, out)
        self.assertIn('trace-check: 2 tests, 0 misses, 0 not traced', out)

    def test_a_test_that_cannot_be_traced_fails_the_check(self):
        rc, out = self.check({'tests': ['tests/test_seen.py']}, args=['--run', 'true {test}'])
        self.assertEqual(rc, 1, out)
        self.assertIn('tests/test_seen.py: the trace never shows the test file read', out)
        self.assertIn('1 not traced', out)


FAKE_STRACE = '#!/bin/sh\nwhile [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n'


class CutOff(Repo):
    """A cancelled or timed-out job: the traced tests stop at once and the report keeps what finished. A stand-in
    strace (it only runs the command) so this runs on any machine; nothing here reads a trace."""

    def setUp(self):
        super().setUp()
        self.token = f'cut-off-{os.getpid()}-{id(self)}'
        self.write({'tests/test_fast.py': '', 'tests/test_slow.py': '',
                    '.github/test-select.json': json.dumps({'tests': ['tests/test_*.py']}),
                    '.bin/strace': FAKE_STRACE})
        os.chmod(os.path.join(self.d, '.bin/strace'), 0o755)
        self.commit()
        self.report = os.path.join(self.d, 'report.txt')
        self.env = {**os.environ, 'PATH': os.path.join(self.d, '.bin') + os.pathsep + os.environ['PATH']}
        self.env.pop('GITHUB_OUTPUT', None)

    def start(self, run):
        return subprocess.Popen([sys.executable, '-I', os.path.join(HERE, 'trace_check.py'), '--root', self.d,
                                 '--jobs', '1', '--run', run, '--report', self.report], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def alive(self):
        out = []
        for pid in filter(str.isdigit, os.listdir('/proc')):
            try:
                with open(f'/proc/{pid}/cmdline', 'rb') as f:
                    line = f.read()
                if self.token.encode() in line and b'time.sleep' in line and b'case ' not in line:   # the slow test
                    out.append(pid)
            except OSError:
                pass
        return out

    def test_the_report_holds_every_line(self):
        p = self.start('true {test}')
        out = p.communicate(timeout=60)[0].decode()
        self.assertEqual(p.returncode, 1, out)   # the stand-in leaves no trace: not checked
        with open(self.report) as f:
            self.assertEqual(f.read(), out)
        self.assertIn('trace-check: 2 tests, 0 misses, 2 not traced', out)

    def test_sigterm_stops_every_traced_test_and_keeps_what_finished(self):
        # Does a cancel return within seconds, leave no test running, and keep the finished test's line?
        sleep = f'{shlex.quote(sys.executable)} -c "import time; time.sleep(300)" {self.token}'
        slow = f'case {{test}} in *slow*) exec {sleep};; esac'
        p = self.start(slow)
        self.addCleanup(lambda: [os.kill(int(pid), 9) for pid in self.alive()])
        for _ in range(200):   # the fast test is reported, the slow one is running
            if self.alive() and os.path.exists(self.report):
                with open(self.report) as f:
                    if 'tests/test_fast.py' in f.read():
                        break
            time.sleep(0.05)
        self.assertTrue(self.alive(), 'the slow test never started')
        started = time.monotonic()
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=60)[0].decode()
        self.assertLess(time.monotonic() - started, 10, out)
        self.assertEqual(p.returncode, 1, out)
        self.assertEqual(self.alive(), [], out)
        with open(self.report) as f:
            report = f.read()
        self.assertIn('tests/test_fast.py: no trace', report)
        self.assertIn('trace-check: cut off by SIGTERM after 1 of 2 tests', report)


class CutWhile(Repo):
    """Where a stop lands, in-process and exactly: while a test is judged, and a second one during the cleanup."""

    def setUp(self):
        super().setUp()
        self.write({'tests/test_a.py': '', 'data/x.txt': '', 'data/y.txt': ''})

    def run_check(self, config=None, **patches):
        traced = lambda root, test, run, keep: ({os.path.join(root, test): 'reads',   # noqa: E731
                                                  os.path.join(root, 'data/x.txt'): 'reads',
                                                  os.path.join(root, 'data/y.txt'): 'reads'}, None)
        with mock.patch.object(TC.shutil, 'which', return_value='/usr/bin/strace'), \
                mock.patch.object(TC, 'trace', traced), contextlib.ExitStack() as stack:
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(TC, name, value))
            return self.check(config or {'tests': ['tests/test_*.py']})

    def test_a_stop_while_a_test_is_judged_leaves_it_not_checked(self):
        # The stop lands after the first file is judged (a miss printed), before the second: the test is not done.
        real, calls = TC.picks, []

        def picks(*a):
            calls.append(a)
            if len(calls) == 2:
                TC.stop(signal.SIGTERM, None)
            return real(*a)
        rc, out = self.run_check(picks=picks)
        self.assertEqual(rc, 1, out)
        self.assertIn('tests/test_a.py: not checked: the run was stopped while it was judged', out)
        self.assertIn('trace-check: cut off by SIGTERM after 0 of 1 tests', out)
        self.assertNotIn('tracked files touched', out)

    def test_a_second_stop_during_the_cleanup_ends_cleanly(self):
        # GitHub's cancel: SIGINT, then SIGTERM while the pool shuts down. Exit 1 with the cut-off line, no traceback.
        real_picks, real_rmtree = TC.picks, TC.shutil.rmtree

        def picks(*a):
            TC.stop(signal.SIGINT, None)
            return real_picks(*a)

        def rmtree(*a, **kw):
            TC.stop(signal.SIGTERM, None)
            return real_rmtree(*a, **kw)
        with mock.patch.object(TC.shutil, 'rmtree', rmtree):
            rc, out = self.run_check(picks=picks)
        self.assertEqual(rc, 1, out)
        self.assertIn('trace-check: cut off by SIGINT after 0 of 1 tests', out)

    def test_a_stop_in_the_cleanup_after_a_whole_run_still_fails_it(self):
        # The traces all ended, then the cancel came: the run is reported as cut off, never as clean.
        real_rmtree = TC.shutil.rmtree

        def rmtree(*a, **kw):
            TC.stop(signal.SIGTERM, None)
            return real_rmtree(*a, **kw)
        config = {'tests': ['tests/test_*.py'], 'inputs': [{'test': 'tests/test_a.py', 'reads': ['data/**'],
                                                             'why': 'x'}]}
        with mock.patch.object(TC.shutil, 'rmtree', rmtree):
            rc, out = self.run_check(config)
        self.assertEqual(rc, 1, out)
        self.assertIn('tests/test_a.py: 3 tracked files touched', out)
        self.assertIn('trace-check: cut off by SIGTERM after 1 of 1 tests; 0 misses', out)


class NoStrace(Repo):
    def test_fails_without_strace(self):
        self.write({'tests/test_a.py': ''})
        with mock.patch.object(TC.shutil, 'which', return_value=None):
            rc, out = self.check({'tests': ['tests/test_a.py']})
        self.assertEqual(rc, 1)
        self.assertIn('strace is not on PATH; nothing was checked', out)


WRAP = '''\
import os, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__))
open(os.path.join(here, 'sizes.json')).close()   # the wrapper's own input: no test's
with open(os.path.join(os.environ['RUNNER_TEMP'], 'admissions'), 'a') as f:
    f.write(sys.argv[1] + '\\n')
sys.exit(subprocess.run(sys.argv[2:]).returncode if sys.argv[1] != 'gives up' else 0)
'''


class Action(Repo):
    text = open(ACTION).read()
    script = textwrap.dedent(text.partition('      run: |\n')[2])

    def setUp(self):
        super().setUp()
        self.write({'tests/test_a.py': '', 'tests/test_b.py': '', 'tools/wrap.py': WRAP, 'tools/sizes.json': '{}',
                    '.github/test-select.json': json.dumps({'tests': ['tests/test_*.py']})})
        self.commit()

    def test_runs_only_the_releases_script(self):
        self.assertEqual(len(re.findall(r'^\s*run: ', self.text, re.M)), 1)
        self.assertEqual(re.findall(r'^trace=\((.*)\)$', self.script, re.M),
                         ['python3 -I "$GITHUB_ACTION_PATH/../trace_check.py" --config "$CONFIG" --run "$RUN" '
                          '--jobs "$JOBS" --report "$report"'])
        self.assertNotIn('uses:', self.text)

    def test_inputs_reach_the_script_by_env_only(self):
        self.assertTrue(self.script)
        self.assertNotIn('${{', self.script)

    def act(self, wrapper):
        """(exit code, output, what the wrapper was asked) of the action's own script over the two tests."""
        tmp = tempfile.mkdtemp(prefix='trace-action-')
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(tmp, 'trace-check.txt'), 'w') as f:   # left by an earlier green run
            f.write('trace-check: 2 tests, 0 misses, 0 not traced or not checked (failed or skipped under the trace)\n')
        env = {**os.environ, 'GITHUB_ACTION_PATH': os.path.dirname(ACTION), 'RUNNER_TEMP': tmp, 'REPORT': '', 'JOBS': '2',
               'CONFIG': '.github/test-select.json', 'RUN': 'python3 -I -B {test}', 'WRAPPER': wrapper,
               'GITHUB_OUTPUT': os.path.join(tmp, 'output')}
        r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', self.script], cwd=self.d, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        asked = os.path.join(tmp, 'admissions')
        if not os.path.exists(asked):
            return r.returncode, r.stdout, []
        with open(asked) as f:
            return r.returncode, r.stdout, f.read().splitlines()

    @unittest.skipUnless(shutil.which('strace'), 'needs strace')
    def test_one_wrapper_holds_the_whole_trace_and_its_files_are_no_tests_inputs(self):
        for wrapper, asked in (('', []), ('python3 -I tools/wrap.py "one job"\n', ['one job'])):
            with self.subTest(wrapper=wrapper):
                rc, out, got = self.act(wrapper)
                self.assertEqual((rc, got), (0, asked), out)
                self.assertIn('tests/test_a.py: 1 tracked files touched', out)
                self.assertIn('trace-check: 2 tests, 0 misses, 0 not traced', out)

    def test_a_wrapper_that_never_runs_the_trace_fails(self):   # an old green report does not stand in for it
        rc, out, asked = self.act('python3 -I tools/wrap.py "gives up"')
        self.assertEqual((rc, asked), (1, ['gives up']), out)
        self.assertIn('the report shows no clean trace', out)


if __name__ == '__main__':
    unittest.main(verbosity=1)
