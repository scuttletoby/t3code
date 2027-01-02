"""The `worktrees` rule (lib/cleaner/rules.py): git worktrees and clones of a listed repository whose pull request
merged a day or more ago and that hold nothing GitHub does not have. Real git in a temporary folder; "GitHub" is a
bare repository plus pull request rows the test writes. RedCheck breaks each refusal in a copy of the code and
shows its test then fails.

  python3 -I -B fork-kit/cleaner/tests/worktrees.test.py
"""
import os, re, shutil, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleaner_fixture as fx  # noqa: E402

import machine_file  # noqa: E402


STUB_GIT = r'''#!{python} -I
import json, os, sys
with open({state!r}) as f:
    state = json.load(f)
if 'worktree' in sys.argv and 'remove' in sys.argv:
    if state['remove'] == 'killed':
        os.kill(os.getpid(), 9)
    sys.stderr.write("fatal: failed to delete '" + sys.argv[-1] + "': Device or resource busy\n")
    sys.exit(128)
os.execv(state['git'], [state['git']] + sys.argv[1:])
'''


class Case(fx.Case):
    c = fx.load()

    def planned(self, **over):
        return self.plan(self.repo_cfg(), **over)

    def swap_after_the_last_check(self, path, swap):
        """rules.recheck as it is, then `swap(path)`: the folder changes between the last check and the delete."""
        real = self.c.rules.recheck

        def recheck(cfg, facts, item):
            refusal = real(cfg, facts, item)
            if refusal is None and item.path == path:
                swap(path)
            return refusal
        return mock.patch.object(self.c.rules, 'recheck', recheck)

    def precious(self):
        return self.file(self.path('home', '.claude', 'projects', 'p', 'session.jsonl'), 'transcript\n')

    def assertNothingRemoved(self, code, lines, *texts):
        self.assertEqual(code, 1, lines)
        failed = [line for line in lines if line.startswith('FAILED ')]
        self.assertEqual(len(failed), 1, lines)
        self.assertIn('is not what the last check saw', failed[0])
        self.assertNotIn('half deleted', failed[0])
        for path, text in texts:
            with open(path) as f:
                self.assertEqual(f.read(), text)

    def git_dir(self, tree):
        return self.git(tree, 'rev-parse', '--absolute-git-dir')


class Worktrees(Case):
    def test_a_finished_worktree_is_removed(self):
        tree = self.finished()
        self.installed_packages(tree)
        cfg = self.repo_cfg()
        item = self.assertDeletes(self.plan(cfg), tree, 'worktrees')
        self.assertEqual(item.kind, 'worktree')
        self.assertIn('#7', item.why)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(tree))
        base = self.path('trees', 'base')
        self.assertNotIn(tree, self.git(base, 'worktree', 'list', '--porcelain'))
        self.assertEqual(self.git(base, 'rev-parse', '--verify', 'refs/heads/fix-1'), self.merged[0]['headRefOid'])
        code, lines = self.run_cleaner(cfg)                     # runs again: nothing left to do
        self.assertEqual(code, 0)
        self.assertEqual([line for line in lines if line.startswith('deleted ')], [])

    def test_partial_clone_lists_once_even_at_the_last_check_and_never_asks_for_missing_heads(self):
        hub = self.origin()
        self.git(hub, 'config', 'uploadpack.allowFilter', 'true')
        clone = self.path('base')
        self.git(self.dir, 'clone', '-q', '--filter=blob:none', f'https://github.com/{fx.REPO}.git', clone)
        done = self.finished('done', clone)
        mine = self.finished('mine', clone, number=8)
        missing = [self.git(hub, 'commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', str(n)) for n in range(10)]
        for n, oid in enumerate(missing, 10):
            self.pr(done, n, oid=oid, branch=f'other-{n}')
        cfg = self.repo_cfg()
        real, lists, looked = self.c.facts._git, [], []

        def watched(cwd, args, bare, stdin):
            for oid in missing:
                self.assertNotIn(oid, ' '.join(args) + (stdin or ''))
            answer = real(cwd, args, bare, stdin)
            self.assertNotIn('not allowed', answer.stderr)
            if fault in ('short', 'no look-up') and args[0] == 'rev-parse' and '--disambiguate' in args[1]:
                answer.returncode, answer.stdout = (1 if fault == 'no look-up' else 0), ''
            if args[0] == 'cat-file' and '--batch-all-objects' not in args:
                looked.append(stdin.split())
            elif args[0] == 'cat-file':
                lists.append(cwd)
                if fault == 'failed':
                    answer.returncode = 1
                elif fault == 'cut':
                    answer.stdout = answer.stdout[:-1]
                elif fault == 'invalid':
                    answer.stdout += 'unexpected ' + self.head(clone) + '\n'
                elif fault == 'empty':
                    answer.stdout = ''
                elif fault in ('short', 'no look-up', 'stale'):
                    answer.stdout = 'commit ' + self.head(clone) + '\n'
            return answer

        with mock.patch.object(self.c.facts, '_git', watched):
            for fault in ('failed', 'cut', 'invalid', 'empty', 'short', 'no look-up'):
                with self.subTest(fault=fault):
                    lists.clear()
                    plan = self.plan(cfg)
                    for tree in (done, mine):
                        self.assertKept(plan, tree, 'could not read', 'rev-parse' if fault == 'no look-up' else 'cat-file')
                    self.assertEqual((len(lists), looked), (1, []))
            # Tips committed after the list was read: each looked up once, never a head the clone has not.
            fault = 'stale'
            self.assertDeletes(self.plan(cfg), done)
            self.assertEqual(looked, [sorted({self.head(done), self.head(mine)})])
            fault = None
            self.commit(mine, 'unpushed.txt')
            lists.clear()
            lines = []
            read = self.c.rules.tree_answer

            def judge(cfg, facts, repo, path):
                if path == mine:
                    self.assertTrue(any(line.startswith(f'would delete {done} ') for line in lines), lines)
                return read(cfg, facts, repo, path)

            with mock.patch.object(self.c.rules, 'tree_answer', judge):
                self.assertEqual(self.c.engine.execute(cfg, self.facts(cfg), False, lines.append), 0, lines)
            self.assertEqual(len([line for line in lines if done in line or mine in line]), 2, lines)
            self.assertEqual(len(lists), 1)
            lists.clear()
            code, lines = self.run_cleaner(cfg)
            self.assertEqual(code, 0, lines)
            self.assertEqual(len(lists), 1)
            self.assertFalse(os.path.exists(done))
            self.assertTrue(os.path.isfile(os.path.join(mine, 'unpushed.txt')))
            self.assertIn('commits not in the merged PR', '\n'.join(lines))

    def test_an_open_pull_request_keeps_it(self):
        tree = self.finished()
        self.pr(tree, 8, state='open')
        self.assertKept(self.planned(), tree, 'open PR', '#8')

    def test_no_merged_pull_request_keeps_it(self):
        tree = self.finished()
        self.merged[0]['headRefName'] = 'some-other-branch'
        self.assertKept(self.planned(), tree, 'no merged PR')

    def test_a_branch_with_no_commits_of_its_own_keeps_it(self):
        """Gardener #1265: a worktree only made (or rebased onto main) holds no work of a pull request, even when a
        merged one has its name and its tip; the gardener calls it unused, so the cleaner keeps it too."""
        clone = self.clone('base')
        tree = self.worktree(clone, 'fix-2')
        self.pr(tree, 8)
        kept = self.assertKept(self.planned(), tree, 'no commits of its own')
        self.assertTrue(kept.detail.endswith('and its tip is in main'), kept.detail)   # #1360: say which case
        self.commit(clone, 'later.txt')
        self.git(tree, 'rebase', '-q', 'main')
        self.merged[0]['headRefOid'] = self.head(tree)
        self.assertKept(self.planned(), tree, 'no commits of its own')
        self.commit(tree)                                       # a commit of its own: the pull request decides
        self.push(tree)
        self.merged[0]['headRefOid'] = self.head(tree)
        self.assertDeletes(self.planned(), tree)

    def test_a_branch_moved_onto_a_pull_requests_work_is_judged_by_it(self):
        """#1283 code lens: a worktree made, then moved onto a pull request's commits with `reset --hard` and pushed
        without -u, holds that pull request's work: it is not "no commits of its own", the merged pull request
        decides."""
        clone = self.clone('base')
        other = self.worktree(clone, 'elsewhere')
        work = self.commit(other)
        tree = self.worktree(clone, 'fix-2')
        self.git(tree, 'reset', '-q', '--hard', work)
        self.git(tree, 'push', '-q', 'origin', 'fix-2')
        self.pr(tree, 8)
        self.assertDeletes(self.planned(), tree)

    def test_a_branch_made_or_moved_onto_a_pull_requests_head_is_judged_by_it(self):
        """#1342 lenses: a worktree made on a pull request's commits (`worktree add -b x dir <its head>`), moved onto
        them with `checkout -B`, or rebased onto them writes no commit entry, but its tip is that pull request's head:
        the pull request decides, as for a reset."""
        clone = self.clone('base')
        other = self.worktree(clone, 'elsewhere')
        routes = {'made': lambda name: self.git(clone, 'worktree', 'add', '-q', '-b', name, self.path('trees', name),
                                                self.commit(other, f'{name}.txt')),
                  'checkout -B': lambda name: self.git(self.worktree(clone, name), 'checkout', '-q', '-B', name,
                                                       self.commit(other, f'{name}.txt')),
                  'rebase': lambda name: self.git(self.worktree(clone, name), 'rebase', '-q',
                                                  self.commit(other, f'{name}.txt'))}
        for number, (route, make) in enumerate(routes.items(), 8):
            with self.subTest(route=route):
                name = f'take-{number}'
                make(name)
                tree = self.path('trees', name)
                self.assertNotIn('commit', self.git(tree, 'reflog', 'show', '--format=%gs', f'refs/heads/{name}'))
                self.git(tree, 'push', '-q', 'origin', name)
                self.pr(tree, number)
                self.assertDeletes(self.planned(), tree)

    def test_no_base_branch_to_compare_with_keeps_the_tip_rule_off(self):
        """The tip rule needs git to say the tip is outside the base; with neither origin/main nor main here it cannot,
        so a branch made on a pull request's head stays "no commits of its own" (kept, as before the rule)."""
        clone = self.clone('base')
        other = self.worktree(clone, 'elsewhere')
        tree = self.path('trees', 'take-8')
        self.git(clone, 'worktree', 'add', '-q', '-b', 'take-8', tree, self.commit(other))
        self.git(tree, 'push', '-q', 'origin', 'take-8')
        self.pr(tree, 8)
        self.assertDeletes(self.planned(), tree)
        self.git(clone, 'checkout', '-q', '--detach')
        self.git(clone, 'branch', '-q', '-D', 'main')
        self.git(clone, 'update-ref', '-d', 'refs/remotes/origin/main')
        kept = self.assertKept(self.planned(), tree, 'no commits of its own', 'there is no main here to compare its tip with')
        self.assertNotIn('its tip is in', kept.detail)          # #1360 code lens: git compared nothing

    def test_a_reflog_cut_short_keeps_it_and_says_so(self):
        """#1342 state lens: expiry drops reflog entries oldest first, so a branch whose commits were made long ago
        and that was reset back one commit last week reads as a lone `reset: moving to HEAD~1`. It is still kept, as
        before, but not as "no commits of its own": its reflog cannot tell."""
        clone = self.clone('base')
        tree = self.worktree(clone, 'fix-2')
        self.commit(tree, 'a.txt')
        self.commit(tree, 'b.txt')
        self.git(tree, 'push', '-q', 'origin', 'fix-2')         # no -u: an upstream of its own would be work
        self.pr(tree, 8)
        self.git(tree, 'reset', '-q', '--hard', 'HEAD~1')
        for _ in range(3):
            self.git(tree, 'reflog', 'delete', 'refs/heads/fix-2@{1}')
        self.assertEqual(self.git(tree, 'reflog', 'show', '--format=%gs', 'refs/heads/fix-2'), 'reset: moving to HEAD~1')
        self.assertKept(self.planned(), tree, 'reflog cannot tell', 'expired')

    def test_the_default_branch_is_asked_once_per_worktree(self):
        """#1283 code lens: one `ls-remote` per worktree, not two."""
        tree = self.finished()
        real = self.c.rules.default_branch
        with mock.patch.object(self.c.rules, 'default_branch', side_effect=real) as asked:
            self.assertDeletes(self.planned(), tree)
        self.assertEqual([c.args[0] for c in asked.call_args_list].count(tree), 1, asked.call_args_list)

    def test_merged_less_than_a_day_ago_keeps_it(self):
        young, old = self.finished('young', number=1, hours=23), self.finished('old', number=2, hours=25)
        plan = self.planned()
        self.assertKept(plan, young, 'merged under 24 h ago', '#1')
        self.assertDeletes(plan, old)
        plan = self.plan(self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO}], 'mergedHours': 72}))
        self.assertKept(plan, old, 'merged under 72 h ago')
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(worktrees={'mergedHours': 23})

    def closed_tree(self, name='fix-1', number=7, hours=48):
        """A worktree whose one commit is pushed and whose pull request was closed without a merge `hours` ago."""
        clone = self.path('trees', 'base') if os.path.isdir(self.path('trees', 'base')) else self.clone('base')
        tree = self.worktree(clone, name)
        self.commit(tree)
        self.push(tree)
        self.pr(tree, number, hours, state='closed')
        return tree

    def test_a_pull_request_closed_without_a_merge_finishes_it_too(self):
        # #982: a closed pull request's head stays on GitHub (refs/pull/N/head) and the branch stays in the clone, so
        # its worktree holds nothing that is only here once the same checks pass
        tree = self.closed_tree()
        cfg = self.repo_cfg()
        item = self.assertDeletes(self.plan(cfg), tree, 'worktrees')
        self.assertIn('#7 closed 2 days ago', item.why)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(tree))
        code, lines = self.run_cleaner(cfg)                     # runs again: nothing left to do
        self.assertEqual((code, [line for line in lines if line.startswith('deleted ')]), (0, []))

    def test_a_closed_pull_request_keeps_what_a_merged_one_keeps(self):
        young, later = self.closed_tree('young', number=1, hours=23), self.closed_tree('later', number=2)
        changed, fork = self.closed_tree('changed', number=3), self.closed_tree('fork', number=4)
        self.commit(later, 'after-the-close.txt')
        self.file(os.path.join(changed, 'README.md'), 'half done\n')
        self.closed[-1]['isCrossRepository'] = True
        plan = self.planned()
        self.assertKept(plan, young, 'closed under 24 h ago', '#1')
        self.assertKept(plan, later, 'commits not in the closed PR', '#2')
        self.assertKept(plan, changed, 'uncommitted or untracked')
        self.assertKept(plan, fork, 'no merged PR', 'no merged or closed pull request')

    def test_a_merge_time_it_cannot_read_keeps_it(self):
        tree = self.finished()
        self.merged[0]['mergedAt'] = 'yesterday'
        self.assertKept(self.planned(), tree, 'could not read', 'GitHub')

    def test_uncommitted_or_untracked_files_keep_it(self):
        changed, added = self.finished('changed', number=1), self.finished('added', number=2)
        self.file(os.path.join(changed, 'README.md'), 'half done\n')
        self.file(os.path.join(added, 'new-idea.txt'))
        plan = self.planned()
        self.assertKept(plan, changed, 'uncommitted or untracked')
        self.assertKept(plan, added, 'uncommitted or untracked')

    def test_commits_the_merged_pull_request_does_not_have_keep_it(self):
        tree = self.finished()
        self.commit(tree, 'later.txt')
        self.assertKept(self.planned(), tree, 'commits not in the merged PR', '#7')

    def test_a_pull_request_head_it_cannot_compare_with_keeps_it(self):
        tree = self.finished()
        self.merged[0]['headRefOid'] = '1' * 40             # GitHub's head is a commit this clone does not have
        self.assertKept(self.planned(), tree, 'commits not in the merged PR')
        self.pr(tree, 8, hours=72)
        self.pr(tree, 9, hours=1, oid='2' * 40)
        self.assertKept(self.planned(), tree, 'merged under 24 h ago', '#9')

    def test_a_worktree_behind_the_merged_head_may_go(self):
        tree = self.finished()
        first = self.head(tree)
        self.merged[0]['headRefOid'] = self.commit(tree, 'second.txt')
        self.push(tree)
        self.git(tree, 'reset', '-q', '--hard', first)
        self.assertDeletes(self.planned(), tree)

    def test_a_process_inside_keeps_it(self):
        tree = self.finished()
        self.busy.update(self.c.facts.ancestors(os.path.join(tree, 'apps')))
        self.assertKept(self.planned(), tree, 'in use')

    def test_github_down_keeps_everything(self):
        tree = self.finished()

        def down(repo):
            raise self.c.facts.Unreadable('GitHub (gh pr list: could not connect)')
        self.assertKept(self.planned(prs=down), tree, 'could not read', 'GitHub')
        code, lines = self.run_cleaner(self.repo_cfg(), prs=down)
        self.assertEqual(code, 1, lines)
        self.assertTrue(os.path.isdir(tree))

    def test_git_that_cannot_answer_keeps_it(self):
        tree = self.finished()
        with mock.patch.object(self.c.facts, 'GIT', self.path('no-such-git')):
            self.assertKept(self.planned(), tree, 'could not read', 'git')

    def test_git_that_stops_answering_half_way_keeps_it(self):
        tree = self.finished()

        def broken(path):
            raise self.c.facts.Unreadable('worktree: exit 128: fatal: bad object')
        with mock.patch.object(self.c.rules, 'worktree_list', broken):
            self.assertKept(self.planned(), tree, 'could not read', 'git')

    def test_ignored_files_that_are_not_build_output_keep_it(self):
        notes, log, built = (self.finished(n, number=i) for i, n in enumerate(('notes', 'log', 'built')))
        self.file(os.path.join(notes, 'local', 'findings.md'))
        self.file(os.path.join(log, 'debug.log'))
        self.file(os.path.join(built, 'node_modules', 'left-pad', 'index.js'))
        self.file(os.path.join(built, 'tools', '__pycache__', 'x.pyc'))
        plan = self.planned()
        self.assertKept(plan, notes, 'ignored files', 'local/')
        self.assertKept(plan, log, 'ignored files', 'debug.log')
        self.assertDeletes(plan, built)
        plan = self.plan(self.repo_cfg(regenerable=['local']))            # a project names its own build folders
        self.assertDeletes(plan, notes)
        self.assertDeletes(plan, built)                                   # ...on top of the built-in names
        self.assertKept(plan, log, 'ignored files')
        plan = self.plan(self.repo_cfg(regenerable=['debug.log']))        # a name frees folders, never a file
        self.assertKept(plan, log, 'ignored files', 'debug.log')

    def test_the_list_takes_only_plain_names(self):
        """The list can only free more: a pattern such as * would make every ignored file build output."""
        for name in ('*', '*.log', '.*', 'a?', '[ab]', 'build/out', 'a\\b', ''):
            with self.subTest(name=name), self.assertRaises(machine_file.MachineFileError):
                self.repo_cfg(regenerable=[name])
        self.assertIn('dist', self.repo_cfg(regenerable=['dist']).repos[0].regenerable)

    def test_no_list_makes_a_credential_looking_file_build_output(self):
        tree = self.finished()
        self.file(os.path.join(tree, '.env'), 'made up for the test\n')
        self.assertEqual(self.git(tree, 'status', '--porcelain'), '')         # git ignores it
        for regenerable in (None, ['.env']):
            self.assertKept(self.plan(self.repo_cfg(regenerable=regenerable)), tree, 'ignored files', '.env')
        os.unlink(os.path.join(tree, '.env'))
        self.file(os.path.join(tree, '.env', 'production'), 'made up for the test\n')     # a folder of them
        self.assertEqual(self.git(tree, 'status', '--porcelain'), '')
        self.assertKept(self.plan(self.repo_cfg(regenerable=['.env'])), tree, 'ignored files', '.env')

    def test_files_hidden_from_git_status_keep_it(self):
        for number, flag in enumerate(('--skip-worktree', '--assume-unchanged')):
            tree = self.finished(flag.strip('-'), number=number)
            self.git(tree, 'update-index', flag, 'README.md')
            self.file(os.path.join(tree, 'README.md'), 'a local change git no longer shows\n')
            self.assertEqual(self.git(tree, 'status', '--porcelain'), '')
            self.assertKept(self.planned(), tree, 'hidden from git status', 'README.md')

    def test_an_unfinished_git_operation_keeps_it(self):
        for number, mark in enumerate(('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'BISECT_LOG', 'rebase-merge', 'index.lock')):
            tree = self.finished(f'op-{number}', number=number)
            self.file(os.path.join(self.git_dir(tree), mark), self.head(tree) + '\n')
            self.assertKept(self.planned(), tree, 'unfinished git operation', mark)

    def test_refs_of_its_own_keep_it(self):
        tree = self.finished()
        self.git(tree, 'update-ref', 'refs/worktree/before-rework', 'HEAD')
        self.assertKept(self.planned(), tree, 'refs of its own', 'refs/worktree/before-rework')

    def test_a_commit_only_its_reflog_still_has_keeps_it(self):
        tree = self.finished()
        self.git(tree, 'checkout', '-q', '--detach')
        lost = self.commit(tree, 'made-with-no-branch.txt')                    # only this worktree's HEAD log names it
        self.git(tree, 'checkout', '-q', 'fix-1')
        self.assertKept(self.planned(), tree, 'commits only in its reflog', lost[:10])

    def test_a_commit_thrown_away_on_the_branch_stays_in_the_clone(self):
        tree = self.finished()
        merged = self.head(tree)
        thrown = self.commit(tree, 'thrown-away.txt')
        self.git(tree, 'reset', '-q', '--hard', merged)
        cfg = self.repo_cfg()
        self.assertDeletes(self.plan(cfg), tree)             # the branch's own log names it, and that log stays
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertFalse(os.path.exists(tree))
        self.assertEqual(self.git(self.path('trees', 'base'), 'cat-file', '-t', thrown), 'commit')
        self.assertIn(thrown, self.git(self.path('trees', 'base'), 'log', '-g', '--format=%H', 'fix-1'))

    def test_a_locked_or_detached_worktree_is_kept(self):
        locked, detached = self.finished('locked', number=1), self.finished('detached', number=2)
        self.git(locked, 'worktree', 'lock', '--reason', 'under review', locked)
        self.git(detached, 'checkout', '-q', '--detach')
        plan = self.planned()
        self.assertKept(plan, locked, 'locked', 'under review')
        self.assertKept(plan, detached, 'no branch')

    def test_a_worktree_whose_branch_has_no_commit_is_kept(self):
        tree = self.finished('gone', number=3)
        self.git(tree, 'update-ref', '-d', 'refs/heads/gone')        # the branch deleted under the worktree
        self.assertKept(self.planned(), tree, 'no commit', 'gone has no commit')

    def test_another_git_folder_inside_keeps_it(self):
        tree = self.finished()
        self.clone('vendored', into=self.mkdir(tree, 'node_modules'))
        self.assertKept(self.planned(), tree, 'another git folder inside', 'node_modules/vendored')

    def test_only_folders_of_the_listed_repository_are_looked_at(self):
        other = self.clone('other-project', repo='acme/other')
        side = self.worktree(other, 'other-side')
        self.commit(side)
        self.push(side)
        self.pr(side, 9)
        plain = self.mkdir('trees', 'notes')
        os.symlink(self.finished(), self.path('trees', 'link'))
        outside = self.finished('outside', clone=self.path('trees', 'base'), number=3)
        shutil.move(outside, self.mkdir('elsewhere'))
        plan = self.planned()
        for path in (other, side, plain, self.path('trees', 'link'), self.path('elsewhere', 'outside')):
            self.assertNotCandidate(plan, path)
        self.assertDeletes(plan, self.path('trees', 'fix-1'))
        self.assertEqual(self.plan(self.cfg(worktrees={'repos': [{'root': self.path('no-such-root'), 'github': fx.REPO}]})).items, [])

    def test_everything_is_read_again_just_before_the_delete(self):
        tree = self.finished()
        cfg = self.repo_cfg()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.assertDeletes(plan, tree)
        self.file(os.path.join(tree, 'written-after-the-plan.txt'))
        lines = []
        self.c.engine.delete_all(cfg, facts, plan.items, True, lines.append)
        self.assertTrue(os.path.isfile(os.path.join(tree, 'written-after-the-plan.txt')))
        self.assertEqual([line.split()[0] for line in lines], ['REFUSED'], lines)
        self.assertIn('uncommitted or untracked', lines[0])
        # A commit made after the object list was read: kept while no pull request holds it, then judged like any other.
        tip = self.commit(tree, 'written-after-the-plan.txt')
        self.assertNotIn(tip, facts.local.objects(tree))
        failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertIn('commits not in the merged PR', lines[0])
        self.assertTrue(os.path.isfile(os.path.join(tree, 'written-after-the-plan.txt')))
        self.merged[0]['headRefOid'] = tip
        self.assertEqual(self.delete_all(cfg, facts, plan.items)[0], 0)
        self.assertFalse(os.path.exists(tree))

    def test_the_object_list_is_of_the_worktrees_own_repository_alone(self):
        tree, sibling = self.finished(), self.finished('fix-2', number=8)
        facts, other = self.facts(self.repo_cfg()), self.clone('other', into=self.mkdir('elsewhere'))
        foreign, link = self.commit(other), os.path.join(tree, '.git')
        with open(link, encoding='utf-8') as f:
            own = f.read()
        local = type(facts.local)
        look = local._look_up

        def swapped(*args, **options):
            self.file(link, f'gitdir: {other}/.git\n')
            try:
                return look(*args, **options)
            finally:
                self.file(link, own)
        with mock.patch.object(local, '_look_up', swapped), \
                self.assertRaisesRegex(self.c.facts.Unreadable, 'local tip missing'):
            facts.present(tree, [], required=[foreign])
        self.assertNotIn(foreign, facts.local.objects(sibling))
        # Where the main repository keeps its own files is no matter of its worktrees.
        self.git(self.path('trees', 'base'), 'config', 'core.worktree', '../../no/such')
        self.assertDeletes(self.planned(), tree)

    def test_git_removes_it_without_force(self):
        tree = self.finished()
        cfg = self.repo_cfg()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.file(os.path.join(tree, 'written-after-the-last-check.txt'))
        with mock.patch.object(self.c.rules, 'recheck', lambda *a: None):          # as if the last check had passed
            failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertTrue(os.path.isfile(os.path.join(tree, 'written-after-the-last-check.txt')))
        self.assertEqual([line.split()[0] for line in lines], ['FAILED'], lines)
        self.assertNotIn('half deleted', lines[0])                     # git removed nothing: no note for the next run
        self.assertFalse(os.path.exists(cfg.journal_file))

    def test_a_fork_pull_request_with_the_same_branch_name_does_not_finish_it(self):
        tree = self.finished()
        self.merged[0]['isCrossRepository'] = True
        self.assertKept(self.planned(), tree, 'no merged PR')

    def test_a_branch_pull_requests_merge_into_is_kept(self):
        lower = self.finished('lower', number=1)
        self.finished('upper', number=2)
        self.merged[1]['baseRefName'] = 'lower'
        self.assertKept(self.planned(), lower, 'base branch', '#2')

    def test_a_worktree_that_was_moved_is_kept(self):
        tree = self.finished()
        os.rename(tree, self.path('trees', 'moved'))
        self.assertKept(self.planned(), self.path('trees', 'moved'), 'could not read', 'moved')

    def test_a_worktree_whose_main_repository_is_gone_is_kept_as_orphaned(self):
        """Its .git file names a git folder that is gone: git can never answer for it. It is kept, under its own name
        (no "could not read", which would mark every daily run failed)."""
        clone = self.clone('elsewhere-base', into=self.mkdir('elsewhere'))
        tree = self.finished(clone=clone)
        shutil.rmtree(clone)
        plan = self.planned()
        self.assertKept(plan, tree, 'orphaned worktree', 'is gone (the main repository was removed)')
        self.assertTrue(os.path.isdir(tree))

    def test_the_last_check_wants_the_same_kind(self):
        tree = self.finished()
        cfg = self.repo_cfg()
        self.assertIsNone(self.c.rules.recheck(cfg, self.facts(cfg), self.c.rules.Item('worktree', tree, 'worktrees', '', 0)))
        refusal = self.c.rules.recheck(cfg, self.facts(cfg), self.c.rules.Item('clone', tree, 'worktrees', '', 0))
        self.assertEqual(refusal.code, 'not a candidate')

    def test_a_folder_it_cannot_read_is_kept_and_named(self):
        tree = self.finished()
        closed = self.mkdir('trees', 'closed', 'inner')
        os.chmod(os.path.dirname(closed), 0)
        cfg = self.repo_cfg()
        self.assertKept(self.plan(cfg), os.path.dirname(closed), 'could not read', 'Permission denied')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertFalse(os.path.exists(tree))

    def test_a_worktree_swapped_after_the_last_check_is_never_followed(self):
        """The lens probe for worktrees: after the last check, the folder is replaced by a link to another worktree
        that must stay (an open pull request), or to a must-keep folder. Git is never asked to remove it."""
        tree = self.finished()
        other = self.finished('fix-2', number=8)
        self.pr(other, 9, state='open')
        mark = self.file(os.path.join(other, 'kept.txt'), 'other work\n')
        precious = self.precious()
        cfg = self.repo_cfg()
        for target in (other, os.path.dirname(precious)):
            with self.subTest(target=target):
                def swap(path):
                    os.rename(path, self.path('moved'))
                    os.symlink(target, path)
                with self.swap_after_the_last_check(tree, swap):
                    code, lines = self.run_cleaner(cfg)
                self.assertNothingRemoved(code, lines, (mark, 'other work\n'), (precious, 'transcript\n'))
                self.assertIn(other, self.git(other, 'worktree', 'list', '--porcelain'))
                os.unlink(tree)
                os.rename(self.path('moved'), tree)

    def test_git_that_cannot_find_the_clone_removes_nothing(self):
        """The last step before git removes a worktree asks git where its clone is: when that fails, nothing was
        touched, so it is no "half deleted" but a plain "could not read"."""
        tree = self.finished()
        cfg = self.repo_cfg()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        real = self.c.rules.git

        def git(where, *args, **kw):
            if '--git-common-dir' in args:
                raise self.c.facts.Unreadable('exit 128: fatal: not a git repository')
            return real(where, *args, **kw)
        with mock.patch.object(self.c.rules, 'recheck', lambda *a: None), mock.patch.object(self.c.rules, 'git', git):
            failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual([line.split()[0] for line in lines], ['FAILED'], lines)
        self.assertIn('could not read', lines[0])
        self.assertNotIn('half deleted', lines[0])
        self.assertFalse(os.path.exists(cfg.journal_file))
        self.assertTrue(os.path.isdir(tree))

    def test_a_git_remove_that_was_killed_or_failed_half_way_is_half_deleted(self):
        """Git stops with exit 128 both when a check refuses (nothing removed) and when deleting a file failed (some
        removed); a killed git has no exit code of its own. Only the first is "nothing removed"."""
        cfg = self.repo_cfg()
        for how in ('killed', 'failed to delete'):
            with self.subTest(how=how):
                tree = self.finished(f'fix-{len(how)}', number=len(how))
                exe, state = self.stub('git', STUB_GIT, {'remove': how, 'git': shutil.which('git')})
                with mock.patch.object(self.c.facts, 'GIT', exe):
                    code, lines = self.run_cleaner(cfg)
                self.assertEqual(code, 1, lines)
                failed = [line for line in lines if line.startswith('FAILED ')]
                self.assertEqual(len(failed), 1, lines)
                self.assertIn('half deleted', failed[0])
                self.assertEqual([entry['path'] for entry in self.c.engine.read_journal(cfg)], [tree])
                os.unlink(cfg.journal_file)
                self.git(tree, 'worktree', 'remove', tree)

    def test_the_pull_request_lists_are_read_for_the_plan_and_again_before_each_delete(self):
        self.finished()
        self.finished('fix-2', number=8)
        cfg = self.repo_cfg()
        reads = []

        def prs(repo):
            reads.append(repo)
            return {'merged': list(self.merged), 'closed': list(self.closed), 'open': list(self.open)}
        code, lines = self.run_cleaner(cfg, prs=prs)
        self.assertEqual(code, 0, lines)
        self.assertEqual(reads, [fx.REPO] * 3)                  # the plan, then the last check of each of the two

    def test_a_deinitialised_submodule_in_a_worktree_keeps_it(self):
        tree = self.finished()
        self.origin('acme/sub')
        self.git(tree, 'submodule', 'add', '-q', 'https://github.com/acme/sub.git', 'sub')
        self.git(tree, 'commit', '-q', '-m', 'add sub')
        self.push(tree)
        self.merged[0]['headRefOid'] = self.head(tree)
        lost = self.commit(os.path.join(tree, 'sub'), 'only-here.txt')
        self.git(tree, 'submodule', 'deinit', '-q', '-f', 'sub')
        self.assertEqual(os.listdir(os.path.join(tree, 'sub')), [])
        self.assertKept(self.planned(), tree, 'git: unpushed commits', lost[:10])
        modules = os.path.join(self.git_dir(tree), 'modules', 'sub')
        self.git(modules, 'push', '-q', 'origin', f'{lost}:refs/heads/kept')
        self.assertDeletes(self.planned(), tree)


class Used(Case):
    """The refusal "used under N h ago", with the real reader: files, the git files a command writes, and the
    times in the HEAD reflog. Commits are made with a committer time three days back, so their reflog lines are old."""

    def setUp(self):
        super().setUp()
        real = mock.patch.object(self.c.rules, 'last_used', self.real_last_used)
        real.start()
        self.addCleanup(real.stop)
        os.environ['GIT_COMMITTER_DATE'] = f'@{int(self.now - 3 * fx.DAY)} +0000'

    def idle(self, tree, days=3):
        """Nothing in the tree or its own git files changed for `days` days."""
        self.age(tree, days)
        git_dir = self.git_dir(tree)
        for name in self.c.rules.USE_MARKS + ('logs/HEAD',):
            if os.path.exists(os.path.join(git_dir, name)):
                self.age(os.path.join(git_dir, name), days)
        return tree

    def test_a_worktree_used_in_the_last_day_is_kept(self):
        tree = self.finished()
        self.assertKept(self.planned(), tree, 'used under 24 h ago')
        self.idle(tree)
        self.assertDeletes(self.planned(), tree)
        self.idle(tree, days=1.5)
        plan = self.plan(self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO}], 'usedHours': 48}))
        self.assertKept(plan, tree, 'used under 48 h ago')
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(worktrees={'usedHours': 23})

    def test_each_sign_of_use_keeps_it(self):
        tree = self.finished()
        git_dir = self.git_dir(tree)
        head = self.head(tree)
        fresh_line = f'{head} {head} test <test@example.invalid> {int(self.now - 3600)} +0000\tcheckout: moving\n'
        signs = {'a file in it': lambda: os.utime(os.path.join(tree, 'README.md')),
                 'its HEAD reflog': lambda: self.file(os.path.join(git_dir, 'logs', 'HEAD'), fresh_line) and
                 self.age(os.path.join(git_dir, 'logs', 'HEAD'), 3)}
        for name in self.c.rules.USE_MARKS:
            signs[f'git {name}'] = lambda name=name: (self.file(os.path.join(git_dir, name), head + '\n') if not
                                                      os.path.exists(os.path.join(git_dir, name)) else None,
                                                      os.utime(os.path.join(git_dir, name)))
        for what, use in signs.items():
            with self.subTest(sign=what):
                self.idle(tree)
                self.assertDeletes(self.planned(), tree)
                use()
                self.assertKept(self.planned(), tree, 'used under 24 h ago', what)
                if what == 'its HEAD reflog':     # the line stays; take it away again for the next sign
                    self.git(tree, 'reflog', 'expire', '--expire=now', '--all')

    def test_a_rewritten_reflog_file_is_not_use(self):
        tree = self.idle(self.finished())
        os.utime(os.path.join(self.git_dir(tree), 'logs', 'HEAD'))     # `git gc` rewrote it; its lines are old
        self.assertDeletes(self.planned(), tree)

    def test_a_reflog_line_it_cannot_read_keeps_it(self):
        tree = self.finished()
        with open(os.path.join(self.git_dir(tree), 'logs', 'HEAD'), 'a') as f:
            f.write('not a reflog line\n')
        self.idle(tree)
        self.assertKept(self.planned(), tree, 'could not read', 'reflog')

    def test_a_clone_used_in_the_last_day_is_kept(self):
        clone = self.clone('solo')
        self.git(clone, 'checkout', '-q', '-b', 'solo-work')
        self.commit(clone)
        self.push(clone)
        self.pr(clone, 20, 48)
        self.assertKept(self.planned(), clone, 'used under 24 h ago')
        self.idle(clone)
        self.assertDeletes(self.planned(), clone)
        os.utime(os.path.join(clone, 'README.md'))
        self.assertKept(self.planned(), clone, 'used under 24 h ago', 'a file in it')


class Branches(Case):
    def test_only_listed_branches_are_removed(self):
        clone = self.clone('base')
        trees = {}
        for name, branch in (('a', 'work/a'), ('b', 'fix-b'), ('c', 'work/nested/c')):
            tree = trees[branch] = self.worktree(clone, name, branch)
            self.commit(tree)
            self.push(tree)
            self.pr(tree, len(trees), 48)
        cfg = self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'branches': ['work/*']}]})
        plan = self.plan(cfg)
        self.assertDeletes(plan, trees['work/a'])
        self.assertDeletes(plan, trees['work/nested/c'])      # * crosses /, as in a shell glob of a branch name
        self.assertKept(plan, trees['fix-b'], 'branch not listed', 'work/*')
        plan = self.planned()                                 # no list: any branch
        self.assertDeletes(plan, trees['fix-b'])
        for bad in ([''], ['ok', 3], 'work/*'):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'branches': bad}]})


class PushedToDefault(Case):
    """`pushedToDefault` (#855): a repository whose work also lands on its default branch by a push, with no pull
    request. A worktree whose branch no pull request has is finished when GitHub's default branch holds its HEAD right
    now; every other refusal still holds."""

    def pushed_cfg(self, on=True):
        repo = {'root': self.trees, 'github': fx.REPO}
        if on is not None:
            repo['pushedToDefault'] = on
        return self.cfg(worktrees={'repos': [repo]})

    def pushed(self, name='fix-1'):
        """A worktree whose one commit was pushed straight to main: no pull request has its branch."""
        clone = self.path('trees', 'base') if os.path.isdir(self.path('trees', 'base')) else self.clone('base')
        tree = self.worktree(clone, name)
        self.commit(tree)
        self.git(tree, 'push', '-q', 'origin', 'HEAD:main')
        return tree

    def test_a_worktree_pushed_to_the_default_branch_goes_with_the_key(self):
        tree = self.pushed()
        self.assertKept(self.plan(self.pushed_cfg(on=None)), tree, 'no merged PR')     # off by default
        self.assertKept(self.plan(self.pushed_cfg(on=False)), tree, 'no merged PR')
        cfg = self.pushed_cfg()
        item = self.assertDeletes(self.plan(cfg), tree, 'worktrees')
        self.assertIn('its HEAD is in main on GitHub', item.why)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(tree))
        self.assertEqual(self.git(self.path('trees', 'base'), 'rev-parse', '--verify', 'refs/heads/fix-1'),
                         self.git(self.origin(), 'rev-parse', 'main'))
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'pushedToDefault': 'yes'}]})

    def test_a_head_the_default_branch_does_not_hold_keeps_it(self):
        tree = self.pushed()
        self.commit(tree, 'later.txt')                          # a commit main on GitHub does not have
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'not in the default branch', 'is not in main on GitHub')
        self.push(tree)                                         # on GitHub, but under its own branch only
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'not in the default branch', 'is not in main on GitHub')

    def test_githubs_default_branch_is_read_live_and_must_be_here(self):
        """The clone's origin/main may be stale: GitHub's main right now decides, and a commit of it this folder does
        not have cannot be compared, so it keeps the worktree until a fetch brings it."""
        tree = self.pushed()
        other = self.clone('other', into=self.mkdir('elsewhere'))
        self.commit(other, 'theirs.txt')
        self.git(other, 'push', '-q', 'origin', 'main')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'not in the default branch', '(git fetch)')
        self.git(tree, 'fetch', '-q', 'origin')
        self.assertDeletes(self.plan(self.pushed_cfg()), tree)
        self.git(other, 'push', '-q', '--force', 'origin', 'HEAD~2:main')   # main moved back past it on GitHub
        self.assertEqual(self.git(tree, 'rev-parse', 'origin/main'), self.head(other))   # the stale ref still holds it
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'not in the default branch', 'is not in main on GitHub')

    def ahead_elsewhere(self, where):
        """A worktree whose HEAD only `where` (a bare repository) holds in its main, GitHub's main does not."""
        clone = self.clone('base')
        tree = self.worktree(clone, 'fix-1')
        self.commit(tree)
        self.git(tree, 'push', '-q', where, 'HEAD:main')
        self.git(tree, 'fetch', '-q', where)
        self.assertNotEqual(self.git(self.origin(), 'rev-parse', 'main'), self.head(tree))
        return clone, tree

    def mirror(self):
        mirror = self.path('mirror.git')
        self.git(self.dir, 'clone', '-q', '--bare', self.origin(), mirror)
        return mirror

    def test_an_insteadof_to_a_mirror_here_keeps_it(self):
        """origin says github.com, but url.<base>.insteadOf makes `ls-remote` ask a folder on this machine."""
        mirror = self.mirror()
        clone, tree = self.ahead_elsewhere(mirror)
        self.git(clone, 'config', f'url.{mirror}.insteadOf', f'https://github.com/{fx.REPO}.git')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'origin on this machine', mirror)
        code, lines = self.run_cleaner(self.pushed_cfg())
        self.assertTrue(os.path.isdir(tree), lines)

    def test_a_mirror_here_as_the_first_origin_url_keeps_it(self):
        """Two origin URLs: `ls-remote` asks the first (a folder here), the folder is matched by the last."""
        mirror = self.mirror()
        clone, tree = self.ahead_elsewhere(mirror)
        self.git(clone, 'config', '--replace-all', 'remote.origin.url', mirror)
        self.git(clone, 'config', '--add', 'remote.origin.url', f'https://github.com/{fx.REPO}.git')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'origin on this machine', mirror)
        code, lines = self.run_cleaner(self.pushed_cfg())
        self.assertTrue(os.path.isdir(tree), lines)

    def test_a_fork_as_the_first_origin_url_keeps_it(self):
        """Two origin URLs, both on GitHub: `ls-remote` asks the first, a fork whose main holds HEAD."""
        # A fork shares the repository's history. A separately seeded repository would only share it when both
        # seed commits land in the same second (same hash), so the push below failed now and then.
        fork = self.path('gh', 'someone/widget.git')
        os.makedirs(os.path.dirname(fork), exist_ok=True)
        self.git(self.dir, 'clone', '-q', '--bare', self.origin(), fork)
        clone, tree = self.ahead_elsewhere(fork)
        self.git(clone, 'config', '--replace-all', 'remote.origin.url', 'https://github.com/someone/widget.git')
        self.git(clone, 'config', '--add', 'remote.origin.url', f'https://github.com/{fx.REPO}.git')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'origin not this repository', 'someone/widget')
        code, lines = self.run_cleaner(self.pushed_cfg())
        self.assertTrue(os.path.isdir(tree), lines)
        # The same fork reached by an insteadOf rule: the URL as written is this repository's, the one used is not.
        self.git(clone, 'config', '--unset-all', 'remote.origin.url')
        self.git(clone, 'config', 'remote.origin.url', f'https://github.com/{fx.REPO}.git')
        self.git(clone, 'config', f'url.ssh://github.invalid{fork}.insteadOf', f'https://github.com/{fx.REPO}.git')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'origin not this repository', 'someone/widget')

    def other_host_mirror(self):
        """A bare copy at a path ending in this repository's owner/name, as on another host (a mirror, a proxy)."""
        mirror = self.path('gitlab', *fx.REPO.split('/')[:-1], fx.REPO.split('/')[-1] + '.git')
        os.makedirs(os.path.dirname(mirror))
        self.git(self.dir, 'clone', '-q', '--bare', self.origin(), mirror)
        return mirror

    def test_an_insteadof_to_another_host_keeps_it(self):
        """#1381 r2 lenses: a URL as used on another host whose path ends in owner/name is not GitHub's answer."""
        mirror = self.other_host_mirror()
        clone, tree = self.ahead_elsewhere(mirror)
        for used in (f'ssh://gitlab.example.com{mirror}', f'git@gitlab.example.com:{mirror}'):
            with self.subTest(used=used):
                self.git(clone, 'config', f'url.{used}.insteadOf', f'https://github.com/{fx.REPO}.git')
                self.assertKept(self.plan(self.pushed_cfg()), tree, 'origin not this repository', 'gitlab.example.com')
                self.git(clone, 'config', '--remove-section', f'url.{used}')

    def test_only_githubs_own_host_and_path_count(self):
        """Every URL git uses for the fetch must be github.com/<owner>/<name>: no other host (gist, GitLab), no
        remote helper scheme, no proxy path that only ends in owner/name. The stub reaches none of these hosts, so the
        default branch (asked of the same URL first) is given: the URL check alone must keep it."""
        clone, tree = self.ahead_elsewhere(self.other_host_mirror())
        given = mock.patch.object(self.c.rules, 'default_branch', return_value='main')
        given.start()
        self.addCleanup(given.stop)
        for used in ('https://gist.github.com/acme/widget', 'https://gitlab.com/acme/widget.git',
                     'persistent-https://github.com/acme/widget', 'git@gitlab.example.com:acme/widget.git',
                     'ssh://proxy.example/github.com/acme/widget.git', 'https://github.com/mirror/acme/widget.git',
                     'https://github.com.evil.example/acme/widget', 'http://github.com/acme/widget'):
            with self.subTest(used=used):
                self.git(clone, 'config', f'url.{used}.insteadOf', f'https://github.com/{fx.REPO}.git')
                self.assertKept(self.plan(self.pushed_cfg()), tree, 'origin not this repository', used)
                self.git(clone, 'config', '--remove-section', f'url.{used}')

    def test_githubs_url_forms(self):
        on = self.c.rules.on_github
        for url in ('https://github.com/acme/widget.git', 'https://GitHub.com/Acme/Widget', 'git@github.com:acme/widget.git',
                    'ssh://git@github.com/acme/widget.git/', 'https://token@github.com/acme/widget'):
            with self.subTest(url=url):
                self.assertTrue(on(url, fx.REPO))
        for url in ('https://gist.github.com/acme/widget', 'git@gist.github.com:acme/widget.git',
                    'persistent-https://github.com/acme/widget', 'ssh://proxy.example/github.com/acme/widget.git',
                    'git@github.com:x/acme/widget.git', 'https://github.com/someone/widget', 'https://github.com:8443/acme/widget',
                    'ssh://git@ssh.github.com:443/acme/widget.git', 'https://github.com/acme/widget.git.git',
                    'https://github.com/acme/widget?x', f'ssh://github.invalid{self.dir}/gh/someone/widget.git',
                    'ssh://github.invalid/acme/widget.git', 'file:///github.com/acme/widget'):
            with self.subTest(url=url):
                self.assertFalse(on(url, fx.REPO))
        # The test hook: the fixture's root stands for https://github.com/ only while a test sets it.
        self.assertTrue(on(f'ssh://github.invalid{self.dir}/gh/acme/widget.git', fx.REPO))
        self.c.rules.TEST_GITHUB_ROOT = None
        self.assertFalse(on(f'ssh://github.invalid{self.dir}/gh/acme/widget.git', fx.REPO))

    def test_a_branch_made_at_a_merged_pull_requests_head_still_needs_one_named_like_it(self):
        """#1381 r2 lenses: main's tip rule lets a branch with no commits of its own on when its tip is the head of
        any merged pull request outside the (stale) local base; `pushedToDefault` must not finish such a branch."""
        clone = self.clone('base')
        t1 = self.worktree(clone, 'fix-1')
        head = self.commit(t1)
        self.push(t1)
        self.pr(t1, 5)                                     # merged, head H, branch fix-1
        self.git(t1, 'push', '-q', 'origin', 'HEAD:main')  # GitHub's main holds H
        self.git(clone, 'update-ref', 'refs/remotes/origin/main', self.git(clone, 'rev-parse', 'main'))  # stale here
        t2 = os.path.join(self.trees, 'fix-2')
        self.git(clone, 'worktree', 'add', '-q', '-b', 'fix-2', t2, head)
        self.assertKept(self.plan(self.pushed_cfg(on=False)), t2, 'no merged PR')
        self.assertKept(self.plan(self.pushed_cfg()), t2, 'no commits of its own')

    def test_every_other_refusal_still_holds(self):
        tree = self.pushed()
        self.file(os.path.join(tree, 'notes.txt'), 'not committed\n')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'uncommitted or untracked')
        os.remove(os.path.join(tree, 'notes.txt'))
        self.pr(tree, 8, state='open')
        self.assertKept(self.plan(self.pushed_cfg()), tree, 'open PR', '#8')
        self.open.clear()
        made = self.worktree(self.path('trees', 'base'), 'fix-2')             # only made: no work of its own
        self.assertKept(self.plan(self.pushed_cfg()), made, 'no commits of its own')
        self.assertDeletes(self.plan(self.pushed_cfg()), tree)


class MergedBranches(Case):
    """`mergedBranches` (#519): a local branch of a clone in the root, named by a `branches` pattern, whose pull
    request merged and whose worktree is gone already. It goes only when its tip is in the merged pull request's head
    or in GitHub's default branch, and every commit it and its reflog name is on GitHub right now."""

    def branch_cfg(self, branches=('work/*',), on=True):
        repo = {'root': self.trees, 'github': fx.REPO, 'branches': list(branches)}
        if on is not None:
            repo['mergedBranches'] = on
        return self.cfg(worktrees={'repos': [repo]})

    def base(self):
        return self.path('trees', 'base') if os.path.isdir(self.path('trees', 'base')) else self.clone('base')

    def merged_branch(self, name='work/a', number=7, hours=48, then=None, clone=None):
        """A branch of trees/base (or `clone`), pushed, whose pull request merged `hours` ago; its worktree (outside
        the root) was removed, as a run removes it. `then(tree)` runs before that."""
        clone = clone or self.base()
        tree = self.worktree(clone, name.replace('/', '-'), name, into=self.mkdir('elsewhere'))
        self.commit(tree)
        self.push(tree)
        self.pr(tree, number, hours)
        if then is not None:
            then(tree)
        self.git(clone, 'worktree', 'remove', '--force', tree)
        return clone

    def branches(self, clone):
        return sorted(self.git(clone, 'for-each-ref', '--format=%(refname:short)', 'refs/heads').split())

    def label(self, clone, name):
        return f'branch {name} in {clone}'

    def branch_items(self, plan):
        return [(i.path, i.branch) for i in plan.items if i.kind == 'branch']

    def test_a_merged_branch_with_no_worktree_is_deleted_and_a_second_run_finds_nothing(self):
        clone = self.merged_branch()
        self.git(clone, 'branch', 'other')                          # no pattern names it: never looked at
        cfg = self.branch_cfg()
        plan = self.plan(cfg)
        self.assertEqual(self.branch_items(plan), [(clone, 'work/a')])
        self.assertEqual([k.code for k in plan.kept if k.path == clone], ['branch not listed'])   # the clone stays (main)
        self.assertEqual([k.path for k in plan.kept if k.path.startswith('branch ')], [])
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertIn(f'deleted {self.label(clone, "work/a")} (0 B, worktrees: #7 merged 2 days ago', '\n'.join(lines))
        self.assertIn('  worktrees: deleted 1 branch (0 B)', lines)
        self.assertEqual(self.branches(clone), ['main', 'other'])
        self.assertFalse(os.path.lexists(os.path.join(clone, '.git', 'logs', 'refs', 'heads', 'work', 'a')))
        self.assertNotIn('branch.work/a.', self.git(clone, 'config', '--local', '--list'))     # its upstream too
        code, lines = self.run_cleaner(cfg)                         # runs again: nothing left to do
        self.assertEqual(code, 0, lines)
        self.assertEqual([line for line in lines if line.startswith('deleted ')], [])
        self.assertEqual(self.branches(clone), ['main', 'other'])

    def test_without_the_key_no_branch_is_looked_at(self):
        """An older machine file (no mergedBranches) deletes no branch after an update; the key needs patterns."""
        clone = self.merged_branch()
        for cfg in (self.branch_cfg(on=None), self.branch_cfg(on=False), self.repo_cfg()):
            plan = self.plan(cfg)
            self.assertEqual(self.branch_items(plan), [])
            self.assertEqual([k.path for k in plan.kept if k.path.startswith('branch ')], [])
            self.assertEqual(self.run_cleaner(cfg)[0], 0)
            self.assertIn('work/a', self.branches(clone))
        for bad in ({'branches': [], 'on': True}, {'on': 'yes'}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.branch_cfg(bad.get('branches', ('work/*',)), bad['on'])
        with self.assertRaises(machine_file.MachineFileError):
            self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'mergedBranches': True}]})

    def test_named_clones_outside_the_root_lose_merged_branches_and_stay(self):
        """clones: the main clone the worktrees hang off is not in the root; its merged branches go on the
        same checks (what `skyrpg prune-worktrees` did for work/* branches), and the clone itself is never judged."""
        main = self.clone('main-clone', into=self.mkdir('projects'))
        self.merged_branch(clone=main)
        self.git(main, 'branch', 'work/open')
        self.pr(main, 8, state='open', branch='work/open', oid=self.head(main))
        cfg = self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'branches': ['work/*'],
                                             'mergedBranches': True, 'clones': [main]}]})
        plan = self.plan(cfg)
        self.assertEqual(self.branch_items(plan), [(main, 'work/a')])
        self.assertKept(plan, self.label(main, 'work/open'), 'open PR')
        folder = [x for x in plan.items if x.path == main and x.kind != 'branch'] + [k for k in plan.kept if k.path == main]
        self.assertEqual(folder, [])                                    # the folder is no candidate, only its branches
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.branches(main), ['main', 'work/open'])
        self.assertTrue(os.path.isfile(os.path.join(main, 'README.md')))
        code, lines = self.run_cleaner(cfg)                         # runs again: nothing left to do
        self.assertEqual((code, [line for line in lines if line.startswith('deleted ')]), (0, []))
        # Without the key no branch of it is looked at.
        self.merged_branch('work/b', 9, clone=main)
        self.assertEqual(self.branch_items(self.plan(self.branch_cfg())), [])
        # Gone, not a clone, another repository's, or reached through a link: said, and nothing deleted.
        link = os.path.join(self.mkdir('links'), 'main')
        os.symlink(main, link)
        other = self.clone('other', repo='someone/other', into=self.mkdir('projects2'))
        for path, code in ((self.path('nothing'), 'not a clone'), (self.mkdir('plain'), 'not a clone'),
                           (other, 'another repository'), (link, 'symbolic link')):
            with self.subTest(path=path):
                cfg = self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'branches': ['work/*'],
                                                     'mergedBranches': True, 'clones': [path]}]})
                plan = self.plan(cfg)
                self.assertEqual(self.branch_items(plan), [])
                self.assertEqual({k.code for k in plan.kept if k.path.startswith('branch')}, {code})
        self.assertIn('work/b', self.branches(main))
        with self.assertRaises(machine_file.MachineFileError):      # the key needs mergedBranches
            self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'branches': ['work/*'],
                                           'clones': [main]}]})

    def test_a_branch_checked_out_in_a_worktree_goes_in_a_later_run_than_it(self):
        tree = self.finished('fix-1')
        clone = self.path('trees', 'base')
        cfg = self.branch_cfg(['fix-*'])
        plan = self.plan(cfg)
        self.assertDeletes(plan, tree)
        self.assertEqual(self.branch_items(plan), [])               # the worktree's: not listed as a branch
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertFalse(os.path.exists(tree))
        self.assertIn('fix-1', self.branches(clone))                # git worktree remove leaves the branch
        self.assertEqual(self.branch_items(self.plan(cfg)), [(clone, 'fix-1')])
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertEqual(self.branches(clone), ['main'])

    def test_a_branch_a_worktree_rebases_or_bisects_is_not_a_candidate(self):
        clone = self.merged_branch()
        other = self.worktree(clone, 'other', 'side', into=self.mkdir('elsewhere'))
        git_dir = self.git_dir(other)
        for name in ('rebase-merge/head-name', 'rebase-apply/head-name', 'BISECT_START'):
            with self.subTest(name=name):
                self.file(os.path.join(git_dir, name), 'refs/heads/work/a\n' if 'rebase' in name else 'work/a\n')
                self.assertEqual(self.branch_items(self.plan(self.branch_cfg())), [])
                os.unlink(os.path.join(git_dir, name))
        self.assertEqual(self.branch_items(self.plan(self.branch_cfg())), [(clone, 'work/a')])

    def test_each_reason_keeps_the_branch(self):
        clone = self.merged_branch('work/done', number=1)
        self.merged_branch('work/open', number=2)
        self.pr(clone, 3, state='open', branch='work/open', oid=self.git(clone, 'rev-parse', 'work/open'))
        self.merged_branch('work/fresh', number=4, hours=2)
        self.merged_branch('work/fork', number=5)
        self.merged[-1]['isCrossRepository'] = True
        self.merged_branch('work/lower', number=6)
        self.pr(clone, 8, branch='work/upper', base='work/lower', oid=self.git(clone, 'rev-parse', 'work/lower'))
        self.merged_branch('work/later', number=9, then=lambda tree: self.commit(tree, 'later.txt'))

        def reset_away(tree):
            lost = self.commit(tree, 'lost.txt')                    # never pushed, then reset away: only in its reflog
            self.git(tree, 'reset', '-q', '--hard', 'HEAD~1')
            self.assertNotIn(lost, self.git(tree, 'ls-remote', 'origin'))
        self.merged_branch('work/reflog', number=10, then=reset_away)
        self.git(clone, 'branch', 'work/none')                      # no pull request
        plan = self.plan(self.branch_cfg())
        self.assertEqual(self.branch_items(plan), [(clone, 'work/done')])
        self.assertKept(plan, self.label(clone, 'work/open'), 'open PR', '#3')
        self.assertKept(plan, self.label(clone, 'work/fresh'), 'merged under 24 h ago', '#4')
        self.assertKept(plan, self.label(clone, 'work/fork'), 'no merged PR')
        self.assertKept(plan, self.label(clone, 'work/lower'), 'base branch', '#8')
        self.assertKept(plan, self.label(clone, 'work/later'), 'commits not in the merged PR', '#9')
        self.assertKept(plan, self.label(clone, 'work/reflog'), 'commits GitHub does not have', 'reflog')
        self.assertKept(plan, self.label(clone, 'work/none'), 'no merged PR')
        self.git(clone, 'checkout', '-q', '-b', 'local')               # main checked out nowhere
        self.assertKept(self.plan(self.branch_cfg(['*'])), self.label(clone, 'main'), 'base branch', 'default branch')

    def test_a_tip_in_githubs_default_branch_may_go(self):
        """Squash or rebase merges: the pull request's head is a commit this clone never had, but GitHub's default
        branch holds the tip right now."""
        clone = self.merged_branch('work/sq', then=lambda tree: self.git(tree, 'push', '-q', 'origin', 'HEAD:main'))
        self.merged[-1]['headRefOid'] = fx.HEX[:40]
        plan = self.plan(self.branch_cfg())
        item = [i for i in plan.items if i.kind == 'branch'][0]
        self.assertIn('main on GitHub', item.why)
        self.git(self.origin(), 'update-ref', 'refs/heads/main', self.git(clone, 'rev-parse', 'work/sq~1'))
        self.assertKept(self.plan(self.branch_cfg()), self.label(clone, 'work/sq'), 'commits not in the merged PR')

    def test_a_branch_used_in_the_last_day_is_kept(self):
        clone = self.merged_branch()
        with mock.patch.object(self.c.rules, 'branch_used', self.real_branch_used):
            self.assertKept(self.plan(self.branch_cfg()), self.label(clone, 'work/a'), 'used under 24 h ago', 'h ago')
            log = os.path.join(clone, '.git', 'logs', 'refs', 'heads', 'work', 'a')
            with open(log) as f:
                text = re.sub(r'> \d+ ([+-]\d{4})', lambda m: f'> {int(self.now - 2 * fx.DAY)} {m.group(1)}', f.read())
            self.file(log, text, days=2)
            self.age(os.path.join(clone, '.git', 'refs', 'heads', 'work', 'a'), 2)
            self.assertEqual(self.branch_items(self.plan(self.branch_cfg())), [(clone, 'work/a')])

    def test_the_clone_says_what_keeps_all_its_branches(self):
        clone = self.merged_branch()
        self.file(os.path.join(clone, 'KEEP'), 'my notes\n')
        self.assertKept(self.plan(self.branch_cfg()), self.label(clone, 'work/a'), 'KEEP file', 'my notes')
        os.unlink(os.path.join(clone, 'KEEP'))
        here = self.path('gh', *fx.REPO.split('/')) + '.git'
        self.git(clone, 'config', f'url.{here}.insteadOf', f'https://github.com/{fx.REPO}.git')
        self.assertKept(self.plan(self.branch_cfg()), self.label(clone, 'work/a'), 'origin on this machine', here)
        self.git(clone, 'config', '--unset', f'url.{here}.insteadOf')

        def down(repo):
            raise self.c.facts.Unreadable('GitHub (gh pr list: could not connect)')
        self.assertKept(self.plan(self.branch_cfg(), prs=down), f'branches in {clone}', 'could not read', 'GitHub')
        code, lines = self.run_cleaner(self.branch_cfg(), prs=down)
        self.assertEqual(code, 1, lines)
        self.assertIn('work/a', self.branches(clone))

    def test_the_last_check_reads_the_branch_again_and_git_deletes_only_what_it_judged(self):
        clone = self.merged_branch()
        scratch = self.worktree(clone, 'w', 'scratch', into=self.mkdir('w2'))
        self.commit(scratch, 'new.txt')
        self.push(scratch)                                          # on GitHub, but in no merged pull request
        cfg = self.branch_cfg()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.assertEqual(self.branch_items(plan), [(clone, 'work/a')])
        main = self.git(clone, 'rev-parse', 'main')
        self.git(clone, 'branch', '-f', 'work/a', self.head(scratch))
        failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual([line.split()[0] for line in lines], ['REFUSED'], lines)
        self.assertIn('commits not in the merged PR', lines[0])
        self.assertIn('work/a', self.branches(clone))
        # Moved after the last check: git compares the branch with the commit that check judged, and removes nothing.
        self.git(clone, 'branch', '-f', 'work/a', self.merged[0]['headRefOid'])
        plan = self.c.rules.plan(cfg, facts)
        with self.swap_after_the_last_check(clone, lambda path: self.git(path, 'branch', '-f', 'work/a', main)):
            failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual(failed, 1, lines)
        self.assertEqual([line.split()[0] for line in lines], ['FAILED'], lines)
        self.assertIn('nothing removed', lines[0])
        self.assertEqual(self.git(clone, 'rev-parse', 'work/a'), main)
        self.assertFalse(os.path.exists(cfg.journal_file))          # one git step: nothing half gone

    def test_the_log_line_names_the_commit_so_one_line_undoes_it(self):
        """#524: `(was <oid>)`, as `git branch -d` says it, and the commit the last check judged, not the plan's."""
        clone = self.merged_branch()
        cfg = self.branch_cfg()
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        main = self.git(clone, 'rev-parse', 'main')
        self.git(clone, 'branch', '-f', 'work/a', main)             # moved, and may still go: main is on GitHub
        failed, lines = self.delete_all(cfg, facts, plan.items)
        self.assertEqual(failed, 0, lines)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith(f'deleted {self.label(clone, "work/a")} (0 B, worktrees: '), lines)
        self.assertTrue(lines[0].endswith(f'(was {main}))'), lines)
        with open(cfg.log_file) as f:
            logged = [line for line in f.read().splitlines() if 'deleting branch work/a' in line]
        self.assertEqual(len(logged), 1, logged)
        self.assertTrue(logged[0].endswith(f'(was {main}))'), logged)
        self.git(clone, 'branch', 'work/a', main)                   # the undo the line gives
        self.assertIn('work/a', self.branches(clone))

    def test_the_config_section_goes_only_while_it_is_the_deleted_branchs(self):
        """#524: between `update-ref -d` and removing `branch.<b>.*`, a new branch of that name (or a new section)
        may appear: then the section is the new branch's, and stays."""
        clone = self.merged_branch('work/a', 7)
        self.merged_branch('work/b', 8)
        self.assertIn('branch.work/a.remote=origin', self.git(clone, 'config', '--local', '--list'))
        real = self.c.facts._git

        def racing(cwd, args, bare, stdin):
            done = real(cwd, args, bare, stdin)
            if args[0] == 'update-ref' and args[3] == 'refs/heads/work/a':
                self.git(clone, 'branch', '--no-track', 'work/a', 'main')             # a branch of that name again
            if args[0] == 'update-ref' and args[3] == 'refs/heads/work/b':
                self.git(clone, 'config', 'branch.work/b.description', 'mine')         # the section changed
            return done
        with mock.patch.object(self.c.facts, '_git', racing):
            code, lines = self.run_cleaner(self.branch_cfg())
        self.assertEqual(code, 0, lines)
        config = self.git(clone, 'config', '--local', '--list')
        self.assertIn('branch.work/a.remote=origin', config)
        self.assertIn('branch.work/b.description=mine', config)
        self.assertEqual(self.branches(clone), ['main', 'work/a'])

    def test_a_branch_another_name_points_at_is_kept(self):
        """#524: `refs/heads/work/alias -> refs/heads/work/a` (git symbolic-ref) would point at nothing."""
        clone = self.merged_branch()
        self.git(clone, 'symbolic-ref', 'refs/heads/work/alias', 'refs/heads/work/a')
        cfg = self.branch_cfg()
        self.assertKept(self.plan(cfg), self.label(clone, 'work/a'), 'symbolic ref names it', 'refs/heads/work/alias')
        self.assertNotCandidate(self.plan(cfg), self.label(clone, 'work/alias'))     # no branch of its own
        self.git(clone, 'symbolic-ref', '--delete', 'refs/heads/work/alias')
        self.assertEqual(self.branch_items(self.plan(cfg)), [(clone, 'work/a')])

    def test_two_repositories_in_one_folder(self):
        """#524: the last check asks the repository whose clone it is, not the first one listed for the folder."""
        clone = self.merged_branch()
        other = {'root': self.trees, 'github': 'someone/other', 'branches': ['work/*'], 'mergedBranches': True}
        mine = {'root': self.trees, 'github': fx.REPO, 'branches': ['work/*'], 'mergedBranches': True}
        code, lines = self.run_cleaner(self.cfg(worktrees={'repos': [other, mine]}))
        self.assertEqual(code, 0, lines)
        self.assertNotIn('work/a', self.branches(clone))

    def test_a_delete_stopped_half_way_leaves_nothing_to_judge(self):
        """Killed after git removed the branch and before its reflog or config section went: the next run sees no
        branch, judges nothing and exits 0. The reflog left behind still counts for the clone (git log --reflog)."""
        clone = self.merged_branch()
        log = os.path.join(clone, '.git', 'logs', 'refs', 'heads', 'work', 'a')
        with open(log) as f:
            text = f.read()
        self.git(clone, 'update-ref', '-d', 'refs/heads/work/a')
        self.file(log, text)
        self.git(clone, 'config', 'branch.work/a.remote', 'origin')
        code, lines = self.run_cleaner(self.branch_cfg())
        self.assertEqual(code, 0, lines)
        self.assertEqual([line for line in lines if 'work/a' in line], [])
        self.assertTrue(os.path.isfile(log))

    def test_a_half_deleted_clone_has_no_branch_judged(self):
        clone = self.merged_branch()
        cfg = self.branch_cfg()
        os.makedirs(os.path.dirname(cfg.journal_file), exist_ok=True)
        self.c.engine.write_journal(cfg, [{'kind': 'clone', 'path': clone, 'rule': 'worktrees', 'at': '2026-01-02T03:04:05Z'}])
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 1, lines)
        self.assertIn('work/a', self.branches(clone))
        self.assertEqual([line for line in lines if line.startswith(('deleted ', 'would delete '))], [])


class OtherClones(Case):
    """`clones`: the clone the worktrees in root were made from is outside root. `git worktree remove` leaves each
    worktree's branch there; with the clone named in `clones` a later run deletes it on the merged-branch checks. The
    clone itself is never a candidate."""

    def main_clone(self):
        return self.clone('app', into=self.mkdir('projects'))

    def clones_cfg(self, clones, merged=True):
        repo = {'root': self.trees, 'github': fx.REPO, 'branches': ['work/*'], 'mergedBranches': merged, 'clones': clones}
        return self.cfg(worktrees={'repos': [repo]})

    def branches(self, clone):
        return sorted(self.git(clone, 'for-each-ref', '--format=%(refname:short)', 'refs/heads').split())

    def branch_items(self, plan):
        return [(i.path, i.branch) for i in plan.items if i.kind == 'branch']

    def test_the_worktree_goes_then_its_branch_in_the_named_clone_and_the_clone_stays(self):
        clone = self.main_clone()
        tree = self.worktree(clone, 'work-a', 'work/a')                 # in root, made from the clone outside it
        self.commit(tree)
        self.push(tree)
        self.pr(tree, 7, 48)
        without = self.cfg(worktrees={'repos': [{'root': self.trees, 'github': fx.REPO, 'branches': ['work/*'],
                                                  'mergedBranches': True}]})
        cfg = self.clones_cfg([clone])
        plan = self.plan(cfg)
        self.assertDeletes(plan, tree, 'worktrees')
        self.assertEqual(self.branch_items(plan), [])                   # checked out in the worktree: its, for now
        self.assertNotCandidate(plan, clone)
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(tree))
        self.assertIn('work/a', self.branches(clone))
        self.assertEqual(self.branch_items(self.plan(without)), [])     # without the key: never looked at
        self.assertEqual(self.branch_items(self.plan(cfg)), [(clone, 'work/a')])
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertIn(f'deleted branch work/a in {clone} (0 B, worktrees: #7 merged 2 days ago', '\n'.join(lines))
        self.assertEqual(self.branches(clone), ['main'])
        self.assertTrue(os.path.isfile(os.path.join(clone, 'README.md')))   # the clone stays whole
        code, lines = self.run_cleaner(cfg)                             # runs again: nothing left to do
        self.assertEqual(code, 0, lines)
        self.assertEqual([line for line in lines if line.startswith('deleted ')], [])
        self.assertTrue(os.path.isdir(os.path.join(clone, '.git')))

    def test_what_is_not_a_full_clone_of_the_repository_keeps_its_branches_unread(self):
        clone = self.main_clone()
        other = self.clone('other', repo='someone/other', into=self.mkdir('projects'))
        tree = self.worktree(clone, 'side', 'work/side', into=self.mkdir('elsewhere'))
        gone = self.path('projects', 'gone')
        plan = self.plan(self.clones_cfg([other, tree, gone, clone]))
        self.assertKept(plan, f'branches in {other}', 'another repository', 'someone/other')
        self.assertKept(plan, f'branches in {tree}', 'not a clone')
        self.assertKept(plan, f'branches in {gone}', 'not a clone')
        self.assertEqual([k.path for k in plan.kept if k.path == f'branches in {clone}'], [])
        self.assertEqual(self.run_cleaner(self.clones_cfg([other, tree, gone]))[0], 0)
        self.assertIn('work/side', self.branches(clone))

    def test_the_key_needs_merged_branches_and_a_folder_outside_root(self):
        clone = self.main_clone()
        for bad in ({'clones': [clone], 'merged': False}, {'clones': [self.path('trees', 'base')]},
                    {'clones': ['~/']}, {'clones': [self.home]}, {'clones': ['relative/path']}, {'clones': [3]}):
            with self.subTest(bad=bad), self.assertRaises(machine_file.MachineFileError):
                self.clones_cfg(bad['clones'], bad.get('merged', True))
        self.assertEqual(self.clones_cfg([clone, clone]).repos[0].clones, (clone,))
        self.assertEqual(self.clones_cfg([]).repos[0].clones, ())

    def test_the_last_check_needs_the_clone_still_named(self):
        clone = self.main_clone()
        tree = self.worktree(clone, 'work-a', 'work/a', into=self.mkdir('elsewhere'))
        self.commit(tree)
        self.push(tree)
        self.pr(tree, 7, 48)
        self.git(clone, 'worktree', 'remove', '--force', tree)
        cfg = self.clones_cfg([clone])
        facts = self.facts(cfg)
        plan = self.c.rules.plan(cfg, facts)
        self.assertEqual(self.branch_items(plan), [(clone, 'work/a')])
        later = self.clones_cfg([])
        failed, lines = self.delete_all(later, self.facts(later), plan.items)
        self.assertEqual([line.split()[0] for line in lines], ['REFUSED'], lines)
        self.assertIn('not a candidate', lines[0])
        self.assertIn('work/a', self.branches(clone))
        failed, lines = self.delete_all(cfg, facts, self.c.rules.plan(cfg, facts).items)
        self.assertEqual([line.split()[0] for line in lines], ['deleted'], lines)
        self.assertEqual(self.branches(clone), ['main'])

class Clones(Case):
    def finished_clone(self, name='base', number=20, hours=48):
        clone = self.clone(name)
        self.git(clone, 'checkout', '-q', '-b', f'{name}-work')
        self.commit(clone)
        self.push(clone)
        self.pr(clone, number, hours)
        return clone

    def test_a_finished_clone_is_removed(self):
        clone = self.finished_clone()
        self.installed_packages(clone)
        cfg = self.repo_cfg()
        item = self.assertDeletes(self.plan(cfg), clone, 'worktrees')
        self.assertEqual(item.kind, 'clone')
        code, lines = self.run_cleaner(cfg)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(clone))

    def test_a_closed_pull_request_whose_branch_github_deleted_finishes_the_clone(self):
        # #982: a pull request closed without a merge keeps its head on GitHub (refs/pull/N/head) after its branch is
        # deleted there, so that head counts as on GitHub: the clone holds nothing that is only here
        clone = self.clone('base')
        self.git(clone, 'checkout', '-q', '-b', 'base-work')
        self.commit(clone)
        self.push(clone)
        self.pr(clone, 20, state='closed')
        self.git(self.origin(), 'branch', '-q', '-D', 'base-work')
        self.github_commits(self.head(clone))
        item = self.assertDeletes(self.planned(), clone, 'worktrees')
        self.assertEqual(item.kind, 'clone')
        self.assertIn('#20 closed 2 days ago', item.why)

    def test_a_clone_goes_only_after_its_worktrees(self):
        clone = self.finished_clone()
        tree = self.finished(clone=clone)
        cfg = self.repo_cfg()
        plan = self.plan(cfg)
        self.assertDeletes(plan, tree)
        self.assertKept(plan, clone, 'worktrees hang off it', '1')
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertTrue(os.path.isdir(clone))
        self.assertFalse(os.path.exists(tree))
        self.assertDeletes(self.plan(cfg), clone)                # the next run: its worktrees are gone
        self.assertEqual(self.run_cleaner(cfg)[0], 0)
        self.assertFalse(os.path.exists(clone))

    def test_a_worktree_anywhere_keeps_the_clone(self):
        clone = self.finished_clone()
        self.worktree(clone, 'far-away', into=self.mkdir('elsewhere'))
        self.assertKept(self.planned(), clone, 'worktrees hang off it')

    def test_a_worktree_whose_folder_is_gone_does_not(self):
        clone = self.finished_clone()
        tree = self.finished(clone=clone)
        shutil.rmtree(tree)
        self.assertDeletes(self.planned(), clone)

    def test_the_same_checks_as_a_worktree(self):
        dirty, open_pr, no_pr = (self.finished_clone(n, number=i) for i, n in enumerate(('dirty', 'open', 'none')))
        self.file(os.path.join(dirty, 'new.txt'))
        self.pr(open_pr, 50, state='open')
        self.merged[:] = [row for row in self.merged if row['headRefName'] != 'none-work']
        on_main = self.clone('on-main')
        plan = self.planned()
        self.assertKept(plan, dirty, 'uncommitted or untracked')
        self.assertKept(plan, open_pr, 'open PR')
        self.assertKept(plan, no_pr, 'no merged PR')
        self.assertKept(plan, on_main, 'base branch')

    def test_a_clone_of_the_default_branch_is_kept(self):
        """A merged pull request whose head branch is main (from the same repository, into another branch) does not
        finish a clone of main, even when no pull request in the list merges into main."""
        on_main = self.clone('on-main')
        self.pr(on_main, 40, base='release')
        self.assertEqual(self.branch(on_main), 'main')
        self.assertKept(self.planned(), on_main, 'base branch', 'default branch')
        self.merged[0]['isCrossRepository'] = True                   # a fork's main
        self.assertKept(self.planned(), on_main, 'base branch')

    def test_only_githubs_own_head_names_the_default_branch(self):
        """`git ls-remote --symref origin HEAD` also prints every other symbolic ref whose name ends in /HEAD. When
        GitHub's own HEAD names no branch, such a ref does not stand in for it: the default branch is not known."""
        on_main = self.clone('on-main')
        self.pr(on_main, 40, base='release')
        bare = self.origin()
        self.git(bare, 'branch', 'side', 'main')
        self.git(bare, 'symbolic-ref', 'refs/heads/team/HEAD', 'refs/heads/side')
        self.assertKept(self.planned(), on_main, 'base branch', 'default branch')
        self.git(bare, 'update-ref', '--no-deref', 'HEAD', self.head(on_main))
        self.assertKept(self.planned(), on_main, 'could not read', 'named no default branch')

    def test_a_locked_worktree_whose_folder_is_gone_keeps_the_clone(self):
        clone = self.finished_clone()
        tree = self.finished(clone=clone)
        self.git(clone, 'worktree', 'lock', '--reason', 'on a removable disk', tree)
        shutil.rmtree(tree)
        self.assertKept(self.planned(), clone, 'worktrees hang off it')

    def test_a_commit_only_a_stale_tracking_ref_names_keeps_the_clone(self):
        """The branch was pushed, then deleted on GitHub: origin/side still names its commit, GitHub does not."""
        clone = self.finished_clone()
        work = self.branch(clone)
        self.git(clone, 'checkout', '-q', '-b', 'side')
        lost = self.commit(clone, 'side.txt')
        self.push(clone)
        self.git(clone, 'checkout', '-q', work)
        self.git(clone, 'branch', '-q', '-D', 'side')
        self.git(self.origin(), 'branch', '-q', '-D', 'side')
        self.assertEqual(self.git(clone, 'rev-parse', 'origin/side'), lost)
        self.assertKept(self.planned(), clone, 'commits GitHub does not have', lost[:10])

    def test_tags_github_does_not_have_keep_the_clone(self):
        for how in (('-a', '-m', 'notes only here'), ()):
            with self.subTest(annotated=bool(how)):
                clone = self.finished_clone(f'c{len(how)}', number=60 + len(how))
                self.git(clone, 'tag', *how, f'v{len(how)}')
                self.assertKept(self.planned(), clone, 'tags GitHub does not have', f'v{len(how)}')
                self.git(clone, 'push', '-q', 'origin', f'v{len(how)}')
                self.assertDeletes(self.planned(), clone)

    def test_stash_entries_keep_the_clone(self):
        clone = self.finished_clone()
        self.file(os.path.join(clone, 'README.md'), 'half done\n')
        self.git(clone, 'stash')
        self.assertKept(self.planned(), clone, 'stash entries')

    def test_a_commit_on_any_branch_that_github_does_not_have_keeps_the_clone(self):
        clone = self.finished_clone()
        work = self.branch(clone)
        self.git(clone, 'checkout', '-q', '-b', 'idea', 'origin/main')
        lonely = self.commit(clone, 'idea.txt')
        self.git(clone, 'checkout', '-q', work)
        self.assertKept(self.planned(), clone, 'commits GitHub does not have', lonely[:10])
        self.merged.append({**self.merged[0], 'number': 30, 'headRefName': 'idea', 'headRefOid': lonely})
        self.assertKept(self.planned(), clone, 'commits GitHub does not have', lonely[:10])
        self.github_commits(lonely)
        self.assertDeletes(self.planned(), clone)

    def test_a_commit_only_a_reflog_still_has_keeps_the_clone(self):
        clone = self.finished_clone()
        merged = self.head(clone)
        self.commit(clone, 'thrown-away.txt')
        self.git(clone, 'reset', '-q', '--hard', merged)
        self.assertKept(self.planned(), clone, 'commits GitHub does not have')

    def test_a_clone_swapped_after_the_last_check_is_never_followed(self):
        """The lens probe: after the last check passed, the clone is replaced by a link to a folder that must be kept,
        or by another folder. Nothing is removed, the line says why, the run fails."""
        clone = self.finished_clone()
        precious = self.precious()
        other = self.file(self.path('elsewhere', 'other', 'notes.txt'), 'notes\n')
        cfg = self.repo_cfg()
        for name, swap, undo in (
                ('a link', lambda p: (os.rename(p, self.path('moved')), os.symlink(os.path.dirname(precious), p)),
                 lambda p: os.unlink(p)),
                ('another folder', lambda p: (os.rename(p, self.path('moved')), os.rename(os.path.dirname(other), p)),
                 lambda p: os.rename(p, os.path.dirname(other)))):
            with self.subTest(swap=name):
                with self.swap_after_the_last_check(clone, swap):
                    code, lines = self.run_cleaner(cfg)
                undo(clone)
                os.rename(self.path('moved'), clone)
                self.assertNothingRemoved(code, lines, (precious, 'transcript\n'), (other, 'notes\n'))
                self.assertFalse(os.path.exists(cfg.journal_file))
                self.assertTrue(os.path.isdir(os.path.join(clone, '.git')))

    def test_a_deinitialised_submodule_keeps_the_clone(self):
        clone = self.finished_clone()
        self.origin('acme/sub')
        self.git(clone, 'submodule', 'add', '-q', 'https://github.com/acme/sub.git', 'sub')
        self.git(clone, 'commit', '-q', '-m', 'add sub')
        self.push(clone)
        self.merged[0]['headRefOid'] = self.head(clone)
        lost = self.commit(os.path.join(clone, 'sub'), 'only-here.txt')
        self.git(clone, 'submodule', 'deinit', '-q', '-f', 'sub')
        self.assertEqual(os.listdir(os.path.join(clone, 'sub')), [])
        self.assertKept(self.planned(), clone, 'git: unpushed commits', lost[:10])
        modules = os.path.join(self.git_dir(clone), 'modules', 'sub')
        self.git(modules, 'push', '-q', 'origin', f'{lost}:refs/heads/kept')
        self.assertDeletes(self.planned(), clone)

    def test_an_origin_that_git_turns_into_a_folder_here_keeps_the_clone(self):
        """origin says github.com, but url.<base>.insteadOf makes git use a folder on this machine: what that
        folder has is not on GitHub."""
        clone = self.finished_clone()
        self.assertDeletes(self.planned(), clone)
        here = self.path('gh', *fx.REPO.split('/')) + '.git'
        self.git(clone, 'config', f'url.{here}.insteadOf', f'https://github.com/{fx.REPO}.git')
        self.assertKept(self.planned(), clone, 'origin on this machine', here)

    def test_a_tag_moved_since_it_was_pushed_keeps_the_clone(self):
        clone = self.finished_clone()
        self.git(clone, 'tag', 'v1')
        self.git(clone, 'push', '-q', 'origin', 'v1')
        self.assertDeletes(self.planned(), clone)
        self.git(clone, 'tag', '-f', 'v1', 'origin/main')
        self.assertKept(self.planned(), clone, 'tags GitHub does not have', 'v1')


class GitHub(Case):
    """The reader of the pull request lists (facts.github_prs), against a stub `gh`."""
    MERGED = {'number': 7, 'headRefName': 'fix-1', 'headRefOid': 'a' * 40, 'mergedAt': '2026-01-02T03:04:05Z',
              'baseRefName': 'main', 'isCrossRepository': False, 'state': 'MERGED', 'closedAt': '2026-01-02T03:04:05Z'}
    CLOSED = {'number': 9, 'headRefName': 'fix-3', 'headRefOid': 'c' * 40, 'mergedAt': None,
              'baseRefName': 'main', 'isCrossRepository': False, 'state': 'CLOSED', 'closedAt': '2026-01-03T03:04:05Z'}
    # what `gh pr list --state closed` prints: the merged and the closed ones (#982)
    ROWS = {'closed': [MERGED, CLOSED],
            'open': [{'number': 8, 'headRefName': 'fix-2', 'headRefOid': 'b' * 40, 'mergedAt': None,
                      'baseRefName': 'main', 'isCrossRepository': True, 'state': 'OPEN', 'closedAt': None}]}

    def gh(self, state):
        exe, self.state = self.stub('gh', fx.STUB_GH, state)
        patch = mock.patch.object(self.c.facts, 'GH', exe)
        patch.start()
        self.addCleanup(patch.stop)

    def test_it_reads_merged_closed_and_open_pull_requests_of_the_listed_repository(self):
        self.gh(self.ROWS)
        self.assertEqual(self.c.facts.github_prs(fx.REPO),
                         {'merged': [self.MERGED], 'closed': [self.CLOSED], 'open': self.ROWS['open']})
        calls = self.calls(self.state)
        self.assertEqual(sorted(c[c.index('--state') + 1] for c in calls), ['closed', 'open'], 'still two lists')
        self.assertTrue(all('state' in c[c.index('--json') + 1].split(',') for c in calls))
        for call in calls:
            self.assertEqual(call[:2], ['pr', 'list'])
            self.assertEqual(call[call.index('-R') + 1], fx.REPO)

    def test_no_answer_or_a_strange_answer_means_keep(self):
        for state in ({'fail': True}, {'raw': 'not json'}, {'raw': '{"message": "rate limited"}'},
                      {'closed': [{'number': 7}], 'open': []}, {'closed': [], 'open': ['x']},
                      {'closed': [{**self.MERGED, 'headRefOid': 'HEAD; rm'}], 'open': []},
                      {'closed': [{**self.MERGED, 'isCrossRepository': 'no'}], 'open': []},
                      {'closed': [{**self.MERGED, 'baseRefName': None}], 'open': []},
                      {'closed': [{**self.MERGED, 'mergedAt': None}], 'open': []},
                      {'closed': [{**self.CLOSED, 'closedAt': None}], 'open': []},
                      {'closed': [{**self.CLOSED, 'state': 'OPEN'}], 'open': []},
                      {'closed': [], 'open': [{**self.ROWS['open'][0], 'state': 'MERGED'}]}):
            with self.subTest(state=state):
                self.gh(state)
                with self.assertRaises(self.c.facts.Unreadable):
                    self.c.facts.github_prs(fx.REPO)
        tree = self.finished()
        self.assertKept(self.planned(prs=self.c.facts.github_prs), tree, 'could not read', 'GitHub')

    def test_a_list_that_may_be_cut_off_means_keep(self):
        self.gh({'closed': self.ROWS['closed'], 'open': self.ROWS['open'] * 3})
        with mock.patch.object(self.c.facts, 'PR_LIMIT', 3):
            with self.assertRaises(self.c.facts.Unreadable):
                self.c.facts.github_prs(fx.REPO)
        with mock.patch.object(self.c.facts, 'PR_LIMIT', 4):
            self.assertEqual(len(self.c.facts.github_prs(fx.REPO)['open']), 3)


MUTATIONS = {
    'open PR': ('rules', 'if opened:', 'if False:', Worktrees, 'test_an_open_pull_request_keeps_it'),
    'orphaned worktree': ('rules', "gone = orphaned_worktree(path) if kind == 'worktree' else None", 'gone = None',
                          Worktrees, 'test_a_worktree_whose_main_repository_is_gone_is_kept_as_orphaned'),
    'no merged PR': ('rules', 'if not ended:', 'if False:', Worktrees, 'test_no_merged_pull_request_keeps_it'),
    'pushedToDefault: off by default': ('rules', 'if not repo.pushed_to_default:', 'if False:', PushedToDefault,
                                        'test_a_worktree_pushed_to_the_default_branch_goes_with_the_key'),
    'pushedToDefault: HEAD in the default branch': ('rules', "if git_code(path, 'merge-base', '--is-ancestor', head, main) != 0:",
                                                    'if False:', PushedToDefault, 'test_a_head_the_default_branch_does_not_hold_keeps_it'),
    'pushedToDefault: read live, commit here': ('rules', 'if main not in facts.present(path, [main]):', 'if False:', PushedToDefault,
                                                'test_githubs_default_branch_is_read_live_and_must_be_here'),
    'pushedToDefault: insteadOf to a mirror here': ('rules', 'if here is not None:  # pushed: origin here', 'if False:',
                                                    PushedToDefault, 'test_an_insteadof_to_a_mirror_here_keeps_it'),
    'pushedToDefault: a mirror here as the first origin URL': ('rules', 'if here is not None:  # pushed: origin here',
                                                               'if False:', PushedToDefault,
                                                               'test_a_mirror_here_as_the_first_origin_url_keeps_it'),
    'pushedToDefault: a fork as the first origin URL': ('rules', 'if other:  # pushed: another repository', 'if False:',
                                                        PushedToDefault, 'test_a_fork_as_the_first_origin_url_keeps_it'),
    'pushedToDefault: the URL git uses names the repository': ('rules', ' + [url for url in used if not on_github(url, github)]',
                                                                '', PushedToDefault, 'test_a_fork_as_the_first_origin_url_keeps_it'),
    'pushedToDefault: the URL git uses is on github.com': ('rules', "return bool(found) and found.group(1).lower() == github.lower()\n\n\ndef pushed",
                                                           "return url.strip().lower().endswith(github.lower() + '.git')\n\n\ndef pushed",
                                                           PushedToDefault, 'test_an_insteadof_to_another_host_keeps_it'),
    'pushedToDefault: no other pull request\'s head is work': ('rules', 'named = bool(ended) or not repo.pushed_to_default',
                                                              'named = True', PushedToDefault,
                                                              'test_a_branch_made_at_a_merged_pull_requests_head_still_needs_one_named_like_it'),
    'no commits of its own': ('rules', 'if branch_work.own_commits(subjects, upstream, default, head, heads) is False:',
                              'if False:', Worktrees, 'test_a_branch_with_no_commits_of_its_own_keeps_it'),
    'no commits of its own: a tip at a PR head is work': ('rules', 'own_commits(subjects, upstream, default, head, heads)',
                                                          'own_commits(subjects, upstream, default, head, ())', Worktrees,
                                                          'test_a_branch_made_or_moved_onto_a_pull_requests_head_is_judged_by_it'),
    'no commits of its own: a tip in the base is no PR head': ('rules', 'if not row[\'isCrossRepository\']} if outside and named else set()',
                                                              'if not row[\'isCrossRepository\']}', Worktrees,
                                                              'test_a_branch_with_no_commits_of_its_own_keeps_it'),
    'no commits of its own: no base branch, no PR head': ('rules', 'outside = bool(bases) and all(', 'outside = all(', Worktrees,
                                                          'test_no_base_branch_to_compare_with_keeps_the_tip_rule_off'),
    'reflog cannot tell': ('rules', '        if doubt:\n', '        if False:\n', Worktrees,
                           'test_a_reflog_cut_short_keeps_it_and_says_so'),
    'closed PR: finishes it': ('rules', "if row['headRefName'] == branch and not row['isCrossRepository']]\n    upstream",
                               "if row['headRefName'] == branch and not row['isCrossRepository'] and word == 'merged']\n    upstream",
                               Worktrees, 'test_a_pull_request_closed_without_a_merge_finishes_it_too'),
    'closed PR: under a day': ('rules', 'if age < cfg.merged_hours * 3600:', "if word != 'closed' and age < cfg.merged_hours * 3600:",
                               Worktrees, 'test_a_closed_pull_request_keeps_what_a_merged_one_keeps'),
    'a missing PR head cannot shorten the wait': ('rules', 'doubt = missing_age(cfg, facts, ended, here)', 'doubt = None',
                                                   Worktrees, 'test_a_pull_request_head_it_cannot_compare_with_keeps_it'),
    'merged under 24 h ago': ('rules', 'if age < cfg.merged_hours * 3600:', 'if False:', Worktrees, 'test_merged_less_than_a_day_ago_keeps_it'),
    'the 24 h floor': ('config', "'mergedHours': (int, MIN_MERGED_HOURS, _at_least(MIN_MERGED_HOURS))", "'mergedHours': (int, MIN_MERGED_HOURS, None)",
                       Worktrees, 'test_merged_less_than_a_day_ago_keeps_it'),
    'an unreadable merge time': ('facts', 'return None  # no merge time', 'return 0',
                                 Worktrees, 'test_a_merge_time_it_cannot_read_keeps_it'),
    'uncommitted or untracked': ('rules', 'if changed:', 'if False:', Worktrees, 'test_uncommitted_or_untracked_files_keep_it'),
    'commits not in the merged PR': ('rules', "if git_code(path, 'merge-base', '--is-ancestor', head, oid) != 0:", 'if False:',
                                     Worktrees, 'test_commits_the_merged_pull_request_does_not_have_keep_it'),
    'a PR head that is not here': ('rules', 'if oid not in here:', 'if False:', Worktrees, 'test_a_pull_request_head_it_cannot_compare_with_keeps_it'),
    'a process inside': ('rules', 'look = guard.examine(cfg, facts, path, kind, ignored_dirs=ignored_dirs)', 'look = guard.Look()', Worktrees, 'test_a_process_inside_keeps_it'),
    'GitHub down': ('rules', "return kind, Refusal('could not read', str(ex)), '', None  # GitHub", "prs = {'merged': [], 'closed': [], 'open': []}", Worktrees, 'test_github_down_keeps_everything'),
    'git cannot answer': ('rules', "return kind, Refusal('could not read', f'git: {ex}'), '', None  # whose it is", 'return None',
                          Worktrees, 'test_git_that_cannot_answer_keeps_it'),
    'git stops answering half-way': ('rules', "refusal = Refusal('could not read', f'git: {ex}')", 'refusal = None',
                                     Worktrees, 'test_git_that_stops_answering_half_way_keeps_it'),
    'ignored: a credential name is never build output': (
        'guard',
        'return matches(name, CREDENTIAL_NAMES)',
        'return False',
        Worktrees,
        'test_no_list_makes_a_credential_looking_file_build_output',
    ),
    'ignored files': ('rules', 'if precious:', 'if False:', Worktrees, 'test_ignored_files_that_are_not_build_output_keep_it'),
    'hidden from git status': ('rules', 'if hidden:', 'if False:', Worktrees, 'test_files_hidden_from_git_status_keep_it'),
    'unfinished git operation': ('rules', 'if marks:', 'if False:', Worktrees, 'test_an_unfinished_git_operation_keeps_it'),
    'refs of its own': ('rules', 'if own:', 'if False:', Worktrees, 'test_refs_of_its_own_keep_it'),
    'commits only in its reflog': ('rules', 'if alone:  # reflog', 'if False:', Worktrees, 'test_a_commit_only_its_reflog_still_has_keeps_it'),
    'locked': ('rules', "if entry.get('locked') is not None:", 'if False:', Worktrees, 'test_a_locked_or_detached_worktree_is_kept'),
    'no branch': ('rules', "if not branch:\n        return Refusal('no branch'", "if False:\n        return Refusal('no branch'", Worktrees, 'test_a_locked_or_detached_worktree_is_kept'),
    'no commit': ('rules', "if not head.strip('0'):\n        # The branch has no commit", 'if False:\n        # The branch has no commit', Worktrees, 'test_a_worktree_whose_branch_has_no_commit_is_kept'),
    'another git folder inside': ('guard', 'if nested:', 'if False:', Worktrees, 'test_another_git_folder_inside_keeps_it'),
    'only the listed repository': ('rules', 'if not same_repo(url, repo.github):', 'if False:', Worktrees, 'test_only_folders_of_the_listed_repository_are_looked_at'),
    'the last check before a delete': ('engine', 'refusal = rules.recheck(cfg, facts, item)', 'refusal = None', Worktrees, 'test_everything_is_read_again_just_before_the_delete'),
    'no --force': ('facts', "('worktree', 'remove', path)", "('worktree', 'remove', '--force', path)", Worktrees, 'test_git_removes_it_without_force'),
    'a refused git remove leaves no note': ('engine', '(isinstance(ex, Untouched) and not prior)', '(False)',
                                            Worktrees, 'test_git_removes_it_without_force'),
    'regenerable: plain names only': ('config', "or any(c in v for c in '*?[]\\\\')", '', Worktrees, 'test_the_list_takes_only_plain_names'),
    'regenerable: a name frees folders only': ('rules', "folders = parts if name.endswith('/') else parts[:-1]", 'folders = parts',
                                               Worktrees, 'test_ignored_files_that_are_not_build_output_keep_it'),
    'a fork PR': ('rules', " and not row['isCrossRepository']]\n    upstream = git(", ']\n    upstream = git(', Worktrees, 'test_a_fork_pull_request_with_the_same_branch_name_does_not_finish_it'),
    'a base branch': ('rules', 'if based:', 'if False:', Worktrees, 'test_a_branch_pull_requests_merge_into_is_kept'),
    'the default branch': ('rules', "if branch == default:\n        return Refusal('base branch', f'{branch} is the default",
                           "if False:\n        return Refusal('base branch', f'{branch} is the default",
                           Clones, 'test_a_clone_of_the_default_branch_is_kept'),
    'a moved worktree': ('rules', "if len(mine) != 1 or (kind == 'clone') != (mine[0] is entries[0]) or 'bare' in entries[0]:",
                         "if False:", Worktrees, 'test_a_worktree_that_was_moved_is_kept'),
    'the last check: the same kind': ('rules', 'if answer is None or answer[0] != item.kind:', 'if answer is None:',
                                      Worktrees, 'test_the_last_check_wants_the_same_kind'),
    'a folder it cannot read': ('rules', "raise Unreadable(f'{ex.filename or path}: {ex.strerror}') from None", 'return None',
                                Worktrees, 'test_a_folder_it_cannot_read_is_kept_and_named'),
    'clone: worktrees first': ('rules', "if others:\n            return Refusal('worktrees hang off it', f'{len(others)}: {some([os.path.basename(o) for o in others])}')\n", "if False:\n            return Refusal('worktrees hang off it', f'{len(others)}: {some([os.path.basename(o) for o in others])}')\n", Clones, 'test_a_clone_goes_only_after_its_worktrees'),
    'clone: a worktree outside the root': ('rules', "if others:\n            return Refusal('worktrees hang off it', f'{len(others)}: {some([os.path.basename(o) for o in others])}')\n",
                                           "if [o for o in others if os.path.dirname(o) == repo.root]:\n            return Refusal('worktrees hang off it', f'{len(others)}: {some([os.path.basename(o) for o in others])}')\n", Clones, 'test_a_worktree_anywhere_keeps_the_clone'),
    'clone: stash entries': ('rules', "if git_code(path, 'rev-parse', '-q', '--verify', 'refs/stash') == 0:", 'if False:', Clones, 'test_stash_entries_keep_the_clone'),
    'clone: commits GitHub does not have': ('rules', 'if alone:  # clone', 'if False:', Clones, 'test_a_commit_on_any_branch_that_github_does_not_have_keeps_the_clone'),
    'clone: a locked worktree whose folder is gone': ('rules', "there.\n        others = [e['worktree'] for e in entries[1:] if e.get('locked') is not None or os.path.lexists",
                                                      "there.\n        others = [e['worktree'] for e in entries[1:] if os.path.lexists",
                                                      Clones, 'test_a_locked_worktree_whose_folder_is_gone_keeps_the_clone'),
    'clone: a live answer, not tracking refs': ('rules', 'has = sorted(facts.present(path, refs.values()))',
                                                "has = sorted(facts.present(path, refs.values())) + ['--remotes']",
                                                Clones, 'test_a_commit_only_a_stale_tracking_ref_names_keeps_the_clone'),
    'clone: a closed PR head is on GitHub': ('facts', 'or not github_commit(github, alone)', 'or True', Clones,
                                             'test_a_closed_pull_request_whose_branch_github_deleted_finishes_the_clone'),
    'clone: tags': ('rules', 'if missing:', 'if False:', Clones, 'test_tags_github_does_not_have_keep_the_clone'),
    'clone: reflog commits': ('facts', "lonely(cwd, ['--all', '--reflog'], has, bare)", "lonely(cwd, ['--all'], has, bare)", Clones, 'test_a_commit_only_a_reflog_still_has_keeps_the_clone'),
    'delete: a worktree still the one the last check judged': ('rules', 'if item.look is None or (st.st_dev, st.st_ino) != item.look.ident:',
                                                                'if False:', Worktrees, 'test_a_worktree_swapped_after_the_last_check_is_never_followed'),
    'delete: a clone still the one the last check judged': ('rules', 'if (st.st_dev, st.st_ino) != look.ident:  # ident', 'if False:',
                                                            Clones, 'test_a_clone_swapped_after_the_last_check_is_never_followed'),
    'delete: git cannot find the clone': ('rules', "raise Untouched(f'could not read: {ex}: nothing removed') from None", 'raise',
                                          Worktrees, 'test_git_that_cannot_find_the_clone_removes_nothing'),
    'git remove: killed is not refused': ('facts', "refused = done.returncode == 128 and 'failed to delete' not in done.stderr",
                                          'refused = True', Worktrees, 'test_a_git_remove_that_was_killed_or_failed_half_way_is_half_deleted'),
    'git remove: failed to delete is not refused': ('facts', " and 'failed to delete' not in done.stderr", '',
                                                    Worktrees, 'test_a_git_remove_that_was_killed_or_failed_half_way_is_half_deleted'),
    'git remove: only a refusal leaves no note': ('engine', '(isinstance(ex, Untouched) and not prior)', '(isinstance(ex, Unreadable) and not prior)',
                                                  Worktrees, 'test_a_git_remove_that_was_killed_or_failed_half_way_is_half_deleted'),
    'PR lists: read again before each delete': ('facts', 'self._prs = {}', "self._prs = getattr(self, '_prs', {})", Worktrees,
                                                'test_the_pull_request_lists_are_read_for_the_plan_and_again_before_each_delete'),
    'submodules: a worktree': ('rules', 'modules = guard.modules_refusal(facts, path, git_dir)', 'modules = None', Worktrees,
                               'test_a_deinitialised_submodule_in_a_worktree_keeps_it'),
    'submodules: a clone': ('rules', 'modules = guard.modules_refusal(facts, path, git_dir)', 'modules = None', Clones,
                            'test_a_deinitialised_submodule_keeps_the_clone'),
    'clone: an origin on this machine': ('rules', 'if here_refusal is not None:  # origin here', 'if False:', Clones,
                                         'test_an_origin_that_git_turns_into_a_folder_here_keeps_the_clone'),
    'clone: a moved tag': ('rules', 'if refs.get(ref) != oid)', 'if ref not in refs)', Clones, 'test_a_tag_moved_since_it_was_pushed_keeps_the_clone'),
    'the default branch: GitHub HEAD only': ('facts', "and line.endswith('\\tHEAD')", '', Clones,
                                                   'test_only_githubs_own_head_names_the_default_branch'),
    'GitHub: a failed gh': ('facts', 'if done.returncode != 0:  # gh', 'if False:', GitHub, 'test_no_answer_or_a_strange_answer_means_keep'),
    'GitHub: a strange row': ('facts', "if not (isinstance(row, dict) and row.get('state') in PR_STATES[state] and valid_pr(row, row['state'])):", 'if False:', GitHub, 'test_no_answer_or_a_strange_answer_means_keep'),
    'used: kept when used': ('rules', 'if age < cfg.used_hours * 3600:', 'if False:', Used, 'test_a_worktree_used_in_the_last_day_is_kept'),
    'used: the git files a command writes': ('rules', 'for name in USE_MARKS:', 'for name in ():', Used, 'test_each_sign_of_use_keeps_it'),
    'used: the reflog lines': ('rules', "when = reflog_newest(os.path.join(git_dir, 'logs', 'HEAD'))", 'when = 0.0', Used,
                               'test_each_sign_of_use_keeps_it'),
    'used: a reflog line it cannot read': ('rules', "raise Unreadable(f'line {number} of the reflog {path} is no reflog line')",
                                           'pass', Used, 'test_a_reflog_line_it_cannot_read_keeps_it'),
    'used: a clone too': ('rules', 'used, what = look.newest, ', 'used, what = 0.0, ', Used, 'test_a_clone_used_in_the_last_day_is_kept'),
    'branches: only listed ones': ('rules', 'if repo.branches and not matches(branch, repo.branches):', 'if False:', Branches,
                                   'test_only_listed_branches_are_removed'),
    'GitHub: a cut-off list': ('facts', "if state == 'open' and len(rows) >= PR_LIMIT:", 'if False:', GitHub, 'test_a_list_that_may_be_cut_off_means_keep'),
    'branch: off without the key': ('rules', "if kind == 'clone' and repo.merged_branches and refusal is not None:",
                                    "if kind == 'clone' and refusal is not None:", MergedBranches, 'test_without_the_key_no_branch_is_looked_at'),
    'clones: off without the key': ('rules', '        for clone in repo.clones:\n            if guard.foreign(clone):\n',
                                    '        for clone in ():\n            if guard.foreign(clone):\n', OtherClones,
                                    'test_the_worktree_goes_then_its_branch_in_the_named_clone_and_the_clone_stays'),
    'clones: needs mergedBranches': ('config', "                if not repo['mergedBranches']:", '                if False:', OtherClones,
                                     'test_the_key_needs_merged_branches_and_a_folder_outside_root'),
    'clones: not in root': ('config', 'if os.path.dirname(clone) == root:', 'if False:', OtherClones,
                            'test_the_key_needs_merged_branches_and_a_folder_outside_root'),
    'clones: not home': ('config', "                if _holds(clone, self.home):", '                if False:', OtherClones,
                         'test_the_key_needs_merged_branches_and_a_folder_outside_root'),
    'clones: a full clone': ('rules', "        if tree_kind(clone) != 'clone':", '        if False:', OtherClones,
                             'test_what_is_not_a_full_clone_of_the_repository_keeps_its_branches_unread'),
    'clones: the repository': ('rules', 'if not same_repo(origin, repo.github):', 'if False:', OtherClones,
                               'test_what_is_not_a_full_clone_of_the_repository_keeps_its_branches_unread'),
    'clones: never through a link': ('rules', 'if os.path.realpath(clone) != clone:        # a link is never followed',
                                     'if False:        #', MergedBranches,
                                     'test_named_clones_outside_the_root_lose_merged_branches_and_stay'),
    'clones: the last check': ('rules', 'if (repo.root == os.path.dirname(item.path) or item.path in repo.clones) and repo.merged_branches:',
                               'if repo.merged_branches:', OtherClones, 'test_the_last_check_needs_the_clone_still_named'),
    'branch: the key needs patterns': ('config', "if repo['mergedBranches'] and not repo['branches']:", 'if False:', MergedBranches,
                                       'test_without_the_key_no_branch_is_looked_at'),
    'branch: only listed ones': ('rules', 'if matches(name, repo.branches) and (only is None or name == only)}',
                                 'if (only is None or name == only)}', MergedBranches,
                                 'test_a_merged_branch_with_no_worktree_is_deleted_and_a_second_run_finds_nothing'),
    'branch: checked out': ('rules', 'if name not in out and not branch_busy(git_dir, name)}', 'if not branch_busy(git_dir, name)}',
                            MergedBranches, 'test_a_branch_checked_out_in_a_worktree_goes_in_a_later_run_than_it'),
    'branch: rebased or bisected': ('rules', "if named in ('refs/heads/' + branch, branch):", 'if False:', MergedBranches,
                                    'test_a_branch_a_worktree_rebases_or_bisects_is_not_a_candidate'),
    'branch: open PR': ('rules', 'if open_rows:', 'if False:', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: the default branch': ('rules', 'if branch == default:  # the default branch: a branch', 'if False:', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: a base branch': ('rules', 'if bases:', 'if False:', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: no merged PR': ('rules', 'if not finished:', 'if False:', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: a fork PR': ('rules', " and row['isCrossRepository'] is False", '', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: commits not in the merged PR': ('rules', "if not holding:\n        return Refusal('commits not in the merged PR', f'{oid",
                                             "if False:\n        return Refusal('commits not in the merged PR', f'{oid", MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: in the default branch on GitHub': ('rules', "if not holding and main in on_github and git_code(clone, 'merge-base', '--is-ancestor', oid, main) == 0:",
                                                'if not holding and main in on_github:', MergedBranches, 'test_a_tip_in_githubs_default_branch_may_go'),
    'branch: merged under 24 h ago': ('rules', 'if since < cfg.merged_hours * 3600:', 'if False:', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: commits only in its reflog': ('rules', 'if lost:', 'if False:', MergedBranches, 'test_each_reason_keeps_the_branch'),
    'branch: used': ('rules', 'if facts.now - used < cfg.used_hours * 3600:', 'if False:', MergedBranches,
                     'test_a_branch_used_in_the_last_day_is_kept'),
    'branch: a KEEP file in the clone': ('rules', 'if os.path.lexists(keep):', 'if False:', MergedBranches,
                                         'test_the_clone_says_what_keeps_all_its_branches'),
    'branch: an origin on this machine': ('rules', 'refusal = origin_here(clone)  # branch: origin here', 'pass', MergedBranches,
                                          'test_the_clone_says_what_keeps_all_its_branches'),
    'branch: the last check': ('rules', '                item.why = branch_why(why, item.oid)\n            return refusal',
                               '                item.why = branch_why(why, item.oid)\n            return None', MergedBranches,
                               'test_the_last_check_reads_the_branch_again_and_git_deletes_only_what_it_judged'),
    'branch: the log names the commit': ('rules', "return f'{why} (was {oid})'", 'return why', MergedBranches,
                                         'test_the_log_line_names_the_commit_so_one_line_undoes_it'),
    'branch: the log names the last check\'s commit': ('engine', "told = f'{item.label} ({human(item.size)}, {item.rule}: {item.why})'   # as",
                                                      "pass  # as", MergedBranches, 'test_the_log_line_names_the_commit_so_one_line_undoes_it'),
    'branch: the commit the last check read': ('rules', "                item.why = branch_why(why, item.oid)\n", '                pass\n', MergedBranches,
                                               'test_the_log_line_names_the_commit_so_one_line_undoes_it'),
    'branch: config of a new branch of that name': ('facts', 'if not before or again or branch_config(cwd, branch) != before:',
                                                    'if not before or branch_config(cwd, branch) != before:', MergedBranches,
                                                    'test_the_config_section_goes_only_while_it_is_the_deleted_branchs'),
    'branch: a changed config section': ('facts', 'if not before or again or branch_config(cwd, branch) != before:',
                                         'if not before or again:', MergedBranches,
                                         'test_the_config_section_goes_only_while_it_is_the_deleted_branchs'),
    'branch: another name of it': ('rules', 'if named:   # another name of it', 'if False:  # another name of it', MergedBranches,
                                   'test_a_branch_another_name_points_at_is_kept'),
    'branch: two repositories in one folder': ('rules', "if not same_repo(origin_url(item.path), repo.github):\n                    continue",
                                               "if not same_repo(origin_url(item.path), repo.github):\n                    return Refusal('not a candidate', '')",
                                               MergedBranches, 'test_two_repositories_in_one_folder'),
    'branch: deleted only at the commit judged': ('facts', "('update-ref', '--no-deref', '-d', 'refs/heads/' + branch, oid)",
                                                  "('update-ref', '--no-deref', '-d', 'refs/heads/' + branch)", MergedBranches,
                                                  'test_the_last_check_reads_the_branch_again_and_git_deletes_only_what_it_judged'),
}


class RedCheck(unittest.TestCase):
    def test_each_refusal_has_a_test_that_fails_without_it(self):
        fx.red_check(self, MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
