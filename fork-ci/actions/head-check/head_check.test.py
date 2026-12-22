"""Tests of head_check.py (run: python3 fork-ci/actions/head-check/head_check.test.py).

The check fails a pull request head that is not the change its review read, with the merge queue's own rules
(../pr-queue: lens.py, pr_queue.holds, config.py). For each rule: what passes, what fails, and what a re-run, a stop
half-way or old or empty state does.

Real commits in a temporary World: a local bare repository stands in for GitHub, the checkout is GitHub's merge commit
of the pull request, `gh` is a fake, and nothing here can reach the network or a real gh login (the guard below fails
the whole run if anything starts the real `gh`).
"""
# The bare-checkout variant skips the merge-commit test (it has no checkout to detach). The CI runner records each
# skipped test by name and it must be exactly this one (.github/scripts/fork-ci-tests.cjs).
# fork-ci: may skip SameChangeBare.test_a_checkout_that_is_not_a_merge_commit_is_refused
import atexit, os, shlex, shutil, sys, tempfile

# --- guard: first, before anything can start gh or git ------------------------------------------------------------
sys.dont_write_bytecode = True   # no __pycache__ next to the scripts
_GUARD = tempfile.mkdtemp(prefix='head-check-guard-')
_GH_RAN = os.path.join(_GUARD, 'gh-ran')
os.makedirs(os.path.join(_GUARD, 'bin'))
os.makedirs(os.path.join(_GUARD, 'gh-config'))
with open(os.path.join(_GUARD, 'bin', 'gh'), 'w') as _f:
    _f.write(f'#!/bin/sh\necho "$*" >> {shlex.quote(_GH_RAN)}\n'
             'echo "head_check.test.py: a test started the real gh" >&2\nexit 97\n')
os.chmod(os.path.join(_GUARD, 'bin', 'gh'), 0o755)
os.environ['PATH'] = os.path.join(_GUARD, 'bin') + os.pathsep + os.environ.get('PATH', '')
for _k in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'GH_HOST',
           'GITHUB_STEP_SUMMARY', 'GITHUB_OUTPUT'):
    os.environ.pop(_k, None)
os.environ.update(GH_CONFIG_DIR=os.path.join(_GUARD, 'gh-config'), GIT_ALLOW_PROTOCOL='file',
                  GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0')


def _gh_never_ran():
    ran = None
    if os.path.exists(_GH_RAN):
        with open(_GH_RAN) as f:
            ran = f.read()
    shutil.rmtree(_GUARD, ignore_errors=True)
    if ran is not None:
        print(f'FAILED: a test started the real gh: {ran[:500]}', file=sys.stderr)
        sys.stderr.flush()
        os._exit(97)   # unittest may have said OK: this exit code is the answer


atexit.register(_gh_never_ran)

import json, re, subprocess, time, types, unittest, unittest.mock  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import head_check as H  # noqa: E402
import head_gate  # noqa: E402
import config  # noqa: E402  (../pr-queue, put on the path by head_check)
import lens  # noqa: E402
import pr_queue  # noqa: E402

REPO = 'owner/proj'
CONFIG_PATH = '.github/pr-queue.json'
CFG_RAW = {
    'required_checks': ['build', 'review-check'], 'merge_method': 'squash', 'delete_branch': True,
    'bot_logins': ['review-bot'], 'lens_author_associations': ['OWNER', 'COLLABORATOR'],
    'override': {'prefix': 'tool ready --head', 'author_association': 'OWNER'},
    'ready_command': 'tool ready {pr}', 'push_command': 'tool push', 'lens_format_doc': 'docs/review.md',
    'head_check': 'review-check',
}
CFG = config.parse(json.dumps(CFG_RAW))
with open(os.path.join(HERE, '..', 'pr-queue', 'review.vectors.json'), encoding='utf-8') as _f:
    REVIEW_BLOCK = json.load(_f)['configs']['basic']   # the shared vectors' rules: critical data, light docs, normal code
PROMPTS = {x['prompt']: f'{n}\n' for n, x in REVIEW_BLOCK['lenses'].items()}   # the lens prompt files it names
LENS = 'lens'   # built at run time: no line of this file starts with the lens marker
A, B, C = 'a1' * 20, 'b2' * 20, 'c3' * 20
GIT_ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}


def review(cfg=CFG, log=None):
    return lens.Review(cfg.bot_logins, cfg.override_prefix, cfg.override_association, cfg.lens_author_associations,
                       log=log or (lambda text: None))


class Posts:
    """Comments with rising createdAt, as GitHub lists them."""
    def __init__(self):
        self.n = 0

    def post(self, body, assoc='OWNER', login='owner', edited=False, hidden=False):
        self.n += 1
        return {'body': body, 'author': {'login': login}, 'authorAssociation': assoc, 'includesCreatedEdit': edited,
                'isMinimized': hidden, 'createdAt': f'2026-11-14T01:{self.n:02d}:00Z',
                'url': f'https://github.com/{REPO}/pull/7#issuecomment-{self.n}'}

    def lens(self, name, sha, **kw):
        return self.post(f'{LENS}: {name} · reviewer: x · read at: {sha}\nfindings: none', **kw)

    def override(self, sha, **kw):
        return self.post(f'tool ready --head {sha}: read it myself', **kw)


def pr(comments=(), head=A, draft=False, reviews=()):
    return {'isDraft': draft, 'headRefOid': head, 'comments': list(comments), 'reviews': list(reviews)}


class FakeCheckout:
    """A checkout whose HEAD merges `head` into `base` and that knows no history: every git call fails, so only a head
    that is the read commit itself can pass (pr_queue.holds finds no tree and no parents)."""
    holder = 'the checkout merges'
    until = limit = None

    def late(self):
        return False

    def __init__(self, head=A, base=C, parents=None):
        self.parents = parents if parents is not None else (base, head)

    def merge_parents(self):
        return self.parents

    def git(self, *a):
        return types.SimpleNamespace(returncode=1, stdout='', stderr='no history here')

    def has(self, sha):
        return True

    fetch = has


def lines(n=30, extra=None, at=None):
    out = [f'line{i}' for i in range(1, n + 1)]
    if extra:
        out[at:at] = extra
    return '\n'.join(out) + '\n'


LOCATIONS = {}   # path -> the arguments that name it: a checkout (--path) or, bare, the gate's repository (--bare ...)
TIP = {}   # 'sha': the default branch's tip fake_gh names (H.default_tip): the base of the newest checkout


class World:
    """"GitHub" (a bare repository that serves any commit by sha), a work clone that builds commits, and what the check
    reads: the job's checkout (GitHub's merge commit of a head into a base, fetched and checked out as actions/checkout
    does) or, `bare`, the gate's bare repository (head_gate.py fetched the base and the head into it by sha). Every rule
    test runs in both modes (the *Bare classes): one rule path, two ways to reach the commits."""
    def __init__(self, bare=False):
        self.bare = bare
        self.dir = tempfile.mkdtemp(prefix='head-check-world-')
        self.remote, self.work = os.path.join(self.dir, 'github.git'), os.path.join(self.dir, 'work')
        self.co = os.path.join(self.dir, 'checkout')
        self.git(self.dir, 'init', '-q', '--bare', '-b', 'main', self.remote)
        self.git(self.remote, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
        self.git(self.dir, 'init', '-q', '-b', 'main', self.work)
        self.git(self.work, 'remote', 'add', 'origin', self.remote)
        self.n = 0

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def git(cwd, *a):
        r = subprocess.run(['git', *a], cwd=cwd, text=True, capture_output=True, env={**os.environ, **GIT_ENV})
        if r.returncode != 0:
            raise RuntimeError(f'git {a}: {r.stderr}')
        return r.stdout.strip()

    def commit(self, files, parents=(), msg='c'):
        for name in os.listdir(self.work):
            if name != '.git':
                p = os.path.join(self.work, name)
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        for path, text in files.items():   # a bytes path: a file name that need not be UTF-8
            where = os.path.join(os.fsencode(self.work) if isinstance(path, bytes) else self.work, path)
            os.makedirs(os.path.dirname(where), exist_ok=True)
            with open(where, 'w') as f:
                f.write(text)
        self.git(self.work, 'add', '-A')
        tree = self.git(self.work, 'write-tree')
        sha = self.git(self.work, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', msg)
        self.n += 1
        self.git(self.work, 'push', '-q', 'origin', f'{sha}:refs/keep/{self.n}')
        return sha

    def merge(self, head, base, files=None):
        """What `gh pr update-branch` makes: (parents head, base), git's clean merge, or exactly `files`."""
        if files is not None:
            return self.commit(files, [head, base], 'Merge main')
        tree = self.git(self.work, 'merge-tree', '--write-tree', head, base).split()[0]
        sha = self.git(self.work, 'commit-tree', tree, '-p', head, '-p', base, '-m', 'Merge main')
        self.n += 1
        self.git(self.work, 'push', '-q', 'origin', f'{sha}:refs/keep/{self.n}')
        return sha

    def checkout(self, base, head):
        """The job's checkout: GitHub's merge commit (parents base, head), with base and head's history and nothing
        else (no ref reaches a commit the head dropped). Returns the checkout's path. Bare: the gate's repository with
        base and head fetched by sha, as head_gate.judge makes it."""
        if self.bare:
            path, why = head_gate.bare_repository(self.dir, 'gate')
            assert path, why
            why = head_gate.fetch(H.Checkout(path, bare=(base, head), remote=self.remote), base, head)
            assert why is None, why
            LOCATIONS[path] = ['--bare', '--path', path, '--base', base, '--head', head, '--remote', self.remote]
            return path
        tree = self.git(self.work, 'merge-tree', '--write-tree', '--allow-unrelated-histories', base, head).split()[0]
        merge = self.git(self.work, 'commit-tree', tree, '-p', base, '-p', head, '-m', 'GitHub merge')
        self.git(self.work, 'push', '-q', '-f', 'origin', f'{merge}:refs/pull/7/merge')
        shutil.rmtree(self.co, ignore_errors=True)
        self.git(self.dir, 'init', '-q', '-b', 'main', self.co)
        self.git(self.co, 'remote', 'add', 'origin', self.remote)
        self.git(self.co, 'fetch', '-q', '--no-tags', 'origin', '+refs/pull/7/merge:refs/remotes/pull/7/merge')
        self.git(self.co, 'checkout', '-q', '--detach', merge)
        LOCATIONS[self.co] = ['--path', self.co]
        TIP['sha'] = base
        return self.co

    def git_dir(self, path):
        return path if self.bare else os.path.join(path, '.git')


def base_files(cfg_raw=CFG_RAW, **files):
    return {CONFIG_PATH: json.dumps(cfg_raw), 'x.py': lines(), **files}


def tip_answer(sha):
    return 0, json.dumps({'data': {'repository': {'defaultBranchRef': {'name': 'main', 'target': {'oid': sha}}}}})


def fake_gh(*answers, calls=None, flags=None, tip=None):
    """gh that answers `pr view` with each answer in turn (the last one repeats): (code, stdout). flags: the answers to
    the queries for the reviews' flags and inline comments (pr_queue.review_flags), in turn; none left: it fails. Not
    given: a pull request without a review or an inline comment. tip: the default branch's tip (H.default_tip), a sha
    or the answers in turn (code, stdout); not given: the base of the newest checkout (TIP)."""
    calls = [] if calls is None else calls
    views, flags = [], None if flags is None else list(flags)
    tips = [tip] if isinstance(tip, str) else None if tip is None else list(tip)
    queries = [f'query={q}' for q in (pr_queue.REVIEW_FLAGS_QUERY, pr_queue.MORE_COMMENTS_QUERY)]

    def gh(*a):
        calls.append(a)
        if a[:2] == ('api', 'graphql') and f'query={H.TIP_QUERY}' in a:
            assert a[-2:] == ('-f', f'name={REPO.split("/")[1]}'), a
            answer = tips[0] if tips and len(tips) == 1 else tips.pop(0) if tips else TIP['sha']
            code, out = tip_answer(answer) if isinstance(answer, str) else answer
            return types.SimpleNamespace(returncode=code, stdout=out, stderr='boom' if code else '')
        if a[:2] == ('api', 'graphql') and any(q in a for q in queries):
            code, out = flags_page() if flags is None else flags.pop(0) if flags else (1, '')
            return types.SimpleNamespace(returncode=code, stdout=out, stderr='boom' if code else '')
        if a[:2] != ('pr', 'view'):
            raise AssertionError(f'gh must only read: {a}')
        views.append(a)
        code, out = answers[min(len(views) - 1, len(answers) - 1)]
        return types.SimpleNamespace(returncode=code, stdout=out, stderr='boom' if code else '')
    return gh


def gh_review(body, n=1):
    """A review as gh pr view prints it (issue #56): includesCreatedEdit false whether or not it was edited, because
    gh never asks GitHub for it on reviews; no isMinimized, no url."""
    return {'id': f'PRR_{n}', 'body': body, 'author': {'login': 'owner'}, 'authorAssociation': 'OWNER',
            'includesCreatedEdit': False, 'submittedAt': f'2026-11-14T02:{n % 60:02d}:00Z', 'state': 'COMMENTED'}


def inline_node(body, when='2026-11-14T03:00:00Z', n=1, **change):
    """An inline review comment (on a line of the diff) as the queue's query gives it. gh pr view lists none."""
    return {'state': 'SUBMITTED', 'body': body, 'createdAt': when, 'publishedAt': when, 'includesCreatedEdit': False,
            'isMinimized': False, 'url': f'https://github.com/{REPO}/pull/7#discussion_r{n}',
            'authorAssociation': 'OWNER', 'author': {'__typename': 'User', 'login': 'owner'}, **change}


def inline_page(nodes=(), more=None):
    return {'pageInfo': {'hasNextPage': more is not None, 'endCursor': more}, 'nodes': list(nodes)}


def flags_page(*reviews, edited=False, more=None, inline=(), inline_more=None):
    """One page of the queue's reviews query. inline: inline comments (inline_node), under a review of their own that
    gh pr view does not list; inline_more: the endCursor of that review's next page of them."""
    nodes = [{'id': r['id'], 'includesCreatedEdit': edited, 'isMinimized': False, 'url': f'https://x/{r["id"]}',
              'author': {'__typename': 'User', 'login': 'owner'}, 'comments': inline_page()} for r in reviews]
    if inline or inline_more:
        nodes.append({'id': 'PRR_inline', 'includesCreatedEdit': False, 'isMinimized': False, 'url': 'https://x/i',
                      'author': {'__typename': 'User', 'login': 'owner'}, 'comments': inline_page(inline, inline_more)})
    return 0, json.dumps({'data': {'repository': {'pullRequest': {'reviews': {
        'pageInfo': {'hasNextPage': more is not None, 'endCursor': more}, 'nodes': nodes}}}}})


def more_comments_page(nodes=(), more=None):
    return 0, json.dumps({'data': {'node': {'comments': inline_page(nodes, more)}}})


def pr_reads(calls):
    """The gh calls that read the pull request: all but the default branch's tip (H.default_tip)."""
    return [c[:2] for c in calls if f'query={H.TIP_QUERY}' not in c]


def run_cli(path, gh, *extra, env=None, sleeps=None, config_path=CONFIG_PATH):
    out = []
    code = H.cli(['--repo', REPO, '--pr', '7', '--config', config_path, *LOCATIONS[path], *extra], env=env or {}, gh=gh,
                 sleep=(sleeps.append if sleeps is not None else lambda s: None), out=out.append)
    return code, '\n'.join(out)


# --- the review rules, on a checkout whose merge commit merges the head GitHub reports ----------------------------
class Rules(unittest.TestCase):
    def setUp(self):
        self.p = Posts()

    def verdict(self, comments, head=A, required='', **kw):
        names, problems = H.required_names(required)
        self.assertEqual(problems, [])
        return H.verdict(pr(comments, head=head, **{k: v for k, v in kw.items() if k == 'draft'}), review(),
                         kw.get('checkout') or FakeCheckout(head), names, kw.get('pass_drafts', False))

    def test_every_lens_read_the_head_passes(self):
        ok, why, rows = self.verdict([self.p.lens('correctness', A), self.p.lens('design', A)])
        self.assertTrue(ok, why)
        self.assertEqual([(name, good) for name, good, _ in rows], [('correctness', True), ('design', True)])

    def test_no_lens_comments_passes_unless_a_lens_is_required(self):   # empty state
        ok, why, rows = self.verdict([self.p.post('looks fine, thanks')])
        self.assertTrue(ok, why)
        self.assertEqual(rows, [])
        ok, why, rows = self.verdict([], required='correctness')
        self.assertFalse(ok)
        self.assertIn('correctness', why)
        self.assertEqual(rows, [('correctness', False,
                                 'required: no lens comment of a counted author has this name (lenses found: none)')])

    def test_a_required_lens_must_be_among_the_reads(self):
        ok, why, _ = self.verdict([self.p.lens('correctness', A)], required='correctness\nsecurity')
        self.assertFalse(ok)
        self.assertIn('security', why)
        ok, why, rows = self.verdict([self.p.lens('Correctness r2', A), self.p.lens('security', A)],
                                     required='correctness\nsecurity')
        self.assertTrue(ok, why)
        self.assertIn(('correctness (required)', True), [(n, g) for n, g, _ in rows])

    def test_a_required_lens_name_may_hold_a_comma(self):   # one name per line, trimmed, blank lines skipped
        names, problems = H.required_names('\n  data-integrity (DI-1, DI-2)  \r\n\n security\n')
        self.assertEqual((names, problems), ({'data-integrity (di-1, di-2)': 'data-integrity (DI-1, DI-2)',
                                              'security': 'security'}, []))
        ok, why, _ = self.verdict([self.p.lens('data-integrity (DI-1, DI-2)', A), self.p.lens('security', A)],
                                  required='data-integrity (DI-1, DI-2)\nsecurity')
        self.assertTrue(ok, why)

    def test_a_required_name_no_comment_has_is_named_with_the_lenses_found(self):   # a typo fails, and says why
        ok, why, rows = self.verdict([self.p.lens('correctness', A), self.p.lens('security', A)],
                                     required='correctness\nsecurty')
        self.assertFalse(ok)
        self.assertIn('required lens without a read: securty', why)
        self.assertIn('one name per line', why)
        self.assertIn('lenses found: correctness, security', why)
        self.assertEqual(rows[0], ('securty', False, 'required: no lens comment of a counted author has this name '
                                                     '(lenses found: correctness, security)'))

    def test_a_required_lens_that_reads_nothing_fails(self):
        ok, _, rows = self.verdict([self.p.lens('correctness', A[:12])], required='correctness')
        self.assertFalse(ok)
        self.assertEqual(rows[0][:2], ('correctness (required)', False))

    def test_lens_names_that_name_no_lens_are_refused(self):
        for text in ('<lens>', 'r2', 're-check', '***'):
            with self.subTest(text=text):
                self.assertTrue(H.required_names(text)[1])

    def test_a_draft_passes_only_when_drafts_pass(self):
        stale = [self.p.lens('correctness', B)]
        self.assertTrue(self.verdict(stale, draft=True, pass_drafts=True)[0])
        ok, _, _ = self.verdict(stale, draft=True, checkout=FakeCheckout(A))
        self.assertFalse(ok)

    def test_lenses_on_different_commits_fail(self):
        ok, why, rows = self.verdict([self.p.lens('a', A), self.p.lens('b', B)])
        self.assertFalse(ok)
        self.assertIn('did not all read one head', why)
        self.assertEqual({good for _, good, _ in rows}, {False})

    def test_a_short_sha_reads_nothing(self):   # a later push can share the prefix
        ok, _, rows = self.verdict([self.p.lens('correctness', A[:7])])
        self.assertFalse(ok)
        self.assertIn(lens.SHORT, rows[0][2])

    def test_an_edited_lens_reads_nothing_until_it_posts_again(self):
        ok, _, rows = self.verdict([self.p.lens('correctness', A, edited=True)])
        self.assertFalse(ok)
        self.assertIn(lens.EDITED, rows[0][2])
        self.assertTrue(self.verdict([self.p.lens('correctness', A, edited=True), self.p.lens('correctness', A)])[0])

    def test_a_missing_edit_field_reads_nothing(self):   # fail closed: GitHub did not say "never edited"
        post = self.p.lens('correctness', A)
        del post['includesCreatedEdit']
        self.assertFalse(self.verdict([post])[0])

    def test_a_hidden_lens_reads_nothing(self):
        ok, _, rows = self.verdict([self.p.lens('correctness', A, hidden=True)])
        self.assertFalse(ok)
        self.assertIn(lens.HIDDEN, rows[0][2])

    def test_a_strangers_lens_neither_reads_nor_blocks(self):   # anyone can comment on a public repository
        for assoc in ('NONE', 'CONTRIBUTOR', 'FIRST_TIME_CONTRIBUTOR', None):
            with self.subTest(assoc=assoc):
                stale = self.p.lens('correctness', B, assoc=assoc, login='stranger')
                self.assertTrue(self.verdict([self.p.lens('correctness', A), stale])[0])
                ok, why, _ = self.verdict([self.p.lens('correctness', A, assoc=assoc)], required='correctness')
                self.assertFalse(ok, f'{assoc} vouched for a head')

    def test_a_bot_counts_for_nothing_even_as_owner(self):
        for login in ('review-bot', 'Review-Bot', 'helper[bot]'):
            with self.subTest(login=login):
                self.assertTrue(self.verdict([self.p.lens('correctness', A), self.p.lens('x', B, login=login)])[0])

    def test_an_old_format_report_reads_nothing(self):   # old state: reports from before the fixed grammar
        for body in (f'## Correctness {LENS}\nread at: {A}', f'Review (correctness) read at: {A}',
                     f'```\n{LENS}: correctness · read at: {A}\n```', f'covered: all\n{LENS}: correctness'):
            with self.subTest(body=body):   # each carries the lens marker: a lens report, broken, so it blocks
                ok, _, rows = self.verdict([self.p.lens('correctness', A), self.p.post(body)])
                self.assertFalse(ok)
                self.assertIn(lens.NO_HEADER, ' '.join(name for name, _, _ in rows))

    def test_a_look_alike_without_the_lens_marker_passes_and_is_named(self):   # issue #865
        for body in (f'## Correctness {LENS}\nsafe to merge: yes', 'covered: all\nchecks: ran the tests',
                     f'## {LENS.title()} A\nblocker: none\nmajor: none'):
            with self.subTest(body=body):
                ok, why, rows = self.verdict([self.p.lens('correctness', A), self.p.post(body)])
                self.assertTrue(ok, why)
                self.assertEqual([(name.split(' (')[0], good) for name, good, _ in rows],
                                 [('correctness', True), (lens.NOT_LENS, H.WARN)])   # passes, but never green
                self.assertIn(lens.NO_MARKER, rows[1][2])
                ok, why, rows = self.verdict([self.p.post(body)])   # alone: no lens comments, still named
                self.assertTrue(ok, why)
                self.assertEqual([(name.split(' (')[0], good) for name, good, _ in rows], [(lens.NOT_LENS, H.WARN)])
                ok, why, rows = self.verdict([self.p.post(body)], required='correctness')   # fail closed
                self.assertFalse(ok)
                self.assertTrue(why.startswith(H.marker_hint(1)), why)   # the fix first, with the header line
                self.assertIn(lens.REPOST, why)
                self.assertNotIn('required-lenses', why, 'no config hint when a look-alike is there')
        ok, why, _ = self.verdict([self.p.post('Thanks')], required='correctness')   # no look-alike: the config hint
        self.assertFalse(ok)
        self.assertIn('check it in required-lenses', why)
        self.assertNotIn(lens.REPOST, why)

    def test_an_unmarked_look_alike_with_an_open_finding_still_fails(self):   # issue #865 round 1
        for body in (f'## {LENS.title()} correctness, round 2\nblocker: a re-run loses data\nmajor: none',
                     f'## {LENS.title()} correctness, round 2\nverdict: not safe to merge',
                     'covered: all\nchecks: ran the tests\nmajor: the retry drops a row'):
            with self.subTest(body=body):
                for comments in ([self.p.lens('correctness', A), self.p.post(body)],
                                 [self.p.post(body), self.p.lens('correctness', A)]):
                    ok, why, rows = self.verdict(comments, required='correctness')
                    self.assertFalse(ok, 'an older or newer clean read never lets it through')
                    self.assertTrue(why.startswith(H.marker_hint(1)), why)
                    self.assertEqual([good for _, good, _ in rows], [False, False], 'no one head while it holds')
                    self.assertEqual(sum(lens.NO_MARKER in name for name, _, _ in rows), 1, rows)
                ok, why, rows = self.verdict([self.p.post(body)])   # no required lens: still held
                self.assertFalse(ok, why)
                self.assertTrue(why.startswith(H.marker_hint(1)), why)
                self.assertEqual([name.split(' (')[0] for name, _, _ in rows], [lens.NO_HEADER])
                ok, why, _ = self.verdict([self.p.post(body)], required='correctness')
                self.assertFalse(ok)
                self.assertTrue(why.startswith(H.marker_hint(1)), why)
                self.assertNotIn('required-lenses', why)

    def test_not_safe_under_the_heading_or_in_a_sentence_still_fails(self):   # issue #865 round 2: main blocked these
        for body in (f'## {LENS.title()} merge-path, round 2\n\nNot safe to merge: the gate passes an unread head.',
                     '## Merge-path review\n\nNOT SAFE TO MERGE\n\ncovered: x\nchecks: y',
                     f'## {LENS.title()} correctness, round 2\n\n**NOT SAFE to merge**\n\ncovered: x\nchecks: y',
                     f'## {LENS.title()} correctness, round 2\n\ncovered: x\nchecks: y\n\nNot safe to merge: no.'):
            for required in ('correctness', ''):
                with self.subTest(body=body, required=required):
                    comments = [self.p.lens('correctness', A), self.p.post(body)]
                    ok, why, rows = self.verdict(comments, required=required)
                    self.assertFalse(ok, 'a clean read of the head never lets it through')
                    self.assertNotIn(lens.NOT_LENS, ' '.join(name for name, _, _ in rows))
                    self.assertEqual(self.verdict(comments, required=required), (ok, why, rows), 'run again')
        prose = (f'## {LENS.title()} correctness, round 2\n\ncovered: x\nchecks: y\n\n'
                 'The old code was not safe to run twice.')
        ok, why, rows = self.verdict([self.p.lens('correctness', A), self.p.post(prose)], required='correctness')
        self.assertTrue(ok, why)
        self.assertEqual([good for _, good, _ in rows], [True, H.WARN])

    def test_a_held_reason_says_the_fix_and_the_way_out_once(self):   # round 2: "post a NEW comment" was there twice
        body = f'## {LENS.title()} correctness, round 2\nblocker: a re-run loses data\nmajor: none'
        for required in ('correctness', 'correctness\nsecurity', ''):
            with self.subTest(required=required):
                ok, why, rows = self.verdict([self.p.lens('correctness', A), self.p.post(body)], required=required)
                self.assertFalse(ok)
                self.assertTrue(why.startswith(H.marker_hint(1, ['held'])), why)
                self.assertEqual((why.count('post a NEW comment'), why.count(lens.HELD_WAY_OUT)), (1, 1), why)
                self.assertNotIn(lens.NO_MARKER, why, 'a held comment is named by where it is; its row says why')
                self.assertEqual(sum(lens.NO_MARKER in name for name, _, _ in rows), 1, rows)

    def test_a_deleted_comment_counts_no_more(self):   # deleted: GitHub no longer lists it
        look_alike = self.p.post(f'read at: {A[:7]}')
        good = self.p.lens('correctness', A)
        self.assertFalse(self.verdict([look_alike, good])[0])
        self.assertTrue(self.verdict([good])[0])
        stale, newer = self.p.lens('correctness', B), self.p.lens('correctness', A)
        self.assertTrue(self.verdict([stale, newer])[0])
        self.assertFalse(self.verdict([stale])[0])   # the newer read deleted: the old head's read stands

    def test_a_not_a_lens_note_is_no_lens(self):
        self.assertTrue(self.verdict([self.p.lens('correctness', A), self.p.post(f'not a {LENS}: fixed it')])[0])

    def test_the_owners_newer_override_covers_a_stale_lens(self):
        ok, why, rows = self.verdict([self.p.lens('correctness', B), self.p.override(A)])
        self.assertTrue(ok, why)
        self.assertIn('override', rows[0][2])

    def test_an_override_that_is_not_the_owners_shown_unedited_and_newer_counts_for_nothing(self):
        cases = {'collaborator': dict(assoc='COLLABORATOR'), 'stranger': dict(assoc='NONE'),
                 'edited': dict(edited=True), 'hidden': dict(hidden=True), 'bot': dict(login='helper[bot]')}
        for what, kw in cases.items():
            with self.subTest(what=what):
                self.assertFalse(self.verdict([self.p.lens('correctness', B), self.p.override(A, **kw)])[0])
        older = self.p.override(A)
        self.assertFalse(self.verdict([older, self.p.lens('correctness', B)])[0])

    def test_github_naming_no_head_fails(self):
        for head in (None, '', A[:12], 'z' * 40):
            with self.subTest(head=head):
                self.assertFalse(H.verdict(pr([self.p.lens('c', A)], head=head), review(), FakeCheckout(), {}, False)[0])

    def test_a_checkout_of_another_head_fails(self):   # a newer push: its own run decides
        ok, why, _ = self.verdict([self.p.lens('correctness', A)], checkout=FakeCheckout(B))
        self.assertFalse(ok)
        self.assertIn('newer head', why)

    def test_a_checkout_that_is_no_merge_commit_fails(self):
        ok, why, _ = self.verdict([self.p.lens('correctness', A)], checkout=FakeCheckout(parents=()))
        self.assertFalse(ok)
        self.assertIn('merge commit', why)

    def test_the_rules_are_lens_pys_not_a_copy(self):   # one source: change lens.py's answer, the check follows
        with unittest.mock.patch.object(lens.Review, 'lens_reads', lambda self, p: {'patched': (A, None, None)}), \
                unittest.mock.patch.object(lens.Review, 'reviewed_head', lambda self, p: (True, A, 'every lens read it')):
            ok, _, rows = H.verdict(pr([self.p.lens('c', B)]), review(), FakeCheckout(), {}, False)
        self.assertTrue(ok)
        self.assertEqual([name for name, _, _ in rows], ['patched'])
        with unittest.mock.patch.object(lens.Review, 'lens_reads', lambda self, p: {'c': (None, 'x', None)}), \
                unittest.mock.patch.object(lens.Review, 'reviewed_head', lambda self, p: (True, None, 'x')):
            self.assertFalse(H.verdict(pr([self.p.lens('c', A)]), review(), FakeCheckout(), {}, False)[0])
        self.assertIs(H.lens, lens)
        self.assertEqual(os.path.dirname(os.path.realpath(lens.__file__)), os.path.join(os.path.dirname(HERE), 'pr-queue'))


# --- the same change: real commits ------------------------------------------------------------------------------
class SameChange(unittest.TestCase):
    """GitHub's merge commit is the checkout (SameChangeBare: the gate's bare repository); the read commit, the base and
    the head are real commits."""
    BARE = False

    def setUp(self):
        self.w = World(self.BARE)
        self.addCleanup(self.w.close)
        self.p = Posts()
        self.m0 = self.w.commit(base_files())
        self.read = self.w.commit(base_files(**{'x.py': lines(extra=['fix'], at=20)}), [self.m0])
        self.m1 = self.w.commit(base_files(**{'y.py': 'y\n'}), [self.m0])

    def check(self, head, read=None, base=None, comments=None, *extra):
        path = self.w.checkout(base or self.m1, head)
        comments = comments if comments is not None else [self.p.lens('correctness', read or self.read)]
        return run_cli(path, fake_gh((0, json.dumps(pr(comments, head=head)))), *extra)

    def test_the_read_commit_itself_passes(self):
        code, out = self.check(self.read)
        self.assertEqual(code, 0, out)

    def test_a_queue_update_of_the_read_commit_passes(self):
        code, out = self.check(self.w.merge(self.read, self.m1))
        self.assertEqual(code, 0, out)
        self.assertIn('merged with the base', out)

    def test_a_second_queue_update_passes(self):
        first = self.w.merge(self.read, self.m1)
        m2 = self.w.commit(base_files(**{'y.py': 'y\n', 'z.py': 'z\n'}), [self.m1])
        code, out = self.check(self.w.merge(first, m2), base=m2)
        self.assertEqual(code, 0, out)

    def test_a_commit_on_top_of_the_read_commit_fails(self):   # a plain push after the review
        head = self.w.commit(base_files(**{'x.py': lines(extra=['fix', 'more'], at=20)}), [self.read])
        code, out = self.check(head)
        self.assertEqual(code, 1, out)
        self.assertIn('::error::', out)

    def test_a_lens_on_an_old_head_fails(self):   # old state: the review read a commit before the last push
        old = self.read
        head = self.w.commit(base_files(**{'x.py': lines(extra=['fix2'], at=20)}), [old])
        code, out = self.check(head, read=old)
        self.assertEqual(code, 1, out)
        self.assertIn(f'not the change read at {old[:12]}', out)

    def test_a_merge_with_an_extra_change_in_it_fails(self):
        evil = self.w.merge(self.read, self.m1, files=base_files(**{'x.py': lines(extra=['fix', 'sneaked'], at=20),
                                                                     'y.py': 'y\n'}))
        self.assertEqual(self.check(evil)[0], 1)

    def test_the_read_commit_merged_with_a_branch_that_is_not_the_base_fails(self):
        other = self.w.commit(base_files(**{'evil.py': 'evil\n'}), [self.m0])
        self.assertEqual(self.check(self.w.merge(self.read, other))[0], 1)

    def test_a_force_pushed_rewrite_fails(self):
        rewritten = self.w.commit(base_files(**{'x.py': lines(extra=['other'], at=20)}), [self.m0])
        self.assertEqual(self.check(rewritten)[0], 1)

    def test_a_read_commit_the_head_dropped_is_fetched_from_github(self):   # an amended message: same change
        amended = self.w.commit(base_files(**{'x.py': lines(extra=['fix'], at=20)}), [self.m0], msg='amended')
        path = self.w.checkout(self.m1, amended)
        self.assertNotEqual(subprocess.run(['git', '-C', path, 'cat-file', '-e', self.read + '^{commit}'],
                                           capture_output=True).returncode, 0)
        code, out = run_cli(path, fake_gh((0, json.dumps(pr([self.p.lens('c', self.read)], head=amended)))))
        self.assertEqual(code, 0, out)

    def test_a_read_commit_github_does_not_have_fails(self):
        code, out = self.check(self.w.merge(self.read, self.m1), read='e' * 40)
        self.assertEqual(code, 1, out)
        self.assertIn('could not be fetched from origin', out)
        self.assertIn('persist-credentials: false', out)

    def test_the_pull_requests_gitattributes_cannot_make_a_conflict_clean(self):
        # The read change and the base both change line 20; the read commit also asks for merge=union. The queue's
        # bare cache reads no attributes, so the conflict stands there: the check must agree, although the checkout's
        # work tree holds that .gitattributes.
        attrs = {'.gitattributes': 'x.py merge=union\n'}
        read = self.w.commit(base_files(**attrs, **{'x.py': lines().replace('line20', 'X')}), [self.m0])
        m1 = self.w.commit(base_files(**{'x.py': lines().replace('line20', 'Y')}), [self.m0])
        union = base_files(**attrs, **{'x.py': lines().replace('line20', 'Y\nX')})
        head = self.w.merge(read, m1, files=union)
        code, out = self.check(head, read=read, base=m1)
        self.assertEqual(code, 1, out)

    def test_the_config_is_the_default_branchs_tip_now_not_the_pull_requests_nor_a_stale_bases(self):
        # The head's copy makes the owner a bot, which would hide the owner's stale lens (no lens comments: pass).
        head = self.w.commit(base_files(cfg_raw={**CFG_RAW, 'bot_logins': ['owner']},
                                        **{'x.py': lines(extra=['unread'], at=20)}), [self.read])
        code, out = self.check(head)
        self.assertEqual(code, 1, out)
        # The default branch moved past the base the merge commit tests (an old merge, run again) and its config now
        # makes the owner a bot: today's config judges, as the queue's does (bare: the gate names the tip as --base).
        tip = self.w.commit(base_files(cfg_raw={**CFG_RAW, 'bot_logins': ['owner']}, **{'y.py': 'y\n'}), [self.m1])
        head = self.w.commit(base_files(**{'x.py': lines(extra=['unread'], at=20)}), [self.read])
        path = self.w.checkout(tip if self.BARE else self.m1, head)   # the checkout lacks the tip: it is fetched
        calls, answer = [], (0, json.dumps(pr([self.p.lens('correctness', self.read)], head=head)))
        code, out = run_cli(path, fake_gh(answer, calls=calls, tip=tip))
        self.assertEqual(code, 0, out)
        blob = self.w.git(self.w.work, 'rev-parse', f'{tip}:{CONFIG_PATH}')   # the queue re-runs by it (config_rerun)
        self.assertEqual(f'::notice title={pr_queue.CONFIG_NOTE}::{blob}' in out.splitlines(), not self.BARE, out)
        self.assertEqual(sum(f'query={H.TIP_QUERY}' in c for c in calls), 0 if self.BARE else 1)
        if not self.BARE:   # run again on the same merge commit: the base's config judges while it is the tip
            code, out = run_cli(path, fake_gh(answer, tip=self.m1))
            self.assertEqual(code, 1, out)

    def test_a_base_without_the_config_is_refused(self):
        bare_base = self.w.commit({'other.py': 'o\n'}, [])
        path = self.w.checkout(bare_base, self.read)
        code, out = run_cli(path, fake_gh((0, json.dumps(pr([])))))
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn('has no config', out)
        # judged under no config: the queue re-runs it once a config is back (its blob is never git's null id)
        self.assertEqual(f'::notice title={pr_queue.CONFIG_NOTE}::{H.NO_CONFIG}' in out.splitlines(), not self.BARE, out)

    def test_a_shallow_or_tampered_checkout_is_refused(self):
        shallow = 'full history' if self.BARE else 'fetch-depth: 0'
        for name, text, says in (('shallow', self.m1 + '\n', shallow), ('info/grafts', '', 'info/grafts'),
                                 ('objects/info/alternates', '', 'alternates')):
            with self.subTest(name=name):
                path = self.w.checkout(self.m1, self.read)
                target = os.path.join(self.w.git_dir(path), name)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, 'w') as f:
                    f.write(text)
                calls = []
                code, out = run_cli(path, fake_gh((0, json.dumps(pr([]))), calls=calls))
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(says, out)
                self.assertEqual(calls, [])

    def test_a_checkout_that_is_not_a_merge_commit_is_refused(self):   # refused (2) before GitHub is read, not failed
        if self.BARE:
            self.skipTest('a checkout only: bare, base and head are named (test_a_base_or_head_not_fetched_is_refused)')
        path = self.w.checkout(self.m1, self.read)
        self.w.git(path, 'checkout', '-q', '--detach', self.read)
        calls = []
        code, out = run_cli(path, fake_gh((0, json.dumps(pr([self.p.lens('c', self.read)], head=self.read))),
                                          calls=calls))
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn("not GitHub's two-parent merge commit", out)
        self.assertEqual(calls, [])


class SameChangeBare(SameChange):
    BARE = True

    def test_a_base_or_head_not_fetched_is_refused(self):   # refused (2) before GitHub is read, not failed
        path = self.w.checkout(self.m1, self.read)
        for base, head, says in ((self.m1, 'e' * 40, f'does not hold the head {"e" * 12}'),
                                 ('f' * 40, self.read, f'does not hold the base {"f" * 12}'),
                                 (self.m1, 'xyz', "--head 'xyz' is not a full commit sha")):
            with self.subTest(says=says):
                calls, out = [], []
                code = H.cli(['--repo', REPO, '--pr', '7', '--config', CONFIG_PATH, '--bare', '--path', path,
                              '--base', base, '--head', head], env={}, gh=fake_gh((0, json.dumps(pr([]))), calls=calls),
                             out=out.append)
                self.assertEqual((code, calls), (H.REFUSED, []), out)
                self.assertIn(says, '\n'.join(out))

    def test_remote_needs_the_bare_mode(self):   # #450 item 3: checkout mode fetches from the checkout's own origin
        path = self.w.checkout(self.m1, self.read)
        for _ in range(2):
            out = []
            code = H.cli(['--repo', REPO, '--pr', '7', '--config', CONFIG_PATH, '--path', path, '--remote',
                          'https://github.com/o/r.git'], env={}, gh=fake_gh((0, json.dumps(pr([])))), out=out.append)
            self.assertEqual(code, H.REFUSED)
            self.assertIn('--remote needs --bare', out[0])

    def test_a_remote_that_is_no_url_or_path_is_refused(self):   # #457 item 4: never "origin" for an empty one
        path = self.w.checkout(self.m1, self.read)
        for remote, says in (('', 'the remote is empty'), ('http://github.com/o/r.git', 'plain http'),
                             ('ext::sh -c id', 'remote helper'), ('--upload-pack=touch x', 'starts with -')):
            with self.subTest(remote):
                for _ in range(2):
                    calls, out = [], []
                    code = H.cli(['--repo', REPO, '--pr', '7', '--config', CONFIG_PATH, '--bare', '--path', path,
                                  '--base', self.m1, '--head', self.read, '--remote', remote], env={},
                                 gh=fake_gh((0, json.dumps(pr([])))), out=out.append)
                    self.assertEqual((code, calls), (H.REFUSED, []), out)
                    self.assertIn(says, '\n'.join(out))

    def test_base_and_head_need_the_bare_mode(self):   # a checkout names its own: never two answers to one question
        path = self.w.checkout(self.m1, self.read)
        out = []
        code = H.cli(['--repo', REPO, '--pr', '7', '--config', CONFIG_PATH, '--path', path, '--base', self.m1,
                      '--head', self.read], env={}, gh=fake_gh((0, json.dumps(pr([])))), out=out.append)
        self.assertEqual(code, H.REFUSED)
        self.assertIn('--base and --head need --bare', out[0])

    def test_the_bare_config_comes_from_the_named_base_not_the_heads_tree(self):
        # The head's own config lets anyone vouch; bare, the check reads the base it was given, whatever the head holds.
        head = self.w.commit(base_files(cfg_raw={**CFG_RAW, 'bot_logins': ['owner']},
                                        **{'x.py': lines(extra=['unread'], at=20)}), [self.read])
        path = self.w.checkout(self.m1, head)
        stale = json.dumps(pr([self.p.lens('correctness', self.read)], head=head))
        self.assertEqual(run_cli(path, fake_gh((0, stale)))[0], 1)


# --- the review block's path rules (PK10 C2): real commits, both modes -------------------------------------------
def review_cfg(mode='enforce', **change):
    return {**CFG_RAW, 'review': {**REVIEW_BLOCK, 'mode': mode, **change}}


# docs (light) above data (critical): enforce refuses this order, shadow only warns.
BAD_ORDER = [dict(REVIEW_BLOCK['rules'][1], paths=['**/*.md']), REVIEW_BLOCK['rules'][0], REVIEW_BLOCK['rules'][2]]
EVERY_LENS = ['data-1', 'data-2', 'code', 'correctness']


class PathRules(unittest.TestCase):
    """The config at the base names lenses by changed path. m0 holds the config without a `review` block, the lens
    prompts and a storage file; each test puts its own config on a base made from m0."""
    BARE = False
    STORE = {'src/storage/s.py': lines(40)}

    def setUp(self):
        self.w = World(self.BARE)
        self.addCleanup(self.w.close)
        self.p = Posts()
        self.m0 = self.w.commit(base_files(**PROMPTS, **self.STORE))

    def base(self, mode='enforce', parent=None, **files):
        cfg = review_cfg(mode) if mode else CFG_RAW
        return self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, **files}), [parent or self.m0])

    def head(self, base, mode='enforce', drop=(), cfg=None, **files):
        """A head on `base` with `files` changed (and `drop` deleted), its config the base's unless `cfg`."""
        tree = base_files(cfg_raw=cfg or (review_cfg(mode) if mode else CFG_RAW), **{**PROMPTS, **self.STORE, **files})
        for path in drop:
            tree.pop(path)
        return self.w.commit(tree, [base])

    def check(self, base, head, lenses=(), required='', comments=None, config_path=CONFIG_PATH):
        path = self.w.checkout(base, head)
        comments = comments if comments is not None else [self.p.lens(n, head) for n in lenses]
        extra = ('--required-lenses', required) if required else ()
        return run_cli(path, fake_gh((0, json.dumps(pr(comments, head=head)))), *extra, config_path=config_path)

    def tree(self, cfg, **files):
        """A commit's files with the config written one key per line (two edits far apart then merge cleanly), or as
        the exact text `cfg`."""
        tree = base_files(**{**PROMPTS, **self.STORE, **files})
        tree[CONFIG_PATH] = cfg if isinstance(cfg, str) else json.dumps(cfg, indent=2) + '\n'
        return tree

    def test_no_review_block_is_todays_check(self):   # old state: a base config from before the block
        base = self.base(mode=None)
        head = self.head(base, mode=None, **{'src/storage/s.py': lines(40, ['x'], 3)})
        code, out = self.check(base, head, ['correctness'])
        self.assertEqual(code, 0, out)
        self.assertNotIn('path rules', out)
        code, out = self.check(base, head, comments=[])   # no lens comment, no required lens: today's pass
        self.assertEqual(code, 0, out)

    def test_shadow_only_says_what_the_rules_would_have_needed(self):
        base = self.base('shadow')
        head = self.head(base, 'shadow', **{'src/storage/s.py': lines(40, ['x'], 3)})
        code, out = self.check(base, head, ['correctness'])
        self.assertEqual(code, 0, out)
        self.assertIn('path rules (shadow): the path rules would have said: critical, lenses data-1, data-2', out)
        code, out = self.check(base, head, ['correctness'], required='design')   # the input still decides
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: design', out)

    def test_enforce_needs_the_lenses_of_every_rule_hit(self):   # #82: the critical lenses never replace code's
        base = self.base()
        head = self.head(base, **{'src/storage/s.py': lines(40, ['x'], 3), 'src/app.py': 'a\n', 'docs/d.md': 'd\n'})
        code, out = self.check(base, head, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: data-1, data-2', out)
        self.assertIn('path rules (enforce): the path rules decide: critical, lenses data-1, data-2, code (3 changed '
                      'paths', out)
        code, out = self.check(base, head, ['data-1', 'data-2'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: code', out)
        self.assertEqual(self.check(base, head, ['data-1', 'data-2', 'code'])[0], 0)

    def test_enforce_still_requires_the_input_lenses(self):
        base = self.base()
        head = self.head(base, **{'src/app.py': 'a\n'})
        self.assertEqual(self.check(base, head, ['code'])[0], 0)
        code, out = self.check(base, head, ['code'], required='design')
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: design', out)
        self.assertEqual(self.check(base, head, ['code', 'design'], required='design')[0], 0)

    def test_a_light_only_change_needs_no_lens(self):
        base = self.base()
        head = self.head(base, **{'docs/guide.md': 'g\n', 'src/notes.md': 'n\n'})
        code, out = self.check(base, head, comments=[])
        self.assertEqual(code, 0, out)
        self.assertIn('the path rules decide: light, lenses none', out)

    def test_a_small_change_passes_with_no_lens_comment(self):   # #1966 A: lines counted with git from the merge base
        cfg = review_cfg(small_change={'max_lines': 5})
        base = self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'src/app.py': lines(20)}), [self.m0])

        def head(**files):
            return self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'src/app.py': lines(20), **files}),
                                 [base])
        code, out = self.check(base, head(**{'src/app.py': lines(20, ['a', 'b'], 3)}), comments=[])
        self.assertEqual(code, 0, out)
        self.assertIn('the path rules decide: small, lenses none (2 changed lines', out)
        code, out = self.check(base, head(**{'src/app.py': lines(20, ['a', 'b', 'c', 'd', 'e', 'f'], 3)}), comments=[])
        self.assertEqual(code, 1, out)   # 6 lines: over the key
        self.assertIn('not small: 6 changed lines, over small_change.max_lines 5', out)
        code, out = self.check(base, head(**{'src/storage/s.py': lines(40, ['x'], 3)}), comments=[])
        self.assertEqual(code, 1, out)   # 1 line, but a critical rule's path
        self.assertIn('required lens without a read: data-1, data-2', out)

    def test_a_moved_file_or_a_submodule_is_never_a_free_small_change(self):   # #1966: what one numstat line can hide
        cfg = review_cfg(small_change={'max_lines': 5})
        tree = {**PROMPTS, **self.STORE, 'src/app.py': lines(20)}
        base = self.w.commit(base_files(cfg_raw=cfg, **tree, **{'docs/big.md': lines(40)}), [self.m0])
        code, out = self.check(base, self.w.commit(base_files(cfg_raw=cfg, **tree, **{'src/big.py': lines(40)}),
                                                   [base]), comments=[])   # a pure rename: git -M counts it 0
        self.assertEqual(code, 1, out)
        self.assertIn('not small: 80 changed lines, over small_change.max_lines 5', out)
        work = self.w.work
        self.w.commit(base_files(cfg_raw=cfg, **tree, **{'docs/big.md': lines(40)}), [self.m0])   # the index: the base
        self.w.git(work, 'update-index', '--add', '--cacheinfo', f'160000,{"1" * 40},vendor/lib')
        head = self.w.git(work, 'commit-tree', self.w.git(work, 'write-tree'), '-p', base, '-m', 'submodule')
        self.w.git(work, 'push', '-q', 'origin', f'{head}:refs/keep/submodule')
        code, out = self.check(base, head, comments=[])
        self.assertEqual(code, 1, out)
        self.assertIn('not small: the changed lines could not be counted', out)

    def test_a_pin_bump_takes_the_pin_only_lenses(self):   # #1714: read from git, one sha in several workflow files
        cfg = review_cfg(pin_only={'lenses': ['code']})

        def tree(sha, tag, **more):
            step = f'      - uses: owner/ci/fork-ci/actions/docs-scope@{sha} # {tag}\n'
            pins = {'.github/workflows/a.yml': 'on: push\njobs:\n  a:\n    steps:\n' + step,
                    '.github/workflows/b.yml': 'on: push\njobs:\n  b:\n    steps:\n' + step + step,
                    '.github/fork-ci.json': json.dumps({'repo': 'owner/ci', 'sha': sha, 'tag': tag}, indent=2) + '\n'}
            return base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, **pins, **more})
        base = self.w.commit(tree(A, 'ci/v40'), [self.m0])
        head = self.w.commit(tree(B, 'ci/v49'), [base])
        code, out = self.check(base, head, ['code'])
        self.assertEqual(code, 0, out)
        self.assertIn('the path rules decide: pin-only, lenses code (every changed line moves the fork CI pin from '
                      'ci/v40 to ci/v49; by path: critical, lenses data-1, data-2, code (3 changed paths', out)
        more = self.w.commit(tree(B, 'ci/v49', **{'src/app.py': 'a\n'}), [base])   # one more file: judged by path
        code, out = self.check(base, more, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: data-1, data-2', out)

    def test_a_pin_bump_that_moves_the_review_kit_links_takes_the_pin_only_lenses(self):   # #1746
        def tree(sha, tag, links, **more):
            cfg = review_cfg(pin_only={'lenses': ['code'], 'links': links})
            kit = f'https://github.com/owner/ci/blob/{tag}/fork-kit/review'
            pins = {'.github/workflows/a.yml': 'on: push\njobs:\n  a:\n    steps:\n'
                                               f'      - uses: owner/ci/fork-ci/actions/docs-scope@{sha} # {tag}\n'
                                               '        env: { T: "${{ github.token }}" }\n',
                    '.github/fork-ci.json': json.dumps({'repo': 'owner/ci', 'sha': sha, 'tag': tag}, indent=2) + '\n',
                    '.github/lenses/code.md': f'code\nformat: {kit}/COMMENTS.md\n',
                    'skills/r/SKILL.md': f'kit at **{tag}** ({sha[:8]}): [rules]({kit}/SKILL.md)\n'}
            return base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, **pins, **more})
        links = ['.github/lenses/*.md', 'skills/*/SKILL.md']
        base = self.w.commit(tree(A, 'ci/v40', links), [self.m0])
        head = self.w.commit(tree(B, 'ci/v49', links), [base])
        code, out = self.check(base, head, ['code'])
        self.assertEqual(code, 0, out)
        self.assertIn('pin-only, lenses code (every changed line moves the fork CI pin from ci/v40 to ci/v49 (and the '
                      'review-kit links in 2 files)', out)
        word = self.w.commit(tree(B, 'ci/v49', links, **{'skills/r/SKILL.md': f'kit at **ci/v49** ({B[:8]}): new\n'}),
                             [base])   # one more changed word in a link file: judged by path
        code, out = self.check(base, word, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn('not pin-only: line 1 of skills/r/SKILL.md is no review-kit link move', out)
        self.assertIn('required lens without a read: data-1, data-2', out)
        old_base = self.w.commit(tree(A, 'ci/v40', []), [self.m0])   # the base names no link file: by path
        old_head = self.w.commit(tree(B, 'ci/v49', []), [old_base])
        code, out = self.check(old_base, old_head, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: data-1, data-2', out)

    def test_a_pin_bump_takes_one_lens_when_the_base_replaces_the_projects_own_rule(self):   # #1776
        own = {'name': 'merge-gate', 'weight': 'critical', 'paths': ['.github/**'], 'lenses': ['data-1', 'data-2']}

        def tree(sha, tag, **replaces):
            cfg = review_cfg(rules=[own, *REVIEW_BLOCK['rules']], pin_only={'lenses': ['data-2'], **replaces})
            pins = {'.github/workflows/a.yml': 'on: push\njobs:\n  a:\n    steps:\n'
                                               f'      - uses: owner/ci/fork-ci/actions/docs-scope@{sha} # {tag}\n',
                    '.github/fork-ci.json': json.dumps({'repo': 'owner/ci', 'sha': sha, 'tag': tag}, indent=2) + '\n'}
            return base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, **pins})
        key = {'replaces': ['merge-gate']}
        self.assertEqual(REVIEW_BLOCK['min_lenses']['critical'], 2)   # one lens passes all the same
        base = self.w.commit(tree(A, 'ci/v40', **key), [self.m0])
        code, out = self.check(base, self.w.commit(tree(B, 'ci/v49', **key), [base]), ['data-2'])
        self.assertEqual(code, 0, out)
        self.assertIn('pin-only, lenses data-2 (every changed line moves the fork CI pin from ci/v40 to ci/v49; rule '
                      'merge-gate gives way (pin_only.replaces); by path: critical', out)
        # The base decides: a pull request that adds the key and moves the pin does not use its own key. Nor does a
        # head that has the key while the base (a revert since) has not.
        old = self.w.commit(tree(A, 'ci/v40'), [self.m0])
        code, out = self.check(old, self.w.commit(tree(B, 'ci/v49', **key), [old]), ['data-2'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: data-1', out)
        reverted = self.w.commit(tree(A, 'ci/v40'), [base])
        code, out = self.check(reverted, self.w.commit(tree(B, 'ci/v49', **key), [base]), ['data-2'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: data-1', out)

    def pin_tree(self, workflow, **more):
        cfg = review_cfg(pin_only={'lenses': ['code']})
        pin = json.dumps({'repo': 'owner/ci', 'sha': A, 'tag': 'ci/v40'}) + '\n'
        return base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, '.github/workflows/ci.yml': workflow,
                                          '.github/fork-ci.json': pin, **more})

    def test_a_pin_bump_is_judged_against_the_base_it_merges_into(self):   # round 1, Sol blocker 2
        # The base moves the pin line into run-name text after the branch point. The head's diff against the merge
        # base is still one pin swap, and git merges the two cleanly: the merge changes the run name, not a pin.
        pin = '    uses: owner/ci/.github/workflows/w.yml@{} # {}\n'
        rest = '    with:\n      x: 1\n{}  b:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo b\n'
        before = 'name: CI\non: push\njobs:\n  a:\n' + pin + rest.format('')
        after = 'name: CI\nrun-name: |\n  a:\n' + pin + rest.format('on: push\njobs:\n')
        b0 = self.w.commit(self.pin_tree(before.format(A, 'ci/v40')), [self.m0])
        head = self.w.commit(self.pin_tree(before.format(B, 'ci/v49')), [b0])
        code, out = self.check(b0, head, ['code'])   # on the base it branched from: pin-only
        self.assertEqual(code, 0, out)
        self.assertIn('pin-only, lenses code (every changed line moves the fork CI pin from ci/v40 to ci/v49', out)
        b1 = self.w.commit(self.pin_tree(after.format(A, 'ci/v40')), [b0])
        merged = World.git(self.w.work, 'merge-tree', '--write-tree', b1, head)   # clean: the base and head hunks
        self.assertIn(B, World.git(self.w.work, 'show', f'{merged.split()[0]}:.github/workflows/ci.yml'))
        code, out = self.check(b1, head, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn(f'not pin-only: the base {b1[:12]} changed .github/workflows/ci.yml since the merge base '
                      f'{b0[:12]}', out)
        self.assertIn('required lens without a read: data-1, data-2', out)

    def test_a_pin_file_over_the_cap_is_not_read(self):   # round 1, Sol minor: bounded before any blob is read
        pin = 'on: push\njobs:\n  a:\n    uses: owner/ci/.github/workflows/w.yml@{} # {}\n'
        pad = '# ' + 'x' * 98 + '\n'
        big = pad * (H.review_judge.MAX_PIN_FILE_BYTES // len(pad) + 1)
        base = self.w.commit(self.pin_tree(pin.format(A, 'ci/v40') + big), [self.m0])
        head = self.w.commit(self.pin_tree(pin.format(B, 'ci/v49') + big), [base])
        code, out = self.check(base, head, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn(f'not pin-only: .github/workflows/ci.yml is over the {H.review_judge.MAX_PIN_FILE_BYTES} bytes',
                      out)

    def test_the_rules_are_the_bases_never_the_heads(self):   # a head that weakens the rules is judged by the old ones
        base = self.base()
        weak = review_cfg(rules=[{'name': 'ci', 'weight': 'critical', 'paths': ['ci/**'],
                                  'lenses': ['data-1', 'data-2']},   # it parses: only the rules that judge are weaker
                                 {'name': 'all', 'weight': 'light', 'paths': ['src/**'], 'lenses': []},
                                 {'name': 'rest', 'weight': 'normal', 'paths': ['**'], 'lenses': ['code']}])
        head = self.head(base, cfg=weak, **{'src/storage/s.py': lines(40, ['x'], 3)})
        code, out = self.check(base, head, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn('data-1, data-2', out)
        # and a base without the block stays without it, whatever block the head adds
        old = self.base(mode=None)
        head = self.head(old, cfg=review_cfg(), **{'src/storage/s.py': lines(40, ['x'], 3)})
        code, out = self.check(old, head, ['correctness'])
        self.assertEqual(code, 0, out)
        self.assertNotIn('path rules', out)

    def test_a_rename_counts_under_its_old_and_its_new_path(self):
        base = self.base()
        for drop, files in ((['src/storage/s.py'], {'src/s.py': lines(40)}),       # out of the critical folder
                            ([], {'src/storage/t.py': 't\n'})):                    # a plain add, for contrast
            with self.subTest(files=list(files)):
                head = self.head(base, drop=drop, **files)
                code, out = self.check(base, head, ['code'])
                self.assertEqual(code, 1, out)
                self.assertIn('data-1, data-2', out)
        head = self.head(base, drop=['src/storage/s.py'], **{'src/s.py': lines(40)})
        code, out = self.check(base, head, ['data-1', 'data-2', 'code'])   # the new path is code's to read (#82)
        self.assertEqual(code, 0, out)
        self.assertIn('data (critical): src/storage/s.py; code (normal): src/s.py', out)

    def test_the_config_and_the_lens_prompts_are_always_critical(self):
        base = self.base()
        prompt = REVIEW_BLOCK['lenses']['code']['prompt']
        # A protected path also counts for its own rule: under the catch-all (the config, a workflow) it needs the
        # code lens too, every rule hit gives its lenses (#82); a prompt under the light docs rule adds none.
        for name, kw, own in (('config edited', {'cfg': review_cfg('enforce', findings=False)}, ['code']),
                              ('prompt renamed', {'drop': [prompt], 'docs/code-lens.md': PROMPTS[prompt]}, []),
                              ('prompt edited', {prompt: 'changed\n'}, []),
                              ('workflow', {'.github/workflows/ci.yml': 'on: push\n'}, ['code'])):
            with self.subTest(name):   # the config deleted: refused (#388)
                head = self.head(base, **kw)
                code, out = self.check(base, head, ['code'])
                self.assertEqual(code, 1, out)
                self.assertIn('critical, lenses ' + ', '.join(['data-1', 'data-2', *own]) + ' (', out)
                self.assertIn('protected: ', out)
                self.assertEqual(self.check(base, head, ['data-1', 'data-2', *own])[0], 0)
                if own:
                    self.assertEqual(self.check(base, head, ['data-1', 'data-2'])[0], 1)

    def test_an_empty_diff_is_judged_by_the_catch_all_rule(self):   # empty state: never "no lens needed"
        base = self.base()
        code, out = self.check(base, self.head(base), comments=[])   # same tree as the base: nothing changed
        self.assertEqual(code, 1, out)
        self.assertIn('normal, lenses code (0 changed paths; code (normal): no changed path)', out)

    def test_no_merge_base_is_refused_never_judged(self):   # a force-pushed base: the head's history is gone from it
        unrelated = self.w.commit(base_files(cfg_raw=review_cfg(), **PROMPTS, **self.STORE), [])
        for mode in ('enforce', 'shadow'):
            with self.subTest(mode=mode):
                head = self.head(self.m0, mode, **{'src/app.py': 'a\n'})   # same files: GitHub could merge them
                base = self.w.commit(base_files(cfg_raw=review_cfg(mode), **PROMPTS, **self.STORE), [unrelated])
                code, out = self.check(base, head, ['code', 'data-1', 'data-2'])
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn('the review path rules cannot judge this head', out)
                self.assertIn('have no merge base', out)

    def test_the_merge_base_is_the_point_not_the_base_tip(self):   # three dots: the base's own changes are not the PR's
        b0 = self.base()
        head = self.head(b0, **{'docs/a.md': 'a\n'})
        base = self.base(parent=b0, **{'src/storage/new.py': 'n\n'})   # the base moved on, in a critical folder
        code, out = self.check(base, head, comments=[])
        self.assertEqual(code, 0, out)
        self.assertIn('light, lenses none (1 changed path', out)

    def test_a_bad_review_block_on_the_base_is_refused(self):   # fail closed: never today's rule instead
        for change in ({'mode': 'loud'}, {'rules': []}, {'version': 2}):
            with self.subTest(change=change):
                base = self.w.commit(base_files(cfg_raw={**CFG_RAW, 'review': {**REVIEW_BLOCK, **change}}, **PROMPTS),
                                     [self.m0])
                code, out = self.check(base, self.head(base, mode=None, **{'docs/a.md': 'a\n'}), ['correctness'])
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn('review', out)

    def test_a_huge_change_is_judged_whole(self):   # no API page cap: every path is read from git
        base = self.base()
        files = {f'docs/p{i}.md': f'{i}\n' for i in range(3500)}
        files['src/storage/zz.py'] = 'last\n'   # sorts after every docs/ path: the 3501st
        code, out = self.check(base, self.head(base, **files), comments=[])
        self.assertEqual(code, 1, out)
        self.assertIn('critical, lenses data-1, data-2 (3501 changed paths', out)

    def test_a_file_name_that_is_not_utf8_is_judged_by_its_folder(self):   # #348 item 1: no UnicodeDecodeError
        for mode in ('enforce', 'shadow'):
            with self.subTest(mode=mode):
                base = self.base(mode)
                tree = base_files(cfg_raw=review_cfg(mode), **{**PROMPTS, **self.STORE})
                tree[b'src/storage/bad\xff.py'] = 'b\n'
                tree[b'docs/bad\xfe.md'] = 'd\n'
                head = self.w.commit(tree, [base])
                code, out = self.check(base, head, ['code'])
                self.assertIn('critical, lenses data-1, data-2 (2 changed paths', out)
                self.assertIn('src/storage/bad\\xff.py', out)
                if mode == 'enforce':
                    self.assertEqual(code, 1, out)
                    self.assertEqual(self.check(base, head, ['data-1', 'data-2'])[0], 0)
                else:   # shadow: what main says (every lens read the head), the row only reports
                    self.assertEqual(code, 0, out)
                light = dict(base_files(cfg_raw=review_cfg(mode), **{**PROMPTS, **self.STORE}))
                light[b'docs/bad\xfe.md'] = 'd\n'
                code, out = self.check(base, self.w.commit(light, [base]), comments=[])
                self.assertEqual(code, 0, out)
                self.assertIn('light, lenses none (1 changed path; docs (light): docs/bad\\xfe.md', out)

    def test_a_lens_name_with_capitals_is_required_by_its_key(self):   # #348 item 5: reads are keyed by lens_key
        block = json.loads(json.dumps(REVIEW_BLOCK))
        block['lenses'] = {('Data-One' if n == 'data-1' else 'Data-Two' if n == 'data-2' else n): x
                           for n, x in block['lenses'].items()}
        block['rules'][0]['lenses'] = ['Data-One', 'Data-Two']
        cfg = {**CFG_RAW, 'review': block}
        base = self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE}), [self.m0])
        head = self.head(base, cfg=cfg, **{'src/storage/s.py': lines(40, ['x'], 3)})
        code, out = self.check(base, head, ['code'])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: Data-One, Data-Two', out)
        for names in (['Data-One', 'Data-Two'], ['data-one', 'DATA-TWO']):
            with self.subTest(names=names):
                code, out = self.check(base, head, names)
                self.assertEqual(code, 0, out)

    def test_the_summary_row_says_what_the_path_rules_decide(self):   # #348 item 5: the row itself, in the table
        for mode, says in (('enforce', '| path rules (enforce) | ok | the path rules decide: critical, lenses '
                                       'data-1, data-2 (1 changed path'),
                           ('shadow', '| path rules (shadow) | ok | the path rules would have said: critical, lenses '
                                      'data-1, data-2 (1 changed path')):
            with self.subTest(mode=mode):
                base = self.base(mode)
                head = self.head(base, mode, **{'src/storage/s.py': lines(40, ['x'], 3)})
                path = self.w.checkout(base, head)
                summary = os.path.join(self.w.dir, f'summary-{mode}.md')
                gh = fake_gh((0, json.dumps(pr([self.p.lens(n, head) for n in ('data-1', 'data-2')], head=head))))
                code, out = run_cli(path, gh, env={'GITHUB_STEP_SUMMARY': summary})
                self.assertEqual(code, 0, out)
                with open(summary, encoding='utf-8') as f:
                    table = f.read().splitlines()
                rows = [x for x in table if x.startswith('| ') and not x.startswith(('| lens ', '| --- '))]
                self.assertTrue(rows[0].startswith(says), rows)

    def test_a_rule_order_warning_of_a_shadow_config_is_in_the_row(self):   # #348 item 3: enforce refuses it instead
        rules = [dict(REVIEW_BLOCK['rules'][1], paths=['**/*.md']), REVIEW_BLOCK['rules'][0], REVIEW_BLOCK['rules'][2]]
        for mode in ('shadow', 'enforce'):
            with self.subTest(mode=mode):
                cfg = review_cfg(mode, rules=rules)
                base = self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE}), [self.m0])
                head = self.head(base, cfg=cfg, **{'src/storage/notes.md': 'n\n'})
                code, out = self.check(base, head, ['code'])
                if mode == 'shadow':
                    self.assertEqual(code, 0, out)
                    self.assertIn("::warning::the review rules of the config: rule 'docs' (light) comes before the "
                                  "heavier rule 'data' (critical)", out)
                    self.assertIn("would have said: light, lenses none", out)
                    self.assertIn("config warning: rule 'docs' (light) comes before", out)
                else:
                    self.assertEqual(code, H.REFUSED, out)
                    self.assertIn("rule 'docs' (light) comes before the heavier rule 'data' (critical)", out)

    def test_a_head_that_leaves_the_config_in_enforce_with_an_order_enforce_refuses_is_refused(self):   # #374 item 3
        # Merged, the base config would refuse every head after it, the one that fixes the order too: the config that
        # judges a head is the base's. So the head's own new config is read for this one check.
        bad = [dict(REVIEW_BLOCK['rules'][1], paths=['**/*.md']), REVIEW_BLOCK['rules'][0], REVIEW_BLOCK['rules'][2]]
        every = ['data-1', 'data-2', 'code', 'correctness']
        for name, base_cfg in (('shadow to enforce', review_cfg('shadow', rules=bad)), ('a new block', CFG_RAW),
                               ('reordered in enforce', review_cfg('enforce'))):
            with self.subTest(name):
                base = self.w.commit(base_files(cfg_raw=base_cfg, **{**PROMPTS, **self.STORE}), [self.m0])
                head = self.head(base, cfg=review_cfg('enforce', rules=bad), **{'docs/a.md': 'a\n'})
                code, out = self.check(base, head, every)
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(f'this pull request leaves {CONFIG_PATH} in mode enforce with a rule order enforce '
                              "refuses: rule 'docs' (light) comes before the heavier rule 'data' (critical)", out)
                self.assertIn('fix the rule order first', out)
                self.assertEqual(self.check(base, head, every), (code, out))   # runs again: the same answer
        # the head that fixes the order, the head that stays in shadow, and a base config the head leaves alone pass
        base = self.w.commit(base_files(cfg_raw=review_cfg('shadow', rules=bad), **{**PROMPTS, **self.STORE}),
                             [self.m0])
        for name, cfg in (('fixed and switched', review_cfg('enforce')),
                          ('stays shadow', review_cfg('shadow', rules=bad, findings=False)),   # not the base's text
                          ('order fixed in shadow', review_cfg('shadow'))):
            with self.subTest(name):
                code, out = self.check(base, self.head(base, cfg=cfg, **{'docs/a.md': 'a\n'}), every)
                self.assertEqual(code, 0, out)
                self.assertNotIn('this pull request leaves', out)

    def test_two_pull_requests_that_each_pass_cannot_merge_into_a_refused_order(self):   # #388 item 1
        # One switches to enforce, the other reorders in shadow: each is fine alone, and the two edits merge cleanly.
        # The second is judged on what the merge leaves, never on its own copy, or the base would lock every head.
        b0 = self.w.commit(self.tree(review_cfg('shadow')), [self.m0])
        switch = self.w.commit(self.tree(review_cfg('enforce')), [b0])
        reorder = self.w.commit(self.tree(review_cfg('shadow', rules=BAD_ORDER), **{'docs/a.md': 'a\n'}), [b0])
        for head in (switch, reorder):
            code, out = self.check(b0, head, EVERY_LENS)
            self.assertEqual(code, 0, out)
        b1 = self.w.commit(self.tree(review_cfg('enforce')), [b0])   # the switch merged (squash)
        code, out = self.check(b1, reorder, EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn(f'merged, this pull request leaves {CONFIG_PATH} in mode enforce with a rule order enforce '
                      "refuses: rule 'docs' (light) comes before the heavier rule 'data' (critical)", out)
        self.assertEqual(self.check(b1, reorder, EVERY_LENS), (code, out))   # runs again: the same answer

    def test_a_base_fixed_by_hand_lets_the_older_heads_through(self):   # #388 item 1, the other way round
        b0 = self.w.commit(self.tree(review_cfg('enforce', rules=BAD_ORDER)), [self.m0])   # the upgrade state
        older = self.w.commit(self.tree(review_cfg('enforce', rules=BAD_ORDER), **{'docs/a.md': 'a\n'}), [b0])
        self.assertEqual(self.check(b0, older, EVERY_LENS)[0], H.REFUSED)   # the base itself is refused
        b1 = self.w.commit(self.tree(review_cfg('enforce')), [b0])   # an owner fixes the order by hand
        code, out = self.check(b1, older, EVERY_LENS)
        self.assertEqual(code, 0, out)   # its own stale copy of the config is not what merges
        # a head that edited the config elsewhere merges into the fixed order: judged on that, it passes too
        edits = self.w.commit(self.tree(review_cfg('enforce', rules=BAD_ORDER, findings=False)), [b0])
        code, out = self.check(b1, edits, EVERY_LENS)
        self.assertEqual(code, 0, out)

    def test_a_merged_config_that_does_not_parse_or_is_gone_is_refused(self):   # #388 item 2: it would lock every head
        base = self.base('shadow')
        twice = '{"head_check": "review-check", ' + json.dumps(review_cfg('shadow'))[1:]
        for name, cfg, why in (
                ('not JSON', '{', 'not JSON'), ('empty', '', 'not JSON'),   # empty state
                ('a bad review block in enforce', review_cfg('enforce', rules=[]), 'rules is []'),
                ('a bad review block in shadow', review_cfg('shadow', rules=[]), 'rules is []'),
                ('a bad queue field', {**review_cfg('shadow'), 'merge_method': 'fast'}, 'merge_method'),
                ('a key written twice', twice, 'key written twice: head_check'),
                ('a newer review version', review_cfg('shadow', version=2), 'version 2 is not 1')):
            with self.subTest(name):
                head = self.w.commit(self.tree(cfg, **{'docs/a.md': 'a\n'}), [base])
                code, out = self.check(base, head, EVERY_LENS)
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(f'merged, this pull request leaves {CONFIG_PATH} a config that does not parse:', out)
                self.assertIn(why, out)
                self.assertIn("the default branch's config would refuse every pull request after it, the one that "
                              'fixes it too', out)
        code, out = self.check(base, self.head(base, drop=[CONFIG_PATH], **{'docs/a.md': 'a\n'}), EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)   # missing state: a base without the config refuses every head
        self.assertIn(f'merged, this pull request deletes {CONFIG_PATH}', out)
        folder = self.tree(review_cfg('shadow'))   # the config's path becomes a folder
        folder[CONFIG_PATH + '/x.json'] = folder.pop(CONFIG_PATH)
        code, out = self.check(base, self.w.commit(folder, [base]), EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn(f'merged, this pull request leaves {CONFIG_PATH} as a tree, not a file', out)
        for name, cfg in (('no review block', CFG_RAW), ('enforce in a good order', review_cfg('enforce')),
                          ('no head_check: no head gate', {k: v for k, v in CFG_RAW.items() if k != 'head_check'})):
            with self.subTest(name):   # a config that parses merges as before
                code, out = self.check(base, self.w.commit(self.tree(cfg, **{'docs/a.md': 'a\n'}), [base]), EVERY_LENS)
                self.assertEqual(code, 0, out)

    def test_a_merged_config_over_the_caps_is_refused(self):   # #388 item 3: the gate parses what a pull request wrote
        base = self.base('shadow')
        long_glob = 'src/' + 'a/' * 70 + '*.py'
        many = [{'name': 'r', 'weight': 'critical', 'paths': [f'src/r{i:03}/' + 'b/' * 57 + '*.py' for i in range(130)],
                 'lenses': ['data-1', 'data-2']}]   # 130 globs of 127 characters: 16,510 in all
        for name, cfg, why in (
                ('a long glob', review_cfg('shadow', rules=[dict(REVIEW_BLOCK['rules'][0], paths=[long_glob]),
                                                            *REVIEW_BLOCK['rules'][1:]]),
                 f"rules[0].paths has a glob of {len(long_glob)} characters, over the {H.MAX_GLOB_LENGTH}"),
                ('many globs', review_cfg('shadow', rules=many + REVIEW_BLOCK['rules']),
                 f'over the {H.MAX_GLOB_TOTAL} the check reads'),
                ('a big file', {**review_cfg('shadow'), 'lens_format_doc': 'd' * H.MAX_CONFIG_BYTES},
                 f'over the {H.MAX_CONFIG_BYTES} bytes the check reads')):
            with self.subTest(name):
                head = self.w.commit(self.tree(cfg), [base])
                code, out = self.check(base, head, EVERY_LENS)
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(why, out)

    def test_a_base_config_over_the_caps_still_judges_heads_that_leave_it_alone(self):   # old state: no lock
        big = {**review_cfg('shadow'), 'lens_format_doc': 'd' * H.MAX_CONFIG_BYTES}
        base = self.w.commit(self.tree(big), [self.m0])
        code, out = self.check(base, self.w.commit(self.tree(big, **{'docs/a.md': 'a\n'}), [base]), EVERY_LENS)
        self.assertEqual(code, 0, out)   # the merge leaves the base's own config: base_config read it already
        code, out = self.check(base, self.w.commit(self.tree({**big, 'merge_method': 'merge'}), [base]), EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)   # a change to it is read under the caps
        self.assertIn('bytes the check reads', out)

    def entry(self, commit, mode, oid, parent, path=CONFIG_PATH):
        """`commit`'s tree with the entry `path` (the config's) made (mode, oid), committed on `parent`: a symlink
        (120000) or a submodule (160000), which World.commit (it writes files) cannot make."""
        env = {**os.environ, **GIT_ENV, 'GIT_INDEX_FILE': os.path.join(self.w.dir, 'entry.index')}

        def git(*a):
            return subprocess.run(['git', *a], cwd=self.w.work, env=env, text=True, capture_output=True,
                                  check=True).stdout.strip()
        git('read-tree', commit)
        git('update-index', '--add', '--cacheinfo', f'{mode},{oid},{path}')
        sha = git('commit-tree', git('write-tree'), '-p', parent, '-m', 'entry')
        self.w.n += 1
        git('push', '-q', 'origin', f'{sha}:refs/keep/{self.w.n}')
        return sha

    def blob(self, text):
        data = text.encode() if isinstance(text, str) else text
        return subprocess.run(['git', 'hash-object', '-w', '--stdin'], cwd=self.w.work, input=data,
                              capture_output=True, check=True).stdout.decode().strip()

    def test_a_base_config_that_is_not_utf8_is_a_refusal_never_a_crash(self):   # #435 item 3: as the queue says
        m = self.base(mode=None)
        oid = self.blob(json.dumps(CFG_RAW).encode('utf-16'))
        base = self.entry(m, '100644', oid, m)
        head = self.entry(self.head(base, mode=None, **{'docs/a.md': 'a\n'}), '100644', oid, base)
        code, out = self.check(base, head, EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn(f'{CONFIG_PATH} at the default branch tip {base[:12]}: not UTF-8 text', out)

    def test_a_base_config_that_is_not_utf8_is_a_refusal_whatever_the_locale(self):   # #442 item 8
        # git's output is UTF-8 by contract, not by the job's locale: under a latin-1 one every byte decodes, and the
        # UTF-16 config would be "not JSON" instead (UTF-8 mode, -X utf8, would hide this: text mode is UTF-8 there).
        with unittest.mock.patch('locale.getencoding', return_value='latin-1'):
            if not sys.flags.utf8_mode:   # the patch reaches text mode: the test reads what a latin-1 job does
                self.assertEqual(subprocess.run(['printf', '\\377'], text=True, capture_output=True).stdout, '\xff')
            self.test_a_base_config_that_is_not_utf8_is_a_refusal_never_a_crash()

    def test_a_config_that_is_no_regular_file_is_refused(self):   # #413 item 1: the queue open()s it and would stop
        base = self.base(mode=None)
        same = self.w.git(self.w.work, 'rev-parse', f'{base}:{CONFIG_PATH}')
        edited = self.blob(json.dumps({**CFG_RAW, 'merge_method': 'merge'}))
        docs = self.head(base, mode=None, **{'docs/a.md': 'a\n'})
        for name, mode, oid, what in (('a symlink, the same text', '120000', same, 'symlink'),
                                      ('a symlink whose text is edited JSON that parses', '120000', edited, 'symlink'),
                                      ("a submodule with the config's own id", '160000', same, 'submodule')):
            with self.subTest(name):
                code, out = self.check(base, self.entry(docs, mode, oid, base), EVERY_LENS)
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(f'merged, this pull request leaves {CONFIG_PATH} as a {what} (mode {mode}), not a file',
                              out)
        for name, oid in (('the same text', same), ('edited text', edited)):
            with self.subTest('an executable file, ' + name):   # 100755 is a file: the queue reads it
                code, out = self.check(base, self.entry(docs, '100755', oid, base), EVERY_LENS)
                self.assertEqual(code, 0, out)

    def test_a_base_that_holds_a_symlink_config_refuses_heads_until_one_makes_it_a_file(self):   # old state
        m = self.base(mode=None)
        oid = self.w.git(self.w.work, 'rev-parse', f'{m}:{CONFIG_PATH}')
        base = self.entry(m, '120000', oid, m)   # the gate reads the link's text; the queue's open() cannot
        code, out = self.check(base, self.entry(self.head(base, mode=None, **{'docs/a.md': 'a\n'}), '120000', oid,
                                                base), EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)   # it leaves the symlink: never passed
        self.assertIn('as a symlink (mode 120000), not a file', out)
        for name, cfg in (('the same text', CFG_RAW), ('edited text', {**CFG_RAW, 'merge_method': 'merge'})):
            with self.subTest('a head that makes it a file again, ' + name):
                fix = self.w.commit(base_files(cfg_raw=cfg, **PROMPTS, **self.STORE), [base])
                code, out = self.check(base, fix, EVERY_LENS)
                self.assertEqual(code, 0, out)
        for name, text in (('a link to a path', 'pr-queue.real.json'), ('a submodule', m)):   # #424 item 2: a lock
            with self.subTest('the fix is refused too when the base holds ' + name):
                mode = '160000' if text == m else '120000'
                locked = self.entry(m, mode, text if text == m else self.blob(text), m)
                fix = self.w.commit(base_files(**PROMPTS, **self.STORE), [locked])
                code, out = self.check(locked, fix, EVERY_LENS)
                self.assertEqual(code, H.REFUSED, out)   # only an owner's push makes it a file again
                self.assertIn(f'{CONFIG_PATH} at the default branch tip {locked[:12]}: not JSON', out)
        big = json.dumps({**CFG_RAW, 'lens_format_doc': 'd' * H.MAX_CONFIG_BYTES})   # the gate reads it, uncapped
        base = self.entry(m, '120000', self.blob(big), m)
        fix = self.w.commit(base_files(cfg_raw=json.loads(big), **PROMPTS, **self.STORE), [base])
        self.assertEqual(self.w.git(self.w.work, 'rev-parse', f'{fix}:{CONFIG_PATH}'), self.blob(big))
        code, out = self.check(base, fix, EVERY_LENS)   # the same text, now a file: a new entry, read under the caps
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn('bytes the check reads', out)

    def test_a_name_that_differs_from_the_config_only_in_case_is_refused(self):   # #424 item 3
        # A case-insensitive checkout (a macOS or Windows runner) keeps one of the two, and which one is up to git.
        base = self.base(mode=None)
        for twin in ('.github/PR-QUEUE.json', '.GitHub/pr-queue.json', '.GITHUB/Pr-Queue.JSON/x.json'):
            with self.subTest(twin):
                code, out = self.check(base, self.head(base, mode=None, **{twin: 'not json\n'}), EVERY_LENS)
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(f'merged, this pull request adds {twin.split("/x.json")[0]}, which differs from '
                              f'{CONFIG_PATH} only in case', out)
        for name in ('.github/pr-queue.json.bak', '.github/other.json', 'pr-queue.json', '.GITHUBX'):   # others pass
            with self.subTest(name):
                self.assertEqual(self.check(base, self.head(base, mode=None, **{name: 'x\n'}), EVERY_LENS)[0], 0)
        old = self.base(mode=None, **{'.github/PR-QUEUE.json': 'x\n'})   # old state: a base that holds one already
        for name, files, drop in (('a head that leaves it', {'docs/a.md': 'a\n'}, ()),
                                  ('a head that deletes it', {}, ('.github/PR-QUEUE.json',))):
            with self.subTest(name):
                head = self.head(old, mode=None, drop=drop, **{'.github/PR-QUEUE.json': 'x\n', **files})
                code, out = self.check(old, head, EVERY_LENS)
                self.assertEqual(code, 0, out)
        code, out = self.check(old, self.head(old, mode=None, **{'.github/PR-QUEUE.json': 'x\n',
                                                                    '.github/pr-QUEUE.json': 'y\n'}), EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)   # a second one is still new
        self.assertIn('adds .github/pr-QUEUE.json, which differs', out)

    def test_git_variables_of_the_job_change_nothing_the_check_reads(self):   # #435 item 6: pr_queue.GIT_DROP
        base = self.base(mode=None)
        head = self.head(base, mode=None, **{'docs/a.md': 'a\n'})
        path = self.w.checkout(base, head)
        other = os.path.join(self.w.dir, 'other')
        os.makedirs(os.path.join(other, 'objects'))
        hostile = {'GIT_OBJECT_DIRECTORY': os.path.join(other, 'objects'), 'GIT_INDEX_FILE': os.path.join(other, 'i'),
                   'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'core.repositoryFormatVersion',
                   'GIT_CONFIG_VALUE_0': '99', 'GIT_NAMESPACE': 'x', 'GIT_ICASE_PATHSPECS': '1'}
        with unittest.mock.patch.dict(os.environ, hostile):
            code, out = run_cli(path, fake_gh((0, json.dumps(pr([self.p.lens(n, head) for n in EVERY_LENS],
                                                                   head=head)))))
            made, why = head_gate.bare_repository(self.w.dir, 'hostile')
        self.assertEqual(code, 0, out)
        self.assertIsNone(why)
        self.assertTrue(os.path.isdir(os.path.join(made, 'objects', 'info')), 'git init wrote its objects elsewhere')
        self.assertEqual(os.listdir(os.path.join(other, 'objects')), [])

    def test_a_twin_of_a_parent_folder_is_refused_whatever_its_type(self):   # #435 item 4
        # A case-insensitive checkout holds one of `.GitHub` and the folder `.github/`: a link there could lead the
        # config's path anywhere.
        base = self.base(mode=None)
        docs = self.head(base, mode=None, **{'docs/a.md': 'a\n'})
        for kind, mode, oid in (('a file', '100644', self.blob('x\n')), ('a symlink', '120000', self.blob('/tmp')),
                                ('a submodule', '160000', base)):
            for twin in ('.GitHub', '.GITHUB'):
                with self.subTest(kind, twin=twin):
                    code, out = self.check(base, self.entry(docs, mode, oid, base, path=twin), EVERY_LENS)
                    self.assertEqual(code, H.REFUSED, out)
                    self.assertIn(f'merged, this pull request adds {twin}, which differs from {CONFIG_PATH} only in '
                                  'case', out)
        old = self.entry(docs, '120000', self.blob('/tmp'), base, path='.GitHub')   # old state: the base holds one
        keeps = self.entry(self.head(old, mode=None, **{'docs/b.md': 'b\n'}), '120000', self.blob('/tmp'), old,
                           path='.GitHub')
        code, out = self.check(old, keeps, EVERY_LENS)
        self.assertEqual(code, 0, out)   # a head that leaves it

    def test_the_caps_hold_at_their_edge(self):   # #413 item 4: the documented values, exactly at and one over
        base = self.base('shadow')
        at = 'd/' * 62 + '*.py'   # 128 characters
        rules = [dict(REVIEW_BLOCK['rules'][0], paths=[at]), *REVIEW_BLOCK['rules'][1:]]
        cfg = review_cfg('shadow', rules=rules)
        text = json.dumps(cfg)
        cfg['lens_format_doc'] += 'd' * (32 * 1024 - len(text))   # 32 KiB exactly
        self.assertEqual((len(at), len(json.dumps(cfg).encode())), (128, 32 * 1024))
        code, out = self.check(base, self.w.commit(self.tree(json.dumps(cfg)), [base]), EVERY_LENS)
        self.assertEqual(code, 0, out)
        over_size = dict(cfg, lens_format_doc=cfg['lens_format_doc'] + 'd')
        over_glob = review_cfg('shadow', rules=[dict(rules[0], paths=['x' + at]), *rules[1:]])
        for name, over, why in (('32 KiB + 1', json.dumps(over_size), 'at 32769 bytes, over the 32768 bytes'),
                                ('a glob of 129', json.dumps(over_glob), 'a glob of 129 characters, over the 128')):
            with self.subTest(name):
                code, out = self.check(base, self.w.commit(self.tree(over), [base]), EVERY_LENS)
                self.assertEqual(code, H.REFUSED, out)
                self.assertIn(why, out)

    def test_a_config_path_with_a_leading_dot_slash_is_the_same_file(self):   # #388 item 5: git show rev:./x differs
        base = self.w.commit(self.tree(review_cfg('shadow', rules=BAD_ORDER)), [self.m0])
        dot = './' + CONFIG_PATH
        code, out = self.check(base, self.w.commit(self.tree(review_cfg('enforce', rules=BAD_ORDER)), [base]),
                               EVERY_LENS, config_path=dot)
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn(f'merged, this pull request leaves {dot} in mode enforce with a rule order enforce refuses', out)
        for name, files in (('the config fixed and switched', {'cfg': review_cfg('enforce')}),
                            ('the config left alone', {'docs/a.md': 'a\n'})):
            with self.subTest(name):
                cfg = files.pop('cfg', review_cfg('shadow', rules=BAD_ORDER))
                code, out = self.check(base, self.w.commit(self.tree(cfg, **files), [base]), EVERY_LENS,
                                       config_path=dot)
                self.assertEqual(code, 0, out)

    def test_without_a_review_block_a_missing_lens_reads_as_before(self):   # #348 item 6: byte for byte
        base = self.base(mode=None)
        head = self.head(base, mode=None, **{'src/app.py': 'a\n'})
        code, out = self.check(base, head, ['correctness'], required='design')
        self.assertEqual(code, 1, out)
        self.assertIn('head check failed: required lens without a read: design. No counted lens comment has that '
                      'name: check it in required-lenses (one name per line); lenses found: correctness', out)
        self.assertNotIn('review rules', out)
        base = self.base('enforce')   # the path rules can name a missing lens: the reason says where to look
        head = self.head(base, **{'src/app.py': 'a\n'})
        code, out = self.check(base, head, ['correctness'])
        self.assertIn('check it in required-lenses (one name per line) or the review rules of the config;', out)

    def test_a_rerun_gives_the_same_answer(self):   # runs again: nothing stored between runs
        base = self.base()
        head = self.head(base, **{'src/storage/s.py': lines(40, ['x'], 3)})
        for lenses in (['code'], ['data-1', 'data-2']):
            with self.subTest(lenses=lenses):
                first = self.check(base, head, lenses)
                self.assertEqual(self.check(base, head, lenses), first)


class PathRulesBare(PathRules):
    BARE = True

    def test_a_head_that_does_not_merge_cleanly_is_refused(self):   # #388 item 1: the merged config is unknown
        # Checkout mode never meets one: GitHub makes no merge commit for a conflict, so the job has nothing to check
        # out.
        b0 = self.base('shadow')
        head = self.head(b0, 'shadow', **{'docs/a.md': 'head\n'})
        b1 = self.base('shadow', parent=b0, **{'docs/a.md': 'base\n'})
        code, out = self.check(b1, head, EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn(f'the head {head[:12]} does not merge cleanly into the base {b1[:12]}', out)
        self.assertEqual(self.check(b0, head, EVERY_LENS)[0], 0)   # the same head on the base it merges into

    def test_a_conflict_stays_a_conflict_whatever_attribute_tree_the_job_names(self):   # #442 item 1
        # GIT_ATTR_SOURCE names the tree git reads attributes from: one holding `* merge=union` makes merge-tree
        # union-merge the conflict, and the gate would judge a merged config GitHub cannot make.
        b0 = self.base('shadow')
        head = self.head(b0, 'shadow', **{'docs/a.md': 'head\n'})
        b1 = self.base('shadow', parent=b0, **{'docs/a.md': 'base\n', 'u/.gitattributes': '* merge=union\n'})
        attrs = World.git(self.w.work, 'rev-parse', f'{b1}:u')
        gate = self.w.checkout(b1, head)
        union = subprocess.run(['git', '--git-dir', gate, 'merge-tree', '--write-tree', b1, head], capture_output=True,
                               env={**os.environ, **GIT_ENV, 'GIT_ATTR_SOURCE': attrs})
        self.assertEqual(union.returncode, 0, 'no union merge with GIT_ATTR_SOURCE on this git: the test reads nothing')
        for _ in range(2):   # runs again: the same refusal
            with unittest.mock.patch.dict(os.environ, {'GIT_ATTR_SOURCE': attrs}):
                code, out = self.check(b1, head, EVERY_LENS)
            self.assertEqual(code, H.REFUSED, out)
            self.assertIn(f'the head {head[:12]} does not merge cleanly into the base {b1[:12]}', out)

    def test_no_attribute_source_of_the_repository_merges_a_conflict(self):   # #450 item 1
        # A bare repository the caller cloned: its HEAD names a branch (git 2.43 to 2.45 read HEAD's .gitattributes in a
        # bare repository), and its config may name attr.tree (2.43+). Neither may union-merge a conflict.
        b0 = self.base('shadow')
        head = self.head(b0, 'shadow', **{'docs/a.md': 'head\n'})
        b1 = self.base('shadow', parent=b0, **{'docs/a.md': 'base\n'})
        evil = self.w.commit({'.gitattributes': '* merge=union\n'})
        gate = self.w.checkout(b1, head)
        World.git(self.w.dir, '--git-dir', gate, 'fetch', '-q', self.w.remote, f'{evil}:refs/heads/evil')
        with open(os.path.join(gate, 'HEAD'), 'w') as f:
            f.write('ref: refs/heads/evil\n')
        World.git(self.w.dir, '--git-dir', gate, 'config', 'attr.tree', 'refs/heads/evil')
        union = subprocess.run(['git', '--git-dir', gate, 'merge-tree', '--write-tree', b1, head], capture_output=True,
                               env={**os.environ, **GIT_ENV})
        self.assertEqual(union.returncode, 0, 'no union merge through attr.tree on this git: the test reads nothing')
        comments = [self.p.lens(n, head) for n in EVERY_LENS]
        for _ in range(2):   # runs again: the same refusal, in this repository (self.check would make a new one)
            code, out = run_cli(gate, fake_gh((0, json.dumps(pr(comments, head=head)))))
            self.assertEqual(code, H.REFUSED, out)
            self.assertIn(f'the head {head[:12]} does not merge cleanly into the base {b1[:12]}', out)

    def test_the_merge_keeps_a_file_in_a_renamed_folder_as_the_queue_does(self):   # #413 item 4, #1033
        # The check merges as pr_queue.merge_tree does, with merge.directoryRenames=false, which is how GitHub's update
        # branch merges (measured, #924): the base adds the config into a folder the head renamed, and the merge keeps
        # it at its path, so the base's config is read and the check passes. With `true` the merge moved it along and
        # the check refused "deletes"; git's default, conflict, would refuse it as a conflict.
        path = 'E/q.json'
        m = self.w.commit(base_files(**{**PROMPTS, 'E/a.txt': lines(40), 'E/b.txt': lines(40, ['b'], 3)}), [self.m0])
        base = self.w.commit(base_files(**{**PROMPTS, 'E/a.txt': lines(40), 'E/b.txt': lines(40, ['b'], 3),
                                           path: json.dumps(CFG_RAW)}), [m])
        head = self.w.commit(base_files(**{**PROMPTS, 'F/a.txt': lines(40), 'F/b.txt': lines(40, ['b'], 3)}), [m])
        for _ in range(2):   # runs again: the same pass
            code, out = self.check(base, head, EVERY_LENS, config_path=path)
            self.assertEqual(code, 0, out)
            self.assertNotIn('deletes', out)

    def test_a_merge_tree_that_takes_too_long_is_refused(self):   # #413 item 5: a timeout refuses, never passes
        base = self.base('shadow')
        head = self.head(base, 'shadow', **{'docs/a.md': 'a\n'})
        with unittest.mock.patch.object(H, 'MERGE_TREE_SECONDS', 1e-6):
            code, out = self.check(base, head, EVERY_LENS)
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn(f'git merge-tree of the base {base[:12]} and the head {head[:12]} took over', out)
        self.assertEqual(self.check(base, head, EVERY_LENS)[0], 0)   # the same merge, given its time


# --- findings and rounds (#99, #100): the lens comments' blocker and major lines and how many rounds they read -----
OLD = ['d4' * 20, 'e5' * 20, 'f6' * 20, '07' * 20]   # heads earlier rounds read (gone from the branch now)
FIX = 'major: fixed in the next round'   # a round with a major: the read after it is a fix round (issue #100)


class FindingsAndRounds(unittest.TestCase):
    """The base's `review` block (the shared vectors' rules: findings true, approach lens from round 3, cap 4) judges
    the lens comments' findings and rounds. Each test changes one normal path, so the path rules need the lens code."""
    BARE = False
    STORE = PathRules.STORE
    setUp, base, head, check = PathRules.setUp, PathRules.base, PathRules.head, PathRules.check

    def said(self, name, sha, *lines, **kw):
        """A lens report; with no lines a clean one (`blocker: none`, `major: none`)."""
        lines = lines or ('blocker: none', 'major: none')
        return self.p.post(f'{LENS}: {name} · reviewer: x · read at: {sha}\n' + '\n'.join(lines), **kw)

    def pair(self, mode='enforce', **change):
        """A base with the review block (changed by `change`) and a head on it that changes one normal path."""
        cfg = review_cfg(mode, **change)
        b = self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE}), [self.m0])
        return b, self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'src/app.py': 'a\n'}), [b])

    def test_a_major_in_the_newest_report_fails_the_head(self):
        base, head = self.pair()
        code, out = self.check(base, head, comments=[self.said('code', head, 'major: two writers race')])
        self.assertEqual(code, 1, out)
        self.assertIn("lens code reported a major that no later round cleared (issue #99): 'major: two writers race'",
                      out)
        self.assertIn('findings and rounds (enforce): round 1 of 4; lens code reported a major', out)

    def test_shadow_only_says_what_it_would_have_said(self):
        base, head = self.pair('shadow')
        code, out = self.check(base, head, comments=[self.said('code', head, '**Blocker:** data lost on restart')])
        self.assertEqual(code, 0, out)
        self.assertIn('findings and rounds (shadow): they would have said: round 1 of 4; lens code reported a blocker',
                      out)

    def test_a_later_round_with_no_finding_clears_it(self):   # runs again on the same pull request after a fix
        base, head = self.pair()
        old = self.said('code', OLD[0], 'major: two writers race')
        code, out = self.check(base, head, comments=[old, self.said('code r2', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('findings and rounds (enforce): round 2 of 4; no blocker or major open', out)

    def test_an_override_never_lets_another_lens_clear_a_stale_finding(self):   # ci/v82 passed this head
        # state found a blocker, the fix was pushed, only code read the fix, and the orchestrator vouched for the rest.
        base, head = self.pair()
        for finding in ('blocker: data lost on restart', 'major: two writers race'):
            for order in ('read, override', 'override, read'):
                with self.subTest(finding=finding, order=order):
                    stale = self.said('state', OLD[0], finding)
                    posts = [self.said('code', head), self.p.override(head)] if order == 'read, override' else \
                        [self.p.override(head), self.said('code', head)]
                    code, out = self.check(base, head, comments=[stale] + posts)
                    self.assertEqual(code, 1, out)
                    # STALE (#888): the problem names the lens that posts again, so lens_start starts it
                    self.assertIn(f"lens state reported a {finding.split(':')[0]} at an older commit that no later "
                                  f"round cleared (issue #99): '{finding}'", out)
                    again = self.check(base, head, comments=[stale] + posts)   # runs again: the same answer
                    self.assertEqual(again, (code, out))
                    # only that lens's own clean read of the fix clears it
                    code, out = self.check(base, head, comments=[stale] + posts + [self.said('state r2', head)])
                    self.assertEqual(code, 0, out)
                    self.assertIn('no blocker or major open', out)

    def test_an_override_still_vouches_for_a_stale_clean_read(self):   # an override covers reads, never findings
        base, head = self.pair()
        posts = [self.said('state', OLD[0]), self.said('code', head)]
        self.assertEqual(self.check(base, head, comments=posts)[0], 1)   # state did not read the head
        code, out = self.check(base, head, comments=posts + [self.p.override(head)])
        self.assertEqual(code, 0, out)

    def test_an_override_of_another_head_clears_no_stale_finding_either(self):   # report, override and head all differ
        base, head = self.pair()
        posts = [self.said('state', OLD[0], 'blocker: x'), self.p.override(OLD[1]), self.said('code', head)]
        code, out = self.check(base, head, comments=posts)
        self.assertEqual(code, 1, out)
        self.assertIn('lens state reported a blocker at an older commit that no later round cleared', out)
        # the same once a vouch for the head itself follows
        code, out = self.check(base, head, comments=posts + [self.p.override(head)])
        self.assertEqual(code, 1, out)
        self.assertIn('lens state reported a blocker at an older commit that no later round cleared', out)

    def test_an_old_report_without_a_lens_name_is_cleared_by_no_lens_and_no_override(self):   # old state
        base, head = self.pair()
        nameless = self.p.post(f'{LENS}: reviewer: x · read at: {OLD[0]}\nblocker: x\nmajor: none')
        unmarked = self.p.post('## Lens state, round 1\nblocker: x\nmajor: none')
        for old in (nameless, unmarked):
            with self.subTest(old['body'][:20]):
                code, out = self.check(base, head, comments=[old, self.said('code', head), self.p.override(head)])
                self.assertEqual(code, 1, out)

    def test_a_round_stopped_half_way_keeps_the_old_finding(self):   # the fix was pushed, the lens never read it
        base, head = self.pair()
        code, out = self.check(base, head, comments=[self.said('code', OLD[0], 'blocker: x')])
        self.assertEqual(code, 1, out)
        self.assertIn('lens code reported a blocker', out)

    def test_a_deleted_newer_report_brings_the_old_finding_back(self):   # deleted later: GitHub no longer lists it
        base, head = self.pair()
        first, second = self.said('code', head, 'blocker: x'), self.said('code r2', head)
        self.assertEqual(self.check(base, head, comments=[first, second])[0], 0)
        code, out = self.check(base, head, comments=[first])
        self.assertEqual(code, 1, out)
        self.assertIn("lens code reported a blocker that no later round cleared (issue #99): 'blocker: x'", out)

    def test_an_edited_report_reads_nothing_and_still_counts_as_a_round(self):   # edited later
        base, head = self.pair()
        comments = [self.said('code', OLD[0], edited=True), self.said('code', OLD[1], hidden=True),
                    self.said('code', head, 'major: fixed later', edited=True)]
        code, out = self.check(base, head, comments=comments)
        self.assertEqual(code, 1, out)
        self.assertIn('round 3 of 4', out)   # edited and hidden headers still count as rounds
        self.assertNotIn('reported a major', out)   # it reads nothing: the edit itself fails it
        self.assertIn('edited', out)

    def test_the_approach_lens_is_required_from_round_three(self):
        base, head = self.pair()
        rounds = [self.said('code', OLD[0], FIX), self.said('code', OLD[1], FIX)]
        self.assertEqual(self.check(base, head, comments=rounds[:1] + [self.said('code', head)])[0], 0)
        code, out = self.check(base, head, comments=rounds + [self.said('code', head)])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: approach', out)
        code, out = self.check(base, head, comments=rounds + [self.said('code', head), self.said('approach', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('round 3 of 4, approach lens approach required from round 3', out)

    def test_past_the_cap_clean_reads_pass_and_the_approach_lens_is_still_required(self):   # owner 12-13
        base, head = self.pair()
        five = [self.said('code', sha, FIX) for sha in OLD] + [self.said('code', head)]
        code, out = self.check(base, head, comments=five)
        self.assertEqual(code, 1, out)   # the cap holds nothing; the approach lens from round 3 still has to read
        self.assertIn('required lens without a read: approach', out)
        self.assertNotIn('past the cap', out)
        code, out = self.check(base, head, comments=five + [self.said('approach', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('round 5 of 4', out)
        base, head = self.pair(override_authors=['owner'])
        five = [self.said('code', sha, FIX) for sha in OLD] + [self.said('code', head)]
        self.assertEqual(self.check(base, head, comments=five + [self.p.override(head)])[0], 0)   # waives approach

    def test_only_a_listed_persons_override_clears_a_finding(self):   # #99, #78
        base, head = self.pair()
        report = self.said('code', head, 'blocker: wrong, the lock is there')
        self.assertEqual(self.check(base, head, comments=[report])[0], 1)
        code, out = self.check(base, head, comments=[report, self.p.override(head)])
        self.assertEqual(code, 1, out)   # an override from a login agents still post as clears nothing
        self.assertIn("lens code reported a blocker that no later round cleared (issue #99): 'blocker: wrong", out)
        base, head = self.pair(override_authors=['Owner'])   # logins compare case-insensitively
        report = self.said('code', head, 'blocker: wrong, the lock is there')
        self.assertEqual(self.check(base, head, comments=[report, self.p.override(head)])[0], 0)
        override = self.p.override(head)
        later = self.said('code r2', head, 'blocker: wrong again')   # a report newer than the override counts again
        self.assertEqual(self.check(base, head, comments=[report, override, later])[0], 1)

    def test_a_persons_override_clears_every_older_report_blockers_too(self):   # what the docs say (#1287)
        # Not only the last round's major: every lens entry older than a listed person's override for this head is
        # cleared, a round-1 blocker of another lens too. That is why the fork lists no login while agents post as the
        # owner's (#78, #916): one routine vouch would clear them all.
        base, head = self.pair(override_authors=['a-person'])
        posts = [self.said('code', OLD[0], 'blocker: data lost on restart'), self.said('state', head, 'blocker: x'),
                 self.said('code r2', head, 'major: two writers race')]
        code, out = self.check(base, head, comments=posts)
        self.assertEqual(code, 1, out)
        self.assertIn('lens state reported a blocker', out)
        self.assertEqual(self.check(base, head, comments=posts + [self.p.override(head, login='a-person')])[0], 0)

    def test_an_unreadable_report_under_an_agents_override_fails(self):   # hidden after the override covered it
        base, head = self.pair()
        hidden = self.said('code', head, 'blocker: x', hidden=True)
        code, out = self.check(base, head, comments=[hidden, self.p.override(head)])
        self.assertEqual(code, 1, out)
        self.assertIn('lens code: its newest report reads nothing and only an override that is no person', out)
        base, head = self.pair(override_authors=['owner'])
        hidden = self.said('code', head, 'blocker: x', hidden=True)
        self.assertEqual(self.check(base, head, comments=[hidden, self.p.override(head)])[0], 0)

    def test_a_report_with_no_findings_section_fails_the_head(self):   # #99: never passes as clean
        base, head = self.pair()
        code, out = self.check(base, head, comments=[self.said('code', head, 'Looks good to me.')])
        self.assertEqual(code, 1, out)
        self.assertIn('lens code: its newest report has no findings section, so it cannot be judged (issue #99)', out)
        self.assertEqual(self.check(base, head, comments=[self.said('code', head, '### Major', 'None.')])[0], 1)
        code, out = self.check(base, head, comments=[self.said('code', head, 'blocker: none', 'F1 (major): x')])
        self.assertEqual(code, 1, out)   # #740 round 2: one label kind and a major in a form not read: no section
        self.assertIn('lens code: its newest report has no findings section', out)
        clean = ('### Blocking', 'None.', '### Major', 'None.')
        self.assertEqual(self.check(base, head, comments=[self.said('code', head, *clean)])[0], 0)

    def test_a_finding_in_a_heading_or_table_or_lookalike_fails_the_head(self):   # #99, both ways
        base, head = self.pair()
        for lines in (('### Blocking', '1. **The lock is gone.**'), ('| major | two writers race |',),
                      ('maj\u043er: x',), ('Blocker: none, major: x',)):
            with self.subTest(lines):
                self.assertEqual(self.check(base, head, comments=[self.said('code', head, *lines)])[0], 1)
        clean = ('blocker: none', '```', 'major: quoted from a test vector', '```', 'Major: none found')
        self.assertEqual(self.check(base, head, comments=[self.said('code', head, *clean)])[0], 0)

    def test_a_queue_update_is_no_new_round(self):   # #100: a round is a read after a fix, not a new sha
        base, h1 = self.pair()
        cfg = review_cfg('enforce')
        tree = dict(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'src/app.py': 'a\nb\n'}))
        h2 = self.w.commit(tree, [h1])   # the fix: round 2
        base2 = self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'docs/d.md': 'd\n'}), [base])
        h3 = self.w.merge(h2, base2)   # the queue merges the base in: the same change, no round
        reads = [self.said('code', h1, FIX), self.said('code r2', h2, FIX), self.said('code', h3)]
        code, out = self.check(base2, h3, comments=reads)
        self.assertEqual(code, 0, out)   # round 3 would need the approach lens
        self.assertIn('round 2 of 4; no blocker or major open', out)
        again = self.w.commit({**tree, 'docs/d.md': 'd\n'}, [base2])   # the fix rebased onto the new base: the same
        code, out = self.check(base2, again, comments=reads[:2] + [self.said('code', again)])
        self.assertEqual(code, 0, out)
        self.assertIn('round 2 of 4', out)
        fixed = self.w.merge(h2, base2, files={**tree, 'docs/d.md': 'd\n', 'src/app.py': 'a\nc\n'})   # a fix in it
        code, out = self.check(base2, fixed, comments=reads[:2] + [self.said('code', fixed)])
        self.assertEqual(code, 1, out)
        self.assertIn('round 3 of 4, approach lens approach required from round 3', out)

    def test_a_base_edit_to_a_file_the_pull_request_changes_is_no_new_round(self):   # #740 round 2, B major 1
        cfg = review_cfg('enforce')
        app = ['top', 'mid', '.', '.', ' 1', ' 2', '.', 'end']

        def tree(*lines):
            return base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'src/app.py': '\n'.join(lines) + '\n'})
        base = self.w.commit(tree(*app), [self.m0])
        h1 = self.w.commit(tree(*app[:7], 'END'), [base])
        h2 = self.w.commit(tree(*app[:4], ' 1x', *app[5:7], 'END'), [h1])   # the fix: round 2
        base2 = self.w.commit(tree('new', 'top', 'MID', *app[2:]), [base])   # other lines of the same file
        h3 = self.w.merge(h2, base2)   # line numbers, `index` blobs and the hunk's function name (MID) all move
        reads = [self.said('code', h1, FIX), self.said('code r2', h2, FIX), self.said('code', h3)]
        code, out = self.check(base2, h3, comments=reads)
        self.assertEqual(code, 0, out)
        self.assertIn('round 2 of 4; no blocker or major open', out)
        fixed = self.w.commit(tree('new', 'top', 'MID', *app[2:4], ' 1y', *app[5:7], 'END'), [h3])   # its own change
        code, out = self.check(base2, fixed, comments=reads + [self.said('code', fixed)])
        self.assertEqual(code, 1, out)
        self.assertIn('round 3 of 4, approach lens approach required from round 3', out)

    def test_a_binary_file_changed_again_is_a_new_round(self):   # --binary: its content is in the key
        base, _ = self.pair()
        cfg = review_cfg('enforce')
        h1, h2 = (self.w.commit(base_files(cfg_raw=cfg, **{**PROMPTS, **self.STORE, 'src/app.bin': blob}), [base])
                  for blob in ('\0one\n', '\0two\n'))
        code, out = self.check(base, h2, comments=[self.said('code', h1, FIX), self.said('code', h2)])
        self.assertEqual(code, 0, out)
        self.assertIn('round 2 of 4', out)

    def test_a_listed_login_without_the_override_association_is_warned_about(self):   # #740 round 2, B minor 3
        base, head = self.pair(override_authors=['a-collaborator', 'owner'])
        report = self.said('code', head, 'blocker: x', assoc='COLLABORATOR', login='a-collaborator')   # no override
        listed = self.p.override(head, assoc='COLLABORATOR', login='a-collaborator')
        code, out = self.check(base, head, comments=[report, listed, self.p.override(OLD[0])])   # owner's: counts
        self.assertEqual(code, 1, out)
        self.assertIn('warning: the override comment by a-collaborator does not count: GitHub records its author '
                      'association as COLLABORATOR, and an override counts only with OWNER', out)
        self.assertEqual(out.count('warning: the override comment'), 1, out)
        other = self.p.override(head, assoc='COLLABORATOR', login='someone')   # not listed: no warning
        self.assertNotIn('warning: the override comment', self.check(base, head, comments=[report, other])[1])

    def test_a_short_sha_read_still_counts_a_round(self):   # old state: a lens that wrote 12 characters
        base, head = self.pair()
        short = self.said('code', OLD[0][:12], FIX)
        code, out = self.check(base, head, comments=[short, self.said('code', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('round 2 of 4', out)

    def test_a_strangers_finding_neither_blocks_nor_counts_a_round(self):   # anyone can comment on a public repo
        base, head = self.pair()
        noise = [self.said('code', sha, 'blocker: x', assoc='NONE', login='someone') for sha in OLD]
        code, out = self.check(base, head, comments=noise + [self.said('code', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('round 1 of 4', out)

    def test_no_lens_comment_yet_is_round_zero(self):   # empty state: the path rules' lens is still required
        base, head = self.pair()
        code, out = self.check(base, head, comments=[])
        self.assertEqual(code, 1, out)
        self.assertIn('round 0 of 4; no blocker or major open', out)
        self.assertIn('required lens without a read: code', out)

    def test_the_same_comments_give_the_same_verdict(self):   # runs again
        base, head = self.pair()
        comments = [self.said('code', OLD[0], 'major: x'), self.said('code', head, 'major: y')]
        self.assertEqual(self.check(base, head, comments=comments), self.check(base, head, comments=comments))

    def test_no_review_block_judges_no_finding(self):   # old state: a base config from before the block
        base = self.base(mode=None)
        head = self.head(base, mode=None, **{'src/app.py': 'a\n'})
        code, out = self.check(base, head, comments=[self.said('code', head, 'blocker: x')])
        self.assertEqual(code, 0, out)
        self.assertNotIn('findings and rounds', out)

    def test_findings_false_judges_no_finding_but_still_counts_rounds(self):
        b = self.w.commit(base_files(cfg_raw=review_cfg(findings=False), **{**PROMPTS, **self.STORE}), [self.m0])
        head = self.w.commit(base_files(cfg_raw=review_cfg(findings=False),
                                        **{**PROMPTS, **self.STORE, 'src/app.py': 'a\n'}), [b])
        code, out = self.check(b, head, comments=[self.said('code', head, 'blocker: x')])
        self.assertEqual(code, 0, out)
        self.assertIn('findings are not judged', out)

    def test_a_judge_that_fails_is_a_failed_head_in_either_mode(self):   # fail closed: never a silent pass
        for mode in ('enforce', 'shadow'):
            with self.subTest(mode):
                base, head = self.pair(mode)
                with unittest.mock.patch.object(H.review_judge, 'judge_rounds', side_effect=ValueError('boom')):
                    code, out = self.check(base, head, comments=[self.said('code', head)])
                self.assertEqual(code, 1, out)
                self.assertIn('the review rounds and findings cannot be judged, so the head is not passed: '
                              'ValueError: boom', out)


class FindingsAndRoundsBare(FindingsAndRounds):
    BARE = True


# --- the fork's own config: .github/fork-pr-queue.json in enforce (#82, #99, #100; override_authors [], #78, #916) ---
FORK_ROOT = os.path.join(HERE, '..', '..', '..')
FORK_CONFIG_PATH = '.github/fork-pr-queue.json'
OWNER_LOGIN = 'scuttletoby'   # the repo owner's login: agents post as it and open pull requests as it (#78); not listed
with open(os.path.join(FORK_ROOT, FORK_CONFIG_PATH), encoding='utf-8') as _f:
    FORK_RAW = json.load(_f)


def fork_prompts():
    out = {}
    for x in FORK_RAW['review']['lenses'].values():
        with open(os.path.join(FORK_ROOT, x['prompt']), encoding='utf-8') as f:
            out[x['prompt']] = f.read()
    return out


class ForkConfigRules(unittest.TestCase):
    """The gate on a base that holds the fork's real config and lens prompts: each rule the owner decided blocks when it
    should and passes when it should, and the same config in shadow only reports. A test that fails here after a
    config change means the change alters what the fork's gate decides."""
    BARE = False
    FILES = {'apps/server/src/x.ts': lines(), '.github/workflows/ci.yml': lines(), 'fork-ci/actions/x.py': lines(),
             '.github/fork-seams.json': lines(), '.github/fork-ci-tests.txt': lines()}

    def setUp(self):
        self.w = World(self.BARE)
        self.addCleanup(self.w.close)
        self.p = Posts()

    def pair(self, *changed, mode=None, people=None):
        """A base with the fork's config (its mode replaced by `mode`, its override_authors by `people`) and a head on
        it that changes `changed`."""
        raw = json.loads(json.dumps(FORK_RAW))
        if mode:
            raw['review']['mode'] = mode
        if people is not None:
            raw['review']['override_authors'] = people
        self.tree = tree = {FORK_CONFIG_PATH: json.dumps(raw, indent=2) + '\n', **fork_prompts(), **self.FILES}
        base = self.w.commit(tree)
        return base, self.w.commit({**tree, **{p: lines(30, ['x'], 3) for p in changed or ('apps/server/src/x.ts',)}},
                                   [base])

    def check(self, base, head, comments):
        path = self.w.checkout(base, head)
        return run_cli(path, fake_gh((0, json.dumps(pr(comments, head=head)))), config_path=FORK_CONFIG_PATH)

    def said(self, name, sha, *lines, **kw):
        return FindingsAndRounds.said(self, name, sha, *lines, **kw)

    def override(self, sha, login='owner', what='read it myself'):   # OWNER association; listed only if `people` says
        return self.p.post(f"{FORK_RAW['override']['prefix']} {sha}: {what}", login=login)

    def test_it_is_in_enforce(self):
        self.assertEqual(FORK_RAW['review']['mode'], 'enforce')
        # #78: agents post as the owner's login, so no override proves a person: the list stays empty until agents post
        # under their own GitHub App identity (#916), and the owner's login is listed then, in its own pull request
        # (#1287: listed now, the overrides agents already posted, such as vouches for a read, would count as decisions).
        # Written out, empty: releases ci/v20 and older do not know the key and refuse the config (fail closed), where
        # they would judge no finding and no round (fail open).
        self.assertEqual(FORK_RAW['review']['override_authors'], [])

    def fixed(self, base, *changed):
        """(read, head): a head that changes `changed` on the base, and a fix commit on it that changes them again."""
        tree = self.tree   # the base's own files: the head changes only `changed`
        read = self.w.commit({**tree, **{p: lines(30, ['x'], 3) for p in changed}}, [base])
        return read, self.w.commit({**tree, **{p: lines(30, ['y'], 3) for p in changed}}, [read])

    def by(self, name, sha, reviewer, *found):
        return self.p.post(f'{LENS}: {name} · reviewer: {reviewer} · read at: {sha}\n'
                           + '\n'.join(found or ('blocker: none', 'major: none')))

    def test_a_workflow_or_gate_change_needs_the_extra_review(self):   # #82
        for changed in ('.github/workflows/ci.yml', 'fork-ci/actions/x.py', 'docs/fork/gate-trust.md'):
            with self.subTest(changed):
                base, head = self.pair(changed)
                code, out = self.check(base, head, [self.said('code', head)])
                self.assertEqual(code, 1, out)
                self.assertIn('required lens without a read: merge-path, state', out)
                code, out = self.check(base, head, [self.said('merge-path', head), self.said('state', head)])
                self.assertEqual(code, 0, out)
                code, out = self.check(base, head, [self.said('merge-path', head)])   # one review is not enough
                self.assertEqual(code, 1, out)

    def test_a_guard_file_is_judged_by_the_gate_lenses(self):
        # fork-schema-check.cjs passes an edit of its own files or of a .gitattributes (main's copy judges every pull
        # request): the gate holds such an edit until the gate rule's lenses read its head, and then lets it merge.
        # The scripts come from the rule, not by name: the test map's trace follows every path a test names.
        scripts = [p for p in FORK_RAW['review']['rules'][0]['paths'] if p.endswith('.cjs')]
        self.assertEqual(len(scripts), 5)
        for changed in (*scripts, '.gitattributes'):
            with self.subTest(changed):
                base, head = self.pair(changed)
                code, out = self.check(base, head, [self.said('code', head)])
                self.assertEqual(code, 1, out)
                self.assertIn('required lens without a read: merge-path, state', out)
                self.assertIn(f'gate (critical): {changed}', out)
                code, out = self.check(base, head, [self.said('merge-path', head), self.said('state', head)])
                self.assertEqual(code, 0, out)

    def test_an_app_change_plus_a_gate_file_needs_the_code_lens_too(self):   # #82: one EXTRA review, not instead
        for gate in ('.github/workflows/ci.yml', 'fork-ci/actions/x.py'):
            with self.subTest(gate):
                base, head = self.pair('apps/server/src/x.ts', gate)
                code, out = self.check(base, head, [self.said('merge-path', head), self.said('state', head)])
                self.assertEqual(code, 1, out)   # nobody read the app code
                self.assertIn('required lens without a read: code', out)
                self.assertIn('the path rules decide: critical, lenses merge-path, state, code (', out)
                code, out = self.check(base, head, [self.said('merge-path', head), self.said('state', head),
                                                    self.said('code', head)])
                self.assertEqual(code, 0, out)

    def test_the_rollback_to_shadow_needs_the_gate_lenses(self):   # it changes the config: judged by the base's rules
        raw = json.loads(json.dumps(FORK_RAW))
        raw['review']['mode'] = 'shadow'
        base, _ = self.pair()
        tree = {FORK_CONFIG_PATH: json.dumps(FORK_RAW, indent=2) + '\n', **fork_prompts(), **self.FILES}
        head = self.w.commit({**tree, FORK_CONFIG_PATH: json.dumps(raw, indent=2) + '\n'}, [base])
        code, out = self.check(base, head, [self.said('code', head)])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: merge-path, state', out)
        code, out = self.check(base, head, [self.said('merge-path', head), self.said('state', head)])
        self.assertEqual(code, 0, out)

    def test_an_app_change_that_adds_a_test_line_needs_the_code_lens(self):   # the dry run's wrong refusals
        base, head = self.pair('apps/server/src/x.ts', '.github/fork-ci-tests.txt')
        code, out = self.check(base, head, [self.said('code', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('path rules (enforce): the path rules decide: normal, lenses code (', out)
        code, out = self.check(base, head, [self.said('merge-path', head), self.said('state', head)])
        self.assertEqual(code, 1, out)   # the gate lenses alone never read app code
        self.assertIn('required lens without a read: code', out)

    # --- the merge dry run's holds (#1287), as fixtures: a seam-list change takes the code lens (the review policy) ---
    def test_a_seam_list_only_change_needs_the_code_lens(self):   # #1304, #1253
        base, head = self.pair('.github/fork-seams.json')
        code, out = self.check(base, head, [self.override(head, OWNER_LOGIN, 'a one-line list change')])   # #1304
        self.assertEqual(code, 1, out)   # an override covers a lens's read; it is no lens
        self.assertIn('required lens without a read: code', out)
        self.assertIn('the path rules decide: normal, lenses code (', out)
        two = [self.by('merge-path', head, 'one'), self.by('merge-path', head, 'two (second lens)')]   # #1253
        code, out = self.check(base, head, two)
        self.assertEqual(code, 1, out)   # another lens than the rule names, however many reviewers read it
        self.assertIn('required lens without a read: code', out)
        code, out = self.check(base, head, [self.said('code', head)])
        self.assertEqual(code, 0, out)

    def test_an_app_change_with_seam_lines_needs_the_code_lens(self):   # #1296
        base, head = self.pair('apps/server/src/x.ts', '.github/fork-seams.json')
        code, out = self.check(base, head, [self.by('code', head, 'one'), self.by('security', head, 'two')])
        self.assertEqual(code, 0, out)   # the author's extra lens (security) is read too, never required
        self.assertIn('the path rules decide: normal, lenses code (', out)
        code, out = self.check(base, head, [self.by('security', head, 'two')])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: code', out)

    def test_a_code_read_and_an_override_after_the_fix_pass_seam_lines(self):   # #1252
        base = self.pair()[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts', '.github/fork-seams.json')
        code, out = self.check(base, head, [self.said('code', read)])
        self.assertEqual(code, 1, out)   # the fix is unread
        code, out = self.check(base, head, [self.said('code', read),
                                            self.override(head, OWNER_LOGIN, 'read the fix commit in full')])
        self.assertEqual(code, 0, out)   # an orchestrator's vouch for a read works as before: no login listed needed

    def test_seam_lines_with_a_gate_file_still_need_both_gate_lenses(self):   # not weaker (#82)
        base, head = self.pair('fork-ci/actions/x.py', '.github/fork-seams.json')
        code, out = self.check(base, head, [self.by('merge-path', head, 'one'), self.by('merge-path', head, 'two'),
                                            self.said('code', head)])
        self.assertEqual(code, 1, out)   # two reports of one lens are one lens
        self.assertIn('required lens without a read: state', out)
        code, out = self.check(base, head, [self.said('code', head)])
        self.assertEqual(code, 1, out)
        self.assertIn('required lens without a read: merge-path, state', out)
        code, out = self.check(base, head, [self.said(x, head) for x in ('merge-path', 'state', 'code')])
        self.assertEqual(code, 0, out)

    def test_a_writers_own_override_never_clears_a_last_round_major(self):   # #1287: the #1270 case, #99, #78
        base = self.pair()[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts')
        major = [self.said('code', read, FIX), self.said('code r2', head, 'major: two writers race')]   # round 2 of 2
        code, out = self.check(base, head, major)
        self.assertEqual(code, 1, out)
        self.assertIn('lens code posts a new report on the fixed head with no blocker or major', out)
        self.assertIn('or the owner decides it, not an override', out)
        self.assertNotIn('override comment `', out)   # the held line never tells an agent to write an override
        code, out = self.check(base, head, major + [self.override(head, OWNER_LOGIN, 'read the round-2 fix myself')])
        self.assertEqual(code, 1, out)   # posted from the owner's login, as agents post: no person's decision
        self.assertIn('lens code reported a major that no later round cleared', out)

    def test_an_unlisted_login_never_clears_a_major_the_pr_authors_neither(self):   # #1287, #78, #99
        # The gate never reads who opened the pull request: the author's login (here the owner's, as on the fork, where
        # agents open them) counts only when override_authors lists it. Checked on the fork's list ([]) and on one that
        # lists another person, so the test still means something once a login is listed (#916).
        for people in ([], ['a-person']):
            with self.subTest(people=people):
                base = self.pair(people=people)[0]
                read, head = self.fixed(base, 'apps/server/src/x.ts')
                first = self.said('code', read, FIX)
                major = self.said('code r2', head, 'major: two writers race')
                for login in (OWNER_LOGIN, 'owner', 'agent-login'):
                    code, out = self.check(base, head, [first, major, self.override(head, login)])
                    self.assertEqual(code, 1, out)
                    self.assertIn('lens code reported a major that no later round cleared', out)
                if people:   # the listed person's override, posted the same way, does decide it
                    self.assertEqual(self.check(base, head, [first, major, self.override(head, 'a-person')])[0], 0)

    def test_a_listed_override_clears_nothing_when_it_is_older_or_for_another_head(self):
        base = self.pair(people=['a-person'])[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts')
        first = self.said('code', read)
        before = self.override(head, 'a-person')
        major = self.said('code r2', head, 'major: two writers race')
        for case, posts in (('older than the report', [first, before, major]),
                            ('for the read head, not this one', [first, major, self.override(read, 'a-person')])):
            with self.subTest(case):
                code, out = self.check(base, head, posts)
                self.assertEqual(code, 1, out)
                self.assertIn('lens code reported a major that no later round cleared', out)

    def test_a_blocker_or_major_fails_and_an_unlisted_login_does_not_clear_it(self):   # #99, #78
        base, head = self.pair()
        self.assertEqual(self.check(base, head, [self.said('code', head)])[0], 0)
        for line in ('major: two writers race', 'blocker: data lost on restart'):
            with self.subTest(line):
                code, out = self.check(base, head, [self.said('code', head, line)])
                self.assertEqual(code, 1, out)
                self.assertIn(f"that no later round cleared (issue #99): '{line}'", out)
                code, out = self.check(base, head, [self.said('code', head, line), self.override(head)])
                self.assertEqual(code, 1, out)
        code, out = self.check(base, head, [self.said('code', head, 'Looks good to me.')])   # no findings section
        self.assertEqual(code, 1, out)
        self.assertIn('has no findings section', out)

    def test_no_round_needs_the_approach_lens_and_round_three_passes_when_clean(self):   # cap of 2; owner 12-13
        base, head = self.pair()
        self.assertEqual(self.check(base, head, [self.said('code', head)])[0], 0)
        two = [self.said('code', OLD[0], FIX), self.said('code r2', head)]
        code, out = self.check(base, head, two)
        self.assertEqual(code, 0, out)
        self.assertIn('round 2 of 2; no blocker or major open', out)
        self.assertNotIn('approach lens', out)
        three = [self.said('code', OLD[0], FIX), self.said('code r2', OLD[1], FIX), self.said('code r3', head)]
        code, out = self.check(base, head, three)
        self.assertEqual(code, 0, out)   # past the cap of 2: the cap only plans rounds, it holds nothing
        self.assertIn('round 3 of 2; no blocker or major open', out)

    def test_shadow_only_reports_what_enforce_refuses(self):   # the rollback: the same config in shadow
        base, head = self.pair('.github/workflows/ci.yml', mode='shadow')
        code, out = self.check(base, head, [self.said('code', head)])
        self.assertEqual(code, 0, out)
        self.assertIn('path rules (shadow): the path rules would have said: critical, lenses merge-path, state', out)
        base, head = self.pair(mode='shadow')
        code, out = self.check(base, head, [self.said('code', head, 'major: two writers race')])
        self.assertEqual(code, 0, out)
        self.assertIn('findings and rounds (shadow): they would have said: round 1 of 2; lens code reported a major',
                      out)
        five = [self.said('code', sha, FIX) for sha in OLD] + [self.said('code', head)]
        code, out = self.check(base, head, five)
        self.assertEqual(code, 0, out)
        self.assertIn('findings and rounds (shadow): they would have said: round 5 of 2', out)


    # Issue #100, fix rounds (2026-12-13): the cap counts fix rounds, not reads. A read counts when the round before it
    # had a blocker or major; a confirm read or a merge-in check after a clean round is none. Each was held on main.
    NO_MAJOR = ('blocker: none', 'major: none', 'minor: a name could be clearer')

    def test_a_confirm_read_after_a_round_with_only_minors_is_no_round(self):   # #1913's shape, its round 3 clean
        base = self.pair()[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts')
        confirm = self.w.commit({**self.tree, 'apps/server/src/x.ts': lines(30, ['z'], 3)}, [head])
        reads = [self.said('code', read, FIX), self.said('code', head, *self.NO_MAJOR), self.said('code', confirm)]
        code, out = self.check(base, confirm, reads)
        self.assertEqual(code, 0, out)
        self.assertIn('round 2 of 2 (3 reads: a read after a round with no blocker or major is no round); no blocker '
                      'or major open', out)
        code, out = self.check(base, confirm, reads + [self.said('code', confirm)])   # runs again: the same verdict
        self.assertEqual(code, 0, out)

    def test_a_third_fix_round_counts_and_holds_nothing(self):   # a second fix round; owner 12-13: the cap only plans
        base = self.pair()[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts')
        confirm = self.w.commit({**self.tree, 'apps/server/src/x.ts': lines(30, ['z'], 3)}, [head])
        reads = [self.said('code', read, FIX), self.said('code', head, 'blocker: none', 'major: the fix broke y'),
                 self.said('code', confirm)]
        code, out = self.check(base, confirm, reads)
        self.assertEqual(code, 0, out)   # the latest read has no blocker or major: past the cap holds nothing
        self.assertIn('round 3 of 2', out)
        self.assertNotIn('past the cap', out)

    def test_a_merge_in_check_after_a_clean_fix_round_is_no_round(self):   # #1894, #1841: main merged in by hand
        base = self.pair()[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts')
        base2 = self.w.commit({**self.tree, 'apps/server/src/x.ts': lines(30, ['main'], 3)}, [base])   # a conflict
        merged = self.w.merge(head, base2, files={**self.tree, 'apps/server/src/x.ts': lines(30, ['main y'], 3)})
        reads = [self.said('code', read, FIX), self.said('code', head), self.said('code', merged)]
        code, out = self.check(base2, merged, reads)
        self.assertEqual(code, 0, out)   # the resolution changes the own diff: a read of its own, no fix round
        self.assertIn('round 2 of 2 (3 reads:', out)
        # The same merge after a round with a major is a fix round: git cannot tell a resolution from a fix.
        held = [self.said('code', read, FIX), self.said('code', head, 'blocker: none', 'major: still racy'),
                self.said('code', merged)]
        code, out = self.check(base2, merged, held)
        self.assertEqual(code, 0, out)   # counted as round 3, and the cap holds nothing (owner 12-13)
        self.assertIn('round 3 of 2', out)

    def test_old_reports_without_a_findings_section_count_every_round_as_before(self):   # old state
        base = self.pair()[0]
        read, head = self.fixed(base, 'apps/server/src/x.ts')
        confirm = self.w.commit({**self.tree, 'apps/server/src/x.ts': lines(30, ['z'], 3)}, [head])
        old = [self.said('code', read, 'Looks fine to me.'), self.said('code', head, 'LGTM')]
        code, out = self.check(base, confirm, old + [self.said('code', confirm)])
        self.assertEqual(code, 0, out)   # their findings cannot be read, so each read after them counts; the cap holds nothing
        self.assertIn('round 3 of 2', out)
        edited = [self.said('code', read, *self.NO_MAJOR, edited=True), self.said('code', head, hidden=True)]
        code, out = self.check(base, confirm, edited + [self.said('code', confirm)])
        self.assertEqual(code, 0, out)   # an edited or hidden report's findings are not read either
        self.assertIn('round 3 of 2', out)
        self.assertEqual(self.check(base, confirm, [])[0], 1)   # no lens: round 0, and the code lens is missing


class ForkConfigRulesBare(ForkConfigRules):
    BARE = True


class FetchTimeout(unittest.TestCase):   # #740 round 2, B minor 4: a hung fetch of a read commit never hangs the check
    def test_a_fetch_that_takes_too_long_failed(self):
        timeouts = []

        def run(cmd, **kw):
            timeouts.append(kw.get('timeout'))
            raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(H.subprocess, 'run', run):
            self.assertFalse(H.Checkout(d, bare=(A, A)).fetch(A))
        self.assertEqual(timeouts, [H.FETCH_SECONDS])

    def test_the_callers_time_limit_ends_the_check_with_its_reason(self):   # ci/v85 review minor: an 11-min job cap
        timeouts = []

        def run(cmd, **kw):
            timeouts.append(kw.get('timeout'))
            raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.object(H.subprocess, 'run', run):
            checkout = H.Checkout(d, bare=(C, A), limit=60)
            self.assertFalse(checkout.fetch(B))
            self.assertLessEqual(timeouts[0], 60, 'the fetch ends within the caller\'s limit, not FETCH_SECONDS')
            checkout.until = time.monotonic() - 1   # spent: no fetch is started, and the reason says why
            checkout.has = lambda sha: False
            ok, why = H.same_change(checkout, A, B)
        self.assertEqual(len(timeouts), 1)
        self.assertFalse(ok)
        self.assertIn('--time-limit 60 s', why)


class GitEnvironment(unittest.TestCase):   # #442 item 2: pr_queue.GIT_RUN
    """The gate's git calls get no program or transport of the job's environment where none can be needed: its local
    calls reach no remote, and its fetch from GitHub (https) needs git's own helpers only. The checkout mode fetches
    from the caller's origin, which may need them (ssh), so it keeps them, as before."""
    def setUp(self):
        self.JOB = {k: 'job-' + k for k in pr_queue.GIT_RUN}

    def envs(self, call):
        seen = []

        def run(argv, **kw):
            seen.append(kw['env'])
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')
        work = tempfile.mkdtemp(prefix='head-check-env-')
        self.addCleanup(shutil.rmtree, work, True)
        with unittest.mock.patch.object(subprocess, 'run', run), unittest.mock.patch.dict(os.environ, self.JOB):
            call(work)
        self.assertTrue(seen)
        return [{k: env[k] for k in pr_queue.GIT_RUN if k in env} for env in seen]

    def test_the_gate_runs_no_program_of_the_job_but_gits_own_for_its_fetch(self):
        github = f'https://github.com/{REPO}.git'
        exec_path = {'GIT_EXEC_PATH': 'job-GIT_EXEC_PATH'}
        for name, call, want in (
                ('git init', lambda d: head_gate.bare_repository(d, 'gate'), {}),
                ('merge-tree', lambda d: H.Checkout(d, bare=(C, A), remote=github).git('merge-tree', C, A), {}),
                ('cat-file', lambda d: H.Checkout(d, bare=(C, A), remote=github).has(A), {}),
                ('the gate fetch', lambda d: head_gate.fetch(H.Checkout(d, bare=(C, A), remote=github), C, A),
                 exec_path),
                ('a read commit fetched', lambda d: H.Checkout(d, bare=(C, A), remote=github).fetch(A), exec_path),
                ('--remote of the owner', lambda d: H.Checkout(d, bare=(C, A), remote='ssh://git@host/r.git').fetch(A),
                 self.JOB)):
            with self.subTest(name):
                envs = self.envs(call)
                self.assertEqual(envs[0], want)
                self.assertTrue(all(e == {} for e in envs[1:]), envs)   # cat-file -e after a fetch: local

    def test_every_call_reads_no_attributes_and_speaks_one_language(self):   # #450 items 1 and 4
        github = f'https://github.com/{REPO}.git'
        seen = []

        def run(argv, **kw):
            seen.append(kw['env'])
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')
        work = tempfile.mkdtemp(prefix='head-check-env-')
        self.addCleanup(shutil.rmtree, work, True)
        job = {'LC_ALL': 'de_DE.ISO-8859-1', 'LANGUAGE': 'de', 'GIT_ATTR_SOURCE': 'refs/heads/evil'}
        with unittest.mock.patch.object(subprocess, 'run', run), unittest.mock.patch.dict(os.environ, job):
            head_gate.bare_repository(work, 'gate')
            head_gate.fetch(H.Checkout(work, bare=(C, A), remote=github), C, A)
            H.Checkout(work, bare=(C, A), remote=github).git('merge-tree', C, A)
            H.Checkout(work).git('merge-tree', C, A)
            H.Checkout(work).fetch(A)
        self.assertEqual(len(seen), 6)
        for env in seen:
            self.assertEqual((env['LC_ALL'], env['GIT_ATTR_SOURCE']), ('C', '4b825dc642cb6eb9a060e54bf8d69288fbee4904'))

    def test_the_gates_local_calls_and_github_fetch_write_no_trace(self):   # #457 item 4: merge-tree's stderr is
        github = f'https://github.com/{REPO}.git'                           # put into the public summary
        trace = {'GIT_TRACE': '1', 'GIT_TRACE_PACKET': '1', 'GIT_TRACE2_EVENT': '1', 'GIT_CURL_VERBOSE': '1',
                 'GIT_TRACE_REDACT': '0'}
        for name, call, kept in (
                ('git init', lambda d: head_gate.bare_repository(d, 'gate'), False),
                ('merge-tree', lambda d: H.Checkout(d, bare=(C, A), remote=github).git('merge-tree', C, A), False),
                ('the gate fetch', lambda d: head_gate.fetch(H.Checkout(d, bare=(C, A), remote=github), C, A), False),
                ('the checkout mode', lambda d: H.Checkout(d).git('merge-base', C, A), True)):   # its own origin
            with self.subTest(name):
                seen = []

                def run(argv, **kw):
                    seen.append(kw['env'])
                    return types.SimpleNamespace(returncode=0, stdout='', stderr='')
                work = tempfile.mkdtemp(prefix='head-check-env-')
                self.addCleanup(shutil.rmtree, work, True)
                with unittest.mock.patch.object(subprocess, 'run', run), unittest.mock.patch.dict(os.environ, trace):
                    call(work)
                self.assertTrue(seen)
                got = {k: seen[0][k] for k in trace if k in seen[0]}
                self.assertEqual(got, trace if kept else {})

    def test_the_checkout_mode_keeps_them_as_before(self):   # old callers: its origin is the caller's
        for name, call in (('merge-base', lambda d: H.Checkout(d).git('merge-base', C, A)),
                           ('fetch', lambda d: H.Checkout(d).fetch(A))):
            with self.subTest(name):
                self.assertEqual(self.envs(call)[0], self.JOB)


class ChangedPaths(unittest.TestCase):
    """changed_paths and path_judgement against git answers a real repository rarely gives."""
    def fake(self, *answers):
        answers = list(answers)

        class Checkout:
            def git(self, *a, **kw):
                code, out = answers.pop(0)
                return types.SimpleNamespace(returncode=code, stdout=out, stderr='boom' if code else '')

            def merge_parents(self):
                return (C, A)
        return Checkout()

    def test_every_failure_is_a_reason_never_an_empty_list(self):
        for name, answers, says in (
                ('merge-base fails', [(1, '')], 'no merge base'),
                ('merge-base prints no sha', [(0, 'not a sha\n')], 'no merge base'),
                ('diff fails', [(0, B + '\n'), (1, '')], 'git diff'),
                ('diff unreadable', [(0, B + '\n'), (0, 'Q\0a\0')], 'does not know'),
                ('diff cut short', [(0, B + '\n'), (0, 'M\0a')], 'cut short'),
                ('second base fails', [(0, f'{B}\n{C}\n'), (0, 'M\0a\0'), (1, '')], 'git diff')):
            with self.subTest(name):
                changes, why = H.changed_paths(self.fake(*answers), C, A)
                self.assertIsNone(changes)
                self.assertIn(says, why)

    def test_git_stderr_that_is_not_utf8_is_written_escaped(self):   # #374 item 5: no UnicodeEncodeError on print
        class Checkout:
            def git(self, *a, **kw):
                if a[0] == 'merge-base':
                    return types.SimpleNamespace(returncode=0, stdout=B + '\n', stderr='')
                bad = b"fatal: bad \xff name".decode('utf-8', 'surrogateescape')   # surrogateescape keeps the byte
                return types.SimpleNamespace(returncode=128, stdout='', stderr=bad)
        changes, why = H.changed_paths(Checkout(), C, A)
        self.assertIsNone(changes)
        self.assertIn('fatal: bad \\xff name', why)
        why.encode('utf-8')   # printed and written as UTF-8: no lone surrogate may reach it

    def test_every_merge_base_adds_its_paths(self):   # criss-cross: more paths, never fewer
        changes, why = H.changed_paths(self.fake((0, f'{B}\n{C}\n'), (0, 'M\0a\0'), (0, 'M\0b\0')), C, A)
        self.assertEqual((changes, why), ([('M', ('a',)), ('M', ('b',))], None))

    def test_a_checkout_without_merge_parents_is_not_judged(self):
        co = self.fake()
        co.merge_parents = lambda: None
        rules = config.parse(json.dumps(review_cfg())).review
        self.assertEqual(H.path_judgement(co, rules, CONFIG_PATH)[0], None)


# --- reading GitHub, the outputs, re-runs and stops -------------------------------------------------------------
class MergedConfig(unittest.TestCase):
    """merged_config_problem when reading the config fails in a way a real repository rarely shows: never an exception
    out of it, always a refusal that says why (#388 item 3)."""

    def test_any_exception_while_reading_is_a_refusal(self):
        class Checkout:
            bare = None

            def merge_parents(self):
                return (C, A)

            def git(self, *a, **kw):
                raise OSError('git vanished')
        why = H.merged_config_problem(Checkout(), CONFIG_PATH)
        self.assertIn(f'the config {CONFIG_PATH} this pull request would merge could not be checked, so it is not '
                      'passed: OSError: git vanished', why)

    def test_a_config_over_the_size_cap_is_never_read(self):   # its size comes first: a 1 GB blob never reaches memory
        for size in ('999999999', 'nonsense', str(32 * 1024 + 1)):
            with self.subTest(size):
                why = H.merged_config_problem(reading({('cat-file', '-s'): (0, size + '\n')}), CONFIG_PATH)
                self.assertIn(f'leaves {CONFIG_PATH} at {size} bytes, over the {H.MAX_CONFIG_BYTES} bytes', why)
        text = json.dumps(CFG_RAW)   # exactly at the cap: read and parsed
        self.assertIsNone(H.merged_config_problem(
            reading({('cat-file', '-s'): (0, f'{32 * 1024}\n'), ('cat-file', 'blob'): (0, text)}), CONFIG_PATH))

    def test_text_that_breaks_the_parser_is_a_refusal(self):
        for name, text, why in (('deep nesting', '[' * 20000, 'RecursionError'),
                                ('a number too long for int', '{"wait_seconds": ' + '9' * 5000 + '}', 'not JSON')):
            with self.subTest(name):
                self.assertIn(why, H.config_text_problem(text, CONFIG_PATH))

    def test_a_case_twin_listing_that_fails_is_a_refusal(self):   # #435 item 5: fewer twins would pass
        text = json.dumps(CFG_RAW)

        def ls_tree(*a):
            if '--' in a:   # tree_entry: the config is a file
                return types.SimpleNamespace(returncode=0, stdout=f'100644 blob {"2" * 40}\t{a[-1]}\0', stderr='')
            return types.SimpleNamespace(returncode=128, stdout='', stderr='fatal: not a tree object')
        answers = {('cat-file', '-s'): (0, f'{len(text)}\n'), ('cat-file', 'blob'): (0, text)}
        why = H.merged_config_problem(reading({**answers, 'ls-tree': ls_tree}), CONFIG_PATH)
        self.assertIn('could not be checked, so it is not passed: ValueError: git ls-tree', why or '')

    def test_case_twins_fold_nfc_and_nfd(self):   # #435 item 4: macOS file systems hold both forms as one name
        sub = 'e' * 40
        trees = {C: f'040000 tree {sub}\t.github\0',
                 sub: ''.join(f'100644 blob {B}\t{n}\0' for n in ('caf\u00e9.json', 'cafe\u0301.json', 'CAFE\u0301.json',
                                                                  'cafe.json'))}

        class Listing:
            def git(self, *a, **kw):
                return types.SimpleNamespace(returncode=0, stdout=trees[a[2]], stderr='')
        for rel in ('.github/caf\u00e9.json', '.github/cafe\u0301.json'):
            with self.subTest(rel=ascii(rel)):
                self.assertEqual(H.case_matches(Listing(), C, rel), {'.github/caf\u00e9.json', '.github/cafe\u0301.json',
                                                                     '.github/CAFE\u0301.json'})

    def test_case_twins_fold_fully_not_only_lower_case(self):   # #442 item 3: casefold, never lower
        sub = 'e' * 40
        names = ('strasse.json', 'STRASSE.json', '\u017ftrasse.json', 'stra\u00dfe.json', 'strase.json', 'strasse.jsom')
        trees = {C: f'040000 tree {sub}\t.github\0', sub: ''.join(f'100644 blob {B}\t{n}\0' for n in names)}

        class Listing:
            def git(self, *a, **kw):
                return types.SimpleNamespace(returncode=0, stdout=trees[a[2]], stderr='')
        self.assertEqual(H.case_matches(Listing(), C, '.github/strasse.json'),
                         {'.github/' + n for n in names[:4]})   # the long s folds to s, sharp s to ss

    def test_a_config_that_is_not_utf8_is_a_refusal(self):   # strict: a config is text, and base_config reads it so
        def blob(*a):
            b'{"x": "\xff"}'.decode()
        why = H.merged_config_problem(reading({('cat-file', '-s'): (0, '9\n'), ('cat-file', 'blob'): blob}),
                                      CONFIG_PATH)
        self.assertIn('could not be checked, so it is not passed: UnicodeDecodeError', why)

    def test_the_caps_are_the_documented_values_exactly_at_and_one_over(self):   # #413 item 4: the docs name them
        self.assertEqual((H.MAX_CONFIG_BYTES, H.MAX_GLOB_LENGTH, H.MAX_GLOB_TOTAL, H.MAX_ORDER_STEPS),
                         (32 * 1024, 128, 16384, 1_000_000))
        cfg = dict(CFG_RAW, lens_format_doc='')
        cfg['lens_format_doc'] = 'd' * (32 * 1024 - len(json.dumps(cfg)))
        self.assertIsNone(H.config_text_problem(json.dumps(cfg), CONFIG_PATH))   # 32 KiB exactly
        cfg['lens_format_doc'] += 'd'
        self.assertIn('at 32769 bytes, over the 32768 bytes', H.config_text_problem(json.dumps(cfg), CONFIG_PATH) or '')

        def rules(*globs):
            return {'review': {'rules': [{'paths': list(globs)}]}}
        self.assertIsNone(H.glob_cap_problem(rules('g' * 128)))
        self.assertIn('a glob of 129 characters, over the 128', H.glob_cap_problem(rules('g' * 129)) or '')
        self.assertIsNone(H.glob_cap_problem(rules(*['g' * 128] * 128)))   # 16,384 in all
        self.assertIn('globs of 16385 characters in all, over the 16384',
                      H.glob_cap_problem(rules(*['g' * 128] * 128, 'g')) or '')

    def test_a_merge_tree_that_fails_is_refused_whatever_it_printed(self):   # #413 item 4: exit 2 or more
        text = json.dumps(CFG_RAW)
        for code in (2, 128):
            with self.subTest(code):
                checkout = reading({'merge-tree': (code, 'f' * 40 + '\n'), ('cat-file', '-s'): (0, f'{len(text)}\n'),
                                    ('cat-file', 'blob'): (0, text)}, bare=(C, A))
                why = H.merged_config_problem(checkout, CONFIG_PATH)
                self.assertIn(f'git merge-tree of the base {C[:12]} and the head {A[:12]} failed', why or '')
        clean = reading({**checkout.answers, 'merge-tree': (0, 'f' * 40 + '\n')}, bare=(C, A))
        self.assertIsNone(H.merged_config_problem(clean, CONFIG_PATH))   # the same answers with exit 0 pass

    def test_a_tree_entry_git_lists_oddly_is_a_refusal(self):   # #413 item 1: only one record, of the config's path
        for name, out in (('another path', f'100644 blob {B}\tother.json\0'),
                          ('two records', f'100644 blob {B}\t{CONFIG_PATH}\x00100644 blob {B}\t{CONFIG_PATH}\0'),
                          ('no sha', f'100644 blob xyz\t{CONFIG_PATH}\0'), ('no mode', f'blob {B}\t{CONFIG_PATH}\0'),
                          ('a mode that is none', f'10o644 blob {B}\t{CONFIG_PATH}\0')):
            with self.subTest(name):
                why = H.merged_config_problem(reading({'ls-tree': (0, out)}), CONFIG_PATH)
                self.assertIn('could not be checked, so it is not passed', why or '')
        why = H.merged_config_problem(reading({'ls-tree': (128, '')}), CONFIG_PATH)
        self.assertIn('could not be checked, so it is not passed', why or '')


def reading(answers, bare=None):
    """A checkout of the base C and the head A whose git answers each call by its words (`merge-tree`, `ls-tree`, or
    the first two): (code, stdout), or a function that raises. Without an `ls-tree` answer the config is a file, the
    base's blob 1... at the base and 2... in the merge. A call it has no answer for fails the test."""
    class Checkout:
        def merge_parents(self):
            return bare or (C, A)

        def git(self, *a, **kw):
            key = 'merge-tree' if 'merge-tree' in a else a[0] if a[0] == 'ls-tree' else a[:2]
            answer = self.answers.get(key)
            if answer is None and key == 'ls-tree':
                answer = (0, f'100644 blob {("1" if a[2] == C else "2") * 40}\t{a[-1]}\0')
            if answer is None:
                raise AssertionError(f'read: {a}')
            if callable(answer):
                return answer(*a)
            return types.SimpleNamespace(returncode=answer[0], stdout=answer[1], stderr='boom' if answer[0] else '')
    checkout = Checkout()
    checkout.bare, checkout.answers = bare, answers
    return checkout


# The shapes the #378 security lens measured, and the worst ones under the caps: each in a child process with a time and
# a memory limit, so a regression stalls or fails this test, never the run.
HOSTILE_SECONDS = 20


def _hostile_rules(globs, weight='normal'):
    rules = [{'name': f'r{i}', 'weight': weight, 'paths': [g], 'lenses': [f'l{i}']} for i, g in enumerate(globs)]
    lenses = {f'l{i}': {'prompt': f'.github/lenses/l{i}.md'} for i in range(len(globs))}
    block = {**REVIEW_BLOCK, 'mode': 'enforce', 'min_lenses': {'critical': 1, 'normal': 1, 'light': 0},
             'lenses': {**REVIEW_BLOCK['lenses'], **lenses},
             'rules': [REVIEW_BLOCK['rules'][0]] + rules + [REVIEW_BLOCK['rules'][-1]]}
    return {**CFG_RAW, 'review': block}


def _one_rule_of(globs):
    cfg = _hostile_rules(['r0/**'])
    cfg['review']['rules'][1]['paths'] = globs
    return cfg


def _star(tag, n):
    """One segment of n characters, `*a*a*...*<tag>`: the per-segment search walks n x n states."""
    body = '*'
    while len(body) + 2 + len(tag) <= n:
        body += 'a*'
    return body + tag


def _alternating(tag, n):
    body = ''
    while len(body) + 5 + len(tag) + 1 <= n:
        body += '**/x/'
    return body + tag


class HostileConfig(unittest.TestCase):
    def run_child(self, text):
        import resource
        with tempfile.TemporaryDirectory(prefix='head-check-hostile-') as d:
            path = os.path.join(d, 'config.json')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
            code = ('import json, sys, time\n'
                    f'sys.path.insert(0, {HERE!r})\n'
                    'import head_check as H\n'
                    'text = open(sys.argv[1], encoding="utf-8").read()\n'
                    't = time.monotonic()\n'
                    f'why = H.config_text_problem(text, {CONFIG_PATH!r})\n'
                    'print(json.dumps({"why": why, "seconds": time.monotonic() - t}))\n')

            def limit():   # 1 GiB: the long-glob shape reached 2.9 GB before
                resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
            r = subprocess.run([sys.executable, '-I', '-B', '-c', code, path], capture_output=True, text=True,
                               timeout=HOSTILE_SECONDS, preexec_fn=limit)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return json.loads(r.stdout)

    def test_the_shapes_the_lens_measured_are_refused_fast(self):
        two_long = _hostile_rules(['**/x/' * 2000 + 'a', '**/x/' * 2000 + 'b'], 'critical')   # 20 KB: MemoryError
        hundred = _hostile_rules([f'{_alternating(f"e{i}", 600)}' for i in range(100)])        # 44 KB+: 15.6 s
        for name, text, why in (
                ('two globs of 4,000 segments', json.dumps(two_long), 'characters, over the'),
                ('100 rules of 120 segments', json.dumps(hundred), 'bytes the check reads'),
                ('100 rules of 60 characters',   # under the glob cap since #1966: the order check's step budget
                 json.dumps(_hostile_rules([_alternating(f'e{i}', 60) for i in range(100)])),
                 f'stopped after {H.MAX_ORDER_STEPS} search steps'),
                ('300 globs of 60 characters', json.dumps(_one_rule_of([f'**/x/e{i:03}/' + 'y' * 48 for i in range(300)])), f'over the {H.MAX_GLOB_TOTAL} the check reads'),
                ('200,000 brackets', '[' * 200000, 'bytes the check reads'),
                ('nesting under the size cap', '[' * (H.MAX_CONFIG_BYTES - 1), 'RecursionError')):
            with self.subTest(name):
                got = self.run_child(text)
                self.assertIsInstance(got['why'], str)
                self.assertIn(why, got['why'])

    def test_the_worst_shapes_under_the_caps_finish(self):
        n = H.MAX_GLOB_LENGTH
        k = (H.MAX_GLOB_TOTAL - len(''.join(_hostile_rules([])['review']['rules'][0]['paths'] + ['**']))) // n
        long_name = {**review_cfg('enforce'), 'lens_format_doc': 'x'}
        long_name['review'] = json.loads(json.dumps(long_name['review']))
        long_name['review']['rules'][0]['name'] = 'n' * (H.MAX_CONFIG_BYTES - 2000)
        lens_name = 'data ' + 'r2 ' * ((H.MAX_CONFIG_BYTES - 2000) // 3)
        count = H.MAX_GLOB_TOTAL // 7
        while len(json.dumps(_hostile_rules([f'**/d{i}' for i in range(count)]))) > H.MAX_CONFIG_BYTES:
            count -= 10
        many = _hostile_rules([f'**/d{i}' for i in range(count)])   # as many rules as fit: every pair is compared
        # The glob shapes never meet, so every pair is searched to the end, or to the order check's step budget (#1966):
        # under the glob cap they are refused by it; the most of them it lets through (11 and 13, measured) parse.
        steps = f'stopped after {H.MAX_ORDER_STEPS} search steps'
        for name, cfg, parses in (
                ('one long segment per glob', _hostile_rules([_star(f'e{i}', n) for i in range(k)]), steps),
                ('many segments per glob', _hostile_rules([_alternating(f'e{i}', n) for i in range(k)]), steps),
                ('the most long segments it lets through', _hostile_rules([_star(f'e{i}', n) for i in range(11)]),
                 True),
                ('the most long globs it lets through', _hostile_rules([_alternating(f'e{i}', n) for i in range(13)]),
                 True),
                ('many small rules', many, steps),
                ('a long rule name', long_name, True),
                ('a long lens name', {**CFG_RAW, 'review': {**REVIEW_BLOCK, 'lenses': {
                    **REVIEW_BLOCK['lenses'], lens_name: {'prompt': '.github/lenses/x.md'}}}}, False)):
            with self.subTest(name):
                text = json.dumps(cfg)
                self.assertLessEqual(len(text.encode()), H.MAX_CONFIG_BYTES, 'not under the size cap')
                got = self.run_child(text)
                self.assertLess(got['seconds'], HOSTILE_SECONDS / 2, got)
                if parses is True:
                    self.assertIsNone(got['why'])
                elif parses:
                    self.assertIn(parses, got['why'] or '')
                else:   # an answer that says why, never a crash
                    self.assertIn(CONFIG_PATH, got['why'])


class Runs(unittest.TestCase):
    BARE = False

    def setUp(self):
        self.w = World(self.BARE)
        self.addCleanup(self.w.close)
        self.p = Posts()
        self.m0 = m0 = self.w.commit(base_files())
        self.read = self.w.commit(base_files(**{'x.py': lines(extra=['fix'], at=20)}), [m0])
        self.path = self.w.checkout(m0, self.read)
        self.good = json.dumps(pr([self.p.lens('correctness', self.read)], head=self.read))
        self.stale = json.dumps(pr([self.p.lens('correctness', m0)], head=self.read))
        self.files = tempfile.mkdtemp(prefix='head-check-files-')
        self.addCleanup(shutil.rmtree, self.files, True)
        self.env = {'GITHUB_STEP_SUMMARY': os.path.join(self.files, 'summary.md'),
                    'GITHUB_OUTPUT': os.path.join(self.files, 'output')}

    def read_file(self, name):
        path = os.path.join(self.files, name)
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read()

    def test_a_gh_error_fails_after_the_retries(self):
        calls, sleeps = [], []
        code, out = run_cli(self.path, fake_gh((1, ''), calls=calls), env=self.env, sleeps=sleeps)
        self.assertEqual(code, 1)
        self.assertEqual(len([c for c in calls if c[:2] == ('pr', 'view')]), H.ATTEMPTS)
        self.assertEqual(sleeps, [H.RETRY_SECONDS] * (H.ATTEMPTS - 1))
        self.assertIn('::error::', out)
        self.assertEqual(self.read_file('output'), 'result=fail\n')
        # The default branch's tip (checkout mode: the config's commit) unread, or one GitHub names that cannot be
        # fetched: refused (nothing of the head was judged), never a pass, nothing else read. Bare, the gate named it (--base): it is never read here.
        for tip, want in (([(1, '')] * H.ATTEMPTS, H.REFUSED),
                          ([(0, '{"data": {"repository": null}}')] * H.ATTEMPTS, H.REFUSED),
                          ('e' * 40, H.REFUSED)):
            with self.subTest(tip=tip):
                calls = []
                code, out = run_cli(self.path, fake_gh((0, self.good), calls=calls, tip=tip), env=self.env)
                self.assertEqual(code, 0 if self.BARE else want, out)
                self.assertEqual(pr_reads(calls) == [], not self.BARE)

    def test_one_failed_read_is_retried(self):
        self.assertEqual(run_cli(self.path, fake_gh((1, ''), (0, self.good)))[0], 0)

    def test_an_answer_that_is_not_a_pr_fails(self):
        for text in ('', 'null', '[]', '{}', '{"isDraft": "no", "comments": [], "reviews": []}',
                     json.dumps(dict(pr(), comments=None)), json.dumps(dict(pr(), reviews=None))):
            with self.subTest(text=text):
                self.assertEqual(run_cli(self.path, fake_gh((0, text)))[0], 1)

    def review_pr(self, n=1, others=0):
        lens_review = gh_review(f'{LENS}: correctness · reviewer: x · read at: {self.read}\nfindings: none', n)
        reviews = [gh_review('looks fine', i) for i in range(n + 1, n + 1 + others)] + [lens_review]
        return reviews, json.dumps(pr(reviews=reviews, head=self.read))

    def test_a_review_counts_only_when_its_own_flags_say_unedited(self):   # issue #56
        reviews, answer = self.review_pr()
        code, out = run_cli(self.path, fake_gh((0, answer), flags=[flags_page(*reviews)]))
        self.assertEqual(code, 0, out)
        code, out = run_cli(self.path, fake_gh((0, answer), flags=[flags_page(*reviews, edited=True)]))
        self.assertEqual(code, 1, out)
        self.assertIn('edited after posting', out)
        code, out = run_cli(self.path, fake_gh((0, answer), flags=[flags_page()]))   # the review is not in the answer
        self.assertEqual(code, 1, out)
        self.assertIn(lens.FLAGS_UNREAD, out)

    def test_a_failed_flags_read_fails_after_the_retries(self):   # unknown never passes
        reviews, answer = self.review_pr()
        calls, sleeps = [], []
        code, out = run_cli(self.path, fake_gh((0, answer), calls=calls, flags=[]), env=self.env, sleeps=sleeps)
        self.assertEqual(code, 1, out)
        self.assertEqual(pr_reads(calls), [('pr', 'view'), ('api', 'graphql')] * H.ATTEMPTS)
        self.assertIn('edit flags', out)
        self.assertEqual(self.read_file('output'), 'result=fail\n')
        code, out = run_cli(self.path, fake_gh((0, answer), flags=[(1, ''), flags_page(*reviews)]))
        self.assertEqual(code, 0, out)   # one failed read is retried, the view with it

    def test_more_than_100_reviews_are_all_read(self):
        reviews, answer = self.review_pr(n=1, others=149)   # the lens review is the last of 150
        pages = [flags_page(*reviews[:100], more='c1'), flags_page(*reviews[100:])]
        calls = []
        code, out = run_cli(self.path, fake_gh((0, answer), calls=calls, flags=pages))
        self.assertEqual(code, 0, out)
        self.assertEqual(sum(c == ('api', 'graphql') for c in pr_reads(calls)), 2)
        code, out = run_cli(self.path, fake_gh((0, answer), flags=pages[:1]))   # page 2 fails every time
        self.assertEqual(code, 1, out)

    def inline_lens(self, sha, name='correctness', **kw):
        return inline_node(f'{LENS}: {name} · reviewer: x · read at: {sha}\nfindings: none', **kw)

    def test_an_inline_lens_comment_is_a_lens_comment(self):   # on a line of the diff: gh pr view lists none of them
        bare = json.dumps(pr(head=self.read))   # no comment and no review that gh pr view shows
        code, out = run_cli(self.path, fake_gh((0, bare), flags=[flags_page(inline=[self.inline_lens(self.read)])]),
                            env=self.env)
        self.assertEqual(code, 0, out)
        self.assertIn('| correctness | ok |', self.read_file('summary.md'))
        code, out = run_cli(self.path, fake_gh((0, bare), flags=[flags_page(inline=[self.inline_lens(self.m0)])]))
        self.assertEqual(code, 1, out)   # before: "no lens comments ... nothing to compare", a pass
        self.assertIn(f'not the change read at {self.m0[:12]}', out)

    def test_an_inline_lens_meets_a_required_lens(self):
        bare = json.dumps(pr(head=self.read))
        gh = fake_gh((0, bare), flags=[flags_page(inline=[self.inline_lens(self.read, 'design')])])
        self.assertEqual(run_cli(self.path, gh, '--required-lenses', 'design')[0], 0)

    def test_an_inline_look_alike_or_a_changed_inline_lens_fails(self):   # reads nothing, like any other comment
        bare = json.dumps(pr(head=self.read))
        for node, says in ((self.inline_lens(self.read[:7]), 'reads nothing'),
                           (self.inline_lens(self.read, includesCreatedEdit=True), 'edited after posting'),
                           (self.inline_lens(self.read, isMinimized=True), 'hidden'),
                           (inline_node(f'read at: {self.read}'), 'reads nothing')):
            with self.subTest(node=node['body'][:30], says=says):
                code, out = run_cli(self.path, fake_gh((0, bare), flags=[flags_page(inline=[node])]))
                self.assertEqual(code, 1, out)
                self.assertIn(says, out)

    def test_inline_and_plain_lenses_must_read_one_head(self):
        answer = json.dumps(pr([self.p.lens('correctness', self.read)], head=self.read))
        code, out = run_cli(self.path, fake_gh((0, answer),
                                               flags=[flags_page(inline=[self.inline_lens(self.m0, 'design')])]))
        self.assertEqual(code, 1, out)
        self.assertIn('did not all read one head', out)

    def test_a_newer_inline_override_covers_a_stale_lens(self):
        answer = json.dumps(pr([self.p.lens('correctness', self.m0)], head=self.read))
        node = inline_node(f'tool ready --head {self.read}: read it myself')
        self.assertEqual(run_cli(self.path, fake_gh((0, answer), flags=[flags_page(inline=[node])]))[0], 0)
        for change in ({'authorAssociation': 'COLLABORATOR'}, {'includesCreatedEdit': True}, {'isMinimized': True},
                       {'author': {'__typename': 'Bot', 'login': 'owner'}}, {'state': 'PENDING'}):
            with self.subTest(change=change):
                gh = fake_gh((0, answer), flags=[flags_page(inline=[dict(node, **change)])])
                self.assertEqual(run_cli(self.path, gh)[0], 1)

    def test_what_does_not_count_inline_changes_nothing(self):   # a stranger, a bot, a review not submitted, talk
        answer = json.dumps(pr([self.p.lens('correctness', self.read)], head=self.read))
        for change in ({'authorAssociation': 'NONE'}, {'author': {'__typename': 'Bot', 'login': 'some-app'}},
                       {'author': {'__typename': 'User', 'login': 'review-bot'}}, {'state': 'PENDING'}):
            with self.subTest(change=change):
                nodes = [self.inline_lens(self.m0, **change), inline_node('safe to merge', n=2, **change)]
                gh = fake_gh((0, answer), flags=[flags_page(inline=nodes)])
                self.assertEqual(run_cli(self.path, gh)[0], 0)
        talk = [inline_node('nit: rename this'), inline_node('why not a set here?', n=2)]
        self.assertEqual(run_cli(self.path, fake_gh((0, answer), flags=[flags_page(inline=talk)]))[0], 0)

    def test_inline_comments_that_cannot_be_read_fail_a_pr_without_reviews(self):   # unknown never passes
        calls, sleeps = [], []
        code, out = run_cli(self.path, fake_gh((0, self.good), calls=calls, flags=[]), env=self.env, sleeps=sleeps)
        self.assertEqual(code, 1, out)   # before: no review, so no second read, and a pass
        self.assertEqual(pr_reads(calls), [('pr', 'view'), ('api', 'graphql')] * H.ATTEMPTS)
        self.assertIn('inline comments', out)
        self.assertEqual(self.read_file('output'), 'result=fail\n')
        code, out = run_cli(self.path, fake_gh((0, self.good), flags=[(1, ''), flags_page()]))
        self.assertEqual(code, 0, out)   # one failed read is retried, the view with it

    def test_more_than_100_inline_comments_are_all_read(self):
        bare = json.dumps(pr(head=self.read))
        talk = [inline_node(f'c{i}', n=i) for i in range(100)]
        pages = [flags_page(inline=talk, inline_more='i1'), more_comments_page([self.inline_lens(self.m0, n=100)])]
        calls = []
        code, out = run_cli(self.path, fake_gh((0, bare), calls=calls, flags=pages))
        self.assertEqual(code, 1, out)   # the stale lens is comment 101
        self.assertIn(f'not the change read at {self.m0[:12]}', out)
        self.assertIn('id=PRR_inline', calls[-1])
        code, out = run_cli(self.path, fake_gh((0, bare), flags=pages[:1]))   # page 2 fails every time
        self.assertEqual(code, 1, out)
        self.assertIn('could not read the pull request', out)

    def test_a_near_miss_passes_and_the_summary_names_it(self):   # issue #865
        answer = json.dumps(pr([self.p.lens('correctness', self.read), self.p.post('## Lens A\nmajor: none')],
                               head=self.read))
        code, out = run_cli(self.path, fake_gh((0, answer)), env=self.env)
        self.assertEqual(code, 0, out)
        self.assertRegex(self.read_file('summary.md'), rf'\| {lens.NOT_LENS} \([^|]*\) \| warn \| no lens marker')
        self.assertIn(f'WARN {lens.NOT_LENS}', out)

    def test_pass_and_fail_reach_the_exit_code_summary_and_output(self):
        code, out = run_cli(self.path, fake_gh((0, self.good)), env=self.env)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read_file('output'), 'result=pass\n')
        self.assertIn('| correctness | ok |', self.read_file('summary.md'))
        os.remove(self.env['GITHUB_OUTPUT'])
        code, out = run_cli(self.path, fake_gh((0, self.stale)), env=self.env)
        self.assertEqual(code, 1, out)
        self.assertEqual(self.read_file('output'), 'result=fail\n')
        self.assertIn('| correctness | fail |', self.read_file('summary.md'))

    def test_a_rerun_on_the_same_head_gives_the_same_answer_and_writes_nothing_else(self):
        refs = self.w.git(self.path, 'for-each-ref')
        for answer in (self.good, self.stale):
            with self.subTest(pass_=answer is self.good):
                calls = []
                first = run_cli(self.path, fake_gh((0, answer), calls=calls))
                self.assertEqual(run_cli(self.path, fake_gh((0, answer), calls=calls)), first)
                self.assertEqual({c[:2] for c in calls}, {('pr', 'view'), ('api', 'graphql')})   # reads only
        self.assertEqual(self.w.git(self.path, 'for-each-ref'), refs)
        if not self.BARE:   # a bare repository has no work tree to change
            self.assertEqual(self.w.git(self.path, 'status', '--porcelain'), '')

    def test_a_run_stopped_before_the_answer_leaves_nothing(self):
        def dies(*a):
            raise KeyboardInterrupt   # the job is cancelled while gh runs
        with self.assertRaises(KeyboardInterrupt):
            run_cli(self.path, dies, env=self.env)
        self.assertIsNone(self.read_file('output'))
        self.assertIsNone(self.read_file('summary.md'))

    def test_refusals_touch_nothing_and_name_every_reason(self):
        calls = []
        out = []
        code = H.cli(['--repo', 'not a repo', '--pr', '', '--config', CONFIG_PATH, *LOCATIONS[self.path],
                      '--required-lenses', '<name>'], env=self.env, gh=fake_gh((0, self.good), calls=calls),
                     out=out.append)
        self.assertEqual(code, H.REFUSED)
        self.assertEqual(calls, [])
        self.assertIsNone(self.read_file('output'))
        for part in ('--repo', '--pr', 'names no lens'):
            self.assertIn(part, out[0])

    def test_a_bad_config_on_the_base_is_refused(self):
        bad = self.w.commit(base_files(cfg_raw={**CFG_RAW, 'lens_author_associations': ['NONE']}), [self.m0])
        path = self.w.checkout(bad, self.read)
        code, out = run_cli(path, fake_gh((0, self.good)))
        self.assertEqual(code, H.REFUSED, out)
        self.assertIn('lens_author_associations', out)

    def test_no_text_from_a_comment_starts_a_workflow_command(self):
        name = 'x%0A::warning::y\r::error::z\n::error::w'
        self.assertNotIn('\n', H.escape(name))
        self.assertNotIn('\r', H.escape(name))
        self.assertIn('%250A', H.escape(name))
        answer = json.dumps(pr([self.p.post(f'{LENS}: {name} · read at: {self.read}\n::error::forged')],
                               head=self.read))
        code, out = run_cli(self.path, fake_gh((0, answer)))
        own = re.compile(r'::error::#7|::notice title=pr_queue head-check config::[0-9a-f]{40}$')   # the check's own
        self.assertTrue(all(not line.startswith('::') or own.match(line) for line in out.splitlines()), out)


class RunsBare(Runs):
    BARE = True


# --- the action -------------------------------------------------------------------------------------------------
class Action(unittest.TestCase):
    """action.yml's step, run as Actions runs it, with a fake python3 that prints its arguments."""

    def setUp(self):
        import yaml
        with open(os.path.join(HERE, 'action.yml')) as f:
            self.action = yaml.safe_load(f)
        self.bin = tempfile.mkdtemp(prefix='head-check-bin-')
        self.addCleanup(shutil.rmtree, self.bin, True)
        with open(os.path.join(self.bin, 'python3'), 'w') as f:
            f.write('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
        os.chmod(os.path.join(self.bin, 'python3'), 0o755)

    def run_step(self, **env):
        step = next(s for s in self.action['runs']['steps'] if s.get('id') == 'check')
        base = {'REPO': REPO, 'PR': '7', 'CONFIG': CONFIG_PATH, 'CHECKOUT_PATH': '.', 'REQUIRED_LENSES': '',
                'PASS_DRAFTS': 'false', 'GITHUB_ACTION_PATH': HERE}
        return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step['run']],
                              env={'PATH': self.bin + os.pathsep + os.environ['PATH'], **base, **env},
                              capture_output=True, text=True)

    def test_it_runs_the_check_isolated_with_every_input(self):
        r = self.run_step(REQUIRED_LENSES='a\nb', PASS_DRAFTS='true')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split('\n')[:2], ['-I', os.path.join(HERE, 'head_check.py')])
        args = r.stdout.split('\n')[2:]
        self.assertEqual(args[args.index('--config') + 1], CONFIG_PATH)   # a repository path, read from the base
        self.assertEqual(args[args.index('--required-lenses') + 1], 'a')
        self.assertIn('--pass-drafts', args)
        self.assertNotIn('--pass-drafts', self.run_step().stdout.split('\n'))

    def test_a_pass_drafts_that_is_not_true_or_false_is_refused(self):
        r = self.run_step(PASS_DRAFTS='yes')
        self.assertEqual(r.returncode, 2)
        self.assertIn('::error::', r.stdout)

    def test_the_refusal_does_not_echo_the_pass_drafts_value(self):   # a newline in it could start a command
        r = self.run_step(PASS_DRAFTS='yes\n::warning::forged')
        self.assertEqual(r.returncode, 2)
        self.assertNotIn('forged', r.stdout + r.stderr)

    def test_the_git_clean_check_reads_the_path_input(self):
        """The first step checks the checkout at `path`, not the workspace: with the good checkout in src/ and a planted
        one at the top, path src passes; with the two swapped, it is refused."""
        step = self.action['runs']['steps'][0]
        self.assertIn('git_clean.py', step['run'])
        ws = tempfile.mkdtemp(prefix='head-check-ws-')
        self.addCleanup(shutil.rmtree, ws, True)
        env = {k: {'${{ inputs.path }}': 'src'}[v] for k, v in step['env'].items()}
        for good, bad in (('src', '.'), ('.', 'src')):
            with self.subTest(good=good):
                for p in ('.git', 'src'):
                    shutil.rmtree(os.path.join(ws, p), True)
                for p in (good, bad):
                    subprocess.run(['git', 'init', '-q', os.path.join(ws, p)], check=True, capture_output=True,
                                   env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'})
                with open(os.path.join(ws, bad, '.git', 'config'), 'a') as f:
                    f.write('[core]\n\tfsmonitor = true\n')
                r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step['run']], cwd=ws,
                                   env={'PATH': os.environ['PATH'], 'GITHUB_ACTION_PATH': HERE, 'GITHUB_WORKSPACE': ws,
                                        **env}, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0 if good == 'src' else 2, r.stdout + r.stderr)

    def test_the_defaults_are_the_pull_request_events(self):
        inputs = self.action['inputs']
        self.assertEqual(inputs['pr']['default'], '${{ github.event.pull_request.number }}')
        self.assertEqual(inputs['pass-drafts']['default'], 'false')
        self.assertTrue(inputs['config']['required'])
        self.assertEqual(self.action['outputs']['result']['value'], '${{ steps.check.outputs.result }}')


class ReadmeExample(unittest.TestCase):
    """README.md's usage example: the triggers a base change needs, and the action pinned by sha."""

    def setUp(self):
        import re, yaml
        with open(os.path.join(HERE, 'README.md')) as f:
            text = f.read()
        blocks = re.findall(r'```yaml\n(.*?)```', text, re.S)
        self.assertEqual(len(blocks), 1)
        self.example = yaml.safe_load(blocks[0])
        self.text = blocks[0]

    def test_the_triggers_rerun_it_on_a_base_change_and_on_ready(self):
        types = self.example[True]['pull_request']['types']   # yaml reads `on` as True
        for kind in ('opened', 'synchronize', 'reopened', 'ready_for_review', 'edited'):
            self.assertIn(kind, types)

    def test_the_action_is_pinned_by_a_full_sha_never_by_a_local_path(self):
        import re
        uses = [s['uses'] for job in self.example['jobs'].values() for s in job['steps'] if 'uses' in s]
        mine = [u for u in uses if 'head-check' in u]
        self.assertEqual(len(mine), 1, uses)
        self.assertRegex(mine[0], r'^[^./][^@]*/fork-ci/actions/head-check@<release sha of ci/vN>$')
        self.assertNotIn('uses: ./', self.text)
        self.assertTrue(re.search(r'head-check@<release sha of ci/vN> # ci/vN', self.text))


if __name__ == '__main__':
    unittest.main()
