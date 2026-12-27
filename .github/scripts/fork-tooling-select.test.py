#!/usr/bin/env python3
"""Tests of fork-tooling-select.py (#1390 tier 1): which fork tooling tests a pull request runs, one test per rule
that runs every test, the gates of the tooling-only jobs, the map check (the trace check too), and the real map's
cross-folder reads (each with a mutation that drops the read and must lose the catch). Run: python3 <this>."""
import importlib.util, json, os, pathlib, re, shutil, subprocess, sys, tempfile, unittest, unittest.mock

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / '.github/scripts/fork-tooling-select.py'
CI_CHANGES = ROOT / '.github/actions/ci-changes/action.yml'
SELECT_DIR = ROOT / 'fork-ci/actions/test-select'
GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
BASE_ENV = {k: v for k, v in os.environ.items()
            if not k.startswith(('GITHUB_', 'GIT_', 'GH_', 'FORK_', 'RUNNER_')) and k not in (
                'EVENT_NAME', 'BASE_REF', 'DEFAULT_BRANCH', 'CHANGED_PATHS')}
GATES = ('tooling_tests', 'secret_tests')
SECRET = '.github/scripts/fork-secret-scan.test.sh'
GREP = '.github/scripts/fork-grep.test.sh'   # run by name in the lint job, which checks the whole tree out

TESTS = {
    'fork-kit/alpha/tests/a.test.py': ['fork-kit/alpha/**'],
    'fork-kit/beta/tests/b.test.py': ['fork-kit/beta/lib/**', '.github/scripts/fork-fleet-walls/**'],
    'fork-kit/beta/tests/root.test.py': ['fork-kit/beta/root.py'],
    'fork-ci/actions/gamma/g.test.py': ['fork-ci/actions/gamma/**'],
    '.github/scripts/fork-fleet-walls.test.py': ['.github/scripts/fork-fleet-walls/**'],
    '.github/scripts/fork-secret-scan.test.sh': ['.github/scripts/fork-secret-scan.sh'],
    GREP: ['.github/scripts/fork-grep.py'],
    '.github/scripts/fork-other.test.py': ['.github/scripts/fork-other.py'],
}
# The tests a file runs by name; every other test has its entry file (entry()).
LIST = """# fixture
fork-kit/beta/tests/root.test.py run by .github/workflows/fork-tests.yml unittest
.github/scripts/fork-secret-scan.test.sh run by .github/workflows/fork-tests.yml  # a comment
.github/scripts/fork-grep.test.sh run by .github/workflows/fork-tests.yml
.github/scripts/upstream.test.cjs run by .github/workflows/fork-tests.yml
"""
# The jobs of fork-tests.yml that run only tooling tests, each with its sparse checkout (lint: the whole tree).
WORKFLOW = """on:
  pull_request:
jobs:
  workflows:
    steps:
      - run: node .github/scripts/fork-ci-tests.cjs '!fork-kit/' '!fork-ci/'
      - name: Checkout
        uses: actions/checkout@v6
        with:
          sparse-checkout: |
            /.github/
            /fork-ci/
            !/.repos/
          sparse-checkout-cone-mode: false
  tooling_tests:
    steps:
      - run: node .github/scripts/fork-ci-tests.cjs fork-kit/ fork-ci/ .github/scripts/fork-fleet-walls
      - run: |
          node .github/scripts/fork-ci-tests.cjs --run fork-kit/beta/tests/root.test.py
      - uses: actions/checkout@v6
        with:
          sparse-checkout: |
            /fork-kit/
            /packages/shared/src/capacity/
  lint:
    steps:
      - uses: actions/checkout@v6
      # node .github/scripts/fork-ci-tests.cjs in a comment runs nothing
      - run: node .github/scripts/fork-ci-tests.cjs --run .github/scripts/fork-other.test.py
"""


def load_script(path=SCRIPT):
    spec = importlib.util.spec_from_file_location('fork_tooling_select', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, env={**BASE_ENV, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


def entry(test):
    return f'docs/fork/ci-tests/{test}.txt'


def config(tests=TESTS, **extra):
    return {'mode': 'declared', 'tests': sorted(tests),
            'always_all': [{'glob': '.github/fork-ci-tests.txt', 'why': 'the list'},
                           {'glob': 'fork-kit/common/**', 'why': 'shared kit code'}],
            'inputs': [{'test': t, 'reads': r, 'why': 'fixture'} for t, r in sorted(tests.items())],
            'no_test_reads': [{'glob': 'apps/**', 'why': 'the app'}], **extra}


class Fixture(unittest.TestCase):
    """A repository with the selector, a map, a list and the files the map's tests read."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='tooling_select_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        r = self.root = os.path.join(self.tmp, 'repo')
        for rel in ('fork-ci/actions/test-select/test_select.py', 'fork-ci/actions/docs-scope/docs_scope.py',
                    '.github/scripts/fork-tooling-select.py'):
            os.makedirs(os.path.dirname(os.path.join(r, rel)), exist_ok=True)
            shutil.copy(ROOT / rel, os.path.join(r, rel))
        files = list(TESTS) + ['fork-kit/alpha/lib/a.py', 'fork-kit/beta/lib/b.py', 'fork-kit/beta/root.py',
                               'fork-ci/actions/gamma/g.py',
                               '.github/scripts/fork-fleet-walls/linux', '.github/scripts/fork-secret-scan.sh',
                               '.github/scripts/fork-other.py', '.github/scripts/fork-grep.py', 'fork-kit/common/x.py', 'apps/web/main.ts',
                               '.github/fork-new.json', 'docs/other.md', 'docs/fork/ci-tests/README.md',
                               '.github/scripts/upstream.test.cjs']
        files += [entry(t) for t in TESTS if t not in LIST]
        for rel in files:
            self.write(rel, '# fixture\n')
        self.write('.github/fork-ci-tests.txt', LIST)
        self.write('.github/fork-test-select.json', json.dumps(config(), indent=1))
        self.write('.github/workflows/fork-tests.yml', WORKFLOW)
        git(r, 'init', '-q', '-b', 'main')
        git(r, 'add', '-A')
        git(r, 'commit', '-q', '-m', 'base')
        self.event = os.path.join(self.tmp, 'event.json')
        self.labels([])

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(text)

    def track(self):
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '-m', 'more')

    def labels(self, names, auto_merge=None):
        with open(self.event, 'w') as f:
            json.dump({'pull_request': {'labels': [{'name': n} for n in names], 'auto_merge': auto_merge}}, f)

    def run_select(self, changed, event='pull_request', base='main', default='main', switch='', changed_file=True,
                   extra=None):
        out = os.path.join(self.tmp, 'out')
        open(out, 'w').close()
        cp = os.path.join(self.tmp, 'changed')
        if os.path.exists(cp):
            os.remove(cp)
        if changed_file:   # bytes: the file as it is
            with open(cp, 'wb') as f:
                f.write(changed if isinstance(changed, bytes) else ''.join(c + '\0' for c in changed).encode())
        env = {**BASE_ENV, 'FORK_TOOLING_ROOT': self.root, 'EVENT_NAME': event, 'BASE_REF': base,
               'DEFAULT_BRANCH': default, 'FORK_CI_TOOLING_SELECT': switch, 'GITHUB_EVENT_PATH': self.event,
               'CHANGED_PATHS': cp, 'GITHUB_OUTPUT': out, **(extra or {})}
        p = subprocess.run([sys.executable, '-I', str(SCRIPT)], capture_output=True, text=True, env=env,
                           cwd=self.root)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(out) as f:
            got = dict(line.split('=', 1) for line in f.read().splitlines())
        self.assertEqual(set(got), {'tooling', *GATES}, got)
        return got, p.stdout

    def runs_all(self, why, secret=None, **kw):
        """Every test runs; the secret scan's only where `secret` says (None: not looked at here, SecretGate has it)."""
        got, text = self.run_select(**kw)
        self.assertEqual((got['tooling'], got['tooling_tests']), ('all', 'true'), text)
        if secret is not None:
            self.assertEqual(got['secret_tests'], secret, text)
        self.assertIn(why, text.splitlines()[0])

    def picks(self, changed, tests, **kw):
        got, text = self.run_select(changed, **kw)
        self.assertNotEqual(got['tooling'], 'all', text)
        self.assertEqual(sorted(json.loads(got['tooling'])), sorted(tests), text)
        return got


class EveryTestRuns(Fixture):
    """Each rule that runs every tooling test."""

    def test_a_push_or_release_run(self):
        for event in ('push', 'workflow_dispatch', 'workflow_call', ''):
            self.runs_all('run runs every tooling test', changed=['fork-kit/alpha/lib/a.py'], event=event)

    def test_a_push_s_post_merge_check_chooses_from_its_range(self):
        # #862 S5: a push to main with VERIFY_BASE (the last verified commit) chooses as a pull request does, from
        # the range in CHANGED_PATHS, with no pull request event to read; the kill switch still holds.
        os.remove(self.event)
        base = {'VERIFY_BASE': 'a' * 40}
        got = self.picks(['fork-kit/alpha/lib/a.py'], ['fork-kit/alpha/tests/a.test.py'], event='push', base='',
                         extra=base)
        self.assertEqual(got['secret_tests'], 'false')   # the scanner's own tests only for a scanner change, too
        self.runs_all('FORK_CI_TOOLING_SELECT is off', changed=['fork-kit/alpha/lib/a.py'], event='push',
                      switch='off', extra=base)

    def test_the_kill_switch(self):
        for off in ('off', 'OFF', ' off '):
            self.runs_all('FORK_CI_TOOLING_SELECT is off', changed=['fork-kit/alpha/lib/a.py'], switch=off)
        for on in ('', 'on', 'true'):
            self.picks(['fork-kit/alpha/lib/a.py'], ['fork-kit/alpha/tests/a.test.py'], switch=on)

    def test_a_stacked_pull_request(self):
        self.runs_all('not main', changed=['fork-kit/alpha/lib/a.py'], base='fork/parent')
        self.runs_all('not (none)', changed=['fork-kit/alpha/lib/a.py'], default='')

    def test_an_armed_auto_merge(self):
        # GitHub keeps it on after a push and merges the new head on this run's green.
        self.labels([], auto_merge={'merge_method': 'squash'})
        self.runs_all('auto-merge is on', changed=['fork-kit/alpha/lib/a.py'])

    def test_a_head_run_reads_its_pull_request_from_pr_event_path(self):
        # #2228: a head run's own event is a dispatch; fork-tests.yml's resolve step writes its pull request there.
        pr_event = os.path.join(self.tmp, 'head-run-event.json')
        with open(pr_event, 'w') as f:
            json.dump({'pull_request': {'auto_merge': {'merge_method': 'squash'}}}, f)
        self.runs_all('auto-merge is on', changed=['fork-kit/alpha/lib/a.py'], extra={'PR_EVENT_PATH': pr_event})

    def test_an_event_without_labels_it_can_read(self):
        with open(self.event, 'w') as f:
            f.write('{"pull_request": 5}')
        self.runs_all('cannot read the pull request\'s labels', changed=['fork-kit/alpha/lib/a.py'])
        os.remove(self.event)
        self.runs_all('cannot read the pull request\'s labels', changed=['fork-kit/alpha/lib/a.py'])

    def test_no_changed_paths(self):
        self.runs_all('no changed paths', changed=[], changed_file=False)
        self.runs_all('lists no path', changed=[])

    def test_changed_paths_in_another_format(self):
        # One path per line (what the action wrote once), a list cut short, no text: read as `git diff -z` each is one
        # long path that only a `**` read matches.
        a, b = b'fork-kit/alpha/lib/a.py', b'fork-kit/beta/lib/b.py'
        for raw in (a + b'\n' + b + b'\n', a + b'\0' + b, a):
            self.runs_all('not `git diff -z` output', secret='true', changed=raw)
        self.runs_all('not UTF-8', secret='true', changed=a + b'\xff\0')
        for raw in (a + b'\n' + b + b'\n\0', b'gone/x.py\0gone/y.py\0'):
            self.runs_all('is a file of the repository', secret='true', changed=raw)

    def test_a_new_test_the_map_does_not_name(self):
        for new in ('fork-kit/alpha/tests/new.test.py', 'fork-ci/actions/gamma/deep/n.test.cjs',
                    '.github/scripts/fork-new.test.sh'):
            self.runs_all('looks like a fork test the map does not name', changed=['fork-kit/alpha/lib/a.py', new])
        # Not a fork test's name: the map decides as usual (here: an unmapped path, so every test).
        self.runs_all('an unmapped path', changed=['fork-kit/alpha/lib/a.py', '.github/scripts/other.test.py'])

    def test_shared_code_or_the_list(self):
        self.runs_all('fork-kit/common/x.py changed (shared kit code)', changed=['fork-kit/common/x.py'])
        self.runs_all('the list', changed=['.github/fork-ci-tests.txt'])

    def test_the_map_and_a_test_changed_together(self):
        self.runs_all('.github/fork-test-select.json changed',
                      changed=['.github/fork-test-select.json', 'fork-kit/alpha/tests/a.test.py'])

    def test_an_unmapped_path(self):
        self.runs_all('an unmapped path', changed=['docs/other.md'])

    def test_a_map_with_a_gap_fails_closed(self):
        broken = config()
        broken['inputs'] = broken['inputs'][1:]
        self.write('.github/fork-test-select.json', json.dumps(broken))
        self.track()
        self.runs_all('the selector failed (1)', changed=['fork-kit/alpha/lib/a.py'])

    def test_a_broken_map_fails_closed(self):
        self.write('.github/fork-test-select.json', '{')
        self.track()
        self.runs_all('failed', changed=['fork-kit/alpha/lib/a.py'])

    def test_fragment_state_empty_duplicate_and_missing_fail_closed(self):
        # No fragments yet: main map with include still selects normally; a kit with its own fragment merges in;
        # a tool without a fragment fails closed; a duplicate entry across main and fragment fails closed.
        without_alpha = {k: v for k, v in TESTS.items() if not k.startswith('fork-kit/alpha/')}
        self.write('.github/fork-test-select.json',
                   json.dumps(config(without_alpha, include=['fork-kit/*/test-select.json'])))
        self.track()
        self.runs_all('looks like a fork test the map does not name', changed=['fork-kit/alpha/tests/a.test.py'])
        self.picks(['fork-kit/beta/lib/b.py'], ['fork-kit/beta/tests/b.test.py', 'fork-kit/alpha/tests/a.test.py'])
        self.write('fork-kit/alpha/test-select.json', json.dumps({
            'tests': ['fork-kit/alpha/tests/a.test.py'],
            'inputs': [{'test': 'fork-kit/alpha/**', 'reads': ['fork-kit/alpha/**'], 'why': 'alpha'}],
        }))
        self.track()
        self.picks(['fork-kit/alpha/lib/a.py'], ['fork-kit/alpha/tests/a.test.py'])
        self.runs_all('a test-select config fragment', changed=['fork-kit/alpha/test-select.json'])
        self.write('fork-kit/beta/test-select.json', json.dumps({'tests': ['fork-kit/beta/tests/b.test.py']}))
        self.track()
        self.runs_all('duplicate tests entry', changed=['fork-kit/alpha/lib/a.py'])

    def test_a_test_list_it_cannot_read(self):
        # Without the list it cannot tell which tests the map does not name (a missing, empty or unknown list).
        change = {'changed': ['fork-kit/alpha/lib/a.py']}
        for text in ('', '# nothing\n', LIST + 'fork-kit/alpha/tests/a.test.py\n'):
            self.write('.github/fork-ci-tests.txt', text)
            self.runs_all('cannot read the list of tooling tests', **change)
        os.remove(os.path.join(self.root, '.github/fork-ci-tests.txt'))
        self.runs_all('cannot read the list of tooling tests', **change)
        self.write('.github/fork-ci-tests.txt', LIST)
        self.write('docs/fork/ci-tests/odd.json', '')
        self.track()
        self.runs_all('cannot read the list of tooling tests', **change)
        git(self.root, 'rm', '-rq', 'docs/fork/ci-tests')
        self.runs_all('cannot read the list of tooling tests', **change)

    def test_a_renamed_read_the_map_still_names_by_its_old_path(self):
        # The new path is another test's read, so it is no unknown path: only the dead read tells. Every test runs, on
        # the pull request that renames it and on a later one that changes the new path alone.
        git(self.root, 'mv', 'fork-kit/beta/root.py', 'fork-kit/alpha/root.py')
        self.track()
        for changed in (['fork-kit/beta/root.py', 'fork-kit/alpha/root.py'], ['fork-kit/alpha/root.py']):
            self.runs_all('names no file of the repository', changed=changed)


class Selection(Fixture):
    """What a pull request picks, and the gates of the jobs that run only tooling tests."""

    def test_it_reads_the_file_the_ci_changes_action_writes(self):
        """The action's own script (upstream's) on a real merge commit: a change of its file's format, name or place
        fails here, not as a pull request that quietly runs almost no test."""
        import yaml
        script, = (s['run'] for s in yaml.safe_load(CI_CHANGES.read_text())['runs']['steps'] if 'run' in s)
        self.write('.github/scripts/ci-changes.cjs', '')   # its own decision is not looked at here
        self.write('fork-kit/alpha/lib/old.py', '# fixture\n' * 9)
        self.track()
        git(self.root, 'checkout', '-q', '-b', 'change')
        self.write('fork-ci/actions/gamma/g.py', '# changed\n')
        self.write('fork-kit/alpha/lib/nämé \n x.py', '# new\n')
        git(self.root, 'mv', 'fork-kit/alpha/lib/old.py', 'fork-kit/beta/lib/new.py')   # both its paths count
        self.track()
        git(self.root, 'checkout', '-q', 'main')
        git(self.root, 'merge', '-q', '--no-ff', '-m', 'merge', 'change')
        env = {**BASE_ENV, **GIT_ENV, 'EVENT_NAME': 'pull_request', 'BEFORE_SHA': '', 'RUNNER_TEMP': self.tmp,
               'GITHUB_OUTPUT': os.devnull}
        subprocess.run(['bash', '-c', script], cwd=self.root, env=env, check=True, capture_output=True)
        self.picks([], ['fork-kit/alpha/tests/a.test.py', 'fork-kit/beta/tests/b.test.py',
                        'fork-ci/actions/gamma/g.test.py'], extra={'CHANGED_PATHS': '', 'RUNNER_TEMP': self.tmp})

    def test_an_app_change_picks_none_and_skips_every_tooling_job(self):
        got = self.picks(['apps/web/main.ts'], [])
        self.assertEqual({g: got[g] for g in GATES}, {g: 'false' for g in GATES})

    def test_a_kit_an_action_a_walls_or_a_root_test_opens_the_tooling_job(self):
        for changed, tests in (
                ('fork-kit/alpha/lib/a.py', ['fork-kit/alpha/tests/a.test.py']),
                ('fork-ci/actions/gamma/g.py', ['fork-ci/actions/gamma/g.test.py']),
                ('fork-kit/beta/root.py', ['fork-kit/beta/tests/root.test.py']),
                # a cross-folder read picks the reader too
                ('.github/scripts/fork-fleet-walls/linux',
                 ['fork-kit/beta/tests/b.test.py', '.github/scripts/fork-fleet-walls.test.py'])):
            with self.subTest(changed=changed):
                got = self.picks([changed], tests)
                self.assertEqual({g: got[g] for g in GATES}, {'tooling_tests': 'true', 'secret_tests': 'false'})

    def test_a_workflows_part_test_opens_no_tooling_only_job(self):
        got = self.picks(['.github/scripts/fork-other.py'], ['.github/scripts/fork-other.test.py'])
        self.assertEqual({g: got[g] for g in GATES}, {g: 'false' for g in GATES})

    def test_a_test_the_map_does_not_name_always_runs(self):
        kit, root, gone = ('fork-kit/alpha/tests/new.test.py', 'fork-kit/beta/tests/new-root.test.py',
                           'fork-kit/alpha/tests/gone.test.py')
        for rel in (kit, entry(kit), entry(gone)):
            self.write(rel, '')
        self.track()
        got = self.picks(['apps/web/main.ts'], [kit])   # the mapped ones are still left out
        self.assertEqual([got[g] for g in GATES], ['true', 'false'])
        self.picks(['.github/scripts/fork-other.py'], ['.github/scripts/fork-other.test.py', kit])
        self.write(root, '')
        self.write('.github/fork-ci-tests.txt', LIST + f'{root} run by .github/workflows/fork-tests.yml unittest\n')
        self.track()
        # As the Changes job has it: its sparse checkout holds neither the tests nor their entry files.
        for folder in ('docs', 'fork-kit'):
            shutil.rmtree(os.path.join(self.root, folder))
        got = self.picks(['apps/web/main.ts'], [kit, root])
        self.assertEqual([got[g] for g in GATES], ['true', 'false'])

    def star(self, extra=None):
        """The map plus a test that reads the whole tree (`**`)."""
        tests = {**TESTS, '.github/scripts/fork-whole.test.py': ['**'], **(extra or {})}
        for t in tests:
            if not os.path.exists(os.path.join(self.root, t)):
                self.write(t, '# fixture\n')
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        for t in set(tests) - set(TESTS):
            self.write(entry(t), '')
        self.track()

    def test_a_checked_out_path_only_the_whole_tree_tests_read_is_unknown(self):
        self.star()
        self.runs_all('.github/fork-new.json is named by no read of the map but `**`',
                      changed=['.github/fork-new.json'])
        self.runs_all('fork-kit/new/x.py is named by no read', changed=['fork-kit/alpha/lib/a.py', 'fork-kit/new/x.py'])
        # Named by another read too: the selector decides (the `**` test and the reader).
        self.picks(['fork-kit/alpha/lib/a.py'],
                   ['fork-kit/alpha/tests/a.test.py', '.github/scripts/fork-whole.test.py'])

    def test_a_path_no_tooling_job_checks_out_runs_only_the_whole_tree_tests(self):
        self.star()
        got = self.picks(['docs/other.md'], ['.github/scripts/fork-whole.test.py'])
        self.assertEqual({g: got[g] for g in GATES}, {g: 'false' for g in GATES})
        self.write('.repos/x/y.ts', '')
        self.track()
        self.picks(['.repos/x/y.ts'], ['.github/scripts/fork-whole.test.py'])   # excluded by `!/.repos/`
        # The map's no_test_reads say no test reads it: named, so not unknown (only `**` would read it).
        self.picks(['apps/web/main.ts'], ['.github/scripts/fork-whole.test.py'])

    def test_a_tooling_job_that_checks_out_the_whole_tree(self):
        self.star()
        self.write('.github/workflows/fork-tests.yml', WORKFLOW.replace(
            '          sparse-checkout: |\n            /fork-kit/\n            /packages/shared/src/capacity/\n', ''))
        self.track()
        self.runs_all('docs/other.md is named by no read', changed=['docs/other.md'])

    def test_a_workflow_it_cannot_read_fails_closed(self):
        self.star()
        for text in ('jobs:\n  lint:\n', WORKFLOW.replace('            /fork-kit/\n', '            fork-kit/\n', 1)):
            self.write('.github/workflows/fork-tests.yml', text)
            self.track()
            self.runs_all('cannot read the sparse checkouts', changed=['fork-kit/alpha/lib/a.py'])
        os.remove(os.path.join(self.root, '.github/workflows/fork-tests.yml'))
        self.track()
        self.runs_all('cannot read the sparse checkouts', changed=['fork-kit/alpha/lib/a.py'])

    def test_a_path_only_a_test_of_the_whole_tooling_tree_reads_is_unknown(self):
        # It lists every file there, so it says nothing about who else reads one; an app change leaves it out.
        tree = '.github/scripts/fork-tree.test.py'
        self.star({tree: ['.github/**', 'fork-ci/**', 'fork-kit/**']})
        self.runs_all('.github/fork-new.json is named by no read', changed=['.github/fork-new.json'])
        self.picks(['apps/web/main.ts'], ['.github/scripts/fork-whole.test.py'])

    def test_a_file_the_seam_list_names_picks_the_lists_test(self):
        seam = '.github/scripts/fork-seam-check.test.cjs'
        self.star({seam: ['docs/fork/seams/**']})
        self.write('docs/fork/seams/apps/web/main.ts.json', '{}')
        self.write('apps/web/other.ts', '')
        self.track()
        whole = '.github/scripts/fork-whole.test.py'
        self.picks(['apps/web/main.ts'], [whole, seam])
        self.picks(['apps/web/other.ts'], [whole])

    def test_the_same_change_picks_the_same_again(self):
        # A rerun of the run reuses the Changes job's outputs; a new run of the same commit computes the same.
        first = self.picks(['fork-kit/beta/lib/b.py'], ['fork-kit/beta/tests/b.test.py'])
        self.assertEqual(first, self.run_select(['fork-kit/beta/lib/b.py'])[0])


class Split(Fixture):
    def setUp(self):
        super().setUp()
        self.fts = load_script()
        shutil.copy(ROOT / self.fts.RUNNER, os.path.join(self.root, self.fts.RUNNER))
        for t in TESTS:
            if t not in LIST:
                self.write(entry(t), 'unittest\n')
        self.long, self.short, self.skips = 'fork-kit/a.test.py', 'fork-kit/b.test.py', 'fork-kit/c.test.py'
        for t, seconds in ((self.long, 40), (self.short, 20), (self.skips, 30)):
            self.write(t, '# fork-ci: may skip T.test_net\n' if t == self.skips else '# new\n')
            self.write(entry(t), f'~{seconds}s unittest\n')
        self.track()
        self.selected = [self.long, self.short, self.skips]

    def plan(self, selected=None, gate='true', switch='', secret='false', event='push'):
        with unittest.mock.patch.dict(os.environ, {'GITHUB_EVENT_NAME': event}):
            return self.fts.split_plan(self.root, json.dumps(self.selected if selected is None else selected), gate,
                                       switch, 1, secret)

    def test_a_test_moves_with_no_list_to_renew_unless_it_declares_a_skip(self):
        self.assertEqual(self.plan()['moved'], [self.short])
        self.write(self.short, '# edited\n')
        self.track()
        self.assertEqual(self.plan()['moved'], [self.short])
        # The scan's step keeps the tooling job busy, so the longest test leaves too; the one that skips never does.
        self.assertEqual(self.plan(secret='true')['moved'], [self.long, self.short])
        renamed = 'fork-kit/z.test.py'
        for old, dest in [(self.short, renamed), (entry(self.short), entry(renamed))]:
            git(self.root, 'mv', old, dest)
        with self.assertRaises(ValueError):
            self.plan()
        split = self.plan([self.long, renamed, self.skips])
        self.assertEqual(split['moved'], [renamed])
        self.assertNotIn(self.short, split['ordinary'])

    def test_the_switch_reads_the_same_in_any_case_and_a_shut_gate_moves_nothing(self):
        for off in ('off', 'OFF', ' Off '):
            split = self.plan(switch=off)
            self.assertEqual((split['mode'], split['moved']), ('fixed', []), off)
        self.assertEqual(self.plan(switch='on')['mode'], 'balanced')
        self.assertEqual(self.plan([], gate='false')['mode'], 'fixed')
        for bad in ({'gate': 'false'}, {'gate': ''}, {'secret': ''}):
            with self.assertRaises(ValueError):
                self.plan(**bad)

    def test_a_pull_request_runs_the_tests_it_changes_in_workflows(self):
        with self.assertRaises(subprocess.CalledProcessError):   # no merge commit: the change is unknown
            self.plan(event='pull_request')
        git(self.root, 'checkout', '-q', '-b', 'change')
        for t in (self.long, self.skips):
            with open(os.path.join(self.root, t), 'a') as f:
                f.write('# edited\n')
        self.track()
        git(self.root, 'checkout', '-q', 'main')
        git(self.root, 'merge', '-q', '--no-ff', '-m', 'merge', 'change')
        self.assertEqual(self.plan(event='pull_request')['moved'], [self.long])
        self.assertEqual(self.plan(event='push')['moved'], [self.short])


class AppOnly(Fixture):
    """An app-only release run (APP_ONLY=true, fork-release.yml): the short jobs' tooling tests, no tooling job."""

    def test_it_keeps_the_short_jobs_tests_and_shuts_the_tooling_job(self):
        got, text = self.run_select([], event='workflow_dispatch', changed_file=False, extra={'APP_ONLY': 'true'})
        self.assertEqual(sorted(json.loads(got['tooling'])), sorted([GREP, '.github/scripts/fork-other.test.py']), text)
        self.assertEqual({g: got[g] for g in GATES}, {g: 'false' for g in GATES}, text)

    def test_a_list_it_cannot_read_runs_every_test(self):
        self.write('.github/fork-ci-tests.txt', '# nothing\n')
        got, text = self.run_select([], event='workflow_dispatch', changed_file=False, extra={'APP_ONLY': 'true'})
        self.assertEqual(got, {'tooling': 'all', 'tooling_tests': 'true', 'secret_tests': 'true'}, text)


class SecretGate(Fixture):
    """secret_tests: the secret scan's own tests run for the scanner's own files and in the daily run, not else."""

    def test_a_scanner_file_opens_it(self):
        got = self.picks(['.github/scripts/fork-secret-scan.sh'], [SECRET])
        self.assertEqual({g: got[g] for g in GATES}, {g: 'true' for g in GATES})

    def test_a_pull_request_that_runs_every_other_test_leaves_it_shut(self):
        self.runs_all('shared kit code', secret='false', changed=['fork-kit/common/x.py'])
        self.runs_all('shared kit code', secret='true',
                      changed=['fork-kit/common/x.py', '.github/scripts/fork-secret-scan.sh'])

    def test_anything_unclear_opens_it(self):
        self.runs_all('run runs every tooling test', secret='true', changed=['fork-kit/common/x.py'], event='workflow_call')
        self.runs_all('is off', secret='true', changed=['fork-kit/common/x.py'], switch='off')
        self.runs_all('no changed paths', secret='true', changed=[], changed_file=False)
        self.write('.github/fork-test-select.json', '{')
        self.track()
        self.runs_all('failed', secret='true', changed=['fork-kit/common/x.py'])


class Sparse(unittest.TestCase):
    """in_checkout(): a non-cone sparse checkout, as git reads one (gitignore rules; the last match decides)."""

    def test_patterns(self):
        fts = load_script()
        def pats(*lines):
            return [(x.startswith('!'), fts.sparse_re(x.lstrip('!/').rstrip('/')), x.endswith('/')) for x in lines]
        everything = pats('/*', '!/.repos/', '!/apps/mobile/Vendor/**/*.a')
        for path, want in (('README.md', True), ('apps/web/x.ts', True), ('.repos/a/b', False),
                           ('apps/mobile/Vendor/x/y/lib.a', False), ('apps/mobile/Vendor/x/y/lib.h', True)):
            self.assertEqual(fts.in_checkout(everything)(path), want, path)
        narrow = pats('/.github/', '/*/package.json', '/*/*/package.json', '/packages/shared/src/model.ts')
        for path, want in (('.github/a/b.yml', True), ('.github', False), ('apps/package.json', True),
                           ('apps/web/package.json', True), ('apps/web/src/package.json', False),
                           ('packages/shared/src/model.ts', True), ('packages/shared/src/model.tsx', False),
                           ('package.json', False), ('x/.github/a', False)):
            self.assertEqual(fts.in_checkout(narrow)(path), want, path)
        # A line of the other sign only changes what the lines before it said; a folder line is not a file of its name.
        again = pats('/a/', '/b', '!/a/x/', '!/b/x', '/a/x/keep/')
        for path, want in (('a/y', True), ('b', True), ('a/x/y', False), ('b/x', False), ('b/xy', True),
                           ('a/x/keep/y', True), ('a/x/keep', False), ('a', False)):
            self.assertEqual(fts.in_checkout(again)(path), want, path)
        self.assertTrue(fts.in_checkout([])('any/path'), 'no list: the whole tree')

    def test_a_blank_line_in_a_sparse_list(self):
        # A `|` block keeps the lines after a blank one, and actions/checkout uses every pattern: so does the parser
        # (it stopped at the blank line, so the `**`-only rule failed open for the paths after it; #1401 round 2).
        fts = load_script()
        root = tempfile.mkdtemp(prefix='sparse_blank_')
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, '.github/workflows'))
        text = WORKFLOW.replace('            /fork-kit/\n', '            /fork-kit/\n\n            /scripts/\n')
        self.assertEqual(text.count('\n\n            /scripts/\n'), 1)
        with open(os.path.join(root, '.github/workflows/fork-tests.yml'), 'w') as f:
            f.write(text)
        got = fts.checkouts(root)
        self.assertTrue(fts.in_checkout(got['tooling_tests'])('scripts/new-tool.sh'))
        self.assertTrue(fts.in_checkout(got['tooling_tests'])('packages/shared/src/capacity/x.ts'))
        self.assertFalse(fts.in_checkout(got['workflows'])('scripts/new-tool.sh'))


class MapCheck(Fixture):
    """--check: the map's tests are exactly the runner's tooling tests, the map has no gap, and the trace check."""

    def setUp(self):
        super().setUp()
        self.script = os.path.join(self.root, '.github/scripts/fork-tooling-select.py')
        with open(self.script) as f:
            self.original = f.read()
        self.lists()

    def lists(self, fixtures=(), whole_tree=None, untraced=None, exempt=None):
        """The copy's FIXTURES, WHOLE_TREE, UNTRACED and TRACE_EXEMPT (the real ones name the real tests)."""
        whole_tree = {GREP: 'fixture'} if whole_tree is None else whole_tree
        text, n = re.subn(r'(?ms)^FIXTURES = \(\n.*?^\)\n', lambda _: f'FIXTURES = {tuple(fixtures)!r}\n',
                          self.original)
        text, m = re.subn(r'(?ms)^WHOLE_TREE = \{(?:\}|\n.*?^\})\n', lambda _: f'WHOLE_TREE = {whole_tree!r}\n', text)
        text, u = re.subn(r'(?ms)^UNTRACED = \{(?:\}|\n.*?^\})\n', lambda _: f'UNTRACED = {untraced or {}!r}\n', text)
        text, e = re.subn(r'(?ms)^TRACE_EXEMPT = \{(?:\}|\n.*?^\})\n', lambda _: f'TRACE_EXEMPT = {exempt or {}!r}\n',
                          text)
        self.assertEqual((n, m, u, e), (1, 1, 1, 1), 'the lists are where the copy expects them')
        with open(self.script, 'w') as f:
            f.write(text)

    def runner(self, tests):
        self.write('.github/scripts/fork-ci-tests.cjs',
                   'if (process.argv[2] === "--tooling-tests") for (const t of %s) console.log(t);\n'
                   'else process.exit(2);\n' % json.dumps(tests))
        self.track()

    def check(self):
        p = subprocess.run([sys.executable, '-I', self.script, '--check'], capture_output=True, text=True,
                           env={**BASE_ENV, 'FORK_TOOLING_ROOT': self.root}, cwd=self.root)
        return p.returncode, p.stdout + p.stderr

    def test_a_matching_map(self):
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        self.assertIn('config ok', text)

    def test_a_tooling_test_missing_from_the_map(self):
        # A notice, not an error: a pull request always runs it (Selection).
        new = 'fork-kit/alpha/tests/new.test.py'
        self.write(new, '# new\n')
        self.write(entry(new), '')
        self.runner(sorted(TESTS) + [new])
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        self.assertRegex(text, f'::notice title=tooling test map::.*until the map names.*{new}')
        self.assertNotIn('::error', text)
        # What could leave out an affected test is still an error next to it: a mapped test's trace gap.
        self.write('fork-kit/alpha/tests/a.test.py', "COUNT = 'fork-kit/beta/lib/b.py'\n")
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('the trace reads fork-kit/beta/lib/b.py', text)
        self.assertIn('::error title=tooling test map::', text)

    def test_a_list_that_is_not_the_runners(self):
        # The Changes job reads the list without the runner: a test only the runner knows would never run there.
        self.write('fork-kit/alpha/tests/new.test.py', '# new\n')
        self.runner(sorted(TESTS) + ['fork-kit/alpha/tests/new.test.py'])
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/new.test.py: only one of', text)

    def test_a_read_that_names_no_file(self):
        # An error: a renamed file's new path is often another test's read, so it would not count as unknown.
        git(self.root, 'mv', 'fork-kit/beta/root.py', 'fork-kit/alpha/root.py')
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn("the read 'fork-kit/beta/root.py' (inputs) names no file", text)

    def test_a_map_test_the_runner_does_not_run(self):
        self.runner(sorted(TESTS)[1:])
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('the config\'s tests name it, but the full run does not run it', text)

    def test_a_test_without_an_inputs_entry(self):
        gap = config()
        gap['inputs'] = gap['inputs'][1:]
        self.write('.github/fork-test-select.json', json.dumps(gap))
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('no "inputs" entry says what it reads', text)

    def test_a_read_the_trace_finds_and_the_map_lacks(self):
        # Red first: a test that names another folder's file its reads leave out fails the check.
        self.write('fork-kit/alpha/tests/a.test.py', "COUNT = 'fork-kit/beta/lib/b.py'\n")
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/a.test.py: the trace reads fork-kit/beta/lib/b.py, which its reads in '
                      '.github/fork-test-select.json do not cover', text)
        # In the map: the check passes.
        tests = {**TESTS, 'fork-kit/alpha/tests/a.test.py': ['fork-kit/alpha/**', 'fork-kit/beta/lib/b.py']}
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        self.assertIn('trace check: every traced read is in the map', text)

    def test_a_fixture_path_and_a_stale_one(self):
        self.write('fork-kit/alpha/tests/a.test.py', "COUNT = 'fork-kit/beta/lib/b.py'\n")
        self.runner(sorted(TESTS))
        self.lists([('fork-kit/alpha/tests/a.test.py', 'fork-kit/beta/lib/b.py', 'a temporary file')])
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        self.write('fork-kit/alpha/tests/a.test.py', '# fixture\n')
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('FIXTURES (fork-kit/alpha/tests/a.test.py, fork-kit/beta/lib/b.py): the trace no longer finds '
                      'it', text)

    # A test with marks (an input the trace cannot place) was skipped before #1401 round 2: what its trace did find
    # was never held to the map (fork-kit/README.md, read by the cleaner's daily.test.py, slipped past so).
    MARKED = "import os, sys\nCOUNT = 'fork-kit/beta/lib/b.py'\nfor n in os.listdir(sys.argv[1]): pass\n"

    def test_a_marked_test_is_traced_too(self):
        self.write('fork-kit/alpha/tests/a.test.py', self.MARKED)
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/a.test.py: the trace reads fork-kit/beta/lib/b.py, which its reads in '
                      '.github/fork-test-select.json do not cover', text)
        tests = {**TESTS, 'fork-kit/alpha/tests/a.test.py': ['fork-kit/alpha/**', 'fork-kit/beta/lib/b.py']}
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 0, text)

    def test_a_folder_a_marked_test_lists(self):
        # git_clean.test.py walks every fork-ci/actions folder: its trace says so, and its reads must hold it.
        self.write('fork-kit/alpha/tests/a.test.py',
                   "import os, sys\nfor n in os.listdir(os.path.join(os.path.dirname(os.path.dirname(\n"
                   "        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'fork-kit', 'beta')): pass\n"
                   "for n in os.listdir(sys.argv[1]): pass\n")
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/a.test.py: the trace reads fork-kit/beta/, which its reads', text)
        self.lists([('fork-kit/alpha/tests/a.test.py', 'fork-kit/beta/', 'a folder of its temporary repository')])
        rc, text = self.check()
        self.assertEqual(rc, 0, text)

    def test_a_path_its_jobs_do_not_check_out(self):
        # The tooling job checks out /fork-kit/ and a capacity folder: a path it does not have cannot be read
        # by a kit test in CI, so it is no gap. The same path traced from a test of a job that has it is one.
        self.write('fork-kit/alpha/tests/a.test.py', self.MARKED.replace('fork-kit/beta/lib/b.py', 'docs/other.md'))
        other = '.github/scripts/fork-other.test.py'   # the workflows job: /.github/ and /fork-ci/
        self.write(other, "DOC = 'docs/other.md'\nIN = 'fork-ci/actions/gamma/g.py'\n")
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertNotIn('fork-kit/alpha/tests/a.test.py: the trace reads', text)
        self.assertIn(f'{other}: the trace reads fork-ci/actions/gamma/g.py', text)
        self.assertNotIn(f'{other}: the trace reads docs/other.md', text)
        self.write('.github/workflows/fork-tests.yml',
                   WORKFLOW.replace('            /fork-ci/\n            !/.repos/',
                                    '            /fork-ci/\n            /docs/\n            !/.repos/'))
        self.track()
        rc, text = self.check()
        self.assertIn(f'{other}: the trace reads docs/other.md', text)
        self.assertIn('fork-kit/alpha/tests/a.test.py: the trace reads docs/other.md', text)

    def test_a_file_a_sparse_checkout_leaves_out(self):
        # Red first: the trace gave up on a script that is in the index but not in the `workflows` job's checkout.
        other, scan, app = '.github/scripts/fork-other.test.py', GREP, 'apps/web/tool.mjs'
        self.write(app, 'import "../../fork-ci/actions/gamma/g.py";\n')
        self.write('.github/scripts/fork-other.py', f"APP = '{app}'\n")
        self.write(other, "TOOL = '.github/scripts/fork-other.py'\nRUN = '.github/scripts/run-other'\n")
        self.write('.github/scripts/run-other', '#!/bin/sh\n')
        tests = {**TESTS, other: TESTS[other] + ['.github/scripts/run-other']}
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        self.runner(sorted(TESTS))
        whole = self.check()
        self.assertEqual(whole[0], 0, whole[1])   # it does not go on through the app file here either
        # Deleted, not left out: no job of `other` has it, so nothing changes; a test of a whole-tree job has it.
        os.remove(os.path.join(self.root, app))
        self.assertEqual(self.check(), whole)
        self.write(scan, f'node {app}\n')
        git(self.root, 'add', scan)
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn(f'{scan}: the trace cannot follow it (cannot read {app}', text)
        self.assertNotIn(f'{other}: the trace', text)
        git(self.root, 'checkout', '-q', '--', app)
        rc, text = self.check()   # the whole tree: followed to the end
        self.assertEqual(rc, 1, text)
        self.assertIn(f'{scan}: the trace reads fork-ci/actions/gamma/g.py', text)
        tests = {**tests, scan: TESTS[scan] + [app, 'fork-ci/actions/gamma/g.py']}
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        self.lists()
        self.track()
        self.assertEqual(self.check(), whole)
        git(self.root, 'sparse-checkout', 'set', '--no-cone', '/.github/', '/fork-ci/', '/fork-kit/', '/docs/')
        self.assertFalse(os.path.exists(os.path.join(self.root, app)))
        self.assertEqual(self.check(), whole)
        # A script its job does check out, gone from disk: the trace still gives up.
        for gone, why in (('.github/scripts/run-other', '.github/scripts/run-other, a test input, is in the git index'),
                          ('.github/scripts/fork-other.py', 'cannot parse .github/scripts/fork-other.py')):
            os.remove(os.path.join(self.root, gone))
            rc, text = self.check()
            self.assertEqual(rc, 1, text)
            self.assertIn(f'{other}: the trace cannot follow it ({why}', text)
            git(self.root, 'checkout', '-q', '--', gone)

    def test_a_test_the_trace_cannot_follow(self):
        # Red first: a test the trace cannot follow (a module imported by a name it cannot work out) was skipped.
        self.write('fork-kit/alpha/tests/a.test.py', "import importlib, sys\nimportlib.import_module(sys.argv[1])\n")
        self.write('fork-kit/alpha/lib/b_reader.py', "COUNT = 'fork-kit/beta/lib/b.py'\n")
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/a.test.py: the trace cannot follow it (', text)
        self.assertIn('its reads in .github/fork-test-select.json must be `**`, or UNTRACED', text)
        # UNTRACED names the files that stand in for it: what they read is held to its reads.
        self.lists(untraced={'fork-kit/alpha/tests/*.test.py': ('fork-kit/alpha/lib/*.py', 'fixture')})
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/a.test.py: the trace reads fork-kit/beta/lib/b.py (through its UNTRACED '
                      'stand-in fork-kit/alpha/lib/b_reader.py)', text)
        tests = {**TESTS, 'fork-kit/alpha/tests/a.test.py': ['fork-kit/alpha/**', 'fork-kit/beta/lib/b.py']}
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        # A stand-in glob that names no file, and an entry that matches only tests the trace follows: stale.
        self.lists(untraced={'fork-kit/alpha/tests/*.test.py': ('fork-kit/alpha/none/*.py', 'fixture'),
                             'fork-kit/beta/tests/*.test.py': ('fork-kit/beta/lib/*.py', 'fixture')})
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('UNTRACED fork-kit/alpha/tests/*.test.py: its stand-in glob fork-kit/alpha/none/*.py names no '
                      'file', text)
        self.assertIn('UNTRACED fork-kit/beta/tests/*.test.py: matches no test the trace cannot follow (drop the '
                      'entry)', text)
        # Or it reads `**`: nothing to miss.
        self.lists()
        tests = {**TESTS, 'fork-kit/alpha/tests/a.test.py': ['**']}
        self.write('.github/fork-test-select.json', json.dumps(config(tests)))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 0, text)

    def test_an_exempt_test_and_a_stale_exemption(self):
        # A test whose trace reaches a hub (a file naming most of the tree) is exempt, while its trace reaches it.
        hub = '.github/scripts/fork-ci-tests.cjs'
        self.write('fork-kit/alpha/tests/a.test.py', self.MARKED + f"RUNNER = '{hub}'\n")
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.lists(exempt={'fork-kit/alpha/tests/a.test.py': hub})
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        # It no longer reaches the hub: the reason is gone, so is the exemption.
        self.write('fork-kit/alpha/tests/a.test.py', self.MARKED)
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn(f'TRACE_EXEMPT fork-kit/alpha/tests/a.test.py: its trace no longer reaches {hub}', text)
        # Its trace finds nothing its reads miss: stale.
        self.lists(exempt={'fork-kit/beta/tests/b.test.py': hub})
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('TRACE_EXEMPT fork-kit/beta/tests/b.test.py: its trace finds no read its reads miss', text)
        self.lists(exempt={'fork-kit/alpha/tests/a.test.py': 'fork-kit/alpha/lib/x.py'})
        rc, text = self.check()
        self.assertIn('TRACE_EXEMPT fork-kit/alpha/tests/a.test.py: fork-kit/alpha/lib/x.py is not in TRACE_HUBS', text)

    def test_a_job_that_runs_tooling_tests_is_named(self):
        # Red first: NARROW_JOBS was a hand list nothing tied to the jobs that run tooling tests (#1401 round 2).
        self.runner(sorted(TESTS))
        self.write('.github/workflows/fork-tests.yml', WORKFLOW + (
            '  docs_tests:\n    steps:\n      - uses: actions/checkout@v6\n'
            '      - run: |\n          node .github/scripts/fork-ci-tests.cjs docs/\n'))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('docs_tests: runs tooling tests (calls fork-ci-tests.cjs), but neither NARROW_JOBS nor '
                      'WIDE_JOBS names it', text)
        # A listed job that no longer runs the runner (renamed, or its step moved): stale.
        self.write('.github/workflows/fork-tests.yml',
                   WORKFLOW.replace('      - run: node .github/scripts/fork-ci-tests.cjs --run .github/scripts/'
                                    'fork-other.test.py\n', ''))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('lint: in NARROW_JOBS or WIDE_JOBS, but no line of it in .github/workflows/fork-tests.yml calls '
                      'fork-ci-tests.cjs', text)

    def test_a_whole_tree_test_without_whole_tree_reads(self):
        self.runner(sorted(TESTS))
        self.lists(whole_tree={})
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn(f'{GREP}: run where the whole tree is checked out', text)
        self.lists(whole_tree={GREP: 'x', 'fork-kit/alpha/tests/a.test.py': 'x'})
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('WHOLE_TREE fork-kit/alpha/tests/a.test.py: not a test of the map run in a whole-tree job', text)

    def test_a_tooling_job_checkout_it_cannot_read(self):
        self.runner(sorted(TESTS))
        self.write('.github/workflows/fork-tests.yml', WORKFLOW.replace('  tooling_tests:', '  other:'))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('has no job tooling_tests with a checkout', text)
        self.write('.github/workflows/fork-tests.yml', WORKFLOW.replace(
            '          sparse-checkout: |\n            /fork-kit/\n            /packages/shared/src/capacity/\n', ''))
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('tooling_tests: checks out the whole tree', text)

    def test_the_runner_failing(self):
        self.write('.github/scripts/fork-ci-tests.cjs', 'process.exit(3);\n')
        self.track()
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('--tooling-tests failed', text)


class RealMap(unittest.TestCase):
    """The repository's own map: it matches the runner, and it holds the cross-folder reads a folder rule misses
    (#1165: the pc-agents tests read the fleet walls; #1162: the review kit's tests read the queue config). Each
    mutation drops the read and must lose the catch, so these tests fail if the map stops encoding it."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(SELECT_DIR))
        import test_select
        cls.ts = test_select
        cls.tracked = test_select.tracked_files(str(ROOT))
        tests, always, _, always_run, inputs, _, extra = test_select.load_config(
            str(ROOT), '.github/fork-test-select.json', cls.tracked)
        cls.cfg = {
            'mode': extra['mode'],
            'tests': tests,
            'always_all': [{'glob': g, 'why': w} for g, w in always],
            'always_run': [{'glob': g, 'why': w} for g, w in always_run],
            'inputs': [{'test': t, 'reads': list(r), 'why': w} for t, r, w in inputs],
            'no_test_reads': [{'glob': g, 'why': w} for g, w in extra['no_test_reads']],
        }

    def pick(self, cfg, changed):
        """(chosen tests, or None when every test runs)."""
        ts = self.ts
        tests, always, _, always_run, inputs, _, extra = self.load(cfg)
        every = ts.universe(tests, self.tracked)
        try:
            chosen, _ = ts.decide(str(ROOT), '.github/fork-test-select.json', every, always, changed, self.tracked,
                                  (), ts.always_run_of(always_run, every), ts.declared_of(inputs, every),
                                  no_test_reads=extra['no_test_reads'])
        except ts.AllTests:
            return None
        return chosen

    def load(self, cfg):
        d = tempfile.mkdtemp(prefix='real_map_')
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, 'm.json'), 'w') as f:
            json.dump(cfg, f)
        return self.ts.load_config(d, 'm.json')

    def drop(self, test_glob, read=None, always=None):
        cfg = json.loads(json.dumps(self.cfg))
        if read:
            for i in cfg['inputs']:
                if i['test'] == test_glob:
                    self.assertIn(read, i['reads'])
                    i['reads'] = [r for r in i['reads'] if r != read]
        if always:
            cfg['always_all'] = [a for a in cfg['always_all'] if a['glob'] != always]
        return cfg

    def test_the_map_matches_the_runner(self):
        p = subprocess.run([sys.executable, '-I', str(SCRIPT), '--check'], capture_output=True, text=True,
                           env={**BASE_ENV, 'FORK_TOOLING_ROOT': str(ROOT)}, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_the_fleet_walls_pick_the_pc_agents_tests(self):
        changed = ['.github/scripts/fork-fleet-walls/linux']
        pc = [t for t in self.ts.universe(self.cfg['tests'], self.tracked) if t.startswith('fork-kit/pc-agents/')]
        self.assertTrue(pc)
        chosen = self.pick(self.cfg, changed)
        self.assertIsNotNone(chosen)
        self.assertLessEqual(set(pc), set(chosen))
        mutated = self.pick(self.drop('fork-kit/pc-agents/**', read='.github/scripts/fork-fleet-walls/**'), changed)
        self.assertIsNotNone(mutated)
        self.assertFalse(set(pc) & set(mutated), 'the mutation must lose the catch')

    def test_the_queue_config_picks_the_review_tests(self):
        changed = ['.github/fork-pr-queue.json']
        self.assertIsNone(self.pick(self.cfg, changed), 'the queue config runs every test (always_all)')
        review = 'fork-kit/review/tests/'
        once = self.pick(self.drop('fork-kit/review/**', always='.github/fork-pr-queue.json'), changed)
        self.assertTrue(any(t.startswith(review) for t in once), 'its inputs entry also declares it')
        both = self.pick(self.drop('fork-kit/review/**', read='.github/fork-pr-queue.json',
                                   always='.github/fork-pr-queue.json'), changed)
        self.assertFalse(any(t.startswith(review) for t in both), 'the mutation must lose the catch')

    def test_an_entry_file_runs_every_test(self):
        # Other tests read docs/fork/**, so without its always_all line a changed entry file left its own test out.
        entry = 'docs/fork/ci-tests/fork-kit/blindspot/tests/blindspot.test.py.txt'
        self.assertIn(entry, self.tracked)
        self.assertIsNone(self.pick(self.cfg, [entry]))

    def test_an_app_change_picks_no_tooling_test_but_the_grep_of_all_app_code(self):
        for changed in ('apps/web/src/main.tsx', 'apps/server/src/slots/SlotGate.ts', 'packages/contracts/src/index.ts'):
            with self.subTest(changed=changed):
                self.assertIn(changed, self.tracked)
                self.assertEqual(self.pick(self.cfg, [changed]), ['.github/scripts/fork-owned-reads.test.py'])

    def test_the_agent_slots_count_file_picks_the_agent_slots_test(self):
        # Round 1 of #1401: agent-slots.test.py reads it; the map lacked it (now the trace check finds such a miss).
        changed = ['apps/server/src/fork/agentSlotsCountFile.ts']
        test = 'fork-kit/agent-guards/tests/agent-slots.test.py'
        chosen = self.pick(self.cfg, changed)
        self.assertIsNotNone(chosen)
        self.assertIn(test, chosen)
        mutated = self.pick(self.drop('fork-kit/agent-guards/**', read=changed[0]), changed)
        self.assertNotIn(test, mutated or [], 'the mutation must lose the catch')

    def test_a_kit_fragment_change_runs_every_test_and_cross_kit_reads_pick_readers(self):
        # A change to any kit's test-select fragment runs every tooling test (always_all).
        self.assertIsNone(self.pick(self.cfg, ['fork-kit/review-notes/test-select.json']))
        # Cross-kit reads declared in a kit fragment still pick the reader test.
        changed = ['fork-kit/matched-views/matched-views.mjs']
        test = 'fork-kit/review-notes/tests/review-notes.test.mjs'
        chosen = self.pick(self.cfg, changed)
        self.assertIsNotNone(chosen)
        self.assertIn(test, chosen)
        mutated = self.pick(self.drop('fork-kit/review-notes/**', read='fork-kit/matched-views/**'), changed)
        self.assertNotIn(test, mutated or [], 'the mutation must lose the catch')

    def test_an_action_file_picks_the_git_clean_test(self):
        # #1401 round 2: git_clean.test.py walks every fork-ci/actions/*/action.yml (handoff-get's was not mapped).
        changed = ['fork-ci/actions/handoff-get/action.yml']
        test = 'fork-ci/actions/git-clean/git_clean.test.py'
        chosen = self.pick(self.cfg, changed)
        self.assertIsNotNone(chosen)
        self.assertIn(test, chosen)
        mutated = self.pick(self.drop('fork-ci/actions/git-clean/**', read='fork-ci/actions/**'), changed)
        self.assertNotIn(test, mutated or [], 'the mutation must lose the catch')

    def test_a_change_to_one_tooling_test_picks_the_test_name_check(self):
        # Fork checks skips a light-lane pull request, so there this test alone refuses a name with an issue number.
        test = '.github/scripts/fork-test-names-check.test.cjs'
        roots = json.loads((ROOT / '.github/fork-test-names.json').read_text())['roots']
        self.assertTrue(roots)
        for root in roots:
            changed = min(t for t in self.tracked if t.startswith(root) and t.endswith('.test.py'))
            with self.subTest(changed=changed):
                chosen = self.pick(self.cfg, [changed])
                self.assertIsNotNone(chosen)
                self.assertIn(test, chosen)

    def test_the_jobs_that_run_tooling_tests_are_named(self):
        fts = load_script()
        self.assertEqual(fts.runner_jobs(str(ROOT)), set(fts.NARROW_JOBS) | set(fts.WIDE_JOBS))
        record = re.search(r"RECORD_JOBS: '(\{.*\})'", (ROOT / '.github/workflows/fork-tests.yml').read_text())
        self.assertIsNotNone(record)
        self.assertEqual(set(json.loads(record.group(1))), set(fts.NARROW_JOBS) | set(fts.WIDE_JOBS))

    def test_only_the_whole_tree_tests_read_it(self):
        fts = load_script()
        # A tooling job checks it out and no read but `**` names it: unknown (every test). An app file no tooling
        # job checks out: not unknown (the `**` tests run).
        self.assertEqual(fts.star_only(str(ROOT), ['fork-kit/new-kit/x.py', 'apps/web/src/main.tsx']),
                         ['fork-kit/new-kit/x.py'])
        self.assertEqual(fts.star_only(str(ROOT), ['apps/server/src/fork/agentSlotsCountFile.ts']), [])

    def test_a_scanner_of_a_tooling_root_names_only_its_other_reads(self):
        # #2152: provider-parity reads `fork-kit/**` (it scans every kit), which named every new kit path and so
        # turned off the "unknown: every test" rule for fork-kit.
        fts = load_script()
        self.assertEqual(fts.names_of(['fork-kit/**', 'fork-kit/provider-parity/**']), {'fork-kit/provider-parity/**'})
        self.assertEqual(fts.names_of(['fork-kit/**']), set())
        self.assertEqual(fts.names_of(['.github/**', 'fork-ci/**']), set())
        self.assertEqual(fts.names_of(['.github/**', 'fork-ci/**', 'fork-kit/**', 'apps/a.ts']), set())
        self.assertEqual(fts.names_of(['**', 'fork-kit/a/**']), {'fork-kit/a/**'})
        # A read outside the roots it reads whole: it is no scanner, so the root names its paths.
        self.assertEqual(fts.names_of(['fork-kit/**', 'apps/a.ts']), {'fork-kit/**', 'apps/a.ts'})
        self.assertEqual(fts.names_of(['.github/**', 'docs/fork/**']), {'.github/**', 'docs/fork/**'})
        self.assertEqual(fts.names_of(['fork-kitx/a.py', 'fork-kit/**']), {'fork-kitx/a.py', 'fork-kit/**'})

    def test_the_part_prefixes_match_the_workflow(self):
        fts = load_script()
        text = (ROOT / '.github/workflows/fork-tests.yml').read_text()
        self.assertIn('node .github/scripts/fork-ci-tests.cjs ' + ' '.join((*fts.KIT_PART, *fts.ACTION_PART)) + '\n', text)


if __name__ == '__main__':
    unittest.main()
