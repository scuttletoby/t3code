#!/usr/bin/env python3
"""Tests of #1390 tier 2: a push to main runs Fork tests' jobs only when main's caches miss something it would save.
fork-tested-tree.py's lookup against a fake GitHub API (run list, job lists, main's cache list) and throwaway git
repositories (each fail-closed case, plus the state cases: an evicted entry, a new rustc, a push run that stopped
half-way, a cache input changed by an earlier merge, empty state); fork_ci_result's `Full suite` step and
`Tested tree` step name, run as Actions runs them; its pass rule for a skipping push (jq); and the wiring in
fork-tests.yml, fork-tests-full.yml and the nightly audit's config. The post-merge check's lookup (#862 S5, `verify`):
the range since the newest verified main commit, nothing to run, and every fail-closed case.
Run: python3 <this>."""
import importlib.util, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time, unittest, urllib.parse

import yaml

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
WORKFLOW = ROOT / '.github/workflows/fork-tests.yml'
FULL = ROOT / '.github/workflows/fork-tests-full.yml'
AUDIT = ROOT / '.github/nightly-audit.json'
spec = importlib.util.spec_from_file_location('fork_tested_tree', HERE / 'fork-tested-tree.py')
ftt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ftt)

GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
BASE_ENV = {k: v for k, v in os.environ.items() if not k.startswith(('GITHUB_', 'GIT_', 'GH_'))}
REPO = 'o/r'
NOW = 1_800_000_000
STAMP = lambda ago: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(NOW - ago))
RUSTC = '1.90.0'
# CACHE_KEYS as the step passes them (hashes filled in), and the entries a push run that ran every job saved.
PREFIXES = ['fork-node-modules-', 'pnpm-full-v1-Linux-X64-aaa', 'vitest-modules-test-1-Linux-bbb-',
            'cargo-v1-Linux-X64-rustc{rustc}-ccc']
SAVED = ['fork-node-modules-v4-Linux-X64-node24-ddd', 'pnpm-full-v1-Linux-X64-aaa',
         'vitest-modules-test-1-Linux-bbb-' + '1' * 40, f'cargo-v1-Linux-X64-rustc{RUSTC}-ccc']


def wf():
    return yaml.safe_load(WORKFLOW.read_text())


def step(job, name):
    found = [s for s in wf()['jobs'][job]['steps'] if s.get('name') == name]
    if len(found) != 1:
        raise AssertionError(f'{job}: {len(found)} steps named {name!r}')
    return found[0]


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, env={**BASE_ENV, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


class Repo:
    """main with a workflow file; `commit` adds a commit on the current HEAD and returns its id."""

    def __init__(self, path):
        self.path = path
        git(path, 'init', '-q', '-b', 'main')
        (path / '.github/workflows').mkdir(parents=True)
        (path / '.github/workflows/fork-tests.yml').write_text('name: Fork tests\n')
        self.commit('a', 'base')

    def commit(self, name, text):
        self.n = getattr(self, 'n', 0) + 1   # a new commit id each time, even for the same files in the same second
        (self.path / name).write_text(text)
        git(self.path, 'add', '-A')
        git(self.path, 'commit', '-q', '-m', f'{name} {text} {self.n}')
        return git(self.path, 'rev-parse', 'HEAD')

    def tree(self, sha):
        return git(self.path, 'rev-parse', f'{sha}^{{tree}}')

    def rev_parse(self, *args):
        return git(self.path, *args)


def run(rid, event='push', head='1' * 40, ago=600, conclusion='success', status='completed',
        attempt=1, path='.github/workflows/fork-tests.yml', repo=REPO):
    return {'id': rid, 'event': event, 'head_sha': head, 'status': status, 'conclusion': conclusion,
            'run_attempt': attempt, 'path': path, 'head_repository': {'full_name': repo},
            'run_started_at': STAMP(ago), 'html_url': f'https://github.com/{REPO}/actions/runs/{rid}'}


def result_job(tree, macos=False, conclusion='success', step_conclusion='success', name='fork-ci-result'):
    mark = f'Tested tree {tree} full suite' + (' + macOS lint' if macos else '') if tree else 'Tested tree none'
    return {'name': name, 'conclusion': conclusion,
            'steps': [{'name': 'Require every job to pass', 'conclusion': 'success'},
                      {'name': 'Full suite', 'conclusion': 'success'},
                      {'name': mark, 'conclusion': step_conclusion}]}


class Fake:
    """GitHub's API: the run list, each run's jobs, and the cache list of refs/heads/main (paged as GitHub pages it).
    `fail` makes a path raise."""

    def __init__(self, runs, jobs=None, caches=None, fail=()):
        self.runs, self.jobs, self.fail = runs, jobs or {}, fail
        self.caches = list(SAVED) if caches is None else caches
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        if any(f in path for f in self.fail):
            raise OSError(f'boom on {path}')
        if path.startswith('actions/workflows/fork-tests.yml/runs?'):
            assert 'status=success' in path and 'per_page=100' in path, path
            return {'workflow_runs': self.runs}
        m = re.fullmatch(r'actions/runs/(\d+)/jobs\?filter=latest&per_page=100', path)
        if m:
            return {'jobs': self.jobs.get(int(m[1]), [])}
        if path.startswith('actions/caches?'):
            q = {k: v[0] for k, v in urllib.parse.parse_qs(path.split('?', 1)[1]).items()}
            assert q['ref'] == 'refs/heads/main' and q['per_page'] == '100', q
            page = int(q['page'])
            return {'total_count': len(self.caches),
                    'actions_caches': [{'key': k} for k in self.caches[(page - 1) * 100:page * 100]]}
        raise AssertionError(f'unexpected API call {path}')


def add_base(fake, sha, repo, rid=1):
    """A green push run of `sha` that ran every job (it saved the caches) in the fake's run list, unless one is."""
    if rid not in [r['id'] for r in fake.runs]:
        fake.runs = fake.runs + [run(rid, head=sha, ago=3600)]
        fake.jobs = {**fake.jobs, rid: [result_job(repo.tree(sha))]}


class Find(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        (self.dir / 'repo').mkdir()
        self.repo = Repo(self.dir / 'repo')
        self.before = git(self.repo.path, 'rev-parse', 'HEAD')   # main before the push
        self.push = self.repo.commit('src.ts', 'pushed')

    def find(self, fake=None, base='before', rev_parse=None, rustc=RUSTC, **env):
        """The lookup for this push. `base`: the commit of the newest push run that ran every job and passed (run 1,
        an hour old, added to the fake's runs); main before the push unless said otherwise, None for no such run."""
        fake = fake or Fake([])
        if base:
            add_base(fake, self.before if base == 'before' else base, self.repo)
        full = {'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main', 'SHA': self.push, 'RUN_ID': '99',
                'RUN_ATTEMPT': '1', 'CACHE_KEYS': '\n'.join(PREFIXES) + '\n', **env}
        return ftt.find(full, fake, rev_parse=rev_parse or self.repo.rev_parse, rustc=lambda: rustc)

    def test_warm_caches_skip_and_name_the_push_run_that_saved_them(self):
        found, why = self.find()
        self.assertEqual(found['id'], 1, why)
        self.assertIn("main's caches hold every key this push saves", why)
        self.assertIn(self.before[:12], why)

    def test_a_missing_entry_runs_everything(self):
        # Evicted by GitHub (main's caches share the repository's 10 GB), never saved because the push run that ran
        # every job stopped half-way (one job saved, another was cancelled), or deleted by hand: the next push saves it.
        for gone in SAVED:
            with self.subTest(gone=gone):
                found, why = self.find(Fake([], caches=[k for k in SAVED if k != gone]))
                self.assertIsNone(found)
                prefix = next(p.replace('{rustc}', RUSTC) for p in PREFIXES if gone.startswith(p.replace('{rustc}', RUSTC)))
                self.assertIn(f"main's caches have no entry for {prefix}", why)

    def test_entries_of_an_old_lockfile_or_rustc_do_not_count(self):
        old = ['fork-node-modules-v4-old', 'pnpm-full-v1-Linux-X64-old', 'vitest-modules-test-1-Linux-old-' + '1' * 40,
               'cargo-v1-Linux-X64-rustc1.89.0-ccc']
        found, why = self.find(Fake([], caches=old))
        self.assertIsNone(found)
        self.assertIn('pnpm-full-v1-Linux-X64-aaa', why)
        self.assertIn(f'cargo-v1-Linux-X64-rustc{RUSTC}-ccc', why)
        self.assertNotIn('fork-node-modules-', why)   # its key's own hash parts are counted by the cache inputs

    def test_a_new_stable_rustc_runs_everything(self):
        # No file changes when a new stable Rust is released, but the Rust job installs it and its Cargo key holds it.
        found, why = self.find(rustc='1.91.0')
        self.assertIsNone(found)
        self.assertIn('no entry for cargo-v1-Linux-X64-rustc1.91.0-ccc', why)
        found, why = self.find(rustc=None)
        self.assertIsNone(found)
        self.assertIn('the current stable rustc is unknown', why)
        # Keys without {rustc} need no rustup at all.
        keys = '\n'.join(p for p in PREFIXES if '{rustc}' not in p)
        self.assertEqual(self.find(rustc=None, CACHE_KEYS=keys)[0]['id'], 1)

    def test_main_s_cache_list_is_read_page_by_page(self):
        many = [f'vp-tasks-v1-Linux-{i:040x}' for i in range(250)]
        fake = Fake([], caches=many[:230] + SAVED + many[230:])   # the Cargo entry is on page 3
        self.assertEqual(self.find(fake)[0]['id'], 1)
        self.assertEqual(len([c for c in fake.calls if c.startswith('actions/caches?')]), 3)
        # An empty list (a new repository, every entry evicted): every key is missing.
        found, why = self.find(Fake([], caches=[]))
        self.assertIsNone(found)
        self.assertIn('fork-node-modules-', why)

    def test_a_push_that_changes_a_cache_input_runs_everything(self):
        # Only a run on main whose jobs run saves the node_modules, Vitest and Cargo caches. A push that changes what
        # a cache key hashes (lockfile, manifests, patches, toolchain versions, the keys themselves) since the newest
        # push that ran every job must run, even when an entry with the old key's prefix is there (the node_modules
        # key's toolchain parts are not in CACHE_KEYS) (#1399 state lens).
        for path in ('pnpm-lock.yaml', 'package.json', 'apps/web/package.json', 'pnpm-workspace.yaml', '.npmrc',
                     '.pnpmfile.cjs', 'patches/x@1.0.0.patch', 'native/resource-monitor/Cargo.lock',
                     '.github/actions/fork-setup-ci-deps/node-modules-key.cjs', '.github/workflows/fork-tests.yml'):
            with self.subTest(path=path):
                git(self.repo.path, 'checkout', '-q', '--detach', self.push)
                (self.repo.path / path).parent.mkdir(parents=True, exist_ok=True)
                pushed = self.repo.commit(path, 'changed')
                f = Fake([])
                found, why = self.find(f, SHA=pushed)
                self.assertIsNone(found)
                self.assertIn(f'changes a cache input ({path}) since {self.before[:12]}', why)
                self.assertFalse([c for c in f.calls if c.startswith('actions/caches?')])   # no cache list read
                # Once a push with the change ran every job (it saved the caches), the next push skips again.
                self.assertEqual(self.find(base=pushed, SHA=pushed)[0]['id'], 1)

    def test_a_cache_input_changed_by_an_earlier_merge_runs_everything(self):
        # The merge conveyor can cancel the push run of an earlier merge, so the last push's `before` is a commit
        # whose run saved nothing. The inputs are compared with the newest push that ran every job, not `before`
        # (#1399 state lens, round 2).
        main0 = self.push
        a = self.repo.commit('pnpm-lock.yaml', 'bumped')   # merge 1: its push run is cancelled
        b = self.repo.commit('src.ts', 'code')             # merge 2: its push compares with main0
        found, why = self.find(base=main0, SHA=b, BEFORE=a)
        self.assertIsNone(found)
        self.assertIn(f'changes a cache input (pnpm-lock.yaml) since {main0[:12]}', why)
        # A cancelled merge-1 run is not green, so not listed; a skip run of it has no mark: both are passed over.
        f = Fake([run(2, head=a, ago=60)], {2: [result_job('')]})
        self.assertIsNone(self.find(f, base=main0, SHA=b)[0])
        # Had merge 1's push run every job and passed, merge 2 would skip.
        self.assertEqual(self.find(base=a, SHA=b)[0]['id'], 1)

    def test_no_push_run_that_ran_every_job_runs_everything(self):
        # Empty state: no push run yet (or none that ran every job and passed) since the trigger came back.
        found, why = self.find(base=None)
        self.assertIsNone(found)
        self.assertIn('no push run among the newest green ones ran every job', why)
        # Push runs that skipped (no mark), were red, are this run, came from another repository or another workflow,
        # were no push, or have no commit: none of them saved main's caches, so none is a base.
        full = [result_job(self.repo.tree(self.before))]
        others = [(run(2, head=self.before), [result_job('')]),
                  (run(3, head=self.before, conclusion='failure'), full),
                  (run(99, head=self.before), full),
                  (run(4, head=self.before, repo='x/r'), full),
                  (run(5, head=self.before, path='.github/workflows/x.yml'), full),
                  (run(6, head=self.before, event='workflow_dispatch'), full),
                  (run(7, head=''), full),
                  (run(8, head=self.before), [result_job(self.repo.tree(self.before), step_conclusion='skipped')]),
                  (run(9, head=self.before), [result_job(self.repo.tree(self.before), conclusion='failure')])]
        fake = Fake([o for o, _ in others], {o['id']: j for o, j in others})
        self.assertIsNone(self.find(fake, base=None)[0])
        # Only the newest few push runs are read: a full one behind as many skip runs as that is not found.
        skips = [run(20 + i, head=self.before, ago=60 + i) for i in range(ftt.MAX_BASE_READS)]
        fake = Fake(skips, {x['id']: [result_job('')] for x in skips})
        self.assertIsNone(self.find(fake)[0])   # the full push run (run 1, an hour old) is older than them all
        self.assertEqual(len([c for c in fake.calls if c.startswith('actions/runs/')]), ftt.MAX_BASE_READS)
        fake = Fake(skips[1:], {x['id']: [result_job('')] for x in skips[1:]})
        self.assertEqual(self.find(fake)[0]['id'], 1)

    def test_a_base_commit_outside_the_shallow_checkout_is_fetched_trees_only(self):
        calls = []

        def rev_parse(*args):
            calls.append(args)
            if args[:2] == ('cat-file', '-e'):
                raise subprocess.CalledProcessError(1, 'git')
            return '' if args[0] == 'fetch' else self.repo.rev_parse(*args)

        self.assertEqual(self.find(rev_parse=rev_parse)[0]['id'], 1)
        self.assertIn(('fetch', '--quiet', '--no-tags', '--depth=1', '--filter=blob:none', 'origin', self.before), calls)
        # A base commit that cannot be had (gone, or the fetch failed) is a git error: find_main runs every job.
        gone = Fake([run(1, head='8' * 40, ago=3600)], {1: [result_job('9' * 40)]})
        with self.assertRaises(subprocess.CalledProcessError):
            self.find(gone)

    def test_a_re_run_of_all_jobs_runs_everything(self):
        found, why = self.find(RUN_ATTEMPT='2')
        self.assertIsNone(found)
        self.assertIn('re-run', why)

    def test_bad_inputs_run_everything(self):
        for env in ({'SHA': 'main'}, {'RUN_ID': ''}, {'SHA': '7' * 40}, {'GITHUB_REF': 'refs/tags/v1'},
                    {'CACHE_KEYS': ''}, {'CACHE_KEYS': ' \n'}):
            with self.subTest(**env):
                try:
                    found = self.find(**env)[0]
                except subprocess.CalledProcessError:
                    found = None   # find_main turns this into a full run (below)
                self.assertIsNone(found)

    def test_unreadable_answers_run_everything(self):
        class Odd(Fake):
            def get(self, path):
                return self.broken if path.startswith(self.broken_path) else super().get(path)

        for prefix, broken in (('actions/workflows/', {}), ('actions/workflows/', []), ('actions/runs/', {'jobs': 3}),
                               ('actions/caches?', {}), ('actions/caches?', {'actions_caches': [], 'total_count': '1'}),
                               ('actions/caches?', {'message': 'Not Found'})):
            with self.subTest(prefix=prefix, broken=broken):
                fake = Odd([])
                fake.broken, fake.broken_path = broken, prefix
                self.assertIsNone(self.find(fake)[0])

    def test_the_stable_rustc_is_read_from_rustup_check(self):
        def fake_run(out=None, error=None):
            def call(*a, **kw):
                if error:
                    raise error
                return subprocess.CompletedProcess(a, 0, out, '')
            return call

        host = 'stable-x86_64-unknown-linux-gnu'
        for out, want in ((f'{host} - Up to date : 1.90.0 (1159e78c4 2025-09-14)\nrustup - Up to date : 1.28.2\n',
                           '1.90.0'),
                          (f'{host} - Update available : 1.89.0 (29483883e 2025-08-04) -> 1.90.0 (1159e78c4 2025-09-14)\n',
                           '1.90.0'),
                          ('rustup - Up to date : 1.28.2\n', None),
                          (f'{host} - Up to date : 1.90.0\nstable-aarch64 - Up to date : 1.89.0\n', None),
                          (f'{host} - Up to date\n', None), ('', None), (None, None)):
            with self.subTest(out=out):
                self.assertEqual(ftt.stable_rustc(run=fake_run(out)), want)
        for error in (OSError('no rustup'), subprocess.TimeoutExpired('rustup', 1)):
            self.assertIsNone(ftt.stable_rustc(run=fake_run(error=error)))


class FindMain(unittest.TestCase):
    """The step: `warmed_by` only on a proven skip, `warm` otherwise, one summary line either way, exit 0 always."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        (self.dir / 'repo').mkdir()
        self.repo = Repo(self.dir / 'repo')
        self.before = git(self.repo.path, 'rev-parse', 'HEAD')
        self.push = self.repo.commit('b', 'pushed')
        self.out, self.sum = self.dir / 'out', self.dir / 'sum'
        self.out.write_text('')
        self.sum.write_text('')

    def main(self, fake):
        add_base(fake, self.before, self.repo)
        env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main', 'SHA': self.push, 'RUN_ID': '99',
               'RUN_ATTEMPT': '1', 'CACHE_KEYS': '\n'.join(PREFIXES),
               'GITHUB_OUTPUT': str(self.out), 'GITHUB_STEP_SUMMARY': str(self.sum)}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            return ftt.find_main(env, fake, rev_parse=self.repo.rev_parse, rustc=lambda: RUSTC)
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_warm_caches_name_the_run_in_the_outputs_and_the_summary(self):
        self.assertEqual(self.main(Fake([])), 0)
        url = f'https://github.com/{REPO}/actions/runs/1'
        self.assertEqual(self.out.read_text(), f'warmed_by=1\nwarmed_by_url={url}\n')
        self.assertIn(f'[run 1]({url})', self.sum.read_text())
        self.assertTrue(self.sum.read_text().startswith('Skipped the test jobs: '))

    def test_an_api_error_runs_everything_and_never_fails_the_step(self):
        for fail in ('actions/workflows/', 'actions/runs/', 'actions/caches'):
            with self.subTest(fail=fail):
                self.out.write_text('')
                self.sum.write_text('')
                self.assertEqual(self.main(Fake([], fail=(fail,))), 0)
                self.assertEqual(self.out.read_text(), 'warm=true\n')
                self.assertIn('Runs every job, so the caches are saved: the lookup failed (OSError', self.sum.read_text())

    def test_a_miss_turns_every_job_on(self):
        self.assertEqual(self.main(Fake([], caches=[])), 0)
        self.assertEqual(self.out.read_text(), 'warm=true\n')
        self.assertTrue(self.sum.read_text().startswith("Runs every job, so the caches are saved: main's caches have"))


def verified_job(jid=7, conclusion='success', mark='success'):
    """fork_ci_result of a push run of main, with its post-merge mark step (`Main verified`) as `mark` concluded."""
    return {'id': jid, 'name': 'fork-ci-result', 'conclusion': conclusion,
            'steps': [{'name': 'Require every job to pass', 'conclusion': 'success'},
                      {'name': 'Main verified', 'conclusion': mark},
                      {'name': 'Tested tree none', 'conclusion': 'success'}]}


class VFake(Fake):
    """Fake plus what the post-merge check reads: a merged commit's pull requests and a head's pull request runs."""

    def __init__(self, runs, jobs=None, pulls=None, pr_runs=None, fail=()):
        super().__init__(runs, jobs, fail=fail)
        self.pulls, self.pr_runs = pulls or {}, pr_runs or []

    def get(self, path):
        if any(f in path for f in self.fail):
            raise OSError(f'boom on {path}')
        m = re.fullmatch(r'commits/([0-9a-f]{40})/pulls', path)
        if m:
            self.calls.append(path)
            return self.pulls.get(m[1], [])
        if path.startswith('actions/workflows/fork-tests.yml/runs?') and 'event=pull_request' in path:
            self.calls.append(path)
            assert 'status=success' in path, path
            head = urllib.parse.parse_qs(path.split('?', 1)[1])['head_sha'][0]
            return {'workflow_runs': [r for r in self.pr_runs if r['head_sha'] == head]}
        return super().get(path)


class Verify(unittest.TestCase):
    """The post-merge check of a push to main (#862 S5): the tests of the change since the newest verified main
    commit (L), nothing when the merged pull request's green run tested exactly this tree, everything when L is
    unclear. History: O (verified) - A (adds a test of x.ts) - B (the push: changes x.ts, its pull request tested on
    O), the #2268 case."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        (self.dir / 'repo').mkdir()
        self.repo = Repo(self.dir / 'repo')
        self.repo.commit('x.ts', 'export const x = 1\n')
        self.o = self.repo.rev_parse('rev-parse', 'HEAD')
        self.a = self.repo.commit('x.test.ts', 'import { x } from "./x"\n')
        self.b = self.repo.commit('x.ts', 'export const x = 2\n')

    def verify(self, fake, sha=None, **env):
        full = {'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main', 'SHA': sha or self.b, 'RUN_ID': '99',
                'RUN_ATTEMPT': '1', **env}
        return ftt.verify(full, fake, rev_parse=self.repo.rev_parse)

    def merged(self, fake, tested, sha=None, number=5, conclusion='success'):
        """`sha` (B) is pull request #number's squash merge, and its head's green run has a `Tested main commit
        <tested>` step that ended `conclusion`."""
        sha = sha or self.b
        head = 'e' * 40
        fake.pulls[sha] = [{'number': number, 'merge_commit_sha': sha, 'merged_at': STAMP(60), 'head': {'sha': head}}]
        fake.pr_runs.append({**run(50, event='pull_request', head=head, ago=1200)})
        job = result_job(None)
        job['steps'].insert(1, {'name': f'Tested main commit {tested}', 'conclusion': conclusion})
        fake.jobs[50] = [job]
        return fake

    def test_a_merge_tested_on_an_older_main_runs_the_tests_of_every_change_since_the_verified_commit(self):
        # #2268: A (verified, or its run never ran) added a test of x.ts; B changed x.ts and was tested on O. B's
        # range starts at the newest verified commit, so the test A added is picked by the change to x.ts.
        for label, runs, since, paths in [
                ('A verified', [run(2, head=self.a, ago=300), run(1, head=self.o, ago=900)], self.a, ['x.ts']),
                ("A's run replaced by B's (only O verified)", [run(1, head=self.o, ago=900)], self.o,
                 ['x.test.ts', 'x.ts'])]:
            with self.subTest(label):
                fake = self.merged(VFake(runs, jobs={1: [verified_job()], 2: [verified_job()]}), tested=self.o)
                got = self.verify(fake)
                self.assertEqual((got['mode'], got['since'], got['paths']), ('since', since, paths), got['why'])

    def test_a_merge_its_pull_request_tested_on_the_verified_parent_runs_nothing(self):
        got = self.verify(self.merged(VFake([run(2, head=self.a)], jobs={2: [verified_job()]}), tested=self.a))
        self.assertEqual((got['mode'], got['since']), ('nothing', self.a), got['why'])
        self.assertIn('#5', got['why'])
        # That run tested another main commit, or none, or its step did not pass: the change since A is tested.
        for tested, conclusion in ((self.o, 'success'), ('none', 'success'), (self.a, 'skipped')):
            with self.subTest(tested=tested, conclusion=conclusion):
                fake = self.merged(VFake([run(2, head=self.a)], jobs={2: [verified_job()]}), tested=tested,
                                   conclusion=conclusion)
                self.assertEqual(self.verify(fake)['mode'], 'since')

    def test_a_cache_miss_runs_everything(self):
        # The `warm` step said main's caches miss an entry: this run must run and save everything, never only some.
        fake = self.merged(VFake([run(2, head=self.a)], jobs={2: [verified_job()]}), tested=self.a)
        got = self.verify(fake, CACHE_MISS='true')
        self.assertEqual(got['mode'], 'all', got)
        self.assertIn("main's caches miss an entry", got['why'])

    def test_a_verified_commit_off_the_first_parent_line_runs_everything(self):
        side = git(self.repo.path, 'commit-tree', '-p', self.o, '-m', 'side', f'{self.o}^{{tree}}')
        fake = self.merged(VFake([run(2, head=side)], jobs={2: [verified_job()]}), tested=self.a)
        got = self.verify(fake)
        self.assertEqual(got['mode'], 'all', got)
        self.assertIn("not on main's first-parent line", got['why'])

    def test_no_verified_green_push_run_runs_everything(self):
        # Empty state (the first push after this lands: no run has the mark), and runs whose mark did not pass.
        for jobs in ({}, {2: [result_job(None)]}, {2: [verified_job(mark='skipped')]},
                     {2: [verified_job(conclusion='failure')]}):
            with self.subTest(jobs=jobs):
                got = self.verify(VFake([run(2, head=self.a)], jobs=jobs))
                self.assertEqual(got['mode'], 'all', got)
                self.assertIn('no verified push run', got['why'])

    def test_a_range_over_the_file_limit_runs_everything(self):
        fake = VFake([run(1, head=self.o)], jobs={1: [verified_job()]})
        old = ftt.MAX_RANGE_FILES
        ftt.MAX_RANGE_FILES = 1
        self.addCleanup(setattr, ftt, 'MAX_RANGE_FILES', old)
        got = self.verify(fake)
        self.assertEqual(got['mode'], 'all', got)
        self.assertIn('2 files', got['why'])

    def test_a_tree_equal_to_the_verified_one_runs_nothing(self):
        # A re-run of a verified push run, and a revert back to the verified tree: nothing new to test.
        fake = VFake([run(2, head=self.b)], jobs={2: [verified_job()]})
        self.assertEqual(self.verify(fake)['mode'], 'nothing')
        self.repo.commit('y.ts', 'y\n')
        git(self.repo.path, 'rm', '-q', 'y.ts')
        git(self.repo.path, 'commit', '-q', '-m', 'revert y')
        revert = self.repo.rev_parse('rev-parse', 'HEAD')   # the same files as B
        self.assertEqual(self.verify(fake, sha=revert)['mode'], 'nothing')

    def test_the_step_writes_its_answer_and_fails_closed(self):
        out, summ, paths = self.dir / 'out', self.dir / 'sum', self.dir / 'paths'
        env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main', 'SHA': self.b, 'RUN_ID': '99',
               'GITHUB_OUTPUT': str(out), 'GITHUB_STEP_SUMMARY': str(summ), 'PATHS_FILE': str(paths)}
        cases = [('since', VFake([run(2, head=self.a)], jobs={2: [verified_job()]}),
                  f'mode=since\nsince={self.a}\n'),
                 ('an API error', VFake([run(2, head=self.a)], fail=('actions/runs/',)), 'mode=all\n')]
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])
        for label, fake, want in cases:
            with self.subTest(label):
                out.write_text('')
                summ.write_text('')
                self.assertEqual(ftt.verify_main(env, fake, rev_parse=self.repo.rev_parse), 0)
                self.assertEqual(out.read_text(), want)
                self.assertTrue(summ.read_text().startswith('Post-merge check: '), summ.read_text())
        self.assertIn('the lookup failed (OSError', summ.read_text())
        self.assertEqual(paths.read_text(), 'x.ts\0')   # ci-changes' form, which the tooling step reads


GATES = {'sha': '', 'typecheck': 'true', 'build': 'true', 'desktop_launch': 'true', 'test': 'true',
         'test_packages': '', 'test_web': 'true', 'test_server': 'true', 'rust': 'true', 'release_smoke': 'true',
         'mobile_native': 'false', 'fork_only': 'false', 'runners': '', 'fleet_mode': '', 'fleet_attempt': '',
         'fleet_watch': 'false', 'tested_main': '', 'probe_seconds': '40', 'tested_tree': 'a' * 40, 'warmed_by': '',
         'warmed_by_url': '', 'cache_source': '', 'split': 'plan', 'tooling': 'all', 'tooling_tests': 'true',
         'secret_tests': 'true', 'tier': 'full'}
SUITE = ['workflows', 'tooling_tests', 'lint', 'build', 'test', 'test_web', 'test_server']
# Fork tests' red-main jobs (#862 S6): after fork_ci_result on a push of main, never part of a suite.
MAIN_RED = {'main_red', 'main_red_issue'}


def needs(gates=None, **results):
    """toJSON(needs) of a green release-mode run (a merge train): every test job passed, secrets and macOS skipped."""
    n = {'changes': {'result': 'success', 'outputs': {**GATES, **(gates or {})}},
         'outside_pr': {'result': 'skipped', 'outputs': {}}, 'fleet_watch': {'result': 'skipped', 'outputs': {}},
         'secrets': {'result': 'skipped', 'outputs': {}},
         'check_record': {'result': 'success', 'outputs': {}}, 'timings': {'result': 'success', 'outputs': {}},
         'mobile_native_static_analysis': {'result': 'skipped', 'outputs': {}},
         **{j: {'result': 'success', 'outputs': {}} for j in SUITE}}
    for k, v in results.items():
        n[k] = {'result': v, 'outputs': {}}
    return n


class Mark(unittest.TestCase):
    """fork_ci_result's `Full suite` step, as Actions runs it, and the step name it feeds."""

    def run_step(self, results):
        with tempfile.TemporaryDirectory() as tmp:
            out, summ = pathlib.Path(tmp, 'out'), pathlib.Path(tmp, 'sum')
            out.write_text('')
            summ.write_text('')
            r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c',
                                step('fork_ci_result', 'Full suite')['run']],
                               env={**BASE_ENV, 'RESULTS': json.dumps(results), 'GITHUB_OUTPUT': str(out),
                                    'GITHUB_STEP_SUMMARY': str(summ)}, capture_output=True, text=True, cwd=tmp)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return dict(line.split('=', 1) for line in out.read_text().splitlines())['mark'], summ.read_text()

    def test_a_green_full_suite_is_marked_with_its_tree(self):
        mark, summ = self.run_step(needs())
        self.assertEqual(mark, f'{"a" * 40} full suite')
        self.assertIn(mark, summ)
        mark, _ = self.run_step(needs(mobile_native_static_analysis='success', secrets='success'))
        self.assertEqual(mark, f'{"a" * 40} full suite + macOS lint')

    def test_the_mark_makes_a_step_name_the_lookup_reads(self):
        name = wf()['jobs']['fork_ci_result']['steps'][-1]['name']
        self.assertEqual(name, "Tested tree ${{ steps.suite.outputs.mark || 'none' }}")
        for results in (needs(), needs(mobile_native_static_analysis='success')):
            mark, _ = self.run_step(results)
            m = ftt.STEP.fullmatch(name.replace("${{ steps.suite.outputs.mark || 'none' }}", mark))
            self.assertTrue(m)
            self.assertEqual(m[1], 'a' * 40)
        self.assertFalse(ftt.STEP.fullmatch(name.replace("${{ steps.suite.outputs.mark || 'none' }}", 'none')))

    def test_anything_less_than_a_full_suite_is_not_marked(self):
        cases = {
            'a gate off': needs({'test_server': 'false'}),
            'some packages only': needs({'test_packages': '@t3tools/contracts'}),
            'some tooling tests only': needs({'tooling': '[".github/scripts/fork-ci-plan.test.py"]'}),
            'a skipping push': needs({'warmed_by': '10'}, **{j: 'skipped' for j in SUITE}),
            'a skipping push, jobs green': needs({'warmed_by': '10'}),
            'tree unknown': needs({'tested_tree': ''}),
            'a new changes output': needs({'test_tooling': 'some'}),
            'no split plan': needs({'split': ''}),
            'missing split job': {k: v for k, v in needs().items() if k != 'workflows'},
            'a test job skipped': needs(tooling_tests='skipped'),
            'a test job failed': needs(test_web='failure'),
            'a test job missing': {k: v for k, v in needs().items() if k != 'lint'} | {},
            'changes failed': needs() | {'changes': {'result': 'failure', 'outputs': {}}},
            'no results': None,
        }
        for what, results in cases.items():
            with self.subTest(what):
                if what == 'a test job missing':
                    # A job the step does not know as a test job is still required: lint gone means it was not run.
                    results = needs(lint='skipped')
                self.assertEqual(self.run_step(results)[0], '')


@unittest.skipUnless(shutil.which('jq'), 'needs jq (CI has it)')
class PassRule(unittest.TestCase):
    """fork_ci_result's `Require every job to pass` for a push that skipped its test jobs."""

    def run_step(self, results, release='false', push='false'):
        with tempfile.TemporaryDirectory() as tmp:
            summ = pathlib.Path(tmp, 'sum')
            r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c',
                                step('fork_ci_result', 'Require every job to pass')['run']],
                               env={**BASE_ENV, 'RESULTS': json.dumps(results), 'RELEASE_RUN': release,
                                    'PUSH_RUN': push, 'OUTSIDE_PR': 'false', 'GITHUB_STEP_SUMMARY': str(summ)},
                               capture_output=True, text=True, cwd=tmp)
            return r.returncode, summ.read_text() if summ.exists() else ''

    def skipping_push(self, **results):
        return needs({'warmed_by': '10', 'warmed_by_url': 'https://example.invalid/runs/10'},
                     **({j: 'skipped' for j in SUITE} | results))

    def test_a_skipping_push_passes_and_names_the_run(self):
        code, summ = self.run_step(self.skipping_push(), push='true')
        self.assertEqual(code, 0, summ)
        self.assertIn("main's caches already saved by run 10", summ)
        self.assertIn('[run 10](https://example.invalid/runs/10)', summ)

    def test_a_push_needs_no_secret_scan_job_and_still_needs_fork_checks(self):
        # Fork secret scan scans every push to main on its own run (Fork CI release follows it), so a push run of
        # this workflow skips its secrets job, warm or not; a pull request's or a dispatch's skipped scan still fails.
        for push in ('true', 'false'):
            with self.subTest(push=push):
                code, summ = self.run_step(needs(secrets='skipped'), push=push)
                self.assertEqual(code == 0, push == 'true', summ)
        self.assertNotEqual(self.run_step(needs(secrets='failure'), push='true')[0], 0)
        self.assertEqual(self.jobs_if('secrets').count("github.event_name != 'push'"), 1)
        # fork-checks is a step of this job (#1390): only the pull request guard and the owner's light pull request
        # (its fork-checks run at night since owner 12-18) skip it, never warm caches.
        guard = ("${{ (github.repository_id == '1455037189' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository)) && "
                 "(needs.changes.outputs.light != 'true') }}")
        self.assertEqual(step('fork_ci_result', 'Require fork-checks to pass on the head commit')['if'], guard)

    def jobs_if(self, job):
        return str(wf()['jobs'][job].get('if', ''))

    def test_a_skipping_push_fails_on_a_job_that_ran_and_failed(self):
        self.assertNotEqual(self.run_step(self.skipping_push(test='failure'), push='true')[0], 0)

    def test_without_warmed_by_a_skipped_test_job_still_fails(self):
        self.assertNotEqual(self.run_step(needs(secrets='success', tooling_tests='skipped'))[0], 0)
        self.assertEqual(self.run_step(needs(secrets='success'))[0], 0)


class Wiring(unittest.TestCase):
    def setUp(self):
        self.w = wf()
        self.jobs = self.w['jobs']

    def test_a_push_to_main_starts_a_run_and_only_it_looks_for_warm_caches(self):
        on = self.w.get('on', self.w.get(True))
        self.assertEqual(on['push'], {'branches': ['main']})
        self.assertNotIn('schedule', on)
        s = step('changes', 'Main caches warm')
        self.assertEqual(s['id'], 'warm')
        self.assertEqual(s['if'], "inputs.ref == '' && github.event_name == 'push' && "
                                  "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)")
        self.assertIn('fork-tested-tree.py find', s['run'])
        self.assertIn('|| echo "warm=true"', s['run'])   # never fails the step: a failed lookup is a full run
        sparse = step('changes', 'Checkout')['with']['sparse-checkout'].split()
        # The script, and every file the CACHE_KEYS hashFiles read (a file not checked out hashes to '').
        for path in ('/.github/scripts/fork-tested-tree.py', '/pnpm-lock.yaml', '/pnpm-workspace.yaml', '/package.json',
                     '/native/*/Cargo.lock'):
            self.assertIn(path, sparse)
        self.assertEqual(self.jobs['changes']['permissions'].get('actions'), 'read')
        # Jobs skip only when the post-merge check has nothing to test either (#862 S5; fork-contracts main-verify).
        self.assertEqual(self.jobs['changes']['outputs']['warmed_by'],
                         "${{ steps.verify.outputs.mode == 'nothing' && steps.warm.outputs.warmed_by || '' }}")
        # Direct cache-source marker: exported even when verify runs changed tests, never used to select or skip jobs.
        self.assertEqual(self.jobs['changes']['outputs']['cache_source'],
                         "${{ steps.verify.outputs.mode != 'all' && steps.warm.outputs.warmed_by || '' }}")
        for jname, job in self.jobs.items():
            if jname != 'fork_ci_result':
                self.assertNotIn('needs.changes.outputs.cache_source', json.dumps(job), jname)
        src_step = step('fork_ci_result', "Cache source ${{ needs.changes.outputs.cache_source || 'none' }}")
        self.assertEqual(src_step.get('if'), "needs.changes.outputs.cache_source != ''")
        self.assertNotIn('continue-on-error', src_step)
        rnames = [x.get('name') for x in self.jobs['fork_ci_result']['steps']]
        self.assertLess(rnames.index('Main verified'), rnames.index(src_step['name']))
        self.assertLess(rnames.index(src_step['name']), rnames.index('Tested main'))
        self.assertEqual(step('changes', 'Main verify')['env'].get('SHADOW_WARMED_BY'),
                         '${{ steps.warm.outputs.shadow_warmed_by }}')
        # The cache inputs are compared with the newest full push run's commit, not `before` (#1399 round 2); the
        # lookup fetches that commit itself, with the checkout's credentials.
        self.assertNotIn('BEFORE', s['env'])
        self.assertNotEqual(step('changes', 'Checkout')['with'].get('persist-credentials', True), False)

    def test_a_miss_turns_every_gate_on_and_runs_github_hosted(self):
        names = [x.get('name') for x in self.jobs['changes']['steps']]
        self.assertLess(names.index('Main caches warm'), names.index('Release run checks everything'))
        self.assertEqual(step('changes', 'Release run checks everything')['if'],
                         "inputs.ref != '' && steps.resolve.outputs.pr != 'true' || steps.warm.outputs.warm == 'true' "
                         "|| steps.verify.outputs.mode == 'all'")
        # Only a GitHub-hosted job saves a cache (fork-ci-cache-keys.cjs hostedSaves): a push never routes.
        self.assertEqual(step('changes', 'Route')['if'], "inputs.ref == '' && github.event_name != 'push'")

    def test_cache_keys_are_the_prefixes_of_the_keys_the_save_steps_write(self):
        # One source: each CACHE_KEYS line, with the first shard and the step outputs filled in as a push to main
        # fills them, is the start of a key a step saves; and every Vitest and Cargo save is covered.
        texts = WORKFLOW.read_text() + (ROOT / '.github/actions/fork-setup-ci-deps/action.yml').read_text()
        saved = set(re.findall(r'^\s+key: (.+?)\s*$', texts, re.M))
        fill = {'${{ matrix.shard }}': '1', '${{ steps.rustc.outputs.version }}': '{rustc}',
                '${{ steps.pnpm_store.outputs.namespace }}': 'full'}

        def filled(key):
            for k, v in fill.items():
                key = key.replace(k, v)
            return key

        keys = [filled(k) for k in saved]
        prefixes = step('changes', 'Main caches warm')['env']['CACHE_KEYS'].splitlines()
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                self.assertTrue(any(k.startswith(prefix) for k in keys) or prefix == 'fork-node-modules-', keys)
        for family in ('vitest-modules-test-', 'vitest-modules-web-', 'vitest-modules-server-', 'cargo-', 'pnpm-full-'):
            self.assertTrue(any(p.startswith(family) for p in prefixes), family)
        self.assertIn('fork-node-modules-', (ROOT / '.github/actions/fork-setup-ci-deps/node-modules-key.cjs').read_text())

    def test_every_file_a_cache_key_hashes_is_a_cache_input(self):
        # One source: the files the cache keys of fork-tests.yml and fork-setup-ci-deps hash, and the files
        # node-modules-key.cjs hashes, are each a path the lookup treats as a cache input (a push that changes one
        # never skips). node_modules/... paths come from the lockfile; the key strings live in the files themselves.
        texts = [WORKFLOW.read_text(), (ROOT / '.github/actions/fork-setup-ci-deps/action.yml').read_text()]
        hashed = set()
        for text in texts:
            for line in text.splitlines():
                if re.match(r'\s*(key|restore-keys):', line) or line.strip().startswith(('pnpm-', 'vp-', 'vitest-', 'cargo-')):
                    for args in re.findall(r"hashFiles\(([^)]*)\)", line):
                        hashed |= set(re.findall(r"'([^']+)'", args))
        self.assertIn('pnpm-lock.yaml', hashed)
        self.assertIn('native/*/Cargo.lock', hashed)
        key_js = (ROOT / '.github/actions/fork-setup-ci-deps/node-modules-key.cjs').read_text()
        for name in ('INPUTS', 'OWN_FILES'):
            block = re.search(rf'^const {name} = \[(.*?)\];', key_js, re.M | re.S)[1]
            files = re.findall(r'"([^"]+)"', block)
            self.assertTrue(files, name)
            hashed |= {f if name == 'INPUTS' else f'.github/actions/fork-setup-ci-deps/{f}' for f in files}
        hashed |= {'apps/web/package.json', 'patches/x.patch',   # workspace manifests and patch files (the key script)
                   '.github/workflows/fork-tests.yml'}            # the key strings and the Vitest/Cargo key versions
        for path in sorted(hashed):
            if path.startswith('node_modules/'):
                continue
            with self.subTest(path=path):
                self.assertTrue(ftt.CACHE_INPUT.search(path.replace('*', 'x')), path)
        for path in ('apps/web/src/x.ts', 'docs/a.md', '.github/scripts/fork-tested-tree.py', 'README.md'):
            self.assertFalse(ftt.CACHE_INPUT.search(path), path)

    def test_every_test_job_skips_on_warm_caches_and_the_rest_do_not(self):
        clause = "!needs.changes.outputs.warmed_by)"   # the last term of the job's one condition group
        skipping = {k for k, j in self.jobs.items() if clause in str(j.get('if', ''))}
        self.assertEqual(skipping, set(SUITE) | {'mobile_native_static_analysis'})
        for k in skipping:
            self.assertIn('changes', [self.jobs[k]['needs']] if isinstance(self.jobs[k]['needs'], str)
                          else self.jobs[k]['needs'])
        # The jobs a full suite need not pass are exactly the ones that never skip for warm caches, plus the macOS
        # lint (judged by its result) and fleet_watch (off when `route` did not run). check_record and timings (a
        # split release run's timing refresh, after every shard passed) test nothing.
        never = set(self.jobs) - skipping - {'changes', 'fork_ci_result', 'fork_full_result'} - MAIN_RED
        self.assertEqual(never, {'outside_pr', 'fleet_watch', 'secrets', 'check_record', 'timings'})

    def test_the_full_suite_step_knows_every_changes_output(self):
        src = step('fork_ci_result', 'Full suite')['run']
        known = set()
        for name in ('FULL', 'NOT_SCOPE'):
            m = re.search(rf'^{name} = (\{{.*?\}})$', src, re.M | re.S)
            known |= set(eval(re.sub(r'\s+', ' ', m[1])))
        self.assertEqual(known, set(self.jobs['changes']['outputs']))
        m = re.search(r'^NOT_SUITE = (\{.*?\})$', src, re.M | re.S)
        self.assertEqual(eval(m[1]), {'outside_pr', 'fleet_watch', 'secrets', 'mobile_native_static_analysis',
                                      'check_record', 'timings'})
        # fork_full_result follows fork_ci_result (#1858), and so do the red-main jobs (#862 S6): not in its `needs`.
        self.assertEqual(set(self.jobs) - eval(m[1]) - {'changes', 'fork_ci_result', 'fork_full_result'} - MAIN_RED,
                         set(SUITE))

    def test_the_mark_steps_end_the_result_job_and_run_only_after_every_check(self):
        steps = self.jobs['fork_ci_result']['steps']
        self.assertEqual([s['name'] for s in steps[-3:]][:2], ['Tested main', 'Full suite'])
        for s in steps[-2:]:
            self.assertNotIn('if', s)
        for name in ('Download the fork test records', 'Require a record of every listed fork test'):
            self.assertEqual(step('fork_ci_result', name)['if'], '${{ !needs.changes.outputs.warmed_by }}')
        self.assertEqual(self.jobs['fork_ci_result']['name'], ftt.RESULT_JOB)

    def test_the_nightly_audit_runs_the_full_suite_on_main_and_no_timer_does(self):
        d = yaml.safe_load(FULL.read_text())
        self.assertEqual(d.get('on', d.get(True)), {'workflow_dispatch': None})
        job = d['jobs']['tests']
        self.assertEqual(job['uses'], './.github/workflows/fork-tests.yml')
        # release mode (every job, never a skip) of exactly the commit it runs on, where its checks land
        self.assertEqual(job['with'], {'ref': '${{ github.sha }}'})
        self.assertNotIn('needs', job)
        self.assertEqual(d['jobs']['fork_checks']['uses'], './.github/workflows/fork-checks.yml')
        suites = json.loads(AUDIT.read_text())['suites']
        self.assertIn({'workflow': FULL.name}, suites)
        # No workflow of the fork starts on a timer any more for the tests: the old daily file is gone.
        self.assertFalse((ROOT / '.github/workflows/fork-tests-daily.yml').exists())

    def test_a_push_s_test_jobs_fetch_back_to_the_oldest_verified_commit_the_lookup_accepts(self):
        # vitest --changed=L needs L and the commits to it (its merge base); `verify` takes L only that close.
        for k in ('test', 'test_web', 'test_server'):
            depth = step(k, 'Checkout')['with']['fetch-depth']
            self.assertEqual(depth, f"${{{{ github.event_name == 'push' && {ftt.MAX_RANGE_COMMITS + 1} || 2 }}}}", k)

    def test_the_caches_only_a_push_saves_are_saved_by_a_push_to_main(self):
        # A push to main whose caches miss runs every job (the `warm` step), so these saves name push (and, for a
        # pull request's own Vitest entries, pull_request) and no timer: a night run never stands in for a push.
        # Other cache families have separate save rules in fork-ci-cache-keys.test.cjs.
        saves = [(k, x) for k, j in self.jobs.items() for x in j.get('steps') or []
                 if x.get('name') in ('Save Cargo cache', 'Save Vitest module cache')]
        self.assertEqual(sorted(x['name'] for _, x in saves), ['Save Cargo cache'] + ['Save Vitest module cache'] * 3)
        for k, x in saves:
            with self.subTest(job=k, step=x['name']):
                self.assertTrue(str(x.get('uses', '')).startswith('actions/cache/save@'))
                self.assertIn("github.event_name == 'push'", x['if'])
                if x['name'] == 'Save Vitest module cache':   # never a post-merge run's that ran changed files only
                    self.assertIn("github.event_name == 'push' && needs.changes.outputs.vitest_changed == ''", x['if'])
                self.assertNotIn('schedule', x['if'])
        cargo = step('lint', 'Save Cargo cache')
        self.assertIn("steps.cargo.outputs.cache-hit != 'true'", cargo['if'])
        self.assertEqual(cargo['with']['key'], '${{ steps.cargo.outputs.cache-primary-key }}')
        # The keys allow it: a Vitest entry is per commit and pull requests restore by prefix; the Cargo key is exact
        # and holds rustc, so a new stable rustc is a miss the next push saves.
        for k in ('test', 'test_web', 'test_server'):
            restore = step(k, 'Restore Vitest module cache')
            save = [x for j, x in saves if j == k]
            self.assertEqual(len(save), 1, k)
            self.assertTrue(save[0]['with']['key'].startswith(restore['with']['restore-keys']), k)
            self.assertTrue(save[0]['with']['key'].endswith('-${{ github.sha }}'), k)
        self.assertIn('rustc${{ steps.rustc.outputs.version }}', step('lint', 'Restore Cargo cache')['with']['key'])


class CacheSourceShadow(unittest.TestCase):
    """Log-only direct source run ID revalidation: compares with today's lookup without changing which jobs run."""

    def setUp(self):
        self.env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main', 'SHA': 'e' * 40, 'RUN_ID': '22',
                    'RUN_ATTEMPT': '1', 'CACHE_KEYS': '\n'.join(PREFIXES)}

    def scenario(self, case):
        runs = [run(i, ago=i * 60) for i in range(1, 7)]
        jobs = {i: [result_job(None)] for i in range(1, 7)}
        jobs[5] = [result_job('a' * 40)]
        mark = {'name': 'Cache source 5', 'conclusion': 'success'}
        jobs[1][0]['steps'].append(mark)
        kw, env, rustc_v = {}, dict(self.env), RUSTC
        if case == 'valid_top4':
            runs = runs[:4]
            jobs[3] = [result_job('a' * 40)]
            mark['name'] = 'Cache source 3'
        elif case == 'unlisted':
            runs.pop(4)
        elif case == 'self':
            mark['name'] = 'Cache source 22'
        elif case == 'red':
            runs[4]['conclusion'] = 'failure'
        elif case == 'rerun_target':
            jobs[5][0]['conclusion'] = 'failure'
        elif case == 'foreign':
            runs[4]['head_repository']['full_name'] = 'x/y'
        elif case == 'wrong_event':
            runs[4]['event'] = 'pull_request'
        elif case == 'wrong_workflow':
            runs[4]['path'] = '.github/workflows/other.yml'
        elif case == 'ambiguous':
            jobs[1][0]['steps'].append(dict(mark))
        elif case == 'partial':
            jobs[5][0]['steps'][-1]['conclusion'] = 'skipped'
        elif case == 'chain':
            jobs[5] = [result_job(None)]
            jobs[5][0]['steps'].append({'name': 'Cache source 6', 'conclusion': 'success'})
            jobs[6] = [result_job('b' * 40)]
        elif case == 'evicted':
            kw['caches'] = SAVED[1:]
        elif case == 'malformed':
            mark['name'] = 'Cache source 5.0'
        elif case == 'malformed_none':
            mark['name'] = 'Cache source none'
        elif case == 'skipped_none':
            mark['name'] = 'Cache source none'
            mark['conclusion'] = 'skipped'
        elif case == 'empty':
            runs = []
        elif case == 'old':
            jobs[1][0]['steps'].pop()
        elif case == 'regular':
            jobs[3] = [result_job('b' * 40)]
            jobs[1][0]['steps'].pop()
        elif case == 'bad_marker':
            mark['conclusion'] = 'failure'
        elif case == 'duplicate':
            jobs[5] = jobs[5] * 2
        elif case == 'broken':
            kw['fail'] = ('actions/runs/5/jobs',)
        elif case == 'broken_preserves_warm':
            jobs[3] = [result_job('b' * 40)]
            kw['fail'] = ('actions/runs/5/jobs',)
        elif case == 'broken_caches':
            kw['fail'] = ('actions/caches',)
        elif case == 'changed_fallback':
            runs[2]['head_sha'] = '2' * 40
            jobs[3] = [result_job('b' * 40)]
        elif case == 'force':
            env['RUN_ATTEMPT'] = '2'
        elif case == 'rust':
            rustc_v = None
        fake = Fake(runs, jobs, **kw)
        diffs = []

        def fake_git(*args):
            if args[0] == 'diff':
                diffs.append(args[-2])
                if case.startswith('changed') and args[-2] == '1' * 40:
                    return 'pnpm-lock.yaml'
            return ''

        cur_run, cur_why, shadow = ftt.evaluate(env, fake, rev_parse=fake_git, rustc=lambda: rustc_v)
        return cur_run, cur_why, shadow, fake, diffs

    def test_every_edge_case_preserves_today_and_bounds_shadow_reads(self):
        # (case, cur_id, shadow_id, shadow_why, differ, hint_status, caches)
        cases = [
            ('valid', None, 5, 'warm_hint', True, 'valid', 'present'),
            ('valid_top4', 3, 3, 'warm_hint', False, 'valid', 'present'),
            ('unlisted', None, None, 'no_full_in_top4', False, 'ineligible', 'unchecked'),
            ('self', None, None, 'no_full_in_top4', False, 'ineligible', 'unchecked'),
            ('red', None, None, 'no_full_in_top4', False, 'ineligible', 'unchecked'),
            ('rerun_target', None, None, 'no_full_in_top4', False, 'not_full', 'unchecked'),
            ('foreign', None, None, 'no_full_in_top4', False, 'ineligible', 'unchecked'),
            ('wrong_event', None, None, 'no_full_in_top4', False, 'ineligible', 'unchecked'),
            ('wrong_workflow', None, None, 'no_full_in_top4', False, 'ineligible', 'unchecked'),
            ('ambiguous', None, None, 'no_full_in_top4', False, 'ambiguous', 'unchecked'),
            ('partial', None, None, 'no_full_in_top4', False, 'not_full', 'unchecked'),
            ('chain', None, None, 'no_full_in_top4', False, 'not_full', 'unchecked'),
            ('evicted', None, None, 'cache_miss', False, 'valid', 'missing'),
            ('malformed', None, None, 'no_full_in_top4', False, 'malformed', 'unchecked'),
            ('malformed_none', None, None, 'no_full_in_top4', False, 'malformed', 'unchecked'),
            ('skipped_none', None, None, 'no_full_in_top4', False, 'none', 'unchecked'),
            ('empty', None, None, 'no_full_in_top4', False, 'not_needed', 'unchecked'),
            ('old', None, None, 'no_full_in_top4', False, 'none', 'unchecked'),
            ('regular', 3, 3, 'warm_top4', False, 'none', 'present'),
            ('bad_marker', None, None, 'no_full_in_top4', False, 'bad_marker', 'unchecked'),
            ('duplicate', None, None, 'no_full_in_top4', False, 'not_full', 'unchecked'),
            ('broken', None, None, 'error', False, 'error', 'unchecked'),
            ('broken_preserves_warm', 3, None, 'error', True, 'error', 'unchecked'),
            ('broken_caches', None, None, 'error', False, 'valid', 'unchecked'),
            ('changed', None, None, 'no_full_in_top4', False, 'changed_input', 'unchecked'),
            ('changed_fallback', 3, 3, 'warm_top4', False, 'changed_input', 'present'),
            ('force', None, None, 'rerun', False, 'not_needed', 'unchecked'),
            ('rust', None, None, 'rustc_unknown', False, 'valid', 'unchecked'),
        ]
        for case, cur_id, shadow_id, shadow_why, differ, hint_status, caches in cases:
            with self.subTest(case=case):
                cur_run, _, shadow, fake, diffs = self.scenario(case)
                self.assertEqual(cur_run['id'] if cur_run else None, cur_id, shadow)
                self.assertEqual(shadow['shadow_run'], shadow_id, shadow)
                self.assertEqual(shadow['shadow_why'], shadow_why, shadow)
                self.assertEqual(shadow['differ'], differ, shadow)
                self.assertEqual(shadow['hint_status'], hint_status, shadow)
                self.assertEqual(shadow['caches'], caches, shadow)
                self.assertLessEqual(shadow['shadow_jobs_api'], ftt.MAX_BASE_READS + 1, shadow)
                # Each candidate commit is diffed at most once per invocation.
                self.assertEqual(len(diffs), len(set(diffs)), diffs)
                if case == 'force':
                    self.assertEqual(fake.calls, [])
                if case == 'valid':
                    self.assertEqual((shadow['cur_jobs_api'], shadow['shadow_jobs_api'], shadow['extra_api']), (4, 2, 2))
                if case == 'valid_top4':
                    self.assertEqual((shadow['cur_jobs_api'], shadow['shadow_jobs_api'], shadow['extra_api']), (3, 2, 0))

    def test_find_main_logs_shadow_without_changing_outputs_or_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, summ = pathlib.Path(tmp, 'out'), pathlib.Path(tmp, 'sum')
            runs = [run(i, ago=i * 60) for i in range(1, 7)]
            jobs = {i: [result_job(None)] for i in range(1, 7)}
            jobs[5] = [result_job('a' * 40)]
            jobs[1][0]['steps'].append({'name': 'Cache source 5', 'conclusion': 'success'})
            env = {**self.env, 'GITHUB_OUTPUT': str(out), 'GITHUB_STEP_SUMMARY': str(summ)}
            old = {k: os.environ.get(k) for k in ('GITHUB_OUTPUT', 'GITHUB_STEP_SUMMARY')}
            os.environ.update({'GITHUB_OUTPUT': str(out), 'GITHUB_STEP_SUMMARY': str(summ)})
            try:
                # Rank-5 valid hint: today STILL refreshes (`warm=true`), never emits `warmed_by`.
                out.write_text('')
                summ.write_text('')
                self.assertEqual(ftt.find_main(env, Fake(runs, jobs), rev_parse=lambda *a: '', rustc=lambda: RUSTC), 0)
                self.assertEqual(out.read_text(), 'warm=true\nshadow_warmed_by=5\n')
                self.assertIn('Cache source shadow: current=refresh current_run=none current_why=no_full_in_top4 '
                              'shadow=warm shadow_run=5 shadow_why=warm_hint differ=yes hint=5 hint_status=valid '
                              'caches=present api_jobs=4->2 extra_api=2', summ.read_text())

                # API error on hinted rank-5 run when rank 3 is warm: today STILL skips via run 3.
                out.write_text('')
                summ.write_text('')
                jobs_warm = {**jobs, 3: [result_job('b' * 40)]}
                self.assertEqual(ftt.find_main(env, Fake(runs, jobs_warm, fail=('actions/runs/5/jobs',)),
                                               rev_parse=lambda *a: '', rustc=lambda: RUSTC), 0)
                self.assertTrue(out.read_text().startswith('warmed_by=3\nwarmed_by_url='))
                self.assertIn('shadow=refresh shadow_run=none shadow_why=error differ=yes hint=5 hint_status=error',
                              summ.read_text())
            finally:
                for k, v in old.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_verify_main_logs_shadow_verify_without_changing_mode_or_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / 'repo').mkdir()
            repo = Repo(root / 'repo')
            repo.commit('x.ts', 'export const x = 1\n')
            a = repo.commit('x.test.ts', 'import { x } from "./x"\n')
            b = repo.commit('x.ts', 'export const x = 2\n')
            out, summ, paths = root / 'out', root / 'sum', root / 'paths'
            env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main', 'SHA': b, 'RUN_ID': '99',
                   'CACHE_MISS': 'true', 'SHADOW_WARMED_BY': '5',
                   'GITHUB_OUTPUT': str(out), 'GITHUB_STEP_SUMMARY': str(summ), 'PATHS_FILE': str(paths)}
            old = {k: os.environ.get(k) for k in ('GITHUB_OUTPUT', 'GITHUB_STEP_SUMMARY')}
            os.environ.update({'GITHUB_OUTPUT': str(out), 'GITHUB_STEP_SUMMARY': str(summ)})
            try:
                # Shadow verify sees `since`, while today keeps `mode=all` and does not write PATHS_FILE.
                out.write_text('')
                summ.write_text('')
                fake = VFake([run(2, head=a)], jobs={2: [verified_job()]})
                self.assertEqual(ftt.verify_main(env, fake, rev_parse=repo.rev_parse), 0)
                self.assertEqual(out.read_text(), 'mode=all\n')
                self.assertFalse(paths.exists())
                self.assertIn(f'Cache source shadow verify: current_mode=all shadow_mode=since shadow_run=5 '
                              f'extra_api={len(fake.calls)} why=', summ.read_text())

                # Shadow verify sees `nothing` when the merged PR's run tested on the verified parent.
                out.write_text('')
                summ.write_text('')
                head = 'e' * 40
                pr_job = result_job(None)
                pr_job['steps'].insert(1, {'name': f'Tested main commit {a}', 'conclusion': 'success'})
                fake_nothing = VFake(
                    [run(2, head=a)],
                    jobs={2: [verified_job()], 50: [pr_job]},
                    pulls={b: [{'number': 5, 'merge_commit_sha': b, 'merged_at': STAMP(60), 'head': {'sha': head}}]},
                    pr_runs=[run(50, event='pull_request', head=head, ago=1200)],
                )
                self.assertEqual(ftt.verify_main(env, fake_nothing, rev_parse=repo.rev_parse), 0)
                self.assertEqual(out.read_text(), 'mode=all\n')
                self.assertIn(f'Cache source shadow verify: current_mode=all shadow_mode=nothing shadow_run=5 '
                              f'extra_api={len(fake_nothing.calls)} why=', summ.read_text())

                # Shadow verify API error never changes `mode=all` or fails the step.
                out.write_text('')
                summ.write_text('')
                bad = VFake([run(2, head=a)], fail=('actions/runs/',))
                self.assertEqual(ftt.verify_main(env, bad, rev_parse=repo.rev_parse), 0)
                self.assertEqual(out.read_text(), 'mode=all\n')
                self.assertIn('Cache source shadow verify: current_mode=all shadow_mode=error shadow_run=5 '
                              'extra_api=2 why=OSError:', summ.read_text())

                # Malformed SHADOW_WARMED_BY makes no extra API calls.
                out.write_text('')
                summ.write_text('')
                quiet = VFake([run(2, head=a)], jobs={2: [verified_job()]})
                self.assertEqual(ftt.verify_main({**env, 'SHADOW_WARMED_BY': 'bad'}, quiet, rev_parse=repo.rev_parse), 0)
                self.assertEqual(quiet.calls, [])
                self.assertNotIn('Cache source shadow verify:', summ.read_text())
            finally:
                for k, v in old.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


if __name__ == '__main__':
    unittest.main()
