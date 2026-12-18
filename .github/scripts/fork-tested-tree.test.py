#!/usr/bin/env python3
"""Tests of #1390 tier 2: a push to main whose git tree a green full-suite Fork tests run already tested skips its test
jobs. fork-tested-tree.py's lookup against a fake GitHub API and throwaway git repositories (the tree match and each
fail-closed case, plus the state cases: the run that tested the tree was re-run or deleted, two merges in quick
succession, a force-push to main); fork_ci_result's `Full suite` step and `Tested tree` step name, run as Actions runs
them; its pass rule for a skipping push (jq); and the wiring in fork-tests.yml and fork-tests-daily.yml.
Run: python3 <this>."""
import importlib.util, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time, unittest

import yaml

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from fork_workflow_expr import gh_eval  # noqa: E402
WORKFLOW = ROOT / '.github/workflows/fork-tests.yml'
DAILY = ROOT / '.github/workflows/fork-tests-daily.yml'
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

    def workflows(self, sha):
        return git(self.path, 'rev-parse', f'{sha}:.github/workflows')

    def rev_parse(self, *args):
        return git(self.path, *args)


def run(rid, event='workflow_dispatch', head='1' * 40, ago=600, conclusion='success', status='completed',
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
    """GitHub's API: the run list, each run's jobs, and .github's listing per commit. `fail` makes a path raise."""

    def __init__(self, runs, jobs=None, workflows=None, fail=()):
        self.runs, self.jobs, self.workflows, self.fail = runs, jobs or {}, workflows or {}, fail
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
        m = re.fullmatch(r'contents/\.github\?ref=([0-9a-f]{40})', path)
        if m:
            return [{'name': 'scripts', 'type': 'dir', 'sha': '2' * 40},
                    {'name': 'workflows', 'type': 'dir', 'sha': self.workflows.get(m[1], '3' * 40)}]
        raise AssertionError(f'unexpected API call {path}')


def add_base(fake, sha, repo, rid=1):
    """A green full-suite push run of `sha` (it saved the caches) in the fake's run list, unless one is there."""
    if rid not in [r['id'] for r in fake.runs]:
        fake.runs = fake.runs + [run(rid, event='push', head=sha, ago=3600)]
        fake.jobs = {**fake.jobs, rid: [result_job(repo.tree(sha))]}


class Find(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        (self.dir / 'repo').mkdir()
        self.repo = Repo(self.dir / 'repo')
        self.before = git(self.repo.path, 'rev-parse', 'HEAD')   # main before the push
        self.push = self.repo.commit('b', 'pushed')
        self.tree = self.repo.tree(self.push)

    def find(self, fake, base='before', rev_parse=None, **env):
        """The lookup for this push. `base`: the commit of the newest push run that ran every job and passed (run 1,
        an hour old, added to the fake's runs); main before the push unless said otherwise, None for no such run."""
        if base:
            add_base(fake, self.before if base == 'before' else base, self.repo)
        full = {'GITHUB_REPOSITORY': REPO, 'SHA': self.push, 'RUN_ID': '99', 'RUN_ATTEMPT': '1', 'MACOS': 'false', **env}
        return ftt.find(full, fake, rev_parse=rev_parse or self.repo.rev_parse, now=lambda: NOW)

    def train(self, rid=10, **kw):
        """A green merge-train run (a dispatch on main) that tested this push's tree, with these workflow files."""
        r = run(rid, head=self.push, **kw)
        return r, {rid: [result_job(self.tree)]}, {self.push: self.repo.workflows(self.push)}

    def test_a_green_full_suite_run_of_the_same_tree_is_found(self):
        r, jobs, wfs = self.train()
        found, why = self.find(Fake([r], jobs, wfs))
        self.assertEqual(found['id'], 10, why)

    def test_the_tree_matches_not_the_commit(self):
        # A merge train tests its own merge commit; the squash merges that land it on main are other commits with the
        # same files. The dispatch ran main's workflow files from before the train (same as this push's here).
        base = git(self.repo.path, 'rev-parse', 'HEAD~1')
        git(self.repo.path, 'checkout', '-q', '-b', 'train', base)
        train_commit = self.repo.commit('b', 'pushed')
        self.assertNotEqual(train_commit, self.push)
        self.assertEqual(self.repo.tree(train_commit), self.tree)
        r = run(10, head=base)
        found, why = self.find(Fake([r], {10: [result_job(self.tree)]}, {base: self.repo.workflows(base)}))
        self.assertEqual(found['id'], 10, why)

    def test_another_tree_runs_everything(self):
        r = run(10, head=self.push)
        found, why = self.find(Fake([r], {10: [result_job('4' * 40)]}, {self.push: self.repo.workflows(self.push)}))
        self.assertIsNone(found)
        self.assertIn('10: another tree', why)

    def test_no_run_at_all_runs_everything(self):
        found, why = self.find(Fake([]))
        self.assertIsNone(found)
        self.assertIn('no green full-suite run', why)

    def test_a_run_that_was_no_full_suite_runs_everything(self):
        # Its `Tested tree` step is named `none`: a pull request run that skipped jobs, or one before this change.
        r = run(10, event='pull_request')
        found, why = self.find(Fake([r], {10: [result_job('')]}))
        self.assertIsNone(found)
        self.assertIn('no full-suite tree mark', why)

    def test_a_mark_whose_step_did_not_pass_runs_everything(self):
        r, _, wfs = self.train()
        for jobs in ({10: [result_job(self.tree, step_conclusion='skipped')]},
                     {10: [result_job(self.tree, conclusion='failure')]},
                     {10: [result_job(self.tree, name='Tests / fork-ci-result')]},
                     {10: [result_job(self.tree), result_job(self.tree)]},
                     {10: []}):
            with self.subTest(jobs=jobs):
                self.assertIsNone(self.find(Fake([r], jobs, wfs))[0])

    def test_a_run_that_is_not_green_is_never_used(self):
        # The run list asks for green runs only; a run GitHub still lists otherwise is dropped here too. A re-run of
        # the run that tested the tree, red or still running, is such a run (its conclusion is the newest attempt's).
        for kw in ({'conclusion': 'failure'}, {'conclusion': None, 'status': 'in_progress'},
                   {'conclusion': 'cancelled'}):
            with self.subTest(**kw):
                r, jobs, wfs = self.train(**kw)
                fake = Fake([r], jobs, wfs)
                self.assertIsNone(self.find(fake)[0])
                self.assertNotIn('actions/runs/10/jobs?filter=latest&per_page=100', fake.calls)

    def test_a_re_run_that_passed_again_still_counts(self):
        r, jobs, wfs = self.train(attempt=2)
        found, _ = self.find(Fake([r], jobs, wfs))
        self.assertEqual(found['run_attempt'], 2)

    def test_a_deleted_run_is_not_listed_so_everything_runs(self):
        r, jobs, wfs = self.train()
        self.assertIsNone(self.find(Fake([], jobs, wfs))[0])

    def test_other_workflow_files_run_everything(self):
        # A dispatch runs the workflow files of the branch it was sent on: a train that changes fork-tests.yml was
        # tested by main's old copy, so the push (the new copy) runs every job.
        r, jobs, _ = self.train()
        found, why = self.find(Fake([r], jobs, {self.push: '5' * 40}))
        self.assertIsNone(found)
        self.assertIn('other workflow files', why)

    def test_a_pull_request_run_counts_only_with_this_push_s_workflow_files_at_its_head(self):
        # A pull request runs the workflow files of its merge commit, and a branch can edit them to name a `Tested
        # tree` step for any tree. So its head must carry this push's workflow files too (#1399 state lens); an honest
        # pull request that did not change them has them.
        r = run(10, event='pull_request', head='6' * 40)
        jobs = {10: [result_job(self.tree)]}
        found, why = self.find(Fake([r], jobs))   # its head has other workflow files
        self.assertIsNone(found)
        self.assertIn('other workflow files', why)
        found, why = self.find(Fake([r], jobs, {'6' * 40: self.repo.workflows(self.push)}))
        self.assertEqual(found['id'], 10, why)

    def test_a_push_that_changes_a_cache_input_runs_everything(self):
        # Only a run on main whose jobs run saves the node_modules, Vitest, task and Cargo caches. A push that changes
        # what a cache key hashes (lockfile, manifests, patches, toolchain versions, the keys themselves) since the
        # newest push that ran every job must run, or no run saves the new entry and every pull request installs from
        # scratch (#1399 state lens).
        for path in ('pnpm-lock.yaml', 'package.json', 'apps/web/package.json', 'pnpm-workspace.yaml', '.npmrc',
                     '.pnpmfile.cjs', 'patches/x@1.0.0.patch', 'native/resource-monitor/Cargo.lock',
                     '.github/actions/fork-setup-ci-deps/node-modules-key.cjs', '.github/workflows/fork-tests.yml'):
            with self.subTest(path=path):
                git(self.repo.path, 'checkout', '-q', '--detach', self.push)
                (self.repo.path / path).parent.mkdir(parents=True, exist_ok=True)
                pushed = self.repo.commit(path, 'changed')
                r = run(10, head=pushed)
                fake = lambda: Fake([r], {10: [result_job(self.repo.tree(pushed))]}, {pushed: self.repo.workflows(pushed)})
                f = fake()
                found, why = self.find(f, SHA=pushed)
                self.assertIsNone(found)
                self.assertIn(f'changes a cache input ({path}) since {self.before[:12]}', why)
                self.assertNotIn('actions/runs/10/jobs?filter=latest&per_page=100', f.calls)   # the train is not read
                # Once a push with the change ran every job (it saved the caches), the same tree skips again.
                self.assertEqual(self.find(fake(), base=pushed, SHA=pushed)[0]['id'], 10)

    def test_a_cache_input_changed_by_an_earlier_member_of_a_train_runs_everything(self):
        # The merge conveyor cancels the push runs of a train's earlier members, so the last member's `before` is the
        # previous member, whose run saved nothing. The inputs are compared with the newest push that ran every job
        # (main before the train), not with `before` (#1399 state lens, round 2).
        main0 = self.push
        a = self.repo.commit('pnpm-lock.yaml', 'bumped')   # member 1: its push run is cancelled
        b = self.repo.commit('src.ts', 'code')             # member 2, the last: its push compares with main0
        r = run(10, head=main0)                            # the train dispatch, which tested tree(b)
        fake = lambda: Fake([r], {10: [result_job(self.repo.tree(b))]}, {main0: self.repo.workflows(main0)})
        found, why = self.find(fake(), base=main0, SHA=b, BEFORE=a)
        self.assertIsNone(found)
        self.assertIn(f'changes a cache input (pnpm-lock.yaml) since {main0[:12]}', why)
        # A cancelled member-1 run is not green, so not listed; a skip run of it has no mark: both are passed over.
        f = fake()
        f.runs = f.runs + [run(2, event='push', head=a, ago=60)]
        f.jobs = {**f.jobs, 2: [result_job('')]}
        self.assertIsNone(self.find(f, base=main0, SHA=b)[0])
        # Had member 1's push run every job and passed, member 2 would skip.
        self.assertEqual(self.find(fake(), base=a, SHA=b)[0]['id'], 10)

    def test_no_push_run_that_ran_every_job_runs_everything(self):
        r, jobs, wfs = self.train()
        found, why = self.find(Fake([r], jobs, wfs), base=None)
        self.assertIsNone(found)
        self.assertIn('no push run among the newest green ones ran every job', why)
        # Push runs that skipped (no mark), were red, are this run, came from another repository or another workflow,
        # or have no commit: none of them saved the caches, so none is a base.
        full = [result_job(self.repo.tree(self.before))]
        others = [(run(2, event='push', head=self.before), [result_job('')]),
                  (run(3, event='push', head=self.before, conclusion='failure'), full),
                  (run(99, event='push', head=self.before), full),
                  (run(4, event='push', head=self.before, repo='x/r'), full),
                  (run(5, event='push', head=self.before, path='.github/workflows/x.yml'), full),
                  (run(6, event='push', head=''), full)]
        fake = Fake([r] + [o for o, _ in others], {**jobs, **{o['id']: j for o, j in others}}, wfs)
        self.assertIsNone(self.find(fake, base=None)[0])
        # Only the newest few push runs are read: a full one behind as many skip runs as that is not found.
        skips = [run(20 + i, event='push', head=self.before, ago=60 + i) for i in range(ftt.MAX_BASE_READS)]
        fake = Fake([r] + skips, {**jobs, **{x['id']: [result_job('')] for x in skips}}, wfs)
        self.assertIsNone(self.find(fake)[0])   # the full push run (run 1, an hour old) is older than them all
        fake = Fake([r] + skips[1:], {**jobs, **{x['id']: [result_job('')] for x in skips[1:]}}, wfs)
        self.assertEqual(self.find(fake)[0]['id'], 10)

    def test_a_base_commit_outside_the_shallow_checkout_is_fetched_trees_only(self):
        r, jobs, wfs = self.train()
        calls = []

        def rev_parse(*args):
            calls.append(args)
            if args[:2] == ('cat-file', '-e'):
                raise subprocess.CalledProcessError(1, 'git')
            return '' if args[0] == 'fetch' else self.repo.rev_parse(*args)

        self.assertEqual(self.find(Fake([r], jobs, wfs), rev_parse=rev_parse)[0]['id'], 10)
        self.assertIn(('fetch', '--quiet', '--no-tags', '--depth=1', '--filter=blob:none', 'origin', self.before), calls)
        # A base commit that cannot be had (gone, or the fetch failed) is a git error: find_main runs every job.
        gone = Fake([r, run(1, event='push', head='8' * 40, ago=3600)], {**jobs, 1: [result_job('9' * 40)]}, wfs)
        with self.assertRaises(subprocess.CalledProcessError):
            self.find(gone)

    def test_a_push_that_needs_the_macos_lint_needs_a_run_that_had_it(self):
        r, _, wfs = self.train()
        without = Fake([r], {10: [result_job(self.tree)]}, wfs)
        found, why = self.find(without, MACOS='true')
        self.assertIsNone(found)
        self.assertIn('macOS lint', why)
        self.assertIsNone(self.find(without, MACOS='')[0])   # unknown: needed
        found, _ = self.find(Fake([r], {10: [result_job(self.tree, macos=True)]}, wfs), MACOS='true')
        self.assertEqual(found['id'], 10)

    def test_an_old_run_runs_everything(self):
        r, jobs, wfs = self.train(ago=ftt.MAX_AGE_SECONDS + 60)
        self.assertIsNone(self.find(Fake([r], jobs, wfs))[0])

    def test_this_run_another_workflow_or_another_repository_is_never_used(self):
        for kw in ({'rid': 99}, {'path': '.github/workflows/fork-tests-daily.yml'}, {'repo': 'x/r'}):
            with self.subTest(**kw):
                r, jobs, wfs = self.train(**kw)
                self.assertIsNone(self.find(Fake([r], jobs, wfs))[0])
        r, jobs, wfs = self.train()
        r['event'] = 'schedule'
        self.assertIsNone(self.find(Fake([r], jobs, wfs))[0])

    def test_a_re_run_of_the_push_run_tests_again(self):
        r, jobs, wfs = self.train()
        found, why = self.find(Fake([r], jobs, wfs), RUN_ATTEMPT='2')
        self.assertIsNone(found)
        self.assertIn('re-run', why)

    def test_bad_inputs_run_everything(self):
        r, jobs, wfs = self.train()
        for env in ({'SHA': 'main'}, {'RUN_ID': ''}, {'SHA': '7' * 40}):
            with self.subTest(**env):
                try:
                    found = self.find(Fake([r], jobs, wfs), **env)[0]
                except subprocess.CalledProcessError:
                    found = None   # find_main turns this into a full run (below)
                self.assertIsNone(found)

    def test_unreadable_answers_run_everything(self):
        r, jobs, wfs = self.train()

        class Odd(Fake):
            def __init__(self, broken, *a):
                super().__init__(*a)
                self.broken = broken

            def get(self, path):
                return self.broken if path.startswith(self.broken_path) else super().get(path)

        for prefix, broken in (('actions/workflows/', {}), ('actions/workflows/', []), ('actions/runs/', {'jobs': 3}),
                               ('contents/', {'message': 'Not Found'})):
            with self.subTest(prefix=prefix, broken=broken):
                fake = Odd(broken, [r], jobs, wfs)
                fake.broken_path = prefix
                self.assertIsNone(self.find(fake)[0])

    def test_two_merges_in_quick_succession_skip_only_the_tree_the_train_tested(self):
        # A train of two lands as two squash merges: the first push's tree is half the train, never tested in full;
        # the second push's tree is the train's. Each push looks only at its own tree.
        first = self.push
        second = self.repo.commit('c', 'second member')
        r = run(10, head=first)
        fake = lambda: Fake([r], {10: [result_job(self.repo.tree(second))]}, {first: self.repo.workflows(first)})
        self.assertIsNone(self.find(fake(), SHA=first)[0])
        self.assertEqual(self.find(fake(), SHA=second)[0]['id'], 10)

    def test_a_force_push_is_judged_by_its_tree_alone(self):
        # A force-push to main that restores a tree a green full suite tested in the last day skips (same files, same
        # workflow files); one to a tree nothing tested runs every job.
        r, jobs, wfs = self.train()
        git(self.repo.path, 'reset', '-q', '--hard', 'HEAD~1')
        forced = self.repo.commit('b', 'pushed')   # same files as self.push, a new commit
        self.assertNotEqual(forced, self.push)
        self.assertEqual(self.find(Fake([r], jobs, wfs), SHA=forced)[0]['id'], 10)
        other = self.repo.commit('d', 'not tested')
        self.assertIsNone(self.find(Fake([r], jobs, wfs), SHA=other)[0])

    def test_merge_trains_are_read_first_and_only_a_few_job_lists_per_push(self):
        prs = [run(100 + i, event='pull_request', ago=60 + i) for i in range(5)]
        r, jobs, wfs = self.train(ago=900)
        fake = Fake(prs + [r], {**jobs, **{p['id']: [result_job('')] for p in prs}}, wfs)
        found, _ = self.find(fake)
        self.assertEqual(found['id'], 10)
        reads = [c for c in fake.calls if c.startswith('actions/runs/') and not c.startswith('actions/runs/1/')]
        self.assertEqual(reads[0], 'actions/runs/10/jobs?filter=latest&per_page=100')
        many = [run(200 + i, ago=60 + i) for i in range(20)]
        fake = Fake(many, {m['id']: [result_job('')] for m in many})
        self.assertIsNone(self.find(fake)[0])
        self.assertEqual(len([c for c in fake.calls if c.startswith('actions/runs/2')]), ftt.MAX_JOB_READS)
        # The base search and the lookup share reads: a push run read for one is not read again for the other.
        pushes = [run(300 + i, event='push', head=self.before, ago=60 + i) for i in range(20)]
        fake = Fake(pushes, {x['id']: [result_job('')] for x in pushes})
        self.assertIsNone(self.find(fake, base=None)[0])
        reads = [c for c in fake.calls if c.startswith('actions/runs/')]
        self.assertEqual(len(reads), len(set(reads)))
        self.assertLessEqual(len(reads), ftt.MAX_BASE_READS + ftt.MAX_JOB_READS)


class FindMain(unittest.TestCase):
    """The step: outputs only on a proven match, one summary line either way, exit 0 always."""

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
        env = {'GITHUB_REPOSITORY': REPO, 'SHA': self.push, 'RUN_ID': '99', 'RUN_ATTEMPT': '1',
               'MACOS': 'false', 'GITHUB_OUTPUT': str(self.out), 'GITHUB_STEP_SUMMARY': str(self.sum)}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            return ftt.find_main(env, fake, rev_parse=self.repo.rev_parse, now=lambda: NOW)
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_a_match_names_the_run_in_the_summary(self):
        r = run(10, head=self.push)
        fake = Fake([r], {10: [result_job(self.repo.tree(self.push))]}, {self.push: self.repo.workflows(self.push)})
        self.assertEqual(self.main(fake), 0)
        self.assertEqual(self.out.read_text(), f'tested_by=10\ntested_by_url={r["html_url"]}\n')
        self.assertIn(f'[run 10]({r["html_url"]})', self.sum.read_text())
        self.assertTrue(self.sum.read_text().startswith('Skipped the test jobs: '))

    def test_an_api_error_runs_everything_and_never_fails_the_step(self):
        for fail in ('actions/workflows/', 'actions/runs/', 'contents/'):
            with self.subTest(fail=fail):
                self.out.write_text('')
                self.sum.write_text('')
                r = run(10, head=self.push)
                fake = Fake([r], {10: [result_job(self.repo.tree(self.push))]}, fail=(fail,))
                self.assertEqual(self.main(fake), 0)
                self.assertEqual(self.out.read_text(), '')
                self.assertIn('Runs every job: the lookup failed (OSError', self.sum.read_text())

    def test_no_match_writes_no_output(self):
        self.assertEqual(self.main(Fake([])), 0)
        self.assertEqual(self.out.read_text(), '')
        self.assertTrue(self.sum.read_text().startswith('Runs every job: '))


GATES = {'sha': '', 'typecheck': 'true', 'build': 'true', 'desktop_launch': 'true', 'test': 'true',
         'test_packages': '', 'test_web': 'true', 'test_server': 'true', 'rust': 'true', 'release_smoke': 'true',
         'mobile_native': 'false', 'fork_only': 'false', 'runners': '', 'fleet_mode': '', 'fleet_attempt': '',
         'fleet_watch': 'false', 'tested_main': '', 'probe_seconds': '40', 'tested_tree': 'a' * 40, 'tested_by': '',
         'tested_by_url': '', 'tooling': 'all', 'tooling_tests': 'true', 'secret_tests': 'true', 'tier': 'full'}
SUITE = ['workflows', 'tooling_tests', 'lint', 'build', 'test', 'test_web', 'test_server']


def needs(gates=None, **results):
    """toJSON(needs) of a green release-mode run (a merge train): every test job passed, secrets and macOS skipped."""
    n = {'changes': {'result': 'success', 'outputs': {**GATES, **(gates or {})}},
         'outside_pr': {'result': 'skipped', 'outputs': {}}, 'fleet_watch': {'result': 'skipped', 'outputs': {}},
         'secrets': {'result': 'skipped', 'outputs': {}},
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
            'a skipping push': needs({'tested_by': '10'}, **{j: 'skipped' for j in SUITE}),
            'a skipping push, jobs green': needs({'tested_by': '10'}),
            'tree unknown': needs({'tested_tree': ''}),
            'a new changes output': needs({'test_tooling': 'some'}),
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

    def run_step(self, results, release='false'):
        with tempfile.TemporaryDirectory() as tmp:
            summ = pathlib.Path(tmp, 'sum')
            r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c',
                                step('fork_ci_result', 'Require every job to pass')['run']],
                               env={**BASE_ENV, 'RESULTS': json.dumps(results), 'RELEASE_RUN': release,
                                    'OUTSIDE_PR': 'false', 'GITHUB_STEP_SUMMARY': str(summ)},
                               capture_output=True, text=True, cwd=tmp)
            return r.returncode, summ.read_text() if summ.exists() else ''

    def skipping_push(self, **results):
        return needs({'tested_by': '10', 'tested_by_url': 'https://example.invalid/runs/10'},
                     **({j: 'skipped' for j in SUITE} | {'secrets': 'success'} | results))

    def test_a_skipping_push_passes_and_names_the_run(self):
        code, summ = self.run_step(self.skipping_push())
        self.assertEqual(code, 0, summ)
        self.assertIn('tree already tested by run 10', summ)
        self.assertIn('[run 10](https://example.invalid/runs/10)', summ)

    def test_a_skipping_push_still_needs_its_secret_scan_and_fork_checks(self):
        for result in ('skipped', 'failure'):
            with self.subTest(result=result):
                self.assertNotEqual(self.run_step(self.skipping_push(secrets=result))[0], 0)
        # fork-checks is a step of this job (#1390): only the pull request guard and the pull request test (it is
        # daily-only since owner 12-18) skip it, never a tested tree.
        guard = ("${{ (github.repository_id == '1455037189' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository)) && "
                 "(github.event_name != 'pull_request' && !(inputs.head && github.ref_name != github.event.repository.default_branch)) }}")
        self.assertEqual(step('fork_ci_result', 'Require fork-checks to pass on the head commit')['if'], guard)

    def test_a_skipping_push_fails_on_a_job_that_ran_and_failed(self):
        self.assertNotEqual(self.run_step(self.skipping_push(test='failure'))[0], 0)

    def test_without_tested_by_a_skipped_test_job_still_fails(self):
        self.assertNotEqual(self.run_step(needs(secrets='success', tooling_tests='skipped'))[0], 0)
        self.assertEqual(self.run_step(needs(secrets='success'))[0], 0)


class Wiring(unittest.TestCase):
    def setUp(self):
        self.w = wf()
        self.jobs = self.w['jobs']

    def test_only_a_push_to_the_default_branch_looks_for_a_tested_tree(self):
        s = step('changes', 'Tree already tested')
        self.assertEqual(s['id'], 'already')
        self.assertEqual(s['if'], "inputs.ref == '' && github.event_name == 'push' && "
                                  "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)")
        self.assertIn('fork-tested-tree.py find', s['run'])
        self.assertIn('|| echo', s['run'])   # never fails the step: a failed lookup is a full run
        self.assertIn('/.github/scripts/fork-tested-tree.py', step('changes', 'Checkout')['with']['sparse-checkout'])
        self.assertEqual(self.jobs['changes']['permissions'].get('actions'), 'read')
        self.assertEqual(self.jobs['changes']['outputs']['tested_by'], '${{ steps.already.outputs.tested_by }}')
        # The cache inputs are compared with the newest full push run's commit, not `before` (#1399 round 2); the
        # lookup fetches that commit itself, with the checkout's credentials.
        self.assertNotIn('BEFORE', s['env'])
        self.assertNotEqual(step('changes', 'Checkout')['with'].get('persist-credentials', True), False)

    def test_every_file_a_cache_key_hashes_is_a_cache_input(self):
        # One source: the files the cache keys of fork-tests.yml and fork-setup-ci-deps hash, and the files
        # node-modules-key.cjs hashes, are each a path the lookup treats as a cache input (a push that changes one
        # never skips). node_modules/... paths come from the lockfile; the key strings live in the files themselves.
        texts = [WORKFLOW.read_text(), (ROOT / '.github/actions/fork-setup-ci-deps/action.yml').read_text()]
        hashed = set()
        for text in texts:
            for line in text.splitlines():
                if re.match(r'\s*(key|restore-keys):', line) or line.strip().startswith(('pnpm-', 'vp-', 'vitest-')):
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

    def test_every_test_job_skips_on_a_tested_tree_and_the_rest_do_not(self):
        clause = "!needs.changes.outputs.tested_by)"   # the last term of the job's one condition group
        skipping = {k for k, j in self.jobs.items() if clause in str(j.get('if', ''))}
        self.assertEqual(skipping, set(SUITE) | {'mobile_native_static_analysis'})
        for k in skipping:
            self.assertIn('changes', [self.jobs[k]['needs']] if isinstance(self.jobs[k]['needs'], str)
                          else self.jobs[k]['needs'])
        # The jobs a full suite need not pass are exactly the ones that never skip for a tested tree, plus the macOS
        # lint (judged by its result) and fleet_watch (off when `route` did not run). check_record and timings (a
        # split release run's timing refresh, after every shard passed) test nothing.
        never = set(self.jobs) - skipping - {'changes', 'fork_ci_result', 'fork_full_result'}
        self.assertEqual(never, {'outside_pr', 'fleet_watch', 'secrets', 'check_record', 'timings'})
        self.assertEqual(step('changes', 'Route')['if'], "inputs.ref == '' && !steps.already.outputs.tested_by")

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
        # fork_full_result follows fork_ci_result (#1858): no test of the tree, so not in its `needs`.
        self.assertEqual(set(self.jobs) - eval(m[1]) - {'changes', 'fork_ci_result', 'fork_full_result'}, set(SUITE))

    def test_the_mark_steps_end_the_result_job_and_run_only_after_every_check(self):
        steps = self.jobs['fork_ci_result']['steps']
        self.assertEqual([s['name'] for s in steps[-3:]][:2], ['Tested main', 'Full suite'])
        for s in steps[-2:]:
            self.assertNotIn('if', s)
        for name in ('Download the fork test records', 'Require a record of every listed fork test'):
            self.assertEqual(step('fork_ci_result', name)['if'], '${{ !needs.changes.outputs.tested_by }}')
        # Its name is an expression (#1858: another name on a `labeled` run that runs nothing); a push renders it so.
        push = {'github': {'event_name': 'push', 'event': {}}}
        self.assertEqual(re.sub(r'\$\{\{(.*?)\}\}', lambda m: str(gh_eval(m[1], push, raw=True)),
                                self.jobs['fork_ci_result']['name']), ftt.RESULT_JOB)

    def test_fork_tests_daily_runs_the_full_suite_on_main(self):
        d = yaml.safe_load(DAILY.read_text())
        on = d.get('on', d.get(True))
        self.assertEqual(len(on['schedule']), 1)
        job = d['jobs']['tests']
        self.assertEqual(job['uses'], './.github/workflows/fork-tests.yml')
        # release mode (every job, never a skip) of exactly the commit it runs on, where its checks land
        self.assertEqual(job['with'], {'ref': '${{ github.sha }}'})
        # A schedule run skips only a commit a run on main (schedule or by hand) tested green (`seen`); a run by
        # hand always tests.
        self.assertEqual(job['needs'], 'seen')
        self.assertIn('!needs.seen.outputs.tested_by', job['if'])
        find = d['jobs']['seen']['steps'][0]
        self.assertEqual(find['if'], "github.event_name == 'schedule'")
        self.assertIn('Tests / fork-ci-result', find['run'])
        self.assertIn('-f branch=main', find['run'])
        self.assertNotIn('event=', find['run'])
        self.assertIn('!needs.seen.outputs.tested_by', d['jobs']['alert']['if'])

    def test_fork_tests_daily_saves_the_caches_only_a_push_saved(self):
        # Almost no push to main runs its test jobs any more, so Fork tests daily (a schedule run of this workflow,
        # always on main, whose saves pull requests read) saves the per-commit Vitest caches and the Cargo cache
        # (#1399 state lens, round 2). These caches save on a schedule or push, with their own event rule.
        # Other cache families have separate save rules in fork-ci-cache-keys.test.cjs.
        saves = [(k, x) for k, j in self.jobs.items() for x in j.get('steps') or []
                 if x.get('name') in ('Save Cargo cache', 'Save Vitest module cache')]
        self.assertEqual(sorted(x['name'] for _, x in saves), ['Save Cargo cache'] + ['Save Vitest module cache'] * 3)
        for k, x in saves:
            with self.subTest(job=k, step=x['name']):
                self.assertTrue(str(x.get('uses', '')).startswith('actions/cache/save@'))
                self.assertIn("(github.event_name == 'push' || github.event_name == 'schedule'", x['if'])
        cargo = step('lint', 'Save Cargo cache')
        self.assertIn("steps.cargo.outputs.cache-hit != 'true'", cargo['if'])
        self.assertEqual(cargo['with']['key'], '${{ steps.cargo.outputs.cache-primary-key }}')
        # The keys allow it: a Vitest entry is per commit (the daily run's is main's tip) and pull requests restore by
        # prefix; the Cargo key is exact and holds rustc, so a new runner rustc is a miss the daily run saves.
        for k in ('test', 'test_web', 'test_server'):
            restore = step(k, 'Restore Vitest module cache')
            save = [x for j, x in saves if j == k]
            self.assertEqual(len(save), 1, k)
            self.assertTrue(save[0]['with']['key'].startswith(restore['with']['restore-keys']), k)
            self.assertTrue(save[0]['with']['key'].endswith('-${{ github.sha }}'), k)
        self.assertIn('rustc${{ steps.rustc.outputs.version }}', step('lint', 'Restore Cargo cache')['with']['key'])
        # Fork tests daily is a schedule: the run whose github.event_name these saves check.
        d = yaml.safe_load(DAILY.read_text())
        self.assertIn('schedule', d.get('on', d.get(True)))


if __name__ == '__main__':
    unittest.main()
