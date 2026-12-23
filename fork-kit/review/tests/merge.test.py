"""`review_kit.py merge` (lib/review_merge.py): one pull request merges only when the head gate would pass its head now,
by the fork's own review rules (.github/fork-pr-queue.json, `enforce`); everything else holds it and merges nothing.

Issue #1287: the merge conveyor merged critical changes with one lens (or none) of the two the `gate` rule asks for,
because nothing judged the head at merge time. The cases are the ones the gardener found (#1265): a critical change with
only the code lens, a critical change with one of its two lenses, a normal change with no lens, a seam-list-only change
(docs/fork/updates.md, "Adding a seam line": it needs the code lens, #1287). And the fail-closed ones: no config or a
config the gate refuses at the base tip, GitHub unreadable, a draft, a closed pull request or a moved head, a failed
merge, an error in the judgement. State: a held run writes nothing to GitHub; a run again judges again; the bare
repository a run makes is gone afterwards, stopped or not.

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

import atexit, inspect, io, json, shutil, subprocess, tempfile, types, unittest, unittest.mock  # noqa: E402

sys.path.insert(0, os.path.join(KIT, 'lib'))
import review_kit  # noqa: E402
import review_merge  # noqa: E402
import head_gate as G  # noqa: E402

REPO = T.REPO
CONFIG = '.github/fork-pr-queue.json'   # the fork's own config and review rules, as main has them
SETTINGS = '.github/fork-review-kit.json'   # the fork's kit settings: they name CONFIG
with open(os.path.join(REPO_ROOT, CONFIG), encoding='utf-8') as _f:
    FORK_CONFIG = _f.read()
with open(os.path.join(REPO_ROOT, SETTINGS), encoding='utf-8') as _f:
    FORK_SETTINGS = _f.read()
# The code that judges, as the tests' base tip holds it: one small file per folder of review_merge.CODE_DIRS, the same
# in the code root the tests run the command with (CODE_ROOT). The real files are checked by
# test_the_code_checked_is_the_code_that_runs.
CODE_DIRS = ('fork-kit/review/lib', 'fork-ci/actions/head-check', 'fork-ci/actions/pr-queue')
CODE = {f'{d}/judge.py': f'# {d}\n' for d in CODE_DIRS}
CODE_ROOT = tempfile.mkdtemp(prefix='review-merge-code-')
atexit.register(shutil.rmtree, CODE_ROOT, True)
for _path, _text in CODE.items():
    os.makedirs(os.path.join(CODE_ROOT, os.path.dirname(_path)), exist_ok=True)
    with open(os.path.join(CODE_ROOT, _path), 'w', encoding='utf-8') as _f:
        _f.write(_text)
PROMPTS = {}
for _lens in json.loads(FORK_CONFIG)['review']['lenses'].values():
    with open(os.path.join(REPO_ROOT, _lens['prompt']), encoding='utf-8') as _f:
        PROMPTS[_lens['prompt']] = _f.read()
LISTED = f'repos/{REPO}/pulls?state=open&per_page=100&base=main'


def answer(code=0, out='', err=''):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


def base_files(config=FORK_CONFIG, **files):
    return {CONFIG: config, SETTINGS: FORK_SETTINGS, **PROMPTS, **CODE, 'apps/server/src/x.ts': 'x\n',
            'fork-ci/actions/x.py': 'y\n', '.github/fork-seams.json': '{}\n', **files}


class Seq(list):
    """A route or listing that answers its items in turn, then its last one again."""


PULL = f'repos/{REPO}/pulls/7'
RESULT = 'fork-ci-result'   # the fork's required check, which the conveyor reads itself (a bypass merges past GitHub's)


FULL = 'fork-full-result'   # the config's label_run_checks: only a full run posts it (#1858, #2024)


def ci_run(n, conclusion='success', app='github-actions', name=RESULT):
    return {'id': n, 'name': name, 'status': 'completed' if conclusion else 'in_progress', 'conclusion': conclusion,
            'app': {'slug': app}}


# A full run's notices (fork-tests.yml's fork_ci_result posts the main commit it tested; an old cheap run posts none).
FULL_RUN = [{'annotation_level': 'notice', 'title': 'tooling tests', 'message': 'chosen'},
            {'annotation_level': 'notice', 'title': 'tested main', 'message': 'a' * 40}]


def ci(head, *runs, notes=FULL_RUN, name=RESULT):
    """The routes of `head`'s fork-ci-result (or `name`) check runs, and of each run's notices (`notes`)."""
    return {f'repos/{REPO}/commits/{head}/check-runs?check_name={name}&filter=all&per_page=100':
            {'total_count': len(runs), 'check_runs': list(runs)},
            **{f'repos/{REPO}/check-runs/{r["id"]}/annotations?per_page=100': notes for r in runs}}


def full(head, *runs):
    """The route of `head`'s fork-full-result check runs."""
    return {f'repos/{REPO}/commits/{head}/check-runs?check_name={FULL}&filter=all&per_page=100':
            {'total_count': len(runs), 'check_runs': list(runs)}}

def pull(head, state='open', merged=False, auto=None):
    """Pull request #7 as the REST API gives it: what a hold reads to turn auto-merge off, or to find it merged."""
    return {'state': state, 'merged': merged, 'auto_merge': auto, 'head': {'sha': head},
            'merge_commit_sha': 'e' * 40 if merged else None}


class Gh:
    """The GitHub the command reads: the default branch, its tip, the open pull requests into it, pull request #7's
    view (head_check.test.py's fake_gh, with its reviews query) and its REST read (open, auto-merge off), one green
    fork-ci-result on its head, `pr merge`,
    which succeeds unless `merge` says otherwise, and `pr merge --disable-auto` (`disarm`). A Seq answers in turn.
    Every call is recorded."""
    def __init__(self, tip, view, listing, routes=None, merge=None, disarm=None):
        self.calls, self.view, self.seen = [], T.fake_gh((0, json.dumps(view))), {}
        self.routes = {f'repos/{REPO}': {'default_branch': 'main'},
                       f'repos/{REPO}/git/ref/heads/main': {'object': {'sha': tip}},
                       PULL: pull(view.get('headRefOid', '')),
                       **ci(view.get('headRefOid', ''), ci_run(1)),
                       **full(view.get('headRefOid', ''), ci_run(9, name=FULL)), **(routes or {})}
        self.listing, self.merge, self.disarm = listing, merge or answer(), disarm or answer()

    def next(self, key, v):
        if isinstance(v, Seq):
            i = self.seen[key] = self.seen.get(key, -1) + 1
            v = v[min(i, len(v) - 1)]
        return v

    def __call__(self, *a, stdin=None):
        self.calls.append(a)
        if a[:2] == ('pr', 'merge'):
            return self.disarm if '--disable-auto' in a else self.next('merge', self.merge)
        if a[:2] == ('pr', 'view') or a[:2] == ('api', 'graphql'):
            return self.view(*a)
        if a[0] == 'api' and len(a) == 2 and a[1] in self.routes:
            v = self.next(a[1], self.routes[a[1]])
            return v if isinstance(v, types.SimpleNamespace) else answer(0, json.dumps(v))
        if a[:3] == ('api', '--paginate', LISTED) and a[3:] == ('--jq', G.LIST_JQ):
            v = self.next('list', self.listing)
            return v if isinstance(v, types.SimpleNamespace) else answer(0, ''.join(json.dumps(x) + '\n' for x in v))
        raise AssertionError(f'unexpected gh call: {a}')

    def merges(self):
        return [a for a in self.calls if a[:2] == ('pr', 'merge') and '--disable-auto' not in a]

    def disarms(self):
        return [a for a in self.calls if a[:2] == ('pr', 'merge') and '--disable-auto' in a]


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

    def run_merge(self, head, lenses=(), *, tip=None, draft=False, listing=None, want=None, dry_run=False,
                  settings=SETTINGS, root=CODE_ROOT, **kw):
        view = T.pr([self.p.post(f'{T.LENS}: {x[0]} · reviewer: x · read at: {x[1]}\n{x[2]}') if len(x) == 3
                     else self.p.lens(x[0], x[1] or head) for x in
                     ((x, None) if isinstance(x, str) else x for x in lenses)], head=head, draft=draft)
        listing = [(7, draft, head, 'main')] if listing is None else listing
        gh, out = Gh(tip or self.tip, view, listing, **kw), []
        code = review_merge.merge(REPO, 7, settings, '', want, dry_run, work=self.work, remote=self.w.remote, gh=gh,
                                  out=out.append, sleep=lambda s: None, root=root)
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

    def test_a_seam_list_only_change_needs_the_code_lens(self):   # docs/fork/updates.md: announce PRs (#1253, #1304)
        head = self.head(**{'.github/fork-seams.json': '{"announced": []}\n'})
        code, out, gh = self.run_merge(head, ['merge-path', 'merge-path'])   # #1253: one lens read twice, no code
        self.assertHeld(code, out, gh, 'required lens without a read: code')
        code, out, gh = self.run_merge(head, ['code'])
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

    def test_a_dry_run_judges_the_review_only_and_merges_nothing(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], dry_run=True, routes=ci(head, ci_run(1, 'failure')))
        self.assertEqual((code, gh.merges()), (review_merge.MERGED, []), out)
        self.assertIn(f'would merge: #7 at {head} (squash)', out)

    # --- the newest fork-ci-result on the head must be green (#1873: a ruleset bypass merges past GitHub's check) ----
    def test_only_a_green_newest_check_merges(self):
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        rows = [
            ('no run yet', [], 'no fork-ci-result run'),
            ('a red run', [ci_run(1, 'failure')], 'is failure'),
            ('a red run after a green one', [ci_run(1), ci_run(2, 'cancelled')], 'is cancelled'),
            ('a newer run still going, listed first', [ci_run(2, None), ci_run(1)], 'is in_progress'),
            ("another App's green", [ci_run(1, app='other')], 'not by GitHub Actions'),
            ('a green re-run after a red one', [ci_run(1, 'failure'), ci_run(2)], None),
        ]
        for name, runs, says in rows:
            with self.subTest(name):
                code, out, gh = self.run_merge(head, ['code'], routes=ci(head, *runs))
                if says is None:
                    self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)
                else:
                    self.assertHeld(code, out, gh, says)
        path = next(iter(ci(head)))
        for bad in (answer(1, '', 'HTTP 502'), {'message': 'x'}, {'total_count': 101, 'check_runs': []}):
            with self.subTest(bad=bad):
                code, out, gh = self.run_merge(head, ['code'], routes={path: bad})
                self.assertHeld(code, out, gh, 'could not read')
        own = json.dumps({**json.loads(FORK_CONFIG), 'required_checks': ['build', 'head_check'],
                          'label_run_checks': []})
        self.tip = self.w.commit(base_files(own))   # a project with its own CI: no such check required, none read
        head = self.w.commit(base_files(own, **{'apps/server/src/x.ts': 'changed\n'}), [self.tip])
        code, out, gh = self.run_merge(head, ['code'], routes=ci(head, ci_run(1, 'failure')))
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)
        # #1157: the config's ci_check names the CI result; the head is judged by it, not by fork-ci-result (green).
        cfg = json.loads(FORK_CONFIG)
        renamed = json.dumps({**cfg, 'ci_check': 'ci-verdict',
                              'required_checks': [c if c != RESULT else 'ci-verdict' for c in cfg['required_checks']]})
        self.tip = self.w.commit(base_files(renamed))
        head = self.w.commit(base_files(renamed, **{'apps/server/src/x.ts': 'changed\n'}), [self.tip])
        verdict = lambda c: ci(head, ci_run(3, c, name='ci-verdict'), name='ci-verdict')
        code, out, gh = self.run_merge(head, ['code'], routes=verdict('failure'))
        self.assertHeld(code, out, gh, 'ci-verdict on')
        code, out, gh = self.run_merge(head, ['code'], routes={**ci(head, ci_run(1, 'failure')), **verdict('success')})
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_a_green_check_that_is_no_full_run_holds(self):
        # #1858: a cheap-tier run (from before every push ran the full run) posts no `tested main`; a full run does.
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        rows = [
            ('a cheap run', [{'annotation_level': 'notice', 'title': 'tooling tests', 'message': 'chosen'}],
             'no full run'),
            ('a warning, not a notice', [{**FULL_RUN[1], 'annotation_level': 'warning'}], 'no full run'),
            ('no commit in it', [{**FULL_RUN[1], 'message': 'none'}], 'no full run'),
            ('unreadable notices', answer(1, '', 'HTTP 502'), 'could not read the notices'),
            ('a full run', FULL_RUN, None),
        ]
        for name, notes, says in rows:
            with self.subTest(name):
                code, out, gh = self.run_merge(head, ['code'], routes=ci(head, ci_run(1), notes=notes))
                if says is None:
                    self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)
                else:
                    self.assertHeld(code, out, gh, says)

    def test_a_check_only_the_full_run_posts_must_be_green_too(self):
        # #2024: the config's label_run_checks (fork-full-result) finish after fork-ci-result; GitHub's ruleset needs
        # them, so a merge called before (or with none at all: a full run from before the check) is refused every pass.
        # The repo's own config names it only from the follow-up PR (#2024 split): this test commits its own.
        cfg = json.loads(FORK_CONFIG)
        labelled = json.dumps({**cfg, 'required_checks': [*dict.fromkeys([*cfg['required_checks'], FULL])],
                               'label_run_checks': [FULL]})
        self.tip = self.w.commit(base_files(labelled))
        head = self.w.commit(base_files(labelled, **{'apps/server/src/x.ts': 'changed\n'}), [self.tip])
        rows = [
            ('none yet, or a run from before the check', [], 'dispatch a head run'),
            ('still going', [ci_run(9, None, name=FULL)], 'is in_progress: wait'),
            ('cancelled', [ci_run(9, 'cancelled', name=FULL)], 'Re-run'),
            ('a red run after a green one', [ci_run(8, name=FULL), ci_run(9, 'failure', name=FULL)], 'is failure'),
            ("another App's green", [ci_run(9, app='other', name=FULL)], 'not by GitHub Actions'),
            ('a green re-run after a cancelled one', [ci_run(8, 'cancelled', name=FULL), ci_run(9, name=FULL)], None),
        ]
        for name, runs, says in rows:
            with self.subTest(name):
                code, out, gh = self.run_merge(head, ['code'], routes=full(head, *runs))
                if says is None:
                    self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)
                else:
                    self.assertHeld(code, out, gh, says)
        code, out, gh = self.run_merge(head, ['code'], routes={next(iter(full(head))): answer(1, '', 'HTTP 502')})
        self.assertHeld(code, out, gh, f'could not read the {FULL} runs')
        own = json.dumps({**json.loads(FORK_CONFIG), 'label_run_checks': []})
        self.tip = self.w.commit(base_files(own))   # a config with none reads none
        head = self.w.commit(base_files(own, **{'apps/server/src/x.ts': 'changed\n'}), [self.tip])
        code, out, gh = self.run_merge(head, ['code'], routes=full(head))
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_a_check_name_with_a_space_ampersand_or_hash_is_read_whole(self):
        # #1858 (the #2024 merge-path lens): unencoded, `&` and `#` cut the query and the check is never found.
        name, calls = 'fork full & result #2', []

        def gh(*a, stdin=None):
            calls.append(a)
            return answer(0, json.dumps({'total_count': 1, 'check_runs': [ci_run(3, name=name)]}))
        run, why = review_merge.newest_run(REPO, 'a' * 40, name, gh)
        self.assertEqual((run and run['id'], why), (3, None))
        self.assertIn('check_name=fork%20full%20%26%20result%20%232&filter=all', calls[0][-1])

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
        code = review_merge.merge(REPO, 7, SETTINGS, '', None, False, work=self.work, remote=self.w.remote, gh=gh,
                                  out=out.append, sleep=lambda s: None, root=CODE_ROOT)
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
        code = review_merge.merge(REPO, 7, SETTINGS, '', None, False, work=self.work, remote=self.w.remote, gh=gh,
                                  out=out.append, sleep=lambda s: None, decide=boom, root=CODE_ROOT)
        self.assertHeld(code, '\n'.join(out), gh, 'the judgement failed: RuntimeError')

    def test_bad_arguments_hold_before_github_is_read(self):
        for repo, head in (('not a repo', None), (REPO, 'abc')):
            with self.subTest(repo=repo, head=head):
                gh, out = Gh(self.tip, {}, []), []
                code = review_merge.merge(repo, 7, SETTINGS, '', head, gh=gh, out=out.append)
                self.assertEqual((code, gh.calls), (review_merge.HELD, []), out)

    def test_a_run_again_judges_again(self):   # no state: the second run reads GitHub afresh
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        first = self.run_merge(head, ['code'])
        self.assertEqual(first[0], review_merge.HELD)
        second = self.run_merge(head, ['merge-path', 'state'])
        self.assertEqual((second[0], len(second[2].merges())), (review_merge.MERGED, 1), second[1])

    # --- owner 12-13: no hold for the round count or a rebased head -------------------------------------------------
    CLEAN = 'blocker: none\nmajor: none'
    MAJOR = 'blocker: none\nmajor: two writers race'

    def three_rounds(self, last):
        """A critical change read in three rounds (the fork's cap is 2): state found a major in rounds 1 and 2, and
        `last` is what state's round-3 read of the head says."""
        one = self.head(**{'fork-ci/actions/x.py': 'one\n'})
        two = self.w.commit(base_files(**{'fork-ci/actions/x.py': 'two\n'}), [one])
        head = self.w.commit(base_files(**{'fork-ci/actions/x.py': 'three\n'}), [two])
        return head, [('merge-path', one, self.CLEAN), ('state', one, self.MAJOR),
                      ('merge-path r2', two, self.CLEAN), ('state r2', two, self.MAJOR),
                      ('merge-path r3', head, self.CLEAN), ('state r3', head, last)]

    def test_round_three_with_a_clean_confirm_read_merges(self):   # #1976: the cap only plans rounds
        head, lenses = self.three_rounds(self.CLEAN)
        code, out, gh = self.run_merge(head, lenses)
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)
        self.assertNotIn('past the cap', out)

    def test_round_three_with_an_open_major_in_the_latest_read_is_held(self):
        head, lenses = self.three_rounds(self.MAJOR)
        code, out, gh = self.run_merge(head, lenses)
        self.assertHeld(code, out, gh, "round 3 of 2; lens state reported a major that no later round cleared")

    def rebase_world(self):
        """A pull request stacked on a parent: parent sets apps/server/src/x.ts to `p`, the read commit on it sets it
        to `r` and changes fork-ci/actions/x.py. Then the parent squash-merged as `tip`: plain merging the read into
        tip conflicts (both changed x.ts since the old base), so only the rebase rule can see it is the same change."""
        parent = self.head(**{'apps/server/src/x.ts': 'p\n'})
        read = self.w.commit(base_files(**{'apps/server/src/x.ts': 'r\n', 'fork-ci/actions/x.py': 'changed\n'}),
                             [parent])
        tip = self.w.commit(base_files(**{'apps/server/src/x.ts': 'p\n'}), [self.tip], 'squash')   # not the parent
        return read, tip

    def lenses_at(self, read):
        return [('merge-path', read), ('state', read), ('code', read)]

    def test_a_rebased_head_with_the_same_patch_merges(self):
        read = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        tip = self.w.commit(base_files(**{'docs/other.md': 'new\n'}), [self.tip])   # the base moved on elsewhere
        head = self.w.commit(base_files(**{'docs/other.md': 'new\n', 'fork-ci/actions/x.py': 'changed\n'}), [tip])
        code, out, gh = self.run_merge(head, [('merge-path', read), ('state', read)], tip=tip)
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_a_rebased_stacked_head_after_the_parent_squash_merged_merges(self):   # #2008 after #2007
        read, tip = self.rebase_world()
        head = self.w.commit(base_files(**{'apps/server/src/x.ts': 'r\n', 'fork-ci/actions/x.py': 'changed\n'}),
                             [tip])
        self.assertNotEqual(head, read)
        first = self.run_merge(head, self.lenses_at(read), tip=tip, dry_run=True)   # runs again: the same answer
        self.assertEqual(first[0], review_merge.MERGED, first[1])
        code, out, gh = self.run_merge(head, self.lenses_at(read), tip=tip)
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)
        self.assertIn('rebased', out)

    def test_a_head_with_a_hunk_the_read_did_not_hold_is_held(self):
        read, tip = self.rebase_world()
        for case, files in (('a new hunk', {'fork-ci/actions/y.py': 'not read\n'}),
                            ('a read hunk changed', {'fork-ci/actions/x.py': 'changed otherwise\n'})):
            with self.subTest(case):
                head = self.w.commit(base_files(**{'apps/server/src/x.ts': 'r\n', 'fork-ci/actions/x.py': 'changed\n',
                                                   **files}), [tip])
                code, out, gh = self.run_merge(head, self.lenses_at(read), tip=tip)
                self.assertHeld(code, out, gh, 'is not the change read at')

    def test_a_rebased_head_that_silently_reverts_a_base_commit_is_held(self):   # #2088
        b0 = self.w.commit(base_files(**{'apps/server/src/auth.ts': 'OLD\n', 'apps/server/src/docs.ts': 'base\n'}),
                           [self.tip])
        p = self.w.commit(base_files(**{'apps/server/src/auth.ts': 'FIXED\n', 'apps/server/src/docs.ts': 'base\n'}),
                          [b0])
        read = self.w.commit(base_files(**{'apps/server/src/auth.ts': 'OLD\n', 'apps/server/src/docs.ts': 'edited\n'}),
                             [p])
        tip = self.w.commit(base_files(**{'apps/server/src/auth.ts': 'FIXED\n', 'apps/server/src/docs.ts': 'base\n'}),
                            [b0], 'security fix on main')
        head = self.w.commit(base_files(**{'apps/server/src/auth.ts': 'OLD\n', 'apps/server/src/docs.ts': 'edited\n'}),
                             [tip])
        code, out, gh = self.run_merge(head, [('code', read)], tip=tip)
        self.assertHeld(code, out, gh, 'is not the change read at')

    # --- fix round 1 of #1289 -----------------------------------------------------------------------------------------
    def test_a_hold_turns_an_armed_auto_merge_off(self):   # else GitHub merges the held head once CI is green
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        armed = {PULL: pull(head, auto={'merge_method': 'squash'})}
        code, out, gh = self.run_merge(head, ['code'], routes=armed)
        self.assertHeld(code, out, gh, 'merge-path')
        self.assertEqual(gh.disarms(), [('pr', 'merge', '7', '--repo', REPO, '--disable-auto')])
        self.assertIn('auto-merge was on: turned it off', out)

    def test_a_hold_says_when_auto_merge_could_not_be_turned_off(self):
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        armed = {PULL: pull(head, auto={'merge_method': 'squash'})}
        code, out, gh = self.run_merge(head, ['code'], routes=armed, disarm=answer(1, '', 'HTTP 502'))
        self.assertHeld(code, out, gh, 'turning it off failed (HTTP 502)')
        self.assertIn('--disable-auto', out)

    def test_a_hold_turns_auto_merge_off_when_github_does_not_say_whether_it_is_on(self):
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], routes={PULL: answer(1, '', 'HTTP 500')})
        self.assertHeld(code, out, gh, 'could not read whether auto-merge is on')
        self.assertEqual(len(gh.disarms()), 1)

    def test_a_hold_leaves_auto_merge_alone_when_it_is_off(self):
        head = self.head(**{'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'])
        self.assertHeld(code, out, gh, 'merge-path')
        self.assertEqual(gh.disarms(), [])
        self.assertNotIn('auto-merge', out)

    def test_the_forks_ready_command_arms_no_auto_merge(self):   # an armed auto-merge never runs this judgement
        ready = json.loads(FORK_CONFIG)['ready_command']
        self.assertNotIn('--auto', ready.split())
        self.assertIn('review_kit.py merge', ready)
        self.assertIn(f'--settings {SETTINGS}', ready)
        with open(os.path.join(KIT, 'SKILL.md'), encoding='utf-8') as f:
            skill = ' '.join(f.read().split())
        self.assertIn('the ready command must not arm auto-merge', skill)
        self.assertIn("never from the pull request's worktree", skill)

    def test_code_that_is_not_the_base_tips_holds(self):   # a PR's worktree judging itself, or a stale checkout
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        mine = tempfile.mkdtemp(prefix='review-merge-mine-')
        self.addCleanup(shutil.rmtree, mine, True)
        shutil.copytree(CODE_ROOT, mine, dirs_exist_ok=True)
        with open(os.path.join(mine, 'fork-kit/review/lib/judge.py'), 'a', encoding='utf-8') as f:
            f.write('MERGE_ANYWAY = True\n')   # the pull request's own copy of the judging code
        code, out, gh = self.run_merge(head, ['code'], root=mine)
        self.assertHeld(code, out, gh, "the code that runs this is not the base tip's (fork-kit/review/lib/judge.py")
        self.assertIn("never from a pull request's worktree", out)
        with open(os.path.join(mine, 'fork-ci/actions/pr-queue/extra.py'), 'w', encoding='utf-8') as f:
            f.write('x = 1\n')   # a file the base tip does not have
        code, out, gh = self.run_merge(head, ['code'], root=mine)
        self.assertHeld(code, out, gh, 'fork-ci/actions/pr-queue/extra.py')
        stale = self.w.commit(base_files(**{'fork-ci/actions/head-check/judge.py': '# newer\n'}))
        head = self.w.commit(base_files(**{'fork-ci/actions/head-check/judge.py': '# newer\n',
                                           'apps/server/src/x.ts': 'changed\n'}), [stale])
        code, out, gh = self.run_merge(head, ['code'], tip=stale)   # main moved on; the checkout did not
        self.assertHeld(code, out, gh, 'fork-ci/actions/head-check/judge.py differ')

    def test_the_kit_settings_come_from_the_base_tip(self):   # the head's settings cannot pick a looser config
        loose = json.loads(FORK_CONFIG)
        loose['review']['rules'][0]['lenses'] = ['code']
        loose['review']['min_lenses'] = {'critical': 1, 'normal': 1, 'light': 0}
        head = self.head(**{SETTINGS: json.dumps({'version': 1, 'queue_config': '.github/loose.json'}),
                            '.github/loose.json': json.dumps(loose), 'fork-ci/actions/x.py': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'])
        self.assertHeld(code, out, gh, 'merge-path')
        # The tip's settings name another config path: that one judges.
        other = self.w.commit({**{k: v for k, v in base_files().items() if k != CONFIG},
                               SETTINGS: json.dumps({'version': 1, 'queue_config': '.github/q.json'}),
                               '.github/q.json': FORK_CONFIG})
        head = self.w.commit({**{k: v for k, v in base_files().items() if k != CONFIG},
                              SETTINGS: json.dumps({'version': 1, 'queue_config': '.github/q.json'}),
                              '.github/q.json': FORK_CONFIG, 'apps/server/src/x.ts': 'changed\n'}, [other])
        code, out, gh = self.run_merge(head, ['code'], tip=other)
        self.assertEqual((code, len(gh.merges())), (review_merge.MERGED, 1), out)

    def test_without_settings_the_held_line_names_the_forks_settings_file(self):   # the documented call
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], settings=None)
        self.assertHeld(code, out, gh, 'has no config .github/pr-queue.json')
        self.assertIn(f'pass --settings {SETTINGS}', out)

    def test_a_push_during_the_judgement_holds(self):   # the head is read again right before the merge call
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        newer = self.w.commit(base_files(**{'apps/server/src/x.ts': 'changed again\n'}), [head])
        code, out, gh = self.run_merge(head, ['code'], listing=Seq([[(7, False, head, 'main')],
                                                                    [(7, False, newer, 'main')]]))
        self.assertHeld(code, out, gh, f'after the judgement: #7 is at {newer[:12]} now')

    def test_a_base_tip_that_moved_during_the_judgement_holds(self):   # its rules were not the ones judged
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        moved = {f'repos/{REPO}/git/ref/heads/main': Seq([{'object': {'sha': self.tip}}, {'object': {'sha': 'd' * 40}}])}
        code, out, gh = self.run_merge(head, ['code'], routes=moved)
        self.assertHeld(code, out, gh, f'main moved from {self.tip[:12]} to dddddddddddd')

    def test_a_merge_gh_reports_failed_that_github_made_is_merged(self):   # a timeout after GitHub merged
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], merge=answer(124, '', 'gh pr timed out after 120 s'),
                                       routes={PULL: pull(head, state='closed', merged=True)})
        self.assertEqual(code, review_merge.MERGED, out)
        self.assertIn(f'merged: #7 at {head} (merge commit {"e" * 40})', out)
        self.assertNotIn('held', out)

    def test_a_run_again_after_the_merge_says_merged(self):   # not "closed, merged or into another branch"
        head = self.head(**{'apps/server/src/x.ts': 'changed\n'})
        code, out, gh = self.run_merge(head, ['code'], listing=[], routes={PULL: pull(head, 'closed', True)})
        self.assertEqual((code, gh.merges(), gh.disarms()), (review_merge.MERGED, [], []), out)
        self.assertIn(f'merged: #7 at {head}', out)
        other = 'f' * 40   # merged, but not at the head the caller asked for
        code, out, gh = self.run_merge(head, ['code'], listing=[], want=other, routes={PULL: pull(head, 'closed', True)})
        self.assertEqual(code, review_merge.HELD, out)
        self.assertIn(f'it was merged at {head[:12]}', out)

    def test_gh_calls_time_out(self):   # a hung gh holds instead of hanging the run
        def hang(*a, **kw):
            raise subprocess.TimeoutExpired(a[0], kw.get('timeout'))
        with unittest.mock.patch.object(review_merge.subprocess, 'run', side_effect=hang) as run:
            r = review_merge.gh_run('pr', 'merge', '7')
        self.assertEqual(run.call_args.kwargs['timeout'], review_merge.GH_TIMEOUT)
        self.assertEqual(r.returncode, 124)
        self.assertIn('timed out', G.said(r))
        self.assertIs(inspect.signature(review_merge.merge).parameters['gh'].default, review_merge.gh_run)

    def test_the_code_checked_is_the_code_that_runs(self):   # every module the command loads is in CODE_DIRS
        self.assertEqual(review_merge.ROOT, REPO_ROOT)
        loaded = {os.path.relpath(os.path.dirname(os.path.abspath(m.__file__)), REPO_ROOT)
                  for m in list(sys.modules.values()) if getattr(m, '__file__', None)
                  and os.path.abspath(m.__file__).startswith(REPO_ROOT + os.sep) and not m.__file__.endswith('.test.py')}
        self.assertTrue(loaded, 'the command loads its modules from the checkout')
        self.assertEqual(review_merge.CODE_DIRS, CODE_DIRS)
        self.assertLessEqual(loaded, set(CODE_DIRS))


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

    def test_the_working_trees_settings_are_not_read(self):   # they are read at the base tip, by review_merge
        root = tempfile.mkdtemp(prefix='review-merge-root-')
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, '.github'))
        with open(os.path.join(root, '.github', 'review-kit.json'), 'w', encoding='utf-8') as f:
            json.dump({'version': 1, 'queue_config': '.github/loose.json'}, f)
        cwd = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        for argv, settings in (([], None), (['--settings', SETTINGS], SETTINGS)):
            with self.subTest(argv=argv), unittest.mock.patch.object(review_merge, 'merge', return_value=1) as merge:
                code, _, _ = self.run_kit(*argv, '--repo', REPO, '--pr', '7', '--head', 'a' * 40, '--dry-run')
                self.assertEqual(code, 1)
                self.assertEqual(merge.call_args.args[:6], (REPO, 7, settings, '', 'a' * 40, True))
        code, _, err = self.run_kit('--root', root, '--repo', REPO, '--pr', '7')
        self.assertEqual(code, 2)
        self.assertIn('unknown option --root', err)

if __name__ == '__main__':
    unittest.main()
