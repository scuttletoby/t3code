#!/usr/bin/env python3
"""Tests of fork-tooling-select.py (#1390 tier 1): which fork tooling tests a pull request runs, one test per rule
that runs every test, the gates of the tooling-only jobs, the map check, and the real map's cross-folder reads (each
with a mutation that drops the read and must lose the catch). Run: python3 <this>."""
import json, os, pathlib, shutil, subprocess, sys, tempfile, unittest

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / '.github/scripts/fork-tooling-select.py'
SELECT_DIR = ROOT / 'fork-ci/actions/test-select'
GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
BASE_ENV = {k: v for k, v in os.environ.items()
            if not k.startswith(('GITHUB_', 'GIT_', 'GH_', 'FORK_', 'RUNNER_')) and k not in (
                'EVENT_NAME', 'BASE_REF', 'DEFAULT_BRANCH', 'CHANGED_PATHS')}
GATES = ('action_tests', 'kit_tests', 'kit_root_tests', 'secret_tests')

TESTS = {
    'fork-kit/alpha/tests/a.test.py': ['fork-kit/alpha/**'],
    'fork-kit/beta/tests/b.test.py': ['fork-kit/beta/lib/**', '.github/scripts/fork-fleet-walls/**'],
    'fork-kit/beta/tests/root.test.py': ['fork-kit/beta/root.py'],
    'fork-ci/actions/gamma/g.test.py': ['fork-ci/actions/gamma/**'],
    '.github/scripts/fork-fleet-walls.test.py': ['.github/scripts/fork-fleet-walls/**'],
    '.github/scripts/fork-secret-scan.test.sh': ['.github/scripts/fork-secret-scan.sh'],
    '.github/scripts/fork-other.test.py': ['.github/scripts/fork-other.py'],
}
LIST = """# fixture
fork-kit/alpha/tests/a.test.py
fork-kit/beta/tests/b.test.py
fork-kit/beta/tests/root.test.py run by .github/workflows/fork-tests.yml unittest
fork-ci/actions/gamma/g.test.py
.github/scripts/fork-fleet-walls.test.py
.github/scripts/fork-secret-scan.test.sh run by .github/workflows/fork-secret-scan.yml
.github/scripts/fork-other.test.py
"""


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, env={**BASE_ENV, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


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
                               '.github/scripts/fork-other.py', 'fork-kit/common/x.py', 'apps/web/main.ts']
        for rel in files:
            self.write(rel, '# fixture\n')
        self.write('.github/fork-ci-tests.txt', LIST)
        self.write('.github/fork-test-select.json', json.dumps(config(), indent=1))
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

    def labels(self, names):
        with open(self.event, 'w') as f:
            json.dump({'pull_request': {'labels': [{'name': n} for n in names]}}, f)

    def run_select(self, changed, event='pull_request', base='main', default='main', switch='', changed_file=True):
        out = os.path.join(self.tmp, 'out')
        open(out, 'w').close()
        cp = os.path.join(self.tmp, 'changed')
        if os.path.exists(cp):
            os.remove(cp)
        if changed_file:
            with open(cp, 'w') as f:
                f.write(''.join(c + '\n' for c in changed))
        env = {**BASE_ENV, 'FORK_TOOLING_ROOT': self.root, 'EVENT_NAME': event, 'BASE_REF': base,
               'DEFAULT_BRANCH': default, 'FORK_CI_TOOLING_SELECT': switch, 'GITHUB_EVENT_PATH': self.event,
               'CHANGED_PATHS': cp, 'GITHUB_OUTPUT': out}
        p = subprocess.run([sys.executable, '-I', str(SCRIPT)], capture_output=True, text=True, env=env,
                           cwd=self.root)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(out) as f:
            got = dict(line.split('=', 1) for line in f.read().splitlines())
        self.assertEqual(set(got), {'tooling', *GATES}, got)
        return got, p.stdout

    def runs_all(self, why, **kw):
        got, text = self.run_select(**kw)
        self.assertEqual(got['tooling'], 'all', text)
        self.assertEqual({g: got[g] for g in GATES}, {g: 'true' for g in GATES}, text)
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

    def test_the_kill_switch(self):
        for off in ('off', 'OFF', ' off '):
            self.runs_all('FORK_CI_TOOLING_SELECT is off', changed=['fork-kit/alpha/lib/a.py'], switch=off)
        for on in ('', 'on', 'true'):
            self.picks(['fork-kit/alpha/lib/a.py'], ['fork-kit/alpha/tests/a.test.py'], switch=on)

    def test_a_stacked_pull_request(self):
        self.runs_all('not main', changed=['fork-kit/alpha/lib/a.py'], base='fork/parent')
        self.runs_all('not (none)', changed=['fork-kit/alpha/lib/a.py'], default='')

    def test_the_merge_ready_label(self):
        self.labels(['docs', 'fork:merge-ready'])
        self.runs_all('fork:merge-ready', changed=['fork-kit/alpha/lib/a.py'])
        self.labels(['docs', 'fork:merge-blocked'])
        self.picks(['fork-kit/alpha/lib/a.py'], ['fork-kit/alpha/tests/a.test.py'])

    def test_an_event_without_labels_it_can_read(self):
        with open(self.event, 'w') as f:
            f.write('{"pull_request": 5}')
        self.runs_all('cannot read the pull request\'s labels', changed=['fork-kit/alpha/lib/a.py'])
        os.remove(self.event)
        self.runs_all('cannot read the pull request\'s labels', changed=['fork-kit/alpha/lib/a.py'])

    def test_no_changed_paths(self):
        self.runs_all('no changed paths', changed=[], changed_file=False)
        self.runs_all('lists no path', changed=[])

    def test_a_new_test_the_map_does_not_name(self):
        for new in ('fork-kit/alpha/tests/new.test.py', 'fork-ci/actions/gamma/deep/n.test.cjs',
                    '.github/scripts/fork-new.test.sh'):
            self.runs_all('looks like a fork test the map does not name', changed=['fork-kit/alpha/lib/a.py', new])
        # Not a fork test's name: the map decides as usual (here: an unmapped path, so every test).
        self.runs_all('an unmapped path', changed=['.github/scripts/other.test.py'])

    def test_shared_code_or_the_list(self):
        self.runs_all('fork-kit/common/x.py changed (shared kit code)', changed=['fork-kit/common/x.py'])
        self.runs_all('the list', changed=['.github/fork-ci-tests.txt'])

    def test_the_map_and_a_test_changed_together(self):
        self.runs_all('.github/fork-test-select.json changed',
                      changed=['.github/fork-test-select.json', 'fork-kit/alpha/tests/a.test.py'])

    def test_an_unmapped_path(self):
        self.runs_all('an unmapped path', changed=['README.md'])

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


class Selection(Fixture):
    """What a pull request picks, and the gates of the jobs that run only tooling tests."""

    def test_an_app_change_picks_none_and_skips_every_tooling_job(self):
        got = self.picks(['apps/web/main.ts'], [])
        self.assertEqual({g: got[g] for g in GATES}, {g: 'false' for g in GATES})

    def test_a_kit_change_opens_only_the_kit_job(self):
        got = self.picks(['fork-kit/alpha/lib/a.py'], ['fork-kit/alpha/tests/a.test.py'])
        self.assertEqual({g: got[g] for g in GATES},
                         {'action_tests': 'false', 'kit_tests': 'true', 'kit_root_tests': 'false',
                          'secret_tests': 'false'})

    def test_a_cross_folder_read_picks_the_reader(self):
        got = self.picks(['.github/scripts/fork-fleet-walls/linux'],
                         ['fork-kit/beta/tests/b.test.py', '.github/scripts/fork-fleet-walls.test.py'])
        self.assertEqual({g: got[g] for g in GATES},
                         {'action_tests': 'true', 'kit_tests': 'true', 'kit_root_tests': 'false',
                          'secret_tests': 'false'})

    def test_run_by_tests_open_their_own_jobs(self):
        got = self.picks(['fork-kit/beta/tests/root.test.py', '.github/scripts/fork-secret-scan.sh'],
                         ['fork-kit/beta/tests/root.test.py', '.github/scripts/fork-secret-scan.test.sh'])
        self.assertEqual({g: got[g] for g in GATES},
                         {'action_tests': 'false', 'kit_tests': 'false', 'kit_root_tests': 'true',
                          'secret_tests': 'true'})

    def test_a_workflows_part_test_opens_no_tooling_only_job(self):
        got = self.picks(['.github/scripts/fork-other.py'], ['.github/scripts/fork-other.test.py'])
        self.assertEqual({g: got[g] for g in GATES}, {g: 'false' for g in GATES})

    def test_the_same_change_picks_the_same_again(self):
        # A rerun of the run reuses the Changes job's outputs; a new run of the same commit computes the same.
        first = self.picks(['fork-kit/beta/lib/b.py'], ['fork-kit/beta/tests/b.test.py'])
        self.assertEqual(first, self.run_select(['fork-kit/beta/lib/b.py'])[0])


class MapCheck(Fixture):
    """--check: the map's tests are exactly the runner's tooling tests, and the map has no gap."""

    def runner(self, tests):
        self.write('.github/scripts/fork-ci-tests.cjs',
                   'if (process.argv[2] === "--tooling-tests") for (const t of %s) console.log(t);\n'
                   'else process.exit(2);\n' % json.dumps(tests))
        self.track()

    def check(self):
        p = subprocess.run([sys.executable, '-I', str(SCRIPT), '--check'], capture_output=True, text=True,
                           env={**BASE_ENV, 'FORK_TOOLING_ROOT': self.root}, cwd=self.root)
        return p.returncode, p.stdout + p.stderr

    def test_a_matching_map(self):
        self.runner(sorted(TESTS))
        rc, text = self.check()
        self.assertEqual(rc, 0, text)
        self.assertIn('config ok', text)

    def test_a_tooling_test_missing_from_the_map(self):
        self.write('fork-kit/alpha/tests/new.test.py', '# new\n')
        self.runner(sorted(TESTS) + ['fork-kit/alpha/tests/new.test.py'])
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn('fork-kit/alpha/tests/new.test.py: the full run runs it', text)
        self.assertIn('::error title=tooling test map::', text)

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
        cls.cfg = json.loads((ROOT / '.github/fork-test-select.json').read_text())
        cls.tracked = test_select.tracked_files(str(ROOT))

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

    def test_an_app_change_skips_the_kit_tests(self):
        chosen = self.pick(self.cfg, ['apps/web/src/main.tsx'])
        self.assertIsNotNone(chosen)
        self.assertFalse([t for t in chosen if t.startswith('fork-kit/')], chosen)

    def test_the_part_prefixes_match_the_workflow(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('fork_tooling_select', SCRIPT)
        fts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fts)
        text = (ROOT / '.github/workflows/fork-tests.yml').read_text()
        self.assertIn('node .github/scripts/fork-ci-tests.cjs ' + ' '.join(fts.ACTION_PART) + '\n', text)
        self.assertIn('node .github/scripts/fork-ci-tests.cjs ' + ' '.join(fts.KIT_PART) + '\n', text)

if __name__ == '__main__':
    unittest.main()
