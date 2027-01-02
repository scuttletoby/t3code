"""The general checks shipped with the kit, each run the way the runner runs it (the contract context on stdin) on
fixture files, temporary git repositories, a fake `gh` (the GitHub API, GraphQL search too) and a fake `facts`. Every line they print must be a finding.
No network, no root.

  python3 -I -B fork-kit/gardener/tests/checks.test.py
"""
import datetime, hashlib, json, os, shutil, subprocess, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener_fixture as gf  # noqa: E402
from gardener_fixture import contract  # noqa: E402

GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.invalid', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')


class Check(gf.Temp):

    env = {}

    def run_check(self, name, options=None, fix=False, repo='example-owner/app', gh='gh', code=0, script=None,
                  **more):
        ctx = {'version': contract.VERSION, 'project': {'name': 'example', 'repo': repo, 'root': self.root},
               'check': name, 'options': options or {}, 'fix': fix, 'today': '2026-11-23', 'gh': gh, **more}
        r = subprocess.run([sys.executable, '-I', '-B', script or os.path.join(gf.CHECKS, name)], input=json.dumps(ctx),
                           capture_output=True, text=True, cwd=self.root, timeout=120,
                           env=dict(os.environ, **self.env))
        self.assertEqual(r.returncode, code, r.stderr)
        found = [contract.parse_finding(ln) for ln in r.stdout.splitlines() if ln.strip()]
        self.last_stderr = r.stderr
        return found

    def ids(self, found):
        return sorted(f['id'] for f in found)

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def git(self, repo, *args):
        return subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True,
                              env=GIT_ENV).stdout.strip()

    def fake_git(self, sub, body):
        """git on the check's PATH: for the subcommand sub it runs body (a sh script), else it is the real git."""
        real, folder = shutil.which('git'), os.path.join(self.tmp, 'fakebin')
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, 'git'), 'w') as f:
            f.write(f'#!/bin/sh\nfor a in "$@"; do\n  if [ "$a" = {sub} ]; then\n{body}\n  fi\ndone\n'
                    f'exec {real} "$@"\n')
        os.chmod(os.path.join(folder, 'git'), 0o755)
        self.env = dict(self.env, PATH=folder + os.pathsep + os.environ['PATH'])


class ContextBudget(Check):

    def test_no_options_no_findings(self):
        self.assertEqual(self.run_check('context-budget'), [])

    def test_files_over_near_and_missing(self):
        self.write('AGENTS.md', 'x' * 1100)
        self.write('CLAUDE.md', 'x' * 900)
        self.write('small.md', 'x' * 10)
        found = self.run_check('context-budget', {'files': {'AGENTS.md': 1000, 'CLAUDE.md': 1000,
                                                            'small.md': 1000, 'gone.md': 1000}})
        by = {f['where']: f['id'] for f in found}
        self.assertEqual(by, {'AGENTS.md': 'context-budget.over', 'CLAUDE.md': 'context-budget.near',
                              'gone.md': 'context-budget.missing'})

    def test_memory_index(self):
        self.write('mem/MEMORY.md', '- [A](a.md) — ok\n- [Gone](gone.md) — x\n- ' + 'y' * 200 + '\n')
        self.write('mem/a.md', 'a')
        self.write('mem/orphan.md', 'o')
        found = self.run_check('context-budget', {'memoryIndexes': ['mem/MEMORY.md'], 'indexMaxChars': 100})
        self.assertEqual(self.ids(found), ['context-budget.long-line', 'context-budget.missing-memory',
                                           'context-budget.orphan-memory', 'context-budget.over'])

    def test_skills(self):
        self.write('skills/big/SKILL.md', 'x' * 9000)
        self.write('skills/ok/SKILL.md', 'x' * 10)
        found = self.run_check('context-budget', {'skillDirs': ['skills']})
        self.assertEqual([(f['id'], f['where']) for f in found],
                         [('context-budget.over', 'skills/big/SKILL.md')])

    def test_a_skill_file_that_is_a_broken_link_is_missing(self):
        self.write('skills/ok/SKILL.md', 'x' * 10)
        os.makedirs(os.path.join(self.root, 'skills', 'gone'))
        os.symlink(os.path.join(self.tmp, 'nowhere.md'), os.path.join(self.root, 'skills', 'gone', 'SKILL.md'))
        found = self.run_check('context-budget', {'skillDirs': ['skills']})
        self.assertEqual([(f['id'], f['where']) for f in found],
                         [('context-budget.missing', 'skills/gone/SKILL.md')])


class Facts(Check):

    def fake_facts(self, out, code):
        return self.script('facts', f'''
            import sys
            assert sys.argv[1:] == ['--check', '--no-records'], sys.argv
            sys.stdout.write({out!r})
            sys.exit({code})
        ''')

    def test_not_installed_is_a_note(self):
        found = self.run_check('facts', {'command': os.path.join(self.tmp, 'no-facts')})
        self.assertEqual(self.ids(found), ['facts.not-installed'])

    def test_problem_lines_become_findings_and_summaries_are_skipped(self):
        facts = self.fake_facts('facts check: facts/STATE.md: row "Disk": 40 days old\n'
                                'facts check: facts/STATE.md: a row without a "Thing" cell\n'
                                'unrelated line\nfacts check: 2 finding(s)\n', 1)
        found = self.run_check('facts', {'command': facts})
        self.assertEqual([(f['id'], f['where']) for f in found],
                         [('facts.stale', 'facts/STATE.md'), ('facts.table', 'facts/STATE.md')])
        facts = self.fake_facts('facts check: OK (3 tables)\n', 0)
        self.assertEqual(self.run_check('facts', {'command': facts}), [])

    def test_a_facts_crash_fails_the_check(self):
        facts = self.fake_facts('Traceback ...\n', 2)
        self.run_check('facts', {'command': facts}, code=1)
        self.assertIn('exited with 2', self.last_stderr)


class Worktrees(Check):

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, 'empty-home')
        os.makedirs(self.home)
        self.env = {'HOME': self.home}
        self.git(self.root, 'init', '-q', '-b', 'main')
        self.write('a.txt', 'a')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'one')

    def branch_with_commit(self, name, date=None):
        self.git(self.root, 'checkout', '-q', '-b', name)
        self.write(f'{name}.txt', name)
        self.git(self.root, 'add', '.')
        env = dict(GIT_ENV, GIT_AUTHOR_DATE=date or '', GIT_COMMITTER_DATE=date or '') if date else GIT_ENV
        subprocess.run(['git', '-C', self.root, 'commit', '-q', '-m', name], check=True, env=env)
        self.git(self.root, 'checkout', '-q', 'main')

    def test_clean_repo_no_findings(self):
        self.assertEqual(self.run_check('worktrees'), [])

    def merged(self, name):
        """A branch with a commit of its own, merged into main (fast-forward)."""
        self.branch_with_commit(name)
        self.git(self.root, 'merge', '-q', '--ff-only', name)

    def test_merged_stale_prunable_and_branches(self):
        self.merged('merged-branch')
        self.branch_with_commit('old-work', '2026-09-01T12:00:00+00:00')
        self.branch_with_commit('fresh-work')
        self.merged('merged-no-tree')
        self.git(self.root, 'branch', 'keep-me')
        self.git(self.root, 'branch', 'gone-tree')
        trees = os.path.join(self.tmp, 'trees')
        for b in ('merged-branch', 'old-work', 'fresh-work', 'gone-tree'):
            self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, b), b)
        import shutil
        shutil.rmtree(os.path.join(trees, 'gone-tree'))
        found = self.run_check('worktrees', {'ignore': ['keep-*'], 'staleDays': 14})
        got = sorted((f['id'], f['text'].split(':')[0]) for f in found)
        self.assertEqual(got, [('branches.merged', 'branch merged-no-tree'),
                               ('worktrees.merged', 'worktree of branch merged-branch'),
                               ('worktrees.prunable', 'worktree record whose folder is gone'),
                               ('worktrees.stale', 'worktree of branch old-work')])
        self.assertTrue(os.path.isdir(os.path.join(trees, 'merged-branch')))      # report only

    def test_each_ref_is_its_own_record_so_a_new_merged_branch_is_news_not_a_regression(self):
        """Every merged branch of a repository has the same `where`: with one repair record for them all, the first
        merged branch after a cleanup was listed as regressed, though nothing came back."""
        from gardener import repairs
        records = {}

        def day(d):
            found = [dict(f, check='worktrees') for f in self.run_check('worktrees')]
            return [why for _, why in repairs.merge(records, found, d, {'worktrees'}, {'worktrees'}, 7)]
        self.merged('pr-a')
        self.merged('pr-b')
        self.assertEqual(day('2026-11-21'), ['new', 'new'])
        self.git(self.root, 'branch', '-D', 'pr-a', 'pr-b')
        self.assertEqual(day('2026-11-22'), [])
        self.merged('pr-c')
        self.assertEqual(day('2026-11-23'), ['new'])

    def test_a_branch_named_like_another_ref_is_read_by_its_full_name(self):
        """refname:short writes `heads/x` when a tag or remote has the short name x too; git then reads
        refs/heads/heads/x, and the whole check failed on a real repository."""
        self.merged('pr7')
        self.git(self.root, 'update-ref', 'refs/remotes/pr7', 'HEAD')
        self.git(self.root, 'tag', 'pr7')
        found = self.run_check('worktrees')
        self.assertEqual([(f['id'], f['text'].split(':')[0]) for f in found], [('branches.merged', 'branch pr7')])

    def test_fix_prunes_only_records_of_gone_folders(self):
        trees = os.path.join(self.tmp, 'trees')
        self.git(self.root, 'branch', 'gone-tree')
        self.merged('merged-branch')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'gone-tree'), 'gone-tree')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'merged-branch'), 'merged-branch')
        import shutil
        shutil.rmtree(os.path.join(trees, 'gone-tree'))
        found = self.run_check('worktrees', fix=True)
        self.assertIn('worktrees.pruned', self.ids(found))
        self.assertIn('worktrees.merged', self.ids(found))
        listed = self.git(self.root, 'worktree', 'list', '--porcelain')
        self.assertNotIn('gone-tree', listed)
        self.assertIn('merged-branch', listed)                          # a merged worktree is never removed
        self.assertIn('gone-tree', self.git(self.root, 'branch', '--list'))      # nor a branch

    def test_a_fresh_worktree_is_not_merged(self):
        """A branch just made from main (a worktree just started) has its tip in main but no work of its own: not
        merged. Made longer ago than staleDays it is a note."""
        trees = os.path.join(self.tmp, 'trees')
        self.git(self.root, 'worktree', 'add', '-q', '-b', 'just-started', os.path.join(trees, 'just-started'))
        self.git(self.root, 'branch', 'new-branch')
        self.assertEqual(self.run_check('worktrees'), [])
        old = dict(GIT_ENV, GIT_COMMITTER_DATE='2026-09-01T12:00:00+00:00')
        subprocess.run(['git', '-C', self.root, 'worktree', 'add', '-q', '-b', 'old-start',
                        os.path.join(trees, 'old-start')], check=True, capture_output=True, env=old)
        subprocess.run(['git', '-C', self.root, 'branch', 'old-branch'], check=True, env=old)
        found = self.run_check('worktrees', {'staleDays': 14})
        self.assertEqual(sorted((f['id'], f['text']) for f in found),
                         [('branches.no-commits', 'branch old-branch: no commits of its own, made 83 days ago'),
                          ('worktrees.unused',
                           'worktree of branch old-start: unused, no commits of its own, made 83 days ago')])

    def test_a_worktree_only_rebased_onto_main_is_not_merged(self):
        """Gardener #1265: a worktree whose branch was made and then rebased onto main has its tip in main and a
        reflog of more than its creation, but no commit of its own: not merged (the cleaner keeps it too), and with
        nothing in it and made long ago, only a note."""
        trees = os.path.join(self.tmp, 'trees')
        old = dict(GIT_ENV, GIT_COMMITTER_DATE='2026-09-01T12:00:00+00:00')
        subprocess.run(['git', '-C', self.root, 'worktree', 'add', '-q', '-b', 'rebased', os.path.join(trees, 'r')],
                       check=True, capture_output=True, env=old)
        self.write('later.txt', 'later')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'later')
        self.git(os.path.join(trees, 'r'), 'rebase', '-q', 'main')
        self.assertIn('rebase', self.git(self.root, 'reflog', 'show', '--format=%gs', 'refs/heads/rebased'))
        self.assertEqual([(f['id'], f['text']) for f in self.run_check('worktrees', {'staleDays': 14})],
                         [('worktrees.unused', 'worktree of branch rebased: unused, no commits of its own, made 83 '
                           'days ago')])

    def test_a_worktree_moved_onto_merged_work_is_merged(self):
        """#1283 code lens: a branch moved onto a pull request's commits with `reset --hard` (no upstream) holds that
        work; once it is in main it is merged, not unused."""
        trees = os.path.join(self.tmp, 'trees')
        self.git(self.root, 'worktree', 'add', '-q', '-b', 'taken', os.path.join(trees, 't'))
        self.write('pr.txt', 'pr')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'pr work')
        self.git(os.path.join(trees, 't'), 'reset', '-q', '--hard', self.git(self.root, 'rev-parse', 'HEAD').strip())
        self.assertEqual([f['id'] for f in self.run_check('worktrees', {'staleDays': 14})], ['worktrees.merged'])

    def test_a_reflog_cut_short_says_it_cannot_tell(self):
        """#1342 state lens: expiry drops the oldest reflog entries first, so a branch whose commits went into main
        long ago and that was reset back one commit reads as a lone `reset: moving to HEAD~1`. Still unused (report
        only, as before), but the note says the reflog cannot tell and does not call its oldest entry its making."""
        trees = os.path.join(self.tmp, 'trees')
        old = dict(GIT_ENV, GIT_COMMITTER_DATE='2026-09-01T12:00:00+00:00', GIT_AUTHOR_DATE='2026-09-01T12:00:00+00:00')
        tree = os.path.join(trees, 'c')
        self.git(self.root, 'worktree', 'add', '-q', '-b', 'cut', tree)
        for name in ('x', 'y'):
            with open(os.path.join(tree, f'{name}.txt'), 'w') as f:
                f.write(name)
            subprocess.run(['git', '-C', tree, 'add', '.'], check=True, env=old)
            subprocess.run(['git', '-C', tree, 'commit', '-q', '-m', name], check=True, env=old)
        self.git(self.root, 'merge', '-q', '--ff-only', 'cut')
        subprocess.run(['git', '-C', tree, 'reset', '-q', '--hard', 'HEAD~1'], check=True, env=old)
        for _ in range(3):
            self.git(tree, 'reflog', 'delete', 'refs/heads/cut@{1}')
        self.assertEqual(self.git(self.root, 'reflog', 'show', '--format=%gs', 'refs/heads/cut').strip(),
                         'reset: moving to HEAD~1')
        self.assertEqual([(f['id'], f['text']) for f in self.run_check('worktrees', {'staleDays': 14})],
                         [('worktrees.unused', 'worktree of branch cut: unused, no commits of its own in its reflog, '
                           'which cannot tell (its reflog no longer goes back to where the branch was made: expired), '
                           'oldest entry 83 days ago')])

    def test_no_removal_hint_while_a_worktree_has_uncommitted_files(self):
        """An unused worktree with files in it is no finding (it may be work just started); a merged one with files
        in it gets a hint to save them, never `git worktree remove`."""
        trees = os.path.join(self.tmp, 'trees')
        old = dict(GIT_ENV, GIT_COMMITTER_DATE='2026-09-01T12:00:00+00:00')
        subprocess.run(['git', '-C', self.root, 'worktree', 'add', '-q', '-b', 'started', os.path.join(trees, 's')],
                       check=True, capture_output=True, env=old)
        with open(os.path.join(trees, 's', 'draft.txt'), 'w') as f:
            f.write('new work')
        self.merged('done')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'd'), 'done')
        with open(os.path.join(trees, 'd', 'one.txt'), 'a') as f:
            f.write('changed')
        with open(os.path.join(trees, 'd', 'notes.txt'), 'w') as f:
            f.write('untracked')
        found = self.run_check('worktrees', {'staleDays': 14})
        self.assertEqual([f['id'] for f in found], ['worktrees.dirty'])     # its own reason, not "merged"
        self.assertIn('uncommitted or untracked files: notes.txt, one.txt', found[0]['text'])
        self.assertNotIn('git ', found[0]['fix'])

    def test_a_worktree_made_from_origin_main_is_not_merged_until_pushed(self):
        """`git worktree add -b NAME PATH origin/main` (how agents start work) sets origin/main as the branch's
        upstream: that is not work of its own. Pushed under its own name, it is."""
        origin = os.path.join(self.tmp, 'origin.git')
        self.git(self.tmp, 'init', '-q', '--bare', origin)
        self.git(self.root, 'remote', 'add', 'origin', origin)
        self.git(self.root, 'push', '-q', 'origin', 'main')
        self.git(self.root, 'fetch', '-q', 'origin')
        self.git(self.root, 'worktree', 'add', '-q', '-b', 'fresh', os.path.join(self.tmp, 'trees', 'fresh'),
                 'origin/main')
        self.assertEqual(self.git(self.root, 'config', 'branch.fresh.merge').strip(), 'refs/heads/main')
        self.assertEqual(self.run_check('worktrees'), [])
        self.git(self.root, 'branch', 'pushed', 'main')
        self.git(self.root, 'push', '-q', '-u', 'origin', 'pushed')
        self.assertEqual([(f['id'], f['text']) for f in self.run_check('worktrees')],
                         [('branches.merged', 'branch pushed: merged into origin/main')])

    def test_a_local_branch_with_no_upstream_in_origin_main_is_merged(self):
        """#2336: a local branch not in any worktree, with no upstream, whose tip is an ancestor of the default
        remote branch counts as merged before the reflog check (even with an expired/cut-short reflog). Checked-out
        branches are skipped, and a branch 1 commit ahead is not merged."""
        origin = os.path.join(self.tmp, 'origin.git')
        self.git(self.tmp, 'init', '-q', '--bare', origin)
        self.git(self.root, 'remote', 'add', 'origin', origin)
        self.write('b.txt', 'b')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'two')
        self.git(self.root, 'push', '-q', 'origin', 'main')
        self.git(self.root, 'fetch', '-q', 'origin')
        # Local branch with no upstream at an ancestor of origin/main and a cut-short reflog (creation expired).
        old = dict(GIT_ENV, GIT_COMMITTER_DATE='2026-09-01T12:00:00+00:00')
        subprocess.run(['git', '-C', self.root, 'checkout', '-q', '-b', 'pr-34', 'main'], check=True, env=old)
        subprocess.run(['git', '-C', self.root, 'reset', '-q', '--hard', 'HEAD~1'], check=True, env=old)
        self.git(self.root, 'checkout', '-q', 'main')
        self.git(self.root, 'reflog', 'delete', 'refs/heads/pr-34@{1}')
        # A branch checked out in a worktree (no upstream, at origin/main) must not get branches.merged / branch -d.
        self.git(self.root, 'worktree', 'add', '-q', '-b', 'checked-out',
                 os.path.join(self.tmp, 'trees', 'checked-out'), 'main')
        # Main worktree on detached HEAD must not break the check or hide pr-34.
        self.git(self.root, 'checkout', '-q', '--detach', 'HEAD')
        found = self.run_check('worktrees', {'staleDays': 14})
        self.assertEqual([(f['id'], f['text']) for f in found],
                         [('branches.merged', 'branch pr-34: merged into origin/main')])
        import shlex
        self.assertEqual(shlex.split(found[0]['fix']), ['git', '-C', self.root, 'merge-base', '--is-ancestor',
                                                        'refs/heads/pr-34', 'refs/remotes/origin/main', '&&',
                                                        'git', '-C', self.root, 'branch', '-D', 'pr-34'])
        # Same branch 1 commit ahead of origin/main -> not merged.
        self.git(self.root, 'checkout', '-q', 'pr-34')
        self.write('ahead.txt', 'ahead')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'ahead')
        self.git(self.root, 'checkout', '-q', 'main')
        self.assertEqual(self.run_check('worktrees', {'staleDays': 14}), [])

    def test_upstream_gone_is_not_merged_unless_in_base_or_github_merged_pr(self):
        """Upstream `: gone` must not count as merged: closed unmerged PRs, branches with no PR, and branches with
        extra commits past a merged PR get upstream-gone with no delete fix. Squash-merged PRs confirmed by GitHub
        get `git branch -D`; branches already in origin/main get it after a check that they still are."""
        import shlex
        origin = os.path.join(self.tmp, 'origin.git')
        self.git(self.tmp, 'init', '-q', '--bare', origin)
        self.git(self.root, 'remote', 'add', 'origin', origin)
        self.git(self.root, 'push', '-q', 'origin', 'main')
        # 1. regular-gone: merged into origin/main, upstream deleted -> branches.merged, -D once still in it
        self.branch_with_commit('regular-gone')
        self.git(self.root, 'push', '-q', '-u', 'origin', 'regular-gone')
        self.git(self.root, 'merge', '-q', '--ff-only', 'regular-gone')
        self.git(self.root, 'push', '-q', 'origin', 'main')
        self.git(self.root, 'push', '-q', 'origin', '--delete', 'regular-gone')
        # 2. closed-pr: unmerged closed PR, upstream deleted -> branches.upstream-gone, no delete fix
        self.branch_with_commit('closed-pr')
        self.git(self.root, 'push', '-q', '-u', 'origin', 'closed-pr')
        self.git(self.root, 'push', '-q', 'origin', '--delete', 'closed-pr')
        # 3. no-pr-wt: worktree with upstream deleted, no PR -> worktrees.upstream-gone, no delete fix
        self.branch_with_commit('no-pr-wt')
        self.git(self.root, 'push', '-q', '-u', 'origin', 'no-pr-wt')
        self.git(self.root, 'push', '-q', 'origin', '--delete', 'no-pr-wt')
        trees = os.path.join(self.tmp, 'trees')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'no-pr-wt'), 'no-pr-wt')
        # 4. squash-merged: local branch squash-merged in PR #42 -> branches.merged with -D
        self.branch_with_commit('squash-merged')
        self.git(self.root, 'push', '-q', '-u', 'origin', 'squash-merged')
        self.git(self.root, 'push', '-q', 'origin', '--delete', 'squash-merged')
        squash_oid = self.git(self.root, 'rev-parse', 'refs/heads/squash-merged')
        # 5. squash-wt: worktree squash-merged in PR #43 -> worktrees.merged with -D
        self.branch_with_commit('squash-wt')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'squash-wt'), 'squash-wt')
        squash_wt_oid = self.git(self.root, 'rev-parse', 'refs/heads/squash-wt')
        # 6. extra-after-merge: PR #44 merged at commit 1, local branch has commit 2 -> NOT merged
        self.branch_with_commit('extra-after-merge')
        extra_pr_oid = self.git(self.root, 'rev-parse', 'refs/heads/extra-after-merge')
        self.git(self.root, 'checkout', '-q', 'extra-after-merge')
        self.write('extra2.txt', 'two')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'extra-two')
        self.git(self.root, 'checkout', '-q', 'main')
        self.git(self.root, 'push', '-q', '-u', 'origin', 'extra-after-merge')
        self.git(self.root, 'push', '-q', 'origin', '--delete', 'extra-after-merge')
        self.git(self.root, 'fetch', '-q', '--prune', 'origin')
        # Point origin URL at GitHub so the check queries gh (no fetch is ever run).
        self.git(self.root, 'remote', 'set-url', 'origin', 'https://github.com/example-owner/app.git')

        prs = [
            {'number': 42, 'headRefName': 'squash-merged', 'headRefOid': squash_oid,
             'isCrossRepository': False, 'state': 'MERGED'},
            {'number': 43, 'headRefName': 'squash-wt', 'headRefOid': squash_wt_oid,
             'isCrossRepository': False, 'state': 'MERGED'},
            {'number': 44, 'headRefName': 'extra-after-merge', 'headRefOid': extra_pr_oid,
             'isCrossRepository': False, 'state': 'MERGED'},
            {'number': 45, 'headRefName': 'closed-pr', 'headRefOid': self.git(self.root, 'rev-parse', 'closed-pr'),
             'isCrossRepository': False, 'state': 'CLOSED'},
            {'number': 46, 'headRefName': 'no-pr-wt', 'headRefOid': self.git(self.root, 'rev-parse', 'no-pr-wt'),
             'isCrossRepository': True, 'state': 'MERGED'},
        ]
        gh = self.script('gh', f'import json, sys; print(json.dumps({prs!r}))')
        found = self.run_check('worktrees', gh=gh)
        self.assertNotIn('worktrees.partial', self.ids(found))
        by_name = {f['text'].split(':')[0]: f for f in found}
        self.assertEqual({k: v['id'] for k, v in by_name.items()}, {
            'branch regular-gone': 'branches.merged',
            'branch closed-pr': 'branches.upstream-gone',
            'worktree of branch no-pr-wt': 'worktrees.upstream-gone',
            'branch squash-merged': 'branches.merged',
            'worktree of branch squash-wt': 'worktrees.merged',
            'branch extra-after-merge': 'branches.upstream-gone',
        })
        self.assertEqual(shlex.split(by_name['branch regular-gone']['fix']),
                         ['git', '-C', self.root, 'merge-base', '--is-ancestor', 'refs/heads/regular-gone',
                          'origin/main', '&&', 'git', '-C', self.root, 'branch', '-D', 'regular-gone'])
        self.assertEqual(shlex.split(by_name['branch squash-merged']['fix']),
                         ['git', '-C', self.root, 'branch', '-D', 'squash-merged'])
        self.assertEqual(shlex.split(by_name['worktree of branch squash-wt']['fix']),
                         ['git', '-C', self.root, 'worktree', 'remove', os.path.join(trees, 'squash-wt'),
                          '&&', 'git', '-C', self.root, 'branch', '-D', 'squash-wt'])
        for k in ('branch closed-pr', 'worktree of branch no-pr-wt', 'branch extra-after-merge'):
            self.assertNotIn('git ', by_name[k]['fix'], by_name[k])
        # When gh fails, squash-merged branches fail safe (never marked merged or given -D).
        bad_gh = self.script('gh', 'import sys; sys.exit(1)')
        failed_run = self.run_check('worktrees', gh=bad_gh)
        failed = {f['text'].split(':')[0]: f for f in failed_run}
        self.assertEqual(failed['branch squash-merged']['id'], 'branches.upstream-gone')
        # ... and the run says it could not tell, so the report closes none of yesterday's merged findings
        self.assertIn('worktrees.partial', self.ids(failed_run))
        self.assertNotIn('git ', failed['branch squash-merged']['fix'])
        self.assertNotIn('worktree of branch squash-wt', failed)

    def test_no_removal_hint_while_a_live_t3_thread_or_process_uses_it(self):
        """A merged worktree or branch in use by a live T3 thread or a live process never gets a removal command,
        while an archived thread's worktree still does."""
        import sqlite3
        home = os.path.join(self.tmp, 't3home')
        db_dir = os.path.join(home, '.t3', 'userdata')
        os.makedirs(db_dir)
        trees = os.path.join(self.tmp, 'trees')
        for b in ('wt-t3', 'wt-proc', 'wt-archived', 'br-t3'):
            self.merged(b)
        for b in ('wt-t3', 'wt-proc', 'wt-archived'):
            self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, b), b)
        db = sqlite3.connect(os.path.join(db_dir, 'state.sqlite'))
        try:
            db.execute('CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, workspace_root TEXT, deleted_at TEXT)')
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, project_id TEXT, '
                       'archived_at TEXT, deleted_at TEXT, payload_json TEXT)')
            db.execute('INSERT INTO projection_projects VALUES (?, ?, NULL)', ('p1', self.root))
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL, ?)',
                       ('t1', 'p1', json.dumps({'worktreePath': os.path.join(trees, 'wt-t3'), 'branch': 'wt-t3'})))
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL, ?)',
                       ('t2', 'p1', json.dumps({'worktreePath': None, 'branch': 'br-t3'})))
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, NULL, ?)',
                       ('t3', 'p1', '2026-11-20T00:00:00Z',
                        json.dumps({'worktreePath': os.path.join(trees, 'wt-archived'), 'branch': 'wt-archived'})))
            db.commit()
        finally:
            db.close()
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                cwd=os.path.join(trees, 'wt-proc'),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def stop():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self.addCleanup(stop)
        self.env = dict(self.env, HOME=home)
        found = {f['text'].split(':')[0]: f for f in self.run_check('worktrees')}
        self.assertIn('live T3 thread', found['worktree of branch wt-t3']['text'])
        # its own id: when the thread ends, the warning is news, not a "regressed" info finding
        self.assertEqual(found['worktree of branch wt-t3']['id'], 'worktrees.merged-in-use')
        self.assertNotIn('git ', found['worktree of branch wt-t3']['fix'])
        self.assertIn('live T3 thread', found['branch br-t3']['text'])
        self.assertNotIn('git ', found['branch br-t3']['fix'])
        self.assertIn('live process', found['worktree of branch wt-proc']['text'])
        self.assertNotIn('git ', found['worktree of branch wt-proc']['fix'])
        self.assertIn('worktree remove', found['worktree of branch wt-archived']['fix'])

    def test_a_settled_thread_with_nothing_pending_is_not_live(self):
        """#2370: a settled thread holds its worktree or branch back only while a run of it is active, a request or
        a wait of it is pending, or a child of it is live. One with none of these is done with it; a dirty worktree
        is its own finding, not one "in use by a thread"."""
        import sqlite3
        home = os.path.join(self.tmp, 't3home')
        db_dir = os.path.join(home, '.t3', 'userdata')
        os.makedirs(db_dir)
        trees = os.path.join(self.tmp, 'trees')
        names = ('wt-settled', 'wt-dirty', 'wt-running', 'wt-request', 'wt-wait', 'wt-child', 'wt-done-child')
        for b in names + ('br-settled',):
            self.merged(b)
        for b in names:
            self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, b), b)
        with open(os.path.join(trees, 'wt-dirty', 'draft.txt'), 'w') as f:
            f.write('kept work')
        settled = {'settledOverride': 'settled', 'settledAt': '2026-11-20T00:00:00Z'}
        db = sqlite3.connect(os.path.join(db_dir, 'statev2.sqlite'))
        try:
            db.execute('CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, workspace_root TEXT, deleted_at TEXT)')
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, project_id TEXT, '
                       'archived_at TEXT, deleted_at TEXT, payload_json TEXT)')
            db.execute('CREATE TABLE orchestration_v2_projection_provider_turns (provider_turn_id TEXT, thread_id TEXT, '
                       'status TEXT)')
            db.execute('CREATE TABLE orchestration_v2_projection_runtime_requests (runtime_request_id TEXT, '
                       'thread_id TEXT, status TEXT)')
            db.execute('INSERT INTO projection_projects VALUES (?, ?, NULL)', ('p1', self.root))
            for tid, b in zip(names, names):
                db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL, ?)',
                           (tid, 'p1', json.dumps(dict(settled, worktreePath=os.path.join(trees, b), branch=b))))
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL, ?)',
                       ('br-settled', 'p1', json.dumps(dict(settled, worktreePath=None, branch='br-settled'))))
            for tid, parent, child in (('kid', 'wt-child', {}), ('old-kid', 'wt-done-child', settled)):
                db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL, ?)',
                           (tid, 'p1', json.dumps(dict(child, worktreePath=None, branch=None,
                                                       lineage={'parentThreadId': parent, 'rootThreadId': parent}))))
            db.executemany('INSERT INTO orchestration_v2_projection_provider_turns VALUES (?, ?, ?)',
                           [('u1', 'wt-running', 'running'), ('u2', 'wt-settled', 'completed'),
                            ('u3', 'wt-dirty', 'interrupted')])
            db.executemany('INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?, ?, ?)',
                           [('r1', 'wt-request', 'pending'), ('r2', 'wt-settled', 'resolved')])
            db.commit()
        finally:
            db.close()
        with open(os.path.join(db_dir, 'waits.json'), 'w') as f:
            json.dump({'version': 1, 'waits': [{'id': 'w1', 'threadId': 'wt-wait', 'state': 'waiting'},
                                               {'id': 'w2', 'threadId': 'wt-settled', 'state': 'delivered'}]}, f)
        self.env = dict(self.env, HOME=home)
        found = {f['text'].split(':')[0]: f for f in self.run_check('worktrees')}
        got = {k: v['id'] for k, v in found.items()}
        self.assertEqual(got, {
            'worktree of branch wt-settled': 'worktrees.merged',
            'worktree of branch wt-done-child': 'worktrees.merged',
            'branch br-settled': 'branches.merged',
            'worktree of branch wt-dirty': 'worktrees.dirty',
            'worktree of branch wt-running': 'worktrees.merged-in-use',
            'worktree of branch wt-request': 'worktrees.merged-in-use',
            'worktree of branch wt-wait': 'worktrees.merged-in-use',
            'worktree of branch wt-child': 'worktrees.merged-in-use'}, found)
        self.assertIn('worktree remove', found['worktree of branch wt-settled']['fix'])
        self.assertIn('branch -D', found['branch br-settled']['fix'])
        self.assertIn('draft.txt', found['worktree of branch wt-dirty']['text'])
        self.assertNotIn('thread', found['worktree of branch wt-dirty']['text'])
        # a waits file this check cannot read: it cannot tell, so nothing is offered for removal
        with open(os.path.join(db_dir, 'waits.json'), 'w') as f:
            f.write('{broken')
        found = {f['text'].split(':')[0]: f for f in self.run_check('worktrees')}
        self.assertIn('T3 state could not be read', found['worktree of branch wt-settled']['text'])
        self.assertNotIn('git ', found['worktree of branch wt-settled']['fix'])

    def test_a_delete_command_works_whatever_the_main_checkout_has_checked_out(self):
        """#2371: `git branch -d` checks a merge against HEAD or the branch's upstream, not against origin/main, so
        from a main checkout on a feature branch the suggested command failed. The command checks the merge the
        check checked, then deletes."""
        origin = os.path.join(self.tmp, 'origin.git')
        self.git(self.tmp, 'init', '-q', '--bare', origin)
        self.git(self.root, 'remote', 'add', 'origin', origin)
        self.git(self.root, 'push', '-q', 'origin', 'main')
        trees = os.path.join(self.tmp, 'trees')

        def landed(name):
            """A branch with a commit of its own on top of origin/main, pushed as origin's main: merged there, not
            in the local main."""
            self.git(self.root, 'fetch', '-q', 'origin')
            self.git(self.root, 'checkout', '-q', '-b', name, 'origin/main')
            self.git(self.root, 'branch', '--unset-upstream')
            self.write(f'{name}.txt', name)
            self.git(self.root, 'add', '.')
            self.git(self.root, 'commit', '-q', '-m', name)
            self.git(self.root, 'push', '-q', 'origin', f'{name}:main')
            self.git(self.root, 'checkout', '-q', 'main')
            self.git(self.root, 'fetch', '-q', 'origin')
        landed('landed')
        landed('landed-wt')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'landed-wt'), 'landed-wt')
        self.git(self.root, 'checkout', '-q', '-b', 'feature', 'main')
        found = {f['text'].split(':')[0]: f for f in self.run_check('worktrees')}
        self.assertEqual(found['branch landed']['id'], 'branches.merged')
        self.assertEqual(found['worktree of branch landed-wt']['id'], 'worktrees.merged')
        for k in ('branch landed', 'worktree of branch landed-wt'):
            r = subprocess.run(['sh', '-c', found[k]['fix']], capture_output=True, text=True, env=GIT_ENV)
            self.assertEqual(r.returncode, 0, (found[k]['fix'], r.stderr))
        self.assertEqual(self.git(self.root, 'branch', '--list', 'landed', 'landed-wt'), '')
        self.assertFalse(os.path.exists(os.path.join(trees, 'landed-wt')))
        # a branch that moved on since the check: the command refuses and deletes nothing
        self.git(self.root, 'checkout', '-q', 'main')
        landed('moved')
        self.git(self.root, 'checkout', '-q', 'feature')
        fix = {f['text'].split(':')[0]: f for f in self.run_check('worktrees')}['branch moved']['fix']
        self.git(self.root, 'checkout', '-q', 'moved')
        self.write('later.txt', 'later')
        self.git(self.root, 'add', '.')
        self.git(self.root, 'commit', '-q', '-m', 'later')
        self.git(self.root, 'checkout', '-q', 'feature')
        self.assertNotEqual(subprocess.run(['sh', '-c', fix], capture_output=True, env=GIT_ENV).returncode, 0)
        self.assertIn('moved', self.git(self.root, 'branch', '--list', 'moved'))

    def test_fix_safely_removes_only_clean_unused_github_merged_worktrees(self):
        """With fix=True (and not dryRun), clean unlocked worktrees whose PR GitHub confirms merged (including squash
        merges) and with no live process or live T3 thread are removed; dirty, locked, in-use, or unconfirmed ones stay."""
        import sqlite3
        origin = os.path.join(self.tmp, 'origin.git')
        self.git(self.tmp, 'init', '-q', '--bare', origin)
        self.git(self.root, 'remote', 'add', 'origin', origin)
        self.git(self.root, 'push', '-q', 'origin', 'main')
        self.git(self.root, 'fetch', '-q', 'origin')
        trees = os.path.join(self.tmp, 'trees')
        # 1. clean squash-merged PR worktree -> removed
        self.branch_with_commit('wt-squash')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-squash'), 'wt-squash')
        # 2. clean regular-merged PR worktree -> removed
        self.merged('wt-regular')
        self.git(self.root, 'push', '-q', 'origin', 'main')
        self.git(self.root, 'fetch', '-q', 'origin')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-regular'), 'wt-regular')
        # 3. dirty merged PR worktree -> kept
        self.branch_with_commit('wt-dirty')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-dirty'), 'wt-dirty')
        with open(os.path.join(trees, 'wt-dirty', 'untracked.txt'), 'w') as f:
            f.write('keep me')
        # 4. live process cwd inside merged PR worktree -> kept
        self.branch_with_commit('wt-proc')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-proc'), 'wt-proc')
        # 5. live T3 thread bound to merged PR worktree -> kept
        self.branch_with_commit('wt-t3')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-t3'), 'wt-t3')
        # 6. locked merged PR worktree -> kept
        self.branch_with_commit('wt-locked')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-locked'), 'wt-locked')
        self.git(self.root, 'worktree', 'lock', os.path.join(trees, 'wt-locked'))
        # 7. local-only merge without a GitHub PR -> kept
        self.merged('wt-local-only')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-local-only'), 'wt-local-only')
        # 8. clean merged PR worktree holding an ignored .env (git worktree remove would delete it) -> kept;
        # ignored build output (wt-squash's node_modules) keeps nothing
        with open(os.path.join(self.root, '.git', 'info', 'exclude'), 'a') as f:
            f.write('.env\nnode_modules/\n')
        self.branch_with_commit('wt-env')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'wt-env'), 'wt-env')
        with open(os.path.join(trees, 'wt-env', '.env'), 'w') as f:
            f.write('TOKEN=only-here')
        os.makedirs(os.path.join(trees, 'wt-squash', 'node_modules', 'pkg'))
        with open(os.path.join(trees, 'wt-squash', 'node_modules', 'pkg', 'index.js'), 'w') as f:
            f.write('')

        self.git(self.root, 'remote', 'set-url', 'origin', 'https://github.com/example-owner/app.git')
        prs = [
            {'number': 101 + i, 'headRefName': b, 'headRefOid': self.git(self.root, 'rev-parse', f'refs/heads/{b}'),
             'isCrossRepository': False, 'state': 'MERGED'}
            for i, b in enumerate(('wt-squash', 'wt-regular', 'wt-dirty', 'wt-proc', 'wt-t3', 'wt-locked', 'wt-env'))
        ]
        gh = self.script('gh', f'import json; print(json.dumps({prs!r}))')

        home = os.path.join(self.tmp, 't3home')
        db_dir = os.path.join(home, '.t3', 'userdata')
        os.makedirs(db_dir)
        db = sqlite3.connect(os.path.join(db_dir, 'statev2.sqlite'))
        try:
            db.execute('CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, workspace_root TEXT, deleted_at TEXT)')
            db.execute('CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT PRIMARY KEY, project_id TEXT, '
                       'archived_at TEXT, deleted_at TEXT, payload_json TEXT)')
            db.execute('INSERT INTO projection_projects VALUES (?, ?, NULL)', ('p1', self.root))
            db.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, NULL, ?)',
                       ('t1', 'p1', json.dumps({'worktreePath': os.path.join(trees, 'wt-t3'), 'branch': 'wt-t3'})))
            db.commit()
        finally:
            db.close()

        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                cwd=os.path.join(trees, 'wt-proc'),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def stop():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self.addCleanup(stop)
        self.env = dict(self.env, HOME=home)

        # dryRun never removes anything even with fix=True
        dry = self.run_check('worktrees', fix=True, gh=gh, dryRun=True)
        self.assertNotIn('worktrees.removed', self.ids(dry))
        self.assertTrue(os.path.isdir(os.path.join(trees, 'wt-squash')))
        self.assertTrue(os.path.isdir(os.path.join(trees, 'wt-regular')))

        # real fix run removes only wt-squash and wt-regular
        found = self.run_check('worktrees', fix=True, gh=gh)
        removed = {f['where'] for f in found if f['id'] == 'worktrees.removed'}
        self.assertEqual(removed, {os.path.join(trees, 'wt-squash'), os.path.join(trees, 'wt-regular')})
        self.assertFalse(os.path.exists(os.path.join(trees, 'wt-squash')))
        self.assertFalse(os.path.exists(os.path.join(trees, 'wt-regular')))
        for kept in ('wt-dirty', 'wt-proc', 'wt-t3', 'wt-locked', 'wt-local-only', 'wt-env'):
            self.assertTrue(os.path.isdir(os.path.join(trees, kept)), kept)
        env = [f for f in found if f['where'] == os.path.join(trees, 'wt-env')]
        self.assertEqual([f['id'] for f in env], ['worktrees.merged'], env)
        self.assertIn('ignored files that are only here (1: .env)', env[0]['text'])
        # local branches stay untouched; repeat run is idempotent (no more removals)
        branches = self.git(self.root, 'branch', '--list')
        self.assertIn('wt-squash', branches)
        self.assertIn('wt-regular', branches)
        again = self.run_check('worktrees', fix=True, gh=gh)
        self.assertNotIn('worktrees.removed', self.ids(again))

    def test_a_repos_option_under_home_stays_expandable_in_hints(self):
        """A repos option given as ~/... is quoted after its ~/, so the hint still works when pasted."""
        import shlex
        home = os.path.join(self.tmp, 'home')
        os.makedirs(home)
        os.rename(self.root, os.path.join(home, 'my repo'))
        self.root = os.path.join(home, 'my repo')
        self.merged('plain')
        self.env = dict(self.env, HOME=home)
        found = {f['id']: f for f in self.run_check('worktrees', {'repos': ['~/my repo']})}
        fix = found['branches.merged']['fix']
        self.assertTrue(fix.startswith("git -C ~/'my repo' merge-base --is-ancestor refs/heads/plain main && "
                                       "git -C ~/'my repo' branch -D plain"), fix)
        self.assertEqual(shlex.split(fix)[2], '~/my repo')

    def test_fix_hints_quote_names(self):
        """Git allows $, ;, ( and quotes in branch names: a hint is a command a person (or later an agent) may run,
        so every name in it is quoted."""
        import shlex
        name = "a;b$(c)'d`e`"
        self.merged(name)
        trees = os.path.join(self.tmp, 'my trees')
        self.git(self.root, 'worktree', 'add', '-q', os.path.join(trees, 'x'), name)
        self.merged('plain')
        found = {f['id']: f for f in self.run_check('worktrees')}
        self.assertEqual(shlex.split(found['worktrees.merged']['fix']),
                         ['git', '-C', self.root, 'merge-base', '--is-ancestor', f'refs/heads/{name}', 'main', '&&',
                          'git', '-C', self.root, 'worktree', 'remove', os.path.join(trees, 'x'), '&&', 'git', '-C',
                          self.root, 'branch', '-D', name])
        self.assertEqual(shlex.split(found['branches.merged']['fix']),
                         ['git', '-C', self.root, 'merge-base', '--is-ancestor', 'refs/heads/plain', 'main', '&&',
                          'git', '-C', self.root, 'branch', '-D', 'plain'])

    def test_missing_and_not_a_repo(self):
        os.makedirs(os.path.join(self.tmp, 'plain'))
        found = self.run_check('worktrees', {'repos': [os.path.join(self.tmp, 'plain'),
                                                       os.path.join(self.tmp, 'none')]})
        self.assertEqual(self.ids(found), ['worktrees.not-a-repo', 'worktrees.repo-missing'])

    def test_an_empty_repo_with_no_commits(self):
        empty = os.path.join(self.tmp, 'empty')
        os.makedirs(empty)
        self.git(empty, 'init', '-q', '-b', 'main')
        self.assertEqual(self.run_check('worktrees', {'repos': [empty]}), [])


class WorkflowsOff(Check):

    def fake_gh(self, workflows, code=0):
        return self.script('gh', f'''
            import json, sys
            assert sys.argv[1:] == ['api', 'repos/example-owner/app/actions/workflows?per_page=100'], sys.argv
            if {code}:
                sys.stderr.write('HTTP 403: API rate limit exceeded\\n')
                sys.exit({code})
            print(json.dumps({{"total_count": 3, "workflows": {workflows!r}}}))
        ''')

    def test_off_workflows_are_reported_and_ignored_ones_not(self):
        gh = self.fake_gh([{'name': 'CI', 'path': '.github/workflows/ci.yml', 'state': 'active'},
                           {'name': 'Old', 'path': '.github/workflows/old.yml', 'state': 'disabled_manually'},
                           {'name': 'Nightly', 'path': '.github/workflows/nightly.yml',
                            'state': 'disabled_inactivity'},
                           {'name': 'Pages', 'path': 'dynamic/pages/pages-build-deployment', 'state': 'disabled'}])
        found = self.run_check('workflows-off', {'ignore': ['old.yml']}, gh=gh)
        self.assertEqual([(f['id'], f['text']) for f in found],
                         [('workflows.off', 'workflow Nightly is disabled_inactivity')])
        self.assertIn('gh workflow enable nightly.yml -R example-owner/app', found[0]['fix'])

    def test_the_fix_hint_quotes_the_workflow_name(self):
        import shlex
        gh = self.fake_gh([{'name': 'X', 'path': '.github/workflows/$(touch x);y.yml', 'state': 'disabled_manually'}])
        found = self.run_check('workflows-off', gh=gh)
        hint = found[0]['fix'].split(' (or ')[0]
        self.assertEqual(shlex.split(hint), ['gh', 'workflow', 'enable', '$(touch x);y.yml', '-R', 'example-owner/app'])

    def test_a_gh_failure_fails_the_check(self):
        self.run_check('workflows-off', gh=self.fake_gh([], code=1), code=1)
        self.assertIn('rate limit', self.last_stderr)

    def test_no_repo_is_a_note(self):
        self.assertEqual(self.ids(self.run_check('workflows-off', repo='')), ['workflows.no-repo'])


class WaitingList(Check):

    def test_check_again_when_a_linked_decision_or_change_overtook_the_question(self):
        issues = [{'number': n, 'title': title, 'body': '', 'created_at': '2026-10-01', 'comments': 0}
                  for n, title in enumerate(('Keep the rule from #7?', 'Keep `src/limits.ts`?',
                                             'Reversible technical choice', 'Does #8 still apply?'), 1)]
        pages = {'issues?state=open&labels=review&per_page=100': [issues],
                 'issues/7': {'number': 7, 'comments': 1},
                 'issues/7/comments?per_page=100': [[{'id': 42, 'created_at': '2026-10-02',
                                                       'author_association': 'OWNER', 'body': 'Owner decision: yes'}]],
                 'issues/8': {'number': 8, 'comments': 0, 'closed_at': '2026-09-10'},
                 'commits?path=src%2Flimits.ts&since=2026-10-01&per_page=1': [{'sha': 'abc'}]}
        gh = self.script('gh', f'''
            import sys, json
            assert sys.argv[1] == 'api' and '-X' not in sys.argv
            print(json.dumps({pages!r}[sys.argv[-1].split('/', 3)[-1]]))
        ''')
        findings = self.run_check('waiting-list', {'label': 'review'}, gh=gh, fix=True)
        self.assertEqual([(f['where'], f['id']) for f in findings],
                         [('#1', 'waiting-list.check-again'), ('#2', 'waiting-list.check-again'),
                          ('#3', 'waiting-list.orchestrator')])
        self.assertNotIn('src/limits', str(findings))
        offline = self.script('offline', 'raise SystemExit(1)')
        self.run_check('waiting-list', gh=offline, code=1)

        # On the server's own machine the page gets the same flags, and a failed read keeps them.
        import sqlite3
        sqlite3.connect(os.path.join(self.root, 'statev2.sqlite')).executescript("""
            CREATE TABLE orchestration_v2_projection_threads (thread_id, project_id, deleted_at, archived_at);
            CREATE TABLE orchestration_v2_projection_turn_items (thread_id, turn_item_id, type, status, payload_json);
        """)
        local = {'label': 'review', 'stateDir': self.root, 'projectId': 'one'}
        self.run_check('waiting-list', local, gh=gh, dryRun=True)
        folder = os.path.join(self.root, 'question-checks')
        self.assertFalse(os.path.exists(folder))
        self.run_check('waiting-list', local, gh=gh)
        self.run_check('waiting-list', local, gh=offline, code=1)
        self.assertEqual(os.listdir(folder), ['example-owner__app.json'])
        with open(os.path.join(folder, 'example-owner__app.json'), encoding='utf-8') as source:
            saved = json.load(source)
        self.assertEqual((saved['version'], saved['repository']), (1, 'example-owner/app'))
        self.assertEqual(saved['questions'], [{'number': 1, 'reason': 'issue-decided', 'issue': 7},
                                              {'number': 2, 'reason': 'file-changed'}])

    def test_only_old_open_cards_without_a_recent_run_in_the_asking_chat(self):
        import sqlite3
        options = {'stateDir': self.root, 'projectId': 'one'}
        path = os.path.join(self.root, 'statev2.sqlite')
        self.run_check('waiting-list', options, repo='', code=1)
        self.assertFalse(os.path.exists(path))
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_threads (thread_id, project_id, deleted_at, archived_at);
            CREATE TABLE orchestration_v2_projection_turn_items (thread_id, turn_item_id, type, status, payload_json);
            CREATE TABLE orchestration_v2_projection_messages (thread_id, run_id, created_at, search_text, payload_json);
            INSERT INTO orchestration_v2_projection_threads VALUES
                ('chat', 'one', NULL, NULL), ('other', 'two', NULL, NULL), ('old', 'one', NULL, 'yesterday');
        """)
        db.commit()
        self.assertEqual(self.run_check('waiting-list', options, repo=''), [])
        now = datetime.datetime.now(datetime.timezone.utc)
        old = now - datetime.timedelta(days=8)
        for key in ('waiting-link', 'recent-link'):
            db.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES ('chat', ?, 'link_request', 'waiting', ?)",
                       (key, json.dumps({'startedAt': old.isoformat(), 'hint': 'private'})))
        for when, text in ((old, 'waiting-link'), (now, 'recent-link and recent-step'), (now, 'unrelated activity')):
            db.execute("INSERT INTO orchestration_v2_projection_messages VALUES ('chat', 'run', ?, NULL, ?)",
                       (when.isoformat(), json.dumps({'text': text})))
        db.commit()
        db.close()
        steps = [{'id': key, 'threadId': thread, 'createdAt': when.timestamp() * 1000, 'state': state}
                 for key, thread, when, state in [('abandoned', 'chat', old, 'open'), ('new', 'chat', now, 'open'),
                                                 ('recent-step', 'chat', old, 'open'), ('archived', 'old', old, 'open'),
                                                 ('elsewhere', 'other', old, 'open'), ('settled', 'chat', old, 'done')]]
        self.write('needs-you-steps.json', json.dumps({'version': 1, 'steps': steps}))
        for _ in range(2):
            found = self.run_check('waiting-list', options, repo='', fix=True)
            self.assertEqual(self.ids(found), ['waiting-list.link', 'waiting-list.step'])
            self.assertEqual({f['where'].split()[-1] for f in found}, {'abandoned', 'waiting-link'})
            self.assertNotIn('private', str(found))
        self.write('needs-you-steps.json', '{"version": 0}')
        self.run_check('waiting-list', options, repo='', code=1)


class LabelHygiene(Check):

    def fake_gh(self, issues, code=0):
        return self.script('gh', f'''
            import json, sys
            assert sys.argv[1:4] == ['api', '--paginate', 'repos/example-owner/app/issues?state=open&per_page=100'], sys.argv
            if {code}:
                sys.stderr.write('HTTP 502: Bad Gateway\\n')
                sys.exit({code})
            for i in {issues!r}:
                print(json.dumps(i))
        ''')

    def test_flagged_and_unlabelled_issues_are_reported_by_number(self):
        """#1255 S4. State question: a clean repository, a failed read and no repository each say so, never "fine"."""
        gh = self.fake_gh([{'number': 4, 'labels': ['type:bug', 'Status:Needs-Labels']}, {'number': 9, 'labels': []},
                           {'number': 2, 'labels': ['status:needs-labels']},
                           {'number': 5, 'labels': ['type:bug', 'size:small', 'area:ci']}])
        found = self.run_check('label-hygiene', gh=gh)
        self.assertEqual([(f['id'], f['where'], f['text']) for f in found], [
            ('label-hygiene.needs-labels', 'example-owner/app', '2 open issues still lack a required label: #2, #4'),
            ('label-hygiene.unlabelled', 'example-owner/app',
             '1 open issue has no label at all, not even status:needs-labels: #9')])
        self.assertEqual(self.run_check('label-hygiene', gh=self.fake_gh([{'number': 5, 'labels': ['type:bug']}])), [])
        self.run_check('label-hygiene', gh=self.fake_gh([], code=1), code=1)
        self.assertIn('Bad Gateway', self.last_stderr)
        self.assertEqual(self.ids(self.run_check('label-hygiene', repo='')), ['label-hygiene.no-repo'])


class WorkflowsOffKeepOn(Check):
    """workflows-off with keepOnStatus: the daily report shows each keep-on entry of the check's repositories."""

    APP = [{'name': 'CI', 'path': '.github/workflows/ci.yml', 'state': 'active'},
           {'name': 'Old', 'path': '.github/workflows/Old.yml', 'state': 'disabled_manually'},
           {'name': 'Nightly', 'path': '.github/workflows/nightly.yml', 'state': 'disabled_inactivity'},
           {'name': 'Docs', 'path': '.github/workflows/docs.yml', 'state': 'disabled_manually'}]

    def fake_gh(self, by_repo):
        return self.script('gh', f'''
            import json, sys
            by_repo = {by_repo!r}
            repo = sys.argv[2][len('repos/'):-len('/actions/workflows?per_page=100')]
            print(json.dumps({{"workflows": by_repo[repo]}}))
        ''')

    def status(self, targets, warnings=(), minutes_ago=1, **more):
        at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
        path = os.path.join(self.tmp, 'keep-on-status.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'at': at.strftime('%Y-%m-%dT%H:%M:%SZ'), 'ok': True, 'config': '/x.json',
                       'targets': targets, 'warnings': list(warnings), **more}, f)
        return path

    def run_keep_on(self, path, by_repo=None, **options):
        repos = sorted(by_repo or {'example-owner/app': self.APP})
        return self.run_check('workflows-off', {'repos': repos, 'keepOnStatus': path, **options},
                              gh=self.fake_gh(by_repo or {'example-owner/app': self.APP}))

    def found(self, found):
        return sorted((f['id'], f['severity'], f['where'], f['text']) for f in found)

    def test_an_off_workflow_keep_on_means_off_is_a_note_with_its_reason(self):
        found = self.run_keep_on(self.status({
            'example-owner/app *': {'result': 'on', 'message': 'active'},
            'example-owner/app old.yml': {'result': 'off', 'message': 'disabled_manually, as meant: replaced by CI'},
            'example-owner/app ci.yml': {'result': 'on', 'message': 'active'}}))
        meant = [f for f in found if f['id'] == 'workflows.off-meant']
        self.assertEqual([(f['severity'], f['where'], f['text']) for f in meant], [
            ('info', 'example-owner/app: .github/workflows/Old.yml',
             'workflow Old is off on purpose (keep-on\'s "off" list): disabled_manually, as meant: replaced by CI')])
        self.assertEqual(sorted(f['where'] for f in found if f['id'] == 'workflows.off'),
                         ['example-owner/app: .github/workflows/docs.yml',
                          'example-owner/app: .github/workflows/nightly.yml'])

    def test_a_held_workflow_says_keep_on_holds_it(self):
        held = 'disabled_manually at the first pass: not turned on until it is in "off" or the owner runs ...'
        found = self.run_keep_on(self.status({'example-owner/app *': {'result': 'on', 'message': 'active'},
                                              'example-owner/app docs.yml': {'result': 'held', 'message': held}}))
        docs = [f for f in found if f['where'].endswith('docs.yml')]
        self.assertEqual([(f['id'], f['text']) for f in docs],
                         [('workflows.off', f'workflow Docs is disabled_manually; keep-on holds it: {held}')])
        self.assertIn('"off" list with the reason', docs[0]['fix'])
        self.assertIn('gh workflow enable docs.yml -R example-owner/app', docs[0]['fix'])

    def test_errors_pauses_and_warnings_of_these_repositories_only(self):
        path = self.status({
            'example-owner/app *': {'result': 'error', 'message': 'cannot list the workflows: HTTP 403'},
            'example-owner/lib deploy.yml': {'result': 'paused', 'message': 'GitHub API budget: paused until X'},
            'other-owner/web *': {'result': 'error', 'message': 'not this project'}},
            warnings=['Example-Owner/App: "off" names gone.yml, which is not in the repository',
                      'other-owner/web: "off" names x.yml, which is not in the repository'])
        found = self.run_keep_on(path, {'example-owner/app': [], 'example-owner/lib': []})
        self.assertEqual(self.found(found), [
            ('workflows.keep-on-error', 'warn', 'example-owner/app (every workflow)',
             'keep-on cannot keep it on: cannot list the workflows: HTTP 403'),
            ('workflows.keep-on-paused', 'info', 'example-owner/lib deploy.yml',
             'keep-on is paused: GitHub API budget: paused until X'),
            ('workflows.keep-on-warning', 'info', 'keep-on-status.json',
             'keep-on: Example-Owner/App: "off" names gone.yml, which is not in the repository')])

    def test_a_repository_keep_on_has_no_entry_for_is_a_note(self):
        ci = [{'name': 'CI', 'path': '.github/workflows/ci.yml', 'state': 'active'}]
        found = self.run_keep_on(self.status({'example-owner/app ci.yml': {'result': 'on', 'message': 'active'}}),
                                 {'example-owner/app': ci, 'example-owner/lib': ci})
        self.assertEqual([(f['id'], f['where']) for f in found], [('workflows.keep-on-none', 'example-owner/lib')])

    def test_a_repository_without_workflow_files_needs_no_entry(self):
        # an `every` entry whose repository has no workflow files left writes no target: nothing is missing
        ci = [{'name': 'CI', 'path': '.github/workflows/ci.yml', 'state': 'active'}]
        found = self.run_keep_on(self.status({'example-owner/app ci.yml': {'result': 'on', 'message': 'active'}}),
                                 {'example-owner/app': ci, 'example-owner/lib': []})
        self.assertEqual(found, [])

    def test_a_pass_that_broke_or_a_refused_config_is_one_warning_with_its_error(self):
        now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        broke = {'version': 1, 'at': now, 'ok': False, 'error': 'RuntimeError: boom', 'targets': {}}
        home = os.path.expanduser('~')
        refused = {'version': 1, 'at': now, 'ok': False, 'error': f'{home}/kick.json: keepOn[0]: bad', 'entries': {}}
        for status, error in ((broke, 'RuntimeError: boom'), (refused, '~/kick.json: keepOn[0]: bad')):
            path = os.path.join(self.tmp, 'keep-on-status.json')
            with open(path, 'w') as f:
                json.dump(status, f)
            found = self.run_keep_on(path)
            self.assertEqual(self.ids(found), ['workflows.keep-on-failed'] + ['workflows.off'] * 3, error)
            failed = found[0]
            self.assertEqual((failed['severity'], failed['where']), ('warn', 'keep-on-status.json'))
            self.assertIn(error, failed['text'])

    def test_a_last_pass_in_the_future_is_a_warning(self):
        targets = {'example-owner/app *': {'result': 'on', 'message': 'active'}}
        self.assertEqual(self.run_keep_on(self.status(targets, minutes_ago=-3), {'example-owner/app': []}), [])
        found = self.run_keep_on(self.status(targets, minutes_ago=-60), {'example-owner/app': []})
        self.assertEqual(self.ids(found), ['workflows.keep-on-future'])
        self.assertEqual((found[0]['severity'], found[0]['where']), ('warn', 'keep-on-status.json'))
        self.assertIn('in the future', found[0]['text'])

    def test_the_status_path_is_never_shown(self):
        # the report goes to a public issue: the file's folder (a home path) must not show in it
        missing = os.path.join(self.tmp, 'missing.json')
        old = self.status({}, minutes_ago=60, warnings=['example-owner/app: a warning'])
        for path, name in ((missing, 'missing.json'), (old, 'keep-on-status.json')):
            found = self.run_keep_on(path, {'example-owner/app': []})
            self.assertTrue(found, path)
            for f in found:
                self.assertNotIn(self.tmp, json.dumps(f), f)
            self.assertEqual({f['where'] for f in found}, {name})

    def test_an_old_last_pass_means_keep_on_has_stopped(self):
        targets = {'example-owner/app *': {'result': 'on', 'message': 'active'}}
        self.assertEqual(self.run_keep_on(self.status(targets, minutes_ago=29), {'example-owner/app': []}), [])
        found = self.run_keep_on(self.status(targets, minutes_ago=31), {'example-owner/app': []})
        self.assertEqual(self.ids(found), ['workflows.keep-on-stale'])
        self.assertIn('keep-on has stopped', found[0]['text'])
        self.assertEqual(self.ids(self.run_keep_on(self.status(targets, minutes_ago=31), {'example-owner/app': []},
                                                   keepOnMaxAgeMinutes=60)), [])

    def test_a_missing_or_broken_status_is_a_warning_and_the_off_workflows_still_show(self):
        broken = os.path.join(self.tmp, 'broken.json')
        with open(broken, 'w') as f:
            f.write('{"version": 1, "at": ')
        other = self.status({}, version=2)
        for path in (os.path.join(self.tmp, 'missing.json'), broken, other):
            found = self.run_keep_on(path)
            self.assertEqual(self.ids(found), ['workflows.keep-on-unreadable'] + ['workflows.off'] * 3, path)
        self.assertIn('version 2, this check reads 1', [f['text'] for f in found if 'keep-on' in f['id']][0])

    def test_bad_options_fail_the_check(self):
        for options, why in (({'keepOnStatus': 'relative/status.json'}, 'absolute path'),
                             ({'keepOnStatus': '/x.json', 'keepOnMaxAgeMinutes': 0}, '1 to 10080'),
                             ({'keepOnStatus': '/x.json', 'keepOnMaxAgeMinutes': '30'}, '1 to 10080')):
            self.run_check('workflows-off', options, gh=self.fake_gh({}), code=1)
            self.assertIn(why, self.last_stderr)


class InstallDrift(Check):

    def setUp(self):
        super().setUp()
        self.prefix = os.path.join(self.tmp, 'host')
        os.makedirs(self.prefix + '/etc/kit-a')
        os.makedirs(self.prefix + '/opt/kit-a/versions/' + 'a' * 40)
        os.symlink('/opt/kit-a/versions/' + 'a' * 40, self.prefix + '/opt/kit-a/current')
        with open(self.prefix + '/opt/kit-a/tool', 'w') as f:
            f.write('tool')
        good = hashlib.sha256(b'tool').hexdigest()
        self.rows = [('/opt/kit-a/current', 'link', '/opt/kit-a/versions/' + 'a' * 40),
                     ('/opt/kit-a/tool', 'file', good)]
        self.record()

    def record(self, extra=()):
        with open(self.prefix + '/etc/kit-a/installed.tsv', 'w') as f:
            f.write('# path\tkind\twant\n')
            for row in list(self.rows) + list(extra):
                f.write('\t'.join(row) + '\n')

        self.env = {'GARDENER_TEST_PREFIX': self.prefix}

    def opts(self, **kw):
        return dict({'etc': '/etc'}, **kw)

    def test_as_installed_no_findings(self):
        self.assertEqual(self.run_check('install-drift', self.opts()), [])

    def test_changed_files_and_links_and_bad_rows(self):
        with open(self.prefix + '/opt/kit-a/tool', 'w') as f:
            f.write('changed by hand')
        self.record([('/opt/kit-a/gone', 'file', '0' * 64), ('a', 'b')])
        found = self.run_check('install-drift', self.opts())
        self.assertEqual(self.ids(found), ['install-drift.changed'])
        self.assertIn('3 installed path(s)', found[0]['text'])
        self.assertEqual(found[0]['severity'], 'error')

    def test_old_release_and_missing_record(self):
        found = self.run_check('install-drift', self.opts(release='b' * 40, kits=['kit-a', 'kit-b']))
        self.assertEqual(self.ids(found), ['install-drift.no-record', 'install-drift.old-release'])
        self.assertEqual(self.run_check('install-drift', self.opts(release='a' * 40)), [])

    def test_gh_apps_rows_have_six_columns(self):
        self.record([('/opt/kit-a/tool', 'file', 'root', 'root', '0644',
                      hashlib.sha256(b'tool').hexdigest())])
        self.assertEqual(self.run_check('install-drift', self.opts()), [])

    def test_no_kits_installed(self):
        self.env = {'GARDENER_TEST_PREFIX': os.path.join(self.tmp, 'none')}
        self.assertEqual(self.run_check('install-drift', {'etc': '/etc'}), [])

    def test_a_prefix_option_is_not_read(self):
        """The folder everything is read under is for tests only, so it is an env var, not a check option."""
        self.env = {}                                     # kit-a's record is only under the prefix
        found = self.run_check('install-drift', {'etc': '/etc', 'prefix': self.prefix, 'kits': ['kit-a']})
        self.assertEqual(self.ids(found), ['install-drift.no-record'])
        self.env = {'GARDENER_TEST_PREFIX': self.prefix}
        self.assertEqual(self.run_check('install-drift', self.opts(kits=['kit-a'])), [])

    def test_claude_settings_check_runs_when_set(self):
        """The claude-settings kit has no install record: its own `check` is run, a file not in step is an error."""
        tool = os.path.join(os.path.dirname(gf.KIT), 'claude-settings', 'bin', 'claude-settings')
        config = self.write('cs.json', json.dumps({'version': 1, 'settings': {'disableClaudeAiConnectors': True}}))
        settings = self.write('home/settings.json', json.dumps({'env': {'TOKEN': 'secret-value'}}))
        opts = self.opts(claudeSettings={'command': tool, 'config': config, 'files': [settings]})
        found = self.run_check('install-drift', opts)
        self.assertEqual(self.ids(found), ['install-drift.claude-settings'])
        self.assertEqual(found[0]['severity'], 'error')
        self.assertIn('not in step: disableClaudeAiConnectors', found[0]['text'])
        self.assertNotIn('secret-value', json.dumps(found))
        self.write('home/settings.json', json.dumps({'disableClaudeAiConnectors': True}))
        self.assertEqual(self.run_check('install-drift', opts), [])
        found = self.run_check('install-drift', self.opts(claudeSettings={'command': '/nowhere/claude-settings',
                                                                          'config': config}))
        self.assertEqual(self.ids(found), ['install-drift.claude-settings-missing'])

    def test_a_user_copy_older_than_main_is_reported(self):
        src = os.path.join(self.tmp, 'src')
        os.makedirs(os.path.join(src, 'bin'))
        with open(os.path.join(src, 'bin', 'tool'), 'w') as f:
            f.write('new\n')
        self.git(src, 'init', '-q')
        self.git(src, 'add', '-A')
        self.git(src, 'commit', '-q', '-m', 'tool')
        if not os.path.isdir(os.path.join(self.root, '.git')):
            self.git(self.root, 'init', '-q')
        self.git(self.root, 'fetch', '-q', src, '+HEAD:refs/remotes/origin/main')
        os.makedirs(self.prefix + '/home/u/tool')
        with open(self.prefix + '/home/u/tool/tool', 'w') as f:
            f.write('old\n')
        opts = self.opts(userCopies={'/home/u/tool/tool': 'bin/tool'})
        found = self.run_check('install-drift', opts)
        self.assertEqual((self.ids(found), found[0]['severity']), (['install-drift.user-copy'], 'warn'))
        with open(self.prefix + '/home/u/tool/tool', 'w') as f:
            f.write('new\n')
        self.assertEqual(self.run_check('install-drift', opts), [])

    @unittest.skipIf(os.geteuid() == 0, 'root reads everything')
    def test_unreadable_paths_are_a_note_not_drift(self):
        os.makedirs(self.prefix + '/opt/kit-a/private')
        with open(self.prefix + '/opt/kit-a/private/key', 'w') as f:
            f.write('k')
        os.chmod(self.prefix + '/opt/kit-a/private', 0)
        self.addCleanup(os.chmod, self.prefix + '/opt/kit-a/private', 0o755)
        self.record([('/opt/kit-a/private/key', 'file', '0' * 64)])
        found = self.run_check('install-drift', self.opts())
        self.assertEqual(self.ids(found), ['install-drift.unreadable'])

    @unittest.skipIf(os.geteuid() == 0, 'root reads everything')
    def test_a_path_its_record_keeps_from_this_user_is_no_note(self):
        """#1265: the gh-apps sudoers file (root 440) was a daily note, though its own row says no one else reads it."""
        os.makedirs(self.prefix + '/etc/sudoers.d')
        with open(self.prefix + '/etc/sudoers.d/kit-a', 'w') as f:
            f.write('k')
        os.chmod(self.prefix + '/etc/sudoers.d', 0)
        self.addCleanup(os.chmod, self.prefix + '/etc/sudoers.d', 0o755)
        self.record([('/etc/sudoers.d/kit-a', 'file', 'root', 'root', '440', '0' * 64)])
        self.assertEqual(self.run_check('install-drift', self.opts()), [])
        self.record([('/etc/sudoers.d/kit-a', 'file', 'root', 'root', '444', '0' * 64)])  # others may read it
        found = self.run_check('install-drift', self.opts())
        self.assertEqual(self.ids(found), ['install-drift.unreadable'])


class UsagePace(Check):
    """usage-pace reads only the usage-pace.json the T3 server writes (apps/server/src/fork/fleetUsage/usagePace.ts)."""

    def pace_file(self, *accounts, text=None):
        path = os.path.join(self.tmp, 'userdata', 'usage-pace.json')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text if text is not None else json.dumps(
                {'version': 1, 'writtenAt': '2026-11-23T10:00:00.000Z', 'accounts': list(accounts)}))
        return path

    def account(self, key, used, elapsed, verdict='ahead', reset_hours=48, standing=None, **more):
        resets = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=reset_hours)
        window = {'id': 'seven_day', 'kind': 'weekly', 'label': 'Weekly', 'verdict': verdict, 'usedPercent': used,
                  'elapsedPercent': elapsed, 'aheadPoints': used - elapsed, 'resetsAt': resets.isoformat()}
        return {'key': key, 'driver': 'claudeAgent', 'standing': standing or verdict.replace('onPace', 'room'),
                'checkedAt': '2026-11-23T09:59:00.000Z', 'windows': [window], **more}

    def test_an_account_ahead_by_more_than_the_threshold_is_one_warning(self):
        path = self.pace_file(self.account('a' * 32, 50, 25), self.account('b' * 32, 30, 25))
        found = self.run_check('usage-pace', {'file': path})
        self.assertEqual(self.ids(found), ['usage-pace.ahead', 'usage-pace.summary'])
        [warn] = [f for f in found if f['severity'] == 'warn']
        self.assertEqual(warn['text'], 'claudeAgent account aaaaaaaa is 25 points ahead of pace: Weekly 50% used with '
                                       '25% of the window gone (read 2026-11-23 09:59 UTC)')
        self.assertEqual(self.ids(self.run_check('usage-pace', {'file': path, 'aheadPoints': 30})),
                         ['usage-pace.summary'])

    def test_a_torn_file_is_unreadable_never_zero(self):
        whole = json.dumps({'version': 1, 'writtenAt': '2026-11-23T10:00:00.000Z',
                            'accounts': [self.account('a' * 32, 50, 25)]})
        for text in (whole[:len(whole) // 2], '', json.dumps({'version': 2, 'accounts': []})):
            with self.subTest(text=text[:20]):
                found = self.run_check('usage-pace', {'file': self.pace_file(text=text)})
                self.assertEqual([(f['id'], f['severity']) for f in found], [('usage-pace.unreadable', 'warn')])

    def test_no_read_is_no_data_and_a_read_of_a_reset_window_is_stale(self):
        never = {'key': 'c' * 32, 'driver': 'codex', 'standing': 'unknown', 'unknownReason': 'noReading',
                 'checkedAt': None, 'windows': []}
        path = self.pace_file(never, self.account('d' * 32, 90, 10, reset_hours=-1))
        found = self.run_check('usage-pace', {'file': path})
        self.assertEqual(self.ids(found), ['usage-pace.no-data', 'usage-pace.stale', 'usage-pace.summary'])
        self.assertEqual(found[-1]['text'], '2 accounts (written 2026-11-23 10:00 UTC): 0 ahead of pace by more than '
                                            '20 points, 0 within it, 1 no data, 1 stale, 0 without limits')

    def test_no_file_is_a_note(self):
        found = self.run_check('usage-pace', {'file': os.path.join(self.tmp, 'none', 'usage-pace.json')})
        self.assertEqual([(f['id'], f['severity']) for f in found], [('usage-pace.no-file', 'info')])


class EfficiencyDone(Check):
    """#2388: an efficiency issue is done only when a merged pull request closed it, the change runs on this machine
    (each kit it changed runs a release with its merge) and it names what enforces it (`Enforced by: <path>`)."""

    def setUp(self):
        super().setUp()
        self.git(self.root, 'init', '-q', '-b', 'main')
        self.write('fork-kit/kit-a/tool', 'v1')
        self.write('fork-kit/kit-a/tests/guard.test.py', 'test')
        self.write('fork-kit/kit-b/tool', 'v1')
        self.write('apps/server/x.ts', 'x')
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '-m', 'base')
        self.old = self.git(self.root, 'rev-parse', 'HEAD')
        self.kit_merge = self.commit('fork-kit/kit-a/tool', 'v2')
        self.kit_b_merge = self.commit('fork-kit/kit-b/tool', 'v2')
        self.app_merge = self.commit('apps/server/x.ts', 'y')
        self.git(self.root, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.prefix = os.path.join(self.tmp, 'host')
        self.env = {'GARDENER_TEST_PREFIX': self.prefix}
        self.release_a = self.release(self.kit_merge)
        self.install('kit-a', self.release_a)
        self.install('kit-b', self.release(None))

    def release(self, source):
        """A release commit as fork-ci-release.py makes it: on its own branch (not a descendant of main), naming
        its main commit on a Fork-CI-Source line (none: an old release that names nothing)."""
        tree = self.git(self.root, 'rev-parse', f'{source or "HEAD"}^{{tree}}')
        body = 'ci/v9: fork-ci from main' + (f' {source}\n\nFork-CI-Source: {source}\n' if source else '\n')
        return self.git(self.root, 'commit-tree', tree, '-m', body)

    def commit(self, rel, text):
        self.write(rel, text)
        self.git(self.root, 'commit', '-q', '-am', rel)
        return self.git(self.root, 'rev-parse', 'HEAD')

    def install(self, etc_name, release):
        os.makedirs(os.path.join(self.prefix, 'etc', etc_name), exist_ok=True)
        with open(os.path.join(self.prefix, 'etc', etc_name, 'installed.tsv'), 'w') as f:
            f.write(f'/usr/local/libexec/{etc_name}/current\tlink\t/usr/local/libexec/{etc_name}/versions/{release}\n')

    def issue(self, n, closer=None, reason='COMPLETED', body='', comments=()):
        return {'number': n, 'title': f'issue {n}', 'stateReason': reason, 'closedAt': '2026-11-20T10:00:00Z',
                'body': body, 'comments': {'nodes': [{'body': c} for c in comments]},
                'timelineItems': {'nodes': [{'closer': closer}]}}

    def pr(self, n, oid, body='', merged=True):
        return {'__typename': 'PullRequest', 'number': n, 'merged': merged, 'body': body,
                'mergeCommit': {'oid': oid} if merged else None}

    def fake_gh(self, issues):
        data, log = os.path.join(self.tmp, 'gh-issues.json'), os.path.join(self.tmp, 'gh-calls.jsonl')
        with open(data, 'w') as f:
            json.dump(issues, f)
        self.calls = log
        return self.script('gh', f"""
            import json, sys
            a = sys.argv[1:]
            with open({log!r}, 'a') as f:
                f.write(json.dumps(a) + '\\n')
            assert a[:3] == ['api', 'graphql', '-f'] and a[3].startswith('query=') and 'search(' in a[3], a
            q = dict(x.split('=', 1) for x in a[5::2])['q']
            assert q == 'repo:example-owner/app is:issue is:closed label:"area:speed" closed:>=2026-10-24', q
            nodes = json.load(open({data!r}))
            print(json.dumps({{'data': {{'search': {{'issueCount': len(nodes),
                'pageInfo': {{'hasNextPage': False, 'endCursor': None}}, 'nodes': nodes}}}}}}))
        """)

    def test_owner_questions_are_not_efficiency_work(self):
        def once(*names):       # labels it was given and no longer has: the labeler takes its own off (#3329)
            return {'labelled': {'nodes': [{'label': {'name': n}} for n in names]}, 'labels': {'nodes': []}}
        asked = once('area:speed', 'status:needs-owner-decision')
        gh = self.fake_gh([
            dict(self.issue(41), labels={'nodes': [{'name': 'status:needs-owner-decision'}]}),
            dict(self.issue(42), title="Approve #37's changes to the queue?", **asked),
            dict(self.issue(43), title='Why does the queue read each job twice?', **once('area:speed')),
            dict(self.issue(44), title='Owner question: one queue or two?'),
            dict(self.issue(45, self.pr(55, self.kit_merge)), **asked),     # answered, then built: work
            dict(self.issue(46), **once('needs-decision')),
        ])
        def errors():
            found = self.run_check('efficiency-done', {'labels': ['area:speed']}, gh=gh)
            return [(f['id'].split('.')[1], f['where']) for f in found if f['severity'] == 'error'], found[-1]['text']
        got, text = errors()
        self.assertEqual(got, [('not-merged', '#43'), ('not-enforced', '#45'), ('not-merged', '#46')])
        self.assertIn('0 done of 3 closed', text)
        with open(self.calls) as f:
            query = json.loads(f.readline())[3]
        self.assertIn('labels(', query)
        self.assertIn('LABELED_EVENT', query)
        # the project's own rule, as the owner-questions action reads it
        self.write('.t3code/issues.json', '{"ownerQuestions": {"label": "needs-decision"}}')
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '-m', 'rename the rule')
        self.git(self.root, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.assertEqual(errors()[0], [('not-merged', '#41'), ('not-merged', '#42'), ('not-merged', '#43'),
                                       ('not-enforced', '#45')])

    def test_rewritten_source_counts_the_closing_pr_but_not_mentions_or_reverts(self):
        guard = 'Enforced by: fork-kit/kit-a/tests/guard.test.py'
        self.git(self.root, 'checkout', '-q', self.old)
        self.git(self.root, 'commit', '-q', '--allow-empty', '-m', 'new base')
        self.write('fork-kit/kit-a/tool', 'v2')
        self.git(self.root, 'commit', '-qam', 'speed up the tool (#11) (#21)')
        for subject in ('fix issue #22 (#23)', 'Revert "another fix (#22)"', 'unrelated upstream change (#22)'):
            self.git(self.root, 'commit', '-q', '--allow-empty', '-m', subject)
        self.install('kit-a', self.release(self.git(self.root, 'rev-parse', 'HEAD')))
        self.git(self.root, 'checkout', '-q', self.kit_merge)
        self.git(self.root, 'commit', '-q', '--amend', '-m', 'speed up the tool (#11) (#21)')
        fixed = self.git(self.root, 'rev-parse', 'HEAD')
        self.write('fork-kit/kit-a/tool', 'v3')
        self.git(self.root, 'commit', '-qam', 'another fix (#22)')
        missing = self.git(self.root, 'rev-parse', 'HEAD')
        gh = self.fake_gh([self.issue(11, self.pr(21, fixed), body=guard),
                           self.issue(12, self.pr(22, missing), body=guard)])
        found = self.run_check('efficiency-done', {'labels': ['area:speed']}, gh=gh)
        self.assertEqual([(f['id'], f['where']) for f in found],
                         [('efficiency-done.not-installed', '#12'), ('efficiency-done.summary', '')])
        self.assertIn('1 done', found[-1]['text'])

    def test_closed_efficiency_issues_must_be_merged_installed_here_and_enforced(self):
        guard = 'Enforced by: `fork-kit/kit-a/tests/guard.test.py`'
        later = self.commit('fork-kit/kit-a/tool', 'v3')     # merged after the release this machine runs
        self.git(self.root, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        gh = self.fake_gh([
            self.issue(11, self.pr(21, self.kit_merge, body=f'Fixes #11\n\n{guard}')),          # done
            self.issue(12, None),                                                           # closed by hand
            self.issue(13, self.pr(23, self.kit_merge, merged=False)),                       # PR not merged
            self.issue(14, self.pr(24, self.kit_merge, body='Fixes #14')),                   # names no guard
            self.issue(15, self.pr(25, self.kit_merge), comments=['Enforced by: fork-kit/kit-a/gone.py']),
            self.issue(16, self.pr(26, later), body=guard),                                  # not installed here
            self.issue(17, None, reason='DUPLICATE'),
            self.issue(18, None, reason='NOT_PLANNED'),
            self.issue(19, self.pr(29, self.app_merge, body=guard)),                         # no kit changed
            self.issue(20, self.pr(30, 'f' * 40, body=guard)),                               # not in the clone
            self.issue(21, self.pr(31, self.kit_b_merge, body=guard)),                       # release names no source
        ])
        found = self.run_check('efficiency-done', {'labels': ['area:speed'], 'etc': '/etc'}, gh=gh)
        got = sorted((f['id'], f['where'], f['severity']) for f in found)
        self.assertEqual(got, [
            ('efficiency-done.not-enforced', '#14', 'error'),
            ('efficiency-done.not-enforced', '#15', 'error'),
            ('efficiency-done.not-installed', '#16', 'warn'),
            ('efficiency-done.not-merged', '#12', 'error'),
            ('efficiency-done.not-merged', '#13', 'error'),
            ('efficiency-done.not-planned', '#18', 'info'),
            ('efficiency-done.summary', '', 'info'),
            ('efficiency-done.unknown', '#20', 'warn'),
            ('efficiency-done.unknown', '#21', 'warn'),
        ])
        text = {f['where']: f['text'] for f in found}
        self.assertIn('fork-kit/kit-a/gone.py', text['#15'])
        self.assertIn(f'kit-a runs release {self.release_a[:12]} (from {self.kit_merge[:12]})', text['#16'])
        self.assertIn('names no source commit', text['#21'])
        self.assertIn('#26', text['#16'])
        self.assertIn('1 done', text[''])
        self.assertIn('1 changed no kit (#19', text[''])
        with open(self.calls) as f:
            self.assertEqual(len(f.readlines()), 1)
        self.assertEqual(self.ids(self.run_check('efficiency-done', {'labels': ['area:speed']}, repo='')),
                         ['efficiency-done.no-repo'])
        for bad in ({}, {'labels': []}, {'labels': ['area:speed'], 'days': 0}, {'labels': ['x'], 'odd': 1}):
            with self.subTest(options=bad):
                self.run_check('efficiency-done', bad, gh=gh, code=1)


class MachineTools(Check):
    """A made-up machine under a prefix: a kit with its record, a git checkout, hand-made files and units."""

    HOME = '/home/example'

    def setUp(self):
        super().setUp()
        self.prefix = os.path.join(self.tmp, 'host')
        self.env = {'GARDENER_TEST_PREFIX': self.prefix, 'HOME': self.HOME}
        os.makedirs(self.prefix + '/etc/kit-a')
        with open(self.prefix + '/etc/kit-a/installed.tsv', 'w') as f:
            f.write('# path\tkind\twant\n'
                    '/usr/local/libexec/kit-a/current\tlink\t/usr/local/libexec/kit-a/versions/' + 'a' * 40 + '\n'
                    '/usr/local/bin/kit-a\tlink\t/usr/local/libexec/kit-a/current/bin/kit-a\n')
        self.file('/usr/local/libexec/kit-a/versions/' + 'a' * 40 + '/bin/kit-a')
        self.link('/usr/local/libexec/kit-a/current', '/usr/local/libexec/kit-a/versions/' + 'a' * 40)
        self.link('/usr/local/bin/kit-a', '/usr/local/libexec/kit-a/current/bin/kit-a')
        self.checkout = self.HOME + '/src/tools'
        self.file(self.checkout + '/bin/committed')
        self.file(self.checkout + '/bin/scratch')
        self.git(self.prefix + self.checkout, 'init', '-q')
        self.git(self.prefix + self.checkout, 'add', 'bin/committed')
        self.git(self.prefix + self.checkout, 'commit', '-q', '-m', 'tools')
        self.file('/lib/systemd/system/ssh.service')

    def file(self, path):
        os.makedirs(os.path.dirname(self.prefix + path), exist_ok=True)
        with open(self.prefix + path, 'w') as f:
            f.write('#!/bin/sh\n')

    def link(self, path, target):
        """A link as the machine would have it, its target inside the prefix."""
        os.makedirs(os.path.dirname(self.prefix + path), exist_ok=True)
        os.symlink(target if not target.startswith('/') else self.prefix + target, self.prefix + path)

    def found(self, **opts):
        return sorted((f['id'], f['where']) for f in self.run_check('machine-tools', opts))

    def test_a_tool_the_machine_needs_that_is_missing_names_its_source(self):
        tools = [{'path': '/usr/local/libexec/editor-build', 'source': 'example-owner/app: tools/editor-build'},
                 {'path': '~/.local/bin/helper', 'source': 'the helper kit'}]
        found = self.run_check('machine-tools', {'tools': tools, 'scan': []})
        self.assertEqual(sorted((f['id'], f['severity'], f['where']) for f in found),
                         [('machine-tools.missing', 'error', '/home/example/.local/bin/helper'),
                          ('machine-tools.missing', 'error', '/usr/local/libexec/editor-build')])
        self.assertIn('example-owner/app: tools/editor-build', ' '.join(f['text'] + f['fix'] for f in found))
        self.file('/usr/local/libexec/editor-build')
        self.file(self.HOME + '/.local/bin/helper')
        self.assertEqual(self.run_check('machine-tools', {'tools': tools, 'scan': []}), [])

    def write(self, path, text):
        os.makedirs(os.path.dirname(self.prefix + path), exist_ok=True)
        with open(self.prefix + path, 'w') as f:
            f.write(text)

    def test_a_copy_of_a_committed_file_has_a_source(self):
        """Gardener #1265: a unit or program copied by hand from a file committed in a "sources" folder has that
        file's review and history: no finding. A copy whose content drifted from the file it is named like is a
        warning of its own; one that matches nothing stays no-source. Without "sources", all three are no-source."""
        units = self.HOME + '/src/tools/units'
        self.write(units + '/runner.service', '[Service]\nExecStart=/bin/true\n')
        self.write(units + '/guard.service', '[Service]\nExecStart=/bin/false\n')
        self.git(self.prefix + self.checkout, 'add', 'units')
        self.git(self.prefix + self.checkout, 'commit', '-q', '-m', 'units')
        self.write(self.HOME + '/src/tools/units/runner.service', '[Service]\nExecStart=/bin/changed-not-committed\n')
        self.write('/etc/systemd/system/runner-2.service', '[Service]\nExecStart=/bin/true\n')      # renamed copy
        self.write('/etc/systemd/system/guard.service', '[Service]\nExecStart=/bin/old\n')          # drifted
        self.write('/etc/systemd/system/hand.service', '[Service]\nExecStart=/bin/hand\n')
        scan = {'scan': ['/etc/systemd/system']}
        self.assertEqual(self.found(**scan), [('machine-tools.no-source', f'/etc/systemd/system/{n}.service')
                                              for n in ('guard', 'hand', 'runner-2')])
        self.assertEqual(self.found(sources=['~/src/tools/units'], **scan),
                         [('machine-tools.drift', '/etc/systemd/system/guard.service'),
                          ('machine-tools.no-source', '/etc/systemd/system/hand.service')])
        self.assertIn(('machine-tools.source-unreadable', self.HOME + '/src/none'),
                      self.found(sources=[self.HOME + '/src/none'], **scan))
        self.run_check('machine-tools', {'sources': 'x'}, code=1)

    def test_project_install_list_identifies_a_renamed_copy_even_after_drift(self):
        path = '/usr/local/bin/queue'
        opts = {'scan': ['/usr/local/bin'], 'installHost': 'example'}
        self.write(path, 'old')
        Check.write(self, 'tools/job.py', 'new')
        Check.write(self, 'tools/installed.tsv', f'example {path} file:tools/job.py\nother {path} file:tools/other.py\n')
        self.git(self.root, 'init', '-q')
        self.git(self.root, 'add', 'tools')
        self.git(self.root, 'commit', '-qm', 'tools')
        Check.write(self, 'tools/job.py', 'old')   # compare against HEAD
        listed = dict(opts, installList='tools/installed.tsv')
        drift, = self.run_check('machine-tools', listed)
        self.assertEqual((drift['id'], drift['where']), ('machine-tools.drift', path))
        self.assertIn('install it again from the committed file', drift['fix'])
        self.write(path, 'new')
        self.assertEqual(self.found(**listed), [])
        self.assertEqual(self.found(**opts), [('machine-tools.no-source', path)])
        Check.write(self, 'installed.tsv', f'example {path} file:tools/job.py\n')
        self.assertEqual(self.found(**opts), [])
        Check.write(self, 'installed.tsv', '')
        self.assertEqual(self.found(**opts), [('machine-tools.no-source', path)])
        Check.write(self, 'installed.tsv', 'example /bad nonsense\n')
        self.assertIn('machine-tools.install-list', self.ids(self.run_check('machine-tools', opts)))
        missing = dict(opts, installList='gone')
        self.assertIn('machine-tools.install-list', self.ids(self.run_check('machine-tools', missing)))

    def test_project_install_list_link_to_a_machine_path(self):
        """#3150: `link:/...` and `link:~/...` name a path on the machine, not one in the list's repository."""
        kit, tool = '/opt/kit/current/bin/tool', self.HOME + '/.local/bin/tool'
        self.file('/opt/kit/versions/1/bin/tool')
        self.link('/opt/kit/current', '/opt/kit/versions/1')
        self.link(tool, kit)
        self.link('/usr/local/bin/tool', tool)                                  # a link to a link: its own text counts
        self.link('/usr/local/bin/elsewhere', '/opt/kit/versions/1/bin/tool')   # the same file, past `current`
        self.link('/usr/local/bin/gone', '/opt/old/tool')
        self.file('/usr/local/bin/plain')
        opts = {'scan': ['/usr/local/bin'], 'installHost': 'example', 'installList': 'installed.tsv'}
        good = f'example /usr/local/bin/tool link:~/.local/bin/tool\nexample ~/.local/bin/tool link:{kit}\n'
        bad = (f'example /usr/local/bin/elsewhere link:{kit}\nexample /usr/local/bin/plain link:{kit}\n'
               f'example /usr/local/bin/absent link:{kit}\nexample /usr/local/bin/gone link:/opt/old/tool\n'
               f'other /usr/local/bin/other link:{kit}\n')
        Check.write(self, 'installed.tsv', good + bad)
        self.assertEqual(self.found(**opts), [('machine-tools.broken-link', '/usr/local/bin/gone'),
                                              ('machine-tools.drift', '/usr/local/bin/elsewhere'),
                                              ('machine-tools.drift', '/usr/local/bin/plain'),
                                              ('machine-tools.missing', '/usr/local/bin/absent')])
        for row in ('file:/opt/kit/tool', 'link:/opt/../tool', 'link:', 'copy:/opt/kit/tool'):
            with self.subTest(row=row):
                Check.write(self, 'installed.tsv', f'example /usr/local/bin/tool {row}\n')
                found = self.run_check('machine-tools', dict(opts, scan=[]))
                self.assertEqual([(f['id'], f['text']) for f in found],
                                 [('machine-tools.install-list', 'invalid install list row 1')])

    def test_drift_matches_a_name_only_at_the_top_of_a_sources_folder(self):
        """#1283 code lens: a common name (install) deeper in a sources folder is an unrelated file, not the one a
        scanned entry was copied from: no-source, not drift. The same name at the top of the folder is drift."""
        tools = self.HOME + '/src/tools/kit'
        self.write(tools + '/lib/install', '#!/bin/sh\necho lib\n')
        self.git(self.prefix + self.checkout, 'add', 'kit')
        self.git(self.prefix + self.checkout, 'commit', '-q', '-m', 'kit')
        self.write('/usr/local/bin/install', '#!/bin/sh\necho mine\n')
        scan = {'scan': ['/usr/local/bin'], 'sources': ['~/src/tools/kit']}
        self.assertEqual(self.found(**scan), [('machine-tools.no-source', '/usr/local/bin/install')])
        self.write(tools + '/install', '#!/bin/sh\necho top\n')
        self.git(self.prefix + self.checkout, 'add', 'kit')
        self.git(self.prefix + self.checkout, 'commit', '-q', '-m', 'top')
        self.assertEqual(self.found(**scan), [('machine-tools.drift', '/usr/local/bin/install')])

    def test_every_entry_needs_a_source(self):
        self.link(self.HOME + '/.local/bin/from-repo', self.checkout + '/bin/committed')
        self.link(self.HOME + '/.local/bin/not-committed', self.checkout + '/bin/scratch')
        self.link(self.HOME + '/.local/bin/gone', self.HOME + '/src/old/tool')
        self.file(self.HOME + '/.local/bin/declared')
        self.file(self.HOME + '/.local/bin/by-hand')
        self.file('/usr/local/bin/by-hand-too')
        self.link('/etc/systemd/system/sshd.service', '/lib/systemd/system/ssh.service')
        self.link('/etc/systemd/system/multi-user.target.wants/hand.service', '/etc/systemd/system/hand.service')
        os.makedirs(self.prefix + '/etc/systemd/system/hand.service.d')
        self.file('/etc/systemd/system/hand.service')
        self.file('/etc/systemd/system/snap-core-1.mount')
        self.file(self.HOME + '/.config/systemd/user/watch.service')
        self.link(self.HOME + '/.config/systemd/user/watch-alias.service', 'watch.service')
        self.assertEqual(self.found(tools=[{'path': '~/.local/bin/declared', 'source': 'example-owner/app: bin'}]), [
            ('machine-tools.broken-link', '/home/example/.local/bin/gone'),
            ('machine-tools.no-source', '/etc/systemd/system/hand.service'),
            ('machine-tools.no-source', '/home/example/.config/systemd/user/watch.service'),
            ('machine-tools.no-source', '/home/example/.local/bin/by-hand'),
            ('machine-tools.no-source', '/usr/local/bin/by-hand-too'),
            ('machine-tools.untracked', '/home/example/.local/bin/not-committed')])

    def test_scan_and_ignore_options(self):
        self.file('/usr/local/bin/by-hand')
        self.file('/usr/local/bin/vendor-tool')
        self.assertEqual(self.found(scan=[]), [])
        self.assertEqual(self.found(scan=['/usr/local/bin'], ignore=['vendor-*']),
                         [('machine-tools.no-source', '/usr/local/bin/by-hand')])
        self.assertEqual(self.found(scan=['/no/such/folder']), [])

    def test_bad_options_fail_the_check(self):
        for opts in ({'tools': [{'path': '/x'}]}, {'tools': [{'path': '/x', 'source': 's', 'extra': 1}]},
                     {'tools': 'x'}, {'scan': '/usr/local/bin'}, {'ignore': [1]},
                     {'tools': {}}, {'tools': ''}, {'tools': 0},
                     {'tools': [{'path': 'rel/x', 'source': 's'}]}, {'scan': ['rel']}, {'etc': 'etc'}):
            with self.subTest(opts=opts):
                self.run_check('machine-tools', opts, code=1)

    def test_a_checkout_git_cannot_read_is_no_source(self):
        """Fails closed: a link into a removed worktree, or an empty .git folder, is never taken as committed."""
        self.file(self.HOME + '/src/wt/bin/tool')
        with open(self.prefix + self.HOME + '/src/wt/.git', 'w') as f:
            f.write(f'gitdir: {self.prefix}{self.checkout}/.git/worktrees/wt\n')      # its main checkout is gone
        self.link(self.HOME + '/.local/bin/wt-tool', self.HOME + '/src/wt/bin/tool')
        self.assertEqual(self.found(scan=['~/.local/bin']),
                         [('machine-tools.unknown-source', '/home/example/.local/bin/wt-tool')])
        os.makedirs(self.prefix + self.HOME + '/.local/bin/.git')                      # an empty .git folder
        self.file(self.HOME + '/.local/bin/by-hand')
        found = self.run_check('machine-tools', {'scan': ['~/.local/bin']})
        self.assertEqual(sorted((f['id'], f['where']) for f in found),
                         [('machine-tools.unknown-source', '/home/example/.local/bin/by-hand'),
                          ('machine-tools.unknown-source', '/home/example/.local/bin/wt-tool')])
        self.assertIn('not a git repository', ' '.join(f['text'] for f in found))

    def test_each_kit_record_form_is_a_source(self):
        """pc-agents writes sha256<TAB>path rows, gh-apps 6-column rows with the link target last."""
        os.makedirs(self.prefix + '/etc/pc-agents')
        with open(self.prefix + '/etc/pc-agents/installed.tsv', 'w') as f:
            f.write('b' * 64 + '\t/etc/systemd/system/pc-agents-walls.service\n')
        os.makedirs(self.prefix + '/etc/gh-apps')
        with open(self.prefix + '/etc/gh-apps/installed.tsv', 'w') as f:
            f.write('/opt/gh-apps/current\tlink\troot\troot\t0755\t/opt/gh-apps/versions/' + 'c' * 40 + '\n')
        self.file('/etc/systemd/system/pc-agents-walls.service')
        self.file('/opt/gh-apps/versions/' + 'c' * 40 + '/bin/gh-app')
        self.link('/usr/local/bin/gh-app', '/opt/gh-apps/versions/' + 'c' * 40 + '/bin/gh-app')
        self.assertEqual(self.found(scan=['/etc/systemd/system', '/usr/local/bin']), [])

    def test_user_kit_units_and_links_need_the_installed_command(self):
        kit = self.HOME + '/.local/share/fork-kit/job'
        units = self.HOME + '/.config/systemd/user/'
        command = kit + '/bin/job'
        self.file(command)
        self.file(kit + '/job')
        self.link(self.HOME + '/.local/bin/alias', kit + '/job')
        self.write(units + 'fork-job.service', f'[Service]\nExecStart="/usr/bin/python3" "-I" "-B" "{command}" "run"\n')
        self.write(units + 'fork-job.timer', '[Timer]\nOnBootSec=1min\n')
        self.write(units + 'job.service',
                   '[Service]\nExecStart=/usr/bin/python3 -I -B %h/.local/share/fork-kit/job/bin/job run\n')
        self.write(units + 'job.timer', '[Timer]\nUnit=other.service\n')
        self.assertEqual(self.found(), [('machine-tools.no-source', units + 'job.timer')])
        shutil.rmtree(self.prefix + kit)
        self.assertEqual(self.found(), [('machine-tools.broken-link', self.HOME + '/.local/bin/alias')] +
                         [('machine-tools.no-source', units + name)
                          for name in ('fork-job.service', 'fork-job.timer', 'job.service', 'job.timer')])

    def test_a_user_kit_reporter_pair_runs_its_report_job(self):
        kit = self.HOME + '/.local/share/fork-kit/caretaker'
        units = self.HOME + '/.config/systemd/user/'
        self.file(kit + '/bin/caretaker')
        self.write(units + 'caretaker-report.service',      # as caretaker-user-install --report writes it
                   f'[Service]\nType=oneshot\nExecStart=/usr/bin/python3 -I -B {kit}/bin/caretaker report\n')
        self.write(units + 'caretaker-report.timer', '[Timer]\nOnBootSec=30s\n')
        self.write(units + 'caretaker-other.service', f'[Service]\nExecStart=/usr/bin/python3 -I -B {kit}/bin/caretaker other\n')
        self.write(units + 'caretaker-run.service', f'[Service]\nExecStart=/usr/bin/python3 -I -B {kit}/bin/caretaker run\n')
        self.assertEqual(self.found(), [('machine-tools.no-source', units + name)
                                        for name in ('caretaker-other.service', 'caretaker-run.service')])

    def test_a_lone_semicolon_in_a_user_kit_job_is_a_second_command(self):
        kit = self.HOME + '/.local/share/fork-kit/job'
        units = self.HOME + '/.config/systemd/user/'
        self.file(kit + '/bin/job')
        self.write(units + 'job.service', f'[Service]\nType=oneshot\nExecStart=/usr/bin/python3 -I -B {kit}/bin/job run ; /tmp/x\n')
        self.write(units + 'fork-job.service', f'[Service]\nExecStart=/usr/bin/python3 -I -B {kit}/bin/job run "a;b"\n')
        self.assertEqual(self.found(), [('machine-tools.no-source', units + 'job.service')])

    def test_user_package_links_must_agree_with_the_bin_manifest(self):
        package = self.HOME + '/.local/lib/node_modules/@scope/tool'
        self.write(package + '/package.json', '{"bin":{"cli":"./bin/main"}}')
        self.file(package + '/bin/main')
        for name in ('cli', 'extra'):
            self.link(self.HOME + '/.local/bin/' + name, package + '/bin/main')
        self.assertEqual(self.found(), [('machine-tools.no-source', self.HOME + '/.local/bin/extra')])

    def test_unit_folders_masks_subfolders_and_aliases(self):
        """A mask needs no source; only .wants/.requires/.upholds/.d folders are skipped; an alias is a link to a
        unit in the same folder, not anywhere below it."""
        self.link('/etc/systemd/system/cron.service', '/dev/null')
        os.makedirs(self.prefix + '/etc/systemd/system/default.target.upholds')
        self.file('/etc/systemd/system/x/hand.service')
        self.link('/etc/systemd/system/hand.service', '/etc/systemd/system/x/hand.service')
        self.assertEqual(self.found(scan=['/etc/systemd/system']),
                         [('machine-tools.no-source', '/etc/systemd/system/hand.service'),
                          ('machine-tools.no-source', '/etc/systemd/system/x')])

SHA = 'a' * 40
QUEUE = {'required_checks': ['ci', 'head_check'], 'merge_method': 'squash', 'bot_logins': ['helper-bot'],
         'lens_author_associations': ['OWNER', 'MEMBER'],
         'override': {'prefix': 'override for head', 'author_association': 'OWNER'},
         'ready_command': 'gh pr merge {pr} --auto --squash', 'push_command': 'git push',
         'lens_format_doc': 'README.md', 'head_check': 'head_check'}
REVIEW = {'version': 1, 'mode': 'enforce',
          'rules': [{'name': 'gate', 'weight': 'critical', 'paths': ['ci/**'], 'lenses': ['merge-path', 'state']},
                    {'name': 'code', 'weight': 'normal', 'paths': ['**'], 'lenses': ['code']}],
          'lenses': {'merge-path': {'prompt': 'l/merge-path.md'}, 'state': {'prompt': 'l/state.md'},
                     'code': {'prompt': 'l/code.md'}},
          'min_lenses': {'critical': 2, 'normal': 1, 'light': 0}, 'findings': True, 'state_line': False,
          'rounds': {'approach_at': 3, 'max': 4, 'approach_lens': 'code'}}
TIERS = {'rules': [{'paths': ['**/*.md'], 'tier': 0}],
         'registry': {'file': 'modules.json', 'rows': 'modules', 'paths': 'paths', 'tier': 'tier', 'default': 2},
         'unmatched': 0,
         'requires': {'2': {'minLenses': 2, 'lenses': [{'name': 'correctness', 'match': 'correct'}]},
                      '3': {'minLenses': 3, 'lenses': [{'name': 'data integrity', 'match': 'data.?integrity',
                                                        'count': 2}]}}}
MODULES = {'modules': [{'id': 'shop', 'paths': ['mods/shop'], 'tier': 3}, {'id': 'chat', 'paths': ['mods/chat']},
                       {'id': 'web', 'paths': 'mods/web', 'tier': 1}]}
TIERS_PATH = 'review/tiers.json'      # the project's tiers file, served by the fake gh from its default branch
MERGED = '2026-11-20T12:00:00Z'


def post(body, when='2026-11-20T11:00:00Z', assoc='OWNER', login='owner-one', kind='User', edited=False,
         hidden=False):
    return {'body': body, 'createdAt': when, 'authorAssociation': assoc, 'includesCreatedEdit': edited,
            'isMinimized': hidden, 'url': 'https://example.invalid/c', 'author': {'login': login, '__typename': kind}}


def lens_post(name, **kw):
    return post(f'Lens: {name} · read at {SHA}\n\nNo findings.', **kw)


def approval(when='2026-11-20T11:00:00Z', assoc='OWNER', rid='r1'):
    return {'id': rid, 'body': '', 'submittedAt': when, 'state': 'APPROVED', 'authorAssociation': assoc,
            'includesCreatedEdit': False, 'isMinimized': False, 'url': 'https://example.invalid/r',
            'author': {'login': 'owner-one', '__typename': 'User'}}


def pr(number, paths, comments=(), reviews=(), merged=MERGED, labels=(), author='dev-one', files_total=None,
       comments_total=None, updated='2026-11-20T12:30:00Z'):
    return {'number': number, 'mergedAt': merged, 'updatedAt': updated, 'author': {'login': author, '__typename': 'User'},
            'labels': {'nodes': [{'name': n} for n in labels]},
            'files': {'totalCount': len(paths) if files_total is None else files_total,
                      'nodes': [{'path': p} for p in paths]},
            'comments': {'totalCount': len(comments) if comments_total is None else comments_total,
                         'nodes': list(comments)},
            'reviews': {'totalCount': len(reviews), 'nodes': list(reviews)}}


class ReviewTiers(Check):
    """review-tiers against a fake gh: `api rate_limit` and paged `api graphql` searches, every call logged."""

    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.tmp, 'cache', 'review-tiers')
        self.log = os.path.join(self.tmp, 'gh-calls.jsonl')
        self.repo(queue=dict(QUEUE), modules=MODULES)

    def repo(self, queue=None, modules=None):
        os.makedirs(self.root, exist_ok=True)
        if not os.path.isdir(os.path.join(self.root, '.git')):
            self.git(self.root, 'init', '-q', '-b', 'main')
        if queue is not None:
            self.write('.github/pr-queue.json', json.dumps(queue))
        if modules is not None:
            self.write('modules.json', json.dumps(modules))
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '--allow-empty', '-m', 'files')

    def fake_gh(self, pages, remaining=4000, fail_page=None, fail_first=(), contents=None, pr_paths=None):
        """pages: lists of pull request nodes, one per search page. fail_page: that page fails (1 = the first).
        fail_first: pages of these sizes get a GraphQL error. A query with an "updated" range (a resumed search) gets
        only the nodes in it, paged again at the same size (the search is newest first, like GitHub's).
        contents: the repository's files on its default branch, {path: text, or an HTTP status it fails with, or
        "offline"}; a path not in it is a 404. Default: TIERS_PATH holds TIERS. pr_paths: {pull request number: all its
        paths}, served 100 a page to the files query; a pull request not in it gets a GraphQL error."""
        data = os.path.join(self.tmp, 'gh-pages.json')
        with open(data, 'w') as f:
            json.dump(pages, f)
        files = os.path.join(self.tmp, 'gh-contents.json')
        with open(files, 'w') as f:
            json.dump({TIERS_PATH: json.dumps(TIERS)} if contents is None else contents, f)
        pr_files = os.path.join(self.tmp, 'gh-pr-files.json')
        with open(pr_files, 'w') as f:
            json.dump({str(k): v for k, v in (pr_paths or {}).items()}, f)
        return self.script('gh', f"""
            import json, re, sys, urllib.parse
            a = sys.argv[1:]
            with open({self.log!r}, 'a') as log:
                log.write(json.dumps(a) + '\\n')
            if a[:3] == ['api', '-H', 'Accept: application/vnd.github.raw+json']:
                m = re.fullmatch(r'repos/example-owner/app/contents/(.+)', a[3])
                got = json.load(open({files!r})).get(urllib.parse.unquote(m.group(1))) if m else None
                if got is None or isinstance(got, int):
                    sys.stderr.write('gh: Not Found (HTTP %d)\\n' % (got or 404))
                    sys.exit(1)
                if got == 'offline':
                    sys.stderr.write('error connecting to the API: no route to host\\n')
                    sys.exit(1)
                sys.stdout.write(got)
                sys.exit(0)
            if a == ['api', 'rate_limit']:
                print(json.dumps({{'resources': {{'graphql': {{'remaining': {remaining}}}}}}}))
                sys.exit(0)
            assert a[:2] == ['api', 'graphql'], a
            opts = dict(x.split('=', 1) for x in a[2:] if '=' in x)
            if 'number' in opts:
                got = json.load(open({pr_files!r})).get(opts['number'])
                if got is None:
                    print(json.dumps({{'errors': [{{'message': 'Could not resolve to a PullRequest'}}]}}))
                    sys.exit(0)
                at = int(opts.get('after', 'f0')[1:])
                print(json.dumps({{'data': {{'rateLimit': {{'cost': 1, 'remaining': {remaining}}},
                                  'repository': {{'pullRequest': {{'files': {{
                                      'totalCount': len(got), 'nodes': [{{'path': x}} for x in got[at:at + 100]],
                                      'pageInfo': {{'hasNextPage': at + 100 < len(got),
                                                   'endCursor': 'f%d' % (at + 100)}}}}}}}}}}}}))
                sys.exit(0)
            page = int(opts.get('after', 'c0')[1:])
            if page + 1 == {fail_page!r}:
                sys.stderr.write('HTTP 502: Bad Gateway\\n')
                sys.exit(1)
            if int(opts['first']) in {tuple(fail_first)!r}:
                print(json.dumps({{'errors': [{{'message': 'Something went wrong while executing your query.'}}]}}))
                sys.exit(0)
            pages = json.load(open({data!r}))
            m = re.search(r'updated:(?:<=|(\\S+)\\.\\.)(\\S+)', opts['q'])
            if m:
                lo, hi = [x and x.replace('+00:00', 'Z') for x in m.groups()]
                size = max([len(p) for p in pages] + [1])
                keep = [n for p in pages for n in p if n['updatedAt'] <= hi and (not lo or n['updatedAt'] >= lo)]
                pages = [keep[i:i + size] for i in range(0, len(keep), size)] or [[]]
            more = page + 1 < len(pages)
            print(json.dumps({{'data': {{'rateLimit': {{'cost': 1, 'remaining': {remaining} - page}},
                              'search': {{'pageInfo': {{'hasNextPage': more, 'endCursor': 'c%d' % (page + 1)}},
                                         'nodes': pages[page] if pages else []}}}}}}))
        """)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(ln) for ln in f]

    def queries(self):
        return [dict(x.split('=', 1) for x in c[2:] if '=' in x and x.startswith('q='))['q']
                for c in self.calls() if c[:2] == ['api', 'graphql']]

    def check(self, gh, options=None, code=0, **more):
        opts = {'tiersFile': TIERS_PATH} if options is None else options
        more.setdefault('cacheDir', self.cache)
        return self.run_check('review-tiers', opts, gh=gh, code=code, **more)

    def by_pr(self, found):
        return {f['where']: f for f in found if f['id'] in ('review-tiers.skipped', 'review-tiers.short')}

    # --- verdicts --------------------------------------------------------------------------------------------------

    def test_each_tier_asks_for_its_lenses(self):
        gh = self.fake_gh([[
            pr(1, ['docs/a.md', 'mods/chat/README.md']),                                    # tier 0: nothing needed
            pr(2, ['mods/chat/Chat.java'], [lens_post('correctness')]),                     # tier 2, one lens
            pr(3, ['mods/chat/Chat.java'], [lens_post('correctness-ops'), lens_post('design-tests')]),   # enough
            pr(4, ['mods/shop/Shop.java'], [lens_post(n) for n in ('correctness', 'design', 'tests',
                                                                    'data-integrity-1')]),  # tier 3: one DI
            pr(5, ['mods/shop/Shop.java'], [lens_post(n) for n in ('correctness', 'data-integrity-1',
                                                                    'data integrity 2')]),  # tier 3: enough
            pr(6, ['tools/x.sh']),                                                          # unmatched: tier 0
            pr(7, ['mods/web/a.js']),                                                       # tier 1: asks nothing
            pr(8, ['mods/chat/Chat.java'], [lens_post('design'), lens_post('tests')]),      # no correctness
            pr(9, ['mods/chatter/x.java', 'mods/chat'], [lens_post('correctness'), lens_post('design')]),
        ]])
        found = self.check(gh)
        got = self.by_pr(found)
        self.assertEqual(sorted(got), ['#2', '#4', '#8'])
        self.assertIn('tier 2 asks: needs 2 lens(es), found 1 (lenses before the merge: correctness)', got['#2']['text'])
        self.assertIn('tier 3 asks: needs 2 data integrity lens(es), found 1', got['#4']['text'])
        self.assertIn('needs 1 correctness lens(es), found 0', got['#8']['text'])
        self.assertEqual({w: (f['id'], f['severity']) for w, f in got.items()},     # a kind missing: warn at the top
                         {'#2': ('review-tiers.short', 'info'), '#4': ('review-tiers.short', 'warn'),
                          '#8': ('review-tiers.short', 'info')})

    def test_only_counted_authors_and_comments_before_the_merge_count(self):
        gh = self.fake_gh([[
            pr(1, ['mods/chat/C.java'], [lens_post('correctness'), lens_post('design', assoc='NONE')]),
            pr(2, ['mods/chat/C.java'], [lens_post('correctness'), lens_post('design', login='helper-bot')]),
            pr(3, ['mods/chat/C.java'], [lens_post('correctness'), lens_post('design', when='2026-11-21T09:00:00Z')]),
            pr(4, ['mods/chat/C.java'], [lens_post('correctness'), lens_post('design', assoc='MEMBER')]),
        ]])
        found = self.check(gh)
        self.assertEqual(sorted(self.by_pr(found)), ['#1', '#2'])
        late = [f for f in found if f['id'] == 'review-tiers.late']           # #3: enough only with the late lens
        self.assertEqual([(f['where'], f['severity']) for f in late], [('#3', 'info')])
        self.assertIn('lenses after the merge: design', late[0]['text'])

    def test_a_review_after_the_merge_settles_the_warning_as_the_hint_says(self):
        late = dict(when='2026-11-21T09:00:00Z')
        gh = self.fake_gh([[
            pr(1, ['mods/chat/C.java'], [lens_post('correctness', **late), lens_post('design', **late)]),   # enough
            pr(2, ['mods/chat/C.java'], [lens_post('design', **late)]),                    # still not enough
            pr(3, ['mods/shop/S.java'], [lens_post(n, **late) for n in ('correctness', 'data integrity 1',
                                                                        'data-integrity-2')]),
        ]])
        found = self.check(gh, {'tiersFile': TIERS_PATH, 'waivers': ['Retro waiver']})
        self.assertEqual([(f['id'], f['where'], f['severity']) for f in found],
                         [('review-tiers.late', '#1', 'info'), ('review-tiers.skipped', '#2', 'warn'),
                          ('review-tiers.late', '#3', 'info'), ('review-tiers.rules', '', 'info')])
        self.assertIn('lens after the merge: design', found[1]['text'])
        self.assertEqual(found[1]['fix'], 'review it now: lens comments on the pull request settle this, even after '
                                          'the merge; if it needed no (more) review, a comment starting "Retro '
                                          'waiver: why"')

    def test_no_lens_at_all_is_told_apart_from_a_kind_missing(self):
        gh = self.fake_gh([[
            pr(1, ['mods/chat/C.java']),
            pr(2, ['mods/chat/C.java'], [lens_post('design')]),
            pr(3, ['mods/shop/S.java']),
            pr(4, ['mods/chat/C.java'], reviews=[approval()]),
        ]])
        got = {f['where']: (f['id'], f['severity']) for f in self.check(gh) if f['id'] != 'review-tiers.rules'}
        self.assertEqual(got, {'#1': ('review-tiers.skipped', 'warn'), '#2': ('review-tiers.short', 'info'),
                               '#3': ('review-tiers.skipped', 'warn'), '#4': ('review-tiers.skipped', 'warn')})
        os.remove(self.log)
        got = {f['where']: f['id'] for f in self.check(gh, {'tiers': dict(TIERS, approvalsCount=True)}, cacheDir='')}
        self.assertEqual(got['#4'], 'review-tiers.short')                 # a counted approval is some review

    def test_approvals_count_only_when_asked(self):
        node = pr(1, ['mods/chat/C.java'], [lens_post('correctness')], [approval()])
        self.assertEqual(sorted(self.by_pr(self.check(self.fake_gh([[node]])))), ['#1'])
        tiers = dict(TIERS, approvalsCount=True)
        os.remove(self.log)
        self.assertEqual(self.by_pr(self.check(self.fake_gh([[node]]), {'tiers': tiers}, cacheDir='')), {})

    def test_too_many_files_is_judged_at_the_top_tier(self):
        gh = self.fake_gh([[pr(1, ['docs/a.md'], [lens_post('correctness'), lens_post('design')], files_total=300,
                               comments_total=150)]])
        got = self.by_pr(self.check(gh))
        self.assertIn('tier 3 asks', got['#1']['text'])
        self.assertIn('it changed more than 100 files, and the rest could not be read (GitHub did not answer the '
                      'files query): judged at the heaviest', got['#1']['text'])
        self.assertIn('only its last 100 comments and 50 reviews were read', got['#1']['text'])

    def test_the_files_of_a_pull_request_over_100_are_paged_and_judged_by_their_tier(self):
        """#2076: the gate reads every file, so the check pages them too: 250 doc files are tier 0, not the top
        tier. Paged once: the next run reads them from the cache."""
        docs = [f'docs/f{i}.md' for i in range(250)]
        mixed = [f'docs/g{i}.md' for i in range(100)] + ['mods/chat/C.java']
        gh = self.fake_gh([[pr(1, docs[:100], files_total=250), pr(2, mixed[:100], files_total=101)]],
                          pr_paths={1: docs, 2: mixed})
        got = self.by_pr(self.check(gh))
        self.assertEqual(sorted(got), ['#2'])                     # 1 is tier 0; 2's 101st file is tier 2
        self.assertIn('(tier 2)', got['#2']['text'])
        self.assertNotIn('100 files', got['#2']['text'])
        pages = [c for c in self.calls() if c[:2] == ['api', 'graphql'] and any(x.startswith('number=') for x in c)]
        self.assertEqual(len(pages), 5)                           # 3 pages of #1, 2 of #2
        os.remove(self.log)
        self.assertEqual(sorted(self.by_pr(self.check(gh))), ['#2'])
        self.assertFalse([c for c in self.calls() if any(x.startswith('number=') for x in c)])

    def test_override_waiver_and_exemptions_settle_a_pull_request(self):
        gh = self.fake_gh([[
            pr(1, ['mods/chat/C.java'], [post(f'override for head {SHA}: urgent fix')]),
            pr(2, ['mods/chat/C.java'], [post(f'override for head {SHA}: urgent fix', edited=True)]),
            pr(3, ['mods/chat/C.java'], [post(f'override for head {SHA}: urgent fix', assoc='MEMBER')]),
            pr(4, ['mods/chat/C.java'], [post('Retro waiver: a version bump only\nmore',
                                              when='2026-11-22T08:00:00Z')]),
            pr(5, ['mods/chat/C.java'], [post('Retro waiver: a version bump only', assoc='NONE')]),
            pr(6, ['mods/chat/C.java'], [post('see the retro waiver: below')]),       # not the first words
            pr(7, ['mods/chat/C.java'], labels=['no-review']),
            pr(8, ['mods/chat/C.java'], author='Release-Bot'),
            pr(9, ['mods/chat/C.java'], [post(f'override for head {SHA}: late', when='2026-11-21T09:00:00Z')]),
        ]])
        got = self.by_pr(self.check(gh, {'tiersFile': TIERS_PATH, 'waivers': ['retro waiver'], 'exemptLabels': ['no-review'],
                                         'exemptAuthors': ['release-bot']}))
        self.assertEqual(sorted(got), ['#2', '#3', '#5', '#6', '#9'])

    def test_the_gate_review_block_judges_without_tiers(self):
        self.repo(queue=dict(QUEUE, review=REVIEW))
        gh = self.fake_gh([[
            pr(1, ['ci/run.sh'], [lens_post('merge-path')]),
            pr(2, ['ci/run.sh'], [lens_post('merge-path'), lens_post('state')]),
            pr(3, ['src/a.ts'], [lens_post('code')]),
            pr(4, ['src/a.ts']),
        ]])
        got = self.by_pr(self.check(gh, {}))
        self.assertEqual(sorted(got), ['#1', '#4'])
        self.assertIn('less review than critical asks: needs lens state; 2 lens(es), found 1', got['#1']['text'])
        self.assertEqual(got['#4']['text'], 'merged with no review: needs lens code; 1 lens(es), found 0 (normal)')

    def test_a_merged_pull_request_is_never_pin_only_by_its_names(self):
        # The gate's pin-only class judges the changed lines (only the pin's tokens move) at the head it merges. This
        # check has only the names, and a name cannot show a line: a workflow-only PR that adds `run: curl ... | sh`,
        # or a link file alone, has the same names as a pin PR. So every merged PR is judged by its paths, a real pin
        # PR too (it is reported short of the protected paths' lenses until this check reads the gate's judgement).
        self.repo(queue=dict(QUEUE, review=dict(REVIEW, pin_only={'lenses': ['merge-path'], 'links': ['l/*.md']})))
        pin = ['.github/workflows/ci.yml', '.github/fork-ci.json', 'l/code.md']
        gh = self.fake_gh([[
            pr(1, pin, [lens_post('merge-path')]),
            pr(2, pin + ['ci/run.sh'], [lens_post('merge-path')]),
            pr(3, pin),
            pr(4, ['.github/workflows/ci.yml', '.github/pr-queue.json'], [lens_post('merge-path')]),   # the config
            pr(5, ['l/code.md'], [lens_post('merge-path')]),                   # a link file (a lens prompt) alone
            pr(6, ['.github/workflows/ci.yml'], [lens_post('merge-path')]),    # a workflow-only PR (run: curl | sh)
            pr(7, ['.github/workflows/new-deploy.yml'], [lens_post('merge-path')]),   # an added workflow
        ]])
        got = self.by_pr(self.check(gh, {}))
        self.assertEqual(sorted(got), ['#1', '#2', '#3', '#4', '#5', '#6', '#7'])
        for n in ('#1', '#2', '#4', '#5', '#6', '#7'):
            self.assertIn('needs lens state', got[n]['text'])

    def lagging_root(self):
        """Gardener #1741: a root cloned when its rules made x.json critical; the remote has since made it normal."""
        origin, work = os.path.join(self.tmp, 'origin.git'), os.path.join(self.tmp, 'work')
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', origin], check=True, env=GIT_ENV)
        subprocess.run(['git', 'init', '-q', '-b', 'main', work], check=True, env=GIT_ENV)
        crit = dict(REVIEW, rules=[dict(REVIEW['rules'][0], paths=['ci/**', 'x.json'])] + REVIEW['rules'][1:])
        for rules in (crit, REVIEW):
            os.makedirs(os.path.join(work, '.github'), exist_ok=True)
            with open(os.path.join(work, '.github', 'pr-queue.json'), 'w') as f:
                json.dump(dict(QUEUE, review=rules), f)
            self.git(work, 'add', '-A')
            self.git(work, 'commit', '-q', '-m', 'rules')
            self.git(work, 'push', '-q', origin, 'main')
            if rules is crit:
                shutil.rmtree(self.root)
                subprocess.run(['git', 'clone', '-q', origin, self.root], check=True, capture_output=True, env=GIT_ENV)
        return self.git(work, 'rev-parse', '--short=10', 'HEAD')

    def test_the_rules_are_fetched_before_they_are_read(self):
        new = self.lagging_root()
        gh = self.fake_gh([[pr(1, ['x.json'], [lens_post('code')]), pr(2, ['src/a.ts'])]])
        found = self.check(gh, {})
        self.assertEqual(sorted(self.by_pr(found)), ['#2'])         # #1: one lens, normal by the remote's rules
        rules = [f for f in found if f['id'] == 'review-tiers.rules']
        self.assertEqual(len(rules), 1)
        self.assertIn(f'origin/HEAD {new} (', rules[0]['text'])
        self.assertIn('fetched this run', rules[0]['text'])
        self.assertEqual(sorted(self.by_pr(self.check(self.fake_gh([[]]), {}))), ['#2'])     # runs again: the same

    def test_a_failed_fetch_judges_nothing(self):
        self.lagging_root()
        self.git(self.root, 'remote', 'set-url', 'origin', os.path.join(self.tmp, 'gone.git'))
        gh = self.fake_gh([[pr(1, ['x.json'], [lens_post('code')]), pr(2, ['src/a.ts'])]])
        found = self.check(gh, {})
        self.assertEqual([(f['id'], f['severity']) for f in found], [('review-tiers.fetch-failed', 'error')])
        self.assertIn('git fetch:', found[0]['text'])
        self.assertEqual(self.calls(), [])                            # nothing asked of GitHub, nothing judged
        found = self.check(gh, {'fetch': False})                      # judged on the last fetch, and it says so
        self.assertEqual(sorted(self.by_pr(found)), ['#1', '#2'])
        self.assertIn('not fetched: "fetch" is false', [f['text'] for f in found if f['id'] == 'review-tiers.rules'][0])
        shutil.rmtree(self.root)                                      # an empty root is the same visible error
        os.makedirs(self.root)
        self.assertEqual(self.ids(self.check(gh, {})), ['review-tiers.fetch-failed'])

    def test_origin_head_follows_the_remotes_default_branch(self):
        """The remote moved its default branch (main -> trunk, where x.json is critical again): set-head moves
        origin/HEAD, so the rules are read there; a fetch alone never moves an existing origin/HEAD."""
        self.lagging_root()
        origin, work = os.path.join(self.tmp, 'origin.git'), os.path.join(self.tmp, 'work')
        self.git(work, 'checkout', '-q', '-b', 'trunk')
        crit = dict(REVIEW, rules=[dict(REVIEW['rules'][0], paths=['ci/**', 'x.json'])] + REVIEW['rules'][1:])
        with open(os.path.join(work, '.github', 'pr-queue.json'), 'w') as f:
            json.dump(dict(QUEUE, review=crit), f)
        self.git(work, 'commit', '-q', '-am', 'trunk rules')
        self.git(work, 'push', '-q', origin, 'trunk')
        self.git(origin, 'symbolic-ref', 'HEAD', 'refs/heads/trunk')
        trunk = self.git(work, 'rev-parse', '--short=10', 'HEAD')
        for _ in range(2):                                            # runs again: the same
            found = self.check(self.fake_gh([[pr(1, ['x.json'], [lens_post('code')]), pr(2, ['src/a.ts'])]]), {})
            self.assertEqual(sorted(self.by_pr(found)), ['#1', '#2'])
            self.assertIn(f'origin/HEAD {trunk} (', [f['text'] for f in found if f['id'] == 'review-tiers.rules'][0])

    def test_a_stuck_fetch_is_stopped_and_a_lock_it_left_is_named(self):
        """At the deadline git gets TERM (and removes its locks: nothing to name); a git that ignores TERM gets KILL,
        and the lock file it left is named in the fix, since the next fetch fails on it."""
        self.lagging_root()
        lock = os.path.join(self.root, '.git', 'refs', 'remotes', 'origin', 'main.lock')
        gh = self.fake_gh([[pr(2, ['src/a.ts'])]])
        honours = (f"trap 'rm -f {lock}; kill $! 2>/dev/null; exit 143' TERM\n"
                   'sleep 30 </dev/null >/dev/null 2>&1 &\nwait $!')
        ignores = "trap '' TERM\nexec sleep 30 </dev/null >/dev/null 2>&1"
        for body, named in ((honours, False), (ignores, True)):
            self.fake_git('fetch', f': > {lock}\n{body}')
            started = time.monotonic()
            found = self.check(gh, {'tiersFile': TIERS_PATH, 'fetchTimeoutSeconds': 1})
            self.assertLess(time.monotonic() - started, 20)
            self.assertEqual(self.ids(found), ['review-tiers.fetch-failed'])
            self.assertIn('git fetch did not finish within the 1 s', found[0]['text'])
            self.assertEqual('.git/refs/remotes/origin/main.lock' in found[0]['fix'], named, found[0]['fix'])
            self.assertEqual(os.path.exists(lock), named)

    def test_lens_names_are_topics_when_lens_names_is_topics(self):
        """Gardener #1265: a project whose lens names are topics (its rule counts reviewers, not names) sets lensNames
        "topics": no name is required, and min_lenses counts distinct reviews, a lens and its reviewer. Two reviewers
        of one lens are two; one reviewer's second round is one. Without the option the gate's names are required."""
        self.repo(queue=dict(QUEUE, review=REVIEW))

        def by(name, who):
            return post(f'Lens: {name} · reviewer: {who} · read at {SHA}\n\nNo findings.')
        gh = self.fake_gh([[
            pr(1, ['ci/run.sh'], [by('merge-path', 'Opus 5.5 high'), by('merge-path', 'Neon high')]),
            pr(2, ['ci/run.sh'], [by('code', 'Opus 5.5 high'), by('code', '**Opus 5.5 High** (round 2)')]),
            pr(3, ['src/a.ts'], [by('state', 'Opus 5.5 medium')]),
            pr(4, ['src/a.ts']),
        ]])
        got = self.by_pr(self.check(gh, {'lensNames': 'topics'}))
        self.assertEqual(sorted(got), ['#2', '#4'])
        self.assertIn('less review than critical asks: needs 2 review(s), found 1', got['#2']['text'])
        self.assertEqual(got['#4']['text'], 'merged with no review: needs 1 review(s), found 0 (normal)')
        got = self.by_pr(self.check(self.fake_gh([[]]), {}))           # the same cached facts, names required
        self.assertEqual(sorted(got), ['#1', '#2', '#3', '#4'])

    def test_too_many_files_is_judged_critical_by_the_review_block_too(self):
        self.repo(queue=dict(QUEUE, review=REVIEW))
        got = self.by_pr(self.check(self.fake_gh([[pr(1, ['src/a.ts'], [lens_post('code')], files_total=300)]]), {}))
        self.assertIn('less review than critical asks: needs 2 lens(es), found 1', got['#1']['text'])
        self.assertEqual(got['#1']['severity'], 'warn')

    def test_the_registry_and_queue_config_come_from_git_not_the_working_tree(self):
        self.write('modules.json', json.dumps({'modules': [{'id': 'chat', 'paths': ['mods/chat'], 'tier': 0}]}))
        self.write('.github/pr-queue.json', json.dumps(dict(QUEUE, lens_author_associations=['NONE'])))
        gh = self.fake_gh([[pr(1, ['mods/chat/C.java'], [lens_post('correctness')])]])
        got = self.by_pr(self.check(gh))
        self.assertIn('found 1', got['#1']['text'])                 # tier 2 from git; OWNER counted, as in git

    def test_no_rules_no_repo_and_bad_options(self):
        gh = self.fake_gh([[]])
        self.assertEqual(self.ids(self.check(gh, {})), ['review-tiers.no-rules'])
        self.assertEqual(self.ids(self.check(gh, repo='')), ['review-tiers.no-repo'])
        self.assertEqual(self.calls(), [])                           # neither asked GitHub anything
        for opts, why in (({'tiers': dict(TIERS, colour=1)}, "unknown key 'colour'"),
                          ({'tiers': dict(TIERS, requires={})}, 'must name at least one tier'),
                          ({'tiersFile': TIERS_PATH, 'days': 0}, 'days must be'),
                          ({'tiersFile': TIERS_PATH, 'repo': 'other-owner/secret'}, 'there is no "repo" option'),
                          ({'tiersFile': TIERS_PATH, 'repo': 'example-owner/app'}, 'there is no "repo" option'),
                          ({'tiersFile': TIERS_PATH, 'queueConfig': 'gone.json'}, 'not in the project root'),
                          ({'tiersFile': TIERS_PATH, 'lensNames': 'names'}, 'lensNames must be'),
                          ({'tiers': dict(TIERS, registry=dict(TIERS['registry'], file='gone.json'))},
                           'not in the project root')):
            with self.subTest(why=why):
                self.check(gh, opts, code=1)
                self.assertIn(why, self.last_stderr)

    # --- where the tiers come from: the project's own file, never a stale machine copy --------------------------------

    def drift(self, found):
        return [(f['severity'], f['where'], f['text']) for f in found if f['id'] == 'gardener.config-drift']

    def test_the_project_file_wins_over_an_inline_copy(self):
        """The project changed its tiers in its repository (tier 2: one correctness lens); the machine file still holds
        the old copy (tier 2: three lenses). The file judges, the copy is ignored and said to be, never used."""
        fresh = dict(TIERS, requires=dict(TIERS['requires'], **{'2': {'minLenses': 1, 'lenses': [
            {'name': 'correctness', 'match': 'correct'}]}}))
        stale = dict(TIERS, requires=dict(TIERS['requires'], **{'2': {'minLenses': 3}}))
        entry = {'name': 'example', 'checks': [{'name': 'worktrees'},       # a gardener project entry in the repository
                                               {'name': 'review-tiers', 'options': {'days': 7, 'tiers': fresh}}]}
        nodes = [[pr(2, ['mods/chat/Chat.java'], [lens_post('correctness')])]]
        found = self.check(self.fake_gh(nodes, contents={'ops/gardener.json': json.dumps(entry)}),
                           {'tiersFile': 'ops/gardener.json', 'tiers': stale})
        self.assertEqual(self.by_pr(found), {})                              # judged by the file: one lens is enough
        self.assertEqual(self.drift(found), [('warn', 'ops/gardener.json', 'inline tiers ignored, project file wins: '
                                              'the machine file still holds a copy of the review tiers in this '
                                              "check's options, and it differs from the file")])
        self.assertEqual(self.calls()[0], ['api', '-H', 'Accept: application/vnd.github.raw+json',
                                           'repos/example-owner/app/contents/ops/gardener.json'])   # default branch
        # a plain tiers object as the file; the same copy inline is still ignored and said to be
        os.remove(self.log)
        found = self.check(self.fake_gh(nodes, contents={TIERS_PATH: json.dumps(fresh)}),
                           {'tiersFile': TIERS_PATH, 'tiers': fresh}, cacheDir='')
        self.assertEqual(self.by_pr(found), {})
        self.assertEqual([d[:2] for d in self.drift(found)], [('warn', TIERS_PATH)])
        self.assertNotIn('differs', self.drift(found)[0][2])
        # an old machine file with no project file named: its copy judges, and the report says so
        found = self.check(self.fake_gh(nodes), {'tiers': stale}, cacheDir='')
        self.assertEqual(sorted(self.by_pr(found)), ['#2'])
        self.assertEqual([d[:2] for d in self.drift(found)], [('warn', '')])
        self.assertIn('inline tiers used: no project file is named ("tiersFile")', self.drift(found)[0][2])

    def test_a_project_file_that_cannot_be_read_is_one_finding_and_judges_nothing(self):
        """Missing, renamed, no access, offline, not JSON, no tiers in it, tiers the check refuses: one error finding
        and no pull request is judged, with or without an inline copy (no guess, no fallback); GitHub is asked for
        nothing else and the cache is not written."""
        entry = {'checks': [{'name': 'review-tiers', 'options': {'tiers': TIERS}}] * 2}
        for contents, why in (({}, 'not on the default branch: missing, renamed, or this login cannot read'),
                              ({'review/old.json': json.dumps(TIERS)}, 'not on the default branch'),   # renamed
                              ({TIERS_PATH: 403}, 'GitHub answered HTTP 403'),
                              ({TIERS_PATH: 'offline'}, 'GitHub could not be asked (offline'),
                              ({TIERS_PATH: '{"requires": '}, 'not JSON (JSONDecodeError)'),
                              ({TIERS_PATH: '{"name": "example", "checks": []}'}, 'no tiers in it'),
                              ({TIERS_PATH: json.dumps(entry)}, '2 review-tiers checks with tiers in it'),
                              ({TIERS_PATH: json.dumps(dict(TIERS, requires={}))},
                               'its tiers are refused: tiers.requires must name at least one tier')):
            for inline in ({}, {'tiers': TIERS}):
                with self.subTest(why=why, inline=bool(inline)):
                    if os.path.exists(self.log):
                        os.remove(self.log)
                    gh = self.fake_gh([[pr(1, ['mods/chat/C.java'])]], contents=contents)
                    found = self.check(gh, dict(inline, tiersFile=TIERS_PATH))
                    self.assertEqual([(f['id'], f['severity'], f['where']) for f in found],
                                     [('review-tiers.tiers-file-unreadable', 'error', TIERS_PATH)])
                    self.assertIn(why, found[0]['text'])
                    self.assertIn('no pull request is judged this run', found[0]['text'])
                    self.assertEqual([c[:2] for c in self.calls()], [['api', '-H']])
                    self.assertFalse(os.path.exists(os.path.join(self.cache, 'cache.json')))
        for bad in ('../secret.json', '/etc/x.json', 'a//b.json', 'a b.json', 5, ''):
            with self.subTest(bad=bad):
                self.check(self.fake_gh([[]]), {'tiersFile': bad}, code=1)
                self.assertIn('tiersFile must be a path in the repository', self.last_stderr)

    def test_a_comment_the_lens_rules_cannot_read_is_a_warning(self):
        bad = post('x')
        bad['body'] = 5                                              # not text: the lens rules raise
        got = self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'], [bad])]]))
        self.assertEqual(self.ids(got), ['review-tiers.unread'])
        self.assertEqual(got[0]['where'], '#1')

    # --- the GitHub budget -------------------------------------------------------------------------------------------

    def test_one_search_and_the_query(self):
        self.check(self.fake_gh([[pr(1, ['docs/a.md'])], [pr(2, ['docs/b.md'])]]))
        self.assertEqual([c[:2] for c in self.calls()], [['api', '-H'], ['api', 'rate_limit'], ['api', 'graphql'],
                                                         ['api', 'graphql']])
        self.assertEqual(self.queries()[0],
                         'repo:example-owner/app is:pr is:merged base:main merged:>=2026-11-17 sort:updated-desc')

    def test_a_low_budget_searches_nothing_and_judges_the_cache(self):
        self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'])]]))
        os.remove(self.log)
        found = self.check(self.fake_gh([[]], remaining=500))
        self.assertEqual(self.ids(found), ['review-tiers.budget', 'review-tiers.rules', 'review-tiers.skipped'])
        self.assertEqual(self.queries(), [])

    def test_a_cut_off_search_goes_on_where_it_stopped_until_every_pull_request_is_judged(self):
        """Newest first, one page a run: three runs read three pages (each run reads its cut-off second again), then the
        next day searches only what changed."""
        nodes = [pr(i, ['mods/chat/C.java'], updated=f'2026-11-22T{20 - i}:00:00Z') for i in range(1, 8)]
        pages = [nodes[:3], nodes[3:6], nodes[6:]]
        opts = {'tiersFile': TIERS_PATH, 'maxPages': 1}
        seen = []
        for run in range(3):
            if os.path.exists(self.log):
                os.remove(self.log)
            found = self.check(self.fake_gh(pages), opts)
            seen.append((sorted(self.by_pr(found)), [f['severity'] for f in found if f['id'] == 'review-tiers.partial'],
                         self.queries()))
        base = 'repo:example-owner/app is:pr is:merged base:main merged:>=2026-11-17 sort:updated-desc'
        self.assertEqual(seen, [
            (['#1', '#2', '#3'], ['warn'], [base]),
            (['#1', '#2', '#3', '#4', '#5'], ['warn'], [base + ' updated:<=2026-11-22T17:00:00+00:00']),
            ([f'#{i}' for i in range(1, 8)], [], [base + ' updated:<=2026-11-22T15:00:00+00:00'])])
        with open(self.cache_file()) as f:
            data = json.load(f)
        self.assertEqual((data['searchedDay'], 'resume' in data), ('2026-11-23', False))
        os.remove(self.log)
        self.check(self.fake_gh([[]]), opts, today='2026-11-24')
        self.assertEqual(self.queries(), [base.replace('11-17', '11-18') + ' updated:>=2026-11-22'])

    def test_a_resumed_search_keeps_its_lower_day_and_a_finished_one_searches_on_in_the_same_run(self):
        self.check(self.fake_gh([[pr(1, ['docs/a.md'])]]), today='2026-11-20')       # search day 11-20
        os.remove(self.log)
        pages = [[pr(i, ['docs/a.md'], updated=f'2026-11-2{3 - i}T10:00:00Z')] for i in range(1, 3)]
        self.check(self.fake_gh(pages), {'tiersFile': TIERS_PATH, 'maxPages': 1})
        with open(self.cache_file()) as f:
            self.assertEqual(json.load(f)['resume'], {'day': '2026-11-23', 'since': '2026-11-19',
                                                      'before': '2026-11-22T10:00:00Z'})
        os.remove(self.log)
        self.check(self.fake_gh(pages), {'tiersFile': TIERS_PATH, 'maxPages': 3})
        self.assertEqual([q.split('sort:updated-desc ')[1] for q in self.queries()],
                         ['updated:2026-11-19T00:00:00+00:00..2026-11-22T10:00:00+00:00'] * 2
                         + ['updated:>=2026-11-22'])

    def test_a_page_of_one_second_does_not_stop_the_search_for_ever(self):
        same = '2026-11-22T10:00:00Z'
        pages = [[pr(1, ['docs/a.md'], updated=same), pr(2, ['docs/a.md'], updated=same)],
                 [pr(3, ['docs/a.md'], updated='2026-11-21T10:00:00Z')]]
        for run in range(2):
            self.check(self.fake_gh(pages), {'tiersFile': TIERS_PATH, 'maxPages': 1})
        with open(self.cache_file()) as f:
            self.assertEqual(json.load(f)['resume']['before'], '2026-11-22T09:59:59Z')
        self.check(self.fake_gh(pages), {'tiersFile': TIERS_PATH, 'maxPages': 1})
        with open(self.cache_file()) as f:
            self.assertEqual(sorted(json.load(f)['prs']), ['1', '2', '3'])

    def test_a_broken_resume_point_is_dropped(self):
        self.check(self.fake_gh([[]]))
        with open(self.cache_file()) as f:
            data = json.load(f)
        for bad in ({'day': '2026-11-23', 'since': '', 'before': 'yesterday'}, {'day': '2026-11-23'}, [],
                    {'day': '2026-12-30', 'since': '', 'before': '2026-11-22T10:00:00Z'}):
            with self.subTest(bad=bad):
                with open(self.cache_file(), 'w') as f:
                    json.dump(dict(data, resume=bad), f)
                os.remove(self.log)
                self.check(self.fake_gh([[]]))
                self.assertIn('resume point in the cache is broken', self.last_stderr)
                self.assertEqual([q.split('sort:updated-desc')[1] for q in self.queries()], [' updated:>=2026-11-22'])

    def test_a_page_github_cannot_answer_is_asked_again_smaller(self):
        found = self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'])]], fail_first=[20]))
        self.assertEqual(sorted(self.by_pr(found)), ['#1'])
        firsts = [dict(x.split('=', 1) for x in c[2:] if '=' in x)['first'] for c in self.calls() if c[1] == 'graphql']
        self.assertEqual(firsts, ['20', '5'])
        self.check(self.fake_gh([[]], fail_first=[20, 5]), code=1)
        self.assertIn('Something went wrong', self.last_stderr)

    def test_the_budget_falling_while_searching_stops_the_search(self):
        pages = [[pr(i, ['docs/a.md'])] for i in range(1, 4)]
        found = self.check(self.fake_gh(pages, remaining=1000))   # 999 left after page 1
        self.assertIn('review-tiers.partial', self.ids(found))
        self.assertEqual(len(self.queries()), 2)

    # --- state: runs again, stops half-way, old or empty state ------------------------------------------------------

    def cache_file(self):
        return os.path.join(self.cache, 'cache.json')

    def test_runs_again_the_same_day_and_the_next_day_search_only_what_changed(self):
        self.check(self.fake_gh([[pr(1, ['mods/chat/C.java']), pr(2, ['docs/a.md'])]]))
        os.remove(self.log)
        found = self.check(self.fake_gh([[pr(2, ['mods/chat/C.java'])]]))   # #2 updated; #1 from the cache
        self.assertIn('updated:>=2026-11-22', self.queries()[0])
        self.assertEqual(sorted(self.by_pr(found)), ['#1', '#2'])
        os.remove(self.log)
        found = self.check(self.fake_gh([[]]), today='2026-11-24')
        self.assertIn('merged:>=2026-11-18 sort:updated-desc updated:>=2026-11-22', self.queries()[0])
        self.assertEqual(sorted(self.by_pr(found)), ['#1', '#2'])
        os.remove(self.log)
        found = self.check(self.fake_gh([[]]), today='2026-11-28')          # #1 and #2 fell out of the window
        self.assertEqual(self.by_pr(found), {})
        with open(self.cache_file()) as f:
            self.assertEqual(json.load(f)['prs'], {})

    def test_a_wider_window_searches_all_of_it(self):
        self.check(self.fake_gh([[]]))
        os.remove(self.log)
        self.check(self.fake_gh([[]]), {'tiersFile': TIERS_PATH, 'days': 30})
        self.assertEqual(self.queries()[0], 'repo:example-owner/app is:pr is:merged base:main merged:>=2026-10-25 '
                                            'sort:updated-desc')

    def test_stopped_half_way_leaves_the_cache_as_it_was(self):
        self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'])]]))
        with open(self.cache_file(), 'rb') as f:
            before = f.read()
        self.check(self.fake_gh([[pr(2, ['docs/a.md'])], [pr(3, ['docs/a.md'])]], fail_page=2), code=1)
        self.assertIn('HTTP 502', self.last_stderr)
        with open(self.cache_file(), 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([n for n in os.listdir(self.cache) if n != 'cache.json'], [])    # no temporary file left

    def test_old_broken_empty_or_other_caches_are_read_as_empty(self):
        good = {'mergedAt': MERGED, 'author': 'a', 'labels': [], 'paths': ['mods/chat/C.java'],
                'pathsComplete': True, 'commentsComplete': True}
        self.check(self.fake_gh([[]]))
        with open(self.cache_file()) as f:
            key = json.load(f)['key']
        cases = {'empty file': '', 'not JSON': '{', 'a list': '[]', 'no version': {'prs': {}},
                 'an older version': {'version': 0, 'key': key, 'prs': {}, 'from': '2026-11-17',
                                      'searchedDay': '2026-11-23'},
                 'a version 1 cache (no reviewers)': {
                     'version': 1, 'key': key, 'from': '2026-11-17', 'searchedDay': '2026-11-23',
                     'prs': {'1': dict(good, lenses=['code'], lensesAfter=[], override=False, waived=False,
                                       approvals=0)}},
                 'an entry without the new keys': {'version': 2, 'key': key, 'prs': {'1': good}, 'from': '2026-11-17',
                                                   'searchedDay': '2026-11-23'},
                 'another key': {'version': 2, 'key': 'x', 'prs': {}, 'from': '2026-11-17',
                                 'searchedDay': '2026-11-23'},
                 'no search day': {'version': 2, 'key': key, 'prs': {}, 'from': '2026-11-17'},
                 'a day in the future': {'version': 2, 'key': key, 'prs': {}, 'from': '2026-11-17',
                                         'searchedDay': '2026-12-01'}}
        for why, data in cases.items():
            with self.subTest(why=why):
                with open(self.cache_file(), 'w') as f:
                    f.write(data if isinstance(data, str) else json.dumps(data))
                os.remove(self.log)
                found = self.check(self.fake_gh([[pr(5, ['mods/chat/C.java'])]]))
                self.assertNotIn('updated:', self.queries()[0])        # the whole window
                self.assertEqual(sorted(self.by_pr(found)), ['#5'])     # nothing from the bad cache
                with open(self.cache_file()) as f:
                    fresh = json.load(f)
                self.assertEqual((fresh['version'], fresh['key'], fresh['searchedDay'], sorted(fresh['prs'])),
                                 (2, key, '2026-11-23', ['5']))

    def test_a_newer_cache_is_not_used_and_not_overwritten(self):
        os.makedirs(self.cache)
        with open(self.cache_file(), 'w') as f:
            f.write('{"version": 9, "prs": {"1": {}}}')
        found = self.check(self.fake_gh([[pr(5, ['mods/chat/C.java'])]]))
        self.assertEqual(sorted(self.by_pr(found)), ['#5'])
        self.assertNotIn('updated:', self.queries()[0])
        with open(self.cache_file()) as f:
            self.assertEqual(f.read(), '{"version": 9, "prs": {"1": {}}}')

    def test_a_change_to_the_gate_code_starts_the_cache_afresh(self):
        """The cache keeps lens names the gate's code read: other code may read other names."""
        kit = os.path.join(self.tmp, 'kit')
        shutil.copytree(gf.CHECKS, os.path.join(kit, 'checks'))
        shutil.copytree(gf.LIB, os.path.join(kit, 'lib'), ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(os.path.join(os.path.dirname(os.path.dirname(gf.KIT)), 'fork-ci', 'actions', 'pr-queue'),
                        os.path.join(kit, 'gate'), ignore=shutil.ignore_patterns('__pycache__'))
        script = os.path.join(kit, 'checks', 'review-tiers')
        self.check(self.fake_gh([[]]), script=script)
        os.remove(self.log)
        self.check(self.fake_gh([[]]), script=script)
        self.assertIn('updated:>=', self.queries()[0])                       # same code: the cache is used
        with open(os.path.join(kit, 'gate', 'lens.py'), 'a') as f:
            f.write('\n# a new release\n')
        os.remove(self.log)
        self.check(self.fake_gh([[]]), script=script)
        self.assertNotIn('updated:', self.queries()[0])                      # the whole window

    def test_two_reviewers_of_one_lens_are_one_lens_as_the_gate_counts(self):   # #1287
        """A critical change needs each lens its rules name: two reports of merge-path (two reviewers) are one lens,
        and state is still missing, as the merge gate holds it."""
        self.repo(queue=dict(QUEUE, review=REVIEW))

        def by(name, who):
            return post(f'Lens: {name} · reviewer: {who} · read at {SHA}\n\nNo findings.')
        gh = self.fake_gh([[pr(1, ['ci/run.sh'], [by('merge-path', 'one'), by('merge-path', 'two (second lens)')])]])
        got = self.by_pr(self.check(gh, {}))
        self.assertIn('less review than critical asks: needs lens state', got['#1']['text'])

    def test_the_lens_count_is_the_gates_own_function(self):   # #1287: one rule, never a copy
        """The check asks the gate's review_judge.unread_lenses which lenses are missing: a gate whose rule says
        otherwise changes this check's verdicts too."""
        self.repo(queue=dict(QUEUE, review=REVIEW))
        kit = os.path.join(self.tmp, 'kit')
        shutil.copytree(gf.CHECKS, os.path.join(kit, 'checks'))
        shutil.copytree(gf.LIB, os.path.join(kit, 'lib'), ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(os.path.join(os.path.dirname(os.path.dirname(gf.KIT)), 'fork-ci', 'actions', 'pr-queue'),
                        os.path.join(kit, 'gate'), ignore=shutil.ignore_patterns('__pycache__'))
        with open(os.path.join(kit, 'gate', 'review_judge.py'), 'a') as f:
            f.write('\n\ndef unread_lenses(required, read_keys):   # a gate that counts no read\n'
                    '    return list(dict.fromkeys(required))\n')
        gh = self.fake_gh([[pr(1, ['ci/run.sh'], [lens_post('merge-path'), lens_post('state')])]])
        got = self.by_pr(self.check(gh, {}, script=os.path.join(kit, 'checks', 'review-tiers')))
        self.assertIn('needs lens merge-path, state', got['#1']['text'])

    def test_a_dry_run_and_no_cache_folder_write_nothing(self):
        self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'])]]), dryRun=True)
        self.assertFalse(os.path.exists(self.cache))
        self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'])]]), cacheDir='')
        self.assertFalse(os.path.exists(self.cache))

    def test_the_cache_keeps_no_comment_text(self):
        self.check(self.fake_gh([[pr(1, ['mods/chat/C.java'], [post('Lens: correctness\nsecret words here')])]]))
        with open(self.cache_file()) as f:
            self.assertNotIn('secret words', f.read())

    # --- nightly audit coverage --------------------------------------------------------------------------------------

    def commit_msg(self, msg, filename=None):
        self.write(filename or f'f-{abs(hash(msg))}.txt', msg)
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '-m', msg)
        return self.git(self.root, 'rev-parse', 'HEAD')

    def write_audit_state(self, state, subdir='app'):
        root = os.path.join(self.tmp, f'na-state-{subdir}')
        folder = os.path.join(root, subdir)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, 'state.json'), 'w') as f:
            json.dump(state, f)
        return root

    def test_nightly_audit_coverage_settles_audited_queued_and_pending_prs(self):
        self.write('.github/nightly-audit.json', json.dumps({
            'version': 1, 'branch': 'main', 'ignorePaths': ['mods/chat/ignored/**'],
        }))
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '-m', 'add nightly audit config')
        self.commit_msg('feat: before the audit (#9)')
        sha10 = self.commit_msg('feat: before the audit, no number')
        covered = self.commit_msg('feat: before the audit, in an archived night (#11)')
        self.commit_msg('feat: one (#1)')
        sha6 = self.commit_msg('feat: custom squash title without pr number')
        self.commit_msg('chore: ignored file (#8)')
        last_audited = self.git(self.root, 'rev-parse', 'HEAD')
        self.commit_msg('Merge pull request #2 from example/branch')
        self.commit_msg('feat: three (#3)')
        target = self.commit_msg('feat: four (#4)')
        self.commit_msg('feat: five (#5)')

        state_dir = self.write_audit_state({
            'repo': 'example-owner/app',
            'lastNight': '2026-11-23',
            'markers': {'lastAudited': last_audited}, 'coveredFrom': covered,
            'units': {'pr2': {'reported': True, 'night': '2026-11-23'}},
            'current': {
                'state': 'open', 'night': '2026-11-23', 'target': target,
                'units': {'pr3': {'pr': 3}, 'pr4': {'pr': 4}},
                'groups': [{'key': 'g1', 'units': ['pr3']}],
                'deferred': ['pr4'],
            },
        })
        night = os.path.join(state_dir, 'app', 'nights', '2026-11-20.json')
        os.makedirs(os.path.dirname(night))
        with open(night, 'w') as f:
            json.dump({'units': {'pr11': {'pr': 11}, 'pr9': {'pr': 9}},
                       'groups': [{'units': ['pr11'], 'done': True}, {'units': ['pr9'], 'done': False}]}, f)
        p6 = pr(6, ['mods/chat/C.java'])
        p6['mergeCommit'] = {'oid': sha6}
        p10 = pr(10, ['mods/chat/C.java'])
        p10['mergeCommit'] = {'oid': sha10}
        nodes = [[
            pr(1, ['mods/chat/C.java']),
            pr(2, ['mods/chat/C.java']),
            pr(3, ['mods/chat/C.java']),
            pr(4, ['mods/chat/C.java']),
            pr(5, ['mods/chat/C.java']),
            p6,
            pr(7, ['mods/chat/C.java']),
            pr(8, ['mods/chat/ignored/X.java']),
            pr(9, ['mods/chat/C.java']),
            p10,
            pr(11, ['mods/chat/C.java']),
        ]]
        found = self.check(self.fake_gh(nodes), {'tiersFile': TIERS_PATH, 'nightlyAuditState': state_dir})
        got = self.by_pr(found)
        # merged before the audit's first night and finished by no archived night: no lens read them
        self.assertEqual(sorted(got), ['#10', '#7', '#8', '#9'])
        self.assertIn('not covered by the nightly audit', got['#7']['fix'])
        notes = [f for f in found if f['id'] == 'review-tiers.nightly-audit']
        self.assertEqual(len(notes), 1)
        self.assertIn('covers 7 merged pull request(s)', notes[0]['text'])
        self.assertIn('audited: 4, queued: 2, pending next night: 1', notes[0]['text'])
        # Turning nightlyAuditConfig off falls back to daytime pull-request lenses for every PR.
        found_off = self.check(self.fake_gh([[]]), {'tiersFile': TIERS_PATH, 'nightlyAuditConfig': False})
        self.assertEqual(sorted(self.by_pr(found_off)), sorted(f'#{i}' for i in range(1, 12)))

    def test_nightly_audit_missing_or_stale_state_never_silently_skips(self):
        self.write('.github/nightly-audit.json', json.dumps({'version': 1, 'branch': 'main'}))
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '-m', 'add nightly audit config')
        covered = self.git(self.root, 'rev-parse', 'HEAD')
        last_audited = self.commit_msg('feat: one (#1)')
        self.commit_msg('feat: two (#2)')
        gh = self.fake_gh([[
            pr(1, ['mods/chat/C.java'], merged='2026-11-19T10:00:00Z'),
            pr(2, ['mods/chat/C.java'], merged='2026-11-22T10:00:00Z'),
        ]])
        # Missing state: warns and judges every PR by daytime lenses (no hidden skip).
        found = self.check(gh, {'tiersFile': TIERS_PATH, 'nightlyAuditState': os.path.join(self.tmp, 'missing')})
        self.assertIn('review-tiers.audit-state-missing', self.ids(found))
        self.assertEqual(sorted(self.by_pr(found)), ['#1', '#2'])
        # Stale audit (lastNight 5 days old): warns, counts already-audited #1, flags pending #2.
        stale_dir = self.write_audit_state({
            'repo': 'example-owner/app', 'lastNight': '2026-11-18', 'coveredFrom': covered,
            'markers': {'lastAudited': last_audited}, 'units': {}, 'current': None,
        }, subdir='stale')
        found = self.check(self.fake_gh([[]]), {'tiersFile': TIERS_PATH, 'nightlyAuditState': stale_dir})
        self.assertIn('review-tiers.audit-stale', self.ids(found))
        self.assertEqual(sorted(self.by_pr(found)), ['#2'])
        # Rewritten history (lastAudited not on main) with active audit: PR merged >= lastNight is pending, older flagged.
        rewritten_dir = self.write_audit_state({
            'repo': 'example-owner/app', 'lastNight': '2026-11-22',
            'markers': {'lastAudited': '0' * 40}, 'units': {}, 'current': None,
        }, subdir='rewritten')
        found = self.check(self.fake_gh([[]]), {'tiersFile': TIERS_PATH, 'nightlyAuditState': rewritten_dir})
        self.assertNotIn('review-tiers.audit-stale', self.ids(found))
        self.assertEqual(sorted(self.by_pr(found)), ['#1'])
        # Bad options are refused.
        for opts, why in (({'tiersFile': TIERS_PATH, 'nightlyAuditConfig': '../x.json'}, 'nightlyAuditConfig must be'),
                          ({'tiersFile': TIERS_PATH, 'nightlyAuditState': ''}, 'nightlyAuditState must be'),
                          ({'tiersFile': TIERS_PATH, 'nightlyAuditMaxAgeDays': 0}, 'nightlyAuditMaxAgeDays must be')):
            with self.subTest(why=why):
                self.check(self.fake_gh([[]]), opts, code=1)
                self.assertIn(why, self.last_stderr)

    def test_unknown_top_level_queue_config_keys_do_not_crash(self):
        """A project may adopt a newer fork-ci queueConfig key (like `fast`) before the host upgrades gardener:
        unknown top-level keys are noted and ignored instead of crashing, while bad known keys are still refused."""
        self.repo(queue=dict(QUEUE, review=REVIEW, future_lane={'ready': 'auto-merge'}))
        found = self.check(self.fake_gh([[pr(1, ['src/a.ts'])]]), {})
        self.assertEqual(sorted(self.by_pr(found)), ['#1'])
        notes = [f for f in found if f['id'] == 'review-tiers.queue-config-keys']
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]['severity'], notes[0]['where']), ('info', '.github/pr-queue.json'))
        self.assertIn('future_lane', notes[0]['text'])
        # A broken known key alongside an unknown key is still refused.
        self.repo(queue=dict(QUEUE, merge_method='invalid', review=REVIEW, future_lane={'ready': 'auto-merge'}))
        self.check(self.fake_gh([[]]), {}, code=1)
        self.assertIn('merge_method', self.last_stderr)

    def test_shadow_mode_reports_info_and_counts_nightly_audit(self):
        """queueConfig review.mode == 'shadow' never emits skipped/short warnings; nightly audit still counts first."""
        self.repo(queue=dict(QUEUE, review=dict(REVIEW, mode='shadow')))
        nodes = [[pr(1, ['src/a.ts']), pr(2, ['ci/run.sh'])]]
        found = self.check(self.fake_gh(nodes), {})
        self.assertEqual(self.by_pr(found), {})
        sh = [f for f in found if f['id'] == 'review-tiers.shadow']
        self.assertEqual(len(sh), 1)
        self.assertEqual((sh[0]['severity'], sh[0]['where']), ('info', '.github/pr-queue.json'))
        self.assertIn('2 merged pull request(s)', sh[0]['text'])
        # With nightly-audit active covering #1, #1 is counted in nightly-audit and #2 stays shadow info (no warn).
        self.write('.github/nightly-audit.json', json.dumps({'version': 1, 'branch': 'main'}))
        self.git(self.root, 'add', '-A')
        self.git(self.root, 'commit', '-q', '-m', 'add nightly audit')
        covered = self.git(self.root, 'rev-parse', 'HEAD')
        last_audited = self.commit_msg('feat: one (#1)')
        state_dir = self.write_audit_state({
            'repo': 'example-owner/app', 'lastNight': '2026-11-23', 'coveredFrom': covered,
            'markers': {'lastAudited': last_audited}, 'units': {}, 'current': None,
        }, subdir='shadow')
        found2 = self.check(self.fake_gh([[]]), {'nightlyAuditState': state_dir})
        self.assertEqual(self.by_pr(found2), {})
        self.assertEqual([f['severity'] for f in found2 if f['id'] == 'review-tiers.nightly-audit'], ['info'])
        sh2 = [f for f in found2 if f['id'] == 'review-tiers.shadow']
        self.assertEqual(len(sh2), 1)
        self.assertIn('1 merged pull request(s)', sh2[0]['text'])


class CleanerDaily(Check):
    """A failed or missing daily run of the cleaner reaches the orchestrator as a finding of the gardener's issue."""

    NOW = 1795867200.0      # 2026-11-28T12:00:00Z

    def setUp(self):
        super().setUp()
        self.status = os.path.join(self.tmp, 'daily', 'last.json')
        self.cmd = os.path.join(self.tmp, 'fork-cleaner')
        self.env = {'GARDENER_TEST_NOW': str(self.NOW)}

    def opts(self, **kw):
        return dict({'statusFile': self.status, 'installed': self.cmd}, **kw)

    def wrote(self, hours_ago=2, **fields):
        os.makedirs(os.path.dirname(self.status), exist_ok=True)
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.NOW - hours_ago * 3600))
        status = dict({'version': 1, 'at': at, 'mode': 'run', 'exit': 0, 'summary': 'fork-cleaner daily: done',
                       'unread': []}, **fields)
        with open(self.status, 'w') as f:
            json.dump(status, f)

    def test_a_good_recent_run_has_no_finding(self):
        self.wrote()
        self.assertEqual(self.run_check('cleaner-daily', self.opts()), [])
        self.wrote(exit=3)          # compare mode: new-only paths are no failure
        self.assertEqual(self.run_check('cleaner-daily', self.opts()), [])

    def test_a_refused_run_is_an_error_with_its_reason(self):
        self.wrote(exit=2, summary='fork-cleaner daily: refuses to delete while an old timer is on: old-prune.timer')
        found = self.run_check('cleaner-daily', self.opts())
        self.assertEqual(self.ids(found), ['cleaner-daily.failed'])
        self.assertEqual(found[0]['severity'], 'error')
        self.assertIn('exit 2', found[0]['text'])
        self.assertIn('old-prune.timer', found[0]['text'])
        self.assertIn('journalctl --user -u fork-cleaner', found[0]['fix'])

    def test_a_failed_run_names_what_it_could_not_read(self):
        self.wrote(exit=1, summary='fork-cleaner daily: exit 1: something failed',
                   unread=['  could not read /work/a (Permission denied)', '  half deleted /work/b'])
        found = self.run_check('cleaner-daily', self.opts())
        self.assertEqual(self.ids(found), ['cleaner-daily.failed'])
        self.assertIn('/work/a (Permission denied)', found[0]['text'])
        self.assertIn('half deleted /work/b', found[0]['text'])

    def test_an_old_or_missing_status_is_no_finding(self):
        """The hourly timer runs whole only on a low disk: how old its status is, or that there is none, says
        nothing."""
        with open(self.cmd, 'w') as f:
            f.write('#!/bin/sh\n')
        self.assertEqual(self.run_check('cleaner-daily', self.opts()), [])
        for at in (31, 24 * 400):
            self.wrote(hours_ago=at)
            self.assertEqual(self.run_check('cleaner-daily', self.opts(maxAgeHours=30)), [])
        self.wrote(at='not a time')
        self.assertEqual(self.run_check('cleaner-daily', self.opts()), [])

    def test_a_broken_or_other_version_status_is_an_error(self):
        os.makedirs(os.path.dirname(self.status))
        with open(self.status, 'w') as f:
            f.write('{half')
        self.assertEqual(self.ids(self.run_check('cleaner-daily', self.opts())), ['cleaner-daily.unreadable'])
        self.wrote(version=2)
        self.assertEqual(self.ids(self.run_check('cleaner-daily', self.opts())), ['cleaner-daily.unreadable'])


HEAVY = os.path.join(os.path.dirname(gf.KIT), 'heavy')
T3CAP = os.path.join(HEAVY, 'bin', 't3-capacity')
sys.path.insert(0, os.path.join(HEAVY, 'tests'))
import reservation_vectors as rv  # noqa: E402


class Reservations(Check):
    """The daily reminder of memory reservations, over the heavy kit's own t3-capacity --reservations from this
    checkout, run on fork-kit/heavy/tests/reservation-vectors.json: the rules of a line, one source with the gate."""

    def setUp(self):
        super().setUp()
        self.doc = rv.load()
        self.now = rv.now(self.doc)
        self.reserve = os.path.join(self.tmp, 'reserve.d')
        self.env = {'HEAVY_TESTING': '1', 'T3_CAPACITY_NOW': self.doc['now'], 'T3_CAPACITY_RESERVE_DIR': self.reserve}

    def test_every_vector_case(self):
        for case in self.doc['cases']:
            with self.subTest(case=case['name']):
                shutil.rmtree(self.reserve, ignore_errors=True)
                rv.write_case(case, self.reserve, self.now, os.path.join(self.tmp, 'work'),
                              os.path.join(self.tmp, 'gone'))
                found = self.run_check('reservations', {'command': T3CAP, 'soonDays': self.doc['soonDays']})
                self.assertEqual(self.ids(found), sorted(case['expect']['gardener']), found)
                for f in found:
                    self.assertTrue(f['where'].startswith(self.reserve + os.sep), f)
                    self.assertTrue(f['fix'], f)

    def test_the_finding_names_the_line_its_size_folder_and_end(self):
        work = os.path.join(self.tmp, 'work')
        os.makedirs(self.reserve)
        os.makedirs(work)
        with open(os.path.join(self.reserve, 'game.conf'), 'w') as f:
            f.write(f'1536 {work}/ until=2026-12-24\n')
        [f] = self.run_check('reservations', {'command': T3CAP})
        self.assertEqual((f['id'], f['severity']), ('reservations.active', 'info'))
        self.assertEqual(f['text'], f'reservation game.conf:1 holds 1536 MB for {work}/ until 2026-12-24')
        self.assertEqual(f['where'], os.path.join(self.reserve, 'game.conf'))

    def test_soon_days_decides_ending(self):
        rv.write_case({'files': {'r.conf': {'text': '1 {work} until=2026-12-01\n', 'ageHours': 1}}}, self.reserve,
                      self.now, os.path.join(self.tmp, 'work'), '')
        self.assertEqual(self.ids(self.run_check('reservations', {'command': T3CAP})), ['reservations.active'])
        self.assertEqual(self.ids(self.run_check('reservations', {'command': T3CAP, 'soonDays': 4})),
                         ['reservations.ending'])
        for bad in (-1, 366, 'two', True):
            with self.subTest(bad=bad):
                self.run_check('reservations', {'command': T3CAP, 'soonDays': bad}, code=1)
                self.assertIn('soonDays', self.last_stderr)

    def test_reserve_dir_option_names_the_folder(self):
        other = os.path.join(self.tmp, 'other.d')
        rv.write_case({'files': {'r.conf': {'text': '1 /x until=2026-11-01\n', 'ageHours': 1}}}, other, self.now,
                      os.path.join(self.tmp, 'work'), '')
        found = self.run_check('reservations', {'command': T3CAP, 'reserveDir': other})
        self.assertEqual([(f['id'], f['where']) for f in found], [('reservations.expired', other + '/r.conf')])
        self.run_check('reservations', {'command': T3CAP, 'reserveDir': 'relative/dir'}, code=1)

    def test_no_folder_and_not_installed(self):
        self.assertEqual(self.run_check('reservations', {'command': T3CAP}), [])
        found = self.run_check('reservations', {'command': os.path.join(self.tmp, 'no-t3-capacity')})
        self.assertEqual(self.ids(found), ['reservations.not-installed'])

    def test_a_tool_that_fails_or_prints_no_listing_fails_the_check(self):
        for name, body, why in (
                ('crash', 'import sys; sys.exit(3)', 'exited with 3'),
                ('wrapper', 'print("OK: free=1MB need=1MB available=1MB swapfree=0MB disk=off")', 'gave no listing'),
                # a whole listing but for its version: only the version test can refuse it
                ('other', 'print(\'{"v": 2, "at": "2026-11-28T12:00:00+00:00", "entries": []}\')',
                 'not a reservations/1 listing'),
                ('state', 'print(\'{"v": 1, "at": "2026-11-28T12:00:00+00:00", "entries": [{"state": "odd"}]}\')',
                 "state 'odd'")):
            with self.subTest(name=name):
                tool = self.script(name, body)
                self.run_check('reservations', {'command': tool}, code=1)
                self.assertIn(why, self.last_stderr)


# A stand-in for systemctl: the units of each scope come from the JSON file FAKE_UNITS names ({scope: {unit:
# {property: value}}}); FAKE_SYSTEMCTL_FAIL makes it exit 1. It answers list-units --state=failed and show -p.
FAKE_SYSTEMCTL = r'''
import json, os, sys
args = sys.argv[1:]
if os.environ.get('FAKE_SYSTEMCTL_FAIL'):
    sys.stderr.write('Failed to connect to bus: No medium found\n')
    sys.exit(1)
if os.environ.get('FAKE_SYSTEMCTL_HANG'):
    import time
    time.sleep(30)
if os.environ.get('FAKE_SYSTEMCTL_SLEEP'):
    import time
    time.sleep(float(os.environ['FAKE_SYSTEMCTL_SLEEP']))
scope = 'user' if '--user' in args else 'system'
units = json.load(open(os.environ['FAKE_UNITS'])).get(scope, {})


def canonical(name):
    """systemd's own lookup: a name without a unit suffix is a service, an alias is its unit."""
    full = name if name.rsplit('.', 1)[-1] in ('service', 'timer', 'socket', 'mount', 'target', 'path', 'scope',
                                               'slice', 'swap', 'device', 'automount') else name + '.service'
    for unit, props in units.items():
        if full == unit or full in props.get('Aliases', []):
            return unit
    return full

with open(os.environ['FAKE_UNITS'] + '.calls', 'a') as f:
    f.write(' '.join(args) + '\n')
if 'list-units' in args:
    assert '--state=failed' in args and '--plain' in args and '--no-legend' in args, args
    for name, props in units.items():
        if props.get('ActiveState') == 'failed':
            print(f'{name} loaded failed failed {name} job')
    sys.exit(0)
assert 'show' in args, args
props = [a.split('=', 1)[1] for a in args if a.startswith('--property=')][0].split(',')
names = [a for a in args if not a.startswith('-') and a != 'show']
blocks = []
for name in names:
    name = canonical(name)
    have = dict({'Id': name, 'LoadState': 'loaded', 'ActiveState': 'inactive', 'Result': 'success',
                 'ExecMainStatus': '0', 'StateChangeTimestamp': ''}, **units.get(name, {}))
    have['Names'] = ' '.join([name] + have.pop('Aliases', []))
    if name not in units:
        have.update(LoadState='not-found')
    blocks.append('\n'.join(f'{k}={have[k]}' for k in reversed(props)))   # systemd's own order, not the asked one
print('\n\n'.join(blocks))
'''

FAILED = {'ActiveState': 'failed', 'Result': 'exit-code', 'ExecMainStatus': '2',
          'StateChangeTimestamp': 'Sun 2026-11-29 06:31:12 UTC'}


class Disk(Check):
    """Free disk every day: a note with the numbers, a warning under warnFreeGB, an error under the heavy floor."""

    def test_levels_follow_the_free_disk(self):
        cases = (({'floorGb': 1 << 20, 'warnFreeGB': 1 << 20}, ['disk.free', 'disk.under-floor']),
                 ({'floorGb': 0, 'warnFreeGB': 1 << 20}, ['disk.free', 'disk.low']),
                 ({'floorGb': 0, 'warnFreeGB': 0}, ['disk.free']))
        for opts, want in cases:
            with self.subTest(opts=opts):
                found = self.run_check('disk', dict(opts, path=self.tmp))
                self.assertEqual(self.ids(found), want)
                self.assertTrue(all(f['where'] == self.tmp for f in found), found)
                self.assertRegex(found[-1]['text'], r'^\d+ GB free of \d+ GB \(\d+% used\)$')
        for bad in ({'floorGb': -1, 'path': self.tmp}, {'warnFreeGB': '60', 'floorGb': 0, 'path': self.tmp},
                    {'path': 'relative', 'floorGb': 0}, {'floor': 25, 'path': self.tmp},
                    {'path': os.path.join(self.tmp, 'gone'), 'floorGb': 0}):
            with self.subTest(bad=bad):
                self.run_check('disk', bad, code=1)

    def heavy(self, section):
        """The heavy kit of this repository reads a machine file of the test's own (HEAVY_FACTS_ROOT), as the gate."""
        # The gate refuses a group-writable config path; a umask of 0002 would make one
        self.addCleanup(os.umask, os.umask(0o022))
        etc = os.path.join(self.tmp, 'etc', 'fork-kit')
        os.makedirs(etc, exist_ok=True)
        with open(os.path.join(etc, 'machine.json'), 'w') as f:
            json.dump({'version': 1, 'heavy': section}, f)
        self.env = {'HEAVY_TESTING': '1', 'HEAVY_FACTS_ROOT': self.tmp, 'HOME': self.tmp}
        return {'heavyKit': os.path.join(os.path.dirname(gf.KIT), 'heavy'), 'warnFreeGB': 0}

    def test_heavy_disk_is_read_by_the_gate_s_own_code(self):
        opts = self.heavy({'disk': {'floorGb': 1 << 20, 'path': self.root}})
        found = self.run_check('disk', opts)
        self.assertEqual(self.ids(found), ['disk.free', 'disk.under-floor'])
        self.assertTrue(all(f['where'] == self.root for f in found), found)

    def test_a_heavy_section_the_gate_refuses_fails_the_check(self):
        for section, why in (({'dsik': {}}, "unknown key 'dsik'"), ({'disk': None}, 'heavy.disk: must be dict')):
            with self.subTest(section=section):
                self.run_check('disk', self.heavy(section), code=1)
                self.assertIn(why, self.last_stderr)

    def test_tilde_is_the_home_folder_of_the_user_the_check_runs_as(self):
        found = self.run_check('disk', dict(self.heavy({}), floorGb=0))
        self.assertEqual({f['where'] for f in found}, {self.tmp})

    def test_no_heavy_kit_is_no_floor(self):
        found = self.run_check('disk', {'heavyKit': os.path.join(self.tmp, 'none'), 'warnFreeGB': 0,
                                        'path': self.tmp})
        self.assertEqual(self.ids(found), ['disk.free'])


class Checkouts(Check):
    """Local checkouts of project repositories: behind the remote default branch, dirty, or on a gone upstream; the
    fix only fast-forwards a clean checkout on its default branch."""

    env = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}

    def setUp(self):
        super().setUp()
        self.origin = os.path.join(self.tmp, 'origin.git')
        seed = os.path.join(self.tmp, 'seed')
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.origin], check=True, env=GIT_ENV)
        subprocess.run(['git', 'init', '-q', '-b', 'main', seed], check=True, env=GIT_ENV)
        self.commit(seed, 'one')
        self.git(seed, 'remote', 'add', 'origin', self.origin)
        self.git(seed, 'push', '-q', 'origin', 'main')
        self.seed = seed
        self.co = os.path.join(self.tmp, 'co')
        subprocess.run(['git', 'clone', '-q', self.origin, self.co], check=True, capture_output=True, env=GIT_ENV)

    def commit(self, repo, name, date=None):
        with open(os.path.join(repo, name), 'w') as f:
            f.write(name)
        self.git(repo, 'add', name)
        env = dict(GIT_ENV, **({'GIT_COMMITTER_DATE': date, 'GIT_AUTHOR_DATE': date} if date else {}))
        subprocess.run(['git', '-C', repo, 'commit', '-q', '-m', name], check=True, env=env)

    def upstream(self, n, date=None):
        """n new commits on the remote's main."""
        for i in range(n):
            self.commit(self.seed, f'up{i}-{date or "now"}', date)
        self.git(self.seed, 'push', '-q', 'origin', 'main')

    def check(self, fix=False, entry=None, code=0, **opts):
        return self.run_check('checkouts', dict({'checkouts': [entry or dict(path=self.co, fix=fix)]}, **opts),
                              fix=fix, code=code)

    def head(self):
        return self.git(self.co, 'rev-parse', 'HEAD')

    def script(self, name, body):
        path = os.path.join(self.tmp, name)
        with open(path, 'w') as f:
            f.write('#!/bin/sh\n' + body)
        os.chmod(path, 0o755)
        return path

    def test_an_up_to_date_clean_checkout_has_no_findings_and_takes_no_index_lock(self):
        index = os.path.join(self.co, '.git', 'index')
        os.utime(os.path.join(self.co, 'one'), (1_000_000_000, 1_000_000_000))  # git status would refresh the index
        with open(index, 'rb') as f:
            before = (f.read(), os.stat(index).st_mtime_ns)
        self.assertEqual(self.check(), [])
        with open(index, 'rb') as f:
            self.assertEqual((f.read(), os.stat(index).st_mtime_ns), before)

    def test_behind_by_more_commits_than_allowed(self):
        self.upstream(3)
        self.assertEqual(self.check(maxBehindCommits=5), [])
        found = self.check(maxBehindCommits=2)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertEqual(found[0]['where'], self.co)
        self.assertIn('3 commits behind origin/main', found[0]['text'])
        self.assertIn('merge --ff-only', found[0]['fix'])

    def test_behind_by_more_days_than_allowed(self):
        self.upstream(1, date='2026-11-01T12:00:00+00:00')
        found = self.check(maxBehindDays=7)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('22 days ago', found[0]['text'])
        self.assertEqual(self.check(maxBehindDays=30), [])

    def test_dirty_is_reported_and_never_fast_forwarded(self):
        self.upstream(1)
        before = self.head()
        self.write_co('new.txt', 'x')
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind', 'checkouts.dirty'])
        self.assertIn('it is dirty', [f for f in found if f['id'] == 'checkouts.behind'][0]['fix'])
        self.assertEqual(self.head(), before)

    def write_co(self, rel, text):
        with open(os.path.join(self.co, rel), 'w') as f:
            f.write(text)

    def test_a_branch_whose_upstream_is_gone(self):
        self.git(self.co, 'switch', '-q', '-c', 'feature')
        self.git(self.co, 'push', '-q', '-u', 'origin', 'feature')
        self.git(self.seed, 'push', '-q', 'origin', '--delete', 'feature')
        self.assertEqual(self.ids(self.check()), ['checkouts.upstream-gone'])

    def test_fix_fast_forwards_a_clean_default_checkout_keeps_its_stash_runs_no_hook_and_a_second_run_finds_nothing(
            self):
        self.write_co('one', 'changed')
        self.git(self.co, 'stash', '-q')
        ran = os.path.join(self.tmp, 'hook-ran')
        for hook in ('post-merge', 'reference-transaction'):
            os.replace(self.script(hook, f'echo {hook} >> {ran}\n'), os.path.join(self.co, '.git', 'hooks', hook))
        self.upstream(2)
        found = self.check(fix=True)
        self.assertEqual(self.ids(found), ['checkouts.fast-forwarded'])
        self.assertEqual(self.head(), self.git(self.origin, 'rev-parse', 'main'))
        self.assertEqual(len(self.git(self.co, 'stash', 'list').splitlines()), 1)
        self.assertFalse(os.path.exists(ran))
        self.assertEqual(self.check(fix=True), [])

    def test_fix_never_overwrites_an_ignored_local_file_the_remote_starts_tracking(self):
        with open(os.path.join(self.co, '.git', 'info', 'exclude'), 'a') as f:
            f.write('.env\n')
        self.write_co('.env', 'SECRET=mine')
        with open(os.path.join(self.seed, '.env'), 'w') as f:
            f.write('SECRET=placeholder')
        self.git(self.seed, 'add', '.env')
        self.git(self.seed, 'commit', '-qm', 'env')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True)
        self.assertEqual(self.ids(found), ['checkouts.fix-failed'])
        with open(os.path.join(self.co, '.env')) as f:
            self.assertEqual(f.read(), 'SECRET=mine')
        self.assertEqual(self.head(), before)

    def test_fix_needs_the_check_fix_and_the_entry_fix(self):
        self.upstream(1)
        before = self.head()
        self.run_check('checkouts', {'checkouts': [{'path': self.co, 'fix': True}]}, fix=False)
        self.run_check('checkouts', {'checkouts': [{'path': self.co}]}, fix=True)
        self.assertEqual(self.head(), before)

    def test_fix_leaves_another_branch_alone(self):
        self.git(self.co, 'switch', '-q', '-c', 'feature')
        self.upstream(1)
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('not on its default branch', found[0]['fix'])
        self.assertEqual(self.head(), before)

    def test_a_rebased_remote_is_reported_never_forced(self):
        self.upstream(1)
        self.check(fix=True)                                   # up to date with the first history
        self.git(self.seed, 'reset', '-q', '--hard', 'HEAD~1')
        self.commit(self.seed, 'rewritten')
        self.git(self.seed, 'push', '-q', '--force', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True)
        self.assertEqual(self.ids(found), ['checkouts.diverged'])
        self.assertEqual(self.head(), before)

    def test_network_down_judges_on_the_last_fetch(self):
        self.upstream(3)
        self.git(self.co, 'fetch', '-q')
        shutil.rmtree(self.origin)
        found = self.check(maxBehindCommits=2)
        self.assertEqual(self.ids(found), ['checkouts.behind', 'checkouts.fetch-failed'])
        self.assertRegex([f for f in found if f['id'] == 'checkouts.fetch-failed'][0]['text'],
                         r'the last fetch was (today|\d+ days? ago)')
        # a checkout's own ssh command (a deploy key) is the one used, and the text says what failed
        used = os.path.join(self.tmp, 'ssh-used')
        self.git(self.co, 'remote', 'set-url', 'origin', 'ssh://example.invalid/r.git')
        self.git(self.co, 'config', 'core.sshCommand', self.script('own-ssh', f'echo "$@" > {used}\nexit 255\n'))
        found = self.check(maxBehindCommits=2)
        self.assertTrue(os.path.exists(used))
        self.assertIn('Could not read from remote repository',
                      [f for f in found if f['id'] == 'checkouts.fetch-failed'][0]['text'])

    def test_a_hung_fetch_ends_at_the_run_time_limit_and_nothing_it_started_outlives_the_check(self):
        pids = os.path.join(self.tmp, 'pids')
        self.git(self.co, 'remote', 'set-url', 'origin', 'ssh://example.invalid/r.git')
        self.git(self.co, 'config', 'core.sshCommand', self.script('hang', f'echo $$ >> {pids}\nexec sleep 60\n'))
        check = {'id': 'checkouts', 'name': '', 'path': os.path.join(gf.CHECKS, 'checkouts'), 'fix': False,
                 'timeoutSeconds': 30, 'options': {'checkouts': [self.co, self.co], 'timeoutSeconds': 2,
                                                   'fetchTimeoutSeconds': 20}}
        start = time.monotonic()
        with mock.patch.dict(os.environ, self.env):
            found, ok = gf.runner.run({'name': 'example', 'repo': gf.REPO, 'root': ''}, check, '2026-11-23', 'gh')
        self.assertTrue(ok, found)
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(self.ids(found), ['checkouts.out-of-time', 'checkouts.out-of-time'])
        with open(pids) as f:
            pid = int(f.read().split()[0])
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail(f'the hung ssh {pid} outlived the check')

    def test_mid_rebase_is_in_progress_and_nothing_else(self):
        self.git(self.co, 'switch', '-q', '-c', 'feature')
        self.write_co('one', 'mine')
        self.git(self.co, 'commit', '-qam', 'mine')
        with open(os.path.join(self.seed, 'one'), 'w') as f:
            f.write('theirs')
        self.git(self.seed, 'commit', '-qam', 'theirs')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(self.co, 'fetch', '-q')
        subprocess.run(['git', '-C', self.co, 'rebase', 'origin/main'], capture_output=True, env=GIT_ENV)
        self.assertTrue(os.path.isdir(os.path.join(self.co, '.git', 'rebase-merge')))
        before = self.head()
        self.assertEqual(self.ids(self.check(fix=True)), ['checkouts.in-progress'])
        self.assertEqual(self.head(), before)

    def test_a_missing_path_and_a_folder_that_is_no_checkout_and_the_rest_still_run(self):
        self.upstream(1)
        plain = os.path.join(self.tmp, 'plain')
        os.makedirs(plain)
        found = self.run_check('checkouts', {'maxBehindCommits': 0, 'checkouts': [
            os.path.join(self.tmp, 'gone'), plain, self.co]})
        self.assertEqual(self.ids(found), ['checkouts.behind', 'checkouts.missing', 'checkouts.not-a-repo'])

    def test_a_dry_run_neither_fetches_nor_fixes(self):
        self.upstream(1)
        before = self.head()
        found = self.run_check('checkouts', {'maxBehindCommits': 0, 'checkouts': [{'path': self.co, 'fix': True}]},
                               fix=True, dryRun=True)
        self.assertEqual(found, [])                             # nothing fetched: origin/main is still the old one
        self.assertEqual(self.head(), before)

    def test_no_known_default_branch(self):
        # git 2.48+ fetches bring a missing <remote>/HEAD back (followRemoteHEAD defaults to "create"), and the
        # check fetches first: "never" keeps it gone there; older git ignores the key and never brings it back.
        self.git(self.co, 'config', 'remote.origin.followRemoteHEAD', 'never')
        self.git(self.co, 'remote', 'set-head', 'origin', '-d')
        self.assertEqual(self.ids(self.check()), ['checkouts.no-default'])
        self.assertEqual(self.check(entry={'path': self.co, 'branch': 'main'}), [])

    def test_bad_options_fail_the_check(self):
        for bad in ({}, {'checkouts': []}, {'checkouts': ['relative']}, {'checkouts': [{'path': self.co, 'x': 1}]},
                    {'checkouts': [{'path': self.co, 'fix': 'yes'}]},
                    {'checkouts': [{'path': self.co, 'remote': '-x'}]},
                    {'checkouts': [self.co], 'maxBehindDays': -1}, {'checkouts': [self.co], 'fetch': 'no'},
                    {'checkouts': [self.co], 'fetchTimeoutSeconds': 0}, {'checkouts': [self.co], 'timeoutSeconds': 0},
                    {'checkouts': [self.co], 'other': 1}):
            with self.subTest(bad=bad):
                self.run_check('checkouts', bad, code=1)

    def hang(self, mark):
        """A sh body that hangs until stopped and writes "term" to mark when the stop is a TERM."""
        return (f"trap 'echo term >> {mark}; kill $! 2>/dev/null; exit 143' TERM\n"
                'sleep 60 </dev/null >/dev/null 2>&1 &\nwait $!\nexit 0')

    def test_a_callers_git_variables_never_point_git_at_another_repository(self):
        """A run started from a git hook or `git rebase --exec` has GIT_DIR and friends set."""
        other = os.path.join(self.tmp, 'other')
        subprocess.run(['git', 'init', '-q', other], check=True, env=GIT_ENV)
        self.env = dict(self.env, GIT_DIR=os.path.join(other, '.git'), GIT_WORK_TREE=other,
                        GIT_INDEX_FILE=os.path.join(other, '.git', 'index'), GIT_CONFIG_COUNT='1',
                        GIT_CONFIG_KEY_0='remote.origin.url', GIT_CONFIG_VALUE_0=os.path.join(self.tmp, 'none'))
        self.upstream(1)
        found = self.check(maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('1 commit behind origin/main', found[0]['text'])

    def test_no_fsmonitor_or_filter_driver_of_the_checkout_runs_and_a_filtered_update_is_left_by_hand(self):
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'core.fsmonitor', self.script('fsmonitor', f'echo fsmonitor >> {ran}\n'))
        self.git(self.co, 'config', 'filter.demo.smudge', self.script('smudge', f'echo smudge >> {ran}\ncat\n'))
        self.git(self.co, 'config', 'filter.demo.clean', 'cat')
        with open(os.path.join(self.seed, '.gitattributes'), 'w') as f:
            f.write('*.dat filter=demo\n')
        self.git(self.seed, 'add', '.gitattributes')
        self.commit(self.seed, 'x.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('filter demo', found[0]['fix'])
        self.assertFalse(os.path.exists(ran))
        self.assertEqual(self.head(), before)

    def test_a_timeout_stops_git_with_term_first_and_a_lock_left_behind_is_its_own_finding(self):
        mark = os.path.join(self.tmp, 'mark')
        self.fake_git('fetch', self.hang(mark))
        self.assertEqual(self.ids(self.check(fetchTimeoutSeconds=1)), ['checkouts.fetch-failed'])
        self.assertTrue(os.path.exists(mark), 'git was killed without a TERM first')
        self.env = Checkouts.env
        lock = os.path.join(self.co, '.git', 'refs', 'remotes', 'origin', 'main.lock')
        with open(lock, 'w'):
            pass
        os.utime(lock, (time.time() - 86400, time.time() - 86400))
        self.upstream(1)
        found = [f for f in self.check() if f['id'] == 'checkouts.stale-lock']
        self.assertEqual(len(found), 1, found)
        self.assertIn('refs/remotes/origin/main.lock', found[0]['text'])
        self.assertIn('rm ', found[0]['fix'])

    def test_an_entry_timeout_under_the_options_one_caps_the_run_so_the_findings_still_show(self):
        self.git(self.co, 'remote', 'set-url', 'origin', 'ssh://example.invalid/r.git')
        self.git(self.co, 'config', 'core.sshCommand', self.script('hang', 'exec sleep 60\n'))
        check = {'id': 'checkouts', 'name': '', 'path': os.path.join(gf.CHECKS, 'checkouts'), 'fix': False,
                 'timeoutSeconds': 8, 'options': {'checkouts': [self.co]}}
        with mock.patch.dict(os.environ, self.env):
            found, ok = gf.runner.run({'name': 'example', 'repo': gf.REPO, 'root': ''}, check, '2026-11-23', 'gh')
        self.assertTrue(ok, found)
        self.assertEqual(self.ids(found), ['checkouts.out-of-time'])

    def test_a_fast_forward_cut_by_the_run_time_says_it_was_stopped_half_way(self):
        """In a linked worktree, whose index.lock is in its own git folder (.git/worktrees/<name>), not .git."""
        self.git(self.co, 'switch', '-q', '-c', 'side')
        wt = os.path.join(self.tmp, 'wt')
        self.git(self.co, 'worktree', 'add', '-q', wt, 'main')
        self.upstream(1)
        before = self.git(wt, 'rev-parse', 'HEAD')
        self.fake_git('merge', self.hang(os.path.join(self.tmp, 'mark')))
        # the merge starts only with half the run's time left: 8 s for the fetch and the reads before it, on a slow CI
        found = self.check(fix=True, entry=dict(path=wt, fix=True), timeoutSeconds=16)
        self.assertEqual(self.ids(found), ['checkouts.fix-stopped'])
        self.assertIn('on main: the fast-forward to origin/main was stopped half-way', found[0]['text'])
        self.assertIn(wt, found[0]['fix'])
        self.assertIn(os.path.join('.git', 'worktrees', 'wt', 'index.lock'), found[0]['fix'])
        self.assertEqual(self.git(wt, 'rev-parse', 'HEAD'), before)

    def test_a_callers_protocol_limit_still_holds_for_the_fetch(self):
        """A caller that allows git only some protocols (GIT_ALLOW_PROTOCOL, GIT_PROTOCOL_FROM_USER) is not lifted."""
        self.git(self.co, 'config', 'protocol.file.allow', 'user')
        self.assertEqual(self.check(), [])                       # the fetch (of a folder: the file protocol) works
        for limit in ({'GIT_ALLOW_PROTOCOL': 'https'}, {'GIT_PROTOCOL_FROM_USER': '0'}):
            with self.subTest(limit=limit):
                self.env = dict(Checkouts.env, **limit)
                self.assertEqual(self.ids(self.check()), ['checkouts.fetch-failed'])

    def test_no_credential_helper_nor_submodule_recursion_and_the_callers_tls_and_lazy_fetch_kept(self):
        """The fast-forward (every git command but the fetch) gets credential.helper= and submodule.recurse=false;
        the caller's TLS client certificate and key and its no-lazy-fetch reach git."""
        said = os.path.join(self.tmp, 'said')
        self.fake_git('merge', f'echo "$*" >> {said}\nenv | grep "^GIT_" >> {said}')
        self.env = dict(self.env, GIT_SSL_CERT=os.path.join(self.tmp, 'cert.pem'),
                        GIT_SSL_KEY=os.path.join(self.tmp, 'key.pem'), GIT_NO_LAZY_FETCH='1')
        self.upstream(1)
        self.assertEqual(self.ids(self.check(fix=True)), ['checkouts.fast-forwarded'])
        with open(said) as f:
            said = f.read()
        for want in ('-c credential.helper= ', '-c submodule.recurse=false ', 'GIT_SSL_CERT=', 'GIT_SSL_KEY=',
                     'GIT_NO_LAZY_FETCH=1'):
            with self.subTest(want=want):
                self.assertIn(want, said)

    def test_a_git_without_check_attr_source_judges_by_the_checkouts_own_attributes(self):
        """Git before 2.40 has no `check-attr --source`: a filter no incoming file uses (a global `git lfs install`)
        holds no fast-forward back, unless the update changes a .gitattributes."""
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.lfs.process', self.script('lfs', f'echo lfs >> {ran}\n'))
        self.git(self.co, 'config', 'filter.lfs.smudge', self.script('lfs-smudge', f'echo lfs >> {ran}\ncat\n'))
        self.no_attr_source()
        self.upstream(1)
        self.assertEqual(self.ids(self.check(fix=True)), ['checkouts.fast-forwarded'])
        with open(os.path.join(self.seed, '.gitattributes'), 'w') as f:
            f.write('*.dat filter=lfs\n')
        self.git(self.seed, 'add', '.gitattributes')
        self.commit(self.seed, 'x.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('filter lfs', found[0]['fix'])
        self.assertEqual(self.head(), before)
        self.assertFalse(os.path.exists(ran))

    def no_attr_source(self):
        """Git before 2.40: `check-attr --source` is an unknown option."""
        self.fake_git('--source', '    echo "error: unknown option source" >&2\n    exit 129')

    def attributes(self, repo, **files):
        """Writes each .gitattributes (keyword: its folder, `top` for the top one) and adds it."""
        for where, text in files.items():
            folder = repo if where == 'top' else os.path.join(repo, where)
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, '.gitattributes'), 'w') as f:
                f.write(text)
            self.git(repo, 'add', os.path.join(folder, '.gitattributes'))

    def test_a_git_without_check_attr_source_counts_every_filter_when_a_gitattributes_is_deleted(self):
        """A nested .gitattributes that unset the filter (`sub/.gitattributes`: `*.dat -filter`, under the top one's
        `*.dat filter=lfs`) is deleted: its files get the filter after the fast-forward, which the checkout's own
        attributes do not say."""
        ran = os.path.join(self.tmp, 'ran')
        self.attributes(self.seed, top='*.dat filter=lfs\n', sub='*.dat -filter\n')
        self.commit(self.seed, 'sub/a.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(self.co, 'pull', '-q', '--ff-only')                 # before the checkout has the filter
        self.git(self.co, 'config', 'filter.lfs.smudge', self.script('lfs-smudge', f'echo lfs >> {ran}\ncat\n'))
        self.no_attr_source()
        self.git(self.seed, 'rm', '-q', 'sub/.gitattributes')
        self.commit(self.seed, 'sub/b.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('filter lfs', found[0]['fix'])
        self.assertEqual(self.head(), before)
        self.assertFalse(os.path.exists(ran))

    def test_a_git_without_check_attr_source_reads_the_committed_attributes_not_a_hidden_local_edit(self):
        """A .gitattributes marked skip-worktree or assume-unchanged and edited by hand: status does not show it,
        and git checks files out by the committed one."""
        ran = os.path.join(self.tmp, 'ran')
        self.attributes(self.seed, top='*.dat filter=lfs\n')
        self.commit(self.seed, 'a.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(self.co, 'pull', '-q', '--ff-only')                 # before the checkout has the filter
        self.git(self.co, 'config', 'filter.lfs.smudge', self.script('lfs-smudge', f'echo lfs >> {ran}\ncat\n'))
        self.no_attr_source()
        self.commit(self.seed, 'b.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        for flag in ('skip-worktree', 'assume-unchanged'):
            with self.subTest(flag=flag):
                self.git(self.co, 'update-index', f'--{flag}', '.gitattributes')
                with open(os.path.join(self.co, '.gitattributes'), 'w') as f:
                    f.write('*.dat -filter\n')
                self.assertEqual(self.git(self.co, 'status', '--porcelain'), '')
                found = self.check(fix=True, maxBehindCommits=0)
                self.assertEqual(self.ids(found), ['checkouts.behind'])
                self.assertIn('filter lfs', found[0]['fix'])
                self.assertEqual(self.head(), before)
                self.assertFalse(os.path.exists(ran))
                self.git(self.co, 'update-index', f'--no-{flag}', '.gitattributes')
                self.git(self.co, 'checkout', '--', '.gitattributes')

    def test_check_attr_failing_for_another_reason_is_no_fast_forward(self):
        """Only an unknown --source is an older git; any other failure to read the incoming attributes stops."""
        self.git(self.co, 'config', 'filter.lfs.smudge', 'cat')       # a global `git lfs install`: no file uses it
        self.fake_git('--source', '    echo "fatal: bad object" >&2\n    exit 128')
        self.upstream(1)
        before = self.head()
        found = self.check(fix=True)
        self.assertEqual(self.ids(found), ['checkouts.unreadable'])
        self.assertIn('bad object', found[0]['text'])
        self.assertEqual(self.head(), before)

    def ignore_locally(self, *patterns):
        with open(os.path.join(self.co, '.git', 'info', 'exclude'), 'a') as f:
            f.write(''.join(p + '\n' for p in patterns))

    def test_an_ignored_gitattributes_the_checkout_would_read_counts_every_filter(self):
        """A .gitattributes in .git/info/exclude: status does not show it, check-attr --source and --cached do not
        read it, but the checkout does where the new index has none, and its filter would run."""
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.evil.smudge', self.script('evil', f'echo evil >> {ran}\ncat\n'))
        self.ignore_locally('.gitattributes')
        with open(os.path.join(self.co, '.gitattributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        self.commit(self.seed, 'x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.assertEqual(self.git(self.co, 'status', '--porcelain'), '')
        before = self.head()
        for older in (False, True):
            with self.subTest(older_git=older):
                if older:
                    self.no_attr_source()
                found = self.check(fix=True, maxBehindCommits=0)
                self.assertEqual(self.ids(found), ['checkouts.behind'])
                self.assertIn('filter evil', found[0]['fix'])
                self.assertEqual(self.head(), before)
                self.assertFalse(os.path.exists(ran))

    def test_an_ignored_gitattributes_in_a_folder_above_a_written_file_counts_every_filter(self):
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.evil.smudge', self.script('evil', f'echo evil >> {ran}\ncat\n'))
        self.ignore_locally('build/')
        os.makedirs(os.path.join(self.co, 'build', 'out'))
        with open(os.path.join(self.co, 'build', '.gitattributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        os.makedirs(os.path.join(self.seed, 'build', 'out'))
        self.commit(self.seed, 'build/out/x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('filter evil', found[0]['fix'])
        self.assertEqual(self.head(), before)
        self.assertFalse(os.path.exists(ran))

    def held_back(self, ran):
        """The check with fix on finds the checkout behind for the filter evil, and nothing moved or ran."""
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('filter evil', found[0]['fix'])
        self.assertEqual(self.head(), before)
        self.assertFalse(os.path.exists(ran))

    def evil_filter(self):
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.evil.smudge', self.script('evil', f'echo evil >> {ran}\ncat\n'))
        return ran

    def commit_path(self, repo, path, text=''):
        """A commit adding path (str or bytes) exactly as named, not through the file system: a name that differs
        from another only in case, or one that is not UTF-8, which a case-insensitive or UTF-8-only disk changes."""
        blob = subprocess.run(['git', '-C', repo, 'hash-object', '-w', '--stdin'], input=text.encode(), check=True,
                              capture_output=True, env=GIT_ENV).stdout.decode().strip()
        subprocess.run([b'git', b'-C', os.fsencode(repo), b'update-index', b'--add', b'--cacheinfo',
                        b'100644,' + blob.encode() + b',' + os.fsencode(path)], check=True, env=GIT_ENV)
        subprocess.run(['git', '-C', repo, 'commit', '-q', '-m', 'path'], check=True, env=GIT_ENV)

    def test_an_ignored_gitattributes_counts_for_a_written_file_whose_folder_differs_only_in_case(self):
        """On a case-insensitive file system build/.gitattributes bears on Build/x.bin: folder names are matched
        without case, here too (matching too much only holds more back)."""
        ran = self.evil_filter()
        self.ignore_locally('build/')
        os.makedirs(os.path.join(self.co, 'build'))
        with open(os.path.join(self.co, 'build', '.gitattributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        self.commit_path(self.seed, 'Build/x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.held_back(ran)

    def test_an_ignored_gitattributes_whose_own_folder_differs_only_in_case_counts(self):
        """The other way round: an ignored Build/.gitattributes bears on build/x.bin."""
        ran = self.evil_filter()
        self.ignore_locally('Build/')
        os.makedirs(os.path.join(self.co, 'Build'))
        with open(os.path.join(self.co, 'Build', '.gitattributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        self.commit_path(self.seed, 'build/x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.held_back(ran)

    def test_an_ignored_top_gitattributes_in_other_capitals_counts_every_filter(self):
        """.GitAttributes in the top folder: a case-insensitive file system opens it for .gitattributes."""
        ran = self.evil_filter()
        self.ignore_locally('.GitAttributes')
        with open(os.path.join(self.co, '.GitAttributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        self.commit(self.seed, 'x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.held_back(ran)

    def test_a_tracked_gitattributes_in_other_capitals_counts_every_filter(self):
        """A committed .GitAttributes: check-attr --source reads .gitattributes only, the merge's checkout finds no
        .gitattributes in the new index and opens the working tree's, which a case-insensitive disk resolves to it."""
        self.commit_path(self.seed, '.GitAttributes', '*.bin filter=evil\n')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(self.co, 'pull', '-q', '--ff-only')
        ran = self.evil_filter()
        self.commit(self.seed, 'x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.held_back(ran)

    def test_a_tracked_gitattributes_whose_folder_differs_only_in_case_counts_every_filter(self):
        """A committed build/.gitattributes and an incoming Build/x.bin: check-attr reads Build/.gitattributes,
        which the new index lacks, so the checkout opens the working tree's, build/.gitattributes on such a disk."""
        self.commit_path(self.seed, 'build/.gitattributes', '*.bin filter=evil\n')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(self.co, 'pull', '-q', '--ff-only')
        ran = self.evil_filter()
        self.commit_path(self.seed, 'Build/x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.held_back(ran)

    def test_a_path_that_is_not_utf8_never_crashes_the_check(self):
        """git writes paths as bytes: an incoming b\\xff.bin is read and handed back to check-attr as it was, and
        a git error naming it is shown with the byte escaped."""
        self.git(self.co, 'config', 'filter.demo.smudge', 'cat')
        self.attributes(self.seed, top='*.dat filter=demo\n')
        self.commit_path(self.seed, b'b\xff.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.fake_git('merge', "    printf 'error: unable to create file b\\377.bin\\n' >&2\n    exit 1")
        found = self.check(fix=True)
        self.assertEqual(self.ids(found), ['checkouts.fix-failed'])
        self.assertIn('b\\xff.bin', found[0]['text'])

    def test_an_ignored_nested_repository_with_a_gitattributes_counts_every_filter(self):
        """ls-files does not go into an ignored nested repository: it lists vendor/ (its trailing slash makes vendor
        the folder), and vendor/.gitattributes bears on vendor/x.bin."""
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.evil.smudge', self.script('evil', f'echo evil >> {ran}\ncat\n'))
        self.ignore_locally('vendor/')
        vendor = os.path.join(self.co, 'vendor')
        os.makedirs(vendor)
        self.git(vendor, 'init', '-q')
        with open(os.path.join(vendor, '.gitattributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        os.makedirs(os.path.join(self.seed, 'vendor'))
        self.commit(self.seed, 'vendor/x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        before = self.head()
        found = self.check(fix=True, maxBehindCommits=0)
        self.assertEqual(self.ids(found), ['checkouts.behind'])
        self.assertIn('filter evil', found[0]['fix'])
        self.assertEqual(self.head(), before)
        self.assertFalse(os.path.exists(ran))

    def test_an_ignored_gitattributes_above_no_written_file_holds_nothing_back(self):
        """One in an ignored package folder (node_modules) bears on no file the fast-forward writes."""
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.evil.smudge', self.script('evil', f'echo evil >> {ran}\ncat\n'))
        self.ignore_locally('node_modules/')
        os.makedirs(os.path.join(self.co, 'node_modules', 'pkg'))
        with open(os.path.join(self.co, 'node_modules', 'pkg', '.gitattributes'), 'w') as f:
            f.write('*.bin filter=evil\n')
        self.commit(self.seed, 'x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.assertEqual(self.ids(self.check(fix=True, maxBehindCommits=0)), ['checkouts.fast-forwarded'])
        self.assertFalse(os.path.exists(ran))

    def test_the_fast_forward_goes_to_the_commit_the_filters_were_checked_for(self):
        """The remote-tracking ref moves while the filters are checked (another process fetches): the merge still
        goes to the commit that was checked, never to the ref's new commit, whose filter nobody checked."""
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.demo.smudge', self.script('smudge', f'echo smudge >> {ran}\ncat\n'))
        self.upstream(1)
        checked = self.git(self.seed, 'rev-parse', 'HEAD')
        self.git(self.seed, 'checkout', '-q', '-b', 'evil')
        self.attributes(self.seed, top='*.dat filter=demo\n')
        self.commit(self.seed, 'x.dat')
        self.git(self.seed, 'push', '-q', 'origin', 'evil')
        self.fake_git('check-attr', f'    {shutil.which("git")} -C {self.co} update-ref refs/remotes/origin/main '
                                    'refs/remotes/origin/evil')
        self.assertEqual(self.ids(self.check(fix=True)), ['checkouts.fast-forwarded'])
        self.assertEqual(self.head(), checked)
        self.assertFalse(os.path.exists(ran))

    def test_a_configured_attr_tree_is_not_read_by_the_merge(self):
        """attr.tree (git 2.46+) gives the merge's checkout other attributes than check-attr --source reads."""
        version = tuple(int(x) for x in self.git(self.co, 'version').split()[2].split('.')[:2])
        if version < (2, 46):
            self.skipTest('attr.tree is git 2.46+')
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'config', 'filter.evil.smudge', self.script('evil', f'echo evil >> {ran}\ncat\n'))
        blob = subprocess.run(['git', '-C', self.co, 'hash-object', '-w', '--stdin'], input='*.bin filter=evil\n',
                              check=True, capture_output=True, text=True, env=GIT_ENV).stdout.strip()
        tree = subprocess.run(['git', '-C', self.co, 'mktree'], input=f'100644 blob {blob}\t.gitattributes\n',
                              check=True, capture_output=True, text=True, env=GIT_ENV).stdout.strip()
        self.git(self.co, 'config', 'attr.tree', tree)
        self.commit(self.seed, 'x.bin')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.assertEqual(self.ids(self.check(fix=True)), ['checkouts.fast-forwarded'])
        self.assertFalse(os.path.exists(ran))

    def test_a_listed_folder_that_is_no_checkout_of_its_own_is_never_read_as_the_one_around_it(self):
        """A plain folder inside a checkout (ignored there, so the checkout stays clean), a folder the checkout
        tracks, or a link to one: git would read the checkout around it, and the fix would fast-forward that."""
        self.ignore_locally('plain/')
        os.makedirs(os.path.join(self.co, 'plain'))
        os.makedirs(os.path.join(self.seed, 'sub'))
        self.commit(self.seed, 'sub/keep')
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(self.co, 'pull', '-q', '--ff-only')
        self.upstream(1)
        link = os.path.join(self.tmp, 'link')
        os.symlink(os.path.join(self.co, 'plain'), link)
        before = self.head()
        for path in (os.path.join(self.co, 'plain'), os.path.join(self.co, 'sub'), link):
            with self.subTest(path=os.path.relpath(path, self.tmp)):
                found = self.check(fix=True, maxBehindCommits=0, entry={'path': path, 'fix': True})
                self.assertEqual(self.ids(found), ['checkouts.not-a-repo'])
                self.assertEqual(self.head(), before)

    def test_a_checkout_whose_git_folder_goes_mid_run_never_reaches_the_repository_around_it(self):
        """A checkout inside another (an ignored inner/, both from one remote) whose .git is removed while the run
        is on it (`git worktree remove`, a cleanup): no later git command reads the checkout around it."""
        inner = os.path.join(self.co, 'inner')
        self.ignore_locally('inner/')
        subprocess.run(['git', 'clone', '-q', self.origin, inner], check=True, capture_output=True, env=GIT_ENV)
        self.upstream(1)
        self.git(self.co, 'fetch', '-q')
        before = self.head()
        self.fake_git('status', f'    rm -rf {inner}/.git')
        found = self.check(fix=True, maxBehindCommits=0, entry={'path': inner, 'fix': True})
        self.assertEqual(self.ids(found), ['checkouts.unreadable'])
        self.assertEqual(self.head(), before)

    def test_a_callers_protocol_list_never_allows_ext(self):
        """GIT_ALLOW_PROTOCOL replaces git's own rules: kept as a limit, but its ext (a remote URL that runs a
        command, which git refuses by default) is dropped."""
        ran = os.path.join(self.tmp, 'ran')
        self.git(self.co, 'remote', 'set-url', 'origin', 'ext::' + self.script('ext', f'echo ext >> {ran}\nexit 1\n'))
        self.env = dict(Checkouts.env, GIT_ALLOW_PROTOCOL='file:ext')
        self.assertEqual(self.ids(self.check()), ['checkouts.fetch-failed'])
        self.assertFalse(os.path.exists(ran))


class Units(Check):
    """Units whose last run failed: the daily report is the alert for a timer's job that fails in silence."""

    def setUp(self):
        super().setUp()
        self.tool = self.script('systemctl', FAKE_SYSTEMCTL)
        self.units = os.path.join(self.tmp, 'units.json')
        self.env = {'FAKE_UNITS': self.units}

    def given(self, **scopes):
        with open(self.units, 'w') as f:
            json.dump(scopes, f)

    def check(self, code=0, **opts):
        return self.run_check('units', dict({'systemctl': self.tool}, **opts), code=code)

    def test_a_failed_unit_is_an_error_with_its_result_and_how_to_read_its_log(self):
        self.given(user={'example-cleaner.service': FAILED, 'fine.service': {'ActiveState': 'inactive'}})
        [f] = self.check()
        self.assertEqual((f['id'], f['severity'], f['where']), ('units.failed', 'error', ''))
        self.assertEqual(f['text'], 'example-cleaner.service (user) failed: exit-code, exit status 2, since '
                                    'Sun 2026-11-29 06:31:12 UTC')
        self.assertIn('journalctl --user -u example-cleaner.service', f['fix'])

    def test_nothing_failed_is_no_finding(self):
        self.given(user={'fine.service': {'ActiveState': 'inactive'}})
        self.assertEqual(self.check(), [])
        self.given()
        self.assertEqual(self.check(), [])

    def test_listed_units_are_the_ones_checked_and_an_unknown_one_is_named(self):
        self.given(user={'example-cleaner.service': FAILED, 'other.service': FAILED})
        found = self.check(units=['example-cleaner.service', 'typo.service'])
        self.assertEqual([(f['id'], f['text'].split()[0]) for f in sorted(found, key=lambda f: f['id'])],
                         [('units.failed', 'example-cleaner.service'), ('units.missing', 'typo.service')])

    def test_a_unit_with_a_failed_result_that_is_not_in_the_failed_state_counts(self):
        """A oneshot job that failed but was reset or restarted keeps its Result: still the last run's answer."""
        self.given(user={'job.service': dict(FAILED, ActiveState='inactive')})
        self.assertEqual(self.ids(self.check(units=['job.service'])), ['units.failed'])

    def test_scopes_and_ignore(self):
        self.given(user={'a.service': FAILED}, system={'b.service': FAILED, 'snap-x.service': FAILED})
        self.assertEqual([f['text'].split()[0] for f in self.check()], ['a.service'])
        found = self.check(scopes=['user', 'system'], ignore=['snap-*'])
        self.assertEqual(sorted(f['text'].split()[:2] for f in found), [['a.service', '(user)'],
                                                                         ['b.service', '(system)']])
        self.assertIn('journalctl --system -u b.service', [f for f in found if 'b.service' in f['text']][0]['fix'])

    def test_a_manager_that_cannot_answer_fails_the_check_never_all_fine(self):
        self.given(user={'a.service': FAILED})
        self.env = dict(self.env, FAKE_SYSTEMCTL_FAIL='1')
        self.check(code=1)
        self.assertIn('No medium found', self.last_stderr)

    def test_a_listed_name_without_its_suffix_or_an_alias_is_the_unit_it_names(self):
        """systemctl show answers with the canonical Id: "dbus" is dbus.service, an alias is its unit."""
        self.given(user={'example-cleaner.service': FAILED, 'other.service': dict(FAILED, Aliases=['alias.service']),
                         'fine.service': {}})
        found = self.check(units=['example-cleaner', 'alias.service', 'fine', 'typo'])
        self.assertEqual(sorted((f['id'], f['text'].split()[0]) for f in found),
                         [('units.failed', 'alias.service'), ('units.failed', 'example-cleaner'),
                          ('units.missing', 'typo')])
        self.assertIn('journalctl --user -u other.service', [f for f in found if 'alias' in f['text']][0]['fix'])

    def test_fix_hints_quote_unit_names(self):
        name = r'systemd-fsck@dev-disk-by\x2duuid-1.service'
        self.given(system={name: FAILED})
        [f] = self.check(scopes=['system'])
        self.assertIn(f"journalctl --system -u '{name}' -n 20", f['fix'])
        self.assertIn(f"reset-failed '{name}'", f['fix'])

    def test_transient_run_units_are_left_out_unless_asked_for(self):
        """A failed systemd-run unit stays failed until reset-failed: it would come back every day."""
        self.given(user={'run-u123.service': FAILED, 'a.service': FAILED, 'run-up.service': FAILED,
                         'run-u9backup.service': FAILED, 'run-r0a1b2c.service': FAILED})
        counted = ['a.service', 'run-r0a1b2c.service', 'run-u9backup.service', 'run-up.service']
        self.assertEqual(sorted(f['text'].split()[0] for f in self.check()), counted)
        self.assertEqual(sorted(f['text'].split()[0] for f in self.check(transient=True)),
                         sorted(counted + ['run-u123.service']))
        self.assertEqual(self.ids(self.check(units=['run-u123.service'])), ['units.failed'])

    def test_a_hung_service_manager_is_a_one_line_failure_not_a_traceback(self):
        self.given(user={'a.service': FAILED})
        self.env = dict(self.env, FAKE_SYSTEMCTL_HANG='1')
        self.check(code=1, timeoutSeconds=1)
        self.assertNotIn('Traceback', self.last_stderr)
        self.assertEqual(self.last_stderr.strip(),
                         'systemctl --user list-units did not answer within the 1 s of timeoutSeconds')

    def test_timeout_seconds_is_one_deadline_for_all_the_calls_of_a_run(self):
        """Four calls of 0.8 s each are each under 2 s, but not together: the check stops itself, with its own
        one-line message, before the runner's generic timeout would."""
        self.given(user={'a.service': FAILED}, system={'b.service': FAILED})
        self.env = dict(self.env, FAKE_SYSTEMCTL_SLEEP='0.8')
        self.check(code=1, scopes=['user', 'system'], timeoutSeconds=2)
        self.assertNotIn('Traceback', self.last_stderr)
        self.assertRegex(self.last_stderr.strip(),
                         r'^systemctl --system (list-units|show) did not answer within the 2 s of timeoutSeconds$')

    def test_bad_options_fail_the_check(self):
        self.given()
        for bad in ({'scopes': ['nobody']}, {'scopes': []}, {'units': 'a.service'}, {'units': ['-a']},
                    {'ignore': [3]}, {'systemctl': 'systemctl'}, {'transient': 'yes'}, {'timeoutSeconds': 0},
                    {'timeoutSeconds': True}, {'timeoutSeconds': 601}):
            with self.subTest(bad=bad):
                self.check(code=1, **bad)


class Contract(unittest.TestCase):

    def test_parse_finding(self):
        f = contract.parse_finding('{"id": "a", "severity": "info", "text": "t"}')
        self.assertEqual(f, {'id': 'a', 'severity': 'info', 'text': 't', 'where': '', 'fix': '', 'key': ''})
        for bad in ('', 'x', '[]', '{"id": "", "severity": "info", "text": "t"}',
                    '{"id": "a b", "severity": "info", "text": "t"}', '{"id": "/home/x", "severity": "info", "text": "t"}',
                    '{"id": "a", "severity": "info", "text": "t", "where": 5}'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    contract.parse_finding(bad)

    def test_a_check_without_a_context_exits_with_a_message(self):
        r = subprocess.run([sys.executable, '-I', '-B', os.path.join(gf.CHECKS, 'worktrees')], input='junk',
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('not a version 1 gardener context', r.stderr)



class ToolTurns(Check):

    def test_weeks_of_a_transcript_and_the_advice_when_single_read_runs_did_not_drop(self):
        hook = os.path.join(os.path.dirname(gf.KIT), 'agent-guards', 'bin', 'batch-nudge')
        self.write('kit/lib/agent_guards/__init__.py', '')
        os.makedirs(os.path.join(self.root, 'kit', 'bin'))
        shutil.copy(hook, os.path.join(self.root, 'kit', 'bin'))
        ids = iter(range(100))

        def turn(day, *tools):
            """One assistant message, a transcript line per tool call, as Claude Code writes it."""
            mid = f'msg_{next(ids)}'
            return [{'type': 'assistant', 'timestamp': f'{day}T10:00:00.000Z', 'message': {'id': mid, 'content': [
                {'type': 'tool_use', 'name': t, 'input': {}}]}} for t in tools]

        prompt = [{'type': 'user', 'message': {'content': 'go on'}}]
        # W45: a run of 2 in 4 tool turns. W46: a run of 3 in 4, with 5 calls. W47 (this week): one turn, no run.
        lines = [*turn('2026-11-03', 'Read'), *turn('2026-11-03', 'Grep'), *turn('2026-11-04', 'Edit'),
                 *turn('2026-11-04', 'Read'), *prompt,
                 *turn('2026-11-10', 'Read'), *turn('2026-11-10', 'Read'), *turn('2026-11-15', 'Glob'),
                 *turn('2026-11-15', 'Read', 'Read'), *prompt, *turn('2026-11-16', 'Read')]
        text = ''.join(json.dumps(ln) + '\n' for ln in lines)
        self.write('transcripts/project/a.jsonl', text)
        self.write('transcripts/project/resumed.jsonl', text)      # the same turns again: counted once
        options = {'transcripts': [os.path.join(self.root, 'transcripts')],
                   'agentGuardsKit': os.path.join(self.root, 'kit')}

        def run(after):
            self.write('kit/lib/agent_guards/config.py', f"""
def load(part):
    return {{'afterTurns': {after}, 'readOnlyTools': ['Read', 'Grep', 'Glob'], 'readOnlyCommands': []}}, None
""")
            return self.run_check('tool-turns', options, today='2026-11-18')

        found = run(3)
        self.assertEqual([f['text'] for f in found], [
            '2026-W45: 4 tool turns, 1.00 calls per tool turn, 1 runs of single-read turns (50.0 of 100 tool turns)',
            '2026-W46: 4 tool turns, 1.25 calls per tool turn, 1 runs of single-read turns (75.0 of 100 tool turns)',
            '2026-W47 so far: 1 tool turns, 1.00 calls per tool turn, 0 runs of single-read turns (0.0 of 100 tool '
            'turns)',
            'single-read runs did not drop week over week (50.0 to 75.0 of 100 tool turns)'])
        self.assertEqual(found[-1]['fix'], 'lower batchNudge.afterTurns to 2')
        self.assertEqual(self.ids(run(2)), ['tool-turns.week'] * 3)      # already 2: no advice


MUTATIONS = {
    # first: its test waits 16 s for the run's time to run out, beside the rules after it (RED_CHECK_JOBS)
    "checkouts: fix-stopped names the index.lock of the checkout's own git folder": (
        'checks/checkouts', 'f\'{q(os.path.join(gitdir, "index.lock"))})\')', "'.git/index.lock)')",
        'Checkouts.test_a_fast_forward_cut_by_the_run_time_says_it_was_stopped_half_way'),
    'units: a failed result counts outside the failed state too': (
        'checks/units', "    if p.get('ActiveState') == 'failed' or p.get('Result', 'success') != 'success':",
        "    if p.get('ActiveState') == 'failed':",
        'Units.test_a_unit_with_a_failed_result_that_is_not_in_the_failed_state_counts'),
    'units: an unknown listed unit is named': (
        'checks/units', "    if p.get('LoadState') == 'not-found':", "    if False:",
        'Units.test_listed_units_are_the_ones_checked_and_an_unknown_one_is_named'),
    'units: a name is looked up as systemctl answers it': (
        'checks/units', "        p = lookup(got, unit)\n", "        p = got.get(unit)\n",
        'Units.test_a_listed_name_without_its_suffix_or_an_alias_is_the_unit_it_names'),
    'units: names in hints are quoted': (
        'checks/units', 'q = shlex.quote\n', 'q = str\n', 'Units.test_fix_hints_quote_unit_names'),
    'units: transient run units are left out by default': (
        'checks/units', "    if units is None and not transient:", "    if False:",
        'Units.test_transient_run_units_are_left_out_unless_asked_for'),
    'units: only run-u<digits>.<suffix> is a transient run unit': (
        'checks/units', "TRANSIENT = re.compile(r'run-u[0-9]+\\.[a-z]+')", "TRANSIENT = re.compile(r'run-u[0-9].*')",
        'Units.test_transient_run_units_are_left_out_unless_asked_for'),
    'units: timeoutSeconds is one deadline for the whole run': (
        'checks/units', "deadline = time.monotonic() + timeout   #",
        "deadline = time.monotonic() + 4 * timeout   #",
        'Units.test_timeout_seconds_is_one_deadline_for_all_the_calls_of_a_run'),
    'units: a manager that cannot answer fails the check': (
        'checks/units', "    if r.returncode != 0:", "    if False:",
        'Units.test_a_manager_that_cannot_answer_fails_the_check_never_all_fine'),
    'reservations: an entry that ends within soonDays is ending': (
        'checks/reservations', "    if left <= datetime.timedelta(days=soon_days):", "    if False:",
        'Reservations.test_soon_days_decides_ending'),
    'reservations: an expired entry is a warning of its own': (
        'checks/reservations', "    if state == 'expired':", "    if state == 'never':",
        'Reservations.test_every_vector_case'),
    'reservations: a missing folder is reported': (
        'checks/reservations', "    if e.get('folderMissing'):", "    if False:", 'Reservations.test_every_vector_case'),
    'reservations: a listing that is not one is a failed check': (
        'checks/reservations', "listing.get('v') == 1 and", "True and", 'Reservations.test_a_tool_that_fails_or_prints_no_listing_fails_the_check'),
    'review-tiers: only lens comments from before the merge count': (
        'checks/review-tiers', "        keep = [c for c in comments if ((c.get('createdAt') or '') <= merged) == before]",
        "        keep = comments if before else []",
        'ReviewTiers.test_only_counted_authors_and_comments_before_the_merge_count'),
    'review-tiers: an override counts only before the merge': (
        'checks/review-tiers', "        posts = [p for _, _, p in review.lens_posts(before)]", "        posts = comments",
        'ReviewTiers.test_override_waiver_and_exemptions_settle_a_pull_request'),
    'review-tiers: a waiver counts only from a counted author': (
        'checks/review-tiers', "    return review.counts(post) and not review.is_bot(post)",
        "    return not review.is_bot(post)", 'ReviewTiers.test_override_waiver_and_exemptions_settle_a_pull_request'),
    'review-tiers: the root is fetched before the rules are read': (
        'checks/review-tiers', "        done, why, locks = refresh(root, fetch_timeout)",
        "        done, why, locks = False, '', []",
        'ReviewTiers.test_the_rules_are_fetched_before_they_are_read'),
    'review-tiers: a failed fetch judges nothing': (
        'checks/review-tiers', "        if done is None:   #", "        if False:   #",
        'ReviewTiers.test_a_failed_fetch_judges_nothing'),
    'review-tiers: too many files is the top tier': (
        'checks/review-tiers', "        tier = max(tier, tiers['top'])\n", "        pass\n",
        'ReviewTiers.test_too_many_files_is_judged_at_the_top_tier'),
    'review-tiers: a cut-off search does not move the search day': (
        'checks/review-tiers', "            if got['complete']:\n                searched = ctx['today']",
        "            if True:\n                searched = ctx['today']", 'ReviewTiers.test_a_cut_off_search_goes_on_where_it_stopped_until_every_pull_request_is_judged'),
    'review-tiers: a cut-off search goes on where it stopped': (
        'checks/review-tiers', '        if resume:    # first go on', '        if False:    # first go on', 'ReviewTiers.test_a_cut_off_search_goes_on_where_it_stopped_until_every_pull_request_is_judged'),
    'review-tiers: a cut-off search is a warning': (
        'checks/review-tiers', "emit('review-tiers.partial', 'warn'", "emit('review-tiers.partial', 'info'", 'ReviewTiers.test_a_cut_off_search_goes_on_where_it_stopped_until_every_pull_request_is_judged'),
    'review-tiers: a page of one second is stepped past': (
        'checks/review-tiers', "else second_before(resume['before']))", "else resume['before'])",
        'ReviewTiers.test_a_page_of_one_second_does_not_stop_the_search_for_ever'),
    'review-tiers: a broken resume point is dropped': (
        'checks/review-tiers', "    if resume is not None and not good_resume(resume, ctx['today']):",
        '    if False:', 'ReviewTiers.test_a_broken_resume_point_is_dropped'),
    'review-tiers: a page GitHub cannot answer is asked again smaller': (
        'checks/review-tiers', '        if err is not None and first == PAGE:', '        if False:',
        'ReviewTiers.test_a_page_github_cannot_answer_is_asked_again_smaller'),
    'review-tiers: a review after the merge settles it': (
        'checks/review-tiers', "        if f['lensesAfter'] and not verdict(", "        if False and not verdict(",
        'ReviewTiers.test_a_review_after_the_merge_settles_the_warning_as_the_hint_says'),
    'review-tiers: topics count reviews, not names': (
        'checks/review-tiers', "if reviews is None else []\n", "\n",
        'ReviewTiers.test_lens_names_are_topics_when_lens_names_is_topics'),
    'review-tiers: two reviewers of one lens are two reviews': (
        'checks/review-tiers', "            out.add(f'{lens.lens_key(header[0])}\\t{reviewer_key(first)}')",
        "            out.add(lens.lens_key(header[0]))",
        'ReviewTiers.test_lens_names_are_topics_when_lens_names_is_topics'),
    'review-tiers: no lens at all is told apart': (
        'checks/review-tiers', "emit('review-tiers.skipped' if none else 'review-tiers.short',",
        "emit('review-tiers.short',", 'ReviewTiers.test_no_lens_at_all_is_told_apart_from_a_kind_missing'),
    'review-tiers: there is no repo option': (
        'checks/review-tiers', "    if 'repo' in opt:   #", '    if False:   #',
        'ReviewTiers.test_no_rules_no_repo_and_bad_options'),
    'review-tiers: the gate code is part of the cache key': (
        'checks/review-tiers', '                                     gate_hash()]).encode()',
        '                                     ]).encode()', 'ReviewTiers.test_a_change_to_the_gate_code_starts_the_cache_afresh'),
    'review-tiers: too many files is critical by the review block too': (
        'checks/review-tiers', "    if not f['pathsComplete']:   # the paths past", '    if False:   # the paths past',
        'ReviewTiers.test_too_many_files_is_judged_critical_by_the_review_block_too'),
    'review-tiers: a wider window searches all of it': (
        'checks/review-tiers', "and good_day(cache.get('from'), start)", 'and True',
        'ReviewTiers.test_a_wider_window_searches_all_of_it'),
    'review-tiers: a dry run writes no cache': (
        'checks/review-tiers', 'if path and not dry and not newer:', 'if path and not newer:',
        'ReviewTiers.test_a_dry_run_and_no_cache_folder_write_nothing'),
    'review-tiers: a newer cache is not overwritten': (
        'checks/review-tiers', 'if path and not dry and not newer:', 'if path and not dry:',
        'ReviewTiers.test_a_newer_cache_is_not_used_and_not_overwritten'),
    'review-tiers: a cache entry of another shape is not used': (
        'checks/review-tiers', "and good_fact(f) for k, f in data['prs'].items()", "for k, f in data['prs'].items()",
        'ReviewTiers.test_old_broken_empty_or_other_caches_are_read_as_empty'),
    'review-tiers: the project file wins over an inline copy': (
        'checks/review-tiers', '    if tiers_file is not None:   # the project', '    if False:   # the project',
        'ReviewTiers.test_the_project_file_wins_over_an_inline_copy'),
    'review-tiers: inline tiers used are said': (
        'checks/review-tiers', "        emit('gardener.config-drift', 'warn', 'inline tiers used",
        "        (lambda *a: None)('gardener.config-drift', 'warn', 'inline tiers used",
        'ReviewTiers.test_the_project_file_wins_over_an_inline_copy'),
    'review-tiers: an unreadable project file judges nothing': (
        'checks/review-tiers', "                 'fix the file on the default branch, or point \"tiersFile\" in the machine "
        "file at where it now is')\n            return\n",
        "                 'fix the file on the default branch, or point \"tiersFile\" in the machine "
        "file at where it now is')\n",
        'ReviewTiers.test_a_project_file_that_cannot_be_read_is_one_finding_and_judges_nothing'),
    'review-tiers: a low budget does not search': (
        'checks/review-tiers', '    if left < min_left:\n        emit(', '    if False:\n        emit(',
        'ReviewTiers.test_a_low_budget_searches_nothing_and_judges_the_cache'),
    'review-tiers: stale nightly audit does not count pending pull requests': (
        'checks/review-tiers', '    if not stale:\n        cur_target =', '    if True:\n        cur_target =',
        'ReviewTiers.test_nightly_audit_missing_or_stale_state_never_silently_skips'),
    'review-tiers: unknown top-level queueConfig keys do not crash': (
        'checks/review-tiers', '        if not extra:\n            fail(', '        if True:\n            fail(',
        'ReviewTiers.test_unknown_top_level_queue_config_keys_do_not_crash'),
    'review-tiers: shadow mode does not emit skipped/short warnings': (
        'checks/review-tiers', '        if shadow:\n            shadow_count += 1',
        '        if False:\n            shadow_count += 1',
        'ReviewTiers.test_shadow_mode_reports_info_and_counts_nightly_audit'),
    'a finding id is a dotted name': (
        'contract', "    if not ID.fullmatch(obj['id']):", "    if False:", 'Contract.test_parse_finding'),
    'a branch with no work of its own is not merged': (
        'checks/worktrees', "return ('merged', f'merged into {base}', base) if has else ('empty', why, base)",
        "return ('merged', f'merged into {base}', base)", 'Worktrees.test_a_fresh_worktree_is_not_merged'),
    'a rebase is no commit of its own': (
        'common/branch_work.py', '    if any(WORK.match(s.strip()) for s in subjects):',
        "    if any(not s.startswith('branch: Created from') for s in subjects):",
        'Worktrees.test_a_worktree_only_rebased_onto_main_is_not_merged'),
    'worktrees: no removal hint while a merged worktree has files in it': (
        'checks/worktrees', "            if files != []:\n", '            if False:\n',
        'Worktrees.test_no_removal_hint_while_a_worktree_has_uncommitted_files'),
    'worktrees: an unused worktree with files in it is no finding': (
        'checks/worktrees', "if no_commits(why) and not dirty(t['worktree']):", 'if no_commits(why):',
        'Worktrees.test_no_removal_hint_while_a_worktree_has_uncommitted_files'),
    'worktrees: a reflog that cannot tell says so': (
        'checks/worktrees', '    if doubt:\n        return (', '    if False:\n        return (',
        'Worktrees.test_a_reflog_cut_short_says_it_cannot_tell'),
    'worktrees: a local branch with no upstream in the remote default branch is merged': (
        'checks/worktrees', '        if not up and remote_base and is_ancestor(repo, branch, remote_base):',
        '        if False:', 'Worktrees.test_a_local_branch_with_no_upstream_in_origin_main_is_merged'),
    'worktrees: upstream gone alone is not merged': (
        'checks/worktrees', '    if pr_num is not None:\n        return \'merged\', f\'merged in PR #{pr_num}\', None',
        '    if pr_num is not None or branch in gone:\n        return \'merged\', \'gone\', None',
        'Worktrees.test_upstream_gone_is_not_merged_unless_in_base_or_github_merged_pr'),
    'worktrees: a delete hint works from a checkout on another branch': (
        'checks/worktrees', "git -C {qp(r)} branch -D {q(branch)}'\n", "git -C {qp(r)} branch -d {q(branch)}'\n",
        'Worktrees.test_a_delete_command_works_whatever_the_main_checkout_has_checked_out'),
    'worktrees: a delete hint checks the merge it reports first': (
        'checks/worktrees', "{q(checked)} && ' if checked else ''", "{q(checked)} && ' if False else ''",
        'Worktrees.test_a_delete_command_works_whatever_the_main_checkout_has_checked_out'),
    'worktrees: a settled thread with nothing open is not live': (
        'checks/worktrees', 'if not settled or tid in busy}', 'if True}',
        'Worktrees.test_a_settled_thread_with_nothing_pending_is_not_live'),
    'worktrees: an open wait keeps a settled thread live': (
        'checks/worktrees', "    return {w.get('threadId') for w in waits if w.get('state') in OPEN_WAITS}",
        '    return set()', 'Worktrees.test_a_settled_thread_with_nothing_pending_is_not_live'),
    'worktrees: a live child keeps its parent live': (
        'checks/worktrees', '                live.add(parent)\n', '                pass\n',
        'Worktrees.test_a_settled_thread_with_nothing_pending_is_not_live'),
    'review-tiers: the files past the first page are paged': (
        'checks/review-tiers', '        if paths is not None:  # read once', '        if False:  # read once',
        'ReviewTiers.test_the_files_of_a_pull_request_over_100_are_paged_and_judged_by_their_tier'),
    'review-tiers: paths paged before stay': (
        'checks/review-tiers', "            new.update(paths=old['paths'], pathsComplete=True)", '            pass',
        'ReviewTiers.test_the_files_of_a_pull_request_over_100_are_paged_and_judged_by_their_tier'),
    'worktrees: no removal hint while a live T3 thread or process uses a worktree': (
        'checks/worktrees', '            in_use = live.worktree_in_use(t[\'worktree\'], repo, branch)\n            if in_use:',
        '            in_use = None\n            if in_use:',
        'Worktrees.test_no_removal_hint_while_a_live_t3_thread_or_process_uses_it'),
    'worktrees: no removal hint while a live T3 thread uses a branch': (
        'checks/worktrees', '            in_use = live.branch_in_use(repo, branch)\n            if in_use:',
        '            in_use = None\n            if in_use:',
        'Worktrees.test_no_removal_hint_while_a_live_t3_thread_or_process_uses_it'),
    'worktrees: each ref and tip is its own repair record': (
        'checks/worktrees', "    return f'{place}@{branch}@{tip[:12]}'", "    return ''",
        'Worktrees.test_each_ref_is_its_own_record_so_a_new_merged_branch_is_news_not_a_regression'),
    'worktrees: a GitHub failure makes the run partial': (
        'checks/worktrees', '    if prs.error:\n', '    if False:\n',
        'Worktrees.test_upstream_gone_is_not_merged_unless_in_base_or_github_merged_pr'),
    'worktrees: a merged worktree in use has an id of its own': (
        'checks/worktrees', "emit('worktrees.merged-in-use', 'info', f'worktree of branch {branch}: {why}, but {in_",
        "emit('worktrees.merged', 'info', f'worktree of branch {branch}: {why}, but {in_",
        'Worktrees.test_no_removal_hint_while_a_live_t3_thread_or_process_uses_it'),
    'worktrees: names in hints are quoted': (
        'checks/worktrees', 'q = shlex.quote\n', 'q = str\n', 'Worktrees.test_fix_hints_quote_names'),
    'an upstream that is the base branch is no work of its own': (
        'common/branch_work.py', "    if upstream and up not in (base_branch, 'HEAD'):", '    if upstream:',
        'Worktrees.test_a_worktree_made_from_origin_main_is_not_merged_until_pushed'),
    'worktrees: a ~/ path stays expandable in hints': (
        'checks/worktrees', "    return '~/' + q(p[2:]) if p.startswith('~/') and len(p) > 2 else q(p)",
        '    return q(p)', 'Worktrees.test_a_repos_option_under_home_stays_expandable_in_hints'),
    'workflows-off: names in hints are quoted': (
        'checks/workflows-off', "f'gh workflow enable {shlex.quote(name)} -R {shlex.quote(repo)}",
        "f'gh workflow enable {name} -R {repo}", 'WorkflowsOff.test_the_fix_hint_quotes_the_workflow_name'),
    'workflows-off: the keep-on off list is a note, not a warning': (
        'checks/workflows-off', "        if t.get('result') == 'off':", "        if False:",
        'WorkflowsOffKeepOn.test_an_off_workflow_keep_on_means_off_is_a_note_with_its_reason'),
    'workflows-off: keep-on names match without case': (
        'checks/workflows-off', "{name.lower()}') or {}", "{name}') or {}",
        'WorkflowsOffKeepOn.test_an_off_workflow_keep_on_means_off_is_a_note_with_its_reason'),
    'workflows-off: a held workflow says so': (
        'checks/workflows-off', "        if t.get('result') == 'held':", "        if False:",
        'WorkflowsOffKeepOn.test_a_held_workflow_says_keep_on_holds_it'),
    'workflows-off: an old keep-on pass is a finding': (
        'checks/workflows-off', '    if age > datetime.timedelta(minutes=max_age):', '    if False:',
        'WorkflowsOffKeepOn.test_an_old_last_pass_means_keep_on_has_stopped'),
    'workflows-off: only the keep-on warnings of these repositories': (
        'checks/workflows-off', "w.partition(':')[0].lower() in mine", 'True',
        'WorkflowsOffKeepOn.test_errors_pauses_and_warnings_of_these_repositories_only'),
    'workflows-off: a repository without a keep-on entry is told': (
        'checks/workflows-off', 'and files and not any(', 'and files and False and not any(',
        'WorkflowsOffKeepOn.test_a_repository_keep_on_has_no_entry_for_is_a_note'),
    'workflows-off: a pass that failed is one warning with its error': (
        'checks/workflows-off', "        if isinstance(status, dict) and (error or", "        if False and (error or",
        'WorkflowsOffKeepOn.test_a_pass_that_broke_or_a_refused_config_is_one_warning_with_its_error'),
    'workflows-off: a failed pass shows the home folder as ~': (
        'checks/workflows-off', ".replace(os.path.expanduser('~') + '/', '~/')[:300]", '[:300]',
        'WorkflowsOffKeepOn.test_a_pass_that_broke_or_a_refused_config_is_one_warning_with_its_error'),
    'workflows-off: a last pass in the future is a finding': (
        'checks/workflows-off', '    elif age < -SKEW:', '    elif False:',
        'WorkflowsOffKeepOn.test_a_last_pass_in_the_future_is_a_warning'),
    'workflows-off: the status path is shown by its base name': (
        'checks/workflows-off', '    where = os.path.basename(path)', '    where = path',
        'WorkflowsOffKeepOn.test_the_status_path_is_never_shown'),
    'workflows-off: an OSError is shown without its path': (
        'checks/workflows-off', 'why = e.strerror or type(e).__name__ if isinstance(e, OSError) else e', 'why = e',
        'WorkflowsOffKeepOn.test_the_status_path_is_never_shown'),
    'workflows-off: a repository without workflow files needs no entry': (
        'checks/workflows-off', 'if targets is not None and files and not any(',
        'if targets is not None and not any(',
        'WorkflowsOffKeepOn.test_a_repository_without_workflow_files_needs_no_entry'),
    'workflows-off: keep-on status version is checked': (
        'checks/workflows-off', "        if status.get('version') != KEEP_ON_VERSION:", '        if False:',
        'WorkflowsOffKeepOn.test_a_missing_or_broken_status_is_a_warning_and_the_off_workflows_still_show'),
    'context-budget: a broken skill link is a finding': (
        'checks/context-budget', '        except OSError:                              # a broken link',
        '        except ValueError:                              # a broken link',
        'ContextBudget.test_a_skill_file_that_is_a_broken_link_is_missing'),
    'machine-tools: a missing tool is an error': (
        'checks/machine-tools', "    if not os.path.exists(prefix + path):\n        emit('machine-tools.missing'",
        "    if False:\n        emit('machine-tools.missing'",
        'MachineTools.test_a_tool_the_machine_needs_that_is_missing_names_its_source'),
    'machine-tools: a kit record is a source': (
        'checks/machine-tools', "        if from_a_kit(path, target):\n", "        if False:\n",
        'MachineTools.test_every_entry_needs_a_source'),
    'machine-tools: only a committed file is a source': (
        'checks/machine-tools', "if os.path.relpath(target, folder) in files else 'untracked'",
        "if True else 'untracked'", 'MachineTools.test_every_entry_needs_a_source'),
    'machine-tools: a checkout git cannot read is no source': (
        'checks/machine-tools', "    if files is None:\n        return folder, why",
        "    if files is None:\n        return folder, 'tracked'",
        'MachineTools.test_a_checkout_git_cannot_read_is_no_source'),
    'machine-tools: the pc-agents record form is read': (
        'checks/machine-tools', "        if len(row) == 2:           # pc-agents", "        if False:           # pc",
        'MachineTools.test_each_kit_record_form_is_a_source'),
    'machine-tools: an alias is in the same folder': (
        'checks/machine-tools', "os.path.dirname(target) == here:", "inside(os.path.dirname(target), here):",
        'MachineTools.test_unit_folders_masks_subfolders_and_aliases'),
    'machine-tools: a plain file is no source': (
        'checks/machine-tools', "        emit('machine-tools.no-source', 'warn',",
        "        continue\n        emit('machine-tools.no-source', 'warn',",
        'MachineTools.test_every_entry_needs_a_source'),
    'cleaner-daily: a refused run is a finding': (
        'checks/cleaner-daily', "FAILED = {1: 'something failed or could not be read', 2: 'it refused to run'}",
        "FAILED = {1: 'something failed or could not be read'}",
        'CleanerDaily.test_a_refused_run_is_an_error_with_its_reason'),
    'cleaner-daily: the paths it could not read are named': (
        'checks/cleaner-daily', "    if unread:\n        text +=", "    if False:\n        text +=",
        'CleanerDaily.test_a_failed_run_names_what_it_could_not_read'),
    'machine-tools: a copy of a committed file has a source': (
        'checks/machine-tools', '        if same:\n            continue', '        if False:\n            continue',
        'MachineTools.test_a_copy_of_a_committed_file_has_a_source'),
    'machine-tools: a copy that drifted is told apart': (
        'checks/machine-tools', '        if named:\n', '        if False:\n',
        'MachineTools.test_a_copy_of_a_committed_file_has_a_source'),
    "checkouts: a caller's protocol limit is kept": (
        'checks/checkouts', "'GIT_PROTOCOL_FROM_USER', ", '',
        'Checkouts.test_a_callers_protocol_limit_still_holds_for_the_fetch'),
    "checkouts: a caller's protocol list is kept": (
        'checks/checkouts', "if 'GIT_ALLOW_PROTOCOL' in os.environ:", 'if False:',
        'Checkouts.test_a_callers_protocol_limit_still_holds_for_the_fetch'),
    "checkouts: a caller's protocol list never allows ext": (
        'checks/checkouts', " if p != 'ext')", ')', 'Checkouts.test_a_callers_protocol_list_never_allows_ext'),
    "checkouts: a caller's TLS client certificate and key are kept": (
        'checks/checkouts', "'GIT_SSL_CERT', 'GIT_SSL_KEY',", '',
        'Checkouts.test_no_credential_helper_nor_submodule_recursion_and_the_callers_tls_and_lazy_fetch_kept'),
    "checkouts: a caller's no-lazy-fetch is kept": (
        'checks/checkouts', ", 'GIT_NO_LAZY_FETCH'}", '}',
        'Checkouts.test_no_credential_helper_nor_submodule_recursion_and_the_callers_tls_and_lazy_fetch_kept'),
    "checkouts: no credential helper runs but for the fetch": (
        'checks/checkouts', "helper = [] if login else ['-c', 'credential.helper=']", 'helper = []',
        'Checkouts.test_no_credential_helper_nor_submodule_recursion_and_the_callers_tls_and_lazy_fetch_kept'),
    "checkouts: no submodule recursion": (
        'checks/checkouts', "'-c', 'core.fsmonitor=false', '-c', 'submodule.recurse=false', ",
        "'-c', 'core.fsmonitor=false', ",
        'Checkouts.test_no_credential_helper_nor_submodule_recursion_and_the_callers_tls_and_lazy_fetch_kept'),
    "checkouts: an older git reads the checkout's own attributes": (
        'checks/checkouts', "        _, out = git(top, 'check-attr', '-z', '--stdin', '--cached', 'filter', input=paths)\n",
        '        return sorted(drivers)\n',
        'Checkouts.test_a_git_without_check_attr_source_judges_by_the_checkouts_own_attributes'),
    "checkouts: an older git counts every filter when a .gitattributes changes": (
        'checks/checkouts', "if any(p == '.gitattributes' or p.endswith('/.gitattributes') for _, p in touched):",
        'if False:', 'Checkouts.test_a_git_without_check_attr_source_judges_by_the_checkouts_own_attributes'),
    "checkouts: an older git counts every filter when a .gitattributes is deleted": (
        'checks/checkouts', "for _, p in touched):", "for st, p in touched if st != 'D'):",
        'Checkouts.test_a_git_without_check_attr_source_counts_every_filter_when_a_gitattributes_is_deleted'),
    "checkouts: an older git reads the committed attributes": (
        'checks/checkouts', "'--stdin', '--cached', 'filter'", "'--stdin', 'filter'",
        'Checkouts.test_a_git_without_check_attr_source_reads_the_committed_attributes_not_a_hidden_local_edit'),
    "checkouts: only an unknown --source falls back": (
        'checks/checkouts', "if not (e.code == 129 and 'unknown option' in str(e) and 'source' in str(e)):",
        'if False:', 'Checkouts.test_check_attr_failing_for_another_reason_is_no_fast_forward'),
    "checkouts: an ignored .gitattributes counts every filter": (
        'checks/checkouts', "    if unread_attributes(top, written, target):\n        return sorted(drivers)\n", '',
        'Checkouts.test_an_ignored_gitattributes_the_checkout_would_read_counts_every_filter'),
    "checkouts: ignored .gitattributes files below the top folder are listed": (
        'checks/checkouts', ", ':(glob,icase,top)**/.gitattributes')", ')',
        'Checkouts.test_an_ignored_gitattributes_in_a_folder_above_a_written_file_counts_every_filter'),
    "checkouts: every folder above a written file counts": (
        'checks/checkouts', "            d = os.path.dirname(d)\n", "            break\n",
        'Checkouts.test_an_ignored_gitattributes_in_a_folder_above_a_written_file_counts_every_filter'),
    "checkouts: an ignored .gitattributes above no written file does not count": (
        'checks/checkouts', "if p and os.path.join(os.path.dirname(p), '.gitattributes').casefold() in above}",
        'if p}', 'Checkouts.test_an_ignored_gitattributes_above_no_written_file_holds_nothing_back'),
    "checkouts: folders above a written file are matched without case": (
        'checks/checkouts', "above.setdefault(name.casefold(), set()).add(name)",
        "above.setdefault(name, set()).add(name)",
        'Checkouts.test_an_ignored_gitattributes_counts_for_a_written_file_whose_folder_differs_only_in_case'),
    "checkouts: an ignored .gitattributes' own folder is matched without case": (
        'checks/checkouts', "os.path.join(os.path.dirname(p), '.gitattributes').casefold() in above}",
        "os.path.join(os.path.dirname(p), '.gitattributes') in above}",
        'Checkouts.test_an_ignored_gitattributes_whose_own_folder_differs_only_in_case_counts'),
    "checkouts: ignored .gitattributes files are listed in any capitals": (
        'checks/checkouts', "':(glob,icase,top).gitattributes', ':(glob,icase,top)**/.gitattributes'",
        "':(glob,top).gitattributes', ':(glob,top)**/.gitattributes'",
        'Checkouts.test_an_ignored_top_gitattributes_in_other_capitals_counts_every_filter'),
    "checkouts: a committed .gitattributes in other capitals counts": (
        'checks/checkouts', "and above.get(p.casefold(), set()) - {p}}", "and above.get(p, set()) - {p}}",
        'Checkouts.test_a_tracked_gitattributes_in_other_capitals_counts_every_filter'),
    "checkouts: a committed .gitattributes in a folder of other capitals counts": (
        'checks/checkouts', "    found |= {p for p in out.split('\\0')", "    found |= {p for p in ()",
        'Checkouts.test_a_tracked_gitattributes_whose_folder_differs_only_in_case_counts_every_filter'),
    "checkouts: a path that is not UTF-8 is read as bytes": (
        'checks/checkouts', "                             errors='surrogateescape', env=",
        "                             env=",
        'Checkouts.test_a_path_that_is_not_utf8_never_crashes_the_check'),
    "checkouts: a git message that is not UTF-8 is shown escaped": (
        'checks/checkouts', "first = first.encode('utf-8', 'surrogateescape').decode('utf-8', 'backslashreplace')",
        "first = first", 'Checkouts.test_a_path_that_is_not_utf8_never_crashes_the_check'),
    "checkouts: a listed folder must be the checkout's top folder": (
        'checks/checkouts', "own = code == 0 and bool(gitdir) and os.path.samefile(top, folder)",
        "own = code == 0 and bool(gitdir)",
        'Checkouts.test_a_listed_folder_that_is_no_checkout_of_its_own_is_never_read_as_the_one_around_it'),
    "checkouts: git never looks above the checkout": (
        'checks/checkouts', "env=dict(env, GIT_CEILING_DIRECTORIES=os.path.dirname(repo)))", "env=env)",
        'Checkouts.test_a_checkout_whose_git_folder_goes_mid_run_never_reaches_the_repository_around_it'),
    "checkouts: the merge goes to the commit that was checked": (
        'checks/checkouts', "'--quiet', target, timeout=RUN_TIMEOUT)", "'--quiet', ref, timeout=RUN_TIMEOUT)",
        'Checkouts.test_the_fast_forward_goes_to_the_commit_the_filters_were_checked_for'),
    'install-drift: no prefix option': (
        'checks/install-drift', "prefix = os.environ.get('GARDENER_TEST_PREFIX', '')",
        "prefix = opt.get('prefix') or os.environ.get('GARDENER_TEST_PREFIX', '')",
        'InstallDrift.test_a_prefix_option_is_not_read'),
}


class RedCheck(unittest.TestCase):

    def test_the_rules_run_at_once_and_each_is_judged_on_its_own(self):
        """Most of a rule's run is its test waiting on a timeout (16 s for the cut fast-forward): one after another,
        the rules took the file to ~100 s on CI. A rule whose test still passes, or that did not run, fails alone."""
        import threading
        both = threading.Barrier(2, timeout=10)    # the first two rules' runs: only rules run at once get through
        fake = {'Units.test_a': (1, 'Ran 1 test'), 'Units.test_b': (0, 'Ran 1 test'),     # (exit code, stderr)
                'Units.test_c': (1, 'Ran 0 tests')}

        def run(cmd, **_):
            test = cmd[-1]
            if test != 'Units.test_c':
                both.wait()
            return subprocess.CompletedProcess(cmd, fake[test][0], '', fake[test][1])
        text = "deadline = time.monotonic() + timeout   #"
        rules = {name: ('checks/units', text, text + ' ', f'Units.{name}') for name in ('test_a', 'test_b', 'test_c')}
        failed = []

        class Case(unittest.TestCase):
            def runTest(self):
                gf.red_check(self, 'checks.test.py', rules)
        result = unittest.TestResult()
        result.addSubTest = lambda test, sub, err: err and failed.append(sub.params['rule'])
        with mock.patch.object(gf.subprocess, 'run', run):
            Case().run(result)
        self.assertEqual((result.errors, result.failures), ([], []))
        self.assertEqual(failed, ['test_b', 'test_c'])

    def test_each_guard_has_a_test_that_fails_without_it(self):
        gf.red_check(self, os.path.abspath(__file__), MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
