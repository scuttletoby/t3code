"""`review_kit.py merge` (lib/review_merge.py): one pull request merges only when the head gate would pass its head now,
by the fork's own review rules (.github/fork-pr-queue.json, `enforce`); everything else holds it and merges nothing.

Issue #1287: the merge conveyor merged critical changes with one lens (or none) of the two the `gate` rule asks for,
because nothing judged the head at merge time. The cases are the ones the gardener found (#1265): a critical change with
only the code lens, a critical change with one of its two lenses, a normal change with no lens, a seam-list-only change
(docs/fork/updates.md, "Adding a seam line": it needs the gate lenses). And the fail-closed ones: no config or a config
the gate refuses at the base tip, GitHub unreadable, a draft, a closed pull request or a moved head, a failed merge, an
error in the judgement. State: a held run writes nothing to GitHub; a run again judges again; the bare repository a
run makes is gone afterwards, stopped or not.

Real commits in head_check.test.py's World (a local bare repository stands in for GitHub); `gh` is a fake. That file
is loaded first: its guard fails the run if anything starts the real `gh`.

  python3 -I -B fork-kit/review/tests/merge.test.py
"""
import importlib.util, os, sys

sys.dont_write_bytecode = True
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(os.path.dirname(KIT))
HEAD_CHECK = os.path.join(REPO_ROOT, 'fork-ci', 'actions', 'head-check')
_spec = importlib.util.spec_from_file_location('head_check_test', os.path.join(HEAD_CHECK, 'head_check.test.py'))
T = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(T)   # first: its guard puts a fake gh on PATH, drops tokens and isolates git

import io, json, shutil, tempfile, types, unittest, unittest.mock  # noqa: E402

sys.path.insert(0, os.path.join(KIT, 'lib'))
import review_kit  # noqa: E402
import review_merge  # noqa: E402
import head_gate as G  # noqa: E402

REPO = T.REPO
CONFIG = '.github/fork-pr-queue.json'   # the fork's own config and review rules, as main has them
with open(os.path.join(REPO_ROOT, CONFIG), encoding='utf-8') as _f:
    FORK_CONFIG = _f.read()
PROMPTS = {}
for _lens in json.loads(FORK_CONFIG)['review']['lenses'].values():
    with open(os.path.join(REPO_ROOT, _lens['prompt']), encoding='utf-8') as _f:
        PROMPTS[_lens['prompt']] = _f.read()
LISTED = f'repos/{REPO}/pulls?state=open&per_page=100&base=main'


def answer(code=0, out='', err=''):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


def base_files(config=FORK_CONFIG, **files):
    return {CONFIG: config, **PROMPTS, 'apps/server/src/x.ts': 'x\n', 'fork-ci/actions/x.py': 'y\n',
            '.github/fork-seams.json': '{}\n', **files}


class Gh:
    """The GitHub the command reads: the default branch, its tip, the open pull requests into it, pull request #7's
    view (head_check.test.py's fake_gh, with its reviews query), and `pr merge`, which succeeds unless `merge` says
    otherwise. Every call is recorded."""
    def __init__(self, tip, view, listing, routes=None, merge=None):
        self.calls, self.view = [], T.fake_gh((0, json.dumps(view)))
        self.routes = {f'repos/{REPO}': {'default_branch': 'main'},
                       f'repos/{REPO}/git/ref/heads/main': {'object': {'sha': tip}}, **(routes or {})}
        self.listing, self.merge = listing, merge or answer()

    def __call__(self, *a, stdin=None):
        self.calls.append(a)
        if a[:2] == ('pr', 'merge'):
            return self.merge
        if a[:2] == ('pr', 'view') or a[:2] == ('api', 'graphql'):
            return self.view(*a)
        if a[0] == 'api' and len(a) == 2 and a[1] in self.routes:
            v = self.routes[a[1]]
            return v if isinstance(v, types.SimpleNamespace) else answer(0, json.dumps(v))
        if a[:3] == ('api', '--paginate', LISTED) and a[3:] == ('--jq', G.LIST_JQ):
            v = self.listing
            return v if isinstance(v, types.SimpleNamespace) else answer(0, ''.join(json.dumps(x) + '\n' for x in v))
        raise AssertionError(f'unexpected gh call: {a}')

    def merges(self):
        return [a for a in self.calls if a[:2] == ('pr', 'merge')]


class Merge(unittest.TestCase):
    def setUp(self):
        self.w = T.World()
        self.addCleanup(self.w.close)
        self.p = T.Posts()
        self.tip = self.w.commit(base_files())
        self.work = tempfile.mkdtemp(prefix='review-merge-test-')
        self.addCleanup(shutil.rmtree, self.work, True)

    def head(self, **changed):
        return self.w.commit(base_files(**changed), [self.tip])

    def run_merge(self, head, lenses=(), *, tip=None, draft=False, listing=None, want=None, dry_run=False, **kw):
        view = T.pr([self.p.lens(name, at or head) for name, at in
                     ((x, None) if isinstance(x, str) else x for x in lenses)], head=head, draft=draft)
        listing = [(7, draft, head, 'main')] if listing is None else listing
        gh, out = Gh(tip or self.tip, view, listing, **kw), []
        code = review_merge.merge(REPO, 7, CONFIG, '', want, dry_run, work=self.work, remote=self.w.remote, gh=gh,
                                  out=out.append, sleep=lambda s: None)
        return code, '\n'.join(out), gh

    def assertHeld(self, code, out, gh, says):
        self.assertEqual(code, review_merge.HELD, out)
        self.assertIn('held: #7', out)
        self.assertIn(says, out)
        self.assertEqual(gh.merges(), [], 'a held pull request is never merged')
        self.assertEqual(os.listdir(self.work), [], 'the bare repository is gone')

    # --- the review tiers -------------------------------------------------------------------------------------------
    def test_a_critical_change_with_only_the_code_lens_is_held(self):   # #1265: "needs lens merge-path, state"
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'])
        self.assertHeld(code, out, gh, 'merge-path')
        self.assertIn('state', out)

    def test_a_critical_change_with_one_of_its_two_lenses_is_held(self):   # "2 lens(es), found 1"
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        for lens in ('merge-path', 'state'):
            with self.subTest(lens=lens):
                code, out, gh = self.run_merge(head, [lens])
                self.assertHeld(code, out, gh, 'required lens without a read')

    def test_a_critical_change_with_no_lens_is_held(self):   # "merged with no review"
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, [])
        self.assertHeld(code, out, gh, 'merge-path')

    def test_a_critical_change_both_gate_lenses_read_merges_pinned_to_its_head(self):
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, ['merge-path', 'state'])
        self.assertEqual(code, review_merge.MERGED, out)
        self.assertEqual(gh.merges(), [('pr', 'merge', '7', '--repo', REPO, '--squash', '--match-head-commit', head)])
        self.assertIn(f'merged: #7 at {head}', out)
        self.assertEqual(os.listdir(self.work), [])

    def test_lenses_that_read_an_older_head_hold_the_new_one(self):   # a push after the review
        read = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        head = self.w.commit(base_files(**{'fork-ci/actions/x.py': 'changed again\n'}), [read])
        code, out, gh = self.run_merge(head, [('merge-path', read), ('state', read)])
        self.assertHeld(code, out, gh, 'held')

    def test_a_seam_list_only_change_needs_the_gate_lenses(self):   # docs/fork/updates.md: announce PRs
        head = self.head(**{'.github/fork-seams.json': '{"announced": []}\n'})
        code, out, gh = self.run_merge(head, ['code'])
        self.assertHeld(code, out, gh, 'merge-path')
        code, out, gh = self.run_merge(head, ['merge-path', 'state'])
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_a_critical_and_a_normal_path_need_all_three_lenses(self):   # one extra review (#82)
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n', 'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['merge-path', 'state'])
        self.assertHeld(code, out, gh, 'code')
        code, out, gh = self.run_merge(head, ['merge-path', 'state', 'code'])
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_a_normal_change_needs_the_code_lens(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, [])
        self.assertHeld(code, out, gh, 'code')
        code, out, gh = self.run_merge(head, ['code'])
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_a_change_to_the_rules_is_judged_by_the_base_tips_rules(self):   # a pull request cannot loosen its own
        loose = json.loads(FORK_CONFIG)
        loose['review']['rules'][0]['lenses'] = ['code']   # the head's copy: its critical paths need the code lens
        loose['review']['min_lenses'] = {'critical': 1, 'normal': 1, 'light': 0}
        head = self.head(**{CONFIG: json.dumps(loose), 'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'])
        self.assertHeld(code, out, gh, 'merge-path')

    def test_a_dry_run_judges_and_merges_nothing(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], dry_run=True)
        self.assertEqual((code, gh.merges()), (review_merge.MERGED, []), out)
        self.assertIn(f'would merge: #7 at {head} (squash)', out)

    # --- a missing or unreadable tier holds ---------------------------------------------------------------------------
    def test_a_base_tip_without_the_config_holds(self):   # no review rules: no tier, so no merge
        def without_config(**changed):
            return {k: v for k, v in base_files(**changed).items() if k != CONFIG}
        tip = self.w.commit(without_config())
        head = self.w.commit(without_config(**{'apps/server/src/x.ts': 'changed\n'}), [tip])
        code, out, gh = self.run_merge(head, ['code'], tip=tip)
        self.assertHeld(code, out, gh, 'has no config')

    def test_a_config_the_gate_refuses_holds(self):
        for text in ('{', json.dumps({**json.loads(FORK_CONFIG), 'unknown_key': 1})):
            with self.subTest(text=text[:20]):
                tip = self.w.commit(base_files(config=text))
                head = self.w.commit(base_files(config=text, **{'apps/server/src/x.ts': 'changed\n'}), [tip])
                code, out, gh = self.run_merge(head, ['code'], tip=tip)
                self.assertHeld(code, out, gh, 'held')

    def test_a_config_without_review_rules_holds(self):   # no tier and no required lens: never "nothing needed"
        bare = json.loads(FORK_CONFIG)
        del bare['review']
        tip = self.w.commit(base_files(config=json.dumps(bare)))
        head = self.w.commit(base_files(config=json.dumps(bare), **{'apps/server/src/x.ts': 'changed\n'}), [tip])
        code, out, gh = self.run_merge(head, ['code'], tip=tip)
        self.assertHeld(code, out, gh, 'required-lenses names no lens')

    def test_github_unreadable_holds(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        fail = answer(1, '', 'gh: Server Error (HTTP 500)')
        for routes in ({f'repos/{REPO}': fail}, {f'repos/{REPO}/git/ref/heads/main': fail}):
            with self.subTest(routes=list(routes)):
                code, out, gh = self.run_merge(head, ['code'], routes=routes)
                self.assertHeld(code, out, gh, 'could not read')
        code, out, gh = self.run_merge(head, ['code'], listing=fail)
        self.assertHeld(code, out, gh, 'could not list')

    def test_a_pull_request_view_github_will_not_give_holds(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        gh, out = Gh(self.tip, {}, [(7, False, head, 'main')]), []
        gh.view = T.fake_gh((1, ''))
        code = review_merge.merge(REPO, 7, CONFIG, '', None, False, work=self.work, remote=self.w.remote, gh=gh,
                                  out=out.append, sleep=lambda s: None)
        self.assertHeld(code, '\n'.join(out), gh, 'could not read the pull request')

    def test_a_draft_a_closed_or_another_branchs_pull_request_holds(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        for listing, says in (([(7, True, head, 'main')], 'draft'), ([], 'no open pull request'),
                              ([(8, False, head, 'main')], 'no open pull request')):
            with self.subTest(says=says, listing=listing):
                code, out, gh = self.run_merge(head, ['code'], listing=listing)
                self.assertHeld(code, out, gh, says)
                self.assertFalse([a for a in gh.calls if a[:2] == ('pr', 'view')], 'held before the lenses are read')

    def test_a_head_that_moved_since_the_caller_looked_holds(self):
        read = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        head = self.w.commit(base_files(**{'apps/server/src/x.ts': 'changed again\n'}), [read])
        code, out, gh = self.run_merge(head, ['code'], want=read)
        self.assertHeld(code, out, gh, 'pushed again')

    def test_a_merge_github_refuses_holds(self):   # a red required check, a push in between
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], merge=answer(1, '', 'Head branch was modified'))
        self.assertEqual(code, review_merge.HELD, out)
        self.assertIn('GitHub did not merge it', out)
        self.assertEqual(len(gh.merges()), 1)

    def test_an_error_in_the_judgement_holds(self):   # unknown never merges
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        gh = Gh(self.tip, T.pr([self.p.lens('code', head)], head=head), [(7, False, head, 'main')])
        out = []

        def boom(*a):
            raise RuntimeError('broken')
        code = review_merge.merge(REPO, 7, CONFIG, '', None, False, work=self.work, remote=self.w.remote, gh=gh,
                                  out=out.append, sleep=lambda s: None, decide=boom)
        self.assertHeld(code, '\n'.join(out), gh, 'the judgement failed: RuntimeError')

    def test_bad_arguments_hold_before_github_is_read(self):
        for repo, head in (('not a repo', None), (REPO, 'abc')):
            with self.subTest(repo=repo, head=head):
                gh, out = Gh(self.tip, {}, []), []
                code = review_merge.merge(repo, 7, CONFIG, '', head, gh=gh, out=out.append)
                self.assertEqual((code, gh.calls), (review_merge.HELD, []), out)

    def test_a_run_again_judges_again(self):   # no state: the second run reads GitHub afresh
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        first = self.run_merge(head, ['code'])
        self.assertEqual(first[0], review_merge.HELD)
        second = self.run_merge(head, ['merge-path', 'state'])
        self.assertEqual((second[0], len(second[2].merges())), (review_merge.MERGED, 1), second[1])


class Command(unittest.TestCase):
    """`review_kit.py merge`: its arguments, and the queue config's path from the kit settings."""
    def run_kit(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return review_kit.run(['merge', *argv], out, err), out.getvalue(), err.getvalue()

    def test_bad_arguments_are_refused_with_exit_2(self):
        for argv, says in ((['--pr', '7'], 'merge needs --repo'), (['--repo', REPO], 'merge needs --pr'),
                           (['--repo', REPO, '--pr', '07'], 'is not a pull request number'),
                           (['--repo', REPO, '--pr', '7', '--bogus'], 'unknown option --bogus')):
            with self.subTest(argv=argv):
                code, _, err = self.run_kit(*argv)
                self.assertEqual(code, 2)
                self.assertIn(says, err)

    def test_it_judges_with_the_queue_config_the_kit_settings_name(self):
        root = tempfile.mkdtemp(prefix='review-merge-root-')
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, '.github'))
        with open(os.path.join(root, '.github', 'review-kit.json'), 'w', encoding='utf-8') as f:
            json.dump({'version': 1, 'queue_config': CONFIG}, f)
        with unittest.mock.patch.object(review_merge, 'merge', return_value=1) as merge:
            code, _, _ = self.run_kit('--root', root, '--repo', REPO, '--pr', '7', '--head', 'a' * 40, '--dry-run')
        self.assertEqual(code, 1)
        args = merge.call_args.args
        self.assertEqual(args[:6], (REPO, 7, CONFIG, '', 'a' * 40, True))


if __name__ == '__main__':
    unittest.main()
