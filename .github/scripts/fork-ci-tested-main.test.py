#!/usr/bin/env python3
"""Tests of the main commit a Fork tests run records as tested (#862): fork-tests.yml's `changes` job's `tested` step,
run here as Actions runs it (bash -eo pipefail) in throwaway git repositories, and fork_ci_result's `Tested main`
step, which posts it as the notice the merge conveyor reads. Run: python3 <this>."""
import os, pathlib, subprocess, sys, tempfile, unittest

import yaml

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / '.github/workflows/fork-tests.yml'
GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
BASE_ENV = {k: v for k, v in os.environ.items() if not k.startswith(('GITHUB_', 'GIT_', 'GH_'))}


def jobs():
    return yaml.safe_load(WORKFLOW.read_text())['jobs']


def step(job, name):
    found = [s for s in jobs()[job]['steps'] if s.get('name') == name]
    if len(found) != 1:
        raise AssertionError(f'{job}: {len(found)} steps named {name!r}')
    return found[0]


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, env={**BASE_ENV, **GIT_ENV}, check=True,
                          capture_output=True, text=True).stdout.strip()


class Repo:
    """main (two commits), a pull request branch from main's first commit, and GitHub's merge commit of the branch
    onto main's tip (first parent main, second parent the head), checked out detached as a pull request run has it."""

    def __init__(self, path):
        self.path = path
        git(path, 'init', '-q', '-b', 'main')
        for n in (1, 2):
            (path / f'main{n}').write_text(f'{n}\n')
            git(path, 'add', '-A')
            git(path, 'commit', '-q', '-m', f'main {n}')
            if n == 1:
                first = git(path, 'rev-parse', 'HEAD')
        self.main = git(path, 'rev-parse', 'HEAD')
        git(path, 'checkout', '-q', '-b', 'feature', first)
        (path / 'feature').write_text('f\n')
        git(path, 'add', '-A')
        git(path, 'commit', '-q', '-m', 'feature')
        self.head = git(path, 'rev-parse', 'HEAD')
        git(path, 'checkout', '-q', '--detach', self.main)
        git(path, 'merge', '-q', '--no-ff', '-m', 'merge', self.head)
        self.merge = git(path, 'rev-parse', 'HEAD')


class TestedStep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        (self.dir / 'repo').mkdir()
        self.repo = Repo(self.dir / 'repo')

    def run_step(self, checkout=None, cwd=None, **env):
        """The step's outputs ({name: value}); the step must succeed whatever it meets."""
        if checkout:
            git(self.repo.path, 'checkout', '-q', '--detach', checkout)
        out = self.dir / 'output'
        out.write_text('')
        full = {'EVENT': '', 'BASE_REF': '', 'PR_HEAD': '', 'RUN_REF': '', 'DEFAULT_BRANCH': 'main', 'REF': '',
                'HEAD_RUN': 'false', 'RESOLVED': '', 'PR_BASE': '', 'RUN_SHA': '', 'TIER': 'full', **env}
        r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step('changes', 'Tested main')['run']],
                           cwd=cwd or self.repo.path, env={**BASE_ENV, **GIT_ENV, **full, 'GITHUB_OUTPUT': str(out)},
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return dict(line.split('=', 1) for line in out.read_text().splitlines())

    def test_pull_request_into_main_records_the_merge_commits_first_parent(self):
        o = self.run_step(EVENT='pull_request', BASE_REF='main', PR_HEAD=self.repo.head, RUN_REF='refs/pull/7/merge',
                          RUN_SHA=self.repo.merge)
        self.assertEqual(o, {'tested_main': self.repo.main})

    def test_pull_request_whose_merge_commit_is_not_for_its_head_records_none(self):
        o = self.run_step(EVENT='pull_request', BASE_REF='main', PR_HEAD='1' * 40, RUN_REF='refs/pull/7/merge')
        self.assertEqual(o, {'tested_main': ''})

    def test_pull_request_checkout_that_is_no_merge_commit_records_none(self):
        o = self.run_step(checkout=self.repo.head, EVENT='pull_request', BASE_REF='main', PR_HEAD=self.repo.head)
        self.assertEqual(o, {'tested_main': ''})

    def test_a_pull_request_push_run_records_its_main_commit(self):
        # #1858: every push runs the full run, so its run records the main commit the conveyor merges on, though it
        # ran only the affected tooling tests.
        o = self.run_step(EVENT='pull_request', BASE_REF='main', PR_HEAD=self.repo.head, RUN_REF='refs/pull/7/merge',
                          RUN_SHA=self.repo.merge)
        self.assertEqual(o, {'tested_main': self.repo.main})

    def test_stacked_pull_request_records_none(self):
        o = self.run_step(EVENT='pull_request', BASE_REF='other', PR_HEAD=self.repo.head)
        self.assertEqual(o, {'tested_main': ''})

    def test_push_to_main_records_the_commit_itself(self):
        o = self.run_step(checkout=self.repo.main, EVENT='push', RUN_REF='refs/heads/main', RUN_SHA=self.repo.main)
        self.assertEqual(o, {'tested_main': self.repo.main})

    def test_push_elsewhere_records_none(self):
        o = self.run_step(checkout=self.repo.head, EVENT='push', RUN_REF='refs/heads/feature', RUN_SHA=self.repo.head)
        self.assertEqual(o, {'tested_main': ''})

    def test_head_run_on_a_pull_request_branch_records_its_merge_commits_first_parent(self):
        o = self.run_step(checkout=self.repo.head, EVENT='workflow_dispatch', RUN_REF='refs/heads/feature', REF=self.repo.head,
                          HEAD_RUN='true', RESOLVED=self.repo.merge, PR_BASE='main', RUN_SHA=self.repo.head)
        self.assertEqual(o, {'tested_main': self.repo.main})

    def test_head_run_whose_merge_commit_is_not_for_its_head_records_none(self):
        o = self.run_step(checkout=self.repo.head, EVENT='workflow_dispatch', RUN_REF='refs/heads/feature', REF=self.repo.head,
                          HEAD_RUN='true', RESOLVED=self.repo.merge, PR_BASE='main', RUN_SHA='1' * 40)
        self.assertEqual(o, {'tested_main': ''})

    def test_head_run_on_main_records_the_commit_itself(self):
        o = self.run_step(checkout=self.repo.main, EVENT='workflow_dispatch', RUN_REF='refs/heads/main', REF=self.repo.main,
                          HEAD_RUN='true', RESOLVED=self.repo.main, RUN_SHA=self.repo.main)
        self.assertEqual(o, {'tested_main': self.repo.main})

    def test_release_run_of_main_by_name_or_its_own_commit_records_the_resolved_commit(self):
        # Fork tests full calls it with ref = github.sha, the commit it runs on.
        for ref in ('main', self.repo.main):
            with self.subTest(ref=ref):
                o = self.run_step(checkout=self.repo.main, EVENT='workflow_dispatch', RUN_REF='refs/heads/main', REF=ref,
                                  RESOLVED=self.repo.main, RUN_SHA=self.repo.main)
                self.assertEqual(o, {'tested_main': self.repo.main})

    def test_train_or_release_of_another_ref_records_none(self):
        for ref in ('train/20261129T000000Z', self.repo.main, 'v1.0.0'):
            with self.subTest(ref=ref):
                o = self.run_step(checkout=self.repo.merge, EVENT='workflow_dispatch', RUN_REF='refs/heads/main', REF=ref,
                                  RESOLVED=self.repo.merge, RUN_SHA=self.repo.main)
                self.assertEqual(o, {'tested_main': ''})

    def test_head_run_of_a_stacked_pull_request_records_none(self):
        # Its merge commit's first parent is the parent branch's head, not a main commit (Neon security lens, #1263).
        for base in ('other', ''):
            with self.subTest(pr_base=base):
                o = self.run_step(checkout=self.repo.head, EVENT='workflow_dispatch', RUN_REF='refs/heads/feature',
                                  REF=self.repo.head, HEAD_RUN='true', RESOLVED=self.repo.merge, PR_BASE=base,
                                  RUN_SHA=self.repo.head)
                self.assertEqual(o, {'tested_main': ''})

    def test_release_run_of_main_dispatched_on_a_branch_records_none(self):
        # It tests main's tip, but its green check lands on the branch's head (merge-path lens, #1263).
        o = self.run_step(checkout=self.repo.main, EVENT='workflow_dispatch', RUN_REF='refs/heads/feature', REF='main',
                          RESOLVED=self.repo.main, RUN_SHA=self.repo.head)
        self.assertEqual(o, {'tested_main': ''})

    def test_main_run_whose_tested_commit_is_not_its_own_records_none(self):
        # main moved between the dispatch (or push) and the checkout: the checks land on another commit.
        for env in ({'EVENT': 'push'}, {'EVENT': 'workflow_dispatch', 'REF': 'main'},
                    {'EVENT': 'workflow_dispatch', 'REF': self.repo.main, 'HEAD_RUN': 'true'}):
            with self.subTest(**env):
                o = self.run_step(checkout=self.repo.main, RUN_REF='refs/heads/main', RESOLVED=self.repo.main,
                                  RUN_SHA=self.repo.head, **env)
                self.assertEqual(o, {'tested_main': ''})

    def test_a_tag_named_like_main_records_none(self):
        for env in ({'EVENT': 'push'}, {'EVENT': 'workflow_dispatch', 'REF': 'main'}):
            with self.subTest(**env):
                o = self.run_step(checkout=self.repo.main, RUN_REF='refs/tags/main', RESOLVED=self.repo.main,
                                  RUN_SHA=self.repo.main, **env)
                self.assertEqual(o, {'tested_main': ''})

    def test_no_repository_or_no_default_branch_records_none_and_never_fails(self):
        empty = self.dir / 'empty'
        empty.mkdir()
        self.assertEqual(self.run_step(cwd=empty, EVENT='push', RUN_REF='refs/heads/main'), {'tested_main': ''})
        self.assertEqual(self.run_step(checkout=self.repo.main, EVENT='push', RUN_REF='refs/heads/main', DEFAULT_BRANCH=''),
                         {'tested_main': ''})


class Wiring(unittest.TestCase):
    def test_the_step_runs_in_every_mode_and_feeds_fork_ci_result(self):
        changes = jobs()['changes']
        names = [s.get('name') for s in changes['steps']]
        tested = step('changes', 'Tested main')
        self.assertNotIn('if', tested, 'the tested step must run in every mode')
        self.assertGreater(names.index('Tested main'), names.index('Resolve the commit to test'))
        self.assertEqual(tested['id'], 'tested')
        # A push to main whose caches were warm and whose post-merge check had nothing to test skips every test
        # job: it tested no main commit, so it posts none (and so no fork-full-result).
        self.assertEqual(changes['outputs']['tested_main'],
                         "${{ (steps.verify.outputs.mode != 'nothing' || !steps.warm.outputs.warmed_by) && "
                         "steps.tested.outputs.tested_main || '' }}")
        self.assertEqual(tested['env']['RESOLVED'], '${{ steps.resolve.outputs.sha }}')
        self.assertEqual(tested['env']['PR_BASE'], '${{ steps.resolve.outputs.pr_base }}')
        self.assertNotIn('TIER', tested['env'], '#1858: every pull request run is full; no tier holds the record back')
        self.assertLess(names.index('Tooling tests to run'), names.index('Tested main'))
        self.assertIn('pr_base=', step('changes', 'Resolve the commit to test')['run'])
        post = step('fork_ci_result', 'Tested main')
        self.assertEqual(post['env'], {'TESTED_MAIN': '${{ needs.changes.outputs.tested_main }}'})
        self.assertNotIn('if', post, 'the notice step must run only when every step before it passed')
        self.assertIn('changes', jobs()['fork_ci_result']['needs'])
        scope = step('fork_ci_result', 'Tooling scope')
        self.assertNotIn('if', scope, 'a red run must not carry the tooling notice')
        self.assertEqual(scope['env'], {'TOOLING': '${{ needs.changes.outputs.tooling }}',
                                        'WARMED_BY': '${{ needs.changes.outputs.warmed_by }}',
                                        'REF': '${{ inputs.ref }}', 'HEAD_RUN': '${{ inputs.head == true }}'})

    def test_the_notice_comes_after_every_check_of_fork_ci_result(self):
        # A step after it that fails (a missing test record, say) would leave a red result carrying the notice. Only
        # the tested-tree mark (#1390, fork-tested-tree.test.py) follows it: two steps that cannot fail. The
        # post-merge mark, the cache-source mark and the tested main commit's step name (#862 S5) are just before it,
        # three echoes.
        steps = jobs()['fork_ci_result']['steps']
        self.assertEqual([s.get('name') for s in steps[-7:]],
                         ['Tooling scope', 'Main verified',
                          "Cache source ${{ needs.changes.outputs.cache_source || 'none' }}",
                          "Tested main commit ${{ needs.changes.outputs.tested_main || 'none' }}", 'Tested main', 'Full suite',
                          "Tested tree ${{ steps.suite.outputs.mark || 'none' }}"])
        self.assertEqual([s.get('name') for s in steps].count('Tested main'), 1)


class Notice(unittest.TestCase):
    def post(self, value='', name='Tested main', **env):
        with tempfile.NamedTemporaryFile() as summary:
            r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c',
                                step('fork_ci_result', name)['run']],
                               env={**BASE_ENV, 'TESTED_MAIN': value, **env, 'GITHUB_STEP_SUMMARY': summary.name},
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return r.stdout, pathlib.Path(summary.name).read_text()

    def test_a_commit_is_posted_as_the_notice_the_conveyor_reads(self):
        out, summary = self.post('a' * 40)
        self.assertEqual(out.strip(), '::notice title=tested main::' + 'a' * 40)
        self.assertIn('a' * 40, summary)

    def test_none_or_anything_else_posts_no_notice(self):
        for value in ('', 'main', 'a' * 39, 'A' * 40, 'a' * 40 + '\n::error::x'):
            with self.subTest(value=value):
                out, summary = self.post(value)
                self.assertNotIn('::notice', out)
                self.assertIn('none', summary)

    def test_the_tooling_scope_is_all_only_for_a_full_run_of_the_commit_its_check_lands_on(self):
        # `review_kit.py merge` and lens_arm take a green fork-ci-result only with `all`.
        sha = 'a' * 40
        rows = [
            ('a pull request, or a push to main', {}, 'all'),
            ('a pull request that ran some', {'TOOLING': '["a.test.py"]'}, 'chosen'),
            ('a pull request that ran none', {'TOOLING': '[]'}, 'chosen'),
            ('no answer from changes', {'TOOLING': ''}, 'chosen'),
            ("a push whose caches main already held", {'WARMED_BY': '123'}, 'none'),
            ('a head run (the conveyor, the refusals\' command)', {'REF': sha, 'HEAD_RUN': 'true'}, 'all'),
            ('main dispatched on a branch', {'REF': 'main'}, 'another commit'),
            ('a train, Fork tests full or a release', {'REF': sha}, 'another commit'),
        ]
        for name, env, scope in rows:
            with self.subTest(name):
                out, _ = self.post(name='Tooling scope', **{'TOOLING': 'all', 'WARMED_BY': '', 'REF': '',
                                                            'HEAD_RUN': 'false', **env})
                self.assertEqual(out.strip(), f'::notice title=tooling tests::{scope}')


if __name__ == '__main__':
    unittest.main()
