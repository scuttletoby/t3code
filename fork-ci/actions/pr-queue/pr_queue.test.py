"""Tests of pr_queue.py (run: python3 fork-ci/actions/pr-queue/pr_queue.test.py).

The queue turns auto-merge OFF before it updates a PR from its base and turns it back on, for the new head only, when
that head is exactly the change the review read merged with the base. Every other outcome leaves it OFF with a
comment. For each step: what a rerun, a stop half-way or old state does. Most of these are the source project's queue
tests, ported (README.md, "Where the rules come from"); the rest test what changed in the port.

Real commits in a temporary World: a local bare repository stands in for GitHub, `gh` is a fake, and nothing here can
reach the network or a real gh login (the guard below fails the whole run if anything starts the real `gh`).
"""
import atexit, os, shlex, shutil, sys, tempfile

# --- guard: first, before anything can start gh or git ------------------------------------------------------------
sys.dont_write_bytecode = True   # no __pycache__ next to the scripts
_GUARD = tempfile.mkdtemp(prefix='pr-queue-guard-')
_GH_RAN = os.path.join(_GUARD, 'gh-ran')
os.makedirs(os.path.join(_GUARD, 'bin'))
os.makedirs(os.path.join(_GUARD, 'gh-config'))
with open(os.path.join(_GUARD, 'bin', 'gh'), 'w') as _f:
    _f.write(f'#!/bin/sh\necho "$*" >> {shlex.quote(_GH_RAN)}\n'
             'echo "pr_queue.test.py: a test started the real gh" >&2\nexit 97\n')
os.chmod(os.path.join(_GUARD, 'bin', 'gh'), 0o755)
os.environ['PATH'] = os.path.join(_GUARD, 'bin') + os.pathsep + os.environ.get('PATH', '')
for _k in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'GH_HOST',
           'GITHUB_WORKFLOW', 'GITHUB_RUN_ID'):   # the run a test is in is not the queue's run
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

import argparse, contextlib, dataclasses, fcntl, io, json, re, stat, subprocess, threading, time  # noqa: E402
import unittest, unittest.mock, urllib.parse, zlib  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import lens  # noqa: E402
import pr_queue as Q  # noqa: E402

REAL_HOLDS = Q.holds   # for a test that patches Q.holds and still needs the real one

REPO = 'owner/proj'
CFG_RAW = {
    'required_checks': ['build', 'test', 'review-check'], 'merge_method': 'squash', 'delete_branch': True,
    'bot_logins': ['review-bot'], 'lens_author_associations': ['OWNER', 'COLLABORATOR'], 'override': {'prefix': 'tool ready --head', 'author_association': 'OWNER'},
    'ready_command': 'tool ready {pr}', 'push_command': 'tool push', 'lens_format_doc': 'docs/review.md',
    'head_check': 'review-check',
}
CFG = config.parse(json.dumps(CFG_RAW))
REVIEW = lens.Review(CFG.bot_logins, CFG.override_prefix, CFG.override_association, CFG.lens_author_associations)
H1, H2, H3 = 'a1' * 20, 'b2' * 20, 'c3' * 20   # shas for the lens-read rules only (no git)
TOKENS = {Q.READ_TOKEN: 'run-token', Q.WRITE_TOKEN: 'pat-token'}   # stand-ins: no real token is ever read here
LENS = 'lens'   # built at run time: no line of this file starts with the lens marker
READ_AT = r'(?i)read at\s*:|\blens\s*:'


# --- the World: real commits, a local "GitHub" ----------------------------------------------------------------------
# What git_env sets on every git call of the queue, whatever the job's environment holds.
FORCED = {'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C', **Q.GIT_ENV,
          'GIT_ATTR_SOURCE': '4b825dc642cb6eb9a060e54bf8d69288fbee4904',   # the empty tree
          'GIT_DEFAULT_HASH': 'sha1', 'GIT_DEFAULT_REF_FORMAT': 'files'}   # #457 item 3: what CACHE_CONFIG names
GIT_ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t',
           'GIT_EDITOR': 'true'}


class World:
    """A local bare repository standing in for GitHub (every commit it holds can be fetched by sha, as on GitHub) and
    a work clone that builds the commits."""
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix='pr-queue-world-')
        self.remote, self.work = os.path.join(self.dir, 'github.git'), os.path.join(self.dir, 'work')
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
        """A commit with exactly these files ({path: text}) and these parents; kept on "GitHub" under refs/keep/."""
        for name in os.listdir(self.work):
            if name != '.git':
                p = os.path.join(self.work, name)
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.work, path)) or self.work, exist_ok=True)
            with open(os.path.join(self.work, path), 'w') as f:
                f.write(text)
        self.git(self.work, 'add', '-A')
        tree = self.git(self.work, 'write-tree')
        sha = self.git(self.work, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', msg)
        return self.keep(sha)

    def merge(self, head, base):
        """What `gh pr update-branch` makes: a merge commit (parents head, base) with git's own clean merge result."""
        tree = self.git(self.work, 'merge-tree', '--write-tree', head, base).split()[0]
        return self.keep(self.git(self.work, 'commit-tree', tree, '-p', head, '-p', base, '-m', 'Merge main'))

    def keep(self, sha):
        self.n += 1
        self.git(self.work, 'push', '-q', 'origin', f'{sha}:refs/keep/{self.n}')
        return sha

    def set(self, ref, sha):   # e.g. ('refs/heads/main', M1), ('refs/pull/7/head', H2)
        self.git(self.remote, 'update-ref', ref, sha)


def make_queue(folder, cfg=CFG, sleeps=None, remote=None):
    """A Queue whose STATE, cache and lock are in `folder` (never a real queue's), fetching from `remote`."""
    q = Q.Queue(REPO, cfg, os.path.join(folder, 'state', 'plan.json'), os.path.join(folder, 'cache.git'),
                os.path.join(folder, 'lock', 'queue.lock'), sleep=sleeps.append if sleeps is not None else lambda s: None)
    q.remote = remote or os.path.join(folder, 'no-remote.git')
    return q


def lines(n=30, extra=None, at=None):
    """x.py with n numbered lines; `extra` lines inserted after line `at`."""
    out = [f'line{i}' for i in range(1, n + 1)]
    if extra:
        out[at:at] = extra
    return '\n'.join(out) + '\n'


class Killed(BaseException):
    """The process dies here (the job timeout, kill -9): no except/finally of the code runs."""


def ok(out=''):
    return argparse.Namespace(returncode=0, stdout=out, stderr='')


def failed(err='HTTP 502'):
    return argparse.Namespace(returncode=1, stdout='', stderr=err)


def listing(a):
    return tuple(a[:2]) == ('api', 'graphql') and a[3].startswith('query=query OpenPRs(')


def open_page(prs, total=None, more=None):
    """The list query's GraphQL connections, from PRs in the shape gh pr view prints."""
    nodes = []
    for p in prs:
        checks = [dict(c, checkSuite={'workflowRun': {'workflow': {'name': c.get('workflowName')}}})
                  for c in p['statusCheckRollup']]
        commit = {'id': 'commit', 'oid': p['headRefOid'], 'statusCheckRollup': {'contexts': page(checks)}}
        nodes.append(dict(p, id='pr', labels=page(p.get('labels', [])), commits={'nodes': [{'commit': commit}]}))
    found = dict(page(nodes, more), totalCount=len(nodes) if total is None else total)
    return ok(json.dumps({'data': {'repository': {'pullRequests': found}}}))


def list_reply(a, prs):
    first = int(next(x[6:] for x in a if x.startswith('first=')))
    start = int(next((x[len('after=p'):] for x in a if x.startswith('after=p')), '0'))
    end = start + first
    return open_page(prs[start:end], len(prs), f'p{end}' if end < len(prs) else None)


class QueueGh:
    """`gh` for one armed PR #7 that is BEHIND main, at head `h1` (real commits of World `w`). update-branch makes the
    PR head `after` (GitHub shows it after `polls` more views). `fail`: kinds whose gh call fails; `kill_at`: the kind
    where the process dies ('poll': the first view after update-branch). `flags`: the answers to review_flags' pages,
    in turn (none left: the read fails); not given: one page, the reviews as gh shows them (unedited, shown) with the
    `inline` review comments (inline_node) under a review of their own. `arm_says`: what GitHub answers to each arm in
    turn, an error text or None (armed); none left: armed. `off_says`: GitHub's answer to turning off an auto-merge that
    is already off, which GitHub does not document: None success (nothing to do), or an error text."""
    def __init__(self, w, h1, after, comments=(), polls=0, fail=(), armed=True, behind=True, kill_at=None, reviews=(),
                 flags=None, inline=(), arm_says=(), off_says=None):
        self.w = w
        self.head, self.after, self.armed, self.behind, self.updated = h1, after, (h1 if armed else None), behind, False
        self.on_pr, self.polls, self.fail, self.kill_at = list(comments), polls, set(fail), kill_at
        self.reviews, self.flags, self.inline = list(reviews), flags if flags is None else list(flags), list(inline)
        self.arm_says, self.off_says = list(arm_says), off_says
        self.calls, self.comments = [], []
        w.set('refs/pull/7/head', h1)

    def view(self):
        if self.updated and self.after:
            if self.polls:
                self.polls -= 1
            else:
                self.head = self.after
        return {'number': 7, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': self.head,
                'autoMergeRequest': {'mergeMethod': 'SQUASH'} if self.armed else None,
                'mergeStateStatus': 'BEHIND' if self.behind and not self.updated else 'BLOCKED', 'title': 't',
                'createdAt': '2026-11-07T00:00:00Z', 'statusCheckRollup': [], 'comments': self.on_pr,
                'reviews': self.reviews, 'commits': self.commits(), 'labels': []}

    def commits(self):   # the PR's commits as GitHub lists them: head's history that main lacks
        out = self.w.git(self.w.remote, 'rev-list', self.head, '^refs/heads/main')
        return [{'oid': sha} for sha in reversed(out.split())]

    @staticmethod
    def kind(a):
        if a[:2] == ('pr', 'merge'):
            return 'disarm' if '--disable-auto' in a else 'arm'
        if listing(a):
            return 'list'
        return {('pr', 'view'): 'view', ('pr', 'comment'): 'comment', ('pr', 'update-branch'): 'update'}.get(
            tuple(a[:2]), ' '.join(a[:2]))

    def __call__(self, *a):
        self.calls.append(a)
        kind = self.kind(a)
        if kind == self.kill_at or (self.kill_at == 'poll' and kind == 'view' and self.updated):
            raise Killed(kind)
        if kind in self.fail:
            return failed('HTTP 502, read at: ' + 'c3' * 20)
        if kind == 'view':
            return ok(json.dumps(self.view()))
        if kind == 'api graphql' and f'query={Q.REVIEW_FLAGS_QUERY}' in a:
            if self.flags is None:
                return flags_page(*self.reviews, inline=self.inline)
            return self.flags.pop(0) if self.flags else failed('no more pages')
        if kind == 'list':
            return open_page([self.view()])
        if kind == 'disarm':
            if self.armed is None and self.off_says:
                return failed(self.off_says)
            self.armed = None
        elif kind == 'update':
            self.updated = True
            if self.after:
                self.w.set('refs/pull/7/head', self.after)
        elif kind == 'arm':
            says = self.arm_says.pop(0) if self.arm_says else None
            if says:
                return failed(says)
            self.armed = a[a.index('--match-head-commit') + 1]
        elif kind == 'comment':
            self.comments.append(a[a.index('--body') + 1])
        return ok()

    def order(self):   # what the queue did, without its reads (the view, and the reviews' flags and inline comments)
        return [k for k in map(self.kind, self.calls) if k not in ('view', 'api graphql')]

    def reads(self):   # how often the reviews' flags and inline comments were read
        return sum(self.kind(a) == 'api graphql' for a in self.calls)


def note(body, when, login='owner', association='OWNER', edited=False):
    """A comment as gh shows it: by default the owner's, never edited."""
    return {'body': body, 'createdAt': when, 'author': {'login': login}, 'authorAssociation': association,
            'includesCreatedEdit': edited}


def lens_at(name, sha, when='2026-11-07T10:00:00Z'):
    return note(f'{LENS}: {name} · reviewer: x · read at: {sha}\nfindings: none', when)


def gh_review(body, when, n=1, login='owner', association='OWNER'):
    """A review as gh pr view prints it: includesCreatedEdit false whether or not it was edited (gh never fetches
    it for reviews), no isMinimized, no url."""
    return {'id': f'PRR_{n}', 'body': body, 'submittedAt': when, 'author': {'login': login},
            'authorAssociation': association, 'includesCreatedEdit': False, 'state': 'COMMENTED'}


def inline_node(body, when='2026-11-07T10:00:00Z', login='owner', association='OWNER', edited=False, hidden=False,
                typename='User', state='SUBMITTED', n=1):
    """An inline review comment (on a line of the diff) as REVIEW_FLAGS_QUERY's answer gives it."""
    return {'state': state, 'body': body, 'createdAt': '2026-11-01T00:00:00Z', 'publishedAt': when,
            'includesCreatedEdit': edited, 'isMinimized': hidden, 'url': f'https://x/pull/7#discussion_r{n}',
            'authorAssociation': association, 'author': {'__typename': typename, 'login': login}}


# GraphQL's PageInfo.endCursor is a nullable String: GitHub can say hasNextPage true and give no cursor. `more=NO_CURSOR`
# fakes that page (more=None is the last page).
NO_CURSOR = object()


def page_info(more):
    return {'hasNextPage': more is not None, 'endCursor': None if more is NO_CURSOR else more}


def page(nodes=(), more=None):
    """One page of a GraphQL connection; more: the endCursor of a next page (NO_CURSOR: there is one, no cursor)."""
    return {'pageInfo': page_info(more), 'nodes': list(nodes)}


def flags_page(*reviews, edited=False, hidden=False, more=None, typename='User', inline=(), inline_more=None):
    """One page of REVIEW_FLAGS_QUERY's answer; more: the endCursor of a next page. `inline`: inline review comments
    (inline_node), under a review of their own that gh pr view does not list (PRR_inline; inline_more: the endCursor
    of that review's next page of them)."""
    nodes = [{'id': r['id'], 'includesCreatedEdit': edited, 'isMinimized': hidden, 'url': f'https://x/{r["id"]}',
              'author': {'__typename': typename, 'login': 'owner'}, 'comments': page()} for r in reviews]
    if inline or inline_more:
        nodes.append({'id': 'PRR_inline', 'includesCreatedEdit': False, 'isMinimized': False, 'url': 'https://x/PRR_inline',
                      'author': {'__typename': 'User', 'login': 'owner'}, 'comments': page(inline, inline_more)})
    return ok(json.dumps({'data': {'repository': {'pullRequest': {'reviews': page(nodes, more)}}}}))


def more_comments_page(nodes=(), more=None):
    """One page of MORE_COMMENTS_QUERY's answer: a review's next 100 inline comments."""
    return ok(json.dumps({'data': {'node': {'comments': page(nodes, more)}}}))


def override(sha, when):   # an override comment as the project's ready command posts it
    return dict(note(f'tool ready --head {sha}: arming auto-merge for this head although these lenses did not read it: '
                     f'x. Why:\n\n> read it myself', when), authorAssociation='OWNER', includesCreatedEdit=False)


def run_quiet(fn, *a):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = fn(*a)
    return code, out.getvalue()


class Base(unittest.TestCase):
    """main M0 -> M1 (adds lines at the top of x.py: other line numbers for the PR's change); the PR's change C on M0;
    up = what update-branch makes of C (merge of M1); resolved: a merge of M1 whose resolution changed the PR's
    lines."""
    def setUp(self):
        w = self.w = World()
        self.addCleanup(w.close)
        self.sleeps = []
        self.q = make_queue(w.dir, sleeps=self.sleeps, remote=w.remote)
        self.m0 = w.commit({'x.py': lines()})
        self.m1 = w.commit({'x.py': lines(extra=['main 1', 'main 2'], at=0)}, [self.m0])
        w.set('refs/heads/main', self.m1)
        self.c = w.commit({'x.py': lines(extra=['new'], at=20)}, [self.m0])
        self.up = w.merge(self.c, self.m1)
        self.resolved = w.commit({'x.py': lines(extra=['main 1', 'main 2'], at=0).replace('line21', 'new, resolved\nline21')},
                                 [self.c, self.m1])

    def fake(self, after='up', **kw):
        return QueueGh(self.w, kw.pop('h1', self.c), getattr(self, after) if after else None, **kw)

    def update(self, fake, dry=False, q=None):
        q = q or self.q
        q.gh = q.gh_write = fake
        return run_quiet(q.update, 7, dry)

    def plan_exists(self):
        return os.path.exists(self.q.state)


class Update(Base):
    def assertOff(self, f, code, said):
        self.assertIsNone(f.armed, 'auto-merge must stay OFF')
        self.assertNotIn('arm', f.order())
        self.assertEqual(len(f.comments), 1, f.comments)
        self.assertEqual(code, 0)
        self.assertNotRegex(f.comments[0], r'(?i)read at\s*:', 'a queue comment must never count as a lens read')
        self.assertIn(said, f.comments[0])
        self.assertIn('`tool ready 7`', f.comments[0])
        post = note(f.comments[0], 't')   # an author whose lens comments count: a look-alike would block (NO_HEADER)
        self.assertIsNone(REVIEW.lens_problem(post))
        self.assertEqual(REVIEW.reviewed_head({'comments': [post], 'reviews': []}), (False, None, 'no lens comments'))

    def test_same_change_rearms_at_the_new_head_only(self):   # main moved the PR's lines: still the same change
        f = self.fake(polls=2)   # GitHub shows the new head a few polls later
        code, out = self.update(f)
        self.assertEqual(code, 0, out)
        self.assertEqual(f.order(), ['disarm', 'update', 'arm'])
        self.assertEqual(f.armed, self.up)
        arm = next(a for a in f.calls if QueueGh.kind(a) == 'arm')
        self.assertEqual(arm[arm.index('--match-head-commit') + 1], self.up)
        self.assertEqual(self.sleeps, [CFG.poll_seconds] * 2)
        self.assertEqual(f.comments, [])
        self.assertFalse(self.plan_exists())

    def test_disarm_comes_before_the_update(self):
        f = self.fake()
        self.update(f)
        self.assertLess(f.order().index('disarm'), f.order().index('update'))

    def test_a_failed_disarm_means_no_update(self):   # stopped there: the PR is as before (armed, behind); rerun retries
        f = self.fake(fail=('disarm',))
        code, out = self.update(f)
        self.assertEqual(code, 1)
        self.assertEqual(f.order(), ['disarm'])
        self.assertEqual((f.armed, f.updated, f.comments), (self.c, False, []))
        self.assertFalse(self.plan_exists(), 'still armed: nothing to finish')

    def test_a_disarm_that_reports_an_error_is_never_turned_back_on(self):   # issue #518
        # gh's error says neither whether GitHub applied it nor whether a person turned it off first (after the
        # queue's view): OFF either way, and a person's switch is not the queue's to undo. Said on the PR, no plan.
        f = self.fake()

        def gh(*a):
            r = f(*a)
            return failed('HTTP 502') if QueueGh.kind(a) == 'disarm' else r
        code, out = self.update(gh)
        self.assertEqual((code, f.armed, f.updated, f.order()), (0, None, False, ['disarm', 'comment']), out)
        self.assertIn('a person', f.comments[0])
        self.assertIn('`tool ready 7`', f.comments[0])
        self.assertNotRegex(f.comments[0], r'(?i)read at\s*:')
        self.assertFalse(self.plan_exists(), 'said on the PR: nothing left to finish')
        code, out = self.update(gh)   # runs again: no longer armed, so left alone and not told twice
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), out)

    def test_a_disarm_error_gh_cannot_read_back_is_never_turned_back_on(self):   # issue #518
        f = self.fake()

        def gh(*a):
            r = f(*a)
            if QueueGh.kind(a) == 'disarm':
                f.fail.add('view')
                return failed('HTTP 502')
            return r
        code, out = self.update(gh)
        self.assertEqual((code, f.armed, f.updated, f.comments), (Q.SILENT, None, False, []), out)
        self.assertTrue(self.plan_exists(), 'maybe OFF and nothing says so yet: the next run finishes it')
        f.fail.discard('view')
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.order()[-1]), (0, None, 'comment'), out)
        self.assertIn('a person', f.comments[0])
        self.assertFalse(self.plan_exists())

    def test_a_run_stopped_at_its_disarm_never_turns_it_back_on(self):   # issue #518: GitHub applied it, then a kill
        f = self.fake()

        def gh(*a):
            r = f(*a)
            if QueueGh.kind(a) == 'disarm':
                raise Killed('after the disarm')
            return r
        with self.assertRaises(Killed):
            self.update(gh)
        self.assertTrue(self.plan_exists())
        code, out = run_quiet(self.q.recover)   # who turned it off is unknown: said, not re-armed
        self.assertEqual((code, f.armed, f.updated, len(f.comments)), (0, None, False, 1), out)
        self.assertIn('a person', f.comments[0])
        self.assertFalse(self.plan_exists())

    def test_a_person_who_re_arms_after_the_disarm_is_left_alone(self):   # issue #518
        # not updated; the plan (the queue's own disarm) stays, and the next run decides from what GitHub shows then
        for change in ('armed', 'closed'):
            with self.subTest(change):
                f = self.fake()

                def gh(*a):
                    r = f(*a)
                    if QueueGh.kind(a) == 'disarm':   # a person, right after the queue turned it off
                        if change == 'armed':
                            f.armed = f.head
                        else:
                            f.view = lambda v=f.view: dict(v(), state='CLOSED')
                    return r
                code, out = self.update(gh)
                self.assertEqual((code, f.order(), f.updated, f.comments), (Q.SILENT, ['disarm'], False, []), out)
                with open(self.q.state) as st:
                    self.assertNotIn('unsure', json.load(st), 'the disarm answered OK: the queue\'s own')
                code, out = run_quiet(self.q.recover)   # the next run: armed or closed, nothing to do
                self.assertEqual((code, f.order(), f.comments), (0, ['disarm'], []), out)
                self.assertEqual(f.armed, self.c if change == 'armed' else None)
                self.assertFalse(self.plan_exists())

    def test_a_disarm_github_shows_late_is_finished_by_the_next_run(self):   # review of #523
        # the read before update-branch still shows it armed (GitHub late), so it is not updated; it is OFF, and the
        # plan that stays makes the next run re-arm it: never OFF and silent
        f = self.fake()
        late = {'views': 0}

        def gh(*a):
            r = f(*a)
            if QueueGh.kind(a) == 'disarm':
                late['views'] = 1
            elif QueueGh.kind(a) == 'view' and late['views']:
                late['views'] -= 1
                return ok(json.dumps(dict(json.loads(r.stdout), autoMergeRequest={'mergeMethod': 'SQUASH'})))
            return r
        code, out = self.update(gh)
        self.assertEqual((code, f.order(), f.armed, f.updated, f.comments), (Q.SILENT, ['disarm'], None, False, []),
                         out)
        self.assertTrue(self.plan_exists(), 'OFF and nothing says so: the next run finishes it')
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments), (0, self.c, []), out)
        self.assertFalse(self.plan_exists())

    def test_a_person_who_turns_it_off_before_the_queue_is_left_alone(self):   # review of #523
        # after the queue's first read, while it fetches: the read right before the disarm sees it, so the queue never
        # turns it off, whatever GitHub would answer for turning off an auto-merge that is already off
        for off_says in (None, 'GraphQL: auto-merge is not enabled'):
            with self.subTest(off_says=off_says):
                f = self.fake(off_says=off_says)

                def gh(*a):
                    if QueueGh.kind(a) == 'api graphql':   # the reviews' flags: read right after the first view
                        f.armed = None   # a person
                    return f(*a)
                code, out = self.update(gh)
                self.assertEqual((code, f.order(), f.armed, f.updated, f.comments), (0, [], None, False, []), out)
                self.assertFalse(self.plan_exists())
                code, out = self.update(gh)   # runs again: not armed, left alone
                self.assertEqual((code, f.order(), f.armed), (0, [], None), out)

    def test_a_person_who_turns_it_off_at_the_disarm(self):   # review of #523: after the read right before it
        # GitHub answers an error: the queue cannot tell whose it was, leaves it OFF and says so
        f = self.fake(off_says='GraphQL: auto-merge is not enabled')

        def gh(*a):
            if QueueGh.kind(a) == 'disarm':
                f.armed = None   # a person, a moment before the queue's call
            return f(*a)
        code, out = self.update(gh)
        self.assertEqual((code, f.order(), f.armed, f.updated), (0, ['disarm', 'comment'], None, False), out)
        self.assertIn('a person', f.comments[0])
        self.assertFalse(self.plan_exists())
        # GitHub answers success (not documented either way): no read can tell that from the queue's own disarm, so
        # it is updated and re-armed. The README's stated limit ("no compare-and-set for auto-merge"), pinned here
        f = self.fake(off_says=None)
        code, out = self.update(gh)
        self.assertEqual((code, f.order(), f.armed), (0, ['disarm', 'update', 'arm'], self.up), out)

    def test_a_pr_gh_cannot_show_right_before_the_disarm_is_not_touched(self):   # the read right before the disarm
        f = self.fake()
        views = {'n': 0}

        def gh(*a):
            if QueueGh.kind(a) == 'view':
                views['n'] += 1
                if views['n'] == 2:
                    return failed('HTTP 502')
            return f(*a)
        code, out = self.update(gh)
        self.assertEqual((code, f.order(), f.armed, f.comments), (1, [], self.c, []), out)
        self.assertFalse(self.plan_exists(), 'nothing changed: nothing to finish')

    def test_a_pr_gh_cannot_show_before_the_update_is_not_updated(self):   # the re-read before update-branch failed
        f = self.fake()

        def gh(*a):
            r = f(*a)
            if QueueGh.kind(a) == 'disarm':
                f.fail.add('view')
            return r
        code, out = self.update(gh)
        self.assertEqual((code, f.order(), f.updated, f.comments), (Q.SILENT, ['disarm'], False, []), out)
        self.assertTrue(self.plan_exists())
        f.fail.discard('view')   # the next run: the queue's own disarm, so the read change is armed again
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments), (0, self.c, []), out)

    def test_a_conflict_resolution_stays_off_and_comments(self):
        f = self.fake('resolved')
        code, out = self.update(f)
        self.assertOff(f, code, 'is not exactly the change read')
        self.assertIn('conflict resolution', f.comments[0])

    def test_no_new_head_in_time_keeps_the_plan_for_the_next_run(self):   # GitHub may show the update late
        f = self.fake(after=None)
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (Q.SILENT, None, []), out)
        self.assertEqual(sum(self.sleeps), CFG.wait_seconds)
        self.assertTrue(self.plan_exists(), 'the next run finishes it from STATE')
        f.head = self.up   # GitHub shows the update now
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)

    def test_a_new_head_with_other_content_stays_off(self):   # a force-push meanwhile, not a merge of main
        self.other = self.w.commit({'x.py': lines(extra=['other'], at=20)}, [self.m1])
        f = self.fake('other')
        self.assertOff(f, self.update(f)[0], 'is not exactly the change read')

    def test_a_merge_of_a_commit_that_is_not_on_main_stays_off(self):   # its content was never on main, nor read
        side = self.w.commit({'x.py': lines(extra=['main 1', 'main 2'], at=0), 'evil.sh': 'rm -rf /\n'}, [self.m1])
        self.side = self.w.merge(self.c, side)
        f = self.fake('side')
        self.assertOff(f, self.update(f)[0], 'is not exactly the change read')

    def test_a_fetch_error_changes_nothing(self):   # nothing is known yet, the next run tries again
        self.q.remote = os.path.join(self.w.dir, 'no-such-repo.git')   # never fetched: the cache does not exist yet
        f = self.fake()
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments, f.order()), (1, self.c, [], []), out)
        self.assertFalse(self.plan_exists())

    def test_a_read_commit_that_github_does_not_have_stays_off_and_is_not_updated(self):
        f = self.fake(comments=[lens_at('correctness', 'de' * 20, 't')])
        code, out = self.update(f)
        self.assertOff(f, code, 'GitHub does not have the commit read @')
        self.assertIn('`tool push`', f.comments[0])
        self.assertNotIn('update', f.order())

    def test_a_network_error_on_the_fetch_by_sha_is_no_gone_commit(self):   # None (nothing known), not False
        real = self.q.git

        def git(*a, **kw):
            if 'fetch' in a and not any(x.startswith('+refs/') for x in a):   # after NO_DETACH's -c flags
                return argparse.Namespace(returncode=128, stdout='', stderr='fatal: unable to access: timed out')
            return real(*a, **kw)
        self.w.set('refs/pull/7/head', self.c)
        self.q.git = git
        self.assertIsNone(run_quiet(self.q.fetch, 'main', 7, self.c, 'de' * 20)[0])
        self.q.git = real   # the real "not our ref" of a missing commit: False
        self.assertIs(run_quiet(self.q.fetch, 'main', 7, 'de' * 20)[0], False)

    def test_a_headerless_lens_comment_says_how_to_repost(self):
        fence = '`' * 3
        f = self.fake(comments=[note(f'{fence}\n{LENS}: correctness · reviewer: x · read at: {self.c[:7]}\n{fence}', 't')])
        code, out = self.update(f)
        self.assertOff(f, code, 'unclear')
        self.assertIn('Posting it again that way does not clear the old one', f.comments[0])
        self.assertIn('delete that comment (hiding it is not enough)', f.comments[0])
        self.assertIn('edit it to start with `not a lens` and a colon', f.comments[0])
        self.assertIn('docs/review.md', f.comments[0])
        self.assertIn('`tool ready --head <sha>: <why>`', f.comments[0])

    def test_a_headerless_lens_comment_re_posted_right_still_blocks(self):   # what the advice says, kept true
        fence = '`' * 3
        bad = note(f'{fence}\n{LENS}: correctness · reviewer: x · read at: {self.c[:7]}\n{fence}', 't1')
        f = self.fake(comments=[bad, lens_at('correctness', self.c, 't2')])
        self.assertOff(f, self.update(f)[0], 'unclear')

    def test_failed_update_or_arm_stays_off(self):
        f = self.fake(fail=('update',))
        self.assertOff(f, self.update(f)[0], 'update-branch failed')
        f = self.fake(fail=('arm',))
        self.update(f)
        self.assertIsNone(f.armed)
        self.assertIn('back on', f.comments[0])
        self.assertNotRegex(f.comments[0], r'(?i)read at\s*:', 'the quoted gh error had one')

    def test_a_multi_line_gh_error_is_quoted_on_one_line(self):   # no `covered:`/`checks:` line or lens heading
        f = self.fake()
        self.q.gh = self.q.gh_write = f
        self.assertEqual(run_quiet(self.q.leave_off, 7, 'gh failed\ncovered: x\nchecks: y\n# security lens')[0], 0)
        why, needs = f.comments[0].split('\n')
        self.assertTrue(why.startswith('pr_queue turned auto-merge OFF: gh failed covered'), why)
        self.assertIn('checks', why)
        self.assertTrue(needs.startswith('Needs a lens read'), needs)

    def test_a_held_reason_is_posted_readable(self):   # issue #865 round 2: it read "first line is lens-  · reviewer:"
        f = self.fake()
        self.q.gh = self.q.gh_write = f
        r = lens.Review((), 'tool ready --head', 'OWNER', ('OWNER',))
        held = r.lens_problem({'body': '## Lens code, round 2\nblocker: a re-run loses data', 'author': {'login': 'x'}})
        self.assertIn(lens.REPOST, held)
        self.assertEqual(run_quiet(self.q.leave_off, 7, f'{lens.NO_HEADER} (url, {held})')[0], 0)
        why = f.comments[0].split('\n')[0]
        self.assertIn(lens.REPOST_PLAIN, why)
        self.assertIn(lens.HELD_WAY_OUT.replace('`', ''), why)
        self.assertNotIn('lens-  ·', why)
        self.assertIsNone(r.looks_problem({'body': f.comments[0]}), 'the queue comment never looks like a report')

    def test_a_failed_comment_keeps_the_state(self):   # still OFF and silent: the run fails, the next run says it
        f = self.fake('resolved', fail=('comment',))
        self.assertEqual(self.update(f)[0], Q.SILENT)
        self.assertIsNone(f.armed)
        with open(self.q.state) as s:
            self.assertEqual({k: v for k, v in json.load(s).items() if k in ('repo', 'pr')}, {'repo': REPO, 'pr': 7})

    def test_a_pr_gh_cannot_show_is_left_as_it_was(self):   # the port says why (the source said "changed meanwhile")
        f = self.fake(fail=('view',))
        code, out = self.update(f)
        self.assertEqual((code, f.order(), f.armed), (1, [], self.c))
        self.assertIn('gh cannot show it now', out)
        self.assertNotIn('changed meanwhile', out)

    def test_rerun_after_any_stop_touches_nothing(self):
        # stopped after the disarm (before or after update-branch): no longer armed, so left alone
        for f in (self.fake(armed=False), self.fake(armed=False, behind=False)):
            code, out = self.update(f)
            self.assertEqual((code, f.order(), f.armed), (0, [], None))
        # stopped after the re-arm, or a second run right after a finished one: up to date, armed at up, left alone
        f = self.fake()
        self.update(f)
        f.calls.clear()
        code, out = self.update(f)
        self.assertEqual((code, f.order(), f.armed), (0, [], self.up))

    def test_dry_run_changes_nothing(self):
        f = self.fake()
        code, out = self.update(f, dry=True)
        self.assertEqual((code, f.order(), f.armed), (0, [], self.c))
        self.assertFalse(os.path.exists(self.q.cache), 'no fetch, so no git cache made')
        self.assertIn('would fetch', out)

    def test_dry_run_leaves_an_existing_cache_as_it_was(self):   # a real run may use it at the same time
        self.w.set('refs/pull/7/head', self.c)
        self.assertTrue(run_quiet(self.q.fetch, 'main', 7, self.c)[0])
        cache = self.q.cache
        snap = lambda: sorted((os.path.relpath(os.path.join(d, x), cache), os.path.getmtime(os.path.join(d, x)))
                              for d, _, files in os.walk(cache) for x in files)
        before = snap()
        self.w.set('refs/heads/main', self.up)   # GitHub moved on: a fetch would write new objects and refs
        self.update(self.fake(), dry=True)
        self.assertEqual(snap(), before)

    def test_the_read_head_itself_is_the_same_change(self):   # recover: the run died before update-branch
        self.assertTrue(self.q.same_change('main', 7, self.c, self.c))
        self.assertFalse(self.q.same_change('main', 7, self.c, self.c[:7]), 'only full shas')


class ReviewFlags(Base):   # issue #56: gh pr view prints includesCreatedEdit false for every review
    def lens_review(self, sha, n=1):
        return gh_review(f'{LENS}: correctness · reviewer: x · read at: {sha}\nfindings: none', '2026-11-07T10:00:00Z',
                         n)

    def test_a_review_read_unedited_by_the_flags_query_rearms(self):
        r = self.lens_review(self.c)
        f = self.fake(reviews=[r], flags=[flags_page(r)])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        query = [a for a in f.calls if QueueGh.kind(a) == 'api graphql']
        self.assertEqual(len(query), 1)
        self.assertIn('number=7', query[0])
        self.assertLess(f.calls.index(next(a for a in f.calls if QueueGh.kind(a) == 'view')), f.calls.index(query[0]),
                        'the flags are read after the view')

    def test_an_edited_review_is_not_trusted_although_gh_says_unedited(self):
        r = self.lens_review(self.c)
        f = self.fake(reviews=[r], flags=[flags_page(r, edited=True)])
        code, out = self.update(f)
        self.assertIsNone(f.armed, out)
        self.assertNotIn('arm', f.order())
        self.assertIn(lens.EDITED.split(':')[0], ' '.join(f.comments))

    def test_a_failed_flags_read_changes_nothing(self):   # unknown: never decide; the next run tries again
        r = self.lens_review(self.c)
        for answer in (failed('HTTP 502'), ok('not json'), ok('{"data": {"repository": {"pullRequest": null}}}'),
                       ok(json.dumps({'errors': [{'message': 'x'}], 'data': {'repository': {'pullRequest': {
                           'reviews': {'pageInfo': {'hasNextPage': False}, 'nodes': []}}}}}))):
            with self.subTest(answer=answer):
                f = self.fake(reviews=[r], flags=[answer])
                code, out = self.update(f)
                self.assertEqual((code, f.order(), f.reads(), f.armed, f.comments), (1, [], 1, self.c, []), out)
                self.assertIn('nothing changed', out)
                self.assertFalse(self.plan_exists())

    def test_a_pr_gh_lists_no_review_for_is_read_all_the_same(self):   # an inline comment shows only in that read
        f = self.fake(comments=[lens_at('correctness', self.c)])
        self.assertEqual(self.update(f)[0], 0)
        self.assertEqual((f.reads(), f.armed), (1, self.up))

    def test_a_stopped_run_rereads_the_flags_before_it_rearms(self):   # STATE from a run killed after the disarm
        r = self.lens_review(self.c)
        f = self.fake(reviews=[r], flags=[flags_page(r)], kill_at='update')
        with self.assertRaises(Killed):
            self.update(f)
        self.assertTrue(self.plan_exists())
        f.kill_at, f.flags = None, [failed('HTTP 502')]   # the next run cannot read the flags: nothing is decided
        code, out = run_quiet(self.q.recover)
        self.assertIsNone(f.armed, out)
        self.assertNotIn('arm', f.order())
        f.flags = [flags_page(r)]
        f.comments.clear()
        code, out = run_quiet(self.q.recover)
        self.assertEqual(f.armed, self.c, out)


class ReviewFlagsQuery(unittest.TestCase):
    """review_flags alone: every page, by PR, and any doubt is a failure."""
    def read(self, *answers):
        calls, answers = [], list(answers)

        def gh(*a):
            calls.append(a)
            return answers.pop(0) if answers else failed('no more pages')
        flags, self.inline, why = Q.review_flags(gh, REPO, 7)
        self.assertEqual(flags is None, self.inline is None, 'flags and inline comments are read together or not at all')
        return (flags, why), calls

    def test_more_than_100_reviews_are_read_page_by_page(self):
        reviews = [gh_review('x', 't', n) for n in range(1, 251)]
        (flags, why), calls = self.read(flags_page(*reviews[:100], more='c1'), flags_page(*reviews[100:200], more='c2'),
                                        flags_page(*reviews[200:]))
        self.assertIsNone(why)
        self.assertEqual(set(flags), {r['id'] for r in reviews})
        self.assertEqual([next((x for x in c if x.startswith('after=')), None) for c in calls],
                         [None, 'after=c1', 'after=c2'])
        self.assertTrue(all('owner=owner' in c and 'name=proj' in c and 'number=7' in c for c in calls))

    def test_any_page_that_fails_fails_the_whole_read(self):
        r = gh_review('x', 't')
        for second in (failed('HTTP 502'), ok('{}'), ok('[]'), ok('null')):
            with self.subTest(second=second):
                (flags, why), _ = self.read(flags_page(r, more='c1'), second)
                self.assertIsNone(flags)
                self.assertTrue(why)

    def test_a_next_page_without_a_new_cursor_fails(self):
        r = gh_review('x', 't')
        for cursor in ('', 'c1'):   # GitHub repeats the token: stop at once, not after REVIEW_PAGES calls
            pages = [flags_page(r, more='c1')] + [flags_page(r, more=cursor)] * Q.REVIEW_PAGES
            (flags, why), calls = self.read(*pages)
            self.assertIsNone(flags, cursor)
            self.assertIn('no next page', why)
            self.assertEqual(len(calls), 2, cursor)
        (flags, why), _ = self.read(flags_page(r, more=''))
        self.assertIsNone(flags)

    def test_a_next_page_with_a_null_cursor_fails(self):   # endCursor is nullable: never read as the last page
        r = gh_review('x', 't')
        for pages in ([flags_page(r, more=NO_CURSOR)], [flags_page(r, more='c1'), flags_page(r, more=NO_CURSOR)]):
            (flags, why), calls = self.read(*pages)
            self.assertIsNone(flags, len(pages))
            self.assertIn('no next page', why)
            self.assertEqual(len(calls), len(pages))

    def test_more_pages_than_the_limit_fail(self):
        r = gh_review('x', 't')
        pages = [flags_page(r, more=f'c{i}') for i in range(Q.REVIEW_PAGES + 1)]
        (flags, why), calls = self.read(*pages)
        self.assertIsNone(flags)
        self.assertEqual(len(calls), Q.REVIEW_PAGES)
        self.assertIn('not all read', why)

    def test_a_node_without_both_flags_is_left_out(self):   # lens.Review then counts it as read nothing
        good, bad = gh_review('x', 't', 1), gh_review('x', 't', 2)
        page = json.loads(flags_page(good, bad).stdout)
        page['data']['repository']['pullRequest']['reviews']['nodes'][1].pop('includesCreatedEdit')
        (flags, why), _ = self.read(ok(json.dumps(page)))
        self.assertEqual((set(flags), why), ({'PRR_1'}, None))


class Main(Base):
    def main(self, fake, dry=False, q=None):
        q = q or self.q
        q.gh = q.gh_write = fake
        return run_quiet(q.main, dry)

    @staticmethod
    def listed(n=7, state='BEHIND', armed=True, rollup=()):
        return {'number': n, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'mergeMethod': 'SQUASH'} if armed else None,
                'mergeStateStatus': state, 'createdAt': f'2026-11-07T00:00:0{n % 10}Z', 'statusCheckRollup': list(rollup),
                'headRefOid': 'ab' * 20, 'baseRefName': 'main'}

    @staticmethod
    def listing(fake, prs):
        def gh(*a):
            if listing(a):
                fake.calls.append(a)
                return list_reply(a, prs)
            return fake(*a)
        return gh

    def test_the_oldest_behind_pr_goes_through_update(self):
        f = self.fake()
        code, out = self.main(self.listing(f, [self.listed()]))
        self.assertEqual((code, f.armed), (0, self.up), out)

    def test_a_rerun_after_a_left_off_pr_moves_on(self):   # the disarmed PR is skipped, it does not stall the queue
        code, out = self.main(self.listing(self.fake(), [self.listed(3, armed=False), self.listed(4, 'CLEAN')]))
        self.assertIn('#4 is up to date', out)

    def test_an_empty_queue_does_nothing(self):
        f = self.fake()
        code, out = self.main(self.listing(f, []))
        self.assertEqual((code, f.order(), f.armed), (0, ['list'], self.c), out)
        self.assertIn('queue empty', out)
        code, out = self.main(self.listing(f, [self.listed(3, armed=False), dict(self.listed(4), isDraft=True)]))
        self.assertEqual(code, 0)
        self.assertIn('queue empty', out, 'no armed, ready PR: nothing to do')

    def test_a_failed_or_odd_listing_fails_the_run(self):
        for r in (failed('HTTP 502'), ok('{"not": "a list"}'), ok('not json')):
            with self.subTest(r=r):
                code, out = self.main(lambda *a: r)
                self.assertEqual(code, 1, out)
                self.assertIn('::error::pr-queue: incomplete open PR list', out)

    def test_oldest_green_pr_on_the_last_page_moves_first(self):
        self.q.cfg = config.parse(json.dumps({**CFG_RAW, 'list_limit': 50}))
        f = self.fake()
        prs = [dict(self.listed(n), createdAt='2026-11-08T00:00:00Z') for n in range(107, 7, -1)]
        prs.append(self.listed(7, rollup=StuckUpToDate.checks()))
        code, out = self.main(self.listing(f, prs))
        self.assertEqual((code, f.armed), (0, self.up), out)
        calls = [a for a in f.calls if listing(a)]
        self.assertEqual([x for a in calls for x in a if x.startswith('after=')], ['after=p50', 'after=p100'])
        self.assertTrue(all('first=50' in a for a in calls))

    def test_incomplete_listing_still_acts_once_and_fails_without_pruning(self):
        first = open_page([self.listed()], 2, 'next')
        for last in (failed(), ok('not json'), open_page([], 2), open_page([self.listed()], 2),
                     open_page([self.listed(8, armed=False)], 3), open_page([self.listed(8, armed=False)], 2, NO_CURSOR)):
            with self.subTest(last=last):
                pages = iter([first, last])
                updated = []
                self.q.update = lambda n, dry: updated.append(n) or 0
                self.q.prune_records = self.fail
                code, out = self.main(lambda *a: next(pages))
                self.assertEqual((code, updated), (1, [7]), out)
                self.assertIn('::error::pr-queue: incomplete open PR list', out)

    def test_a_dry_run_takes_no_lock_and_shows_a_stopped_plan(self):   # it reads only: it never holds up a real run
        self.q.write_state({'repo': REPO, 'pr': 5, 'old': self.c, 'base': 'main', 'read': self.c})
        os.makedirs(os.path.dirname(self.q.lock), exist_ok=True)
        with open(self.q.lock, 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)   # a real run is going
            f = self.fake()
            code, out = self.main(self.listing(f, [self.listed()]), dry=True)
        self.assertEqual((code, f.order(), f.armed), (0, ['list'], self.c), out)
        self.assertIn('a real run finishes this first', out)
        self.assertIn('#7: would fetch', out)
        self.assertTrue(self.plan_exists(), 'the plan is shown, not finished or removed')
        self.assertFalse(os.path.exists(self.q.cache))

    def test_a_merge_state_the_queue_does_not_handle_is_said(self):   # skipped, never silently (DIRTY: Conflict)
        f = self.fake()
        code, out = self.main(self.listing(f, [self.listed(3, 'DRAFT')]))
        self.assertEqual((code, f.order(), f.armed), (0, ['list'], self.c), out)
        self.assertIn('skip #3: merge state DRAFT', out)

    def test_a_held_lock_runs_nothing(self):   # two runs at once (a push and the timer): the second does nothing
        os.makedirs(os.path.dirname(self.q.lock), exist_ok=True)
        with open(self.q.lock, 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            f = self.fake()
            code, out = self.main(self.listing(f, [self.listed()]))
        self.assertEqual((code, f.calls), (0, []))
        self.assertIn('another pr_queue run', out)


def other_unicode(*unassigned):
    """This Python as if its Unicode were another one, which assigns the code points `unassigned` and the rules'
    Unicode (lens.PY_UNICODE) does not: a lens comment holding one of them is refused (lens.UnicodeDrift)."""
    table = ([], [])
    for a, b in zip(*lens.py_assigned()):
        for cp in sorted(c for c in unassigned if a <= c <= b):
            if a < cp:
                table[0].append(a), table[1].append(cp - 1)
            a = cp + 1
        if a <= b:
            table[0].append(a), table[1].append(b)
    return unittest.mock.patch.multiple(lens, UNIDATA='99.0.0', _ASSIGNED=table)


class ReviewOnAnotherUnicode(Base):
    """Issue #1005 fix round: on a runner whose Python has another Unicode, a lens comment the rules would read
    otherwise is refused (lens.UnicodeDrift). The queue never dies on it: it says so on that PR, once, and goes on."""
    DRIFT = 'l\u0435ns: correctness \u00b7 reviewer: x \u00b7 read at: ' + 'c3' * 20 + '\nmajor: x'

    def comments(self):
        return [lens_at('correctness', self.c), note(self.DRIFT, '2026-11-07T11:00:00Z')]

    def run_main(self, gh):
        self.q.gh = self.q.gh_write = gh
        with other_unicode(0x435):
            return run_quiet(self.q.main)

    def assertTold(self, comment, *said):
        for s in said:
            self.assertIn(s, comment)
        self.assertNotRegex(comment, r'(?i)read at\s*:', 'a queue comment must never count as a lens read')
        self.assertIsNone(REVIEW.lens_problem(note(comment, 't')))

    def test_an_armed_pr_is_told_once_and_passed_over_and_the_queue_goes_on(self):
        f = self.fake(comments=self.comments())
        listed = [dict(Main.listed(), headRefOid=self.c), Main.listed(8, 'CLEAN')]
        code, out = self.run_main(Main.listing(f, listed))
        self.assertEqual((code, f.order()[:2], f.armed, f.updated), (0, ['list', 'comment'], self.c, False), out)
        self.assertFalse({'disarm', 'update', 'arm'} & set(f.order()), 'PR 7 stays armed as it was')
        self.assertIn('skip #7: its review cannot be read on this runner', out)
        self.assertIn('U+0435', out)
        self.assertIn('#8 is up to date', out, 'the queue went on to the next PR')
        self.assertEqual(len(f.comments), 1, f.comments)
        self.assertTold(f.comments[0], f'pr_queue: its lens comments cannot be read on this runner on {self.c[:12]},',
                        'U+0435', f'Unicode {lens.PY_UNICODE}')
        self.assertFalse(self.plan_exists(), 'nothing changed: no plan')
        f.on_pr.append(dict(note(f.comments[0], '2026-11-07T12:00:00Z'), viewerDidAuthor=True))
        code, out = self.run_main(Main.listing(f, listed))
        self.assertEqual((code, len(f.comments)), (0, 1), 'told once per head')

    def test_a_dry_run_says_it_and_writes_nothing(self):
        f = self.fake(comments=self.comments())
        self.q.gh = self.q.gh_write = Main.listing(f, [dict(Main.listed(), headRefOid=self.c)])
        with other_unicode(0x435):
            code, out = run_quiet(self.q.main, True)
        self.assertEqual((code, f.order(), f.comments), (0, ['list'], []), out)
        self.assertIn('skip #7: its review cannot be read on this runner', out)

    def test_a_pr_a_stopped_run_left_off_is_left_off_with_one_comment(self):
        f = self.fake(armed=False, comments=self.comments())
        self.q.write_state({'repo': REPO, 'pr': 7, 'old': self.c, 'base': 'main', 'read': self.c})
        code, out = self.run_main(Main.listing(f, []))
        self.assertEqual((code, f.armed), (0, None), out)
        self.assertIn('#7: its review cannot be read on this runner', out)
        self.assertIn('queue empty', out, 'the queue went on')
        self.assertEqual(len(f.comments), 1, f.comments)
        self.assertTold(f.comments[0], 'pr_queue turned auto-merge OFF', 'U+0435', 'was not re-armed')
        self.assertFalse(self.plan_exists(), 'said on the PR: nothing left to finish')

    def test_a_reason_the_queue_cannot_clean_is_left_out_of_its_comment(self):
        f = self.fake()
        self.q.gh = self.q.gh_write = f
        with other_unicode(0x435):
            code, out = run_quiet(self.q.leave_off, 7, 'gh said: \u0435rror', 'Run `tool ready 7`.')
        self.assertEqual((code, len(f.comments)), (0, 1), out)
        self.assertTold(f.comments[0], 'text left out', 'U+0435', '`tool ready 7`')
        self.assertNotIn('\u0435', f.comments[0])


class ReviewedHead(unittest.TestCase):   # which head the queue keeps
    def test_one_sha_for_every_lens(self):
        pr = {'headRefOid': H2, 'commits': [{'oid': H1}, {'oid': H2}],
              'comments': [lens_at('correctness', H1, 't1'), lens_at('data-integrity', H1, 't2')]}
        self.assertEqual(REVIEW.reviewed_head(pr)[:2], (True, H1), 'an earlier commit of the PR')
        for short in (7, 12, 39):   # even of the head itself: a force-push can bring a commit with the same prefix
            pr = {'headRefOid': H1, 'comments': [lens_at('correctness', H1[:short], 't1'), lens_at('di', H1, 't2')]}
            self.assertEqual(REVIEW.reviewed_head(pr)[:2], (True, None), short)

    def test_lenses_that_read_different_heads_give_no_head(self):
        pr = {'headRefOid': H2, 'commits': [{'oid': H1}, {'oid': H2}],
              'comments': [lens_at('correctness', H1, 't1'), lens_at('data-integrity', H2, 't2')]}
        reviewed, sha, why = REVIEW.reviewed_head(pr)
        self.assertEqual((reviewed, sha), (True, None))
        self.assertIn('did not all read one head', why)

    def test_an_override_covers_only_the_lenses_older_than_it(self):
        lenses = [lens_at('correctness', H1, '2026-11-07T10:00:00Z'), lens_at('di', H1, '2026-11-07T10:00:01Z')]
        pr = {'headRefOid': H2, 'commits': [{'oid': H1}, {'oid': H2}], 'comments': lenses + [override(H2, '2026-11-07T11:00:00Z')]}
        self.assertEqual(REVIEW.reviewed_head(pr)[:2], (True, H2))
        pr['comments'].append(lens_at('correctness r2', H2, '2026-11-07T12:00:00Z'))   # a re-check after it
        self.assertEqual(REVIEW.reviewed_head(pr)[:2], (True, H2), 'correctness and the override say H2: one head')
        pr['comments'][-1] = lens_at('correctness r2', H3, '2026-11-07T12:00:00Z')
        self.assertEqual(REVIEW.reviewed_head(pr)[1], None, 'a newer lens read of another head is not covered')

    def test_no_lens_comments_is_not_reviewed(self):
        self.assertEqual(REVIEW.reviewed_head({'comments': [override(H2, 't')]})[:2], (False, None))

    def test_an_override_quoted_or_by_a_bot_does_not_count(self):
        base = [lens_at('correctness', H1, '2026-11-07T10:00:00Z')]
        quoted = note('> ' + override(H2, 'x')['body'], '2026-11-07T11:00:00Z')
        bot = dict(override(H2, '2026-11-07T11:00:00Z'), author={'login': 'review-bot'})
        for extra in (quoted, bot):
            self.assertEqual(REVIEW.reviewed_head({'headRefOid': H1, 'comments': base + [extra]})[1], H1)


class QueueKeepsTheReadChange(Base):
    def test_lenses_on_different_heads_stay_off_and_are_not_updated(self):
        other = self.w.commit({'x.py': lines(extra=['other'], at=20)}, [self.m0])
        f = self.fake(comments=[lens_at('correctness', self.c, 't1'), lens_at('di', other, 't2')])
        code, out = self.update(f)
        self.assertEqual((f.armed, f.updated), (None, False), out)
        self.assertIn('did not all read one head', f.comments[0])
        self.assertNotRegex(f.comments[0], READ_AT)

    def test_the_head_of_an_override_is_re_armed_after_a_clean_update(self):
        f = self.fake(comments=[lens_at('correctness', self.m0, '2026-11-07T10:00:00Z'),
                                override(self.c, '2026-11-07T11:00:00Z')])
        code, out = self.update(f)
        self.assertEqual((code, f.armed), (0, self.up), out)

    def test_a_second_update_keeps_the_change_read_two_merges_ago(self):   # lenses read C; the queue already merged M1
        m2 = self.w.commit({'x.py': lines(extra=['main 1', 'main 2', 'main 3'], at=0)}, [self.m1])
        self.w.set('refs/heads/main', m2)
        self.up2 = self.w.merge(self.up, m2)
        f = self.fake('up2', h1=self.up, comments=[lens_at('correctness', self.c, 't1'), lens_at('di', self.c, 't2')])
        code, out = self.update(f)
        self.assertEqual((code, f.armed), (0, self.up2), out + str(f.comments))

    def test_no_state_is_left_after_a_finished_update(self):
        for f in (self.fake(), self.fake('resolved'), self.fake(fail=('update',))):
            self.update(f)
            self.assertFalse(self.plan_exists())


class Recover(Base):   # a run killed after its disarm
    def recover(self, fake, state, q=None):
        q = q or self.q
        Q.write_text(q.state, state if isinstance(state, str) else json.dumps(state))   # as the queue writes it
        q.gh = q.gh_write = fake
        return run_quiet(q.recover)

    def plan(self, **kw):
        return dict({'repo': REPO, 'pr': 7, 'old': self.c, 'base': 'main', 'read': self.c}, **kw)

    def saved_plan(self):
        with open(self.q.state) as s:
            return json.load(s)

    def test_armed_again_or_closed_needs_nothing(self):
        f = self.fake()   # still armed: the run was killed before its disarm, or someone re-armed it
        code, out = self.recover(f, self.plan())
        self.assertEqual((code, [f.kind(c) for c in f.calls], f.armed), (0, ['view', 'api graphql'], self.c))
        self.assertFalse(self.plan_exists())

    def test_off_at_the_same_change_is_re_armed_for_that_head(self):
        f = self.fake(armed=False)   # killed before update-branch: the head is still the read commit
        code, out = self.recover(f, self.plan())
        self.assertEqual((code, f.armed, f.comments), (0, self.c, []), out)
        f = self.fake(armed=False, h1=self.up)   # killed after update-branch
        code, out = self.recover(f, self.plan())
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)

    def test_a_plan_unsure_who_turned_it_off_is_never_re_armed(self):   # issue #518
        f = self.fake(armed=False, h1=self.up)   # the head holds the change read: still not the queue's to arm
        code, out = self.recover(f, self.plan(unsure=True))
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), out)
        self.assertIn('a person', f.comments[0])
        self.assertFalse(self.plan_exists())
        f = self.fake()   # armed again by then: nothing to say
        code, out = self.recover(f, self.plan(unsure=True))
        self.assertEqual((code, f.armed, f.comments), (0, self.c, []), out)
        self.assertFalse(self.plan_exists())
        f = self.fake(armed=False, fail=('comment',))   # nothing said: the plan stays as it was for the next run
        code, out = self.recover(f, self.plan(unsure=True))
        self.assertEqual((code, f.armed), (Q.SILENT, None), out)
        self.assertEqual(self.saved_plan(), self.plan(unsure=True))

    def test_a_plan_without_repo_from_the_source_queue_is_finished(self):   # the source project's STATE format
        legacy = {k: v for k, v in self.plan().items() if k != 'repo'}
        f = self.fake(armed=False, h1=self.up)
        code, out = self.recover(f, legacy)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertFalse(self.plan_exists())

    def test_a_plan_of_another_repository_is_refused_and_touches_nothing(self):   # two queues share one --state-file
        theirs = self.plan(repo='someone/else')
        f = self.fake(armed=False, h1=self.up)
        code, out = self.recover(f, theirs)
        self.assertEqual((code, f.calls, f.armed), (1, [], None), out)
        self.assertIn('ERROR', out)
        self.assertIn('someone/else', out)
        self.assertEqual(self.saved_plan(), theirs, 'that queue still needs its plan')
        f.calls.clear()
        code, out = Main.main(self, Main.listing(f, [Main.listed()]))
        self.assertEqual((code, f.calls), (1, []), 'the run ends: no PR of this repository either')

    def test_off_at_another_change_or_without_a_plan_says_so(self):
        for h1, plan in ((self.resolved, self.plan()), (self.c, self.plan(read=None)), (self.c, self.plan(read=self.c[:7]))):
            f = self.fake(armed=False, h1=h1)
            code, out = self.recover(f, plan)
            self.assertEqual((f.armed, len(f.comments)), (None, 1), (plan, out))
            self.assertIn('stopped half-way', f.comments[0])
            self.assertFalse(self.plan_exists())

    def test_a_lens_posted_after_the_stop_counts(self):   # recover reads the review again, not the stored read
        c1 = self.w.commit({'x.py': lines(extra=['new 1'], at=20)}, [self.m0])
        c2 = self.w.commit({'x.py': lines(extra=['new 1', 'new 2'], at=20)}, [c1])
        up2 = self.w.merge(c2, self.m1)
        before = [lens_at('correctness', c2, '2026-11-07T10:00:00Z'), lens_at('di', c2, '2026-11-07T10:00:01Z')]
        # the stopped run read c2; since then both lenses re-read and vouch only for the older c1
        after = [lens_at('correctness r2', c1, '2026-11-07T12:00:00Z'), lens_at('di r2', c1, '2026-11-07T12:00:01Z')]
        f = self.fake(armed=False, h1=up2, comments=before + after)
        code, out = self.recover(f, self.plan(old=c2, read=c2))
        self.assertEqual((f.armed, len(f.comments)), (None, 1), out)
        self.assertIn(c1[:12], f.comments[0], 'the read the lenses vouch for now')
        self.assertFalse(self.plan_exists())
        # lenses that now disagree: no head is vouched for, so it stays OFF and says why
        f = self.fake(armed=False, h1=up2, comments=before + after[:1])
        code, out = self.recover(f, self.plan(old=c2, read=c2))
        self.assertEqual((f.armed, len(f.comments)), (None, 1), out)
        self.assertIn('did not all read one head', f.comments[0])
        self.assertNotRegex(f.comments[0], READ_AT)
        # every lens re-read the updated head itself: that head is re-armed
        f = self.fake(armed=False, h1=up2, comments=before + [lens_at('correctness r2', up2, '2026-11-07T12:00:00Z'),
                                                             lens_at('di r2', up2, '2026-11-07T12:00:01Z')])
        code, out = self.recover(f, self.plan(old=c2, read=c2))
        self.assertEqual((f.armed, f.comments), (up2, []), out)

    def test_a_lens_comment_edited_after_the_stop_reads_nothing_until_that_lens_posts_again(self):
        lens_comment = lens_at('correctness', self.c, '2026-11-07T10:00:00Z')
        lens_comment['includesCreatedEdit'] = True   # GitHub says it changed, not what: `read at` may name another head
        f = self.fake(armed=False, h1=self.up, comments=[lens_comment])
        code, out = self.recover(f, self.plan())
        self.assertEqual((f.armed, len(f.comments)), (None, 1), out)
        self.assertIn('edited after posting', f.comments[0])
        self.assertNotRegex(f.comments[0], READ_AT)
        f = self.fake(armed=False, h1=self.up, comments=[lens_comment, lens_at('correctness', self.c, '2026-11-07T11:00Z')])
        code, out = self.recover(f, self.plan())
        self.assertEqual((f.armed, f.comments), (self.up, []), 'a new comment of that lens: ' + out)

    def test_a_gh_error_keeps_the_state_and_says_so_once(self):
        f = self.fake(armed=False, fail=('view',))
        code, out = self.recover(f, self.plan())
        self.assertEqual((code, len(f.comments)), (1, 1))
        self.assertTrue(self.plan_exists())
        code, out = self.recover(f, self.saved_plan())
        self.assertEqual((code, len(f.comments)), (1, 1), 'a second failing run does not comment again')
        self.assertNotRegex(f.comments[0], READ_AT)

    def test_a_fetch_error_that_does_not_heal_says_so_once(self):   # never OFF and silent
        self.q.remote = os.path.join(self.w.dir, 'no-such-repo.git')
        f = self.fake(armed=False, h1=self.up)   # killed after update-branch: the new head must be fetched
        for _ in range(3):
            code, out = self.recover(f, self.saved_plan() if self.plan_exists() else self.plan())
            self.assertEqual((code, f.armed, len(f.comments)), (1, None, 1), out)
        self.assertTrue(self.plan_exists())
        self.assertNotRegex(f.comments[0], READ_AT)

    def test_a_stale_ref_lock_in_the_cache_is_removed(self):   # a git fetch killed half-way
        self.w.set('refs/pull/7/head', self.c)
        self.assertTrue(run_quiet(self.q.fetch, 'main', 7, self.c)[0])
        open(os.path.join(self.q.cache, 'refs', 'queue', 'pr7.lock'), 'w').close()
        self.assertTrue(run_quiet(self.q.fetch, 'main', 7, self.up)[0])

    def stuck_folder(self, path):
        """`path` with a file inside that cannot be deleted (its folder is read-only); made writable again at the end."""
        if os.geteuid() == 0:
            self.skipTest('root deletes a file in a read-only folder: no undeletable file to test with')
        stuck = os.path.join(path, 'stuck')
        os.makedirs(stuck)
        open(os.path.join(stuck, 'f'), 'w').close()
        os.chmod(stuck, 0o555)
        self.addCleanup(lambda: [os.chmod(os.path.join(d, 'stuck'), 0o755) for d in self.leftovers() + [path]
                                 if os.path.isdir(os.path.join(d, 'stuck'))])

    def leftovers(self):
        parent, name = os.path.split(self.q.cache)
        return [os.path.join(parent, f) for f in os.listdir(parent) if f.startswith(name + '.') and '.old-' in f]

    def fetch(self, sha):
        return run_quiet(self.q.fetch, 'main', 7, sha)

    def test_a_broken_cache_with_an_undeletable_file_is_set_aside(self):
        self.w.set('refs/pull/7/head', self.c)
        self.stuck_folder(self.q.cache)   # not a bare git repo
        got, out = self.fetch(self.c)
        self.assertTrue(got, out)
        self.assertIn(': rebuilding it', out)
        self.assertIn('could not delete all of', out, 'the part left behind is said, not silent')
        self.assertEqual(len(self.leftovers()), 1)
        self.assertTrue(self.fetch(self.c)[0], 'the next run uses the new cache')

    def test_a_half_made_cache_with_an_undeletable_file_is_set_aside(self):   # a `git init` killed half-way
        self.w.set('refs/pull/7/head', self.c)
        self.stuck_folder(self.q.cache + '.new')
        got, out = self.fetch(self.c)
        self.assertTrue(got, out)
        self.assertIn('could not delete all of', out)
        self.assertEqual(len(self.leftovers()), 1)

    def test_leftovers_are_removed_by_the_next_rebuild(self):   # a stop between the move and the delete
        os.makedirs(self.q.cache + '.old-1/objects')
        os.makedirs(self.q.cache + '.new.old-2/objects')
        os.makedirs(self.q.cache)   # broken: empty
        self.w.set('refs/pull/7/head', self.c)
        got, out = self.fetch(self.c)
        self.assertEqual((got, self.leftovers()), (True, []), out)

    def test_a_cache_that_cannot_be_moved_aside_is_said_and_nothing_is_known(self):   # fetch None: nothing changes
        if os.geteuid() == 0:
            self.skipTest('root renames in a read-only folder')
        ro = os.path.join(self.w.dir, 'ro')
        self.q.cache = os.path.join(ro, 'cache.git')
        os.makedirs(self.q.cache)
        os.chmod(ro, 0o555)
        self.addCleanup(os.chmod, ro, 0o755)
        got, out = self.fetch(self.c)
        self.assertIsNone(got, out)
        self.assertIn('could not move', out)

    def test_the_plan_is_this_users_alone(self):   # STATE decides what is re-armed
        self.assertEqual(self.update(self.fake(after=None))[0], Q.SILENT)
        self.assertEqual(os.stat(self.q.state).st_mode & 0o777, 0o600)

    def test_a_leftover_temp_file_does_not_give_the_plan_its_mode(self):   # write_text's fchmod
        os.makedirs(os.path.dirname(self.q.state), mode=0o700, exist_ok=True)
        with open(self.q.state + '.tmp', 'w') as f:
            f.write('half a plan')
        os.chmod(self.q.state + '.tmp', 0o666)
        Q.write_text(self.q.state, json.dumps(self.plan()))
        self.assertEqual(os.stat(self.q.state).st_mode & 0o777, 0o600)

    def test_a_link_at_the_temp_file_is_never_written_through(self):   # write_text's O_NOFOLLOW
        os.makedirs(os.path.dirname(self.q.state), mode=0o700, exist_ok=True)
        target = os.path.join(self.w.dir, 'elsewhere')
        with open(target, 'w') as f:
            f.write('keep')
        os.symlink(target, self.q.state + '.tmp')
        with self.assertRaises(OSError):
            Q.write_text(self.q.state, json.dumps(self.plan()))
        with open(target) as f:
            self.assertEqual(f.read(), 'keep')
        self.assertFalse(self.plan_exists())

    def test_a_link_at_the_plan_is_kept_aside_and_not_followed(self):   # recover's O_NOFOLLOW
        target = os.path.join(self.w.dir, 'a-plan-elsewhere')
        Q.write_text(target, json.dumps(self.plan()))   # this user's, 0600: followed, it would be trusted
        os.makedirs(os.path.dirname(self.q.state), mode=0o700, exist_ok=True)
        os.symlink(target, self.q.state)
        f = self.fake(armed=False, h1=self.up)
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.calls, f.armed), (1, [], None), out)
        self.assertIn('ERROR: unreadable', out)
        self.assertTrue(os.path.islink(self.q.state + '.bad'))
        with open(target) as f:
            self.assertEqual(json.load(f), self.plan())

    def test_a_plan_another_user_could_write_is_kept_aside_and_not_followed(self):
        f = self.fake(armed=False, h1=self.up)
        Q.write_text(self.q.state, json.dumps(self.plan()))
        os.chmod(self.q.state, 0o664)   # group-writable: anyone in the group could have written this plan
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.calls, f.armed), (1, [], None), out)
        self.assertIn('ERROR: untrusted', out)
        self.assertTrue(os.path.exists(self.q.state + '.bad'))
        self.assertFalse(self.plan_exists())

    def test_the_base_comes_from_github_not_from_the_plan(self):   # retargeted since the stop, or a wrong plan
        release = self.w.commit({'x.py': lines(extra=['release'], at=25)}, [self.m0])
        self.w.set('refs/heads/release', release)
        f = self.fake(armed=False, h1=self.up)
        view = f.view
        f.view = lambda: dict(view(), baseRefName='release')   # GitHub: the PR now merges into release
        code, out = self.recover(f, self.plan())
        self.assertEqual((f.armed, len(f.comments)), (None, 1), 'proved against main, merging into release: ' + out)
        f = self.fake(armed=False, h1=self.up)
        code, out = self.recover(f, self.plan(base='release'))
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)

    def test_a_failed_comment_keeps_the_state(self):
        f = self.fake(armed=False, h1=self.resolved, fail=('comment',))
        self.assertEqual(self.recover(f, self.plan())[0], Q.SILENT)
        self.assertTrue(self.plan_exists())

    def test_an_unfinished_recover_ends_the_run(self):   # no other PR may overwrite the STATE
        f = self.fake(armed=False, fail=('view',))
        self.q.write_state(self.plan())
        self.q.gh = self.q.gh_write = f
        self.assertEqual(run_quiet(self.q.main)[0], 1)
        self.assertNotIn('list', f.order())
        self.assertTrue(self.plan_exists())

    def test_an_unreadable_state_is_kept_aside_and_never_silent(self):   # which PR it was is lost
        bad = self.q.state + '.bad'
        for junk in ('{', '[]', '{"pr": "7"}', ''):   # '': a file a reboot cut short
            f = self.fake()
            code, out = self.recover(f, junk)
            self.assertEqual((code, f.calls), (1, []), 'this run is red and touches no PR')
            self.assertIn('ERROR: unreadable', out)
            self.assertFalse(self.plan_exists())
            with open(os.path.join(os.path.dirname(bad), self.bad_files()[-1])) as b:   # #934: each one kept
                self.assertEqual(b.read(), junk)
        self.q.gh = self.q.gh_write = self.fake()
        code, out = run_quiet(self.q.recover)
        self.assertEqual(code, 0, 'the next runs go on')
        self.assertIn(f'::warning::pr-queue: {bad} is an unreadable plan', out, 'and say it every run while the file is there')

    # #934: every unreadable plan is kept, each run names them all, and someone is told once per file
    def bad_files(self, q=None):
        folder, name = os.path.split((q or self.q).state)
        return sorted(f for f in os.listdir(folder) if f == name + '.bad' or f.startswith(name + '.bad-'))

    def notify_queue(self):
        """self.q with a notify_command that logs each call (Notify's script)."""
        script, log = os.path.join(self.w.dir, 'notify'), os.path.join(self.w.dir, 'calls.jsonl')
        with open(script, 'w') as f:
            f.write(NOTIFY_SCRIPT.format(python=sys.executable))
        os.chmod(script, 0o755)
        raw = {**CFG_RAW, 'notify_command': [script, log, 'ok']}
        self.q = make_queue(self.w.dir, config.parse(json.dumps(raw)), remote=self.w.remote)

        def calls():
            try:
                with open(log) as f:
                    return [json.loads(x)['argv'] for x in f]
            except FileNotFoundError:
                return []
        return calls

    def test_a_second_unreadable_plan_never_overwrites_the_first(self):   # #934 item 1
        bad = self.q.state + '.bad'
        for junk in ('{', '[]', '{"pr": "7"}'):
            code, out = self.recover(self.fake(), junk)
            self.assertEqual(code, 1, out)
        names = self.bad_files()
        self.assertEqual(len(names), 3, names)
        self.assertEqual(names[0], os.path.basename(bad), 'the first keeps the name older queues and people know')
        self.assertTrue(all(re.fullmatch(r'plan\.json\.bad-[0-9]+', n) for n in names[1:]), names)
        kept = []
        for n in names:
            with open(os.path.join(os.path.dirname(bad), n)) as f:
                kept.append(f.read())
        self.assertEqual(sorted(kept), sorted(['{', '[]', '{"pr": "7"}']), 'each lost plan is still there')
        self.q.gh = self.q.gh_write = self.fake()
        code, out = run_quiet(self.q.recover)   # runs again: each one named, every run
        self.assertEqual(code, 0, out)
        for n in names:
            self.assertIn(f'::warning::pr-queue: {os.path.join(os.path.dirname(bad), n)} is an unreadable plan', out)

    def test_an_old_bad_of_an_older_queue_is_kept_and_named_with_the_new_one(self):   # #934 state: old .bad
        bad = self.q.state + '.bad'
        os.makedirs(os.path.dirname(bad), exist_ok=True)
        with open(bad, 'w') as f:   # an older queue wrote it with os.replace, mode as it was
            f.write('{"pr": ')
        code, out = self.recover(self.fake(), '')
        self.assertEqual(code, 1, out)
        with open(bad) as f:
            self.assertEqual(f.read(), '{"pr": ')
        self.assertEqual(len(self.bad_files()), 2)
        self.assertEqual(out.count('is an unreadable plan of an earlier run'), 2, out)

    def test_a_bad_plan_that_is_a_dangling_link_is_still_named(self):   # #934 item 2: lexists, never exists
        target = os.path.join(self.w.dir, 'a-plan-elsewhere')
        Q.write_text(target, json.dumps(self.plan()))
        os.makedirs(os.path.dirname(self.q.state), mode=0o700, exist_ok=True)
        os.symlink(target, self.q.state)
        self.q.gh = self.q.gh_write = self.fake()
        self.assertEqual(run_quiet(self.q.recover)[0], 1)
        os.remove(target)   # the link kept as .bad now points nowhere
        code, out = run_quiet(self.q.recover)
        self.assertEqual(code, 0, out)
        self.assertIn(f'{self.q.state}.bad is an unreadable plan', out)

    def test_bad_plans_are_reported_once_each_and_the_record_goes_with_them(self):   # #934 item 2
        calls = self.notify_queue()
        bad = self.q.state + '.bad'
        code, out = self.recover(self.fake(), '{')
        self.assertEqual(code, 1, out)
        (argv,) = calls()
        self.assertEqual(argv[:4], [REPO, '0', '', 'bad-plan'], argv)
        self.assertIn(bad, argv[4])
        self.assertEqual(argv[5], f'https://github.com/{REPO}/pulls')
        for _ in range(2):   # runs again: named in the log each time, nobody woken again
            self.q.gh = self.q.gh_write = self.fake()
            code, out = run_quiet(self.q.recover)
            self.assertEqual(code, 0, out)
            self.assertIn(f'{bad} is an unreadable plan', out)
            self.assertEqual(len(calls()), 1, 'one report per file, not one per run')
        code, out = self.recover(self.fake(), '[]')   # a second one: told, alone
        self.assertEqual(len(calls()), 2)
        self.assertEqual((calls()[1][4].count(bad), calls()[1][4].count(bad + '-')), (1, 1), calls()[1][4])
        for n in self.bad_files():   # a person looked and deleted them: the record goes too
            os.remove(os.path.join(os.path.dirname(bad), n))
        self.q.gh = self.q.gh_write = self.fake()
        code, out = run_quiet(self.q.recover)
        self.assertEqual(code, 0, out)
        self.assertNotIn('unreadable plan', out)
        self.assertEqual([n for n in os.listdir(os.path.dirname(bad)) if 'bad' in n], [], 'no record is left')
        code, out = self.recover(self.fake(), '{')   # a new one with the old name: told again
        self.assertEqual(len(calls()), 3)

    def test_an_old_bad_no_one_was_told_of_is_reported_once(self):   # #934 state: an older queue only logged it
        calls = self.notify_queue()
        Q.write_text(self.q.state + '.bad', '{"pr": ')
        for _ in range(3):
            self.q.gh = self.q.gh_write = self.fake()
            code, out = run_quiet(self.q.recover)
            self.assertEqual(code, 0, out)
        self.assertEqual([c[3] for c in calls()], ['bad-plan'])

    def test_a_run_stopped_between_the_move_and_its_sync_is_said_on_the_next(self):   # #934 state: killed half-way
        calls = self.notify_queue()
        Q.write_text(self.q.state, '{')
        self.q.gh = self.q.gh_write = self.fake()
        with unittest.mock.patch.object(Q, 'sync_dir', side_effect=Killed), self.assertRaises(Killed):
            run_quiet(self.q.recover)
        self.assertFalse(self.plan_exists())
        self.assertEqual((self.bad_files(), calls()), (['plan.json.bad'], []), 'killed before anything said it')
        self.q.gh = self.q.gh_write = self.fake()
        code, out = run_quiet(self.q.recover)   # the next run: nothing to finish, the lost plan named and told
        self.assertEqual(code, 0, out)
        self.assertIn(f'{self.q.state}.bad is an unreadable plan', out)
        self.assertEqual([c[3] for c in calls()], ['bad-plan'])
        self.assertEqual(self.bad_files(), ['plan.json.bad'], 'never moved again')

    def test_a_record_that_cannot_be_written_tells_no_one_yet(self):   # never woken on every run
        calls = self.notify_queue()
        Q.write_text(self.q.state + '.bad', '{')
        real = Q.write_text

        def write(path, text):
            if path.endswith('.told-bad'):
                raise OSError(28, 'No space left on device')
            return real(path, text)
        self.q.gh = self.q.gh_write = self.fake()
        with unittest.mock.patch.object(Q, 'write_text', write):
            code, out = run_quiet(self.q.recover)
        self.assertEqual((code, calls()), (0, []), out)
        self.assertIn('No space left on device', out)
        code, out = run_quiet(self.q.recover)   # room again: told once
        self.assertEqual([c[3] for c in calls()], ['bad-plan'])

    # round 1: a name in STATE.told-bad is never given to a new lost plan, so a new one is always told
    def test_a_new_bad_plan_after_a_person_deleted_the_told_one_is_told(self):   # state: runs again, no run between
        calls = self.notify_queue()
        self.recover(self.fake(), '{')   # STATE.bad, told
        os.remove(self.q.state + '.bad')   # a person deleted it; no run saw "none left", the record stays
        code, out = self.recover(self.fake(), '{')   # the next run: a new unreadable plan
        self.assertEqual(code, 1, out)
        self.assertEqual(len(calls()), 2, 'the new one is told')
        (kept,) = self.bad_files()
        self.assertIn(os.path.join(os.path.dirname(self.q.state), kept), calls()[1][4])

    def test_a_new_bad_plan_after_a_person_deleted_only_the_first_is_told(self):   # state: two kept, one deleted
        calls = self.notify_queue()
        self.recover(self.fake(), '{')    # STATE.bad, told
        self.recover(self.fake(), '[]')   # STATE.bad-<ns>, told
        os.remove(self.q.state + '.bad')   # a person dealt with the first only
        self.q.gh = self.q.gh_write = self.fake()
        self.assertEqual(run_quiet(self.q.recover)[0], 0)   # a run between: one .bad left, the record stays
        code, out = self.recover(self.fake(), '{"x": 1}')
        self.assertEqual(code, 1, out)
        self.assertEqual(len(calls()), 3, 'the new one is told')
        self.assertEqual(len(self.bad_files()), 2)
        self.q.gh = self.q.gh_write = self.fake()
        run_quiet(self.q.recover)   # runs again: nobody woken twice
        self.assertEqual(len(calls()), 3)

    def test_a_record_of_the_previous_head_with_no_files_left_is_harmless(self):   # state: an old record
        calls = self.notify_queue()
        Q.write_text(self.q.state + '.told-bad', json.dumps([self.q.state + '.bad']))   # 2de9ef1's record format
        code, out = self.recover(self.fake(), '{')
        self.assertEqual(code, 1, out)
        self.assertEqual(len(calls()), 1, 'told, though the record named that name')
        self.q.gh = self.q.gh_write = self.fake()
        run_quiet(self.q.recover)
        self.assertEqual(len(calls()), 1)

    def test_keep_bad_never_moves_over_a_file_made_after_its_check(self):   # never overwrites, by construction
        Q.write_text(self.q.state, '{')
        bad = self.q.state + '.bad'
        real = os.path.lexists

        def lexists(path):   # a person makes STATE.bad right after the check says it is free
            free = not real(path)
            if path == bad and free:
                with open(bad, 'w') as f:
                    f.write('theirs')
            return not free
        with unittest.mock.patch.object(Q.os.path, 'lexists', lexists):
            kept = self.q.keep_bad()
        with open(bad) as f:
            self.assertEqual(f.read(), 'theirs', 'never overwritten')
        self.assertNotEqual(kept, bad)
        with open(kept) as f:
            self.assertEqual(f.read(), '{')
        self.assertFalse(self.plan_exists())

    def test_keep_bad_stopped_half_way_leaves_the_plan_where_it_was(self):   # state: stopped half-way
        Q.write_text(self.q.state, '{')
        with unittest.mock.patch.object(Q.os, 'replace', side_effect=Killed), self.assertRaises(Killed):
            self.q.keep_bad()
        with open(self.q.state) as f:
            self.assertEqual(f.read(), '{', 'the plan is still STATE')
        self.q.gh = self.q.gh_write = self.fake()
        code, out = run_quiet(self.q.recover)   # the next run keeps it
        self.assertEqual(code, 1, out)
        self.assertFalse(self.plan_exists())
        self.assertIn('{', [open(os.path.join(os.path.dirname(self.q.state), n)).read() for n in self.bad_files()])

    def test_earlier_bad_plans_are_named_when_finish_plan_raises(self):   # state: a run that fails half-way
        Q.write_text(self.q.state + '.bad', '{')
        Q.write_text(self.q.state, '[]')
        self.q.gh = self.q.gh_write = self.fake()
        out = io.StringIO()
        with unittest.mock.patch.object(Q.os, 'replace', side_effect=PermissionError(13, 'Permission denied')), \
                contextlib.redirect_stdout(out), self.assertRaises(PermissionError):
            self.q.recover()
        self.assertIn(f'::warning::pr-queue: {self.q.state}.bad is an unreadable plan', out.getvalue())

    def test_a_bad_plan_notify_that_fails_says_so_in_its_own_words(self):   # no PR, no PR comment
        calls = self.notify_queue()
        self.q.cfg = config.parse(json.dumps({**CFG_RAW, 'notify_command': [*self.q.cfg.notify_command[:2], 'fail']}))
        code, out = self.recover(self.fake(), '{')
        self.assertEqual((code, len(calls())), (1, 1), out)
        self.assertNotIn('#0', out)
        self.assertNotIn('PR comment', out)
        self.assertIn('.told-bad says it was told', out)

    def test_the_plan_survives_a_new_process_and_an_emptied_lock_folder(self):   # STATE is its own file
        f = self.fake(after=None)   # the run stops with the PR OFF: GitHub did not show the new head in time
        self.assertEqual(self.update(f)[0], Q.SILENT)
        shutil.rmtree(os.path.dirname(self.q.lock), ignore_errors=True)   # e.g. a lock in /tmp, gone after a reboot
        q = make_queue(self.w.dir, remote=self.w.remote)   # the next run: a new process, the same --state-file
        f.head = self.up
        q.gh = q.gh_write = f
        code, out = run_quiet(q.main)
        self.assertEqual(code, 0, out)
        self.assertEqual((f.armed, f.comments), (self.up, []), 'the next run finishes the PR')
        self.assertFalse(self.plan_exists())


class ObjectsCheckInAnUpdate(Recover):   # #457 fix round: the cache check in a real run
    def plant_corrupt(self, name):
        """A corrupt loose object under `name` in the cache: what an earlier job could leave there."""
        os.makedirs(os.path.join(self.q.cache, 'objects', name[:2]), exist_ok=True)
        with open(os.path.join(self.q.cache, 'objects', name[:2], name[2:]), 'wb') as f:
            f.write(zlib.compress(b'blob 5\0evil\n'))

    def test_the_check_runs_while_github_updates_the_branch(self):   # state lens cost: overlaps the update and wait
        f, seen, foreground = self.fake(polls=2), {}, []
        git = self.q.git

        def counted(*a, **kw):
            if 'fsck' in a:
                foreground.append(a)
            return git(*a, **kw)
        self.q.git = counted

        def gh(*a):
            if QueueGh.kind(a) == 'update':
                seen['check'] = self.q.later
            return f(*a)
        code, out = self.update(gh)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertIsInstance(seen.get('check'), subprocess.Popen, 'started before the branch update')
        self.assertEqual(foreground, [], 'checked once, in the background')
        self.assertIsNone(self.q.later)

    def test_a_run_that_ends_before_the_merge_check_leaves_no_check_running(self):
        procs, real = [], subprocess.Popen

        def popen(*a, **kw):   # subprocess.run's own Popen too: only the check counts
            p = real(*a, **kw)
            if 'fsck' in a[0]:
                procs.append(p)
            return p
        with unittest.mock.patch.object(Q.subprocess, 'Popen', popen):
            code, out = self.update(self.fake(after=None))   # no new head in time: SILENT before the merge check
            self.assertEqual(code, Q.SILENT, out)
            with self.assertRaises(Killed):   # killed while it waits for the new head
                self.update(self.fake(kill_at='poll'))
        self.assertEqual(len(procs), 2)
        self.assertEqual([p.poll() is None for p in procs], [False, False], 'stopped and reaped')
        self.assertIsNone(self.q.later)

    def test_a_broken_object_found_while_github_updates_is_rebuilt_before_the_merge_check(self):
        f = self.fake()
        self.assertTrue(run_quiet(self.q.fetch, 'main', 7, self.c)[0])   # an earlier run's cache
        self.plant_corrupt(self.up)   # the name update-branch's head will have
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertIn('rebuilding it', out)

    def test_the_background_checks_answer_is_read_before_the_merge_check(self):   # no fetch trips over this one
        f, fscks = self.fake(), []
        self.assertTrue(run_quiet(self.q.fetch, 'main', 7, self.c)[0])   # an earlier run's cache
        git = self.q.git

        def counted(*a, **kw):
            if 'fsck' in a:
                fscks.append(a)
            return git(*a, **kw)
        self.q.git = counted
        self.plant_corrupt('ab' * 20)   # a name no fetch needs: only git fsck sees it
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertIn('rebuilding it', out)
        self.assertEqual(len(fscks), 1, 'the background answer, then only the rebuilt cache checked in the foreground')

    def test_a_fetch_a_broken_object_fails_in_recover_is_rebuilt(self):   # trust lens 1: never stuck
        self.fake()
        self.assertTrue(run_quiet(self.q.fetch, 'main', 7, self.c)[0])   # an earlier run's cache
        self.plant_corrupt(self.up)
        f = self.fake(armed=False, h1=self.up)   # killed after update-branch: the new head must be fetched
        code, out = self.recover(f, self.plan())
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertIn('rebuilding it', out)

    def test_an_object_written_while_github_updates_is_never_merged_in(self):   # #465 item 1
        """The background check has passed. While GitHub updates the branch, another process writes main's tree
        under the name of the tree of the change read, and the new head drops the change: merge-tree in the cache
        calls that head the change read merged with main."""
        w = self.w
        tree = w.git(w.remote, 'rev-parse', self.m1 + '^{tree}')
        self.lost = w.keep(w.git(w.work, 'commit-tree', tree, '-p', self.c, '-p', self.m1, '-m', 'lost'))
        f = self.fake(after='lost')

        def gh(*a):
            if QueueGh.kind(a) == 'update':
                self.assertEqual(self.q.later.wait(), 0, 'the background check found the cache healthy')
                victim = w.git(w.remote, 'rev-parse', self.c + '^{tree}')
                body = subprocess.run(['git', '--git-dir', self.q.cache, 'cat-file', 'tree', tree],
                                      capture_output=True, check=True).stdout
                path = os.path.join(self.q.cache, 'objects', victim[:2], victim[2:])
                self.assertTrue(os.path.exists(path), 'a small fetch leaves loose objects')
                os.chmod(path, 0o644)
                with open(path, 'wb') as o:
                    o.write(zlib.compress(b'tree %d\0' % len(body) + body))
                self.assertEqual(Q.merge_tree(self.q.git, self.m1, self.c).stdout.split()[:1], [tree],
                                 'the planted tree does not make merge-tree drop the change: the test reads nothing')
            return f(*a)
        code, out = self.update(gh)
        self.assertEqual((f.armed, len(f.comments)), (None, 1), out)   # left OFF, said why, in the same run
        self.assertIn('is not exactly the change read', f.comments[0])
        self.assertIn('although git fsck passed', out)
        self.assertIn('rebuilding it', out)
        self.assertFalse(self.plan_exists(), 'answered: nothing is left for the next run')
        self.assertFalse(os.path.lexists(self.q.cache + Q.MERGE_COPY))

    def test_a_cache_still_broken_says_so_not_could_not_fetch(self):   # state lens 2, trust nit 2: log and PR comment
        self.q.objects_problem = lambda *a: 'has objects git fsck finds broken or missing (planted)'
        f = self.fake()
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (Q.SILENT, None, []), out)
        self.assertIn('fails git fsck', out)
        self.assertNotIn('could not fetch', out)
        g = self.fake(armed=False, h1=self.up)
        for _ in range(2):
            code, out = self.recover(g, self.saved_plan())
            self.assertEqual((code, g.armed, len(g.comments)), (1, None, 1), out)
            self.assertIn('fails git fsck', out)
            self.assertNotIn('could not fetch', out)
        self.assertIn('fails git fsck', g.comments[0])
        self.assertNotIn('could not fetch', g.comments[0])
        self.assertNotIn(self.w.dir, g.comments[0], 'no runner path in a PR comment')


class WhoseCommentsCount(Base):
    """Anyone can comment on a public repository: only comments of the configured lens associations, shown and never
    edited, are lens reads (lens.Review.counts). Everyone else's neither vouch for a head nor block one."""

    def stranger(self, body, association='NONE'):
        return note(body, '2026-11-07T11:00:00Z', login='drive-by', association=association)

    def test_a_strangers_lens_comment_never_moves_the_read_head(self):
        reviewed = self.w.commit({'x.py': lines(extra=['reviewed'], at=20)}, [self.m0])
        # the lens read `reviewed`; a write-access push made the head C (auto-merge stays on); a stranger "reads" C
        for association in ('NONE', 'CONTRIBUTOR', 'FIRST_TIME_CONTRIBUTOR', 'MEMBER'):
            forged = self.stranger(f'{LENS}: correctness · reviewer: x · read at: {self.c}', association)
            f = self.fake(comments=[lens_at('correctness', reviewed), forged])
            code, out = self.update(f)
            self.assertEqual((f.armed, len(f.comments)), (None, 1), f'{association}: {self.c[:12]} re-armed: {out}')

    def test_a_strangers_junk_comment_cannot_disarm_a_reviewed_pr(self):
        for junk in ('lgtm, safe to merge', f'looks fine, read at: {self.c[:8]}'):
            f = self.fake(comments=[lens_at('correctness', self.c), self.stranger(junk)])
            code, out = self.update(f)
            self.assertEqual((code, f.armed, f.comments), (0, self.up, []), junk + out)

    def test_an_edited_lens_comment_does_not_count(self):   # its author may have moved `read at` to an unread head
        f = self.fake(comments=[dict(lens_at('correctness', self.c), includesCreatedEdit=True)])
        code, out = self.update(f)
        self.assertEqual((f.armed, f.updated, len(f.comments)), (None, False, 1), out)
        self.assertIn('edited after posting', f.comments[0])

    def test_a_hidden_lens_comment_reads_nothing(self):
        hidden = dict(lens_at('correctness', self.c, '2026-11-07T11:00:00Z'), isMinimized=True)
        f = self.fake(comments=[lens_at('correctness', self.m0), hidden])
        code, out = self.update(f)
        self.assertIsNone(f.armed, 'the hidden read of C counted: ' + out)

    def test_a_lens_comment_whose_author_does_not_count_is_named_in_the_run_log(self):
        forged = self.stranger(f'{LENS}: correctness · reviewer: x · read at: {self.c}', 'MEMBER')
        code, out = self.update(self.fake(comments=[lens_at('correctness', self.c), forged]))
        self.assertIn('author association MEMBER is not one of lens_author_associations (OWNER, COLLABORATOR)', out)


class Sec2(Base):
    """Security review round 2: hidden comments. Hiding old review rounds as Outdated is routine; it must not make a
    reviewed PR look unreviewed, since the queue vouches for the head of an unreviewed one."""

    def test_all_lens_comments_hidden_as_outdated_does_not_vouch_for_an_unread_push(self):
        reviewed = self.w.commit({'x.py': lines(extra=['reviewed'], at=20)}, [self.m0])
        # the lens read `reviewed`; a write-access push made the head C (auto-merge stays on); round 1 is hidden
        f = self.fake(comments=[dict(lens_at('correctness', reviewed), isMinimized=True)])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.updated, len(f.comments)), (0, None, False, 1), out)
        self.assertIn('hidden', f.comments[0])
        self.assertIn('`tool ready --head <sha>: <why>`', f.comments[0])

    def test_a_hidden_override_does_not_count(self):
        reviewed = self.w.commit({'x.py': lines(extra=['reviewed'], at=20)}, [self.m0])
        hidden = dict(override(self.c, '2026-11-07T11:00:00Z'), isMinimized=True)
        f = self.fake(comments=[lens_at('correctness', reviewed), hidden])
        code, out = self.update(f)
        self.assertEqual((f.armed, len(f.comments)), (None, 1), out)
        self.assertIn('is not exactly the change read', f.comments[0])   # held against the lens's read, not C


class Sec1R2(Base):
    """Security review 1, round 2: an override taken back by hiding it vouches for nothing."""

    def test_a_hidden_override_vouches_for_nothing(self):
        reviewed = self.w.commit({'x.py': lines(extra=['reviewed'], at=20)}, [self.m0])
        shown = override(self.c, '2026-11-07T11:00:00Z')
        f = self.fake(comments=[lens_at('correctness', reviewed), shown])
        self.assertEqual(self.update(f)[0], 0)
        self.assertEqual(f.armed, self.up, 'the shown override vouches for C')
        f = self.fake(comments=[lens_at('correctness', reviewed), dict(shown, isMinimized=True)])
        code, out = self.update(f)
        self.assertIsNone(f.armed, 'the hidden override re-armed C: ' + out)


class OwnCache(Base):
    """git runs in the cache with the token in its environment, and the cache's objects decide what is re-armed: only
    the cache as the queue made it is used, and no hook runs there (a job on the same runner could plant one)."""

    def fetch(self, sha):
        self.w.set('refs/pull/7/head', sha)
        return run_quiet(self.q.fetch, 'main', 7, sha)

    def test_a_new_cache_is_this_users_alone_with_the_queues_config(self):
        self.assertTrue(self.fetch(self.c)[0])
        self.assertEqual(os.stat(self.q.cache).st_mode & 0o777, 0o700)
        with open(os.path.join(self.q.cache, 'config')) as f:
            self.assertEqual(f.read(), Q.CACHE_CONFIG)
        self.assertFalse(os.path.exists(os.path.join(self.q.cache, 'hooks')), 'no sample hooks either')

    def test_a_planted_hook_never_runs(self):
        self.assertTrue(self.fetch(self.c)[0])
        marker = os.path.join(self.w.dir, 'hook-ran')
        os.makedirs(os.path.join(self.q.cache, 'hooks'), exist_ok=True)
        for name in ('reference-transaction', 'post-index-change', 'fsmonitor-watchman'):
            path = os.path.join(self.q.cache, 'hooks', name)
            with open(path, 'w') as h:
                h.write(f'#!/bin/sh\necho {name} >> {shlex.quote(marker)}\n')
            os.chmod(path, 0o755)
        got, out = self.fetch(self.up)   # moves refs/queue/pr7: a ref transaction
        self.assertTrue(got, out)
        self.assertFalse(os.path.exists(marker), 'a hook in the cache ran with the token in its environment')

    def test_a_cache_with_grafts_shallow_or_alternates_is_rebuilt(self):   # each changes what the objects say
        for name in ('info/grafts', 'shallow', 'objects/info/alternates', 'objects/info/http-alternates',
                     'info/attributes'):   # attributes: `* merge=union` makes a conflict merge clean
            self.assertTrue(self.fetch(self.c)[0])
            path = os.path.join(self.q.cache, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                f.write(f'{self.c} {self.m1}\n' if name in ('info/grafts', 'shallow') else self.w.dir + '\n')
            got, out = self.fetch(self.up)
            self.assertTrue(got, out)
            self.assertIn(f'holds {name}, which the queue never writes: rebuilding it', out)
            self.assertFalse(os.path.lexists(path), name)

    def test_a_cache_with_another_config_or_open_to_others_is_rebuilt(self):
        self.assertTrue(self.fetch(self.c)[0])
        with open(os.path.join(self.q.cache, 'config'), 'a') as f:   # fetch "GitHub" from somewhere else
            f.write(f'[url "{os.path.join(self.w.dir, "elsewhere.git")}"]\n\tinsteadOf = {self.q.remote}\n')
        got, out = self.fetch(self.up)
        self.assertTrue(got, out)
        self.assertIn('has a config the queue did not write: rebuilding it', out)
        for mode in (0o770, 0o755):   # group-writable, or only readable by others: both are rebuilt
            with self.subTest(mode=oct(mode)):
                os.chmod(self.q.cache, mode)
                got, out = self.fetch(self.c)
                self.assertTrue(got, out)
                self.assertIn("is not this user's alone", out)
                self.assertEqual(os.stat(self.q.cache).st_mode & 0o777, 0o700)

    def init_writes(self, head=None, config=None):
        """subprocess.run, where `git init` also writes `head` to HEAD and adds `config` to the config, as another git
        would (git 3.0: HEAD names main; a reftable or SHA-256 default)."""
        real = subprocess.run

        def run(cmd, **kw):
            r = real(cmd, **kw)
            if 'init' in cmd and r.returncode == 0:
                if head is not None:
                    with open(os.path.join(cmd[-1], 'HEAD'), 'w') as f:
                        f.write(head)
                if config is not None:
                    with open(os.path.join(cmd[-1], 'config'), 'a') as f:
                        f.write(config)
            return r
        return unittest.mock.patch.object(subprocess, 'run', run)

    def test_a_git_whose_init_names_another_branch_still_makes_the_queues_head(self):   # #457 item 2: git 3.0, main
        with self.init_writes(head='ref: refs/heads/main\n'):
            for _ in range(3):   # made once, then kept: never rebuilt for a HEAD git chose
                got, out = self.fetch(self.c)
                self.assertTrue(got, out)
                self.assertNotIn('rebuilding', out)
                with open(os.path.join(self.q.cache, 'HEAD')) as f:
                    self.assertEqual(f.read(), Q.CACHE_HEAD)
                self.assertIsNone(self.q.cache_problem())

    def test_a_head_or_config_that_is_a_link_is_never_followed(self):   # #457 item 4: cache_problem's O_NOFOLLOW
        for name, text in (('HEAD', Q.CACHE_HEAD), ('config', Q.CACHE_CONFIG)):
            with self.subTest(name):
                self.assertTrue(self.fetch(self.c)[0])
                target = os.path.join(self.w.dir, name + '-elsewhere')   # what the queue would write, but elsewhere
                with open(target, 'w') as f:
                    f.write(text)
                path = os.path.join(self.q.cache, name)
                os.remove(path)
                os.symlink(target, path)
                self.assertIn('cannot be checked', self.q.cache_problem())
                got, out = self.fetch(self.up)
                self.assertTrue(got, out)
                self.assertIn('cannot be checked', out)
                self.assertIn('rebuilding it', out)
                self.assertFalse(os.path.islink(path))
                got, out = self.fetch(self.up)   # runs again: kept
                self.assertTrue(got, out)
                self.assertNotIn('rebuilding', out)

    def test_the_jobs_default_formats_never_reach_the_cache(self):   # #457 item 3: git 3.0 defaults, or a job's
        envs, real = [], subprocess.run

        def run(cmd, **kw):
            if 'init' in cmd:
                envs.append(kw.get('env'))
            return real(cmd, **kw)
        job = {'GIT_DEFAULT_HASH': 'sha256', 'GIT_DEFAULT_REF_FORMAT': 'reftable'}
        with unittest.mock.patch.dict(os.environ, job), unittest.mock.patch.object(subprocess, 'run', run):
            for _ in range(2):
                got, out = self.fetch(self.c)
                self.assertTrue(got, out)
                self.assertNotIn('rebuilding', out)
                self.assertEqual(self.q.git('rev-parse', '--show-object-format').stdout.strip(), 'sha1')
        self.assertEqual(len(envs), 1, 'made once')
        self.assertEqual({k: envs[0].get(k) for k in job}, Q.GIT_FORMATS)

    def test_a_git_that_makes_another_format_is_refused_clearly(self):   # #457 item 3: refused, never written over
        for extension in ('\n[extensions]\n\trefStorage = reftable\n', '\n[extensions]\n\tobjectFormat = sha256\n'):
            with self.subTest(extension.split()[1]), self.init_writes(config=extension):
                shutil.rmtree(self.q.cache, ignore_errors=True)
                for _ in range(2):   # runs again: the same refusal, nothing fetched, nothing merged
                    got, out = self.fetch(self.c)
                    self.assertIsNone(got, out)
                    self.assertIn('git init made a repository with extensions.' + extension.split()[1], out)
                    self.assertIn('GIT_DEFAULT_HASH=sha1', out)
                    self.assertFalse(os.path.lexists(self.q.cache))
        got, out = self.fetch(self.c)   # a git that keeps the formats again: made as the queue's
        self.assertTrue(got, out)

    def test_a_git_that_makes_another_format_version_is_refused_clearly(self):   # state lens 4: M6, no [extensions]
        real = subprocess.run

        def run(cmd, **kw):
            r = real(cmd, **kw)
            if 'init' in cmd and r.returncode == 0:
                path = os.path.join(cmd[-1], 'config')
                with open(path) as f:
                    text = f.read()
                with open(path, 'w') as f:
                    f.write(text.replace('repositoryformatversion = 0', 'repositoryformatversion = 1'))
            return r
        with unittest.mock.patch.object(subprocess, 'run', run):
            for _ in range(2):
                got, out = self.fetch(self.c)
                self.assertIsNone(got, out)
                self.assertIn('git init made a repository with format version 1', out)
                self.assertFalse(os.path.lexists(self.q.cache))

    def test_a_git_whose_init_writes_more_config_still_makes_the_queues_config(self):   # state lens 4: M17 (Windows)
        with self.init_writes(config='\n[core]\n\tignorecase = true\n\tsymlinks = false\n'):
            for _ in range(3):   # made once, then kept: never rebuilt for config git chose
                got, out = self.fetch(self.c)
                self.assertTrue(got, out)
                self.assertNotIn('rebuilding', out)
                with open(os.path.join(self.q.cache, 'config')) as f:
                    self.assertEqual(f.read(), Q.CACHE_CONFIG)


    # #934 item 3: own_cache() says every failure and returns False, never an exception
    def own_cache_fails(self, name, when=None):
        """own_cache() with Q.os.<name> raising EACCES (only for a call `when` accepts)."""
        real = getattr(os, name)

        def fail(*a, **kw):
            if when is None or when(*a):
                raise PermissionError(13, 'Permission denied')
            return real(*a, **kw)
        with unittest.mock.patch.object(Q.os, name, fail):
            return run_quiet(self.q.own_cache)

    def test_a_parent_it_cannot_make_is_said_not_raised(self):
        got, out = self.own_cache_fails('makedirs')
        self.assertFalse(got, out)
        self.assertIn('Permission denied', out)

    def test_a_cache_folder_it_cannot_list_is_said_not_raised(self):   # the state question: an unlistable folder
        parent = os.path.dirname(self.q.cache)
        got, out = self.own_cache_fails('listdir', lambda p=None: p == parent)
        self.assertFalse(got, out)
        self.assertIn(f'{parent}', out)
        self.assertIn('Permission denied', out)
        self.assertFalse(os.path.lexists(self.q.cache), 'nothing made half-way')
        self.assertTrue(run_quiet(self.q.own_cache)[0], 'listable again: made')

    def test_a_stale_lock_it_cannot_delete_is_said_not_raised(self):
        self.assertTrue(self.fetch(self.c)[0])
        lock = os.path.join(self.q.cache, 'refs', 'queue', 'pr7.lock')
        with open(lock, 'w') as f:
            f.write('')
        got, out = self.own_cache_fails('remove', lambda p: p == lock)
        self.assertFalse(got, out)
        self.assertIn(lock, out)
        self.assertTrue(run_quiet(self.q.own_cache)[0], 'deletable again: the next run goes on')
        self.assertFalse(os.path.exists(lock))

    def test_a_cache_whose_first_fetch_failed_fetches_on_the_next_run(self):   # round 1 blocker; state: no refs/queue
        self.w.set('refs/pull/7/head', self.c)
        got, out = run_quiet(self.q.fetch, 'no-such-base', 7, self.c)   # made, the first fetch failed
        self.assertIsNone(got, out)
        self.assertTrue(os.path.isdir(self.q.cache))
        self.assertFalse(os.path.lexists(os.path.join(self.q.cache, 'refs', 'queue')), 'no refs/queue yet')
        got, out = self.fetch(self.c)   # the next run
        self.assertTrue(got, out)

    def test_refs_it_cannot_walk_are_said_not_raised(self):
        self.assertTrue(self.fetch(self.c)[0])
        got, out = self.own_cache_fails('walk')
        self.assertFalse(got, out)
        self.assertIn('Permission denied', out)
        queue = os.path.join(self.q.cache, 'refs', 'queue')
        got, out = self.own_cache_fails('scandir', lambda p=None: p == queue)   # what the real walk meets
        self.assertFalse(got, out)
        self.assertIn('Permission denied', out)


def own(comment):
    """A PR comment for a fake `gh pr view`: a plain body is one the queue's own login posted."""
    return comment if isinstance(comment, dict) else {'body': comment, 'viewerDidAuthor': True}


class RedChecks(unittest.TestCase):
    """Only the newest run of a check counts, and an armed PR the queue skips says why on the PR."""
    H = 'd4' * 20

    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-red-')
        self.addCleanup(shutil.rmtree, d, True)
        self.q = make_queue(d)

    @staticmethod
    def rollup(*runs, name='review-check'):
        return [{'__typename': 'CheckRun', 'workflowName': 'ci', 'name': name, 'startedAt': s, 'conclusion': c}
                for s, c in runs]

    def failing(self, *runs, name='review-check'):
        return self.q.failing({'statusCheckRollup': self.rollup(*runs, name=name)})

    def test_an_older_red_under_a_newer_green_is_not_failing(self):
        self.assertIsNone(self.failing(('2026-11-09T01:00:00Z', 'FAILURE'), ('2026-11-09T02:00:00Z', 'SUCCESS')))

    def test_a_newer_red_over_an_older_green_is_failing(self):
        self.assertEqual(self.failing(('2026-11-09T02:00:00Z', 'FAILURE'), ('2026-11-09T01:00:00Z', 'SUCCESS')),
                         'review-check')

    def test_a_newest_timed_out_run_is_failing_and_a_cancelled_one_is_not(self):
        self.assertEqual(self.failing(('2026-11-09T02:00:00Z', 'TIMED_OUT')), 'review-check')
        self.assertIsNone(self.failing(('2026-11-09T02:00:00Z', 'CANCELLED')))

    def test_a_red_that_only_a_cancelled_run_followed_still_stands(self):
        self.assertEqual(self.failing(('2026-11-09T01:00:00Z', 'FAILURE'), ('2026-11-09T02:00:00Z', 'CANCELLED')),
                         'review-check')

    def test_a_green_that_a_cancelled_run_followed_is_not_red(self):
        self.assertIsNone(self.failing(('2026-11-09T01:00:00Z', 'SUCCESS'), ('2026-11-09T02:00:00Z', 'CANCELLED')))

    def test_a_red_a_green_re_run_then_a_cancelled_run_is_not_red(self):   # r3 corr minor (:283)
        self.assertIsNone(self.failing(('2026-11-09T01:00:00Z', 'FAILURE'), ('2026-11-09T02:00:00Z', 'SUCCESS'),
                                       ('2026-11-09T03:00:00Z', 'CANCELLED')))
        self.assertEqual(self.failing(('2026-11-09T01:00:00Z', 'SUCCESS'), ('2026-11-09T02:00:00Z', 'FAILURE'),
                                      ('2026-11-09T03:00:00Z', 'CANCELLED')), 'review-check', 'red after the green')

    def test_the_newest_run_of_a_name_counts_whichever_workflow_ran_it(self):   # r3 corr minor (:279), required_now
        old_red = dict(self.rollup(('2026-11-09T01:00:00Z', 'FAILURE'))[0], workflowName='a')
        new_green = dict(self.rollup(('2026-11-09T02:00:00Z', 'SUCCESS'))[0], workflowName='b')
        self.assertIsNone(self.q.failing({'statusCheckRollup': [old_red, new_green]}))
        self.assertEqual(self.q.required_now([old_red, new_green]), {'review-check': 'ok'})
        new_red = dict(old_red, startedAt='2026-11-09T03:00:00Z')
        self.assertEqual(self.q.failing({'statusCheckRollup': [new_red, new_green]}), 'review-check')

    def test_a_check_that_is_not_required_is_ignored(self):
        self.assertIsNone(self.failing(('2026-11-09T02:00:00Z', 'FAILURE'), name='lint'))

    def test_two_red_checks_name_the_first_by_name(self):
        rollup = self.rollup(('2026-11-09T02:00:00Z', 'FAILURE'), name='test') + \
            self.rollup(('2026-11-09T02:00:00Z', 'FAILURE'), name='build')
        self.assertEqual(self.q.failing({'statusCheckRollup': rollup}), 'build')

    def sweep(self, state='BEHIND', runs=(('2026-11-09T02:00:00Z', 'FAILURE'),), comments=(), head=None, dry=False,
              fail=(), name='review-check', pushed=None):
        """head: the PR's head in the list; pushed: its head when tell_red reads it (a push in between)."""
        self.posted, self.updated = [], []
        listed = [{'number': 7, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': state,
                   'createdAt': '2026-11-07T00:00:00Z', 'statusCheckRollup': self.rollup(*runs, name=name),
                   'headRefOid': head or self.H, 'baseRefName': 'main'}]

        def gh(*a):
            if listing(a):
                return open_page(listed)
            if a[:2] == ('pr', 'view'):
                if 'view' in fail:
                    return failed('boom')
                return ok(json.dumps({'headRefOid': pushed or head or self.H, 'comments': [own(c) for c in comments]}))
            if a[:2] == ('pr', 'comment'):
                self.posted.append(a[-1])
                return failed('boom') if 'comment' in fail else ok()
            if a[:2] == ('api', 'graphql'):   # main is green; these runs name no tested base (RedChecksWithTheBaseRule)
                return ok(json.dumps({'data': {'repository': {'object': {'oid': 'e9' * 20, 'statusCheckRollup': {
                    'contexts': {'nodes': [{'__typename': 'CheckRun', 'name': name, 'status': 'COMPLETED',
                                            'conclusion': 'SUCCESS', 'startedAt': '2026-11-09T00:00:00Z'}]}}}}}}))
            raise AssertionError(a)
        self.q.gh = self.q.gh_write = gh
        self.q.update = lambda n, d: self.updated.append(n) or 0
        return run_quiet(self.q.run, dry)[0]

    def test_a_red_armed_pr_is_told_whether_or_not_it_is_behind(self):
        for state in ('BEHIND', 'BLOCKED', 'UNSTABLE'):
            with self.subTest(state=state):
                self.sweep(state)
                self.assertEqual((len(self.posted), self.updated), (1, []))
                self.assertIn(f'required check review-check is red on {self.H[:12]}', self.posted[0])

    def test_a_red_then_cancelled_armed_pr_is_told_and_does_not_hold_the_queue(self):
        runs = (('2026-11-09T01:00:00Z', 'FAILURE'), ('2026-11-09T02:00:00Z', 'CANCELLED'))
        for state in ('BLOCKED', 'BEHIND'):
            with self.subTest(state=state):
                self.sweep(state, runs=runs)
                self.assertEqual((len(self.posted), self.updated), (1, []))

    def test_the_message_promises_no_re_run(self):   # nothing in the queue re-runs a red check
        for name in ('review-check', 'build'):
            with self.subTest(name=name):
                self.sweep(name=name)
                self.assertNotIn('re-run', self.posted[0])

    def test_only_the_head_check_is_pointed_at_the_ready_command(self):   # the lenses are about the head check alone
        self.sweep()
        self.assertIn('`tool ready 7`', self.posted[0])
        self.sweep(name='build')
        self.assertNotIn('tool ready', self.posted[0])

    def test_it_is_told_once_per_head(self):
        self.sweep()
        first = self.posted[0]
        self.sweep(comments=[first])
        self.assertEqual(self.posted, [])
        self.sweep(comments=[first], head='e5' * 20)
        self.assertEqual(len(self.posted), 1, 'a new head that is red is a new message')

    def test_a_push_after_the_list_posts_nothing(self):   # r3 corr minor (:356): the red is not known on the new head
        new = 'e5' * 20
        code = self.sweep(pushed=new)
        self.assertEqual((code, self.posted), (0, []))
        self.sweep(head=new)
        self.assertIn(f'is red on {new[:12]}', self.posted[0], 'the next run, listing the new head, tells it')

    def test_only_the_queues_own_comment_counts_as_told(self):   # anyone can post a copy of the mark
        self.sweep()
        first = self.posted[0]
        for copy in ({'body': first, 'viewerDidAuthor': False}, {'body': first},
                     {'body': '> ' + first, 'viewerDidAuthor': True}):
            with self.subTest(copy=copy):
                self.sweep(comments=[copy])
                self.assertEqual(self.posted, [first], 'a copy of the mark silenced the queue')

    def test_a_dry_run_posts_nothing(self):
        self.sweep(dry=True)
        self.assertEqual(self.posted, [])

    def test_a_failed_comment_or_read_does_not_stop_the_queue(self):
        for fail in ('comment', 'view'):
            with self.subTest(fail=fail):
                self.assertEqual(self.sweep(fail=(fail,)), 0)

    def test_an_older_red_no_longer_skips_the_pr(self):
        self.sweep(runs=(('2026-11-09T01:00:00Z', 'FAILURE'), ('2026-11-09T02:00:00Z', 'SUCCESS')))
        self.assertEqual((self.posted, self.updated), ([], [7]))

    def test_the_message_can_never_count_as_a_lens(self):
        self.sweep()
        post = note(self.posted[0], 't')   # an author whose lens comments count: a look-alike would block (NO_HEADER)
        self.assertIsNone(REVIEW.lens_problem(post))
        self.assertEqual(REVIEW.reviewed_head({'comments': [post], 'reviews': []}), (False, None, 'no lens comments'))


class StuckUpToDate(unittest.TestCase):
    """An armed, up-to-date PR whose required check ended without passing (cancelled) or never reported cannot merge,
    and nothing re-runs that check. It is told once per head and passed over; it does not hold the queue."""
    H1, H2 = 'e1' * 20, 'f2' * 20

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='pr-queue-stuck-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.q = make_queue(self.d)

    @staticmethod
    def paged(items, key, path, fail_page=None):   # the REST API's pages: per_page items each, with total_count
        q = urllib.parse.parse_qs(path.split('?', 1)[1])
        per, page = int(q.get('per_page', ['30'])[0]), int(q.get('page', ['1'])[0])
        if page == fail_page:
            return failed('gh: HTTP 502')
        return ok(json.dumps({'total_count': len(items), key: items[(page - 1) * per:page * per]}))

    @staticmethod
    def checks(**states):   # every required check green, except the ones named (None: the check never reported)
        out = []
        for name in sorted(CFG.required_checks):
            state = states.get(name.replace('-', '_'), 'SUCCESS')
            if state is None:
                continue
            run = {'__typename': 'CheckRun', 'workflowName': 'ci', 'name': name, 'startedAt': '2026-11-11T01:00:00Z',
                   'status': 'COMPLETED', 'conclusion': state}
            if state == 'IN_PROGRESS':
                run.update(status='IN_PROGRESS', conclusion='')
            out.append(run)
        return out

    def sweep(self, first, comments=(), runs='[]', runs_fail=False, dry=False, rerun_fail=False, actions=None,
              gate_all=(), gate_fails=False, moved=None, fail_page=None, notes=None, later=None, head=None):
        """#1 (oldest): up to date (BLOCKED) with rollup `first`; #2: BEHIND and green. actions: {run id: run} as the
        Actions API shows it (None: gone; default ACTIONS); gate_all: the gate App's every run of its check on #1's head
        (gate_fails: that read fails); moved: #1's head once the queue has posted a notice (True: at once); fail_page:
        the page of a run's jobs or of the gate history that fails; notes: {job id: its annotations} (None: the read
        fails); later: the runs of the queue's own workflow (id 9) since the head's CI ended (None: the read fails);
        head: #1's head in the list (default H1)."""
        self.posted, self.updated, self.asked, self.reruns, self.annotated = [], [], [], [], []
        self.dispatched, self.gate_read, self.later_read, self.edited = [], [], [], []
        actions = self.ACTIONS if actions is None else actions
        listed = [{'number': 1, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': 'BLOCKED',
                   'createdAt': '2026-11-07T00:00:01Z', 'statusCheckRollup': first, 'headRefOid': head or self.H1,
                   'baseRefName': 'main'},
                  {'number': 2, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': 'BEHIND',
                   'createdAt': '2026-11-07T00:00:02Z', 'statusCheckRollup': self.checks(), 'headRefOid': self.H2,
                   'baseRefName': 'main'}]

        def gh(*a):
            if listing(a):
                return open_page(listed)
            if a[:2] == ('pr', 'view'):
                head = self.H2 if moved is True else moved if moved and self.posted else self.H1
                return ok(json.dumps({'headRefOid': head, 'comments': [own(c) for c in comments]}))
            if a[:2] == ('pr', 'comment'):
                self.posted.append(a[-1])
                return ok(f'https://github.com/{REPO}/pull/1#issuecomment-{len(self.posted) + 700}\n')
            if a[:3] == ('api', '-X', 'PATCH'):
                self.edited.append((a[3], a[-1]))
                return ok()
            if a[0] == 'api' and a[1] == f'repos/{REPO}/actions/runs/{os.environ.get("GITHUB_RUN_ID")}':
                return ok('9\n')
            if a[0] == 'api' and a[1].startswith(f'repos/{REPO}/actions/workflows/9/runs?'):
                self.later_read.append(a[1])
                return failed('boom') if later is None else ok(json.dumps(later))
            if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/check-runs/(\d+)/annotations\?per_page=100', a[1])):
                self.annotated.append(m[1])
                found = (notes or {}).get(m[1])
                return failed('boom') if found is None else ok(json.dumps(found))
            if a[:2] == ('run', 'list'):
                self.asked.append(a[a.index('--commit') + 1])
                return failed('boom') if runs_fail else ok(runs)
            if a[:2] == ('run', 'rerun'):
                self.reruns.append(a[2:])
                return failed('HTTP 403: Resource not accessible by personal access token') if rerun_fail else ok()
            if a[:2] == ('workflow', 'run'):
                self.dispatched.append(a[2:])
                return failed('HTTP 403: Resource not accessible by personal access token') if rerun_fail else ok()
            if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/actions/runs/(\d+)(/jobs\?.*)?', a[1])):
                run = actions.get(m[1])
                if run is None:
                    return failed('gh: Not Found (HTTP 404)')
                if m[2]:
                    return self.paged(run['jobs'], 'jobs', a[1], fail_page)
                return ok(json.dumps({k: v for k, v in run.items() if k != 'jobs'}))
            if a[0] == 'api' and '/check-runs?' in a[1] and self.q.cfg.head_check_app:
                self.gate_read.append(a[1].split('/commits/')[1].split('/')[0])
                if 'filter=all' in a[1]:
                    return failed('boom') if gate_fails else self.paged(list(gate_all), 'check_runs', a[1], fail_page)
                return ok(json.dumps({'check_runs': [c for c in gate_all if c.get('newest')]}))
            raise AssertionError(a)
        self.q.run_gh = lambda token, a, which: gh(*a)   # gh and gh_write as they are: their refusal notes print
        self.q.update = lambda n, d: self.updated.append(n) or 0
        return run_quiet(self.q.run, dry)

    def test_a_cancelled_required_check_is_told_and_passed_over(self):
        code, out = self.sweep(self.checks(build='CANCELLED'))
        self.assertEqual((code, self.updated, len(self.posted)), (0, [2], 1), out)
        self.assertIn(f'required check build ended CANCELLED on {self.H1[:12]}', self.posted[0])
        self.assertIn('Re-run failed jobs', self.posted[0])
        self.assertNotIn('tool ready', self.posted[0])

    def test_a_rerun_tells_it_once_per_head_and_still_moves_on(self):
        self.sweep(self.checks(review_check='CANCELLED'))
        first = self.posted[0]
        self.sweep(self.checks(review_check='CANCELLED'), comments=[first])
        self.assertEqual((self.posted, self.updated), ([], [2]))
        self.assertNotIn('tool ready', first, 'a cancelled head check needs a re-run, not new lenses')

    def test_other_ended_states_count_too(self):   # check_state's rule: only an unfinished check is running
        for state in ('STARTUP_FAILURE', 'STALE', 'ACTION_REQUIRED'):
            with self.subTest(state=state):
                self.sweep(self.checks(test=state))
                self.assertEqual(self.updated, [2])
                self.assertIn(f'ended {state}', self.posted[0])
                self.assertIn('Re-run failed jobs', self.posted[0])

    def test_a_re_run_of_the_cancelled_check_holds_the_queue_again(self):   # the newest run counts: it is running
        rerun = self.checks(build='CANCELLED') + [{'__typename': 'CheckRun', 'workflowName': 'ci', 'name': 'build',
                                                   'status': 'QUEUED', 'conclusion': ''}]
        code, out = self.sweep(rerun)
        self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
        self.assertIn('#1 is up to date and waiting', out)

    def test_green_or_running_checks_still_hold_the_queue(self):
        for first in (self.checks(), self.checks(review_check='IN_PROGRESS')):
            with self.subTest(first=len(first)):
                code, out = self.sweep(first)
                self.assertEqual((code, self.updated, self.posted, self.asked), (0, [], [], []), out)

    def test_a_cancelled_check_waits_while_a_workflow_runs_on_the_head(self):   # r3 corr minor (:322)
        # cancel-in-progress: the newer run of the workflow is queued and has no job yet, so it is not in the rollup
        for kw in ({'runs': '[{"status": "queued", "workflowName": "ci"}]'}, {'runs_fail': True}):
            with self.subTest(**kw):
                code, out = self.sweep(self.checks(build='CANCELLED'), **kw)
                self.assertEqual((code, self.updated, self.posted, self.asked), (0, [], [], [self.H1]), out)
        self.assertIn('required check build ended CANCELLED, and which workflows still run', out)

    def test_a_head_no_check_ever_reported_on_is_told_once_its_workflows_ended(self):   # r3 corr minor (:328)
        # every job skipped itself or the workflow ended before any required job: it never merges, so it must not hold
        code, out = self.sweep([], runs='[{"status": "completed", "workflowName": "ci"}]')
        self.assertEqual((self.asked, self.updated, len(self.posted)), ([self.H1], [2], 1), out)
        self.assertIn('required check build never reported', self.posted[0])
        for kw in ({'runs': '[]'}, {'runs': '[{"status": "in_progress", "workflowName": "ci"}]'}, {'runs_fail': True}):
            with self.subTest(**kw):   # nothing ran yet, or still runs, or unknown: it may still get its checks
                code, out = self.sweep([], **kw)
                self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
        self.assertIn('is unknown: waiting', out)
        code, out = self.sweep([], runs='[]')
        self.assertIn('no check and no workflow run on its head yet: waiting', out)

    def test_a_required_check_that_never_reports_is_told_once_nothing_runs(self):
        code, out = self.sweep(self.checks(test=None), runs='[{"status": "completed", "workflowName": "ci"}]')
        self.assertEqual((self.asked, self.updated, len(self.posted)), ([self.H1], [2], 1), out)
        self.assertIn('required check test never reported', self.posted[0])

    def test_a_missing_gate_check_is_told_the_gate_posts_it(self):   # PR #85 corr note: the gate is queued
        # The head gate's runs belong to the default branch, so none lists on the head: while the gate waits (for an
        # earlier run on the head, or a runner) every workflow of the head has ended and the check is missing. Push
        # again is the wrong advice: the gate App posts it, and a dispatch starts it.
        self.q.cfg = config.parse(json.dumps({**CFG_RAW, 'head_check_app': 4242}))
        self.sweep(self.checks(review_check=None), runs='[{"status": "completed", "workflowName": "ci"}]')
        told = self.posted[0]
        self.assertIn('required check review-check not posted by the gate App yet', told)
        self.assertIn('dispatch the gate', told)
        self.assertNotIn('Push again', told)
        self.sweep(self.checks(test=None, review_check=None), runs='[{"status": "completed", "workflowName": "ci"}]')
        self.assertIn('required check test never reported', self.posted[0], 'a workflow check missing too: as before')

    QUEUE_ENV = {'GITHUB_WORKFLOW': 'pr-queue', 'GITHUB_RUN_ID': '500'}
    CI_ENDED = '[{"status": "completed", "workflowName": "ci", "updatedAt": "2026-12-24T03:15:08Z"}]'

    def test_a_missing_check_waits_for_a_later_run_of_the_queue_workflow(self):   # #2717
        # The check is posted by a job of the queue's own workflow from the default branch (a caller's gate job),
        # which lists on no head. This run started before the head's CI ended; the run the kick started after it waits
        # in the concurrency group: the check is missing, not "never reported".
        with unittest.mock.patch.dict(os.environ, self.QUEUE_ENV):
            for later in ([{'id': 500, 'status': 'in_progress'}, {'id': 501, 'status': 'pending'}], None):
                with self.subTest(later=later):
                    code, out = self.sweep(self.checks(test=None), runs=self.CI_ENDED, later=later)
                    self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
            self.assertIn('run 501 of this workflow started after', self.sweep(
                self.checks(test=None), runs=self.CI_ENDED, later=[{'id': 501, 'status': 'queued'}])[1])
            self.assertEqual(self.later_read, [f'repos/{REPO}/actions/workflows/9/runs?created=%3E%3D'
                                               '2026-12-24T03:15:08Z&per_page=100'])
            # Only this run (its jobs before the queue's had their chance), or a later run that ended (also cancelled
            # half-way) without posting it: never reported, told as before.
            for later in ([{'id': 500, 'status': 'in_progress'}], [{'id': 501, 'status': 'completed'}]):
                with self.subTest(later=later):
                    code, out = self.sweep(self.checks(test=None), runs=self.CI_ENDED, later=later)
                    self.assertEqual((self.updated, len(self.posted)), ([2], 1), out)
                    self.assertIn('required check test never reported', self.posted[0])

    def test_a_never_reported_notice_says_no_push_once_the_check_reports(self):   # #2717
        with unittest.mock.patch.dict(os.environ, self.QUEUE_ENV):
            self.sweep(self.checks(test=None), runs=self.CI_ENDED, later=[])
            notice = self.posted[0]
            self.sweep(self.checks(test=None), comments=[notice], runs=self.CI_ENDED, later=[])   # runs again
            self.assertEqual((self.posted, self.edited), ([], []))
            self.sweep(self.checks(), comments=[notice])   # a later run's gate job posted it
            self.assertEqual([e[0] for e in self.edited], [f'repos/{REPO}/issues/comments/701'])
            self.assertTrue(self.edited[0][1].startswith(f'body=pr_queue: required check test never reported on '
                                                         f'{self.H1[:12]},'), 'the mark stays: not told again')
            self.assertIn('no push is needed', self.edited[0][1])
            self.sweep(self.checks(), comments=[notice])
            self.assertEqual(self.edited, [], 'edited once')
            # the head moved before the check came: the record goes, nothing is edited
            self.sweep(self.checks(test=None), runs=self.CI_ENDED, later=[])
            self.sweep(self.checks(), head=self.H2)
            self.sweep(self.checks())
            self.assertEqual(self.edited, [])

    def test_a_check_that_never_reported_is_not_told_to_re_run(self):   # the source told it to re-run
        # A re-run repeats the jobs of the workflow files the head was built with: a check added to the workflows
        # after that never runs on a re-run. Only a push or a merge of the base runs the current workflows.
        self.sweep(self.checks(test=None), runs='[{"status": "completed", "workflowName": "ci"}]')
        told = self.posted[0]
        self.assertNotIn('Re-run failed jobs', told, 'a re-run cannot add a check its workflow files do not have')
        self.assertIn('A re-run cannot add it', told)
        self.assertIn('`tool push`', told)
        self.assertIn('merge main into it', told)

    def test_a_missing_check_waits_while_a_workflow_runs_or_when_runs_are_unknown(self):
        for kw in ({'runs': '[{"status": "in_progress", "workflowName": "ci"}]'}, {'runs_fail': True}, {'runs': 'x'}):
            with self.subTest(**kw):
                code, out = self.sweep(self.checks(test=None), **kw)
                self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
        self.assertIn('is unknown: waiting', out, 'an unknown answer is said, not treated as "nothing runs"')

    def test_a_dry_run_posts_nothing_and_says_what_it_skips(self):
        code, out = self.sweep(self.checks(build='CANCELLED'), dry=True)
        self.assertEqual((self.posted, self.updated), ([], [2]))
        self.assertIn('skip #1: up to date, but required check build ended CANCELLED', out)

    # Issue 1608: GitHub keeps a head BLOCKED on an older failed run of a required check although a newer run of the
    # same check on the same head passed (one that failed before an override was posted).
    OLD_RED = {'__typename': 'CheckRun', 'workflowName': 'ci', 'name': 'build', 'startedAt': '2026-11-10T01:00:00Z',
               'status': 'COMPLETED', 'conclusion': 'FAILURE',
               'detailsUrl': f'https://github.com/{REPO}/actions/runs/77/job/7701'}
    OLD_TEST = {**OLD_RED, 'name': 'test', 'detailsUrl': f'https://github.com/{REPO}/actions/runs/77/job/7702'}
    @staticmethod
    def job(jid, name, conclusion, run=77):   # a job of the Actions API, and the check run it is (same id)
        return {'id': jid, 'run_id': run, 'name': name, 'conclusion': conclusion,
                'check_run_url': f'https://api.github.com/repos/{REPO}/check-runs/{jid}'}

    ACTIONS = {'77': {'id': 77, 'head_sha': H1, 'repository': {'full_name': REPO}, 'status': 'completed',
                      'jobs': [job(7701, 'build', 'failure'), job(7702, 'test', 'failure'),
                               job(7703, 'lint', 'success')]}}
    RERUN_77 = [('77', '--failed', '--repo', REPO)]

    def test_an_older_failed_run_under_a_green_one_is_re_run_once_and_does_not_hold_the_queue(self):
        # Does an up-to-date PR that GitHub blocks on an older failed run stall the queue? (the old code: "waiting")
        code, out = self.sweep(self.checks() + [self.OLD_RED])
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], self.RERUN_77, 1), out)
        self.assertNotIn('#1 is up to date and waiting', out)
        self.assertIn(f'older failed Actions run 77 on {self.H1[:12]}', self.posted[0])
        self.assertIn('may keep it blocked', self.posted[0], 'the queue cannot tell this BLOCKED from another')
        self.assertIn('other merge requirements', self.posted[0])
        # Runs again, or ran again after a stop right after the re-run was asked for: the notice is the record, so
        # nothing is re-run twice for one head, and the queue still moves on.
        first = self.posted[0]
        code, out = self.sweep(self.checks() + [self.OLD_RED], comments=[first])
        self.assertEqual((code, self.updated, self.reruns, self.posted), (0, [2], [], []), out)
        # A new process (a restart, the same --state-file) and a PR with no notice yet at the same head (another PR,
        # or the notice deleted): is run 77 asked for again? Never: STATE.reruns keeps it, by repository and run id.
        self.q = make_queue(self.d)
        code, out = self.sweep(self.checks() + [self.OLD_RED])
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
        self.assertIn('the queue asked for it before', out)
        # The re-run passed (its latest attempt has new jobs, all green) and GitHub still says BLOCKED: is the PR told
        # a second time that there is "no Actions run to re-run"? No: that run is one the queue re-ran.
        rerun = {'77': {**self.ACTIONS['77'], 'jobs': [self.job(7801, 'build', 'success'),
                                                       self.job(7802, 'test', 'success')]}}
        code, out = self.sweep(self.checks() + [self.OLD_RED], comments=[first], actions=rerun)
        self.assertEqual((code, self.updated, self.reruns, self.posted), (0, [2], [], []), out)
        self.assertIn('already asked to re-run: not told again', out)

    # A plain-job head check that went red under the default branch's older config (its review mode then): its run
    # names that config's blob (CONFIG_NOTE), the queue's config is the default branch's now.
    OLD_CFG, NEW_CFG, NEWER_CFG = '0c' * 20, '1c' * 20, '2c' * 20
    HEAD_RED = {**OLD_RED, 'name': 'review-check', 'detailsUrl': f'https://github.com/{REPO}/actions/runs/88/job/8801'}
    HEAD_RUN = {'88': {'id': 88, 'head_sha': H1, 'repository': {'full_name': REPO}, 'status': 'completed',
                       'jobs': [job(8801, 'review-check', 'failure', 88), job(8802, 'build', 'success', 88)]}}
    RERUN_8801 = [('--job', '8801', '--repo', REPO)]

    def head_red(self, blob=NEW_CFG, note=OLD_CFG, job=8801, **kw):   # job: a re-run's job has a new id
        self.q.cfg = dataclasses.replace(self.q.cfg, blob=blob)
        notes = {str(job): [{'title': Q.CONFIG_NOTE, 'message': note}] if note else []}
        kw.setdefault('notes', notes)
        kw.setdefault('actions', {'88': {**self.HEAD_RUN['88'], 'jobs': [self.job(job, 'review-check', 'failure', 88),
                                                                          self.job(8802, 'build', 'success', 88)]}})
        red = {**self.HEAD_RED, 'detailsUrl': f'https://github.com/{REPO}/actions/runs/88/job/{job}'}
        return self.sweep(self.checks(review_check=None) + [red], **kw)

    def test_a_head_check_red_under_an_older_config_is_re_run_once_per_head_and_config(self):
        code, out = self.head_red()
        self.assertEqual((code, self.updated, self.reruns, self.posted), (0, [2], self.RERUN_8801, []), out)
        self.assertIn(f'failed under the config blob {self.OLD_CFG[:12]}, and the default branch\'s is '
                      f'{self.NEW_CFG[:12]} now', out)
        self.assertEqual(self.annotated, ['8801'], out)
        # It runs again (or ran again after a stop between the record and the request, or in a new process with the
        # same --state-file) and the head check is still the older config's: never a second request, never a loop;
        # the PR is told how to re-run it, once. Nothing more is read than the first time: the finished job's note
        # is in STATE.notes, the record is checked before the Actions API.
        for queue in (self.q, make_queue(self.d)):
            self.q = queue
            code, out = self.head_red(actions={})
            self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
            self.assertEqual(self.annotated, [], out)
            self.assertIn('the queue asked for this head and config before', out)
            self.assertIn('was judged under an older config', self.posted[0])
            self.assertIn('Re-run failed jobs', self.posted[0])
        # The re-run (a new job) judged it under today's config and it is red still: its own red, told as any red.
        code, out = self.head_red(note=self.NEW_CFG, job=8803)
        self.assertEqual((self.reruns, len(self.posted)), ([], 1), out)
        self.assertIn('Fix the cause and push', self.posted[0])
        # The default branch's config changed again: once more, for that config.
        code, out = self.head_red(blob=self.NEWER_CFG, note=self.NEW_CFG, job=8803)
        self.assertEqual((self.reruns, self.posted), ([('--job', '8803', '--repo', REPO)], []), out)
        with open(self.q.state + Q.RERUNS) as f:
            self.assertEqual(len(json.load(f)), 2)
        # The head is no open PR's head any more (merged, closed or pushed): its keys and its jobs' notes go, and
        # only those (another repository's key, an old_red run key stay).
        with open(self.q.state + Q.RERUNS) as f:
            kept = json.load(f) + ['other/repo#head-check ' + 'ab' * 20 + ' config ' + self.NEW_CFG, f'{REPO}#77']
        Q.write_text(self.q.state + Q.RERUNS, json.dumps(kept))
        self.H1 = 'a1' * 20

        def records():
            with open(self.q.state + Q.RERUNS) as f, open(self.q.state + Q.NOTES) as g:
                return json.load(f), json.load(g)
        # A dry run changes nothing. A full final page with no next cursor is complete and can prune.
        before = records()
        self.sweep(self.checks(), dry=True)
        self.assertEqual(records(), before)
        self.q.cfg = dataclasses.replace(self.q.cfg, list_limit=2)
        self.sweep(self.checks())
        self.assertEqual(records(), (sorted(kept[2:]), {}))

    def test_a_finished_job_is_without_its_note_for_good_only_when_a_later_run_finds_none_too(self):
        # GitHub may show a job completed before its annotations: one run that finds none (however often it looks)
        # never keeps that for good, so the note found by a later run still counts.
        for _ in range(2):
            code, out = self.head_red(note=None)
            self.assertEqual((self.annotated, self.reruns), (['8801'], []), out)
        self.q = make_queue(self.d)   # the next run
        code, out = self.head_red()
        self.assertEqual((self.annotated, self.reruns), (['8801'], self.RERUN_8801), out)
        # A job a later run finds without its note too is kept without one: never read again.
        for queue, reads in ((self.q, ['8805']), (make_queue(self.d), ['8805']), (make_queue(self.d), [])):
            self.q = queue
            code, out = self.head_red(note=None, job=8805)
            self.assertEqual((self.annotated, self.reruns), (reads, []), out)
        # The queue's own cache that does not parse starts again, written over; a file that is not the queue's
        # own (writable by others here) is neither used nor written.
        for mode, kept in ((0o600, False), (0o666, True)):
            with self.subTest(mode=oct(mode)):
                self.q = make_queue(self.d)
                with open(self.q.state + Q.NOTES, 'w') as f:
                    f.write('{"half": ')
                os.chmod(self.q.state + Q.NOTES, mode)
                code, out = self.head_red(note=self.NEW_CFG, job=8804)
                self.assertEqual(self.annotated, ['8804'], out)
                with open(self.q.state + Q.NOTES) as f:
                    text = f.read()
                self.assertEqual(text == '{"half": ', kept, text)
                if not kept:
                    # and the head's mark: its head check was judged under the queue's config (rejudge reads no more)
                    self.assertEqual(json.loads(text), {f'{REPO.lower()} job 8804 {Q.CONFIG_NOTE}': self.NEW_CFG,
                                                        f'{REPO.lower()} judged {self.H1}': self.NEW_CFG})

    def test_a_head_check_red_is_re_run_only_when_all_of_it_is_known(self):
        # Green, another red, no note (a head check from before CONFIG_NOTE: its re-run runs that release again), a
        # note GitHub does not give, the same config, the gate App's check, a moved head, a run the Actions API does
        # not vouch for, a dry run: nothing is re-run and nothing is recorded.
        green = self.checks()
        cases = {'green': dict(first=green), 'another red': dict(first=self.checks(build='FAILURE',
                                                                                   review_check=None) + [self.HEAD_RED]),
                 'no note': dict(note=None), 'notes not read': dict(notes={}), 'same config': dict(note=self.NEW_CFG),
                 'the queue knows no blob': dict(blob=''), 'gate App': dict(app=True), 'moved': dict(moved=True),
                 'a run still going': dict(actions={'88': {**self.HEAD_RUN['88'], 'status': 'in_progress'}}),
                 'dry': dict(dry=True)}
        for name, kw in cases.items():
            with self.subTest(name):
                self.d = tempfile.mkdtemp(prefix='pr-queue-stuck-')   # no case sees another's records
                self.addCleanup(shutil.rmtree, self.d, True)
                self.q = make_queue(self.d, dataclasses.replace(CFG, head_check_app=9) if kw.pop('app', 0) else CFG)
                if 'first' in kw:
                    self.q.cfg = dataclasses.replace(self.q.cfg, blob=self.NEW_CFG)
                    code, out = self.sweep(kw.pop('first'), actions=self.HEAD_RUN, notes={}, **kw)
                else:
                    code, out = self.head_red(**kw)
                self.assertEqual((code, self.reruns), (0, []), out)
                self.assertFalse(os.path.exists(self.q.state + Q.RERUNS), out)
                if name == 'dry':
                    self.assertIn('a real run judges it again once: job 8801', out)
                    self.assertFalse(os.path.exists(self.q.state + Q.NOTES), out)
        # A record that cannot be read, or a request GitHub refuses: nothing more is asked, and the PR is told.
        os.makedirs(os.path.dirname(self.q.state), exist_ok=True)
        with open(self.q.state + Q.RERUNS, 'w') as f:
            f.write('{"not": "a list"}')
        code, out = self.head_red()
        self.assertEqual((self.reruns, len(self.posted)), ([], 1), out)
        self.assertIn('was judged under an older config', self.posted[0])
        os.remove(self.q.state + Q.RERUNS)
        # A record that cannot be written (a full disk): nothing is asked, and the PR is told.
        with unittest.mock.patch.object(Q, 'write_text', side_effect=OSError('No space left on device')):
            code, out = self.head_red()
        self.assertEqual((self.reruns, len(self.posted)), ([], 1), out)
        self.assertIn('was judged under an older config', self.posted[0])
        self.assertFalse(os.path.exists(self.q.state + Q.RERUNS), out)
        code, out = self.head_red(rerun_fail=True)
        self.assertEqual((self.reruns, len(self.posted)), (self.RERUN_8801, 1), out)
        code, out = self.head_red()
        self.assertEqual(self.reruns, [], out)

    # README.md, "Config changes" (follow-up of #2183): every armed head is judged again once per config, green too
    # (A7: a head judged by a looser config must not merge on that judgement) and in gate App mode (B4).
    def head_green(self, blob=NEW_CFG, note=OLD_CFG, job=8801, **kw):
        self.q.cfg = dataclasses.replace(self.q.cfg, blob=blob)
        kw.setdefault('notes', {str(job): [{'title': Q.CONFIG_NOTE, 'message': note}] if note else []})
        kw.setdefault('actions', {'88': {**self.HEAD_RUN['88'], 'jobs': [self.job(job, 'review-check', 'success', 88),
                                                                          self.job(8802, 'build', 'success', 88)]}})
        green = {**self.HEAD_RED, 'conclusion': 'SUCCESS',
                 'detailsUrl': f'https://github.com/{REPO}/actions/runs/88/job/{job}'}
        return self.sweep(self.checks(review_check=None) + [green], **kw)

    def test_a_head_check_green_under_an_older_config_is_judged_again_once_per_head_and_config(self):
        code, out = self.head_green()
        self.assertEqual((code, self.reruns, self.posted), (0, self.RERUN_8801, []), out)
        self.assertIn(f'passed under the config blob {self.OLD_CFG[:12]}', out)
        # Again, and in a new process (the same --state-file): never a second request; the PR is told how, once.
        for queue in (self.q, make_queue(self.d)):
            self.q = queue
            code, out = self.head_green(actions={})
            self.assertEqual((self.reruns, len(self.posted)), ([], 1), out)
            self.assertIn('was judged under an older config', self.posted[0])
            self.assertIn('auto-merge', self.posted[0])
        # The re-run passed under today's config: nothing more, and the head is marked, so a later run reads no note
        # for it at all while the config stays (a job of the head with no cached note: not read).
        code, out = self.head_green(note=self.NEW_CFG, job=8803)
        self.assertEqual((self.reruns, self.posted, self.annotated), ([], [], ['8803']), out)
        code, out = self.head_green(note=None, job=8806, notes={})
        self.assertEqual((self.reruns, self.posted, self.annotated), ([], [], []), out)
        # A new config: once more, for it (the mark is for the old blob only).
        code, out = self.head_green(blob=self.NEWER_CFG, note=self.NEW_CFG, job=8803)
        self.assertEqual(self.reruns, [('--job', '8803', '--repo', REPO)], out)

    def test_a_green_is_judged_again_only_when_all_of_it_is_known(self):
        # Another red (a push re-judges it), the same config, no note (an older release), a run still going (a job
        # of a running run cannot be re-run: it waits, untold), a moved head, a dry run: nothing asked or recorded.
        cases = {'another red': dict(first_red='build'), 'same config': dict(note=self.NEW_CFG), 'no note': dict(note=None),
                 'running': dict(actions={'88': {**self.HEAD_RUN['88'], 'status': 'in_progress'}}),
                 'moved': dict(moved=True), 'dry': dict(dry=True)}
        for name, kw in cases.items():
            with self.subTest(name):
                self.d = tempfile.mkdtemp(prefix='pr-queue-stuck-')
                self.addCleanup(shutil.rmtree, self.d, True)
                self.q = make_queue(self.d)
                if kw.pop('first_red', None):
                    self.q.cfg = dataclasses.replace(self.q.cfg, blob=self.NEW_CFG)
                    green = {**self.HEAD_RED, 'conclusion': 'SUCCESS'}
                    code, out = self.sweep(self.checks(build='FAILURE', review_check=None) + [green],
                                           actions=self.HEAD_RUN, notes={'8801': [{'title': Q.CONFIG_NOTE,
                                                                                   'message': self.OLD_CFG}]})
                else:
                    code, out = self.head_green(**kw)
                self.assertEqual((code, self.reruns), (0, []), out)
                self.assertFalse(os.path.exists(self.q.state + Q.RERUNS), out)
                self.assertNotIn('older config', ''.join(self.posted), out)

    def test_a_config_that_flaps_judges_a_head_at_most_once_per_config(self):
        a, b = self.OLD_CFG, self.NEW_CFG
        self.head_green(blob=b, note=a)
        self.assertEqual(self.reruns, self.RERUN_8801)
        self.head_green(blob=a, note=b, job=8803)
        self.assertEqual(self.reruns, [('--job', '8803', '--repo', REPO)])
        for _ in range(3):   # back to b, again and again: b's key is there, so only a notice, never a request
            code, out = self.head_green(blob=b, note=a, job=8805)
            self.assertEqual(self.reruns, [], out)
        with open(self.q.state + Q.RERUNS) as f:
            self.assertEqual(len(json.load(f)), 2)

    def test_a_stop_between_the_record_and_the_request_never_asks_again(self):
        # The key is written before the request: a run killed right after it leaves no request, and the next run
        # tells the PR the way out instead of asking (the record says it asked).
        real = self.q.gh_write
        def die(*a):
            if a[:2] == ('run', 'rerun'):
                raise Killed()
            return real(*a)
        self.q.gh_write = die
        with self.assertRaises(Killed):
            self.head_green()
        self.q = make_queue(self.d)
        code, out = self.head_green()
        self.assertEqual((self.reruns, len(self.posted)), ([], 1), out)
        self.assertIn('the queue asked for this head and config before', out)

    def test_an_old_or_empty_record_asks_nothing_it_cannot_prove(self):
        # No STATE.reruns yet: an empty record (asks). A record that is not the queue's: nothing asked, told. A NOTES
        # cache that is missing or does not parse: the note is read from GitHub, never guessed.
        code, out = self.head_green()
        self.assertEqual(self.reruns, self.RERUN_8801, out)
        Q.write_text(self.q.state + Q.RERUNS, '{"not": "a list"}')
        Q.write_text(self.q.state + Q.NOTES, '{"half": ')
        code, out = self.head_green(blob=self.NEWER_CFG, note=self.NEW_CFG, job=8803)
        self.assertEqual((self.reruns, self.annotated, len(self.posted)), ([], ['8803'], 1), out)
        # A forged mark is only ever the queue's own file (read_own): one writable by others is not used.
        os.remove(self.q.state + Q.RERUNS)
        Q.write_text(self.q.state + Q.NOTES, json.dumps({f'{REPO.lower()} judged {self.H1}': self.NEWER_CFG}))
        os.chmod(self.q.state + Q.NOTES, 0o666)
        code, out = self.head_green(blob=self.NEWER_CFG, note=self.NEW_CFG, job=8803)
        self.assertEqual(self.reruns, [('--job', '8803', '--repo', REPO)], out)

    GATE_CFG = dataclasses.replace(CFG, head_check_app=9, head_check_dispatch='head-gate.yml')

    def gate_run(self, conclusion, blob):
        return {'name': 'review-check', 'app': {'id': 9}, 'status': 'completed', 'conclusion': conclusion,
                'started_at': '2026-11-12T01:00:00Z', 'newest': True, 'external_id': blob,
                'details_url': f'https://github.com/{REPO}/actions/runs/99'}

    def test_the_gate_judges_a_head_again_once_per_config_red_or_green(self):
        # B4: in gate App mode a red (and a green: A7) under an older config is judged again by dispatching the
        # gate's caller with the PR's number, once per head and config. The gate's record is its check run's
        # external_id: only the App writes it.
        for conclusion in ('failure', 'success'):
            with self.subTest(conclusion):
                self.d = tempfile.mkdtemp(prefix='pr-queue-stuck-')
                self.addCleanup(shutil.rmtree, self.d, True)
                self.q = make_queue(self.d, dataclasses.replace(self.GATE_CFG, blob=self.NEW_CFG))
                old = [self.gate_run(conclusion, self.OLD_CFG)]
                code, out = self.sweep(self.checks(), gate_all=old)
                # #2 too, but its view here shows #1's head (moved): never asked for a head it may no longer have
                want = [('head-gate.yml', '--repo', REPO, '-f', 'pr=1')]
                self.assertEqual((code, self.dispatched, self.reruns), (0, want, []), out)
                self.assertEqual(self.posted, [], out)
                for queue in (self.q, make_queue(self.d, self.q.cfg)):
                    self.q = queue
                    code, out = self.sweep(self.checks(), gate_all=old)
                    self.assertEqual(self.dispatched, [], out)
                    if conclusion == 'failure':   # #1 is told how (the gate is dispatched by hand), not as any red
                        self.assertIn('was judged under an older config', self.posted[0])
                        self.assertIn('dispatch the head gate', self.posted[0])
                # Judged under today's config: nothing more, and after one read neither head is read again by this
                # pass (only #1 is, by the sweep itself: it holds the queue; #2 behind it is never read).
                new = [self.gate_run(conclusion, self.NEW_CFG)]
                self.sweep(self.checks(), gate_all=new)
                self.assertEqual(self.dispatched, [])
                code, out = self.sweep(self.checks(), gate_all=new)
                self.assertEqual(self.dispatched, [], out)
                if conclusion == 'success':
                    self.assertNotIn(self.H2, self.gate_read, out)

    def test_the_gate_is_judged_again_only_when_it_can_be(self):
        # A gate run of a release before the record (no external_id), one whose record is no blob id, a gate with
        # no head_check_dispatch (told: dispatch it by hand), a dispatch GitHub refuses (told, never asked again).
        for name, cfg, run, told in (
                ('no record', self.GATE_CFG, self.gate_run('success', None), False),
                ('not a blob id', self.GATE_CFG, self.gate_run('success', 'x' * 40), False),
                ('no dispatch', dataclasses.replace(CFG, head_check_app=9), self.gate_run('failure', self.OLD_CFG), True)):
            with self.subTest(name):
                self.d = tempfile.mkdtemp(prefix='pr-queue-stuck-')
                self.addCleanup(shutil.rmtree, self.d, True)
                self.q = make_queue(self.d, dataclasses.replace(cfg, blob=self.NEW_CFG))
                code, out = self.sweep(self.checks(), gate_all=[run])
                self.assertEqual((code, self.dispatched), (0, []), out)
                self.assertEqual(any('older config' in x for x in self.posted), told, out)
                self.assertFalse(os.path.exists(self.q.state + Q.RERUNS), out)
        self.q = make_queue(self.d, dataclasses.replace(self.GATE_CFG, blob=self.NEW_CFG))
        code, out = self.sweep(self.checks(), gate_all=[self.gate_run('failure', self.OLD_CFG)], rerun_fail=True)
        self.assertEqual(len(self.dispatched), 1, out)
        code, out = self.sweep(self.checks(), gate_all=[self.gate_run('failure', self.OLD_CFG)])
        self.assertEqual(self.dispatched, [], out)

    def test_two_failed_required_jobs_of_one_run_ask_one_re_run(self):
        # Two required checks failed in one old workflow run: is that run re-run once (one request, one notice), and
        # is it still once after a stop half-way (one check's record posted, the other not)?
        rollup = self.checks() + [self.OLD_RED, self.OLD_TEST]
        code, out = self.sweep(rollup)
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], self.RERUN_77, 1), out)
        self.assertIn('build, test', self.posted[0])
        first = self.posted[0]
        code, out = self.sweep(self.checks() + [self.OLD_TEST], comments=[first])
        self.assertEqual((self.updated, self.reruns, self.posted), ([2], [], []), out)

    def test_a_run_id_is_re_run_only_when_the_actions_api_shows_it_is_this_heads_failed_run(self):
        # A check's detailsUrl is its poster's choice: is a run re-run whose id only a URL names (another repository,
        # another host), or that Actions shows on another head, in another repository, without that failed job, still
        # running, or gone? Each is told (notice only) and passed over, and nothing is re-run.
        run = self.ACTIONS['77']
        cases = {
            'other repository': ({**self.OLD_RED, 'detailsUrl': 'https://github.com/someone-else/other/actions/runs/77'},
                                 None),
            'other host': ({**self.OLD_RED, 'detailsUrl': f'https://example.invalid/{REPO}/actions/runs/77'}, None),
            'no Actions run': ({**self.OLD_RED, 'detailsUrl': None}, None),
            'other head': (self.OLD_RED, {'77': {**run, 'head_sha': self.H2}}),
            'run of another repository': (self.OLD_RED, {'77': {**run, 'repository': {'full_name': 'someone/else'}}}),
            'no failed job of that check': (self.OLD_RED, {'77': {**run, 'jobs': [{'name': 'build',
                                                                                   'conclusion': 'success'}]}}),
            'still running': (self.OLD_RED, {'77': {**run, 'status': 'in_progress'}}),
            'run gone': (self.OLD_RED, {}),
            # The run's failed job of that name is another check run than the one in the rollup (a second job of
            # that name), or the link names no job: which job made the check is not proven, so notice only.
            'a same-name failed job that is not this check run': (self.OLD_RED, {'77': {**run, 'jobs': [
                self.job(7801, 'build', 'failure'), self.job(7701, 'build', 'success')]}}),
            'a link to the run, not to a job': ({**self.OLD_RED, 'detailsUrl': f'https://github.com/{REPO}/actions/runs/77'},
                                                None),
            # More than one page of jobs: the gate's failed job on page 2 forbids the re-run; a page that fails, or a
            # list shorter than its count, is not known.
            'a failed gate job on the second page': (self.OLD_RED, {'77': {**run, 'jobs': [
                self.job(7701, 'build', 'failure')] + [self.job(9000 + i, f'shard {i}', 'success') for i in range(100)]
                + [self.job(7799, 'review-check', 'failure')]}}),
            'the second page of jobs fails': (self.OLD_RED, {'77': {**run, 'jobs': run['jobs'] + [
                self.job(9000 + i, f'shard {i}', 'success') for i in range(100)]}}, 2),
        }
        for case, (red, actions, *fail_page) in cases.items():
            with self.subTest(case=case):
                code, out = self.sweep(self.checks() + [red], actions=actions, fail_page=(fail_page or [None])[0])
                self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
                self.assertIn(f'required check build has an older failed run on {self.H1[:12]}', self.posted[0])
                self.assertIn('re-run it by hand', self.posted[0])

    def test_an_older_failed_head_check_that_is_a_plain_actions_job_is_told_to_re_run_it(self):
        # #1709: a head check with no gate App is a job like any other. Is its reader told that the gate refuses a
        # re-run? Both runs as GitHub's rollup lists them (gh pr view --json statusCheckRollup on a real head).
        old = {**self.OLD_RED, 'name': 'review-check', 'workflowName': 'head check',
               'completedAt': '2026-11-10T01:00:08Z'}
        acts = {'77': {**self.ACTIONS['77'], 'jobs': [self.job(7701, 'review-check', 'failure')]}}
        code, out = self.sweep([old] + self.checks(), actions=acts)
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
        self.assertIn('re-run it by hand (Actions, "Re-run failed jobs"', self.posted[0])
        self.assertNotIn('gate', self.posted[0])

    def test_an_older_failed_commit_status_is_told_to_run_its_job_and_its_page_is_never_a_lens_field(self):
        # The rollup holds one status per context, the newest (with startedAt), so an older failed one shows beside a
        # newer green check run of its name. Is it told to re-run a workflow it has none of? Does a page that reads as
        # a lens field get into the queue's comment, where the lens reader would count it as a broken report?
        page = 'https://ci.example.invalid/build/9?a=1&b=2'
        bad = ['https://ci.example.invalid/?lens=code&read=' + self.H1, page + '\n', 'http://ci.example.invalid/9']
        for url in [page, *bad]:
            with self.subTest(url=url):
                status = {'__typename': 'StatusContext', 'context': 'build', 'state': 'FAILURE',
                          'startedAt': '2026-11-10T01:00:00Z', 'targetUrl': url}
                code, out = self.sweep(self.checks() + [status])
                self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
                links = f' (the failed status links {page})' if url == page else ''
                self.assertIn(f'there is nothing to re-run: run the job that posts it again on this head{links}, or '
                              'push', self.posted[0])
                self.assertNotIn('Actions, "Re-run', self.posted[0])

    def test_a_head_that_moves_before_the_re_run_asks_nothing(self):
        # The head moved after the notice was posted: is the old head's run still re-run?
        code, out = self.sweep(self.checks() + [self.OLD_RED], moved='a3' * 20)
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
        self.assertIn('head moved', out)

    def test_a_refused_re_run_is_said_once_and_names_the_actions_permission(self):
        # The token may not re-run (no actions: write): is that said, with the permission, and not tried again?
        code, out = self.sweep(self.checks() + [self.OLD_RED], rerun_fail=True)
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], self.RERUN_77, 1), out)
        self.assertIn('re-run of run 77 refused, not tried again', out)
        self.assertIn('actions: write', out)

    def test_an_older_failed_gate_run_is_told_and_never_re_run(self):
        # The head gate App's newest run passed and an older one failed: gate_rollup keeps only the newest, so does the
        # queue still stall on it? It is told (no Actions re-run: the gate refuses those) and passed over. An unknown
        # gate history decides nothing: it holds as before.
        self.q.cfg = config.parse(json.dumps({**CFG_RAW, 'head_check_app': 4242}))
        app = {'id': 4242}
        gate = [{'name': 'review-check', 'app': app, 'status': 'completed', 'conclusion': 'failure',
                 'started_at': '2026-11-10T01:00:00Z', 'details_url': f'https://github.com/{REPO}/actions/runs/77'},
                {'name': 'review-check', 'app': app, 'status': 'completed', 'conclusion': 'success',
                 'started_at': '2026-11-11T01:00:00Z', 'newest': True}]
        rollup = self.checks(review_check=None)
        code, out = self.sweep(rollup, gate_all=gate)
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
        self.assertIn(f'required check review-check has an older failed run on {self.H1[:12]}', self.posted[0])
        self.assertIn('push', self.posted[0])
        code, out = self.sweep(rollup, gate_all=[gate[1]])   # no older failure: held as before
        self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
        code, out = self.sweep(rollup, gate_all=gate, gate_fails=True)
        self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
        self.assertIn('the PR holds the queue as before', out)
        # The older failure on the second page of the App's history: found. A second page that fails: held as before.
        many = [{**gate[1], 'newest': False} for _ in range(100)] + gate
        code, out = self.sweep(rollup, gate_all=many)
        self.assertEqual((code, self.updated, self.reruns, len(self.posted)), (0, [2], [], 1), out)
        code, out = self.sweep(rollup, gate_all=many, fail_page=2)
        self.assertEqual((code, self.updated, self.posted), (0, [], []), out)
        self.assertIn('the PR holds the queue as before', out)

    def test_an_older_failed_run_with_a_dry_run_says_it_and_does_nothing(self):
        code, out = self.sweep(self.checks() + [self.OLD_RED], dry=True)
        self.assertEqual((self.updated, self.reruns, self.posted), ([2], [], []), out)

    def test_only_a_blocked_head_whose_newest_runs_all_passed_counts_as_held_by_an_older_red(self):
        # A newest red is still red (its author fixes it), nothing re-runs it; an older red while another check runs,
        # or while GitHub does not say BLOCKED, is no stall: the PR holds the queue as before.
        newest_red = {**self.OLD_RED, 'startedAt': '2026-11-12T01:00:00Z'}
        code, out = self.sweep(self.checks() + [newest_red])
        self.assertEqual((self.updated, self.reruns, len(self.posted)), ([2], [], 1), out)
        self.assertIn('required check build is red', self.posted[0])
        code, out = self.sweep(self.checks(test='IN_PROGRESS') + [self.OLD_RED])
        self.assertEqual((self.updated, self.reruns, self.posted), ([], [], []), out)
        self.assertIn('#1 is up to date and waiting', out)



class UnknownMergeState(unittest.TestCase):
    """GitHub shows UNKNOWN for a few seconds after a push to the base, when the push's queue run starts: the older PR
    is listed again until its state is known, so a younger one is not updated ahead of it (r3 corr minor, :518)."""
    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-unknown-')
        self.addCleanup(shutil.rmtree, d, True)
        self.sleeps = []
        self.q = make_queue(d, sleeps=self.sleeps)

    def sweep(self, unknown_lists):
        self.updated, lists = [], []

        def gh(*a):
            if listing(a):
                lists.append(1)
                first = 'UNKNOWN' if len(lists) <= unknown_lists else 'BEHIND'
                return open_page([Main.listed(1, first), Main.listed(2)])
            raise AssertionError(a)
        self.q.gh = self.q.gh_write = gh
        self.q.update = lambda n, d: self.updated.append(n) or 0
        return run_quiet(self.q.run, False)

    def test_an_older_pr_in_unknown_state_is_listed_again_before_a_younger_one_moves(self):
        code, out = self.sweep(unknown_lists=2)
        self.assertEqual((code, self.updated, self.sleeps), (0, [1], [CFG.poll_seconds] * 2), out)
        self.assertIn('#1: merge state UNKNOWN', out)

    def test_a_poll_cannot_hide_a_failed_page_or_prune_after_it(self):
        pages = iter([open_page([Main.listed(1, 'UNKNOWN')], 2, 'next'), failed(), open_page([Main.listed(1)])])
        self.q.gh = lambda *a: next(pages)
        self.q.prune_records = self.fail
        updated = []
        self.q.update = lambda n, dry: updated.append(n) or 0
        code, out = run_quiet(self.q.run, False)
        self.assertEqual((code, updated, self.sleeps), (1, [1], [CFG.poll_seconds]), out)

    def test_an_unknown_state_that_stays_is_passed_over_after_wait_seconds(self):
        tries = CFG.wait_seconds // CFG.poll_seconds
        code, out = self.sweep(unknown_lists=tries + 5)
        self.assertEqual((code, self.updated, len(self.sleeps)), (0, [2], tries), out)
        self.assertIn('skip #1: merge state UNKNOWN', out)


class RedChecksWithTheBaseRule(RedChecks):
    """Every RedChecks case again with update_when_base_was_red on: a red whose run names no tested base (its job has
    no tested-base step) is the PR's own, as with the rule off."""
    def setUp(self):
        super().setUp()
        self.q.cfg = config.parse(json.dumps({**CFG_RAW, 'update_when_base_was_red': True}))


class RedOnOldBase(unittest.TestCase):
    """update_when_base_was_red: a BEHIND PR red only because the base commit its run merged with was red is updated; a
    red of its own, or a base that proves nothing (cancelled, stale, skipped, running), still skips it. The base comes
    from the run (each job's tested-base annotation), never from clocks: jobs start late, and a re-run tests its old
    merge again. The source project's draft fix, ported (README.md, "Where the rules come from").
    main: M0 (build green) -> M1 (build FAILURE) -> M2 (green again, the tip)."""
    H, H2 = 'a7' * 20, 'b8' * 20
    M0, M1, M2 = 'e0' * 20, 'e1' * 20, 'e2' * 20
    RUN, RERUN = '2026-11-07T22:30:00Z', '2026-11-08T02:20:00Z'

    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-base-red-')
        self.addCleanup(shutil.rmtree, d, True)
        self.q = make_queue(d, config.parse(json.dumps({**CFG_RAW, 'update_when_base_was_red': True})))

    def main_of(self, m1='FAILURE', tip='SUCCESS', check='build', other=None):
        """{sha: {check: conclusion}} of main's commits; M2 is the tip."""
        return {self.M0: {check: 'SUCCESS', **(other or {})}, self.M1: {check: m1, **(other or {})},
                self.M2: {check: tip, **(other or {})}}

    def sweep(self, prs, main, state='BEHIND', dry=False, notes_fail=False, main_fails=False, more=False, comments=()):
        """prs: [(number, head, {name: [(startedAt, conclusion, tested base or None), ...]})]; main: main_of()."""
        self.posted, self.updated, self.tip_reads, self.api = [], [], 0, 0
        notes, listed = {}, []
        for n, head, runs in prs:
            rollup = []
            for name, rs in runs.items():
                for t, c, base in rs:
                    job = str(1000 + len(notes))
                    notes[job] = [{'title': Q.TESTED_BASE, 'message': base}] if base else []
                    rollup.append({'__typename': 'CheckRun', 'workflowName': 'ci', 'name': name, 'startedAt': t,
                                   'conclusion': c, 'detailsUrl': f'https://github.com/{REPO}/actions/runs/9/job/{job}'})
            listed.append({'number': n, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1},
                           'mergeStateStatus': state, 'createdAt': f'2026-11-07T00:00:0{n}Z', 'statusCheckRollup': rollup,
                           'headRefOid': head, 'baseRefName': 'main'})
        heads = {n: head for n, head, _ in prs}

        def gh(*a):
            if listing(a):
                return open_page(listed)
            if a[:2] == ('pr', 'view'):
                return ok(json.dumps({'headRefOid': heads[int(a[2])], 'comments': [own(c) for c in comments]}))
            if a[:2] == ('pr', 'comment'):
                self.posted.append(a[-1])
                return ok()
            self.api += a[0] == 'api'
            if a[0] == 'api' and a[1].endswith('/annotations?per_page=100'):
                return failed() if notes_fail else ok(json.dumps(notes[a[1].split('/')[-2]]))
            if a[:2] == ('api', 'graphql'):
                if main_fails:
                    return failed()
                expr = next(x[5:] for x in a if x.startswith('expr='))
                sha = self.M2 if expr == 'refs/heads/main' else expr
                self.tip_reads += expr == 'refs/heads/main'
                if sha not in main:
                    return ok(json.dumps({'data': {'repository': {'object': None}}}))
                nodes = [{'__typename': 'CheckRun', 'name': k, 'status': 'COMPLETED' if c else 'IN_PROGRESS',
                          'conclusion': c, 'startedAt': self.RUN, 'checkSuite': {'workflowRun': {'workflow': {'name': 'ci'}}}}
                         for k, c in main[sha].items()]
                return ok(json.dumps({'data': {'repository': {'object': {'oid': sha, 'statusCheckRollup': {
                    'contexts': {'pageInfo': {'hasNextPage': more}, 'nodes': nodes}}}}}}))
            raise AssertionError(a)
        self.q.gh = self.q.gh_write = gh
        self.q.update = lambda n, d: self.updated.append((n, d)) or 0
        return run_quiet(self.q.run, dry)

    def one(self, runs, main=None, **kw):
        return self.sweep([(7, self.H, runs)], main or self.main_of(), **kw)

    def test_a_red_from_a_red_base_that_is_green_now_is_updated(self):   # the issue
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)], 'test': [(self.RUN, 'SUCCESS', self.M1)]})
        self.assertEqual((code, self.updated, self.posted), (0, [(7, False)], []), out)
        self.assertIn('required check build failed on a main commit where it failed too, and it is green on main now',
                      out)

    def test_off_by_default_the_red_is_the_prs_own_and_nothing_more_is_read(self):   # a project without the notes
        self.q.cfg = CFG
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]})
        self.assertEqual((code, self.updated, len(self.posted), self.api), (0, [], 1, 0), out)
        self.assertIn('Fix the cause and push', self.posted[0])

    def test_a_job_that_started_late_is_judged_by_the_base_it_tested_not_its_clock(self):
        # its jobs queued for hours: it started after M2 went green, but its merge was made on M1
        code, out = self.one({'build': [(self.RERUN, 'FAILURE', self.M1)]})
        self.assertEqual((self.updated, self.posted), ([(7, False)], []), out)
        # the other way round: it started while M1 was the tip, but its merge was made on the green M0 before
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M0)]})
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn(f'build was not red on the main commit {self.M0[:12]} its run tested (ok)', out)

    def test_a_re_run_of_the_old_merge_must_be_updated(self):   # a re-run tests the old red base again
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1), (self.RERUN, 'FAILURE', self.M1)]})
        self.assertEqual((self.updated, self.posted), ([(7, False)], []), out)

    def test_a_cancelled_re_run_after_the_red_names_no_base_the_red_does(self):   # issue 924, item 1
        # the red still stands (nothing passed since), and its own run tested the red M1: the cancelled re-run never
        # reached its tested-base step, so it has no note, and must not turn an old main's red into the PR's own
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1), (self.RERUN, 'CANCELLED', None)]})
        self.assertEqual((self.updated, self.posted), ([(7, False)], []), out)
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M0), (self.RERUN, 'CANCELLED', self.M1)]})
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)   # the red's base was green: its own
        self.assertIn(f'build was not red on the main commit {self.M0[:12]} its run tested (ok)', out)

    def test_its_red_after_the_update_is_its_own_and_is_told_no_loop(self):   # a real new merge head
        # the update made head H2; its run merged H2 with the green M2 and still failed: its own red, told once
        code, out = self.sweep([(7, self.H2, {'build': [(self.RERUN, 'FAILURE', self.M2)]})], self.main_of())
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn(f'build was not red on the main commit {self.M2[:12]} its run tested (ok)', out)
        self.assertIn(f'required check build is red on {self.H2[:12]}', self.posted[0])
        self.assertIn('Fix the cause and push', self.posted[0])

    def test_a_base_check_that_proves_nothing_is_not_base_was_red(self):
        for m1, said in (('CANCELLED', 'CANCELLED'), ('STALE', 'STALE'), ('STARTUP_FAILURE', 'STARTUP_FAILURE'),
                         ('TIMED_OUT', 'TIMED_OUT'), ('SKIPPED', 'ok'), (None, 'running')):
            with self.subTest(main=m1):
                code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, self.main_of(m1=m1))
                self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
                self.assertIn(f'its run tested ({said})', out)
                self.assertIn('Fix the cause and push', self.posted[0])
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, self.main_of(check='test'))
        self.assertEqual(self.updated, [], out)
        self.assertIn('(not reported)', out)

    def test_a_base_still_red_waits_and_says_the_base_is_the_reason(self):   # not "fix and push"
        for tip, said in (('FAILURE', 'FAILURE'), ('CANCELLED', 'CANCELLED'), (None, 'running')):
            with self.subTest(tip=tip):
                code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, self.main_of(tip=tip))
                self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
                self.assertIn(f'is not green on main now ({said})', out)
                self.assertIn(f'required check build failed as on main on {self.H[:12]}', self.posted[0])
                self.assertIn('not this PR', self.posted[0])
                self.assertIn('updates it by itself once build is green on main', self.posted[0])
                self.assertNotIn('Fix the cause and push', self.posted[0])
        told = self.posted[0]
        self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, self.main_of(tip='FAILURE'), comments=[told])
        self.assertEqual(self.posted, [], 'told once per head')

    def test_every_red_check_must_come_from_the_base(self):   # one red of its own keeps it skipped
        runs = {'build': [(self.RUN, 'FAILURE', self.M1)], 'test': [(self.RUN, 'FAILURE', self.M1)]}
        code, out = self.one(runs, self.main_of(other={'test': 'SUCCESS'}))
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn(f'test was not red on the main commit {self.M1[:12]} its run tested (ok)', out)

    def test_a_red_of_its_own_beside_a_base_still_red_is_its_authors(self):   # r3 major: never "not this PR's fault"
        main = {k: {**v, 'test': 'SUCCESS'} for k, v in self.main_of(tip='FAILURE').items()}
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)], 'test': [(self.RUN, 'FAILURE', self.M1)]}, main)
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn(f'test was not red on the main commit {self.M1[:12]} its run tested (ok)', out)
        self.assertNotIn('not this PR', self.posted[0])
        self.assertIn('Fix the cause and push', self.posted[0])

    def test_the_notice_names_the_prs_own_red_beside_a_base_red_that_sorts_first(self):   # r4 corr minor (:737)
        main = {k: {**v, 'test': 'SUCCESS'} for k, v in self.main_of(tip='FAILURE').items()}   # build: the base's
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)], 'test': [(self.RUN, 'FAILURE', self.M1)]}, main)
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn(f'required check test is red on {self.H[:12]}', self.posted[0])
        self.assertIn('skip #7: required check test failed and an update would not fix it yet', out)

    def test_the_wait_notice_is_told_again_when_the_check_it_names_turns_green_on_the_base(self):   # r4 (:729/:361)
        runs = {'build': [(self.RUN, 'FAILURE', self.M1)], 'test': [(self.RUN, 'FAILURE', self.M1)]}
        both = self.main_of(tip='FAILURE', other={'test': 'FAILURE'})   # build and test red on main
        self.one(runs, both)
        first = self.posted[0]
        self.assertIn('once build is green on main', first)
        self.one(runs, both, comments=[first])
        self.assertEqual(self.posted, [], 'told once per head and check')
        fixed = self.main_of(other={'test': 'FAILURE'})   # main fixed build; test is still red there
        code, out = self.one(runs, fixed, comments=[first])
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn(f'required check test failed as on main on {self.H[:12]}', self.posted[0])
        self.assertIn('once test is green on main', self.posted[0])

    def test_the_wait_notice_names_the_check_that_is_red_on_the_base(self):   # r3 minor: not just the first red
        main = self.main_of(other={'test': 'FAILURE'})   # build: red on M1, green now; test: red on M1 and now
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)], 'test': [(self.RUN, 'FAILURE', self.M1)]}, main)
        self.assertEqual((self.updated, len(self.posted)), ([], 1), out)
        self.assertIn('updates it by itself once test is green on main', self.posted[0])

    def test_an_unknown_tested_base_or_base_is_said_and_skipped(self):   # unknown is never "the base was red"
        for kw, base, said in (({}, None, 'tested is unknown'), ({'notes_fail': True}, self.M1, 'HTTP 502'),
                               ({'main_fails': True}, self.M1, 'HTTP 502'), ({}, 'ff' * 20, 'are unknown'),
                               ({'more': True}, self.M1, 'more than 100, not all read')):
            with self.subTest(said=said):
                code, out = self.one({'build': [(self.RUN, 'FAILURE', base)]}, **kw)
                self.assertEqual((code, self.updated, len(self.posted)), (0, [], 1), out)
                self.assertIn(said, out)
                self.assertIn('Fix the cause and push', self.posted[0])

    def test_a_job_with_no_note_two_notes_or_no_job_has_no_tested_base(self):
        url = f'https://github.com/{REPO}/actions/runs/9/job/5'
        for notes, said in (([{'title': Q.TESTED_BASE, 'message': self.M1}, {'title': Q.TESTED_BASE, 'message': self.M0}],
                             'names 2 tested bases'),
                            ([{'title': Q.TESTED_BASE, 'message': 'main'}], 'names 0 tested bases'),
                            ([{'title': 'lint', 'message': 'x'}] * 100, 'may be on a later page')):
            with self.subTest(said=said):
                self.q.gh = self.q.gh_write = lambda *a, n=notes: ok(json.dumps(n))
                got, out = run_quiet(self.q.tested_base, {'name': 'build', 'detailsUrl': url})
                self.assertIsNone(got)
                self.assertIn(said, out)
        got, out = run_quiet(self.q.tested_base, {'name': 'build', 'detailsUrl': 'https://ci.example/build/5'})
        self.assertEqual(got, None)
        self.assertIn('no Actions job', out)

    def test_the_base_is_read_once_per_run(self):
        prs = [(7, self.H, {'build': [(self.RUN, 'FAILURE', self.M0)]}),
               (8, self.H2, {'build': [(self.RUN, 'FAILURE', self.M1)]})]
        code, out = self.sweep(prs, self.main_of())
        self.assertEqual((self.updated, len(self.posted), self.tip_reads), ([(8, False)], 1, 1), out)

    def test_an_up_to_date_red_pr_never_asks_for_the_base(self):   # an update would not change its base
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, state='BLOCKED')
        self.assertEqual((self.updated, len(self.posted), self.api), ([], 1, 0), out)

    def test_a_dry_run_says_it_would_update_and_posts_nothing(self):
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, dry=True)
        self.assertEqual((self.updated, self.posted), ([(7, True)], []), out)
        code, out = self.one({'build': [(self.RUN, 'FAILURE', self.M1)]}, self.main_of(tip='FAILURE'), dry=True)
        self.assertEqual((self.updated, self.posted), ([], []), out)


# --- the source project's lens-review cases for the queue ------------------------------------------------------------
HEAD = 'def wipe(player, island):\n'
READ = HEAD + "    if is_admin(player):\n        log.info('wipe')\n        wipe_island(island)\n"   # only an admin wipes
DEDENTED = HEAD + "    if is_admin(player):\n        log.info('wipe')\n    wipe_island(island)\n"   # every player does
EXTRA = READ + '    refund_all(island)\n'   # a real code change pushed later


class Admin(unittest.TestCase):
    """main M0 -> M1 (another file changed); P: the read change on M0."""
    def setUp(self):
        w = self.w = World()
        self.addCleanup(w.close)
        self.q = make_queue(w.dir, remote=w.remote)
        self.m0 = w.commit({'w.py': HEAD, 'm.txt': 'a\n'})
        self.m1 = w.commit({'w.py': HEAD, 'm.txt': 'b\n'}, [self.m0])
        w.set('refs/heads/main', self.m1)
        self.p = w.commit({'w.py': READ, 'm.txt': 'a\n'}, [self.m0])
        w.set('refs/pull/7/head', self.p)

    def push(self, parent, text):
        return self.w.commit({'w.py': text, 'm.txt': 'a\n'}, [parent])

    def update(self, fake):
        self.q.gh = self.q.gh_write = fake
        return run_quiet(self.q.update, 7)

    def main(self, fake, q=None):
        q = q or self.q
        q.gh = q.gh_write = fake
        return run_quiet(q.main)


class OnlyWhatALensReadIsReArmed(Admin):
    """GitHub's auto-merge request records no head, and GitHub keeps auto-merge on after a push by someone with write
    access, so after a plain push, a web conflict resolution or an applied suggestion the PR is armed at a head no lens
    read. The queue must not re-arm that head plus the base with a fresh pin."""

    def test_a_push_after_ready_is_not_re_armed(self):
        w = self.w
        h1 = self.push(self.p, EXTRA)
        f = QueueGh(w, h1, w.merge(h1, self.m1), comments=[lens_at('data-integrity', self.p),
                                                             lens_at('correctness', self.p)])
        code, out = self.update(f)
        self.assertIsNone(f.armed, f'the queue armed a head with a push no lens read (lenses read {self.p[:7]}): {out}')
        self.assertEqual(len(f.comments), 1, 'auto-merge left off must say so on the PR')

    def test_control_the_head_the_lenses_read_is_still_re_armed(self):
        f = QueueGh(self.w, self.p, self.w.merge(self.p, self.m1), comments=[lens_at('correctness', self.p)])
        self.update(f)
        self.assertEqual(f.armed, f.after)

    def test_control_a_pr_without_lens_comments_is_still_re_armed(self):   # no review: the head it found merges on green
        f = QueueGh(self.w, self.p, self.w.merge(self.p, self.m1))
        self.update(f)
        self.assertEqual(f.armed, f.after)


class DirectoryRenamesAsGitHubMerges(unittest.TestCase):   # issue 924, item 3
    """GitHub's update branch, measured once (README.md, "The queue"): main renames folder d to m. A PR that adds
    d/f3 is updated cleanly with f3 left in d (no directory rename follows it). A PR that renames d to p is updated
    cleanly too, with both copies, m and p, though git calls that a rename/rename conflict."""
    F = {'f1.txt': 'one\n' * 3, 'f2.txt': 'two\n' * 3}

    def setUp(self):
        w = self.w = World()
        self.addCleanup(w.close)
        self.q = make_queue(w.dir, remote=w.remote)
        self.s0 = w.commit({f'd/{k}': v for k, v in self.F.items()})
        self.s1 = w.commit({f'm/{k}': v for k, v in self.F.items()}, [self.s0])
        w.set('refs/heads/main', self.s1)

    def update(self, pr, after_files):
        after = self.w.commit(after_files, [pr, self.s1], msg='Merge main')   # the tree GitHub's update made
        f = QueueGh(self.w, pr, after)
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.update, 7)
        return f, out

    def test_a_file_added_in_a_folder_main_renamed_is_re_armed(self):   # it stays where the read put it
        pr = self.w.commit({**{f'd/{k}': v for k, v in self.F.items()}, 'd/f3.txt': 'three\n'}, [self.s0])
        f, out = self.update(pr, {**{f'm/{k}': v for k, v in self.F.items()}, 'd/f3.txt': 'three\n'})
        self.assertEqual((f.armed, f.comments), (f.after, []), out)

    def test_two_renames_of_one_folder_stay_off(self):   # git's conflict, whatever GitHub merged
        pr = self.w.commit({f'p/{k}': v for k, v in self.F.items()}, [self.s0])
        f, out = self.update(pr, {**{f'm/{k}': v for k, v in self.F.items()}, **{f'p/{k}': v for k, v in self.F.items()}})
        self.assertIsNone(f.armed, out)
        self.assertEqual(len(f.comments), 1, out)


class WhitespaceIsPartOfTheChange(Admin):
    """The queue compares whole trees, whitespace included: a re-indent (Python, YAML) or a space inside a command is
    another change."""

    def test_a_python_dedent_is_a_different_change(self):
        dedented = self.w.commit({'w.py': DEDENTED, 'm.txt': 'a\n'}, [self.m0])
        self.assertFalse(self.q.same_change('main', 7, self.w.merge(dedented, self.m1), self.p),
                         'wipe_island moved out of the admin check, taken as the change read')

    def test_a_space_in_a_shell_command_is_a_different_change(self):
        a = self.w.commit({'w.py': HEAD, 'm.txt': 'a\n', 'c.sh': 'set -eu\nrm -rf "${DIR:?}"/cache\n'}, [self.m0])
        b = self.w.commit({'w.py': HEAD, 'm.txt': 'a\n', 'c.sh': 'set -eu\nrm -rf "${DIR:?}"/ cache\n'}, [self.m0])
        self.assertFalse(self.q.same_change('main', 7, self.w.merge(b, self.m1), a))

    def test_main_moving_lines_still_counts_as_the_same_change(self):
        m2 = self.w.commit({'w.py': '# header\n# more\n' + HEAD, 'm.txt': 'b\n'}, [self.m1])   # main adds lines above
        self.w.set('refs/heads/main', m2)
        self.assertTrue(self.q.same_change('main', 7, self.w.merge(self.p, m2), self.p))

    def test_a_whitespace_only_push_meanwhile_is_not_re_armed(self):
        # P was read. Between the queue's view and update-branch, someone pushes a dedent on top of P; update-branch
        # merges the base into THAT head.
        pushed = self.push(self.p, DEDENTED)
        f = QueueGh(self.w, self.p, self.w.merge(pushed, self.m1), comments=[lens_at('correctness', self.p)])
        code, out = self.update(f)
        self.assertNotEqual(f.armed, f.after, 'armed a head where every player wipes islands: ' + out)

    def test_a_reindented_python_line_is_not_the_same_change(self):
        base = 'def f(x):\n    if x:\n        y = 1\n    return y\n'
        m0 = self.w.commit({'x.py': base, 'm.txt': 'a\n'})
        read = self.w.commit({'x.py': base.replace('        y = 1\n', '        y = 1\n    return check(x)\n'),
                              'm.txt': 'a\n'}, [m0])
        after = self.w.commit({'x.py': base.replace('        y = 1\n', '        y = 1\n        return check(x)\n'),
                               'm.txt': 'a\n'}, [m0])   # now inside the block above
        m1 = self.w.commit({'x.py': base, 'm.txt': 'b\n'}, [m0])
        self.w.set('refs/heads/main', m1)
        h2 = self.w.merge(after, m1)
        self.w.set('refs/pull/7/head', h2)
        self.assertTrue(self.q.same_change('main', 7, self.w.merge(read, m1), read), 'control: the read change + main')
        self.assertFalse(self.q.same_change('main', 7, h2, read), 'a re-indented Python line passed as the change read')


class AStopHalfWayLeavesATrace(Admin):
    """Killed after the disarm (a job timeout; no gh call has a timeout of its own), the next run must re-arm the PR at
    a checked head or say on it that it is OFF: never OFF and silent, skipped for good."""

    def test_killed_after_the_disarm_then_the_next_run_re_arms_or_says_it_is_off(self):
        for kill_at in ('update', 'poll', 'arm'):
            with self.subTest(kill_at=kill_at):
                f = QueueGh(self.w, self.p, self.w.merge(self.p, self.m1), kill_at=kill_at)
                with self.assertRaises(Killed):
                    self.main(f)
                f.kill_at = None
                q = make_queue(self.w.dir, remote=self.w.remote)   # the next run is a new process
                self.main(f, q)
                self.assertTrue(f.armed == f.head or f.comments,
                                f'killed at {kill_at}, then a rerun: auto-merge OFF at {f.head[:12]} and nothing on '
                                'the PR says so')
                self.assertFalse(os.path.exists(q.state))


ISLAND = ['    island = load(island_id)', '    if island is None:', '        return False',
          "    log.info('island %s', island_id)", '    save(island)', '    return True']
CHECK = '    require_owner(player, island)'


def islands(check_in=None, top=()):
    """w.py: two copy-pasted handlers with the same lines; `check_in` gets the owner check after its 3rd line; `top`:
    lines main added at the top (other line numbers for everything below)."""
    out = list(top)
    for fn in ('wipe_island', 'visit_island'):
        out += [f'def {fn}(player, island_id):'] + ISLAND[:3] + ([CHECK] if fn == check_in else []) + ISLAND[3:] + ['', '']
    return '\n'.join(out) + '\n'


class Islands(unittest.TestCase):
    def setUp(self):
        w = self.w = World()
        self.addCleanup(w.close)
        self.q = make_queue(w.dir, remote=w.remote)
        self.m0 = w.commit({'w.py': islands()})
        self.m1 = w.commit({'w.py': islands(top=['import log', '', ''])}, [self.m0])
        w.set('refs/heads/main', self.m1)
        self.read = w.commit({'w.py': islands('wipe_island')}, [self.m0])   # what the lenses read

    def update(self, fake):
        self.q.gh = self.q.gh_write = fake
        return run_quiet(self.q.update, 7)


class AMovedHunkIsAnotherChange(Islands):
    """A line moved into another function with the same context lines (copy-pasted handlers) is another change: the
    owner check moved from wipe_island to visit_island lets every player wipe islands."""

    def test_the_owner_check_moved_to_another_function_is_not_re_armed(self):
        moved = self.w.commit({'w.py': islands('visit_island')}, [self.read])   # pushed after ready, kept armed
        f = QueueGh(self.w, moved, self.w.merge(moved, self.m1),
                    comments=[lens_at('correctness', self.read), lens_at('data-integrity', self.read)])
        code, out = self.update(f)
        self.assertIsNone(f.armed, 'armed a head whose owner check sits in visit_island, not wipe_island: ' + out)

    def test_control_the_read_change_merged_with_main_is_re_armed(self):
        up = self.w.merge(self.read, self.m1)
        f = QueueGh(self.w, self.read, up, comments=[lens_at('correctness', self.read)])
        self.update(f)
        self.assertEqual(f.armed, up)


class ShortReadsNameNoHead(Islands):
    """A read shorter than 40 hex names nothing, even of the head itself: after a force-push, a new commit can be made
    to share the prefix of the dropped one that was read. Left OFF, the comment says how to post the read."""

    def test_a_short_read_of_the_head_is_left_off_with_the_way_out(self):
        up = self.w.merge(self.read, self.m1)
        f = QueueGh(self.w, self.read, up,
                    comments=[lens_at('correctness', self.read[:7]), lens_at('data-integrity', self.read[:12])])
        code, out = self.update(f)
        self.assertEqual((f.armed, f.updated, len(f.comments)), (None, False, 1), out)
        self.assertIn(lens.SHORT, f.comments[0])
        self.assertIn('re-post it with that', f.comments[0])
        self.assertNotRegex(f.comments[0], READ_AT)

    def test_control_full_reads_of_one_head_are_re_armed(self):
        up = self.w.merge(self.read, self.m1)
        f = QueueGh(self.w, self.read, up,
                    comments=[lens_at('correctness', self.read), lens_at('data-integrity', self.read)])
        code, out = self.update(f)
        self.assertEqual(f.armed, up, out + str(f.comments))

    def test_control_reads_of_two_heads_still_give_no_head(self):
        other = H1[:7] + 'f' * 33
        pr = {'headRefOid': H1, 'commits': [{'oid': H1}, {'oid': other}],
              'comments': [lens_at('correctness', H1), lens_at('data-integrity', other)]}
        self.assertIsNone(REVIEW.reviewed_head(pr)[1])


class TwoPrs:
    """gh for PR #7 (a QueueGh) and PR #9: open, not armed, at h9, left OFF by an earlier stopped run.
    `view_fails`: how many `pr view 9` calls fail first."""
    def __init__(self, seven, h9, view_fails=0):
        self.seven, self.h9, self.view_fails, self.armed9, self.comments9 = seven, h9, view_fails, None, []

    def view9(self):
        return {'number': 9, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': self.h9,
                'autoMergeRequest': {'mergeMethod': 'SQUASH'} if self.armed9 else None, 'mergeStateStatus': 'BLOCKED',
                'title': 'nine', 'createdAt': '2026-11-06T00:00:00Z', 'statusCheckRollup': [],
                'comments': [], 'reviews': [], 'commits': [{'oid': self.h9}], 'labels': []}

    def __call__(self, *a):
        if listing(a):
            self.seven.calls.append(a)
            return open_page([self.view9(), self.seven.view()])
        if not (a[:1] == ('pr',) and len(a) > 2 and a[2] == '9'):
            return self.seven(*a)
        if a[1] == 'view':
            if self.view_fails:
                self.view_fails -= 1
                return failed()
            return ok(json.dumps(self.view9()))
        if a[1] == 'comment':
            self.comments9.append(a[a.index('--body') + 1])
        elif a[1] == 'merge':
            self.armed9 = None if '--disable-auto' in a else a[a.index('--match-head-commit') + 1]
        return ok()


class AFailedRecoverIsNotDropped(Islands):
    """recover() keeps STATE when gh cannot show the PR; the run must then end, or the next PR's update overwrites
    STATE and the stopped PR stays OFF and silent."""

    def test_pr_9_left_off_by_a_stopped_run_is_re_armed_or_commented_after_a_gh_error(self):
        h9 = self.w.commit({'n.py': 'x\n'}, [self.m1])
        seven = QueueGh(self.w, self.read, self.w.merge(self.read, self.m1), comments=[lens_at('correctness', self.read)])
        f = TwoPrs(seven, h9, view_fails=1)
        self.q.write_state({'repo': REPO, 'pr': 9, 'old': h9, 'base': 'main', 'read': h9})   # killed after PR 9's disarm
        self.q.gh = self.q.gh_write = f
        run_quiet(self.q.main)   # recover: `pr view 9` fails (HTTP 502)
        self.assertTrue(os.path.exists(self.q.state), 'STATE for PR 9 was dropped')
        self.assertEqual((seven.armed, seven.updated), (self.read, False), 'PR 7 was updated meanwhile')
        run_quiet(self.q.main)   # the next run: gh works again
        self.assertTrue(f.armed9 == h9 or f.comments9, 'PR 9: OFF since the stopped run, never re-armed, no comment')
        self.assertFalse(os.path.exists(self.q.state))


# --- gaps found before the source project moved to this queue -------------------------------------------------------
QUEUED = 'GraphQL: Required status check "build" is queued. (mergePullRequest)'
MOVED = 'GraphQL: Head branch was modified. Review and try the merge again. (enablePullRequestAutoMerge)'


class ArmWaitsOutTheQueuedCheckRace(Base):
    """Right after update-branch GitHub can refuse the re-arm with `Required status check "build" is queued`: the new
    head's checks have not started. Only that refusal is tried again, for the same head, bounded by wait_seconds; before,
    the first refusal left a PR that held exactly the read change OFF until a person ran the ready command."""
    def arms(self, f):
        return [a[a.index('--match-head-commit') + 1] for a in f.calls if QueueGh.kind(a) == 'arm']

    def assertLeftOff(self, f, code, said, tries):
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), f.comments)
        self.assertEqual(self.arms(f), [self.up] * tries)
        self.assertIn(said, f.comments[0])
        self.assertIn('`tool ready 7`', f.comments[0])
        self.assertIsNone(REVIEW.lens_problem(note(f.comments[0], 't')), 'a queue comment must never look like a lens')
        self.assertFalse(self.plan_exists(), 'OFF and said on the PR: nothing left to finish')

    def test_a_queued_check_then_success_rearms_the_same_head(self):
        f = self.fake(arm_says=[QUEUED])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertEqual(f.order(), ['disarm', 'update', 'arm', 'arm'])
        self.assertEqual(self.arms(f), [self.up, self.up], 'every try names the head that was checked')
        self.assertEqual(self.sleeps, [CFG.poll_seconds])
        self.assertIn('trying again in 5 s', out)
        self.assertFalse(self.plan_exists())

    def test_every_not_started_yet_wording_is_the_same_race(self):
        for msg in ('Required status check "build" is in progress.', 'Required status check "build" is expected.',
                    'Required status check "build" is pending.', '2 of 2 required status checks are expected.',
                    'GraphQL: Required status check "build" is queued. (mergePullRequest)',
                    'Required status check "test (3.12)" is queued.', 'Required status check "v1.2.3 build" is pending.'):
            with self.subTest(msg=msg):
                self.assertTrue(Q.CHECK_NOT_DONE_RE.search(msg))
                f = self.fake(arm_says=[msg])
                code, out = self.update(f)
                self.assertEqual((code, f.armed, self.arms(f)), (0, self.up, [self.up] * 2), out)

    def test_a_check_that_stays_queued_leaves_it_off_after_bounded_tries(self):
        f = self.fake(arm_says=[QUEUED] * 50)
        code, out = self.update(f)
        self.assertEqual(self.sleeps, [5, 10, 15, 20], 'the waits grow and end')
        self.assertLessEqual(sum(self.sleeps), CFG.wait_seconds)
        self.assertLeftOff(f, code, 'is queued', tries=5)
        self.assertIn('tried again for up to 60 s', f.comments[0])

    def test_the_waits_stay_within_the_configs_wait_seconds(self):
        for wait, poll, waits in ((5, 1, [1, 2]), (5, 5, [5]), (60, 60, [60]), (600, 60, [60, 120, 180, 240]),
                                  (59, 30, [30])):
            with self.subTest(wait=wait, poll=poll):
                sleeps = []
                q = make_queue(self.w.dir, config.parse(json.dumps({**CFG_RAW, 'wait_seconds': wait,
                                                                    'poll_seconds': poll})), sleeps, self.w.remote)
                f = self.fake(arm_says=[QUEUED] * 50, armed=False)
                q.gh = q.gh_write = f
                r = run_quiet(q.arm, 7, self.up)[0]
                self.assertEqual((r.returncode, sleeps, len(self.arms(f))), (1, waits, len(waits) + 1))
                self.assertLessEqual(sum(sleeps), wait)

    def test_any_other_refusal_is_final_at_once(self):
        for msg in (MOVED, 'Pull request is not mergeable', 'HTTP 502', '',
                    'Required status check "build" is failing.', 'Required status check "build" has not succeeded.',
                    'Required status check "build" is failing. The merge queue is expected to run later.',
                'Required status check "test (3.12)" is failing. The merge queue is expected to run later.'):
            with self.subTest(msg=msg):
                self.assertFalse(Q.CHECK_NOT_DONE_RE.search(msg))
                self.sleeps.clear()
                f = self.fake(arm_says=[msg or ' ', QUEUED])   # ' ': the fake arms on an empty answer
                code, out = self.update(f)
                self.assertEqual(self.sleeps, [])
                self.assertLeftOff(f, code, 'back on', tries=1)
                self.assertNotIn('tried again', f.comments[0])

    def test_a_head_that_moved_during_the_wait_is_never_armed(self):   # --match-head-commit on every try
        f = self.fake(arm_says=[QUEUED, MOVED])
        code, out = self.update(f)
        self.assertEqual(self.sleeps, [5])
        self.assertLeftOff(f, code, 'Head branch was modified', tries=2)

    def test_a_run_killed_in_the_wait_is_finished_by_the_next_run(self):   # stops half-way: STATE is still there
        f = self.fake(arm_says=[QUEUED])

        def killed(seconds):
            raise Killed('sleep')
        self.q.sleep = killed
        with self.assertRaises(Killed):
            self.update(f)
        self.assertEqual((f.armed, f.comments), (None, []))
        self.assertTrue(self.plan_exists(), 'the plan must outlive a run killed between two tries')
        self.q.sleep = self.sleeps.append
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertFalse(self.plan_exists())

    def test_the_next_run_waits_out_the_race_too(self):   # recover(): the same arm, the same rule
        self.q.write_state({'repo': REPO, 'pr': 7, 'old': self.c, 'base': 'main', 'read': self.c})
        f = self.fake(armed=False, arm_says=[QUEUED, QUEUED])
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments, self.sleeps), (0, self.c, [], [5, 10]), out)
        self.assertFalse(self.plan_exists())

    def test_the_next_run_says_it_once_when_the_check_stays_queued(self):
        self.q.write_state({'repo': REPO, 'pr': 7, 'old': self.c, 'base': 'main', 'read': self.c})
        f = self.fake(armed=False, arm_says=[QUEUED] * 50)
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, len(f.comments), self.sleeps), (0, None, 1, [5, 10, 15, 20]), out)
        self.assertIn('is queued', f.comments[0])
        self.assertFalse(self.plan_exists())
        code, out = run_quiet(self.q.recover)   # a re-run: no plan, so nothing is tried or said again
        self.assertEqual((code, len(f.comments)), (0, 1))


class ARebasedHeadKeepsAutoMergeOn(Base):
    """ci/v85 second review, major 1: head-check passes a read change rebased onto the base (owner 12-13), but the
    queue checked only holds(), so on the first main advance it turned auto-merge OFF, updated, refused the new head
    and left it OFF with a misleading comment, while the gate passed that head: every armed rebased PR stalled. Both
    now ask pr_queue.carries. World: the PR was read at `read`, stacked on `parent`; the parent squash-merged as `sq`
    (not the parent), the author rebased onto it (`h1`), then main moved (`m2`) and the queue updates h1 to `up2`.
    Merging read into main conflicts (both changed s.txt since a0), so only the rebase rule sees the same change."""
    def setUp(self):
        super().setUp()
        w = self.w
        a0 = w.commit({'x.py': lines(), 's.txt': 'o\n'})
        parent = w.commit({'x.py': lines(), 's.txt': 'p\n'}, [a0])
        self.read = w.commit({'x.py': lines(extra=['new'], at=20), 's.txt': 'r\n'}, [parent])
        sq = w.commit({'x.py': lines(), 's.txt': 'p\n'}, [a0], 'squash of the parent')
        self.h1 = w.commit({'x.py': lines(extra=['new'], at=20), 's.txt': 'r\n'}, [sq])
        m2 = w.commit({'x.py': lines(extra=['main 1', 'main 2'], at=0), 's.txt': 'p\n'}, [sq])
        w.set('refs/heads/main', m2)
        self.up2 = w.merge(self.h1, m2)
        self.reads = [lens_at('correctness', self.read, 't1'), lens_at('di', self.read, 't2')]

    def test_the_queue_rearms_a_rebased_head_after_its_update(self):
        f = self.fake('up2', h1=self.h1, comments=self.reads)
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up2, []), out)
        self.assertEqual(f.order(), ['disarm', 'update', 'arm'])
        self.assertFalse(self.plan_exists())

    def test_a_stopped_run_rearms_a_rebased_head_too(self):   # finish_plan: the same answer
        self.q.write_state({'repo': REPO, 'pr': 7, 'old': self.h1, 'base': 'main', 'read': self.read})
        f = self.fake(None, h1=self.up2, armed=False, comments=self.reads)
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments), (0, self.up2, []), out)
        self.assertFalse(self.plan_exists())

    def test_a_rebased_head_with_a_hunk_the_read_did_not_hold_stays_off(self):
        w, m2 = self.w, self.w.git(self.w.remote, 'rev-parse', 'refs/heads/main')
        more = w.commit({'x.py': lines(extra=['new'], at=20), 's.txt': 'r\n', 'z.txt': 'not read\n'}, [self.h1])
        self.up2 = w.merge(more, m2)
        f = self.fake('up2', h1=more, comments=self.reads)
        code, out = self.update(f)
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), out)
        self.assertIn('is not exactly the change read', f.comments[0])

    def git(self, *a, binary=False, **kw):   # as Queue.git and head_check's Checkout.git: text is universal newlines
        return subprocess.run(['git', '--git-dir', self.w.remote, *a], text=not binary, capture_output=True,
                              env={**os.environ, **GIT_ENV}, **kw)

    def test_the_rebase_search_stops_at_the_callers_limit(self):   # head-check's --time-limit (minor 3)
        run = self.git
        m2 = self.w.git(self.w.remote, 'rev-parse', 'refs/heads/main')
        self.assertTrue(Q.rebased(run, m2, self.up2, self.read))
        self.assertIsNone(Q.rebased(run, m2, self.up2, self.read, until=time.monotonic() - 1))

    def test_a_rebased_head_that_silently_reverts_a_base_commit_stays_off(self):   # #2088
        run = self.git
        w = self.w
        # Whole-file silent revert: B0 has auth=OLD, P fixes auth=FIXED, read reverts auth=OLD & edits docs.
        # B0..read touches only docs; main lands B1 (auth=FIXED); head on B1 reverts auth=OLD & edits docs.
        b0 = w.commit({'auth.ts': 'OLD\n', 'docs.ts': 'base\n'})
        p = w.commit({'auth.ts': 'FIXED\n', 'docs.ts': 'base\n'}, [b0])
        read = w.commit({'auth.ts': 'OLD\n', 'docs.ts': 'edited\n'}, [p])
        b1 = w.commit({'auth.ts': 'FIXED\n', 'docs.ts': 'base\n'}, [b0], 'security fix on main')
        head = w.commit({'auth.ts': 'OLD\n', 'docs.ts': 'edited\n'}, [b1])
        self.assertIsNone(Q.rebased(run, b1, head, read))
        # Through the queue's hash-checked Copy repo too (holds_checked): stays OFF.
        w.set('refs/heads/main', b1)
        b2 = w.commit({'auth.ts': 'FIXED\n', 'docs.ts': 'base\n', 'other.txt': 'main\n'}, [b1])
        w.set('refs/heads/main', b2)
        up = w.merge(head, b2)
        f = self.fake('up2', h1=head, comments=[lens_at('correctness', read, 't1'), lens_at('di', read, 't2')])
        f.up = up
        code, out = self.update(f)
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), out)
        self.assertIn('is not exactly the change read', f.comments[0])
        # Same-file partial-hunk silent revert: line 1 OLD->FIXED->OLD while line 21 legitimately edits old->new.
        base_f = 'checkAuth = false\n' + lines(20) + 'comment = old\n'
        fixed_f = 'checkAuth = true\n' + lines(20) + 'comment = old\n'
        read_f = 'checkAuth = false\n' + lines(20) + 'comment = new\n'
        b0_h = w.commit({'auth.ts': base_f})
        p_h = w.commit({'auth.ts': fixed_f}, [b0_h])
        read_h = w.commit({'auth.ts': read_f}, [p_h])
        b1_h = w.commit({'auth.ts': fixed_f}, [b0_h], 'security fix on main')
        head_h = w.commit({'auth.ts': read_f}, [b1_h])
        self.assertNotEqual(b1_h, p_h)
        self.assertIsNone(Q.rebased(run, b1_h, head_h, read_h))

    def test_silent_revert_edge_cases_fail_closed(self):   # #2088 lens findings 1, 2, 5, A, B; #2334
        run = self.git

        def make_commit(entries, parents=(), msg='c'):
            """Commit directly in remote bare repo from {name: (mode, bytes_or_commit_sha)}."""
            tree_lines = []
            for name, (mode, payload) in sorted(entries.items()):
                if mode == '160000':
                    kind, oid = 'commit', payload
                else:
                    r = subprocess.run(['git', '--git-dir', self.w.remote, 'hash-object', '-w', '--stdin'],
                                       input=payload, capture_output=True, env={**os.environ, **GIT_ENV})
                    self.assertEqual(r.returncode, 0, r.stderr)
                    kind, oid = 'blob', r.stdout.decode().strip()
                tree_lines.append(f'{mode} {kind} {oid}\t{name}\0')
            r = run('mktree', '-z', input=''.join(tree_lines))
            self.assertEqual(r.returncode, 0, r.stderr)
            tree = r.stdout.strip()
            r = run('commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', msg)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()

        q = make_queue(self.w.dir)
        queue_git = lambda *a, **kw: q.git(*a, repo=self.w.remote, **kw)   # the queue's own git call

        def check_rejected(name, f_b0, f_start, f_read):
            with self.subTest(name):
                b0 = make_commit(f_b0)
                p = make_commit(f_start, [b0], 'parent')
                read = make_commit(f_read, [p], 'read')
                b1 = make_commit(f_start, [b0], 'landed on main')
                head = make_commit(f_read, [b1], 'rebased head')
                self.assertNotEqual(b1, p)
                self.assertIsNone(Q.rebased(run, b1, head, read))
                self.assertIsNone(Q.rebased(queue_git, b1, head, read))

        t = lambda s: ('100644', s.encode())
        # 1a: pure deletion at edit boundary (and variant that also edits the adjacent line)
        check_rejected(
            '1a pure deletion at edit boundary',
            {'a.ts': t('a=1\nb=1\nc=1\n')},
            {'a.ts': t('a=1\nb=2\nif(!isAdmin()) throw;\nc=1\n')},
            {'a.ts': t('a=1\nb=2\nc=1\n')},
        )
        check_rejected(
            '1a deletion of expanded hunk with adjacent edit',
            {'a.ts': t('a=1\nb=1\nc=1\n')},
            {'a.ts': t('a=1\nb=2\nif(!isAdmin()) throw;\nc=1\n')},
            {'a.ts': t('a=1\nb=3\nc=1\n')},
        )
        # 1b: multi-line pure insertion deleted alongside adjacent edit or deletion
        check_rejected(
            '1b multi-line insertion deleted with adjacent edit',
            {'a.ts': t('a=1\nreturn ok()\n')},
            {'a.ts': t('a=1\nif (!isAdmin()) {\n  throw;\n}\nreturn ok()\n')},
            {'a.ts': t('a=2\nreturn ok()\n')},
        )
        check_rejected(
            '1b multi-line insertion deleted at del_gap',
            {'a.ts': t('a=1\nold=1\nreturn ok()\n')},
            {'a.ts': t('a=1\nif (!isAdmin()) {\n  throw;\n}\nold=1\nreturn ok()\n')},
            {'a.ts': t('a=1\nreturn ok()\n')},
        )
        # A: pure insertion before/after an edited line removed
        check_rejected(
            'A pure insertion before edited line',
            {'a.ts': t('old_comment\n')},
            {'a.ts': t('requireAuth()\nold_comment\n')},
            {'a.ts': t('new_comment\n')},
        )
        check_rejected(
            'A pure insertion after edited line',
            {'a.ts': t('old_comment\n')},
            {'a.ts': t('old_comment\nrequireAuth()\n')},
            {'a.ts': t('new_comment\n')},
        )
        # A: start created file (b_old_m == '000000'), read created a different one
        check_rejected(
            'A file created in start replaced in read',
            {'keep.ts': t('k\n')},
            {'keep.ts': t('k\n'), 'auth.ts': t('requireAuth()\n')},
            {'keep.ts': t('k\n'), 'auth.ts': t('noop()\n')},
        )
        # 2: file modified in start, deleted in read (s_new_m == '000000')
        check_rejected(
            '2 file modified in start deleted in read',
            {'auth.ts': t('OLD\n'), 'keep.ts': t('k\n')},
            {'auth.ts': t('FIXED\n'), 'keep.ts': t('k\n')},
            {'keep.ts': t('k\n')},
        )
        # 2: symlink, submodule, binary changed in both bs and sr fail closed
        check_rejected(
            '2 symlink changed in bs and sr',
            {'link': ('120000', b'old')},
            {'link': ('120000', b'fixed')},
            {'link': ('120000', b'other')},
        )
        check_rejected(
            '2 submodule changed in bs and sr',
            {'sub': ('160000', '1' * 40)},
            {'sub': ('160000', '2' * 40)},
            {'sub': ('160000', '3' * 40)},
        )
        check_rejected(
            '2 binary changed in bs and sr',
            {'bin.dat': ('100644', b'\x00old\x01')},
            {'bin.dat': ('100644', b'\x00fix\x02')},
            {'bin.dat': ('100644', b'\x00new\x03')},
        )
        # 2: binary whose content is unchanged from b0 (bs only changed mode) still passes; s.txt o->p->r forces start=p
        b0_bin = make_commit({'bin.dat': ('100644', b'\x00same\x01'), 's.txt': t('o\n')})
        p_bin = make_commit({'bin.dat': ('100755', b'\x00same\x01'), 's.txt': t('p\n')}, [b0_bin], 'chmod +x')
        r_bin = make_commit({'bin.dat': ('100755', b'\x00updated\x02'), 's.txt': t('r\n')}, [p_bin], 'update bin')
        b1_bin = make_commit({'bin.dat': ('100755', b'\x00same\x01'), 's.txt': t('p\n')}, [b0_bin], 'landed chmod')
        h_bin = make_commit({'bin.dat': ('100755', b'\x00updated\x02'), 's.txt': t('r\n')}, [b1_bin], 'rebased')
        self.assertEqual(Q.rebased(run, b1_bin, h_bin, r_bin), p_bin)
        # B: glob/magic pathspec characters in path must not merge hunks from sibling files
        base_f = 'checkAuth = false\n' + lines(20) + 'comment = old\n'
        fixed_f = 'checkAuth = true\n' + lines(20) + 'comment = old\n'
        read_f = 'checkAuth = false\n' + lines(20) + 'comment = new\n'
        check_rejected(
            'B glob pathspec auth* next to auth_other.ts',
            {'auth*': t(base_f), 'auth_other.ts': t(base_f)},
            {'auth*': t(fixed_f), 'auth_other.ts': t(base_f)},
            {'auth*': t(read_f), 'auth_other.ts': t(fixed_f)},
        )
        # #2334: a lone CR in a line read as text (universal newlines) became a line break: a hunk header (or a path)
        # written into a file's content then counted as git's own. Read as bytes, a CR is part of its line.
        check_rejected(
            '#2334 a bare CR hunk header in a changed line',
            {'auth.ts': t(base_f)},
            {'auth.ts': t(fixed_f)},
            {'auth.ts': t('checkAuth = false\n' + lines(20) + 'comment = new\r@@ -1,1 +1,1 @@\n')},
        )
        check_rejected(
            '#2334 a bare CR path that reads as another path',
            {'auth\na': t('OLD\n'), 'auth\ra': t('x\n')},
            {'auth\na': t('FIXED\n'), 'auth\ra': t('x\n')},
            {'auth\na': t('OLD\n'), 'auth\ra': t('y\n')},
        )
        # #2334: read deletes start's new line together with an edit of the line next to it (one hunk, fewer lines)
        check_rejected(
            '#2334 a line start added, deleted with an adjacent edit',
            {'a.ts': t('const x = 1\n// TODO\n')},
            {'a.ts': t('const x = 1\nif (!isAdmin()) throw;\n')},
            {'a.ts': t('const x = 2\n')},
        )
        # 5: repeated-line deletion where start modified a line is fail-closed (documented limit)
        check_rejected(
            '5 repeated-line deletion fails closed',
            {'a.ts': t('a\nb\n')},
            {'a.ts': t('b\nb\n')},
            {'a.ts': t('b\n')},
        )


class StuckWritesAreReadBack(Base):
    """ci/v85 second review, major 2: a gh write that gave no answer in GH_SECONDS (exit STUCK) went to leave_off,
    which dropped STATE and left auto-merge OFF for good, even when GitHub had applied it. The owner's rule (12-12):
    no fail-after-X. Now what GitHub shows decides; still unknown, STATE stays and the next run finishes it."""
    STUCK = argparse.Namespace(returncode=Q.STUCK, stdout='', stderr='pr_queue: gh pr ... gave no answer in 300 s')

    def stuck(self, f, kind, applied):
        def gh(*a):
            if QueueGh.kind(a) == kind:
                if applied:
                    f(*a)
                else:
                    f.calls.append(a)
                return self.STUCK
            return f(*a)
        return gh

    def test_a_stuck_update_github_applied_goes_on_and_rearms(self):
        f = self.fake()
        code, out = self.update(self.stuck(f, 'update', applied=True))
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertFalse(self.plan_exists())

    def test_a_stuck_update_not_seen_keeps_state_and_the_next_run_rearms(self):   # stops half-way: no disarm for good
        f = self.fake()
        code, out = self.update(self.stuck(f, 'update', applied=False))
        self.assertEqual((code, f.armed, f.comments), (Q.SILENT, None, []), out)
        self.assertTrue(self.plan_exists(), 'unknown: STATE stays')
        self.q.gh = self.q.gh_write = f   # runs again: the old head still carries the read, so it is re-armed
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, f.comments), (0, self.c, []), out)
        self.assertFalse(self.plan_exists())

    def test_a_stuck_arm_github_applied_is_done(self):
        f = self.fake()
        code, out = self.update(self.stuck(f, 'arm', applied=True))
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertFalse(self.plan_exists())

    def test_a_stuck_arm_not_seen_keeps_state_and_says_it_once(self):
        f = self.fake()
        code, out = self.update(self.stuck(f, 'arm', applied=False))
        self.assertEqual((code, f.armed, f.comments), (Q.SILENT, None, []), out)
        self.assertTrue(self.plan_exists())
        for _ in range(2):   # still stuck next runs: STATE stays, said once on the PR, never OFF for a clock
            self.q.gh = self.q.gh_write = self.stuck(f, 'arm', applied=False)
            code, out = run_quiet(self.q.recover)
            self.assertEqual((code, f.armed, len(f.comments)), (1, None, 1), out)
            self.assertTrue(self.plan_exists())
        self.assertIn('gave no clear answer', f.comments[0])
        self.q.gh = self.q.gh_write = f   # GitHub answers again: re-armed, STATE gone
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed), (0, self.up), out)
        self.assertFalse(self.plan_exists())

    def test_a_stuck_disarm_still_armed_keeps_state(self):   # it may land after the read: the next run looks again
        f = self.fake()
        code, out = self.update(self.stuck(f, 'disarm', applied=False))
        self.assertEqual((code, f.armed, f.updated), (Q.SILENT, self.c, False), out)
        self.assertTrue(self.plan_exists())
        self.q.gh = self.q.gh_write = f
        code, out = run_quiet(self.q.recover)   # still armed: nothing to do
        self.assertEqual((code, f.armed, f.comments), (0, self.c, []), out)
        self.assertFalse(self.plan_exists())


class HoldsReadsAnyFileName(unittest.TestCase):   # #374 item 5: merge-tree names a conflicted file as git stores it
    """A conflict lists file names in merge-tree's output, and a name need not be UTF-8: a strict decode raised
    UnicodeDecodeError out of holds. Not the same change (a conflict never gives the head's tree), said clearly."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='pr-queue-holds-')
        self.addCleanup(shutil.rmtree, self.d, True)
        World.git(self.d, 'init', '-q', '-b', 'main')

    def commit(self, text, parents=()):
        with open(os.path.join(os.fsencode(self.d), b'bad\xff.txt'), 'w') as f:
            f.write(text)
        World.git(self.d, 'add', '-A')
        tree = World.git(self.d, 'write-tree')
        return World.git(self.d, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', 'c')

    def git(self, *a):   # as Queue.git and head_check's Checkout.git decode: strictly
        return subprocess.run(['git', *a], cwd=self.d, text=True, encoding='utf-8', errors='strict',
                              capture_output=True, env={**os.environ, **GIT_ENV})

    def test_a_conflict_on_a_file_name_that_is_not_utf8_is_no_same_change(self):
        m0 = self.commit('a\n')
        read, m1 = self.commit('read\n', [m0]), self.commit('base\n', [m0])
        World.git(self.d, 'update-ref', 'refs/queue/base', m1)
        head = self.commit('resolved\n', [m1, read])   # a conflict resolution: never the read change alone
        real = subprocess.run(['git', 'merge-tree', '--write-tree', m1, read], cwd=self.d, capture_output=True)
        self.assertEqual(real.returncode, 1)   # a real conflict, naming the file as git stores it
        self.assertIn(b'bad\xff.txt', real.stdout)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertIs(Q.holds(self.git, head, read), False)
        said = out.getvalue()
        self.assertIn('git printed bytes that are not UTF-8', said)
        self.assertIn('not taken as the change read', said)
        self.assertIs(Q.holds(self.git, read, read), True)   # the read itself: no git at all


class HoldsIgnoresTheJobsAttributeSource(unittest.TestCase):   # #442 item 1: GIT_ATTR_SOURCE is in GIT_DROP
    """GIT_ATTR_SOURCE makes git read attributes from a tree of its choice. Naming one that holds `* merge=union`
    makes merge-tree union-merge a conflict, so a conflict resolution nobody read would be the merge's own tree."""

    def test_a_conflict_stays_a_conflict_whatever_tree_the_job_names(self):
        w = World()
        self.addCleanup(w.close)
        m0 = w.commit({'c.json': '{"a": 1}\n'})
        read = w.commit({'c.json': '{"a": 2}\n'}, [m0])
        m1 = w.commit({'c.json': '{"a": 3}\n', 'u/.gitattributes': '* merge=union\n'}, [m0])
        attrs = w.git(w.work, 'rev-parse', f'{m1}:u')
        union = subprocess.run(['git', 'merge-tree', '--write-tree', m1, read], cwd=w.work, text=True,
                               capture_output=True, env={**os.environ, 'GIT_ATTR_SOURCE': attrs})
        self.assertEqual(union.returncode, 0, 'no union merge with GIT_ATTR_SOURCE on this git: the test reads nothing')
        head = w.keep(w.git(w.work, 'commit-tree', union.stdout.split()[0], '-p', read, '-p', m1, '-m', 'union'))
        w.set('refs/heads/main', m1)
        w.set('refs/pull/7/head', head)
        q = make_queue(w.dir, remote=w.remote)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(q.fetch('main', 7, read), True)
            for _ in range(2):   # runs again: the same answer
                with unittest.mock.patch.dict(os.environ, {'GIT_ATTR_SOURCE': attrs}):
                    self.assertIs(Q.holds(q.git, head, read), False)


class HoldsReadsNoAttributesOfTheCache(unittest.TestCase):   # #450 item 1
    """A bare repository's HEAD is an attribute source (git 2.43 to 2.45 read `HEAD:.gitattributes` there), and so is
    `attr.tree` (2.43+). The queue's cache is kept between runs: an earlier job on the runner (the same user) could
    point HEAD at a commit whose `.gitattributes` holds `* merge=union`, and merge-tree would union-merge a conflict.
    Every git call of the queue reads attributes from the empty tree (GIT_ATTR_SOURCE), and the cache's HEAD must be
    the one the queue wrote, never resolving to a commit."""

    def setUp(self):
        w = self.w = World()
        self.addCleanup(w.close)
        m0 = w.commit({'c.json': '{"a": 1}\n'})
        self.read = w.commit({'c.json': '{"a": 2}\n'}, [m0])
        self.m1 = w.commit({'c.json': '{"a": 3}\n'}, [m0])
        self.evil = w.commit({'c.json': '{"a": 3}\n', '.gitattributes': '* merge=union\n'}, [self.m1])
        union = subprocess.run(['git', '-c', f'attr.tree={self.evil}', 'merge-tree', '--write-tree', self.m1,
                                self.read], cwd=w.work, text=True, capture_output=True, env={**os.environ, **GIT_ENV})
        self.assertEqual(union.returncode, 0, 'no union merge through attr.tree on this git: the test reads nothing')
        self.head = w.keep(w.git(w.work, 'commit-tree', union.stdout.split()[0], '-p', self.read, '-p', self.m1,
                                 '-m', 'union'))
        w.set('refs/heads/main', self.m1)
        w.set('refs/pull/7/head', self.head)
        self.q = make_queue(w.dir, remote=w.remote)
        got, out = run_quiet(self.q.fetch, 'main', 7, self.read, self.evil)
        self.assertIs(got, True, out)
        self.cache_git('update-ref', 'refs/queue/evil', self.evil)

    def cache_git(self, *a):
        return World.git(self.w.dir, '--git-dir', self.q.cache, *a)

    def plant_head(self, text):
        with open(os.path.join(self.q.cache, 'HEAD'), 'w') as f:
            f.write(text)

    def test_every_git_call_reads_attributes_from_the_empty_tree(self):
        self.assertEqual(Q.git_env({})['GIT_ATTR_SOURCE'], Q.EMPTY_TREE)
        self.assertEqual(Q.git_env({'GIT_ATTR_SOURCE': self.evil}, 'https://github.com/o/r.git')['GIT_ATTR_SOURCE'],
                         Q.EMPTY_TREE)
        self.assertEqual(Q.EMPTY_TREE, World.git(self.w.dir, 'hash-object', '-t', 'tree', '/dev/null'))
        for _ in range(2):   # runs again: the same answer; attr.tree stands for any source git may read
            self.assertIs(Q.holds(lambda *a: self.q.git('-c', f'attr.tree={self.evil}', *a), self.head, self.read),
                          False)

    def test_a_planted_head_is_no_attribute_source(self):   # the lens's case
        self.plant_head('ref: refs/queue/evil\n')
        for _ in range(2):
            self.assertIs(Q.holds(self.q.git, self.head, self.read), False)

    def test_the_cache_is_made_with_the_queues_head_and_kept_with_it(self):
        with open(os.path.join(self.q.cache, 'HEAD')) as f:
            self.assertEqual(f.read(), Q.CACHE_HEAD)
        self.assertIsNone(self.q.cache_problem())
        self.assertEqual(self.cache_git('symbolic-ref', 'HEAD'), 'refs/heads/master')   # what git init writes, too
        for _ in range(2):   # runs again: kept, not rebuilt
            got, out = run_quiet(self.q.fetch, 'main', 7, self.read)
            self.assertIs(got, True, out)
            self.assertNotIn('rebuilding', out)

    def test_a_cache_whose_head_the_queue_did_not_write_is_rebuilt(self):
        def symlink():
            os.remove(os.path.join(self.q.cache, 'HEAD'))
            os.symlink(os.path.join(self.q.cache, 'refs', 'queue', 'evil'), os.path.join(self.q.cache, 'HEAD'))

        def missing():
            os.remove(os.path.join(self.q.cache, 'HEAD'))

        def born():   # HEAD as written, but its branch made: HEAD names a commit
            self.cache_git('update-ref', 'refs/heads/master', self.evil)

        for name, plant, says in (('a ref to the commit', lambda: self.plant_head('ref: refs/queue/evil\n'), 'HEAD'),
                                  ('a detached HEAD', lambda: self.plant_head(self.evil + '\n'), 'HEAD'),
                                  ('an empty HEAD', lambda: self.plant_head(''), 'HEAD'),
                                  ('a symlink', symlink, 'HEAD'), ('no HEAD', missing, 'HEAD'),
                                  ('the queue\'s HEAD, born', born, 'HEAD names a commit')):
            with self.subTest(name):
                plant()
                self.assertIn(says, self.q.cache_problem() or '')
                got, out = run_quiet(self.q.fetch, 'main', 7, self.read, self.evil)   # the next run
                self.assertIs(got, True, out)
                self.assertIn('rebuilding it', out)
                self.assertIsNone(self.q.cache_problem())
                self.assertIs(Q.holds(self.q.git, self.head, self.read), False)
                self.cache_git('update-ref', 'refs/queue/evil', self.evil)

    def test_a_head_planted_between_two_runs_is_found_by_the_next(self):   # stopped after the fetch, before merge-tree
        self.plant_head('ref: refs/queue/evil\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertIs(self.q.same_change('main', 7, self.head, self.read), False)
        self.assertIn('rebuilding it', out.getvalue())


class HoldsChecksTheCachesObjects(unittest.TestCase):   # #457 item 1
    """git checks an object's hash on only some reads, never of a tree or blob merge-tree reads. The cache is kept
    between runs: an earlier job on the runner (the same user) could write another tree or blob under the name of one
    side's, and merge-tree would merge a real conflict clean. Before each merge check the queue runs git fsck on the
    cache; a cache it finds broken is set aside and fetched again, never merged in."""

    def setUp(self):
        w = self.w = World()
        self.addCleanup(w.close)
        m0 = w.commit({'c.json': '{"a": 1}\n'})
        self.read = w.commit({'c.json': '{"a": 2}\n'}, [m0])
        self.m1 = w.commit({'c.json': '{"a": 3}\n'}, [m0])
        # what a planted tree makes merge-tree say: the base's side alone, the change read gone without a word
        self.head = w.keep(w.git(w.work, 'commit-tree', self.m1 + '^{tree}', '-p', self.read, '-p', self.m1,
                                 '-m', 'lost'))
        w.set('refs/heads/main', self.m1)
        w.set('refs/pull/7/head', self.head)
        self.run_again()
        got, out = run_quiet(self.q.fetch, 'main', 7, self.read)
        self.assertIs(got, True, out)
        self.assertIs(Q.holds(self.q.git, self.head, self.read), False, 'a real conflict')

    def run_again(self):
        """The next run: a new Queue on the same cache."""
        self.q = make_queue(self.w.dir, remote=self.w.remote)
        self.fscks, self.merges = [], []   # merges: the repository of each merge-tree (None: the cache)
        git = self.plain_git = self.q.git

        def counted(*a, **kw):
            if 'fsck' in a:
                self.fscks.append(a)
            if 'merge-tree' in a:
                self.merges.append(kw.get('repo'))
            return git(*a, **kw)
        self.q.git = counted

    def cache_git(self, *a):
        return World.git(self.w.dir, '--git-dir', self.q.cache, *a)

    def plant(self, kind='tree'):
        """The read side's tree object replaced by the base side's tree, at the same name (a loose object, as a small
        fetch leaves it: git reads a packed object before a loose one, so a packed one is replaced by a pack). `blob`:
        the read side's c.json replaced by the merge base's (merge-tree reads a blob's content only when the three
        names differ, and then takes the base side's change: clean)."""
        if kind == 'tree':
            victim, donor = self.cache_git('rev-parse', self.read + '^{tree}', self.m1 + '^{tree}').split()
        else:
            victim, donor = self.cache_git('rev-parse', self.read + ':c.json', self.read + '^:c.json').split()
        body = subprocess.run(['git', '--git-dir', self.q.cache, 'cat-file', kind, donor], capture_output=True,
                              check=True).stdout
        self.write_object(victim, kind.encode() + b' %d\0' % len(body) + body)
        self.assertIs(Q.holds(self.plain_git, self.head, self.read), True,
                      f'the planted {kind} does not merge the conflict clean on this git: the test reads nothing')

    def write_object(self, name, raw):
        """`raw` (zlib-compressed) as the loose object `name`, over the one a small fetch left there."""
        path = os.path.join(self.q.cache, 'objects', name[:2], name[2:])
        self.assertTrue(os.path.exists(path), 'a small fetch leaves loose objects')
        os.chmod(path, 0o644)
        with open(path, 'wb') as f:
            f.write(zlib.compress(raw))

    def same_change(self):
        return run_quiet(self.q.same_change, 'main', 7, self.head, self.read)

    @staticmethod
    def holds_only():
        """Count only holds()'s merges: carries() then tries rebased(), whose merges run through the same hash-checked
        copy (ARebasedHeadKeepsAutoMergeOn) and add to the count."""
        return unittest.mock.patch.object(Q, 'rebased', lambda *a, **kw: None)

    def test_a_replaced_tree_object_makes_the_run_refuse(self):   # the lens's case
        for planted in range(2):   # planted again in the rebuilt cache: refused again
            with self.subTest(planted=planted):
                self.plant()
                self.run_again()
                same, out = self.same_change()
                self.assertIs(same, False, out)
                self.assertIn('git fsck', out)
                self.assertIn('rebuilding it', out)
                fsck = subprocess.run(['git', '--git-dir', self.q.cache, 'fsck', '--no-dangling'], capture_output=True)
                self.assertEqual(fsck.returncode, 0, 'the rebuilt cache holds only what was fetched')
                for _ in range(2):   # runs again: the rebuilt cache is kept and gives the same answer
                    self.run_again()
                    same, out = self.same_change()
                    self.assertIs(same, False, out)
                    self.assertNotIn('rebuilding', out)
                    self.assertEqual(len(self.fscks), 1, 'one check before the merge check')

    def test_a_cache_still_broken_after_the_rebuild_is_never_merged(self):   # nothing is known: STATE stays
        with unittest.mock.patch.object(Q, 'holds', side_effect=AssertionError('merged in a broken cache')):
            for _ in range(2):   # each a run of its own (a new Queue): one download from scratch per run
                self.run_again()
                self.q.objects_problem = lambda: 'has objects git fsck finds broken (planted)'
                fetches = self.count_fetches()
                same, out = self.same_change()
                self.assertIsNone(same, out)
                self.assertIn('fetched again', out)
                self.assertEqual(len(fetches), 2)
                same, out = self.same_change()   # asked once more in the same run: no second download
                self.assertIsNone(same, out)
                self.assertNotIn('rebuilding', out)
                self.assertIn('not downloaded a second time', out)
                self.assertEqual(len(fetches), 3)

    def test_a_kept_healthy_cache_is_checked_and_kept(self):   # a cache from before the fix: the same files
        for _ in range(2):
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            self.assertNotIn('rebuilding', out)
            self.assertEqual(len(self.fscks), 1)
        self.cache_git('repack', '-adq')   # git's own gc packs it: still the queue's
        self.run_again()
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertNotIn('rebuilding', out)

    def test_a_new_empty_cache_is_made_fetched_and_checked(self):
        shutil.rmtree(self.q.cache)
        for _ in range(2):
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            self.assertNotIn('rebuilding', out)
            self.assertEqual(len(self.fscks), 1)

    def test_a_fetch_stopped_half_way_leaves_a_cache_that_still_answers(self):   # killed while writing objects
        for name in (os.path.join('objects', 'pack', 'tmp_pack_x1Y2z3'), os.path.join('objects', 'ab', 'tmp_obj_x')):
            path = os.path.join(self.q.cache, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as f:
                f.write(b'PACK\0\0\0\2half')
        for _ in range(2):
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)


    def test_a_replaced_blob_object_makes_the_run_refuse(self):   # state lens 4: not only trees (and no
        self.plant('blob')                                          # --connectivity-only, which misses it)
        for again in range(2):   # rebuilt once, then kept with the same answer
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            (self.assertNotIn if again else self.assertIn)('rebuilding', out)

    def test_a_replaced_object_no_ref_reaches_makes_the_run_refuse(self):   # M16: git fsck says exit 1 alone
        """The change read was force-pushed away: the queue fetched it by sha, so no ref in the cache reaches its
        tree, and git fsck finds the planted tree with exit code 1 only (no missing object: nothing reachable is
        broken). Any non-zero exit is a broken cache."""
        lost = self.w.keep(self.w.git(self.w.work, 'commit-tree', self.m1 + '^{tree}', '-p', self.m1, '-m', 'lost'))
        self.w.set('refs/pull/7/head', lost)
        self.head = lost
        self.run_again()
        got, out = run_quiet(self.q.fetch, 'main', 7, self.read)
        self.assertIs(got, True, out)
        self.assertIs(Q.holds(self.q.git, self.head, self.read), False, 'a real conflict')
        self.plant()
        fsck = subprocess.run(['git', '--git-dir', self.q.cache, *Q.FSCK_IGNORE, 'fsck', '--no-dangling',
                               '--no-reflogs'], capture_output=True)
        self.assertEqual(fsck.returncode, 1, 'the planted tree is reachable: the test reads nothing new')
        self.run_again()
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertIn('rebuilding it', out)

    def odd_base(self):
        """main moves to a commit with time zone +99999: old imports have such commits, `git fetch` takes them and
        plain `git fsck` calls them badTimezone."""
        raw = (f'tree {self.cache_git("rev-parse", self.m1 + "^{tree}")}\nparent {self.m1}\n'
               'author t <t@t> 1700000000 +99999\ncommitter t <t@t> 1700000000 +99999\n\nold import\n')
        odd = self.w.keep(subprocess.run(['git', 'hash-object', '--literally', '-t', 'commit', '-w', '--stdin'],
                                         cwd=self.w.work, input=raw, text=True, capture_output=True,
                                         check=True).stdout.strip())
        self.w.set('refs/heads/main', odd)
        return odd

    def test_old_format_history_github_serves_is_no_broken_cache(self):   # state lens 1: never a refetch loop
        self.odd_base()
        got, out = run_quiet(self.q.fetch, 'main', 7, self.read)
        self.assertIs(got, True, out)
        plain = subprocess.run(['git', '--git-dir', self.q.cache, 'fsck', '--no-dangling'], text=True,
                               capture_output=True)
        self.assertIn('badTimezone', plain.stdout + plain.stderr,
                      'plain git fsck takes this commit: the test reads nothing')
        for _ in range(3):   # runs again: an answer every time, never a rebuild
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            self.assertNotIn('rebuilding', out)
            self.assertEqual(len(self.fscks), 1)
        self.plant()   # what the check is for still counts with the old format ignored
        self.run_again()
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertIn('rebuilding it', out)

    def test_a_missing_object_is_still_broken_with_the_old_format_ignored(self):   # FSCK_FORMAT_IDS names no loss
        self.odd_base()
        self.assertIs(run_quiet(self.q.fetch, 'main', 7, self.read)[0], True)
        blob = self.cache_git('rev-parse', self.read + ':c.json')
        os.remove(os.path.join(self.q.cache, 'objects', blob[:2], blob[2:]))
        for again in range(2):
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            (self.assertNotIn if again else self.assertIn)('rebuilding', out)

    def test_a_fresh_download_that_fails_the_same_way_is_not_downloaded_again(self):   # state lens 1: cost
        self.odd_base()   # as a newer git's fsck may refuse what no FSCK_IGNORE id names
        fetches = []
        real_fetch = Q.Queue.fetch

        def fetch(q, *a):
            fetches.append(a)
            return real_fetch(q, *a)
        with unittest.mock.patch.object(Q, 'FSCK_IGNORE', (), create=True), \
                unittest.mock.patch.object(Q.Queue, 'fetch', fetch), \
                unittest.mock.patch.object(Q, 'holds', side_effect=AssertionError('merged in a broken cache')):
            self.run_again()
            same, out = self.same_change()
            self.assertIsNone(same, out)
            self.assertIn('rebuilding it', out)
            self.assertEqual(len(fetches), 2, 'one download from scratch')
            for _ in range(2):   # the next runs: the same lines from a fresh download, so no download again
                fetches.clear()
                self.run_again()
                same, out = self.same_change()
                self.assertIsNone(same, out)
                self.assertNotIn('rebuilding', out)
                self.assertIn('the same way', out)
                self.assertIn('fails git fsck', self.q.unknown)
                self.assertEqual(len(fetches), 1, out)
            with unittest.mock.patch.object(Q, 'holds', REAL_HOLDS):
                self.plant()   # a new broken object is another answer: rebuilt again
            fetches.clear()
            self.run_again()
            same, out = self.same_change()
            self.assertIsNone(same, out)
            self.assertIn('rebuilding it', out)
            self.assertEqual(len(fetches), 2)

    def test_a_fetch_a_broken_object_fails_is_rebuilt_once(self):   # trust lens 1: never stuck on "could not fetch"
        head = self.w.keep(self.w.git(self.w.work, 'commit-tree', self.m1 + '^{tree}', '-p', self.read, '-p', self.m1,
                                      '-m', 'lost again'))
        self.w.set('refs/pull/7/head', head)
        os.makedirs(os.path.join(self.q.cache, 'objects', head[:2]), exist_ok=True)
        path = os.path.join(self.q.cache, 'objects', head[:2], head[2:])
        with open(path, 'wb') as f:   # a corrupt object under the name the next fetch needs
            f.write(zlib.compress(b'blob 5\0evil\n'))
        for _ in range(2):   # the first run rebuilds; the next keeps it and answers the same
            self.run_again()
            same, out = run_quiet(self.q.same_change, 'main', 7, head, self.read)
            self.assertIs(same, False, out)
        self.assertNotIn('rebuilding', out)
        self.assertFalse(os.path.exists(path) and open(path, 'rb').read() == zlib.compress(b'blob 5\0evil\n'))

    def test_a_fetch_that_fails_on_the_network_runs_no_check(self):   # only a cause in the cache is checked
        self.q.remote = 'https://localhost:1/o/r.git'   # nothing listens there: "unable to access"
        self.run_again()
        self.q.remote = 'https://localhost:1/o/r.git'
        same, out = self.same_change()
        self.assertIsNone(same, out)
        self.assertEqual(self.fscks, [])
        self.assertIn('could not fetch', self.q.unknown)

    # --- #465 item 1: an object written after the cache's check and before merge-tree --------------------------------
    def plant_after_the_check(self, plant, times=1, skip=0):
        """The next run, in which `plant` runs right after the run's first `times` git fscks returned (after its
        first `skip`, which are left alone): what another process that can write the cache does while the run goes on
        (in an update the check ends minutes before merge-tree)."""
        self.run_again()
        git, left = self.q.git, [skip, times]

        def then_plant(*a, **kw):
            r = git(*a, **kw)
            if 'fsck' in a:
                if left[0]:
                    left[0] -= 1
                elif left[1]:
                    left[1] -= 1
                    plant()
            return r
        self.q.git = then_plant

    def count_fetches(self):
        """The list of every Queue.fetch call from now on."""
        fetches, real_fetch = [], Q.Queue.fetch

        def fetch(q, *a):
            fetches.append(a)
            return real_fetch(q, *a)
        patched = unittest.mock.patch.object(Q.Queue, 'fetch', fetch)
        patched.start()
        self.addCleanup(patched.stop)
        return fetches

    def assert_merged_outside_the_cache(self):
        self.assertTrue(self.merges, 'a merge check ran')
        self.assertEqual([r for r in self.merges if r != self.q.cache + Q.MERGE_COPY], [],
                         'every merge-tree ran in the copy, never in the cache')
        self.assertFalse(os.path.lexists(self.q.cache + Q.MERGE_COPY), 'and the copy is gone after the check')

    def test_an_object_changed_after_the_check_is_never_merged_in(self):
        for kind in ('tree', 'blob'):
            with self.subTest(kind=kind):
                self.plant_after_the_check(lambda: self.plant(kind))
                same, out = self.same_change()
                self.assertIs(same, False, out)   # the real answer, in the same run
                self.assertIn('although git fsck passed', out)
                self.assertIn('does not hash to its name', out)
                self.assertIn('rebuilding it', out)
                self.assertEqual(len(self.fscks), 2, 'the check that passed, and the rebuilt cache\'s')
                self.assert_merged_outside_the_cache()
                self.assertFalse(os.path.lexists(self.q.known), 'a check that passed leaves no record')
                self.run_again()   # the next run: the rebuilt cache is kept
                same, out = self.same_change()
                self.assertIs(same, False, out)
                self.assertNotIn('rebuilding', out)

    def test_an_object_changed_again_after_the_rebuild_is_not_merged_in(self):
        """Whoever changes the cache keeps at it: the run knows nothing (STATE stays), and the next run's git fsck
        finds what was left there."""
        self.plant_after_the_check(lambda: self.plant('tree'), times=2)
        same, out = self.same_change()
        self.assertIsNone(same, out)
        self.assertIn('rebuilding it', out)
        self.assertIn('fetched again from GitHub, still', out)
        self.assertEqual(self.merges, [], 'no merge-tree ran at all')
        self.assertIn('not what its name says', self.q.unknown)
        self.assertNotIn(self.w.dir, self.q.unknown, 'no runner path in a PR comment')
        with open(self.q.known) as f:
            self.assertRegex(f.read(), r'^merge check: object [0-9a-f]{40} does not hash to its name$')
        self.run_again()   # the next run: git fsck finds the planted tree, one more download, the real answer
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertIn('rebuilding it', out)
        self.assertFalse(os.path.lexists(self.q.known), 'a check that passed drops the record')

    # --- #476 fix round: one download from scratch per run, whichever check asked for it ------------------------------
    def test_a_cache_rebuilt_for_its_git_fsck_is_not_rebuilt_again_for_the_merge_check(self):   # state lens minor 1
        """The run's git fsck finds a planted tree and downloads the cache from scratch; the tree is planted again
        right after the new cache's check. That is the second failure of the run: no second download, nothing merged,
        STATE stays (None), and the next run's git fsck finds what was left."""
        self.plant()
        fetches = self.count_fetches()
        self.plant_after_the_check(lambda: self.plant('tree'), skip=1)
        same, out = self.same_change()
        self.assertIsNone(same, out)
        self.assertEqual(out.count('rebuilding it'), 1, out)
        self.assertEqual(len(fetches), 2, 'the fetch, and one download from scratch')
        self.assertEqual(len(self.fscks), 2, 'the check that failed, and the rebuilt cache\'s')
        self.assertEqual(self.merges, [], 'no merge-tree ran at all')
        self.assertIn('fetched again from GitHub, still', out)
        self.assertIn('not what its name says', self.q.unknown)
        self.assertNotIn(self.w.dir, self.q.unknown, 'no runner path in a PR comment')
        with open(self.q.known) as f:
            self.assertRegex(f.read(), r'^merge check: object [0-9a-f]{40} does not hash to its name$')
        self.assertFalse(os.path.lexists(self.q.cache + Q.MERGE_COPY))
        for again in range(2):   # the next runs: one more download (git fsck finds the tree), then the kept cache
            fetches.clear()
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            (self.assertNotIn if again else self.assertIn)('rebuilding it', out)
            self.assertEqual(len(fetches), 1 if again else 2)
            self.assertFalse(os.path.lexists(self.q.known), 'a check that passed drops the record')

    def test_a_cache_found_broken_twice_in_one_run_is_downloaded_once(self):
        """A run checks the cache more than once (an update: before the disarm, and again with the new head). A cache
        downloaded from scratch for the first check and broken again at the second is not downloaded a second time:
        nothing is known, and no record is kept (it passed its check right after the download)."""
        self.plant()
        self.run_again()
        fetches = self.count_fetches()
        got, out = run_quiet(self.q.fetch_checked, 'main', 7, self.read)
        self.assertIs(got, True, out)
        self.assertEqual(out.count('rebuilding it'), 1, out)
        self.plant()
        same, out = self.same_change()
        self.assertIsNone(same, out)
        self.assertNotIn('rebuilding', out)
        self.assertIn('not downloaded a second time', out)
        self.assertEqual(len(fetches), 3, 'two fetches and one download from scratch')
        self.assertEqual(self.merges, [])
        self.assertIn('fails git fsck again', self.q.unknown)
        self.assertNotIn(self.w.dir, self.q.unknown)
        self.assertFalse(os.path.lexists(self.q.known), 'not what a download from scratch failed with')
        self.run_again()   # the next run downloads it once and answers
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertEqual(out.count('rebuilding it'), 1, out)

    def test_a_merge_check_that_failed_twice_knows_nothing_even_when_the_download_went_uncounted(self):
        """state lens minor 2: the end of same_change's loop is reached only if the run loses count of its download
        from scratch (here: a fetch_again that does not count). It must then say None, never "the same change"."""
        real = Q.Queue.fetch_again

        def uncounted(q, *a):
            got = real(q, *a)
            q.rebuilt = False
            return got
        self.plant_after_the_check(lambda: self.plant('tree'), times=3)
        with unittest.mock.patch.object(Q.Queue, 'fetch_again', uncounted):
            same, out = self.same_change()
        self.assertIsNone(same, out)
        self.assertEqual(out.count('rebuilding it'), 2, 'the loop ends after its second pass')
        self.assertEqual(self.merges, [], 'no merge-tree ran at all')
        self.assertIn('merge check failed again', self.q.unknown)
        self.assertNotIn(self.w.dir, self.q.unknown)

    def test_a_download_that_fails_the_merge_check_the_same_way_is_not_downloaded_again(self):
        """History GitHub serves that git fsck passes and the copy refuses (it should not happen): one download from
        scratch, then no more, and a person must look. A later check that passes ends it."""
        fetches, real_fetch = [], Q.Queue.fetch

        def fetch(q, *a):
            fetches.append(a)
            return real_fetch(q, *a)

        def refuse(q, head, read):
            raise Q.Changed('object ' + '12' * 20 + ' does not hash to its name')
        with unittest.mock.patch.object(Q.Queue, 'fetch', fetch):
            with unittest.mock.patch.object(Q.Queue, 'holds_checked', refuse):
                self.run_again()
                same, out = self.same_change()
                self.assertIsNone(same, out)
                self.assertIn('rebuilding it', out)
                self.assertEqual(len(fetches), 2, 'one download from scratch')
                for _ in range(2):
                    fetches.clear()
                    self.run_again()
                    same, out = self.same_change()
                    self.assertIsNone(same, out)
                    self.assertNotIn('rebuilding', out)
                    self.assertIn('a person must look', out)
                    self.assertIn('a person must look', self.q.unknown)
                    self.assertEqual(len(fetches), 1, out)
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            self.assertFalse(os.path.lexists(self.q.known))

    def test_a_commit_changed_after_the_check_is_never_merged_in(self):
        """git checks no hash of a commit it walks. main's history with one more parent on an older commit puts a
        commit on the base that never was there: a head that merges the change read into that commit would count."""
        w = self.w
        evil = w.commit({'c.json': '{"a": 1}\n', 'evil.sh': 'x\n'}, [w.git(w.work, 'rev-parse', self.m1 + '^')])
        m2 = w.commit({'c.json': '{"a": 3}\n', 'more': 'y\n'}, [self.m1])
        head = w.merge(self.read, evil)   # parents: the change read, and a commit that is not on main
        w.set('refs/heads/main', m2)
        w.set('refs/pull/7/head', head)
        got, out = run_quiet(self.q.fetch, 'main', 7, self.read)
        self.assertIs(got, True, out)
        self.assertIs(Q.holds(self.plain_git, head, self.read), False, 'evil is not on main')

        def plant():
            body = subprocess.run(['git', '--git-dir', self.q.cache, 'cat-file', 'commit', self.m1],
                                  capture_output=True, check=True).stdout
            body = body.replace(b'\nauthor ', b'\nparent ' + evil.encode() + b'\nauthor ', 1)
            self.write_object(self.m1, b'commit %d\0' % len(body) + body)
            self.assertIs(Q.holds(self.plain_git, head, self.read), True,
                          'git checked the hash of a commit it walked: the test reads nothing')
        self.plant_after_the_check(plant)
        with self.holds_only():
            same, out = run_quiet(self.q.same_change, 'main', 7, head, self.read)
        self.assertIs(same, False, out)
        self.assertIn(f'object {self.m1} does not hash to its name', out)
        self.assertIn('rebuilding it', out)
        self.assertEqual(self.merges, [], 'no parent of the head is on main: nothing to merge')

    def test_a_missing_object_git_fsck_does_not_see_is_fetched_again(self):
        """The change read is in the cache by its sha only (no ref reaches it), and one of its blobs is gone: git
        fsck says nothing of an object missing under a commit no ref reaches, and merge-tree stops on it. The run
        downloads the cache again and answers; it does not call the head another change."""
        w = self.w
        m0 = w.commit({'f': lines()})
        main = w.commit({'f': lines(extra=['main'], at=0)}, [m0])
        read = w.commit({'f': lines(extra=['new'], at=20)}, [m0])
        tree = w.git(w.work, 'rev-parse', w.merge(read, main) + '^{tree}')
        head = w.keep(w.git(w.work, 'commit-tree', tree, '-p', main, '-m', 'the change, on main'))
        w.set('refs/heads/main', main)
        w.set('refs/pull/7/head', head)
        self.assertIs(run_quiet(self.q.fetch, 'main', 7, read)[0], True)
        self.assertIs(Q.holds(self.plain_git, head, read), True)
        blob = self.cache_git('rev-parse', read + ':f')
        os.remove(os.path.join(self.q.cache, 'objects', blob[:2], blob[2:]))
        self.assertIsNone(self.q.objects_problem(), 'git fsck sees the missing blob: the test reads nothing')
        self.assertIs(Q.holds(self.plain_git, head, read), False, 'merge-tree does not need the blob')
        self.run_again()
        same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, True, out)
        self.assertIn(f'object {blob} is missing', out)
        self.assertIn('rebuilding it', out)
        self.run_again()
        same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, True, out)
        self.assertNotIn('rebuilding', out)

    def criss_cross(self):
        """A PR whose change read and main have two merge bases (each merged the other's first commit): git merges
        the two into a tree of its own, in no commit, and writes it before the real merge. head: what update-branch
        makes; lost: main's tree with the parents of an update, the change read gone."""
        w = self.w
        m0 = w.commit({'a': '1\n', 'b': '1\n', 'c': '1\n'})
        x = w.commit({'a': '2\n', 'b': '1\n', 'c': '1\n'}, [m0])
        y = w.commit({'a': '1\n', 'b': '2\n', 'c': '1\n'}, [m0])
        main = w.commit({'a': '2\n', 'b': '2\n', 'c': '1\n', 'm': '1\n'}, [y, x])
        read = w.commit({'a': '2\n', 'b': '2\n', 'c': '2\n'}, [x, y])
        self.assertEqual(len(w.git(w.work, 'merge-base', '--all', main, read).split()), 2)
        head = w.merge(read, main)
        lost = w.keep(w.git(w.work, 'commit-tree', main + '^{tree}', '-p', read, '-p', main, '-m', 'lost'))
        w.set('refs/heads/main', main)
        w.set('refs/pull/7/head', head)
        return argparse.Namespace(head=head, read=read, lost=lost)

    def test_two_merge_bases_merge_in_the_copy(self):
        c = self.criss_cross()
        for _ in range(2):
            self.run_again()
            same, out = run_quiet(self.q.same_change, 'main', 7, c.head, c.read)
            self.assertIs(same, True, out)
            self.assertEqual(len(self.fscks), 1)
            self.assert_merged_outside_the_cache()
        self.w.set('refs/pull/7/head', c.lost)
        self.run_again()
        same, out = run_quiet(self.q.same_change, 'main', 7, c.lost, c.read)
        self.assertIs(same, False, out)

    def test_more_merge_bases_than_the_cap_is_not_the_change_read(self):
        c = self.criss_cross()
        self.run_again()
        with unittest.mock.patch.object(Q, 'MERGE_BASES', 1), self.holds_only():
            same, out = run_quiet(self.q.same_change, 'main', 7, c.head, c.read)
        self.assertIs(same, False, out)
        self.assertIn('more than 1 merge bases', out)
        self.assertEqual(self.merges, [], 'not merged')

    def clean_update(self):
        """(head, read): a change that merges clean with main, and what update-branch makes of it."""
        w = self.w
        read = w.commit({'c.json': '{"a": 1}\n', 'n/new': 'n\n'}, [w.git(w.work, 'rev-parse', self.m1 + '^')])
        head = w.merge(read, self.m1)
        w.set('refs/pull/7/head', head)
        return head, read

    def taken(self):
        """The next run, with the names of the objects its merge check copies in the list this returns."""
        self.run_again()
        names, real = [], Q.Copy.take

        def take(copy, name, kind):
            if name not in copy.seen:
                names.append(name)
            return real(copy, name, kind)
        patched = unittest.mock.patch.object(Q.Copy, 'take', take)
        patched.start()
        self.addCleanup(patched.stop)
        return names

    def test_what_no_side_changed_is_not_copied(self):   # the cost: a big tree, a small change
        w = self.w
        m0 = w.commit({'f': lines(), 'kept/big': 'big\n', 'kept/more/big': 'more\n', 'gone/old': 'old\n'})
        main = w.commit({'f': lines(extra=['main'], at=0), 'kept/big': 'big\n', 'kept/more/big': 'more\n',
                         'gone/old': 'old\n'}, [m0])
        read = w.commit({'f': lines(extra=['new'], at=20), 'kept/big': 'big\n', 'kept/more/big': 'more\n',
                         'here/old': 'old\n'}, [m0])   # and a folder renamed: all under it is read
        head = w.merge(read, main)
        w.set('refs/heads/main', main)
        w.set('refs/pull/7/head', head)
        names = self.taken()
        same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, True, out)
        self.assertEqual(len(self.merges), 1, 'git missed nothing')
        name = lambda what: w.git(w.work, 'rev-parse', what)   # noqa: E731
        for kept in ('kept', 'kept/big', 'kept/more', 'kept/more/big'):
            self.assertNotIn(name(f'{m0}:{kept}'), names, kept)
        for needed in (f'{m0}:f', f'{main}:f', f'{read}:f', f'{m0}:gone', f'{m0}:gone/old', f'{read}:here',
                       f'{m0}^{{tree}}', f'{main}^{{tree}}', f'{read}^{{tree}}', f'{head}^{{tree}}', m0, main, head):
            self.assertIn(name(needed), names, needed)
        self.assertEqual(len(names), len(set(names)), 'each object once')

    def test_a_tree_that_holds_a_name_twice_is_copied_whole(self):
        """Old history has trees with one name twice, and the cache's git fsck lets them pass (duplicateEntries):
        all under each entry is copied, and the copy answers as git does in the cache."""
        w = self.w

        def twice(files, *parents):   # `d` a file too, next to the folder d
            listed = w.git(w.work, 'ls-tree', w.commit(files, parents)).splitlines()
            blob = w.git(w.work, 'rev-parse', self.m1 + ':c.json')
            body = b''
            for mode, _, oid, entry in [('100644', 'blob', blob, 'd')] + [re.split(r'[ \t]', e, 3) for e in listed]:
                body += mode.lstrip('0').encode() + b' ' + entry.encode() + b'\0' + bytes.fromhex(oid)
            tree = subprocess.run(['git', 'hash-object', '-t', 'tree', '--literally', '-w', '--stdin'], cwd=w.work,
                                  input=body, capture_output=True, check=True).stdout.decode().strip()
            return w.keep(w.git(w.work, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', 'twice'))
        m0 = twice({'d/x': '1\n', 'f': lines()})
        main = twice({'d/x': '1\n', 'f': lines(extra=['main'], at=0)}, m0)
        read = twice({'d/x': '2\n', 'd/in/y': 'y\n', 'f': lines(extra=['new'], at=20)}, m0)
        head = w.keep(w.git(w.work, 'commit-tree', main + '^{tree}', '-p', read, '-p', main, '-m', 'update'))
        w.set('refs/heads/main', main)
        w.set('refs/pull/7/head', head)
        self.assertIs(run_quiet(self.q.fetch, 'main', 7, read)[0], True)
        expected = Q.holds(self.plain_git, head, read)
        names = self.taken()
        same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, expected, out)
        self.assertNotIn('rebuilding', out)
        self.assertEqual(len(self.fscks), 1)
        for needed in ('{"a": 3}\n', '1\n', '2\n', 'y\n'):   # the file d, and all in the folders d
            blob = subprocess.run(['git', 'hash-object', '--stdin'], input=needed, text=True, capture_output=True,
                                  check=True).stdout.strip()
            self.assertIn(blob, names, needed)

    def test_a_merge_that_misses_an_object_in_the_copy_gets_whole_trees(self):
        """Should the copy ever lack an object a merge reads, git stops (it never guesses): the trees are then
        copied whole and the merge runs once more."""
        head, read = self.clean_update()
        self.run_again()
        with unittest.mock.patch.object(Q.Copy, 'take_merged', lambda copy, roots: None):
            same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, True, out)
        self.assertEqual(len(self.merges), 2, 'the merge that stopped, and the one with whole trees')
        self.run_again()   # and with what the merge reads copied: one merge
        same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, True, out)
        self.assertEqual(len(self.merges), 1)
        self.assert_merged_outside_the_cache()

    def test_a_merge_git_calls_clean_with_an_error_is_not_clean(self):
        """A git that cannot read a commit's tree says so and merges it as an empty tree, exit 0."""
        head, read = self.clean_update()
        tree = self.w.git(self.w.work, 'rev-parse', head + '^{tree}')

        def merge_tree(git, p, side):
            git('merge-tree', '--write-tree', p, side)
            return subprocess.CompletedProcess([], 0, tree + '\n', 'error: Could not read ' + '12' * 20 + '\n')
        self.run_again()
        with unittest.mock.patch.object(Q, 'merge_tree', merge_tree), self.holds_only():
            same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, False, out)
        self.assertIn('not taken as a clean merge', out)
        self.assertEqual(len(self.merges), 2, 'run once more with whole trees first')

    def test_a_submodule_entry_is_no_missing_object(self):
        """A tree's submodule entry (mode 160000) names a commit of another repository: the cache never holds it and
        no merge reads it."""
        w = self.w

        def with_sub(files, *parents):
            c = w.commit(files, parents)
            listed = w.git(w.work, 'ls-tree', c) + f'\n160000 commit {"12" * 20}\tsub\n'
            tree = subprocess.run(['git', 'mktree'], cwd=w.work, input=listed, text=True, capture_output=True,
                                  check=True).stdout.strip()
            return w.keep(w.git(w.work, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', 'sub'))
        m0 = with_sub({'a': '1\n', 'b': '1\n'})
        read = with_sub({'a': '2\n', 'b': '1\n'}, m0)
        main = with_sub({'a': '1\n', 'b': '2\n'}, m0)
        moved = w.git(w.work, 'ls-tree', read).replace('12' * 20, '34' * 20) + '\n'   # the change moves the submodule
        tree = subprocess.run(['git', 'mktree'], cwd=w.work, input=moved, text=True, capture_output=True,
                              check=True).stdout.strip()
        read = w.keep(w.git(w.work, 'commit-tree', tree, '-p', m0, '-m', 'sub moved'))
        head = w.merge(read, main)
        self.assertIn('160000 commit ' + '34' * 20, w.git(w.work, 'ls-tree', head))
        w.set('refs/heads/main', main)
        w.set('refs/pull/7/head', head)
        self.run_again()
        same, out = run_quiet(self.q.same_change, 'main', 7, head, read)
        self.assertIs(same, True, out)
        self.assertEqual(len(self.merges), 1)

    def test_a_run_killed_in_the_merge_check_leaves_no_git_running(self):
        procs, real = [], subprocess.Popen

        def popen(*a, **kw):   # subprocess.run's own Popen too: only the object reader counts
            p = real(*a, **kw)
            if '--batch' in a[0]:
                procs.append(p)
            return p
        self.run_again()
        with unittest.mock.patch.object(Q.subprocess, 'Popen', popen), \
                unittest.mock.patch.object(Q, 'holds', side_effect=Killed('merge-tree')):
            with self.assertRaises(Killed):
                self.same_change()
        self.assertEqual([p.poll() is None for p in procs], [False], 'stopped and reaped')

    def test_what_a_killed_merge_check_left_is_deleted_by_the_next(self):   # kill -9: no finally ran
        left = self.q.cache + Q.MERGE_COPY
        elsewhere = os.path.join(self.w.dir, 'elsewhere')
        os.makedirs(os.path.join(elsewhere, 'objects'))

        def a_copy():   # with a tree of main under the name of the change read's: never read
            self.assertIsNone(Q.init_bare(left))
            victim, donor = self.cache_git('rev-parse', self.read + '^{tree}', self.m1 + '^{tree}').split()
            body = subprocess.run(['git', '--git-dir', self.q.cache, 'cat-file', 'tree', donor], capture_output=True,
                                  check=True).stdout
            os.makedirs(os.path.join(left, 'objects', victim[:2]))
            with open(os.path.join(left, 'objects', victim[:2], victim[2:]), 'wb') as f:
                f.write(zlib.compress(b'tree %d\0' % len(body) + body))

        def a_file():
            with open(left, 'w') as f:
                f.write('x')

        def a_link():
            os.symlink(elsewhere, left)
        for leave in (a_copy, a_file, a_link):
            with self.subTest(left=leave.__name__):
                leave()
                self.run_again()
                same, out = self.same_change()
                self.assertIs(same, False, out)
                self.assertNotIn('rebuilding', out)
                self.assert_merged_outside_the_cache()
        self.assertEqual(os.listdir(elsewhere), ['objects'], 'nothing written or deleted through the link')
        self.assertEqual(os.listdir(os.path.join(elsewhere, 'objects')), [])
        self.assertEqual([f for f in os.listdir(self.w.dir) if '.old-' in f], [], 'and nothing set aside is left')

    def test_a_copy_that_cannot_be_made_is_nothing_known(self):   # a full disk, a folder that cannot be made
        def no_room(*a, **kw):
            raise OSError(28, 'No space left on device')
        self.run_again()
        with unittest.mock.patch.object(Q.Copy, 'take', no_room):
            same, out = self.same_change()
        self.assertIsNone(same, out)
        self.assertIn('No space left', out)
        self.assertNotIn('rebuilding', out)   # the cache is not to blame
        self.assertIn('could not copy', self.q.unknown)
        self.assertNotIn(self.w.dir, self.q.unknown)
        self.assertFalse(os.path.lexists(self.q.cache + Q.MERGE_COPY))
        self.assertFalse(os.path.lexists(self.q.known))

    def test_a_reader_that_stops_inside_an_object_is_not_waited_for(self):
        """git cat-file ends in the middle of an object (killed, a pack cut short): the copy says so. It does not wait
        for the rest and does not take the part it got."""
        to, name = os.path.join(self.w.dir, 'copy'), 'a' * 40
        os.makedirs(os.path.join(to, 'objects'))
        half = f"import sys; sys.stdin.readline(); sys.stdout.write('{name} blob 10\\nabc')"
        copy = Q.Copy([sys.executable, '-I', '-c', half], None, to)
        self.addCleanup(copy.close)
        with self.assertRaises(Q.Changed) as e:
            copy.take(name, 'blob')
        self.assertIn('git cat-file stopped', str(e.exception))
        self.assertFalse(os.path.lexists(os.path.join(to, 'objects', name[:2], name[2:])))
        self.assertNotIn(name, copy.seen)

    # --- #476 fix round (trust lens 2): a reader that hangs ---------------------------------------------------------
    def test_a_reader_that_stops_answering_is_stopped(self):
        """git opens a loose object with a plain open(): a FIFO planted under an object's name holds cat-file, and
        with it the run and the queue's lock. After CAT_SECONDS without an answer the reader is stopped and the copy
        says so (an OSError: nothing is known about the object)."""
        name = 'a' * 40
        for case, reader in (('no line', 'time.sleep(20)'),
                             ('inside an object', f"sys.stdout.write('{name} blob 10\\nabc'); sys.stdout.flush(); "
                                                  'time.sleep(20)')):
            with self.subTest(case=case), unittest.mock.patch.object(Q, 'CAT_SECONDS', 0.3):
                to = tempfile.mkdtemp(dir=self.w.dir)
                os.makedirs(os.path.join(to, 'objects'))
                copy = Q.Copy([sys.executable, '-I', '-c', 'import sys, time; sys.stdin.readline(); ' + reader], None,
                              to)
                self.addCleanup(copy.close)
                start = time.monotonic()
                with self.assertRaises(TimeoutError) as e:   # without the limit: Changed, when the reader ends
                    copy.take(name, 'blob')
                self.assertLess(time.monotonic() - start, 15, 'waited for the reader to end by itself')
                self.assertIn('gave no answer for 0.3 s', str(e.exception))
                self.assertFalse(os.path.lexists(os.path.join(to, 'objects', name[:2], name[2:])))
                self.assertNotIn(name, copy.seen)
                with self.assertRaises(TimeoutError):   # and nothing more is taken from it
                    copy.take('b' * 40, 'blob')
                copy.close()
                self.assertIsNotNone(copy.cat.poll(), 'stopped and reaped')
                self.assertFalse(copy.watcher.is_alive())

    def test_only_the_wait_for_an_answer_is_timed(self):   # git merges between two objects: that is not the reader's
        with unittest.mock.patch.object(Q, 'CAT_SECONDS', 0.3):
            to = tempfile.mkdtemp(dir=self.w.dir)
            os.makedirs(os.path.join(to, 'objects'))
            copy = Q.Copy(*self.q.git_call('cat-file', '--batch'), to)
            self.addCleanup(copy.close)
            self.assertTrue(copy.take(self.read, 'commit'))
            time.sleep(1.5)
            self.assertTrue(copy.take(self.m1, 'commit'))
            self.assertFalse(copy.stalled)
            self.assertIsNone(copy.cat.poll(), 'the reader still runs')

    def test_a_merge_check_whose_reader_hangs_knows_nothing_and_keeps_the_cache(self):
        self.run_again()
        fetches, git_call = self.count_fetches(), self.q.git_call

        def hangs(*a, **kw):
            argv, env = git_call(*a, **kw)
            if '--batch' in a:
                argv = [sys.executable, '-I', '-c', 'import sys, time; sys.stdin.readline(); time.sleep(20)']
            return argv, env
        self.q.git_call = hangs
        for _ in range(2):   # runs again: the same, and nothing left behind
            fetches.clear()
            start = time.monotonic()
            with unittest.mock.patch.object(Q, 'CAT_SECONDS', 0.3):
                same, out = self.same_change()
            self.assertIsNone(same, out)
            self.assertLess(time.monotonic() - start, 15)
            self.assertIn('gave no answer', out)
            self.assertNotIn('rebuilding', out)   # a reader that hangs says nothing about the objects
            self.assertEqual(len(fetches), 1)
            self.assertEqual(self.merges, [])
            self.assertIn('could not copy', self.q.unknown)
            self.assertNotIn(self.w.dir, self.q.unknown)
            self.assertFalse(os.path.lexists(self.q.cache + Q.MERGE_COPY))
            self.assertFalse(os.path.lexists(self.q.known))
        self.q.git_call = git_call   # the reader answers again: the kept cache gives the real answer
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertNotIn('rebuilding', out)

    def test_the_objects_are_copied_after_the_last_check_and_before_the_merge(self):
        """A healthy cache: the answer is as before, and the copy is made after the fetch and its check."""
        order, modes, real = [], [], subprocess.Popen

        def popen(*a, **kw):
            for what in ('fetch', 'fsck', '--batch', 'merge-tree'):
                if what in a[0] and order[-1:] != [what]:
                    order.append(what)
            if 'merge-tree' in a[0]:
                modes.append(os.lstat(self.q.cache + Q.MERGE_COPY).st_mode)
            return real(*a, **kw)
        for _ in range(2):
            self.run_again()
            with unittest.mock.patch.object(Q.subprocess, 'Popen', popen), self.holds_only():
                same, out = self.same_change()
            self.assertIs(same, False, out)
            self.assertEqual(order, ['fetch', 'fsck', '--batch', 'merge-tree'], out)
            self.assertEqual(modes, [0o40700], 'a folder of its own that no one else can enter')
            self.assert_merged_outside_the_cache()
            order.clear()
            modes.clear()

    # --- #465 item 2: what a download from scratch still failed with is kept next to STATE, not in the cache ----------
    def test_a_record_inside_the_cache_is_never_read(self):
        """An older queue kept the record in the cache (queue-fsck-known), where a job that can write the cache
        could plant one with the right lines: the queue then stopped and asked for a person without a download."""
        self.plant()
        self.assertTrue(self.q.objects_problem())
        with open(os.path.join(self.q.cache, 'queue-fsck-known'), 'w') as f:
            f.write(self.q.fsck_said)
        for again in range(2):
            self.run_again()
            same, out = self.same_change()
            self.assertIs(same, False, out)
            self.assertNotIn('a person must look', out)
            (self.assertNotIn if again else self.assertIn)('rebuilding it', out)
        self.assertFalse(os.path.lexists(self.q.known))

    def test_only_the_queues_own_record_stops_a_download(self):
        self.odd_base()   # as a newer git's fsck may refuse what no FSCK_IGNORE id names
        fetches = []
        real_fetch = Q.Queue.fetch

        def fetch(q, *a):
            fetches.append(a)
            return real_fetch(q, *a)

        def run():
            fetches.clear()
            self.run_again()
            same, out = self.same_change()
            self.assertIsNone(same, out)
            return out
        with unittest.mock.patch.object(Q, 'FSCK_IGNORE', ()), \
                unittest.mock.patch.object(Q.Queue, 'fetch', fetch), \
                unittest.mock.patch.object(Q, 'holds', side_effect=AssertionError('merged in a broken cache')):
            run()
            record, inside = self.q.known, os.path.join(self.q.cache, 'queue-fsck-known')
            self.assertEqual(record, self.q.state + '.fsck-known', 'next to STATE')
            self.assertFalse(os.path.lexists(inside), 'nothing of the queue in the cache but git\'s files')

            def others_can_write(_):
                os.chmod(record, 0o666)

            def a_link(_):
                os.replace(record, record + '.real')
                os.symlink(record + '.real', record)

            def someone_elses(undo):   # by inode, so only for this subtest: a later record may get the same inode
                info = os.stat(record)
                real_fstat = os.fstat

                def fstat(fd):
                    got = real_fstat(fd)
                    if (got.st_dev, got.st_ino) != (info.st_dev, info.st_ino):
                        return got
                    return os.stat_result((*got[:4], got.st_uid + 1, *got[5:]))
                undo.enter_context(unittest.mock.patch.object(Q.os, 'fstat', fstat))

            def an_older_queues(_):   # the old place: ignored, so one more download, then kept in the new place
                os.replace(record, inside)

            def a_fifo_fed_the_same_lines(_):   # this user's, mode 0600, and a writer that says what the queue wrote
                with open(record, 'rb') as f:
                    said = f.read()
                os.remove(record)
                self.feed_fifo(record, said)
            for spoil in (others_can_write, a_link, someone_elses, an_older_queues, a_fifo_fed_the_same_lines):
                with self.subTest(spoil=spoil.__name__), contextlib.ExitStack() as undo:
                    self.assertIn('the same way', run())
                    self.assertEqual(len(fetches), 1, 'the record as the queue wrote it: no download')
                    spoil(undo)
                    self.assertIn('rebuilding it', run())
                    self.assertEqual(len(fetches), 2, 'no record of the queue\'s own: one download from scratch')
                    self.assertEqual(os.lstat(record).st_mode & 0o7777, 0o600, 'written again, a file of its own')
                    self.assertTrue(stat.S_ISREG(os.lstat(record).st_mode), 'a regular file, never a link or a FIFO')
                    self.assertFalse(os.path.lexists(inside))

    def feed_fifo(self, path, said):
        """A FIFO at `path` (this user's, mode 0600) that already holds `said`, with both ends kept open."""
        os.mkfifo(path, 0o600)
        ends = [os.open(path, os.O_RDONLY | os.O_NONBLOCK)]
        ends.append(os.open(path, os.O_WRONLY))
        for fd in ends:
            self.addCleanup(os.close, fd)
        os.write(ends[1], said)

    def known_soon(self, seconds=15):
        """known_broken()'s answer; fails when it has none after `seconds` (and then lets the reader go)."""
        got = []
        reader = threading.Thread(target=lambda: got.append(self.q.known_broken()), daemon=True)
        reader.start()
        reader.join(seconds)
        if reader.is_alive():
            os.close(os.open(self.q.known, os.O_WRONLY))   # a writer ends the open() it waits in
            reader.join(seconds)
            self.fail(f'known_broken still waited after {seconds} s: with STATE.lock held, no run of the queue starts')
        return got[0]

    def test_a_fifo_as_the_record_is_not_waited_for(self):   # trust lens 1: the open must not block
        """A plain open() of a FIFO waits until someone opens it for writing: for ever, while the run holds
        STATE.lock. The record is opened without waiting, and a FIFO is no record."""
        os.makedirs(os.path.dirname(self.q.known), exist_ok=True)
        os.mkfifo(self.q.known, 0o600)
        self.assertIsNone(self.known_soon())
        self.run_again()   # and in a run: no record, so the answer as without one, and nothing written through it
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertFalse(os.path.lexists(self.q.known), 'a healthy check deletes it')

    def test_only_a_regular_file_is_a_record(self):   # state lens nit 4 / trust lens 1
        said = 'error: what an earlier download said'
        Q.write_text(self.q.known, said)
        self.assertEqual(self.known_soon(), said, 'the record as the queue wrote it: the test reads nothing')
        os.remove(self.q.known)
        self.feed_fifo(self.q.known, said.encode())   # a FIFO whose writer gives the right lines
        self.assertIsNone(self.known_soon())
        os.remove(self.q.known)
        os.mkdir(self.q.known, 0o700)
        self.assertIsNone(self.known_soon())

    def test_a_healthy_check_drops_an_old_record(self):   # old state: the record of a cache that is healthy now
        Q.write_text(self.q.known, 'error: what an earlier download said')
        self.run_again()
        same, out = self.same_change()
        self.assertIs(same, False, out)
        self.assertFalse(os.path.lexists(self.q.known))
        self.run_again()   # and again with none there
        self.assertIs(self.same_change()[0], False)


class Conflict(unittest.TestCase):
    """An armed PR that conflicts with its base (merge state DIRTY) cannot merge, the queue cannot update it, and
    GitHub leaves auto-merge on without a word. It is told once per head and passed over; before, only the run log
    said it."""
    H, NEW = 'd4' * 20, 'e5' * 20

    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-conflict-')
        self.addCleanup(shutil.rmtree, d, True)
        self.q = make_queue(d)

    @staticmethod
    def listed(n, state, head, runs=()):
        return {'number': n, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': state,
                'createdAt': f'2026-11-07T00:00:0{n}Z', 'statusCheckRollup': RedChecks.rollup(*runs), 'headRefOid': head,
                'baseRefName': 'main'}

    def sweep(self, comments=(), head=None, dry=False, fail=(), now=None, runs=(), state='DIRTY'):
        """PR 7 (older, `state`) and PR 8 (behind). now: what `gh pr view 7` shows when the notice is written, if
        other than the list (a push, a resolved conflict, auto-merge turned off)."""
        self.posted, self.updated, self.calls = [], [], []
        head = head or self.H
        listed = [self.listed(7, state, head, runs), self.listed(8, 'BEHIND', 'f6' * 20)]

        def gh(*a):
            self.calls.append(a)
            if listing(a):
                return open_page(listed)
            if a[:3] == ('pr', 'view', '7'):
                if 'view' in fail:
                    return failed('boom')
                shown = {'headRefOid': head, 'mergeStateStatus': 'DIRTY', 'autoMergeRequest': {'m': 1},
                         'comments': [own(c) for c in comments], **(now or {})}
                asked = a[a.index('--json') + 1].split(',')   # gh prints only what was asked for
                return ok(json.dumps({k: v for k, v in shown.items() if k in asked}))
            if a[:3] == ('pr', 'comment', '7'):
                self.posted.append(a[-1])
                return failed('boom') if 'comment' in fail else ok()
            raise AssertionError(a)
        self.q.gh = self.q.gh_write = gh
        self.q.update = lambda n, d: self.updated.append(n) or 0
        code, self.out = run_quiet(self.q.run, dry)
        return code

    def test_a_conflicted_armed_pr_is_told_and_the_queue_moves_on(self):
        self.assertEqual(self.sweep(), 0)
        self.assertEqual(self.posted, [
            f'pr_queue: merge conflict with main on {self.H[:12]}, so this armed PR waits and the queue passes over '
            'it. GitHub cannot merge it and the queue cannot update it: merge main into it, resolve the conflict and '
            'push (`tool push`).'])
        self.assertEqual(self.updated, [8], 'the next PR is not held up')
        self.assertIn('skip #7: merge conflict with main', self.out)

    def test_it_is_told_once_per_head(self):   # runs again: every push to the base starts a run
        self.sweep()
        first = self.posted[0]
        self.sweep(comments=['an older comment', first])
        self.assertEqual((self.posted, self.updated), ([], [8]))
        self.sweep(comments=[first], head=self.NEW)
        self.assertEqual(len(self.posted), 1, 'a new head that still conflicts is a new message')
        self.assertIn(self.NEW[:12], self.posted[0])

    def test_only_the_queues_own_comment_counts_as_told(self):   # anyone can post a copy of the mark
        self.sweep()
        first = self.posted[0]
        for copy in ({'body': first, 'viewerDidAuthor': False}, {'body': first},
                     {'body': '> ' + first, 'viewerDidAuthor': True}):
            with self.subTest(copy=copy):
                self.sweep(comments=[copy])
                self.assertEqual(self.posted, [first], 'a copy of the mark silenced the queue')

    def test_a_red_notice_of_the_same_head_does_not_count_as_told(self):   # PRs the older queue already wrote on
        red = f'pr_queue: required check build is red on {self.H[:12]}, so this armed PR waits and the queue passes over it.'
        self.sweep(comments=[red])
        self.assertEqual(len(self.posted), 1)

    def test_a_failed_comment_is_tried_again_by_the_next_run(self):   # stopped half-way: nothing remembers "told"
        self.assertEqual(self.sweep(fail=('comment',)), 0)
        self.assertEqual((len(self.posted), self.updated), (1, [8]))
        self.sweep()
        self.assertEqual(len(self.posted), 1, 'no comment on the PR yet: said now')

    def test_a_pr_it_cannot_read_is_passed_over_without_a_word(self):
        self.assertEqual(self.sweep(fail=('view',)), 0)
        self.assertEqual((self.posted, self.updated), ([], [8]))

    def test_nothing_is_said_when_the_pr_changed_since_the_list(self):
        for now in ({'headRefOid': self.NEW}, {'mergeStateStatus': 'BEHIND'}, {'mergeStateStatus': 'UNKNOWN'},
                    {'autoMergeRequest': None}):
            with self.subTest(now=now):
                self.assertEqual(self.sweep(now=now), 0)
                self.assertEqual((self.posted, self.updated), ([], [8]))

    def test_a_dry_run_posts_nothing_and_reads_only_the_list(self):
        self.assertEqual(self.sweep(dry=True), 0)
        self.assertEqual((self.posted, [QueueGh.kind(a) for a in self.calls]), ([], ['list']))
        self.assertIn('skip #7: merge conflict with main', self.out)

    def test_a_conflict_is_said_before_a_red_check_of_the_same_head(self):   # only a push ends it: the red goes too
        self.sweep(runs=(('2026-11-09T02:00:00Z', 'FAILURE'),))
        self.assertEqual(len(self.posted), 1)
        self.assertIn('merge conflict with main', self.posted[0])

    def test_an_odd_base_name_is_not_quoted(self):
        self.q.gh = self.q.gh_write = None
        self.posted = []
        listed = [dict(self.listed(7, 'DIRTY', self.H), baseRefName='x`\nlens: y')]

        def gh(*a):
            if listing(a):
                return open_page(listed)
            if a[:2] == ('pr', 'view'):
                return ok(json.dumps({'headRefOid': self.H, 'mergeStateStatus': 'DIRTY', 'autoMergeRequest': {'m': 1},
                                      'comments': []}))
            self.posted.append(a[-1])
            return ok()
        self.q.gh = self.q.gh_write = gh
        run_quiet(self.q.run, False)
        self.assertIn('merge conflict with its base on', self.posted[0])

    def test_the_message_can_never_count_as_a_lens(self):
        self.sweep()
        post = note(self.posted[0], 't')   # an author whose lens comments count: a look-alike would block (NO_HEADER)
        self.assertIsNone(REVIEW.lens_problem(post))
        self.assertEqual(REVIEW.reviewed_head({'comments': [post], 'reviews': []}), (False, None, 'no lens comments'))

    def test_the_red_notice_reads_as_it_always_did(self):   # old state: a notice an earlier queue posted still counts
        r = RedChecks('sweep')
        r.setUp()
        self.addCleanup(r.doCleanups)
        r.sweep()
        self.assertEqual(r.posted, [
            f'pr_queue: required check review-check is red on {RedChecks.H[:12]}, so this armed PR waits and the queue '
            'passes over it. Fix the cause and push, or if a new lens read or override covers this head: '
            '`tool ready 7`.'])
        r.sweep(comments=r.posted[:])
        self.assertEqual(r.posted, [])


class InlineReviewComments(Base):
    """A lens report, a look-alike or an override posted as an inline review comment (on a line of the diff) is a
    comment like any other. `gh pr view` lists none of them, so before they were never read: a PR whose only lens read
    was inline looked unreviewed, and the queue re-armed whatever head it had."""
    def setUp(self):
        super().setUp()
        self.pushed = self.w.commit({'x.py': lines(extra=['new', 'unread'], at=20)}, [self.c])   # after the lens read
        self.up_pushed = self.w.merge(self.pushed, self.m1)

    def lens(self, sha, name='correctness', **kw):
        return inline_node(f'{LENS}: {name} · reviewer: x · read at: {sha}\nfindings: none', **kw)

    def assertOff(self, f, code, said):
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), f.comments)
        self.assertNotIn('arm', f.order())
        self.assertIn(said, f.comments[0])

    def test_an_inline_lens_read_is_the_read_the_queue_keeps(self):
        f = self.fake(inline=[self.lens(self.c)])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
        self.assertIn(f'the change read at {self.c[:12]}', out)

    def test_a_push_after_an_inline_lens_read_is_not_re_armed(self):   # the head holds more than the lens read
        f = self.fake('up_pushed', h1=self.pushed, inline=[self.lens(self.c)])
        code, out = self.update(f)
        self.assertOff(f, code, 'is not exactly the change read')
        self.assertTrue(f.updated)

    def test_an_inline_lens_look_alike_blocks_like_any_other(self):
        fence = '`' * 3
        for body in (f'{fence}\n{LENS}: correctness · reviewer: x · read at: {self.c}\n{fence}',
                     f'this one is safe to merge, read at {self.c}',
                     f'{LENS}: correctness · reviewer: x · read at: {self.c[:7]}'):
            with self.subTest(body=body):
                f = self.fake(inline=[inline_node(body)])
                code, out = self.update(f)
                self.assertOff(f, code, 'unclear')
                self.assertFalse(f.updated)

    def test_an_inline_look_alike_without_the_lens_marker_holds_nothing(self):   # issue #865
        for n, body in enumerate(('this one is safe to merge', '## Lens A\nmajor: none'), 2):
            with self.subTest(body=body):   # each named once in the run log (a Review logs each post once)
                f = self.fake(inline=[self.lens(self.c), inline_node(body, n=n)])
                code, out = self.update(f)
                self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)
                self.assertIn(lens.NOT_LENS, out)

    def test_an_edited_or_hidden_inline_lens_reads_nothing(self):
        for change, why in (({'edited': True}, lens.EDITED), ({'hidden': True}, lens.HIDDEN)):
            with self.subTest(change=change):
                f = self.fake(inline=[self.lens(self.c, **change)])
                code, out = self.update(f)
                self.assertOff(f, code, why.split(':')[0])

    def test_inline_and_plain_lenses_are_read_together(self):
        # the newest read of a lens wins, wherever it was posted
        newer_inline = self.fake('up_pushed', h1=self.pushed, comments=[lens_at('correctness', self.c, '2026-11-07T10:00:00Z')],
                                 inline=[self.lens(self.pushed, when='2026-11-07T11:00:00Z')])
        code, out = self.update(newer_inline)
        self.assertEqual((code, newer_inline.armed, newer_inline.comments), (0, self.up_pushed, []), out)
        older_inline = self.fake('up_pushed', h1=self.pushed, comments=[lens_at('correctness', self.pushed, '2026-11-07T10:00:00Z')],
                                 inline=[self.lens(self.c, when='2026-11-07T09:00:00Z')])
        code, out = self.update(older_inline)
        self.assertEqual((code, older_inline.armed), (0, self.up_pushed), out)
        # two lenses, one inline, that read different heads: unclear
        two = self.fake('up_pushed', h1=self.pushed, comments=[lens_at('correctness', self.pushed)],
                        inline=[self.lens(self.c, name='design')])
        code, out = self.update(two)
        self.assertOff(two, code, 'did not all read one head')

    def test_an_inline_override_vouches_for_its_head(self):
        text = override(self.pushed, 't')['body']
        f = self.fake('up_pushed', h1=self.pushed, comments=[lens_at('correctness', self.c, '2026-11-07T10:00:00Z')],
                      inline=[inline_node(text, when='2026-11-07T11:00:00Z')])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up_pushed, []), out)
        for change in ({'edited': True}, {'hidden': True}, {'association': 'COLLABORATOR'}, {'typename': 'Bot'}):
            with self.subTest(change=change):   # only the override's own author, unedited and shown
                f = self.fake('up_pushed', h1=self.pushed, comments=[lens_at('correctness', self.c, '2026-11-07T10:00:00Z')],
                              inline=[inline_node(text, when='2026-11-07T11:00:00Z', **change)])
                code, out = self.update(f)
                self.assertOff(f, code, 'is not exactly the change read')

    def test_a_strangers_or_a_bots_inline_comment_neither_reads_nor_blocks(self):   # anyone can review a public PR
        for who in ({'association': 'NONE', 'login': 'stranger'}, {'association': 'CONTRIBUTOR', 'login': 'stranger'},
                    {'typename': 'Bot', 'login': 'some-app'}, {'login': 'review-bot'}):
            with self.subTest(who=who):
                f = self.fake('up_pushed', h1=self.pushed, inline=[self.lens(self.c, **who),
                                                                   inline_node('safe to merge', **who)])
                code, out = self.update(f)
                self.assertEqual((code, f.armed, f.comments), (0, self.up_pushed, []), out)

    def test_an_inline_comment_of_an_unsubmitted_review_is_not_posted_yet(self):   # PENDING: only its author sees it
        f = self.fake('up_pushed', h1=self.pushed, inline=[self.lens(self.c, state='PENDING')])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up_pushed, []), out)

    def test_plain_review_talk_on_a_line_changes_nothing(self):   # the usual inline comment
        f = self.fake(inline=[inline_node('nit: rename this'), inline_node('why not a set here?', n=2)])
        code, out = self.update(f)
        self.assertEqual((code, f.armed, f.comments), (0, self.up, []), out)

    def test_inline_comments_that_cannot_be_read_change_nothing(self):   # also for a PR gh lists no review for
        f = self.fake(flags=[failed('HTTP 502')])
        code, out = self.update(f)
        self.assertEqual((code, f.order(), f.armed, f.comments), (1, [], self.c, []), out)
        self.assertIn('nothing changed', out)
        self.assertFalse(self.plan_exists())

    def test_a_stopped_run_reads_the_inline_comments_again_before_it_rearms(self):   # recover(): the review as it is now
        f = self.fake('up_pushed', h1=self.pushed, kill_at='update')
        with self.assertRaises(Killed):
            self.update(f)   # no lens comments yet: the plan stores the head as the read
        self.assertTrue(self.plan_exists())
        f.kill_at, f.inline = None, [self.lens(self.c)]   # posted meanwhile: the lens read less than the head holds
        code, out = run_quiet(self.q.recover)
        self.assertEqual((code, f.armed, len(f.comments)), (0, None, 1), out)
        self.assertIn('could not be shown to be the change read', f.comments[0])
        self.assertFalse(self.plan_exists())

    def test_the_inline_comments_reach_the_rules_with_their_own_flags_and_time(self):
        f = self.fake(inline=[self.lens(self.c, when='2026-11-07T12:00:00Z', n=5)])
        self.q.gh = self.q.gh_write = f
        pr = self.q.view(7, reviews=True)
        self.assertEqual(pr[lens.REVIEW_COMMENTS], [{
            'body': f'{LENS}: correctness · reviewer: x · read at: {self.c}\nfindings: none',
            'createdAt': '2026-11-07T12:00:00Z', 'author': {'__typename': 'User', 'login': 'owner'},
            'authorAssociation': 'OWNER', 'includesCreatedEdit': False, 'isMinimized': False,
            'url': 'https://x/pull/7#discussion_r5'}], 'the time it was published, not drafted')
        self.assertNotIn(lens.REVIEW_COMMENTS, self.q.view(7), 'a plain view reads no reviews')


class InlineCommentsQuery(ReviewFlagsQuery):
    """review_flags' inline comments: every page of every review, and any doubt is a failure of the whole read."""
    test_more_than_100_reviews_are_read_page_by_page = test_any_page_that_fails_fails_the_whole_read = None
    test_a_next_page_without_a_new_cursor_fails = None
    test_a_node_without_both_flags_is_left_out = None   # the flags' own tests run once, in ReviewFlagsQuery

    def bodies(self):
        return [c['body'] for c in self.inline]

    def test_the_query_asks_for_what_the_rules_read(self):
        for field in ('state', 'body', 'createdAt', 'publishedAt', 'includesCreatedEdit', 'isMinimized', 'url',
                      'authorAssociation', 'author{__typename login}'):
            self.assertIn(field, Q.INLINE_COMMENTS)
        for query in (Q.REVIEW_FLAGS_QUERY, Q.MORE_COMMENTS_QUERY):
            self.assertIn('comments(first:100', query)
            self.assertIn(Q.INLINE_COMMENTS, query)

    def test_a_review_with_more_than_100_inline_comments_is_read_page_by_page(self):
        nodes = [inline_node(f'c{i}', n=i) for i in range(250)]
        (flags, why), calls = self.read(flags_page(gh_review('x', 't'), inline=nodes[:100], inline_more='i1'),
                                        more_comments_page(nodes[100:200], more='i2'), more_comments_page(nodes[200:]))
        self.assertIsNone(why)
        self.assertEqual(self.bodies(), [f'c{i}' for i in range(250)])
        self.assertEqual(set(flags), {'PRR_1', 'PRR_inline'})
        for call, after in zip(calls[1:], ('i1', 'i2')):
            self.assertIn(f'query={Q.MORE_COMMENTS_QUERY}', call)
            self.assertIn('id=PRR_inline', call)
            self.assertIn(f'after={after}', call)

    def test_more_reviews_and_more_inline_comments_are_both_read(self):
        (flags, why), calls = self.read(
            flags_page(gh_review('x', 't', 1), inline=[inline_node('a')], inline_more='i1', more='r1'),
            flags_page(gh_review('x', 't', 2)), more_comments_page([inline_node('b')]))
        self.assertEqual((why, set(flags), sorted(self.bodies())), (None, {'PRR_1', 'PRR_2', 'PRR_inline'}, ['a', 'b']))
        self.assertEqual(len(calls), 3)

    def test_any_page_of_inline_comments_that_fails_fails_the_whole_read(self):
        for second in (failed('HTTP 502'), ok('{}'), ok('null'), ok('{"data": {"node": null}}'),
                       ok('{"data": {"node": {}}}'), ok('{"data": {"node": {"comments": {"nodes": []}}}}'),
                       ok(json.dumps({'errors': [{'message': 'x'}], **json.loads(more_comments_page().stdout)}))):
            with self.subTest(second=second):
                (flags, why), _ = self.read(flags_page(inline=[inline_node('a')], inline_more='i1'), second)
                self.assertIsNone(flags)
                self.assertTrue(why)

    def test_a_next_page_of_inline_comments_without_a_new_cursor_fails(self):
        for cursor in ('', 'i1'):   # issue #65: GitHub repeats the token: stop at once, not after REVIEW_PAGES calls
            pages = [flags_page(inline=[inline_node('a')], inline_more='i1')] + \
                [more_comments_page([inline_node('b')], more=cursor)] * Q.REVIEW_PAGES
            (flags, why), calls = self.read(*pages)
            self.assertIsNone(flags, cursor)
            self.assertIn('no next page', why)
            self.assertEqual(len(calls), 2, cursor)
        (flags, why), _ = self.read(flags_page(inline=[inline_node('a')], inline_more=''))
        self.assertIsNone(flags)

    def test_a_next_page_of_inline_comments_with_a_null_cursor_fails(self):   # endCursor is nullable
        for pages in ([flags_page(inline=[inline_node('a')], inline_more=NO_CURSOR)],
                      [flags_page(inline=[inline_node('a')], inline_more='i1'),
                       more_comments_page([inline_node('b')], more=NO_CURSOR)]):
            (flags, why), calls = self.read(*pages)
            self.assertIsNone(flags, len(pages))
            self.assertIn('no next page', why)
            self.assertEqual(len(calls), len(pages))

    def test_more_pages_than_the_limit_fail(self):
        pages = [flags_page(inline=[inline_node('a')], inline_more='i0')] + \
            [more_comments_page([inline_node('b')], more=f'i{i}') for i in range(1, Q.REVIEW_PAGES + 1)]
        (flags, why), calls = self.read(*pages)
        self.assertIsNone(flags)
        self.assertEqual(len(calls), Q.REVIEW_PAGES)
        self.assertIn('not all read', why)

    def edited_page(self, change):
        page = json.loads(flags_page(gh_review('x', 't'), inline=[inline_node('a'), inline_node('b', n=2)]).stdout)
        change(page['data']['repository']['pullRequest']['reviews']['nodes'])
        return ok(json.dumps(page))

    def test_an_answer_that_is_not_what_was_asked_for_fails_the_whole_read(self):   # never a comment gone missing
        def drop(key):
            return lambda nodes: nodes[1]['comments']['nodes'][0].pop(key)

        def put(key, value):
            return lambda nodes: nodes[1]['comments']['nodes'][0].update({key: value})
        changes = [drop(k) for k in ('state', 'body', 'createdAt', 'includesCreatedEdit', 'isMinimized', 'url',
                                     'authorAssociation')]
        changes += [put('includesCreatedEdit', None), put('isMinimized', 'no'), put('body', None), put('state', None),
                    lambda nodes: nodes[1]['comments']['nodes'].append(None),
                    lambda nodes: nodes[0].pop('comments'), lambda nodes: nodes[0].update(comments=None),
                    lambda nodes: nodes[0].update(comments={'nodes': []}),
                    lambda nodes: nodes[1]['comments'].update(nodes=None),
                    lambda nodes: nodes[1]['comments'].update(pageInfo={'hasNextPage': None}),
                    lambda nodes: nodes.append(None), lambda nodes: nodes.append('x')]
        for i, change in enumerate(changes):
            with self.subTest(i=i):
                (flags, why), _ = self.read(self.edited_page(change))
                self.assertIsNone(flags)
                self.assertIn('GitHub gave no list', why)

    def test_a_deleted_account_and_a_draft_time_are_read_as_they_are(self):
        def change(nodes):
            nodes[1]['comments']['nodes'][0].update(author=None, publishedAt=None)
        (flags, why), _ = self.read(self.edited_page(change))
        self.assertIsNone(why)
        self.assertEqual((self.inline[0]['author'], self.inline[0]['createdAt']), (None, '2026-11-01T00:00:00Z'))

    def test_the_inline_comments_of_a_review_without_flags_are_still_read(self):   # gh pr view lists none of them
        def change(nodes):
            nodes[1].pop('includesCreatedEdit')
        (flags, why), _ = self.read(self.edited_page(change))
        self.assertEqual((set(flags), why, self.bodies()), ({'PRR_1'}, None, ['a', 'b']))

    def test_more_inline_comments_of_a_review_without_an_id_fail(self):   # nothing to ask for the next page with
        def change(nodes):
            nodes[1]['comments']['pageInfo'].update(hasNextPage=True, endCursor='i1')
            nodes[1].pop('id')
        (flags, why), calls = self.read(self.edited_page(change))
        self.assertEqual((flags, len(calls)), (None, 1))

    def test_an_unsubmitted_reviews_inline_comment_is_left_out(self):
        (flags, why), _ = self.read(flags_page(inline=[inline_node('a', state='PENDING'), inline_node('b', n=2)]))
        self.assertEqual((why, self.bodies()), (None, ['b']))

    def test_no_reviews_at_all_reads_as_none(self):   # empty state
        (flags, why), calls = self.read(flags_page())
        self.assertEqual((flags, self.inline, why, len(calls)), ({}, [], None, 1))


# --- what the port adds ----------------------------------------------------------------------------------------------
class Arm(unittest.TestCase):
    def armed_with(self, **change):
        d = tempfile.mkdtemp(prefix='pr-queue-arm-')
        self.addCleanup(shutil.rmtree, d, True)
        q = make_queue(d, config.parse(json.dumps({**CFG_RAW, **change})))
        calls = []
        q.gh = q.gh_write = lambda *a: calls.append(a) or ok()
        q.arm(7, H1)
        return calls[0]

    def test_the_merge_method_comes_from_the_config_and_the_queue_never_deletes_a_branch(self):
        self.assertEqual(self.armed_with(), ('pr', 'merge', '7', '--repo', REPO, '--auto', '--squash',
                                             '--match-head-commit', H1))
        self.assertEqual(self.armed_with(merge_method='merge', delete_branch=False),
                         ('pr', 'merge', '7', '--repo', REPO, '--auto', '--merge', '--match-head-commit', H1))
        self.assertIn('--rebase', self.armed_with(merge_method='rebase'))
        self.assertNotIn('--delete-branch', self.armed_with(delete_branch=True))


class StackedGitHub:
    """GitHub and gh for open PRs stacked on each other, as they treat a branch delete. `gh pr merge --auto` on a PR
    GitHub can merge at once merges it directly, and with --delete-branch gh then deletes the head with the token: GitHub
    CLOSES every open PR whose base it was (events base_ref_deleted, closed). The repository's own "Automatically delete
    head branches" setting (`setting`) first retargets those PRs to the merged PR's base, then deletes. A PR that cannot
    merge yet is only armed; GitHub merges it later (merge_armed) and only the setting deletes. gh's merge of a PR that
    is already merged (a run that still saw it open) merges nothing, but with --delete-branch it still deletes the head
    with the token."""
    def __init__(self, prs, setting=True):
        self.prs = {n: dict(head=h, base=b, state='OPEN', armed=False) for n, (h, b) in prs.items()}
        self.branches = {p['head'] for p in self.prs.values()} | {'main'}
        self.setting, self.calls = setting, []

    def delete(self, branch, by_setting):
        for p in self.prs.values():
            if p['state'] == 'OPEN' and p['base'] == branch:
                if by_setting:
                    p['base'] = self.merged_base
                else:
                    p['state'] = 'CLOSED'
        self.branches.discard(branch)

    def merge(self, n, token_delete):
        p = self.prs[n]
        p['state'], self.merged_base = 'MERGED', p['base']
        if token_delete and p['head'] in self.branches:   # gh's own delete runs right after its merge call returns
            self.delete(p['head'], by_setting=False)
        if self.setting and p['head'] in self.branches:
            self.delete(p['head'], by_setting=True)

    def merge_armed(self):
        for n, p in self.prs.items():
            if p['state'] == 'OPEN' and p['armed']:
                self.merge(n, token_delete=False)

    def __call__(self, *a):
        self.calls.append(a)
        n = int(a[2])
        if a[:2] == ('pr', 'merge') and '--auto' in a:
            if self.prs[n]['state'] == 'MERGED':   # "already merged": no merge, but gh's branch delete still runs
                if '--delete-branch' in a and self.prs[n]['head'] in self.branches:
                    self.delete(self.prs[n]['head'], by_setting=False)
            elif self.prs[n]['base'] == 'main':   # up to date and green: gh merges now instead of arming
                self.merge(n, token_delete='--delete-branch' in a)
            else:
                self.prs[n]['armed'] = True
        return ok()


class StackedPrsAreRetargetedNeverClosed(unittest.TestCase):
    """A PR stacked on another (#2 on #1's branch, #3 on #2's) must survive #1's merge: GitHub's setting retargets it
    to main. Before, the queue armed with --delete-branch; on a PR GitHub could merge at once gh merged it and deleted
    the branch with the token, and GitHub closed the PR stacked on it."""
    def queue(self, gh, delete_branch=True):
        d = tempfile.mkdtemp(prefix='pr-queue-stack-')
        self.addCleanup(shutil.rmtree, d, True)
        q = make_queue(d, config.parse(json.dumps({**CFG_RAW, 'delete_branch': delete_branch})))
        q.gh = q.gh_write = gh
        return q

    def test_a_stacked_child_is_retargeted_by_githubs_setting_not_closed(self):
        gh = StackedGitHub({1: ('work/a', 'main'), 2: ('work/b', 'work/a')})
        self.queue(gh).arm(1, H1)
        self.assertEqual(gh.prs[1]['state'], 'MERGED')
        self.assertEqual((gh.prs[2]['state'], gh.prs[2]['base']), ('OPEN', 'main'), 'the stacked PR was closed')
        self.assertNotIn('work/a', gh.branches, "GitHub's setting still deletes the merged branch")

    def test_a_chain_of_three_survives_each_merge_in_turn(self):
        gh = StackedGitHub({1: ('work/a', 'main'), 2: ('work/b', 'work/a'), 3: ('work/c', 'work/b')})
        q = self.queue(gh)
        q.arm(1, H1)
        self.assertEqual([(gh.prs[n]['state'], gh.prs[n]['base']) for n in (2, 3)], [('OPEN', 'main'), ('OPEN', 'work/b')])
        q.arm(2, H2)
        self.assertEqual((gh.prs[3]['state'], gh.prs[3]['base']), ('OPEN', 'main'))
        q.arm(3, H3)
        self.assertEqual([gh.prs[n]['state'] for n in (1, 2, 3)], ['MERGED'] * 3)

    def test_an_armed_parent_merged_later_by_github_leaves_the_child_open(self):
        gh = StackedGitHub({1: ('work/a', 'release'), 2: ('work/b', 'work/a')})
        gh.branches.add('release')
        self.queue(gh).arm(1, H1)   # not mergeable at once: armed only
        gh.merge_armed()
        self.assertEqual((gh.prs[2]['state'], gh.prs[2]['base']), ('OPEN', 'release'))

    def test_without_the_setting_the_branch_stays_and_the_child_stays_open(self):   # the queue deletes nothing itself
        gh = StackedGitHub({1: ('work/a', 'main'), 2: ('work/b', 'work/a')}, setting=False)
        self.queue(gh).arm(1, H1)
        self.assertIn('work/a', gh.branches)
        self.assertEqual((gh.prs[2]['state'], gh.prs[2]['base']), ('OPEN', 'work/a'))

    def test_arming_again_after_github_merged_it_deletes_nothing_and_closes_nothing(self):   # runs again (#253)
        # #1 is armed only; GitHub merges it later and, with the setting off, its branch stays. A run that still saw #1
        # open arms it again: gh finds it merged, and with --delete-branch it would delete the branch with the token
        # and close #2. The first arm cannot delete (not mergeable at once), so only the second arm is tested here.
        gh = StackedGitHub({1: ('work/a', 'release'), 2: ('work/b', 'work/a')}, setting=False)
        gh.branches.add('release')
        q = self.queue(gh)
        q.arm(1, H1)
        gh.merge_armed()
        self.assertEqual((gh.prs[1]['state'], gh.prs[2]['state']), ('MERGED', 'OPEN'))
        q.arm(1, H1)
        self.assertIn('work/a', gh.branches, 'the second arm deleted the merged branch with the token')
        self.assertEqual((gh.prs[2]['state'], gh.prs[2]['base']), ('OPEN', 'work/a'), 'the stacked PR was closed')


class GitCalls(unittest.TestCase):
    def git_call(self, read=None, write=None, remote=None, job=None, args=('fetch', 'x'), fetch=True):
        d = tempfile.mkdtemp(prefix='pr-queue-git-')
        self.addCleanup(shutil.rmtree, d, True)
        q = make_queue(d, remote=remote)
        q.read_token, q.write_token = read, write
        seen = []
        env = {'GH_TOKEN': 'machine-token', 'GITHUB_TOKEN': 'other-token', Q.WRITE_TOKEN: 'pat-token', **(job or {})}
        with unittest.mock.patch.object(Q.subprocess, 'run', lambda argv, **kw: seen.append((argv, kw)) or ok()), \
                unittest.mock.patch.dict(os.environ, env):
            q.git(*args, fetch=fetch)
        (argv, kw), = seen
        return q, argv, kw['env']

    def test_the_caches_local_calls_run_no_program_of_the_job(self):   # #450 item 2: only the fetches keep any
        job = {k: 'job-' + k for k in Q.GIT_RUN}
        for args in (('merge-tree', '--write-tree', 'a', 'b'), ('cat-file', '-e', 'a'), ('rev-parse', 'HEAD')):
            with self.subTest(args[0]):
                q, argv, env = self.git_call('run-token', remote=f'https://github.com/{REPO}.git', job=job, args=args,
                                             fetch=False)
                self.assertEqual({k: env[k] for k in Q.GIT_RUN if k in env}, {})

    def test_a_fetch_with_no_login_says_so_by_name(self):   # #450 item 7: not just git's prompt error
        d = tempfile.mkdtemp(prefix='pr-queue-git-')
        self.addCleanup(shutil.rmtree, d, True)
        q = make_queue(d, remote=f'https://github.com/{REPO}.git')
        for err in ("fatal: could not read Username for 'https://github.com': terminal prompts disabled",
                    "remote: Invalid username or token.\nfatal: Authentication failed for 'https://github.com/o/r.git/'"):
            with self.subTest(err[:30]), unittest.mock.patch.object(q, 'git', lambda *a, **kw: failed(err)), \
                    unittest.mock.patch.object(q, 'own_cache', lambda: True):
                for _ in range(2):   # every run says the same
                    got, out = run_quiet(q.fetch, 'main', 7, 'a' * 40)
                    self.assertIsNone(got)
                    self.assertIn('git fetch failed', out)
                    self.assertIn('git found no login for GitHub', out)
                    self.assertIn('PR_QUEUE_READ_TOKEN', out)
        with unittest.mock.patch.object(q, 'git', lambda *a, **kw: failed('fatal: unable to access: Could not resolve '
                                                                           'host: github.com')), \
                unittest.mock.patch.object(q, 'own_cache', lambda: True):
            got, out = run_quiet(q.fetch, 'main', 7, 'a' * 40)
        self.assertNotIn('no login', out)   # a network error is not blamed on the login

    def test_only_the_queues_two_fetches_are_fetches(self):   # #450 item 2: Queue.fetch marks them, nothing else
        w = World()
        self.addCleanup(w.close)
        m0 = w.commit({'x': '0\n'})
        gone = w.commit({'x': 'gone\n'}, [m0])   # no ref reaches it: the second fetch, by sha
        w.set('refs/heads/main', m0)
        w.set('refs/pull/7/head', m0)
        q = make_queue(w.dir, remote=w.remote)   # a local path: a fetch keeps every GIT_RUN name
        exec_path = subprocess.run(['git', '--exec-path'], text=True, capture_output=True).stdout.strip()
        job = {'GIT_EXEC_PATH': exec_path, 'GIT_SSH_COMMAND': 'false', 'GIT_ALLOW_PROTOCOL': 'file'}
        seen, real = [], subprocess.run

        def run(argv, **kw):
            seen.append((argv, kw.get('env') or {}))
            return real(argv, **kw)
        with unittest.mock.patch.object(Q.subprocess, 'run', run), unittest.mock.patch.dict(os.environ, job), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertIs(q.fetch('main', 7, m0, gone), True, out.getvalue())
        fetches = [e for argv, e in seen if 'fetch' in argv]
        local = [(argv, e) for argv, e in seen if 'fetch' not in argv and 'init' not in argv]
        self.assertEqual(len(fetches), 2, seen)
        self.assertTrue(local, seen)
        for e in fetches:
            self.assertEqual({k: e[k] for k in Q.GIT_RUN if k in e}, job)
        for argv, e in local:
            self.assertEqual({k: e[k] for k in Q.GIT_RUN if k in e}, {}, argv)

    def test_the_fetches_run_gc_in_the_foreground(self):   # state lens 3: no detached gc races the git fsck
        w = World()
        self.addCleanup(w.close)
        m0 = w.commit({'x': '0\n'})
        gone = w.commit({'x': 'gone\n'}, [m0])
        w.set('refs/heads/main', m0)
        w.set('refs/pull/7/head', m0)
        q = make_queue(w.dir, remote=w.remote)
        seen, real = [], subprocess.run

        def run(argv, **kw):
            seen.append(argv)
            return real(argv, **kw)
        with unittest.mock.patch.object(Q.subprocess, 'run', run), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertIs(q.fetch('main', 7, m0, gone), True, out.getvalue())
        fetches = [a for a in seen if 'fetch' in a]
        self.assertEqual(len(fetches), 2, seen)
        for argv in fetches:
            before = argv[:argv.index('fetch')]
            for flag in ('gc.autoDetach=false', 'maintenance.autoDetach=false'):
                self.assertIn(flag, before)
                self.assertEqual(before[before.index(flag) - 1], '-c')

    def test_git_gets_the_login_from_gh_only_and_never_prompts(self):
        q, argv, env = self.git_call('run-token', 'pat-token')
        self.assertEqual(argv[:15], ['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                                     '-c', 'core.commitGraph=false', '-c', 'core.attributesFile=/dev/null',
                                     '--no-replace-objects', '-c', 'credential.https://github.com.helper=',
                                     '-c', 'credential.https://github.com.helper=!gh auth git-credential', '--git-dir'])
        self.assertEqual(argv[15:], [q.cache, 'fetch', 'x'])
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['GIT_ATTR_NOSYSTEM'], '1')

    def test_git_fetches_with_the_read_token_only(self):   # gh auth git-credential answers with GH_TOKEN
        q, argv, env = self.git_call('run-token', 'pat-token')
        self.assertEqual({k: env[k] for k in Q.TOKEN_VARS if k in env}, {'GH_TOKEN': 'run-token'})

    def test_with_no_read_token_git_gets_no_login_at_all(self):   # not the machine's gh login either
        q, argv, env = self.git_call()
        self.assertNotIn('credential.https://github.com.helper=!gh auth git-credential', argv)
        self.assertEqual([k for k in Q.TOKEN_VARS if k in env], [])

    def test_the_cache_fetches_from_github_with_no_program_of_the_job_but_gits_own(self):   # #442 item 2
        # Queue.remote is always https://github.com/...: ssh, a git:// proxy and a login prompt are never needed (the
        # login is gh's, or none at all), and git's default protocols allow https.
        job = {k: 'job-' + k for k in Q.GIT_RUN}
        self.assertEqual(Q.Queue(REPO, CFG, *('/nowhere',) * 3).remote, f'https://github.com/{REPO}.git')
        for read in ('run-token', None):
            with self.subTest(read=read):
                q, argv, env = self.git_call(read, remote=f'https://github.com/{REPO}.git', job=job)
                self.assertEqual({k: env[k] for k in Q.GIT_RUN if k in env}, {'GIT_EXEC_PATH': 'job-GIT_EXEC_PATH'})

    def test_the_empty_helper_resets_any_helper_the_machine_set(self):   # git's rule, checked on this git
        d = tempfile.mkdtemp(prefix='pr-queue-git-')
        self.addCleanup(shutil.rmtree, d, True)
        subprocess.run(['git', 'init', '-q', '--bare', d], check=True)
        r = subprocess.run(['git', '-c', 'credential.https://github.com.helper=store', *Q.GIT_AUTH, '--git-dir', d,
                            'config', '--get-all', 'credential.https://github.com.helper'], text=True, capture_output=True)
        self.assertEqual(r.stdout.splitlines(), ['store', '', '!gh auth git-credential'],
                         'the empty value must come after any machine helper and before gh: git then asks only gh')


class GitVersion(unittest.TestCase):
    @staticmethod
    def problem(out=None, exc=None):
        def run(argv, **kw):
            if exc:
                raise exc
            return ok(out)
        return Q.git_problem(run)

    def test_merge_tree_with_an_attribute_source_needs_2_43(self):   # #450 item 1: never silently without it
        # GIT_ATTR_SOURCE came in 2.41 (an older git ignores it: HEAD's or attr.tree's attributes would merge), and
        # merge-tree with an attribute source crashed until 2.43.
        for old in ('git version 2.34.1', 'git version 2.38.0', 'git version 2.40.1', 'git version 2.42.2'):
            with self.subTest(old):
                said = self.problem(old + '\n')
                self.assertIn('git 2.43 or newer is needed', said)
                self.assertIn('GIT_ATTR_SOURCE', said)
                self.assertIn(old[len('git version '):], said)
        for fine in ('git version 2.43.0', 'git version 2.47.1.windows.1', 'git version 3.0.0'):
            self.assertIsNone(self.problem(fine), fine)

    def test_no_git_or_odd_output_is_a_problem(self):
        self.assertIn('No such file', self.problem(exc=FileNotFoundError(2, 'No such file or directory')))
        self.assertIn('found: none', self.problem(''))
        self.assertIsNotNone(self.problem('version 9'))

    def test_this_git_is_new_enough(self):   # the tests above need merge-tree --write-tree too
        self.assertIsNone(Q.git_problem())

    def test_git_version_and_the_caches_git_init_get_no_token(self):   # local gits: no login, so no token at all
        env = {k: f'{k.lower()}-value' for k in Q.TOKEN_VARS}
        seen = []
        def run(argv, **kw):
            seen.append((argv, kw.get('env')))
            return ok('git version 2.47.0')
        d = tempfile.mkdtemp(prefix='pr-queue-env-')
        self.addCleanup(shutil.rmtree, d, True)
        q = make_queue(d)
        with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(Q.subprocess, 'run', run):
            Q.git_problem(run)
            q.own_cache()
        inits = [e for argv, e in seen if 'init' in argv]
        self.assertTrue(inits, seen)
        for argv, e in seen[:1] + [(None, e) for e in inits]:
            self.assertIsNotNone(e, 'a git without env= gets every token of this process')
            self.assertEqual([k for k in Q.TOKEN_VARS if k in e], [])


# --- two tokens: reads with the run's GITHUB_TOKEN, writes with the caller's token ----------------------------------
class OnlyWritesUseTheCallersToken(unittest.TestCase):
    """The caller's token (a fine-grained PAT) cannot read check results: a read moved to it fails quietly (the queue
    waits behind a PR it can no longer judge). So every call made with it is one of these, by its source."""
    WRITES = {('pr', 'comment'), ('pr', 'merge'), ('pr', 'update-branch'), ('run', 'rerun'), ('workflow', 'run'),
              ('api', '-X')}   # api -X PATCH: settle_never edits the queue's own notice

    def test_every_call_with_the_callers_token_is_a_write_or_the_one_view(self):
        import ast
        with open(Q.__file__, encoding='utf-8') as f:
            tree = ast.parse(f.read())
        writes, by_view = [], []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == 'gh_write':
                writes.append(tuple(a.value if isinstance(a, ast.Constant) else '?' for a in node.args[:2]))
            for kw in node.keywords:
                if isinstance(kw.value, ast.Attribute) and kw.value.attr in ('gh_write', 'write_token'):
                    by_view.append((getattr(f, 'attr', '?'), kw.arg, [k.arg for k in node.keywords]))
            if isinstance(f, ast.Attribute) and f.attr == 'run_gh' and node.args and \
                    isinstance(node.args[0], ast.Attribute) and node.args[0].attr == 'write_token':
                self.assertEqual(node.args[-1].value if isinstance(node.args[-1], ast.Constant) else None, 'write')
        self.assertTrue(writes)
        self.assertLessEqual(set(writes), self.WRITES, 'a call other than a write uses the caller\'s token')
        # The one read with it: tell's view (viewerDidAuthor needs the poster's login); VIEW asks for no check result.
        self.assertEqual(by_view, [('view', 'gh', ['gh'])])
        self.assertNotIn('statusCheckRollup', Q.VIEW)

PAT_CANNOT = ('GraphQL: Resource not accessible by personal access token (repository.pullRequests.nodes.0.'
              'statusCheckRollup.contexts.nodes.0)')
RUN_CANNOT = 'GraphQL: Resource not accessible by integration (enablePullRequestAutoMerge)'
WRITES = (('pr', 'merge'), ('pr', 'comment'), ('pr', 'update-branch'), ('pr', 'edit'), ('pr', 'close'),
          ('run', 'rerun'), ('workflow', 'run'))


def reads_checks(a):
    """A gh call that reads check runs or statuses (a fine-grained personal access token may not: GitHub has no Checks
    permission for it)."""
    text = ' '.join(a)
    return (a[:2] == ('pr', 'list') and 'statusCheckRollup' in text) or a[:2] in (('run', 'list'), ('pr', 'checks')) \
        or (a[:1] == ('api',) and ('check-runs' in text or 'statusCheckRollup' in text or '/statuses' in text))


class GitHubTokens:
    """GitHub's token rules around a fake gh: the personal access token cannot read check contexts, the run's
    GITHUB_TOKEN (read-only by the job's permissions) cannot write, and without `run_reads_checks` the run's token
    lacks the checks permission too. calls: (token, args) in order."""
    def __init__(self, fake, run_reads_checks=True):
        self.fake, self.run_reads_checks, self.calls = fake, run_reads_checks, []

    def as_token(self, token):
        def gh(*a):
            self.calls.append((token, a))
            if token == 'pat' and reads_checks(a):
                return failed(PAT_CANNOT)
            if token == 'run' and (a[:2] in WRITES or not self.run_reads_checks and reads_checks(a)):
                return failed(RUN_CANNOT.replace('enablePullRequestAutoMerge', 'statusCheckRollup'))
            return self.fake(*a)
        return gh

    def wire(self, q):
        q.gh, q.gh_write = self.as_token('run'), self.as_token('pat')

    def of(self, token):
        return [a for t, a in self.calls if t == token]


class TwoTokens(Base):
    """Every read uses the run's token and only writes use the caller's (the personal access token cannot read check
    runs: a caller's queue failed every run on its `gh pr list`). Each test fails when the queue reads with the PAT or
    writes with the run's token."""
    def queue_run(self, f, **kw):
        tokens = GitHubTokens(f, **kw)
        tokens.wire(self.q)
        code, out = run_quiet(self.q.main)
        return tokens, code, out

    def test_the_queue_updates_and_rearms_though_the_pat_cannot_read_checks(self):
        f = self.fake(polls=1)
        tokens, code, out = self.queue_run(f)
        self.assertEqual(code, 0, out)
        self.assertEqual(f.order(), ['list', 'disarm', 'update', 'arm'], out)
        self.assertEqual(f.armed, self.up)
        self.assertNotIn('Resource not accessible', out)

    def test_reads_never_use_the_pat(self):
        tokens, code, out = self.queue_run(self.fake())
        self.assertEqual(code, 0, out)
        self.assertEqual([QueueGh.kind(a) for a in tokens.of('pat')], ['disarm', 'update', 'arm'])
        self.assertTrue(any(listing(a) for a in tokens.of('run')))
        self.assertEqual([a for a in tokens.of('run') if a[:2] in WRITES], [])

    def test_the_branch_update_uses_the_pat(self):   # one by GITHUB_TOKEN would start no workflow
        tokens, code, out = self.queue_run(self.fake())
        self.assertIn(('pat', ('pr', 'update-branch', '7', '--repo', REPO)), tokens.calls)
        self.assertNotIn('update-branch', [a[1] for a in tokens.of('run')])

    def test_a_check_read_the_run_token_may_not_make_stops_the_run_and_changes_nothing(self):
        f = self.fake()
        tokens, code, out = self.queue_run(f, run_reads_checks=False)
        self.assertEqual(code, 1, out)
        self.assertIn('incomplete open PR list after 0 PRs: GraphQL: Resource not accessible by integration', out)
        self.assertEqual(tokens.of('pat'), [], 'nothing written, and no read retried with the PAT')
        self.assertEqual((f.armed, f.updated, f.comments), (self.c, False, []))
        self.assertFalse(self.plan_exists())


class TellAsThePoster(unittest.TestCase):
    """tell() says why an armed PR waits once per head: "told" is a comment of the queue's own login
    (viewerDidAuthor), and that is the login of the token that posts, not the run's GITHUB_TOKEN."""
    H = 'd4' * 20

    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-tell-')
        self.addCleanup(shutil.rmtree, d, True)
        self.q = make_queue(d)
        self.posted = []

        def fake_for(token):
            def gh(*a):
                if a[:2] == ('pr', 'view'):   # viewerDidAuthor is true only when the poster reads
                    return ok(json.dumps({'headRefOid': self.H, 'comments': [
                        {'body': b, 'viewerDidAuthor': token == 'pat'} for b in self.posted]}))
                if a[:2] == ('pr', 'comment'):
                    self.posted.append(a[a.index('--body') + 1])
                    return ok()
                raise AssertionError(a)
            return gh
        self.q.gh, self.q.gh_write = fake_for('run'), fake_for('pat')

    def test_a_reason_is_said_once_per_head(self):
        for _ in range(3):
            run_quiet(self.q.tell_red, 7, self.H, 'review-check')
        self.assertEqual(len(self.posted), 1, self.posted)


class GhProcesses(unittest.TestCase):
    """The real gh calls: each gh process gets exactly one token as GH_TOKEN (the read token for gh, the write token for
    gh_write) and no other token of the environment; with no token gh is not started."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='pr-queue-tokens-')
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(os.path.join(self.d, 'bin'))
        self.log, self.mode = os.path.join(self.d, 'gh.log'), os.path.join(self.d, 'mode')
        fake = os.path.join(self.d, 'bin', 'gh')
        with open(fake, 'w') as f:   # GitHub's rules: the PAT cannot read checks; mode 'no-checks': nor can the run's
            f.write(f'#!{sys.executable} -I\n' + '''import json, os, sys, time
a, env = sys.argv[1:], os.environ
names = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'PR_QUEUE_READ_TOKEN',
         'PR_QUEUE_WRITE_TOKEN')
with open(LOG, 'a') as log:
    log.write(json.dumps({'args': a, 'tokens': {k: env[k] for k in names if k in env}}) + '\\n')
token, text, mode = env.get('GH_TOKEN'), ' '.join(a), open(MODE).read() if os.path.exists(MODE) else ''
if mode == 'hang':
    time.sleep(60)
checks = 'statusCheckRollup' in text or 'check-runs' in text or a[:2] == ['run', 'list']
if checks and (token == 'pat-token' or mode == 'no-checks'):
    sys.exit(print('GraphQL: Resource not accessible by ' + ('personal access token' if token == 'pat-token'
                   else 'integration') + ' (repository.pullRequests.nodes.0.statusCheckRollup)', file=sys.stderr) or 1)
if a[:2] in (['pr', 'merge'], ['pr', 'comment'], ['pr', 'update-branch']) and token != 'pat-token':
    sys.exit(print('GraphQL: Resource not accessible by integration (updatePullRequestBranch)', file=sys.stderr) or 1)
print('[]' if a[:2] == ['pr', 'list'] else '{}')
'''.replace('LOG', repr(self.log)).replace('MODE', repr(self.mode)))
        os.chmod(fake, 0o755)
        env = {'PATH': os.path.join(self.d, 'bin') + os.pathsep + os.environ['PATH'], 'GH_TOKEN': 'machine-token',
               'GITHUB_TOKEN': 'other-token', Q.READ_TOKEN: 'run-token', Q.WRITE_TOKEN: 'pat-token'}
        patch = unittest.mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def queue(self, read='run-token', write='pat-token'):
        q = make_queue(self.d)
        q.read_token, q.write_token = read, write
        return q

    def logged(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def test_reads_get_the_run_token_and_writes_the_pat_and_nothing_else(self):
        q = self.queue()
        r = q.gh('pr', 'list', '--repo', REPO, '--json', 'number,statusCheckRollup')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, '[]'), r.stderr)
        self.assertEqual(q.gh_write('pr', 'update-branch', '7', '--repo', REPO).returncode, 0)
        self.assertEqual([(c['args'][:2], c['tokens']) for c in self.logged()],
                         [(['pr', 'list'], {'GH_TOKEN': 'run-token'}), (['pr', 'update-branch'], {'GH_TOKEN': 'pat-token'})])

    def test_the_delete_setting_is_read_with_the_run_token_only(self):   # issue #253
        on, out = run_quiet(self.queue().warn_if_branches_stay)
        self.assertIsNone(on, 'the fake gh answers {}')
        self.assertIn('::warning::pr-queue: could not read', out)
        self.assertEqual([(c['args'][:2], c['tokens']) for c in self.logged()],
                         [(['api', 'graphql'], {'GH_TOKEN': 'run-token'})])

    def test_a_stuck_gh_is_a_failed_call_not_a_held_queue(self):   # #1892: the next run asks again
        with open(self.mode, 'w') as f:
            f.write('hang')
        with unittest.mock.patch.object(Q, 'GH_SECONDS', 1):
            r = self.queue().gh('pr', 'list', '--repo', REPO)
        self.assertEqual(r.returncode, 124)
        self.assertIn('gave no answer in 1 s', r.stderr)

    def test_with_no_token_gh_is_not_started(self):   # never the machine's own gh login
        q = self.queue(None, None)
        self.assertEqual(q.gh('pr', 'list', '--repo', REPO).returncode, 1)
        self.assertEqual(q.gh_write('pr', 'update-branch', '7').returncode, 1)
        self.assertEqual(self.logged(), [])

    def test_a_read_without_the_permission_stops_the_run_with_a_clear_error(self):
        with open(self.mode, 'w') as f:
            f.write('no-checks')
        code, out = run_quiet(self.queue().main)
        self.assertEqual(code, 1, out)
        self.assertIn("::error::pr-queue: the run's GITHUB_TOKEN may not read this (api graphql)", out)
        self.assertIn(Q.READ_PERMISSIONS, out)
        self.assertIn('the calling workflow\'s job must grant them too', out)
        self.assertEqual([c['args'][:2] for c in self.logged()], [['api', 'graphql']], 'nothing after the failed read')

    def test_the_old_way_fails_as_a_caller_s_queue_did(self):   # the PAT reading the list is what GitHub refuses
        q = self.queue(read='pat-token')
        code, out = run_quiet(q.main)
        self.assertEqual(code, 1, out)
        self.assertIn('Resource not accessible by personal access token', out)


def setting_answer(on):
    """GitHub's answer to DELETE_ON_MERGE_QUERY."""
    return ok(json.dumps({'data': {'repository': {'deleteBranchOnMerge': on}}}))


def gh_answering(answer, calls=None):
    """A Queue.run_gh stand-in: (token, args, which) -> `answer` (raised when it is an exception)."""
    def run_gh(token, a, which):
        if calls is not None:
            calls.append((token, a, which))
        if isinstance(answer, BaseException):
            raise answer
        return answer
    return run_gh


class DeleteOnMergeSetting(unittest.TestCase):
    """Issue #253: the queue never deletes a branch (arm), so it relies on the repository setting "Automatically delete
    head branches". Each run reads it once with the run's read token and warns, never fails, when it is off or cannot
    be read."""
    def read(self, answer):
        d = tempfile.mkdtemp(prefix='pr-queue-setting-')
        self.addCleanup(shutil.rmtree, d, True)
        q = make_queue(d)
        q.read_token, q.write_token, calls = 'run-token', 'pat-token', []
        q.run_gh = gh_answering(answer, calls)
        on, out = run_quiet(q.warn_if_branches_stay)
        return q, on, out, calls

    def test_on_says_nothing(self):
        _, on, out, calls = self.read(setting_answer(True))
        self.assertEqual((on, out), (True, ''))
        (token, a, which), = calls
        self.assertEqual((token, which, a[:2]), ('run-token', 'read', ('api', 'graphql')), 'the read token, once')
        self.assertIn(f'query={Q.DELETE_ON_MERGE_QUERY}', a)
        self.assertEqual([x for x in a if x.startswith(('owner=', 'name='))], ['owner=owner', 'name=proj'])

    def test_off_is_a_clear_warning(self):
        _, on, out, _ = self.read(setting_answer(False))
        self.assertEqual(on, False)
        self.assertTrue(out.startswith('::warning::pr-queue: the repository setting "Automatically delete head '
                                       'branches" (delete_branch_on_merge) is off, so merged branches stay'), out)
        self.assertIn('Turn it on', out)
        self.assertNotIn('::error::', out)

    def test_a_read_that_fails_or_answers_oddly_is_a_warning_too(self):
        for answer in (failed('GraphQL: Resource not accessible by integration'), failed(''), ok(''), ok('not json'),
                       ok('{}'), ok('{"errors": [{"message": "x"}]}'), setting_answer(None), setting_answer('false'),
                       ok('[]'), OSError('gh not found')):
            with self.subTest(answer=answer):
                q, on, out, _ = self.read(answer)
                self.assertIsNone(on)
                self.assertTrue(out.startswith('::warning::pr-queue: could not read whether the repository setting '
                                               '"Automatically delete head branches" is on'), out)
                self.assertNotIn('::error::', out)
                self.assertEqual(q.said, set(), "a later refused read still prints gh()'s own error")


class Cli(unittest.TestCase):
    """cli() refuses with exit 2 and builds no Queue when it cannot run safely; it names every problem at once."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='pr-queue-cli-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.repo = os.path.join(self.d, 'caller')   # the caller's checkout, as the reusable workflow makes it
        self.git('init', '-q', '-b', 'main')
        self.config = os.path.join(self.repo, '.github', 'pr-queue.json')
        self.commit({'.github/pr-queue.json': json.dumps(CFG_RAW)})
        self.built, self.tokens, self.steps = [], [], []

    def git(self, *a):
        os.makedirs(self.repo, exist_ok=True)
        return subprocess.run(['git', '-C', self.repo, *a], check=True, capture_output=True,
                              env={**os.environ, **GIT_ENV}).stdout

    def write(self, rel, data):
        where = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(where), exist_ok=True)
        with open(where, 'wb') as f:
            f.write(data if isinstance(data, bytes) else data.encode())

    def commit(self, files):
        """Commit `files` (path: text or bytes; None deletes it) on the checkout's HEAD; the work tree follows."""
        for rel, data in files.items():
            if data is None:
                self.git('rm', '-q', '--', rel)
            else:
                self.write(rel, data)
                self.git('add', '--', rel)
        self.git('commit', '-q', '--allow-empty', '-m', 'c')

    def cli(self, *extra, repo=REPO, state=None, cache=None, env=None, git=None):
        test = self

        class Built:
            def __init__(self, *a, **kw):
                self.a, self.kw = a, kw

            def warn_if_branches_stay(self):
                test.steps.append('setting')

            def main(self, dry):
                test.steps.append('main')
                test.built.append((self.a, dry))
                test.tokens.append(self.kw)
                return 0
        argv = [f'--repo={repo}', '--config', self.config, '--state-file', state or os.path.join(self.d, 'run', 'plan.json'),
                '--cache', cache or os.path.join(self.d, 'cache.git'), *extra]
        with unittest.mock.patch.object(Q, 'Queue', Built), unittest.mock.patch.object(Q, 'git_problem', lambda: git):
            return run_quiet(Q.cli, argv, {**TOKENS, **(env or {})})

    def refused(self, *why, **kw):
        code, out = self.cli(**kw)
        self.assertEqual((code, self.built), (Q.REFUSED, []), out)
        self.assertIn('refused to start and touched nothing', out)
        for w in why:
            self.assertIn(w, out)
        return out

    def test_a_good_call_builds_the_queue(self):
        self.assertEqual(self.cli()[0], 0)
        (args, dry), = self.built
        state = os.path.join(self.d, 'run', 'plan.json')
        self.assertEqual((args[0], args[2], args[3], args[4], dry),
                         (REPO, state, os.path.join(self.d, 'cache.git'), state + '.lock', False))
        self.assertEqual(args[1], CFG)
        self.cli('--dry-run', '--lock-file', os.path.join(self.d, 'l'), env={'RUNNER_ENVIRONMENT': 'self-hosted'})
        self.assertEqual((self.built[1][0][4], self.built[1][1]), (os.path.join(self.d, 'l'), True))

    def test_a_path_with_a_trailing_slash_is_the_same_path(self):   # trust lens nit 4
        """The queue names its other files by adding to the path (CACHE.merge, CACHE.new, CACHE.old-*, STATE.lock,
        STATE.fsck-known): after `--cache /x/c/` they would be inside the cache, where set_aside deletes what is in
        the way."""
        state, cache = os.path.join(self.d, 'run', 'plan.json'), os.path.join(self.d, 'cache.git')
        for tail in ('/', '//', '/.', '/./', '/.//./'):
            with self.subTest(tail=tail):
                self.built.clear()
                self.assertEqual(self.cli(state=state + tail, cache=cache + tail)[0], 0)
                (args, _), = self.built
                self.assertEqual((args[2], args[3], args[4]), (state, cache, state + '.lock'))
                self.built.clear()
                self.assertEqual(self.cli('--lock-file', os.path.join(self.d, 'l') + tail)[0], 0)
                self.assertEqual(self.built[0][0][4], os.path.join(self.d, 'l'))
        self.assertEqual([Q.own_name(p) for p in ('/', '//', '/x', '/x/../y/', 'c/', '')],
                         ['/', '//', '/x', '/x/../y', 'c', ''], 'nothing but the end is touched')

    def test_the_copy_and_the_set_aside_names_are_beside_the_cache(self):   # the real Queue, from cli's paths
        cache = os.path.join(self.d, 'cache.git')
        with unittest.mock.patch.object(Q.Queue, 'main', lambda q, dry: self.built.append(q) or 0), \
                unittest.mock.patch.object(Q.Queue, 'warn_if_branches_stay', lambda q: None), \
                unittest.mock.patch.object(Q, 'git_problem', lambda: None):
            argv = ['--repo', REPO, '--config', self.config, '--state-file', os.path.join(self.d, 'run', 'plan.json/'),
                    '--cache', cache + '/']
            self.assertEqual(run_quiet(Q.cli, argv, dict(TOKENS))[0], 0)
        q, = self.built
        self.assertEqual((q.cache, q.cache + Q.MERGE_COPY, os.path.dirname(q.known)),
                         (cache, cache + '.merge', os.path.join(self.d, 'run')))
        self.assertTrue(run_quiet(q.own_cache)[0])
        keep = os.path.join(cache, '.merge')   # a file inside the cache that happens to have the copy's old name
        with open(keep, 'w') as f:
            f.write('x')
        self.assertTrue(Q.set_aside(q.cache + Q.MERGE_COPY))
        self.assertTrue(os.path.exists(keep), 'nothing inside the cache is set aside as the copy')
        self.assertEqual(sorted(os.listdir(self.d)), ['cache.git', 'caller'])

    def test_a_path_that_ends_in_no_name_is_refused(self):
        for bad in ('/', os.path.join(self.d, 'x', '..'), os.path.join(self.d, 'x', '..') + '/'):
            with self.subTest(path=bad):
                self.built.clear()
                out = self.refused('does not end in a name of its own', cache=bad)
                self.assertIn('--cache', out)
        self.built.clear()
        self.refused('--state-file', 'does not end in a name of its own', state=os.path.join(self.d, '..'))

    def test_the_tokens_reach_the_queue(self):   # reads with the run's token, writes with the caller's
        self.cli()
        self.cli('--dry-run')
        self.assertEqual(self.tokens, [{'read_token': 'run-token', 'write_token': 'pat-token'},
                                       {'read_token': 'run-token', 'write_token': None}])

    def test_every_run_reads_the_delete_setting_once_before_it_starts(self):   # issue #253; dry runs too
        self.cli()
        self.cli('--dry-run')
        self.assertEqual(self.steps, ['setting', 'main'] * 2)
        self.built.clear()
        self.refused('is not owner/name', repo='x')
        self.assertEqual(self.steps, ['setting', 'main'] * 2, 'a refused run reads nothing')

    def test_the_setting_off_or_unreadable_never_changes_the_runs_result(self):   # the real Queue, its run stubbed
        for answer in (setting_answer(False), failed('HTTP 502'), OSError('no gh')):
            for code in (0, 1, Q.SILENT):
                with self.subTest(answer=answer, code=code), \
                        unittest.mock.patch.object(Q.Queue, 'run_gh', staticmethod(gh_answering(answer))), \
                        unittest.mock.patch.object(Q.Queue, 'main', lambda q, dry, code=code: code), \
                        unittest.mock.patch.object(Q, 'git_problem', lambda: None):
                    got, out = run_quiet(Q.cli, ['--repo', REPO, '--config', self.config, '--state-file',
                                                 os.path.join(self.d, 'run', 'plan.json'), '--cache',
                                                 os.path.join(self.d, 'cache.git')], dict(TOKENS))
                    self.assertEqual(got, code, out)
                    self.assertIn('::warning::pr-queue:', out)
                    self.assertNotIn('::error::', out)

    def test_a_missing_or_reused_token_is_refused(self):
        self.refused(f'{Q.READ_TOKEN} is empty', env={Q.READ_TOKEN: ''})
        self.refused(f'{Q.WRITE_TOKEN} is empty', env={Q.WRITE_TOKEN: ''})
        self.refused(f"{Q.WRITE_TOKEN} is the run's GITHUB_TOKEN", env={Q.WRITE_TOKEN: 'run-token'})
        code, out = self.cli('--dry-run', env={Q.READ_TOKEN: ''})
        self.assertEqual((code, self.built), (Q.REFUSED, []), 'a dry run reads: ' + out)
        code, out = self.cli('--dry-run', env={Q.WRITE_TOKEN: ''})
        self.assertEqual(code, 0, 'a dry run writes nothing, so it needs only the read token: ' + out)

    def test_a_github_hosted_runner_is_refused(self):   # its disk, and the plan on it, goes with the job
        self.refused('GitHub-hosted runner', env={'RUNNER_ENVIRONMENT': 'github-hosted'})

    def test_a_repo_that_is_not_owner_name_is_refused(self):
        for repo in ('proj', 'owner/proj/x', '-x/proj', 'owner/pr oj', ''):
            with self.subTest(repo=repo):
                self.built.clear()
                self.refused('is not owner/name', repo=repo)

    def test_relative_paths_are_refused(self):
        self.refused("--state-file 'plan.json' is not an absolute path", "--cache 'cache.git' is not an absolute path",
                     state='plan.json', cache='cache.git')
        code, out = self.cli('--lock-file', 'l')
        self.assertEqual((code, self.built), (Q.REFUSED, []), out)
        self.assertIn("--lock-file 'l' is not an absolute path", out)

    def test_paths_in_the_job_workspace_are_refused(self):   # the next checkout empties it
        ws = os.path.join(self.d, 'ws')
        out = self.refused('--state-file', 'inside the job\'s workspace', state=os.path.join(ws, 'plan.json'),
                           env={'GITHUB_WORKSPACE': ws})
        self.assertIn('--lock-file', out, 'the default lock is next to the plan')
        code, out = self.cli(state=os.path.join(self.d, 'ws2', 'plan.json'), env={'GITHUB_WORKSPACE': ws})
        self.assertEqual(code, 0, 'a sibling folder whose name starts the same is not inside: ' + out)

    def test_a_config_error_is_refused(self):
        self.commit({'.github/pr-queue.json': json.dumps({**CFG_RAW, 'required_check': ['build']})})
        self.refused("unknown key 'required_check'")
        self.commit({'.github/pr-queue.json': None})
        self.refused('has no .github/pr-queue.json')

    def test_the_config_is_read_as_committed_never_from_the_checkouts_file(self):   # #424 item 1
        # A .gitattributes encoding leaves the config's blob as it was (the head check skips it), but a checkout writes
        # the file as UTF-16: the queue must read what git holds, which no checkout filter or attribute changes.
        self.commit({'.gitattributes': '.github/pr-queue.json working-tree-encoding=UTF-16\n'})
        os.remove(self.config)
        self.git('checkout', '--', '.github/pr-queue.json')
        with open(self.config, 'rb') as f:
            self.assertEqual(f.read(2), b'\xff\xfe', 'the checkout wrote UTF-16')
        code, out = self.cli()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.built[-1][0][1], CFG)
        self.write('.github/pr-queue.json', 'not json')   # an edit in the work tree, not committed: never read
        code, out = self.cli()
        self.assertEqual((code, self.built[-1][0][1]), (0, CFG), out)
        os.remove(self.config)   # nor a file missing from the work tree
        code, out = self.cli()
        self.assertEqual((code, self.built[-1][0][1]), (0, CFG), out)

    def test_a_config_changed_between_runs_is_read_anew_and_a_rerun_reads_the_same(self):   # state: nothing kept
        self.cli()
        self.commit({'.github/pr-queue.json': json.dumps({**CFG_RAW, 'merge_method': 'merge'})})
        self.cli()
        self.cli()
        self.assertEqual([b[0][1].merge_method for b in self.built], ['squash', 'merge', 'merge'])

    def test_the_config_read_ignores_global_and_system_git_config(self):   # an earlier job's ~/.gitconfig, say
        broken = os.path.join(self.d, 'broken.gitconfig')
        with open(broken, 'w') as f:
            f.write('[core\n')
        with unittest.mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': broken, 'GIT_CONFIG_SYSTEM': broken,
                                                   'GIT_CONFIG_NOSYSTEM': '0'}):
            code, out = self.cli()
        self.assertEqual((code, self.built[-1][0][1]), (0, CFG), out)

    def test_a_config_that_is_not_utf8_is_refused_never_a_crash(self):   # #424 item 1: was a UnicodeDecodeError
        for name, data in (('UTF-16', json.dumps(CFG_RAW).encode('utf-16')), ('Latin-1', b'{"push_command": "\xe9"}')):
            with self.subTest(name):
                self.commit({'.github/pr-queue.json': data})
                self.refused('.github/pr-queue.json at ', 'not UTF-8 text')

    def test_a_config_that_is_empty_missing_or_no_file_at_head_is_refused(self):   # old, empty or missing state
        self.commit({'.github/pr-queue.json': ''})
        self.refused('not JSON')
        self.commit({'.github/pr-queue.json': None})
        self.write('.github/pr-queue.json', json.dumps(CFG_RAW))   # on disk, never committed: not read
        self.refused('has no .github/pr-queue.json')
        self.commit({'.github/real.json': json.dumps(CFG_RAW)})
        os.symlink('real.json', self.config + '.tmp')
        os.replace(self.config + '.tmp', self.config)
        self.git('add', '--', '.github/pr-queue.json')
        self.git('commit', '-q', '-m', 'symlink')
        self.refused('is a symlink (mode 120000), not a file')
        os.remove(self.config)
        self.commit({'.github/pr-queue.json/x.json': json.dumps(CFG_RAW)})
        self.refused('is a tree (mode 040000), not a file')

    def test_a_tree_that_lists_the_config_twice_is_refused(self):   # git mktree makes one; fsck would flag it
        def hashed(*a, data):
            return subprocess.run(['git', '-C', self.repo, *a], input=data, check=True, capture_output=True,
                                  env={**os.environ, **GIT_ENV}).stdout.decode().strip()
        good = hashed('hash-object', '-w', '--stdin', data=json.dumps(CFG_RAW).encode())
        bad = hashed('hash-object', '-w', '--stdin', data=b'not json')
        for first, second in ((good, bad), (bad, good)):
            with self.subTest(first=first[:7]):
                inner = hashed('mktree', data=f'100644 blob {first}\tpr-queue.json\n'
                                              f'100644 blob {second}\tpr-queue.json\n'.encode())
                root = hashed('mktree', data=f'040000 tree {inner}\t.github\n'.encode())
                self.git('reset', '-q', '--soft', hashed('commit-tree', root, '-m', 'twice', data=b''))
                self.refused('did not list one entry')

    def test_a_config_outside_a_git_checkout_or_before_its_first_commit_is_refused(self):
        outside = os.path.join(self.d, 'outside', 'queue.json')
        os.makedirs(os.path.dirname(outside))
        with open(outside, 'w') as f:
            json.dump(CFG_RAW, f)
        self.config = outside
        self.refused('not in a git checkout')
        os.symlink(os.path.join(self.repo, '.github'), os.path.join(self.d, 'outside', 'link'))
        self.config = os.path.join(self.d, 'outside', 'link', 'pr-queue.json')   # into the checkout from outside
        self.refused('not inside the checkout')
        shutil.rmtree(self.repo)
        self.git('init', '-q', '-b', 'main')
        self.write('.github/pr-queue.json', json.dumps(CFG_RAW))
        self.config = os.path.join(self.repo, '.github', 'pr-queue.json')
        self.refused('has no commit checked out')

    def test_a_config_blob_missing_from_a_partial_clone_is_refused_never_fetched(self):   # #435 item 1
        # actions/checkout's sparse checkout is a --filter=blob:none clone: a pattern that does not match the config's
        # own name ([1] is a glob) leaves its blob on the remote, and cat-file would fetch it with the stored token.
        rel = '.github/q[1].json'
        self.commit({rel: json.dumps(CFG_RAW)})
        remote, pc = os.path.join(self.d, 'remote.git'), os.path.join(self.d, 'pc')
        self.git('clone', '-q', '--bare', self.repo, remote)
        subprocess.run(['git', '-C', remote, 'config', 'uploadpack.allowFilter', 'true'], check=True)
        subprocess.run(['git', 'clone', '-q', '--filter=blob:none', '--no-checkout', 'file://' + remote, pc],
                       check=True, capture_output=True)
        subprocess.run(['git', '-C', pc, 'sparse-checkout', 'set', '--no-cone', rel], check=True, capture_output=True)
        subprocess.run(['git', '-C', pc, 'checkout', '-q', 'main'], check=True, capture_output=True)
        oid = subprocess.run(['git', '-C', pc, 'rev-parse', f'HEAD:{rel}'], check=True, capture_output=True,
                             text=True).stdout.strip()

        def local(sha):   # without fetching it
            return subprocess.run(['git', '-C', pc, 'cat-file', '-e', sha], capture_output=True,
                                  env={**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': 'none'}).returncode == 0
        self.assertFalse(local(oid), 'the clone holds the blob: the test reads nothing missing')
        self.config = os.path.join(pc, rel)
        for _ in range(2):   # runs again: the same refusal, still nothing fetched
            self.refused(f'{rel} at ', 'not in this checkout', 'sparse-checkout pattern')
            self.assertFalse(local(oid), 'the read fetched the blob')
        subprocess.run(['git', '-C', pc, 'sparse-checkout', 'disable'], check=True, capture_output=True)   # the fix
        code, out = self.cli()
        self.assertEqual((code, self.built[-1][0][1]), (0, CFG), out)

    def test_every_git_call_of_the_read_has_a_timeout(self):   # #435 item 1: a stuck git never holds the job
        calls = []

        def run(cmd, **kw):
            calls.append(kw.get('timeout'))
            if 'cat-file' in cmd:
                raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
            return subprocess.run(cmd, **kw)
        with self.assertRaisesRegex(config.ConfigError, r'pr-queue\.json: git cat-file took over \d+ seconds'):
            Q.committed_config(self.config, run=run)
        self.assertTrue(calls and all(t == Q.GIT_READ_SECONDS for t in calls), calls)

    def test_a_config_path_with_pathspec_magic_reads_only_that_name(self):   # #435 item 2: the exact-name check
        self.commit({'x.json': json.dumps(CFG_RAW)})   # ls-tree -- ':(top)x.json' lists x.json
        self.config = os.path.join(self.repo, ':(top)x.json')
        self.refused('did not list one entry')

    def test_a_leftover_replace_ref_does_not_change_the_config_read(self):   # #435 item 2: GIT_SAFE on the read
        oid = self.git('rev-parse', 'HEAD:.github/pr-queue.json').decode().strip()
        other = subprocess.run(['git', '-C', self.repo, 'hash-object', '-w', '--stdin'], check=True, capture_output=True,
                               input=json.dumps({**CFG_RAW, 'replaced': 1}).encode()).stdout.decode().strip()
        self.git('replace', oid, other)   # a self-hosted runner's .git can outlive a job
        self.assertIn(b'replaced', self.git('cat-file', 'blob', oid), 'the replace ref does nothing')
        code, out = self.cli()
        self.assertEqual((code, self.built[-1][0][1]), (0, CFG), out)

    def envs_of_the_read(self, extra):
        envs = []
        real = subprocess.run

        def run(cmd, **kw):
            envs.append(kw.get('env'))
            return real(cmd, **kw)
        with unittest.mock.patch.dict(os.environ, extra), unittest.mock.patch.object(subprocess, 'run', run):
            code, out = self.cli()
        self.assertEqual((code, self.built[-1][0][1]), (0, CFG), out)
        self.assertTrue(envs and None not in envs, envs)
        return envs

    def test_the_config_read_passes_no_token_to_git(self):   # #435 item 2
        tokens = {k: 'secret-' + k for k in Q.TOKEN_VARS}
        for env in self.envs_of_the_read(tokens):
            self.assertEqual(set(env) & set(tokens), set())
            # never a fetch: git 2.44+ honours the first, an older git still refuses every transport
            self.assertEqual((env.get('GIT_NO_LAZY_FETCH'), env.get('GIT_ALLOW_PROTOCOL')), ('1', 'none'))

    def test_the_config_read_ignores_git_variables_of_the_job(self):   # #435 item 6
        other = os.path.join(self.d, 'other')
        subprocess.run(['git', 'init', '-q', '-b', 'main', other], check=True)
        os.makedirs(os.path.join(other, '.github'))
        with open(os.path.join(other, '.github', 'pr-queue.json'), 'w') as f:
            json.dump({**CFG_RAW, 'merge_method': 'merge'}, f)
        subprocess.run(['git', '-C', other, 'add', '-A'], check=True)
        subprocess.run(['git', '-C', other, 'commit', '-qm', 'other'], check=True, env={**os.environ, **GIT_ENV})
        hostile = {'GIT_DIR': os.path.join(other, '.git'), 'GIT_WORK_TREE': self.repo,
                   'GIT_OBJECT_DIRECTORY': os.path.join(other, '.git', 'objects'), 'GIT_NAMESPACE': 'x',
                   'GIT_ALTERNATE_OBJECT_DIRECTORIES': os.path.join(other, '.git', 'objects'),
                   'GIT_INDEX_FILE': os.path.join(self.d, 'index'), 'GIT_CONFIG_PARAMETERS': "'core.bare'='true'",
                   'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'core.bare', 'GIT_CONFIG_VALUE_0': 'true',
                   'GIT_ICASE_PATHSPECS': '1'}
        for env in self.envs_of_the_read(hostile):
            self.assertEqual(set(env) & set(hostile), set())

    def test_the_queue_drops_one_list_of_git_variables(self):   # #435 item 6: every git call of the queue
        hostile = {k: 'x' for k in Q.GIT_DROP}
        hostile.update(GIT_CONFIG_KEY_3='core.bare', GIT_CONFIG_VALUE_3='true', GIT_TRACE='0', PATH='/bin')
        env = Q.git_env(hostile)
        self.assertEqual(env, {'PATH': '/bin', **FORCED})   # #457 item 4: a local call writes no trace either
        for name in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_OBJECT_DIRECTORY',
                     'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_INDEX_FILE', 'GIT_NAMESPACE', 'GIT_CONFIG',
                     'GIT_CONFIG_PARAMETERS', 'GIT_CONFIG_COUNT', 'GIT_REPLACE_REF_BASE', 'GIT_GRAFT_FILE',
                     'GIT_SHALLOW_FILE', 'GIT_QUARANTINE_PATH', 'GIT_PREFIX', 'GIT_IMPLICIT_WORK_TREE',
                     'GIT_INTERNAL_SUPER_PREFIX', 'GIT_LITERAL_PATHSPECS', 'GIT_GLOB_PATHSPECS', 'GIT_NOGLOB_PATHSPECS',
                     'GIT_ICASE_PATHSPECS', 'GIT_ATTR_SOURCE', 'GIT_EXTERNAL_DIFF'):   # #442 items 1, 2, 6: each name
            with self.subTest(name):
                self.assertIn(name, Q.GIT_DROP)
        q = object.__new__(Q.Queue)   # the cache's git and init
        q.cache, q.read_token, q.remote = os.path.join(self.d, 'cache', 'repo.git'), None, 'https://github.com/o/r.git'
        envs, real = [], subprocess.run

        def run(cmd, **kw):
            envs.append(kw.get('env'))
            return real(cmd, **kw)
        with unittest.mock.patch.dict(os.environ, {'GIT_DIR': self.repo + '/.git', 'GIT_CONFIG_COUNT': '1',
                                                   'GIT_CONFIG_KEY_0': 'core.bare', 'GIT_CONFIG_VALUE_0': 'false'}), \
                unittest.mock.patch.object(subprocess, 'run', run), \
                unittest.mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertTrue(q.own_cache(), out.getvalue())
            self.assertEqual(q.git('rev-parse', '--is-bare-repository').stdout.strip(), 'true')
        self.assertTrue(envs)
        for env in envs:
            self.assertFalse({'GIT_DIR', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0'} & set(env), env)

    def test_programs_and_transports_of_the_job_reach_only_a_fetch_that_may_need_them(self):   # #442 item 2
        names = {'GIT_EXEC_PATH', 'GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_PROXY_COMMAND', 'GIT_ASKPASS', 'SSH_ASKPASS',
                 'GIT_ALLOW_PROTOCOL'}
        self.assertLessEqual(names, set(Q.GIT_RUN))
        job = {**{k: 'x' for k in Q.GIT_RUN}, 'PATH': '/bin'}
        plain = {'PATH': '/bin', **FORCED}
        self.assertEqual(Q.git_env(job), plain)   # a call that reaches no remote runs none of them
        # https with the queue's own login (or none): no ssh, no git:// proxy, no prompt, git's default protocols;
        # git's own helpers (remote-https, index-pack) are found through GIT_EXEC_PATH
        self.assertEqual(Q.git_env(job, 'https://github.com/o/r.git'), {**plain, 'GIT_EXEC_PATH': 'x'})
        self.assertEqual(Q.git_env(job, 'Https://github.com/o/r.git'), {**plain, 'GIT_EXEC_PATH': 'x'})
        for remote in ('origin', '/srv/r.git', 'file:///srv/r.git', 'ssh://git@host/r.git', 'git@host:r.git',
                       'http://host/r.git'):   # #450 item 6: plain http is no GitHub fetch either
            with self.subTest(remote):   # the caller's remote: it may need them, so they stay
                self.assertEqual(Q.git_env(job, remote), {**job, **plain})

    def test_a_fetch_from_github_writes_no_trace(self):   # #450 item 5: the gate puts git's stderr into a public summary
        trace = {k: '1' for k in ('GIT_TRACE', 'GIT_TRACE_CURL', 'GIT_TRACE_PACKET', 'GIT_TRACE_PACK_ACCESS',
                                  'GIT_TRACE2', 'GIT_TRACE2_EVENT', 'GIT_CURL_VERBOSE')}
        trace['GIT_TRACE_REDACT'] = '0'
        job = {**trace, 'PATH': '/bin'}
        for remote in (None, 'https://github.com/o/r.git', 'HTTPS://GitHub.com/o/r.git'):   # #457 item 4: local calls
            with self.subTest(remote):   # (the gate's merge-tree, the queue's), and https in any case
                self.assertEqual(Q.git_env(job, remote), {'PATH': '/bin', **FORCED})
        for remote in ('origin', 'ssh://git@host/r.git'):   # no token of the queue's goes there
            with self.subTest(remote):
                self.assertLessEqual(trace.items(), Q.git_env(job, remote).items())

    def test_only_a_url_or_a_path_is_a_remote_a_token_goes_to(self):   # #457 item 4
        for remote in ('https://github.com/o/r.git', 'HTTPS://github.com/o/r.git', 'origin', '/srv/r.git',
                       'file:///srv/r.git', 'ssh://git@host/r.git', 'git@host:r.git', 'C:/srv/r.git'):
            with self.subTest(remote):
                self.assertIsNone(Q.remote_problem(remote))
        for remote, said in (('', 'empty'), (None, 'empty'), ('http://github.com/o/r.git', 'plain http'),
                             ('HTTP://github.com/o/r.git', 'plain http'), ('ext::sh -c id', 'remote helper'),
                             ('fd::3', 'remote helper'), ('https::github.com/o/r.git', 'remote helper'),
                             ('--upload-pack=touch /tmp/x', 'starts with -'), ('-oProxy', 'starts with -')):
            with self.subTest(remote):
                self.assertIn(said, Q.remote_problem(remote))

    def test_git_speaks_one_language(self):   # #450 item 4: messages are matched and decoded as UTF-8
        env = Q.git_env({'LC_ALL': 'de_DE.ISO-8859-1', 'LANG': 'de_DE', 'LANGUAGE': 'de', 'LC_MESSAGES': 'de_DE'})
        self.assertEqual(env['LC_ALL'], 'C')   # LANGUAGE is ignored under LC_ALL=C (gettext)
        for remote in (None, 'https://github.com/o/r.git', 'origin'):
            with self.subTest(remote):
                self.assertEqual(Q.git_env({'LC_ALL': 'de_DE'}, remote)['LC_ALL'], 'C')

    def test_a_partial_clone_names_the_sparse_pattern_only_for_a_missing_blob(self):   # #450 item 6: cat-file -e
        self.git('config', 'extensions.partialClone', 'origin')
        self.git('config', 'remote.origin.promisor', 'true')
        real = subprocess.run

        def run(cmd, **kw):   # the blob is there, and cat-file blob fails anyway
            if 'cat-file' in cmd and 'blob' in cmd:
                return subprocess.CompletedProcess(cmd, 128, b'', b'fatal: some other failure')
            return real(cmd, **kw)
        for _ in range(2):
            with self.assertRaises(config.ConfigError) as e:
                Q.committed_config(self.config, run=run)
            self.assertIn('some other failure', str(e.exception))
            self.assertNotIn('sparse-checkout', str(e.exception))

    def test_the_config_read_runs_no_program_of_the_job(self):   # #442 item 2: it reaches no remote
        job = {k: os.path.join(self.d, 'nowhere') for k in Q.GIT_RUN}
        for env in self.envs_of_the_read(job):
            self.assertEqual({k: env[k] for k in Q.GIT_RUN if k in env}, {'GIT_ALLOW_PROTOCOL': 'none'})

    def test_a_blob_missing_from_a_full_clone_is_not_blamed_on_a_sparse_pattern(self):   # #442 item 5
        oid = self.git('rev-parse', 'HEAD:.github/pr-queue.json').decode().strip()
        os.remove(os.path.join(self.repo, '.git', 'objects', oid[:2], oid[2:]))   # a lost or broken object
        for _ in range(2):   # runs again: the same refusal
            out = self.refused('.github/pr-queue.json: cannot read .github/pr-queue.json at ')
            self.assertNotIn('sparse-checkout', out)
            self.assertNotIn('not in this checkout', out)

    def test_an_old_git_is_refused(self):
        self.refused('git 2.43 or newer', git='git 2.43 or newer is needed (GIT_ATTR_SOURCE); found: git 2.42')

    def test_every_problem_is_named_at_once(self):
        self.commit({'.github/pr-queue.json': None})
        self.refused('GitHub-hosted', 'is not owner/name', 'not an absolute path', 'has no .github/pr-queue.json',
                     'git 2.43', repo='x', state='p', env={'RUNNER_ENVIRONMENT': 'github-hosted'},
                     git='git 2.43 or newer')


class GateApp(unittest.TestCase):
    """head_check_app: the head gate's App alone posts head_check. GitHub's rollup names no App, so a job of any
    workflow (a pull request can add one) or a commit status of that name would count by name; with the key the queue
    reads that check by app id instead and drops every other item of the name (../head-check/README.md, "The gate")."""
    APP, H1, H2 = 4242, 'd1' * 20, 'd2' * 20

    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-gate-app-')
        self.addCleanup(shutil.rmtree, d, True)
        self.q = make_queue(d, config.parse(json.dumps({**CFG_RAW, 'head_check_app': self.APP})))

    @staticmethod
    def run_of(name='review-check', conclusion='SUCCESS', typename='CheckRun'):
        if typename == 'StatusContext':
            return {'__typename': typename, 'context': name, 'state': conclusion}
        return {'__typename': typename, 'workflowName': 'ci', 'name': name, 'startedAt': '2026-11-14T01:00:00Z',
                'status': 'COMPLETED', 'conclusion': conclusion}

    def app_run(self, conclusion='success', app=None, status='completed'):
        return {'name': 'review-check', 'status': status, 'conclusion': conclusion,
                'started_at': '2026-11-14T00:00:00Z', 'app': {'id': self.APP if app is None else app}}

    def sweep(self, forged, runs=None, api_fails=False, cfg=None):
        """#1 (oldest) BEHIND: build and test green, plus `forged` (items named review-check from anyone); the gate
        App's runs of review-check on its head are `runs`. #2 BEHIND, all green, read the same way."""
        if cfg is not None:
            self.q.cfg = cfg
        self.updated, self.asked = [], []
        green = [self.run_of('build'), self.run_of('test')]
        listed = [{'number': n, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': 'BEHIND',
                   'createdAt': f'2026-11-07T00:00:0{n}Z', 'statusCheckRollup': green + rollup, 'headRefOid': head,
                   'baseRefName': 'main'} for n, head, rollup in ((1, self.H1, forged), (2, self.H2, []))]

        def gh(*a):
            if listing(a):
                return open_page(listed)
            if a[:2] == ('pr', 'view'):
                return ok(json.dumps({'headRefOid': self.H1, 'comments': []}))
            if a[:2] == ('pr', 'comment'):
                return ok()
            if a[0] == 'api' and '/check-runs?' in a[1]:
                self.asked.append(a[1])
                if api_fails or (runs is None and self.H1 in a[1]):
                    return failed('HTTP 502')
                if runs == 'odd' and self.H1 in a[1]:
                    return ok('{"check_runs": "x"}')
                mine = runs if self.H1 in a[1] else [self.app_run()]
                return ok(json.dumps({'total_count': len(mine), 'check_runs': mine}))
            raise AssertionError(a)
        self.q.gh = self.q.gh_write = gh
        self.q.update = lambda n, d: self.updated.append(n) or 0
        return run_quiet(self.q.run, False)

    def test_a_green_check_of_the_name_from_a_workflow_does_not_pass_it(self):   # the forged check
        for forged in ([self.run_of()], [self.run_of(conclusion='SUCCESS', typename='StatusContext')]):
            with self.subTest(forged=forged[0]['__typename']):
                code, out = self.sweep(forged, runs=[self.app_run('failure')])
                self.assertEqual((code, self.updated), (0, [2]), out)
                self.assertIn('skip #1: required check review-check failed', out)
        code, out = self.sweep([self.run_of()], runs=[self.app_run('failure')], cfg=CFG)
        self.assertEqual((self.updated, self.asked), ([1], []), 'without the key the name alone counts, as before')

    def test_a_red_check_of_the_name_from_a_workflow_does_not_fail_it(self):   # only the App's run decides
        code, out = self.sweep([self.run_of(conclusion='FAILURE')], runs=[self.app_run('success')])
        self.assertEqual((code, self.updated), (0, [1]), out)

    def test_the_check_is_read_by_app_id_newest_only_on_the_head(self):
        self.sweep([], runs=[self.app_run()])
        self.assertIn(f'repos/{REPO}/commits/{self.H1}/check-runs?check_name=review-check&app_id={self.APP}'
                      '&filter=latest&per_page=100', self.asked)

    def test_a_run_of_another_app_in_the_answer_is_dropped(self):   # never trust the filter alone
        code, out = self.sweep([], runs=[self.app_run('failure', app=15368)])
        self.assertEqual((code, self.updated), (0, [1]), 'its red does not count: the check is missing, not red')
        code, out = self.sweep([], runs=[self.app_run('failure')])
        self.assertEqual((code, self.updated), (0, [2]), out)

    def test_an_unreadable_gate_check_skips_that_pr_only(self):   # unknown is never green
        for runs in (None, 'odd'):
            with self.subTest(runs=runs):
                code, out = self.sweep([self.run_of()], runs=runs)
                self.assertEqual((code, self.updated), (0, [2]), out)
                self.assertIn('skip #1: its review-check check from the gate App is unknown', out)

    def test_a_running_gate_check_is_not_red(self):
        code, out = self.sweep([], runs=[self.app_run(None, status='in_progress')])
        self.assertEqual(code, 0, out)
        self.assertNotIn('skip #1', out)

    def test_the_base_checks_count_only_the_apps_run_too(self):   # commit_checks, for update_when_base_was_red
        nodes = [{'__typename': 'CheckRun', 'name': 'review-check', 'status': 'COMPLETED', 'conclusion': c,
                  'startedAt': t, 'checkSuite': {'app': {'databaseId': app}, 'workflowRun': None}}
                 for c, t, app in (('FAILURE', '2026-11-14T00:00:00Z', self.APP), ('SUCCESS', '2026-11-14T02:00:00Z', 15368))]
        nodes.append({'__typename': 'StatusContext', 'context': 'review-check', 'state': 'SUCCESS'})
        sha = 'e9' * 20
        self.q.gh = self.q.gh_write = lambda *a: ok(json.dumps({'data': {'repository': {'object': {'oid': sha, 'statusCheckRollup': {
            'contexts': {'pageInfo': {'hasNextPage': False}, 'nodes': nodes}}}}}}))
        self.assertEqual(self.q.commit_checks('refs/heads/main', {})[1].get('review-check'),
                         lens.check_state(self.run_of(conclusion='FAILURE')))
        self.q.cfg = CFG
        self.assertNotEqual(self.q.commit_checks('refs/heads/main', {})[1].get('review-check'),
                            lens.check_state(self.run_of(conclusion='FAILURE')), 'without the key the name alone counts')

    def test_the_key_is_checked(self):
        for bad in (0, -1, True, '4242', 1.5, 2 ** 60):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, 'head_check_app is'):
                config.parse(json.dumps({**CFG_RAW, 'head_check_app': bad}))
        self.assertIsNone(CFG.head_check_app)
        # head_check_dispatch: a workflow file name of the repository, and only beside the App (only the gate is
        # dispatched); never a path, an expression or a ref
        for bad in ('', '../x.yml', '.github/workflows/g.yml', 'g.json', 'g.yml@main', 7, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, 'head_check_dispatch is'):
                config.parse(json.dumps({**CFG_RAW, 'head_check_app': self.APP, 'head_check_dispatch': bad}))
        with self.assertRaisesRegex(config.ConfigError, 'head_check_dispatch without head_check_app'):
            config.parse(json.dumps({**CFG_RAW, 'head_check_dispatch': 'head-gate.yml'}))
        self.assertEqual(config.parse(json.dumps({**CFG_RAW, 'head_check_app': self.APP,
                                                  'head_check_dispatch': 'head-gate.yml'})).head_check_dispatch,
                         'head-gate.yml')

    def test_a_release_without_the_key_refuses_a_config_with_it(self):   # the rollout order: code first, then key
        old = {k: v for k, v in config.KEYS.items() if k != 'head_check_app'}
        with unittest.mock.patch.object(config, 'KEYS', old), \
                self.assertRaisesRegex(config.ConfigError, "unknown key 'head_check_app'"):
            config.parse(json.dumps({**CFG_RAW, 'head_check_app': self.APP}))


class LabelRunChecks(unittest.TestCase):
    def test_the_key_is_checked(self):   # #2024: required checks only the ready label's run posts
        self.assertEqual(CFG.label_run_checks, ())
        self.assertEqual(config.parse(json.dumps({**CFG_RAW, 'label_run_checks': ['test']})).label_run_checks,
                         ('test',))
        for bad, says in ((['nope'], 'not one of required_checks'), (['review-check'], 'or head_check'),
                          ('test', 'label_run_checks is'), (['test', 'test'], 'label_run_checks is')):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, says):
                config.parse(json.dumps({**CFG_RAW, 'label_run_checks': bad}))



NOTIFY_SCRIPT = """#!{python} -I
import json, os, subprocess, sys, time
log, mode = sys.argv[1], sys.argv[2]
with open(log, 'a') as f:
    f.write(json.dumps({{'argv': sys.argv[3:], 'tokens': sorted(k for k in os.environ if 'TOKEN' in k.upper()),
                        'stdin': sys.stdin.read()}}) + '\\n')
if mode == 'fail':
    print('::error::from the command')
    sys.exit(3)
if mode in ('hang', 'background'):
    helper = subprocess.Popen(['sleep', '60'])
    with open(log + '.pid', 'w') as f:
        f.write(str(helper.pid))
    print('left a helper', flush=True)
    if mode == 'hang':
        time.sleep(60)
if mode in ('hang-group', 'hang-session'):   # #675: a child in its own process group (coreutils timeout) or session
    new = {{'preexec_fn': os.setpgrp}} if mode == 'hang-group' else {{'start_new_session': True}}
    pids = [subprocess.Popen(['sleep', '60'], **new).pid]
    with open(log + '.pid', 'w') as f:
        f.write(' '.join(map(str, pids)))
    time.sleep(60)
if mode == 'commands':   # #675: both forms of workflow command, mid-line and at a line's start
    print('x ##[warning]legacy mid-line')
    print('##[stop-commands]guessed')
    print('::warning::new form')
if mode == 'slow':
    time.sleep(60)
"""


class Notify(unittest.TestCase):
    """#129: notify_command runs once for each notice the queue posts on an armed PR it passes over (a conflict, a red
    check, a stuck one), so someone learns of it with GitHub notifications off. The state question: it runs again only
    for a new head or reason, never on a later poll or after a restart (the posted comment is the record); a failed
    comment runs nothing until the comment is posted; a missing, failing or hanging command never holds the queue."""
    H, NEW = 'd4' * 20, 'e5' * 20
    RUN = 'https://github.com/owner/proj/actions/runs/11/job/22'

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='pr-queue-notify-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.script = os.path.join(self.dir, 'notify')
        with open(self.script, 'w') as f:
            f.write(NOTIFY_SCRIPT.format(python=sys.executable))
        os.chmod(self.script, 0o755)
        self.log = os.path.join(self.dir, 'calls.jsonl')
        self.comments = []   # what gh pr view shows: the comments the queue posted so far (it remembers nothing else)

    def queue(self, mode='ok', **extra):
        """A new Queue each time: a later run, or a run after a restart, as the cron starts them."""
        raw = {**CFG_RAW, 'notify_command': [self.script, self.log, mode], **extra}
        return make_queue(self.dir, config.parse(json.dumps(raw)))

    def calls(self):
        try:
            with open(self.log) as f:
                return [json.loads(x) for x in f]
        except FileNotFoundError:
            return []

    def helper_pid(self):
        with open(self.log + '.pid') as f:
            pid = int(f.read())
        self.addCleanup(lambda: subprocess.run(['kill', '-9', str(pid)], capture_output=True))
        return pid

    def sweep(self, q, state='DIRTY', head=None, runs=(), dry=False, fail=(), name='build', wf=()):
        """PR 7 (older, `state`, check `name` with `runs`) and PR 8 (behind). Returns (code, log, PRs updated)."""
        head = head or self.H
        rollup = [{'__typename': 'CheckRun', 'workflowName': 'ci', 'name': name, 'startedAt': t, 'conclusion': c,
                   'status': 'COMPLETED', 'detailsUrl': u} for t, c, u in runs]
        listed = [{'number': 7, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': state,
                   'createdAt': '2026-11-07T00:00:07Z', 'statusCheckRollup': rollup, 'headRefOid': head,
                   'baseRefName': 'main'},
                  {'number': 8, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1},
                   'mergeStateStatus': 'BEHIND', 'createdAt': '2026-11-07T00:00:08Z', 'statusCheckRollup': [],
                   'headRefOid': 'f6' * 20, 'baseRefName': 'main'}]
        updated = []

        def gh(*a):
            if listing(a):
                return open_page(listed)
            if a[:3] == ('pr', 'view', '7'):
                return ok(json.dumps({'headRefOid': head, 'mergeStateStatus': state, 'autoMergeRequest': {'m': 1},
                                      'comments': [own(c) for c in self.comments]}))
            if a[:3] == ('pr', 'comment', '7'):
                if 'comment' in fail:
                    return failed('boom')
                self.comments.append(a[-1])
                return ok()
            if a[:2] == ('run', 'list'):
                return ok(json.dumps(list(wf)))
            raise AssertionError(a)
        q.gh = q.gh_write = gh
        q.update = lambda n, d: updated.append(n) or 0
        code, out = run_quiet(q.run, dry)
        return code, out, updated

    def test_a_conflict_runs_the_command_once_with_its_arguments(self):
        code, out, updated = self.sweep(self.queue())
        self.assertEqual((code, updated), (0, [8]))
        self.assertEqual([c['argv'] for c in self.calls()], [[
            'owner/proj', '7', self.H, 'conflict', 'merge conflict with main', 'https://github.com/owner/proj/pull/7']])
        self.assertIn(f'#7: notify_command ran for conflict on {self.H[:12]}', out)

    def test_it_runs_once_per_head_and_reason_not_on_every_poll_or_after_a_restart(self):
        self.sweep(self.queue())
        for _ in range(3):   # later runs: each a new Queue (a restart), the comment on GitHub the only record
            self.sweep(self.queue())
        self.assertEqual(len(self.calls()), 1, 'a later run woke someone again for the same head and reason')
        self.assertEqual(len(self.comments), 1)
        self.sweep(self.queue(), head=self.NEW)   # a push that still conflicts: a new notice
        self.sweep(self.queue(), head=self.NEW)
        self.assertEqual([c['argv'][2] for c in self.calls()], [self.H, self.NEW])
        red = (('2026-11-09T02:00:00Z', 'FAILURE', self.RUN),)
        self.sweep(self.queue(), state='BEHIND', head=self.NEW, runs=red)   # conflict resolved, then red: a new reason
        self.sweep(self.queue(), state='BEHIND', head=self.NEW, runs=red)
        self.assertEqual([c['argv'][3] for c in self.calls()], ['conflict', 'conflict', 'red'])

    def test_a_notice_posted_before_the_key_was_added_wakes_nobody(self):   # old state: told by an older release
        self.sweep(make_queue(self.dir))   # a queue without notify_command posts the notice
        self.assertEqual((len(self.comments), self.calls()), (1, []))
        self.sweep(self.queue())
        self.assertEqual((len(self.comments), self.calls()), (1, []))

    def test_a_red_check_links_its_newest_run(self):
        old = 'https://github.com/owner/proj/actions/runs/10/job/20'
        runs = (('2026-11-09T01:00:00Z', 'FAILURE', old), ('2026-11-09T02:00:00Z', 'FAILURE', self.RUN))
        code, _, updated = self.sweep(self.queue(), state='BEHIND', runs=runs)
        self.assertEqual((code, updated), (0, [8]))
        self.assertEqual([c['argv'] for c in self.calls()], [[
            'owner/proj', '7', self.H, 'red', 'required check build is red', self.RUN]])

    def test_a_red_that_only_cancels_followed_links_the_red_run(self):   # #924 r1: never the cancel, it shows no failure
        cancel = 'https://github.com/owner/proj/actions/runs/12/job/23'
        runs = (('2026-11-09T02:00:00Z', 'FAILURE', self.RUN), ('2026-11-09T03:00:00Z', 'CANCELLED', cancel))
        self.sweep(self.queue(), state='BEHIND', runs=runs)
        q = self.queue(update_when_base_was_red=True)
        q.red_from_old_base = lambda p, cache: ('main is still red', 'build', True)
        self.comments = []
        self.sweep(q, state='BEHIND', runs=runs)
        self.assertEqual([c['argv'][3:] for c in self.calls()],
                         [['red', 'required check build is red', self.RUN],
                          ['base-red', 'required check build failed as on main', self.RUN]])

    def test_a_cancelled_check_on_an_up_to_date_pr_is_stuck(self):
        runs = (('2026-11-09T02:00:00Z', 'CANCELLED', self.RUN),)
        self.sweep(self.queue(), state='BLOCKED', runs=runs, wf=({'status': 'completed', 'workflowName': 'ci'},))
        self.assertEqual([c['argv'][3:] for c in self.calls()],
                         [['stuck', 'required check build ended CANCELLED', self.RUN]])

    def test_a_red_as_on_its_base_is_base_red(self):   # the queue updates it by itself: the adapter decides by kind
        q = self.queue()
        q.red_from_old_base = lambda p, cache: ('main is still red', 'build', True)
        q.cfg = config.parse(json.dumps({**CFG_RAW, 'notify_command': [self.script, self.log, 'ok'],
                                         'update_when_base_was_red': True}))
        self.sweep(q, state='BEHIND', runs=(('2026-11-09T02:00:00Z', 'FAILURE', self.RUN),))
        self.assertEqual([c['argv'][3:] for c in self.calls()],
                         [['base-red', 'required check build failed as on main', self.RUN]])

    def test_a_link_that_is_not_a_web_page_is_replaced_by_the_prs(self):   # GitHub's text, never trusted as a link
        for bad in ('', 'javascript:x', 'http://plain', 'https://a b', None):
            with self.subTest(bad=bad):
                self.comments = []
                if os.path.exists(self.log):
                    os.remove(self.log)
                self.sweep(self.queue(), state='BEHIND', runs=(('2026-11-09T02:00:00Z', 'FAILURE', bad),))
                self.assertEqual(self.calls()[0]['argv'][5], 'https://github.com/owner/proj/pull/7')

    def test_a_failed_comment_runs_nothing_and_the_next_run_does_both(self):   # stopped half-way: nothing told yet
        code, _, updated = self.sweep(self.queue(), fail=('comment',))
        self.assertEqual((code, updated, self.calls()), (0, [8], []))
        self.sweep(self.queue())
        self.assertEqual(len(self.calls()), 1)

    def test_a_dry_run_runs_nothing(self):
        code, _, updated = self.sweep(self.queue(), dry=True)
        self.assertEqual((code, self.calls(), self.comments), (0, [], []))

    def test_without_the_key_nothing_runs(self):   # empty/old config: today's behaviour
        q = make_queue(self.dir)
        self.assertEqual(q.cfg.notify_command, ())
        with unittest.mock.patch.object(Q.subprocess, 'Popen', side_effect=AssertionError('ran a command')):
            code, _, updated = self.sweep(q)
        self.assertEqual((code, updated, len(self.comments)), (0, [8], 1))

    def test_a_missing_command_is_a_warning_and_the_queue_moves_on(self):
        for cmd in ([os.path.join(self.dir, 'nope')], ['pr-queue-notify-not-on-path'], [self.dir]):   # last: a folder
            with self.subTest(cmd=cmd):
                self.comments = []
                q = make_queue(self.dir, config.parse(json.dumps({**CFG_RAW, 'notify_command': cmd})))
                code, out, updated = self.sweep(q)
                self.assertEqual((code, updated), (0, [8]))
                self.assertIn('::warning::pr-queue: notify_command for #7 (conflict) could not start', out)

    def test_a_failing_command_is_a_warning_and_is_not_run_again(self):
        code, out, updated = self.sweep(self.queue('fail'))
        self.assertEqual((code, updated), (0, [8]))
        self.assertIn('::warning::pr-queue: notify_command for #7 (conflict) exited 3', out)
        self.assertIn('  notify| ::error::from the command', out)
        self.assertNotRegex(out, r'(?m)^::error::', 'the command wrote a workflow command into the run log')
        self.sweep(self.queue('fail'))
        self.assertEqual(len(self.calls()), 1, 'a failed command was run again on the next poll')

    def test_a_hanging_command_is_stopped_with_its_session_and_never_holds_the_queue(self):
        start = time.monotonic()
        code, out, updated = self.sweep(self.queue('hang', notify_timeout_seconds=1))
        self.assertLess(time.monotonic() - start, 15, 'the queue waited for a hanging command')
        self.assertEqual((code, updated), (0, [8]))
        self.assertIn('ran longer than 1 s and was stopped', out)
        self.assertIn('  notify| left a helper', out)
        pid = self.helper_pid()
        for _ in range(50):   # killed with the session: gone once its new parent reaped it
            r = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
            if not r.stdout.strip() or r.stdout.strip().startswith('Z'):
                break
            time.sleep(0.1)
        else:
            self.fail('a process the hanging command started still runs')

    def test_a_helper_left_running_after_the_command_exits_does_not_hold_the_run(self):   # output is a file, no pipe
        start = time.monotonic()
        code, out, updated = self.sweep(self.queue('background'))   # default limit: 30 s
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual((code, updated), (0, [8]))
        self.assertIn('#7: notify_command ran for conflict', out)
        self.assertEqual(subprocess.run(['kill', '-0', str(self.helper_pid())]).returncode, 0,
                         'the queue stopped a helper of a command that ended in time')

    def wait_gone(self, pids):
        for _ in range(50):
            alive = []
            for pid in pids:
                r = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
                if r.stdout.strip() and not r.stdout.strip().startswith('Z'):
                    alive.append(pid)
            if not alive:
                return []
            time.sleep(0.1)
        return alive

    def test_a_hanging_command_is_stopped_with_children_in_their_own_group_or_session(self):   # #675 item 2
        for mode in ('hang-group', 'hang-session'):
            with self.subTest(mode=mode):
                self.comments = []
                code, out, updated = self.sweep(self.queue(mode, notify_timeout_seconds=1))
                self.assertEqual((code, updated), (0, [8]))
                self.assertIn('ran longer than 1 s and was stopped', out)
                with open(self.log + '.pid') as f:
                    pids = [int(x) for x in f.read().split()]
                for pid in pids:
                    self.addCleanup(subprocess.run, ['kill', '-9', str(pid)], capture_output=True)
                self.assertEqual(self.wait_gone(pids), [], 'a child of the stopped command still runs')

    def test_without_proc_the_whole_process_group_is_still_killed(self):   # review of #680: never less than killpg
        real = os.listdir

        def no_proc(path='.'):   # a sandbox or a non-Linux runner: /proc cannot be listed
            if str(path) == '/proc':
                raise PermissionError(13, 'Permission denied', path)
            return real(path)
        with unittest.mock.patch.object(Q.os, 'listdir', no_proc):
            code, out, updated = self.sweep(self.queue('hang', notify_timeout_seconds=1))
        self.assertEqual((code, updated), (0, [8]))
        self.assertIn('ran longer than 1 s and was stopped', out)
        self.assertEqual(self.wait_gone([self.helper_pid()]), [], 'a child in the command\'s own group still runs')

    def test_its_output_can_write_no_workflow_command_of_either_form(self):   # #675 item 3: ##[ is read mid-line
        code, out, _ = self.sweep(self.queue('commands'))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        start = next(i for i, x in enumerate(lines) if x.startswith('::stop-commands::'))
        token = lines[start].split('::')[2]
        self.assertRegex(token, r'^[0-9a-f]{32}$')
        end = lines.index(f'::{token}::')
        self.assertEqual(lines[start + 1:end], ['  notify| x ##[warning]legacy mid-line',
                                                '  notify| ##[stop-commands]guessed', '  notify| ::warning::new form'])
        self.assertIn('#7: notify_command ran for conflict', '\n'.join(lines[end + 1:]))   # the queue's own, after
        self.assertNotIn(token, '\n'.join(lines[start + 1:end]))

    def test_commands_are_turned_back_on_even_if_its_output_cannot_be_printed(self):   # review of #680: a finally
        class Ascii(io.StringIO):   # a stdout that cannot write every character (a non-UTF-8 locale)
            def write(self, x):
                if 'legacy' in x:
                    raise UnicodeEncodeError('ascii', x, 0, 1, 'ordinal not in range(128)')
                return super().write(x)
        out = Ascii()
        with contextlib.redirect_stdout(out):
            self.queue('commands').notify(7, self.H, 'conflict', 'merge conflict with main')
        lines = out.getvalue().splitlines()
        token = lines[0].split('::')[2]
        self.assertTrue(lines[0].startswith('::stop-commands::'))
        self.assertEqual(lines[1], f'::{token}::')   # right after the line that failed: nothing else of it is shown
        self.assertIn('::warning::pr-queue: notify_command for #7 (conflict): its output could not all be shown', lines[2])
        self.assertIn('#7: notify_command ran for conflict', lines[3])

    def test_a_spent_budget_posts_nothing_and_the_next_run_tells_it(self):   # review of #680: no wake is lost
        q = self.queue()
        q.notify_spent = Q.NOTIFY_BUDGET   # earlier notices of this run took it all
        code, out, updated = self.sweep(q)
        self.assertEqual((code, updated, self.comments, self.calls()), (0, [8], [], []))
        self.assertIn('#7: this run\'s notify commands used their 300 s, so it does not post this notice yet', out)
        self.sweep(self.queue())   # the next run: a fresh budget, so it posts the notice and runs the command
        self.sweep(self.queue())   # and the one after that runs nothing again
        self.assertEqual((len(self.comments), len(self.calls())), (1, 1))

    def test_a_spent_budget_without_a_command_still_posts(self):   # the budget is only notify_command's
        raw = {**CFG_RAW}
        q = make_queue(self.dir, config.parse(json.dumps(raw)))
        q.notify_spent = Q.NOTIFY_BUDGET
        self.sweep(q)
        self.assertEqual(len(self.comments), 1)

    def test_slow_notices_share_one_budget_per_run(self):   # #675 item 4: four slow ones must not reach the job limit
        with unittest.mock.patch.object(Q, 'NOTIFY_BUDGET', 3.5):
            q = self.queue('slow', notify_timeout_seconds=2)
            start = time.monotonic()
            run_quiet(q.notify, 7, self.H, 'red', 'required check build is red')
            _, out = run_quiet(q.notify, 8, self.H, 'red', 'required check build is red')
            self.assertRegex(out, r'ran longer than 1\.\d+ s')   # what was left, not the full limit
            _, out = run_quiet(q.notify, 9, self.H, 'red', 'required check build is red')
            self.assertLess(time.monotonic() - start, 10)
        self.assertIn("notify_command for #9 (red) not run: this run's notify commands took 3.5 s together", out)
        self.assertEqual([c['argv'][1] for c in self.calls()], ['7', '8'])
        run_quiet(self.queue('ok').notify, 10, self.H, 'red', 'r')   # a new run (a new Queue) has the whole budget
        self.assertEqual([c['argv'][1] for c in self.calls()], ['7', '8', '10'])

    def test_no_temp_file_is_a_warning_not_the_end_of_the_run(self):   # #675 item 5: a full or unwritable temp dir
        with unittest.mock.patch.object(Q.tempfile, 'TemporaryFile', side_effect=OSError(28, 'No space left')):
            code, out, updated = self.sweep(self.queue())
        self.assertEqual((code, updated, len(self.comments)), (0, [8], 1))
        self.assertIn('::warning::pr-queue: notify_command for #7 (conflict) could not start', out)
        self.sweep(self.queue())   # the comment is the record: not tried again
        self.assertEqual(self.calls(), [])

    def test_output_that_cannot_be_read_back_is_not_called_could_not_start(self):   # review of #680, nit
        real = tempfile.TemporaryFile

        class Unreadable:
            def __init__(self):
                self.f = real()

            def __enter__(self):
                return self

            def __exit__(self, *e):
                self.f.close()

            def fileno(self):
                return self.f.fileno()

            def seek(self, *a):
                return self.f.seek(*a)

            def read(self, *a):
                raise OSError(5, 'Input/output error')
        with unittest.mock.patch.object(Q.tempfile, 'TemporaryFile', Unreadable):
            code, out, _ = self.sweep(self.queue())
        self.assertEqual((code, len(self.calls())), (0, 1))
        self.assertIn('notify_command for #7 (conflict) ran, but its output could not be read', out)
        self.assertNotIn('could not start', out)

    def test_a_link_to_another_host_or_repository_is_replaced_by_the_prs(self):   # #675 item 6
        for bad in ('https://evil.example/owner/proj/actions/runs/1', 'https://github.com/other/proj/actions/runs/1',
                    'https://github.com.evil.example/owner/proj/x', 'https://github.com/owner/projx/actions/runs/1',
                    # review of #680: a browser resolves these to another repository, or they hold control characters
                    'https://github.com/owner/proj/../../evil/repo', 'https://github.com/owner/proj/%2e%2e/%2E%2e/evil/r',
                    'https://github.com/owner/proj/.%2e/.%2E/evil/r', 'https://github.com/owner/proj/x/%2F..%2f..',
                    'https://github.com/owner/proj/..\\..\\evil', 'https://github.com/owner/proj/x%5c..%5C..',
                    'https://github.com/owner/proj/./x', 'https://github.com/owner/proj/x\x1b[2J',
                    'https://github.com/owner/proj/x\x00', 'https://github.com/owner/proj/x\ty', 'https://github.com/owner/proj/é'):
            with self.subTest(bad=bad):
                self.comments = []
                if os.path.exists(self.log):
                    os.remove(self.log)
                self.sweep(self.queue(), state='BEHIND', runs=(('2026-11-09T02:00:00Z', 'FAILURE', bad),))
                calls = self.calls()   # a NUL must not stop the command from starting
                self.assertEqual([c['argv'][5] for c in calls], ['https://github.com/owner/proj/pull/7'])
        for run in ('https://github.com/Owner/Proj/actions/runs/11/job/22',   # GitHub's names ignore case
                    'https://github.com/owner/proj/actions/runs/11?check_suite_focus=..#step:3:..',   # not the path
                    'https://github.com/owner/proj/blob/main/a..b%20c'):
            with self.subTest(good=run):
                self.comments = []
                os.remove(self.log)
                self.sweep(self.queue(), state='BEHIND', runs=(('2026-11-09T02:00:00Z', 'FAILURE', run),))
                self.assertEqual(self.calls()[0]['argv'][5], run)

    def test_a_deleted_queue_comment_runs_the_command_once_more_then_never(self):   # #675 item 7: old state gone
        self.sweep(self.queue())
        self.comments = []   # someone deleted the notice (or the write token's login changed: none is "own" now)
        self.sweep(self.queue())
        self.sweep(self.queue())
        self.assertEqual(len(self.calls()), 2)

    def test_the_command_gets_no_token_and_no_stdin(self):
        env = {Q.READ_TOKEN: 'r', Q.WRITE_TOKEN: 'w', 'GH_TOKEN': 'g', 'GITHUB_TOKEN': 'x',
               'ACTIONS_RUNTIME_TOKEN': 'a', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'i', 'MY_api_token': 'm', 'KEEP': 'k'}
        with unittest.mock.patch.dict(os.environ, env):
            self.sweep(self.queue())
        self.assertEqual((self.calls()[0]['tokens'], self.calls()[0]['stdin']), ([], ''))

    def test_githubs_text_is_one_argument_never_a_shell_line(self):
        name = 'b $(touch PWNED) `touch PWNED2`; touch PWNED3'
        q = self.queue(required_checks=['build', 'test', 'review-check', name])
        cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, cwd)
        self.sweep(q, state='BEHIND', runs=(('2026-11-09T02:00:00Z', 'FAILURE', self.RUN),), name=name)
        self.assertEqual(self.calls()[0]['argv'][4], f'required check {name} is red')
        self.assertEqual([x for x in os.listdir(self.dir) if x.startswith('PWNED')], [])

    def test_the_config_keys_are_checked(self):
        good = config.parse(json.dumps({**CFG_RAW, 'notify_command': ['queue-notify', '--to', 'a b', ''],
                                        'notify_timeout_seconds': 5}))
        self.assertEqual((good.notify_command, good.notify_timeout_seconds), (('queue-notify', '--to', 'a b', ''), 5))
        self.assertEqual((CFG.notify_command, CFG.notify_timeout_seconds), ((), 30))
        for bad in ('queue-notify --to x', [], [''], [' x'], ['./notify'], ['bin/notify'], ['/x', 3], ['/x\0'],
                    ['/x', 'a\0b'], {'cmd': '/x'}, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, 'notify_command is'):
                config.parse(json.dumps({**CFG_RAW, 'notify_command': bad}))
        for bad in (0, 301, True, '5', 1.5):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, 'notify_timeout_seconds is'):
                config.parse(json.dumps({**CFG_RAW, 'notify_command': ['/x'], 'notify_timeout_seconds': bad}))
        with self.assertRaisesRegex(config.ConfigError, 'notify_timeout_seconds without notify_command'):
            config.parse(json.dumps({**CFG_RAW, 'notify_timeout_seconds': 5}))

    def test_a_release_without_the_key_refuses_a_config_with_it(self):   # the rollout order: code first, then key
        old = {k: v for k, v in config.KEYS.items() if not k.startswith('notify_')}
        with unittest.mock.patch.object(config, 'KEYS', old), \
                self.assertRaisesRegex(config.ConfigError, "unknown key 'notify_command'"):
            config.parse(json.dumps({**CFG_RAW, 'notify_command': ['/x']}))


class PriorityLabels(unittest.TestCase):
    """`priority_labels` (README.md, "Priority"): an armed PR carrying an earlier one of the labels is updated before
    one without, ties keep the queue's order (oldest first). Without the key the order and the list call are today's."""
    PRIO = {**CFG_RAW, 'priority_labels': ['speed', 'usage']}
    RUNNING = StuckUpToDate.checks(test='IN_PROGRESS')

    def setUp(self):
        d = tempfile.mkdtemp(prefix='pr-queue-priority-')
        self.addCleanup(shutil.rmtree, d, True)
        self.q = make_queue(d, sleeps=[])

    @staticmethod
    def pr(n, labels=(), state='BEHIND', rollup=None):
        return {'number': n, 'title': 't', 'isDraft': False, 'autoMergeRequest': {'m': 1}, 'mergeStateStatus': state,
                'createdAt': f'2026-11-07T00:00:0{n}Z', 'headRefOid': f'{n}' * 40, 'baseRefName': 'main',
                'statusCheckRollup': StuckUpToDate.checks() if rollup is None else rollup,
                'labels': [{'name': x, 'color': 'ededed', 'description': ''} for x in labels]}

    def sweep(self, lists, raw, passed):
        """The PRs one run tries to update, in order (each passed over when `passed`, so all are tried), and the
        fields each list call asked for. `lists`: what each list call answers, the last one again after that."""
        self.q.cfg = config.parse(json.dumps(raw))
        self.q.tell_red = lambda *a, **k: None
        updated, fields = [], []

        def gh(*a):
            if listing(a):
                fields.append(a[3])
                return open_page(lists[min(len(fields), len(lists)) - 1])
            raise AssertionError(a)
        self.q.gh = self.q.gh_write = gh
        self.q.update = lambda n, d: updated.append(n) or (Q.PASSED if passed else 0)
        code, out = run_quiet(self.q.run, False)
        self.assertEqual(code, 0, out)
        return updated, fields, out

    def test_the_order(self):   # every PR behind and green, each passed over: the whole order of one run
        pr, prio, today = self.pr, self.PRIO, CFG_RAW
        for name, prs, raw, want in (
                ('an earlier label first, ties oldest first', [pr(1), pr(2, ['usage']), pr(3, ['speed']),
                                                                pr(4, ['speed']), pr(5, ['other'])], prio, [3, 4, 2, 1, 5]),
                ('the earliest label a PR carries counts', [pr(1, ['usage']), pr(2, ['usage', 'speed'])], prio, [2, 1]),
                ('both carry the earliest: oldest first', [pr(1, ['speed']), pr(2, ['usage', 'speed'])], prio, [1, 2]),
                ('names match ignoring case, as GitHub compares them', [pr(1), pr(2, ['Speed'])], prio, [2, 1]),
                ('a label removed (or never added): oldest first', [pr(1), pr(2)], prio, [1, 2]),
                ('a label that does not exist never matches', [pr(1), pr(2)], {**CFG_RAW, 'priority_labels': ['x']},
                 [1, 2]),
                ('without the key: today\'s order', [pr(1), pr(2, ['speed'])], today, [1, 2]),
                ('an empty list: today\'s order', [pr(1), pr(2, ['speed'])], {**CFG_RAW, 'priority_labels': []},
                 [1, 2])):
            with self.subTest(name):
                order, fields, out = self.sweep([prs], raw, passed=True)
                self.assertEqual(order, want, out)
                self.assertEqual(['labels(' in query for query in fields], [bool(raw.get('priority_labels'))],
                                 'the list asks for labels only when the key names one')

    def test_a_pr_that_may_be_in_flight_holds_the_queue_whatever_its_labels(self):
        """A behind priority PR is not updated while an older unlabelled one runs its checks, or may (UNKNOWN: GitHub
        is still computing its state): two PRs in flight cost the second to merge a second CI run."""
        pr, running = self.pr, self.RUNNING
        red = StuckUpToDate.checks(test='FAILURE')
        for name, lists, want in (
                ('up to date, checks running', [[pr(1, state='BLOCKED', rollup=running), pr(2, ['speed'])]], []),
                ('UNKNOWN, then up to date with checks running', [[pr(1, state='UNKNOWN', rollup=running),
                                                                   pr(2, ['speed'])],
                                                                  [pr(1, state='BLOCKED', rollup=running),
                                                                   pr(2, ['speed'])]], []),
                ('up to date but red: told and passed over', [[pr(1, state='BLOCKED', rollup=red), pr(2, ['speed']),
                                                              pr(3)]], [2]),
                # without the key the oldest behind PR goes first; with it a younger one in flight holds the queue
                ('older behind, younger up to date running', [[pr(1), pr(2, state='BLOCKED', rollup=running)]],
                 {'with': [], 'without': [1]})):
            for raw in (self.PRIO, CFG_RAW):
                key = 'with' if 'priority_labels' in raw else 'without'
                with self.subTest(name, key=key):
                    order, _, out = self.sweep(lists, raw, passed=False)
                    self.assertEqual(order, want[key] if isinstance(want, dict) else want, out)

    def test_the_key_is_checked(self):
        self.assertEqual(CFG.priority_labels, ())
        self.assertEqual(config.parse(json.dumps(self.PRIO)).priority_labels, ('speed', 'usage'))
        self.assertEqual(config.parse(json.dumps({**CFG_RAW, 'priority_labels': []})).priority_labels, ())
        for bad in ('speed', [''], [' speed'], ['a\nb'], [1], ['speed', 'speed'], ['Speed', 'speed'], {'speed': 1},
                    None, ['x' * 51]):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, 'priority_labels is'):
                config.parse(json.dumps({**CFG_RAW, 'priority_labels': bad}))


# --- the fast lane (config `fast`, fast_lane.py, README.md "Fast lane") ------------------------------------------------
FAST_RAW = {k: v for k, v in CFG_RAW.items() if k != 'head_check'}
FAST_RAW['fast'] = {'ready': 'auto-merge', 'hold_labels': ['hold'], 'authors': ['owner', 'owner-agents'],
                    'unrelated': {'issue_label': 'ci:unrelated-failure', 'never': ['build'],
                                  'paths': {'review-check': ['docs/**'], 'test': ['tests/**']}, 'shared': ['ci/**'],
                                  'base_red': True}}
REQUIRED_RULE = {'type': 'required_status_checks', 'ruleset_id': 7, 'parameters': {'required_status_checks': [
    {'context': c} for c in ('build', 'test', 'review-check')]}}


def fast_check(name, conclusion, url=None, workflow='CI', started='2026-12-19T01:00:00Z'):
    return {'__typename': 'CheckRun', 'name': name, 'workflowName': workflow, 'status': 'COMPLETED' if conclusion else
            'IN_PROGRESS', 'conclusion': conclusion, 'startedAt': started,
            'detailsUrl': url or f'https://github.com/{REPO}/actions/runs/1/job/{len(name)}'}


JOB = (['Run tests'], ['tests/a.test.py: test_a failed'])   # a job's failed steps and failing tests (FastGh jobs)


class FastGh:
    """`gh` for the fast lane: the open PRs, their views, their files, the base's checks and branch rules, the gate
    App's runs and the issues; every write is recorded, and a merge takes the PR off the list (GitHub's state, the only
    state the fast lane keeps). base: {(sha, check): conclusion or {'conclusion', 'status', 'workflow'}}; rules: the
    ruleset rules of main ('fail': the read fails); protection: its classic rules (None: not protected); recheck:
    {n: fields} a later read of PR n shows; runs: the workflow runs on every head; app_runs: an App's runs (the gate
    App's, or the one a rule pins a check to; 'app' in fail: that read fails); can_bypass: what a ruleset says of the
    token. A base run has its workflow's event and branch ('event', 'branch'; default a push to main). merge_fails:
    {n: (stderr, merged)} the REST merge of PR n fails with (merged: GitHub merged it, the answer was lost); 'view' in
    fail: reading a PR back fails. labelled: {n: [(login, label)]} the labeled events of PR n, oldest first ('events' in
    fail: that read fails); writers: the logins with write access; unindexed: issue numbers search does not find yet.
    jobs: {job id: (failed step names, failure annotation messages)} (default JOB; a base run's job is 77, or its
    'job'); tested: the base each PR job's tested-base note names (None: no note); going: base commits with a CI run
    queued ('jobs' in fail: the job reads fail). An app run with a 'path' is of that workflow file. prev: the
    conclusion of the run before this one (sweep_scope; its run is 5, number 12)."""
    def __init__(self, prs, files=None, base=None, issues=(), refuse_admin=False, fail=(), rules=(REQUIRED_RULE,),
                 protection=None, recheck=None, runs=None, app_runs=(), can_bypass='pull_requests_only',
                 merge_fails=None, labelled=None, writers=('owner',), unindexed=(), jobs=None, tested='e5' * 20,
                 going=(), prev='success'):
        self.labelled, self.writers, self.unindexed = labelled or {}, set(writers), set(unindexed)
        self.jobs, self.tested, self.going, self.prev = jobs or {}, tested, set(going), prev
        self.prs = {p['number']: p for p in prs}
        self.files, self.base, self.issues = files or {}, base or {}, list(issues)
        self.refuse_admin, self.fail, self.writes, self.comments = refuse_admin, set(fail), [], {}
        self.rules, self.protection, self.recheck, self.can_bypass = rules, protection, recheck or {}, can_bypass
        self.runs = [{'status': 'in_progress', 'workflowName': 'CI'}] if runs is None else runs
        self.app_runs, self.suites, self.merge_fails = list(app_runs), [], merge_fails or {}

    def __call__(self, *a):
        a = list(a)
        if listing(a):
            return list_reply(a, list(self.prs.values()))
        if a[:2] == ['pr', 'view']:
            if 'view' in self.fail:
                return failed()
            n = int(a[2])
            p = self.prs.get(n)
            return ok(json.dumps({**(p or {}), 'number': n, 'state': 'OPEN' if p else 'MERGED',
                                  'headRefOid': (p or {}).get('headRefOid', ''),
                                  'comments': [{'body': b, 'viewerDidAuthor': True} for b in self.comments.get(n, [])],
                                  **(self.recheck.get(n, {}) if p else {})}))
        if a[:2] == ['run', 'list']:
            return ok(json.dumps(self.runs))
        url = next((x for x in a if x.startswith('repos/')), '')
        if a[0] == 'api' and '/rules/branches/' in url:
            return failed() if self.rules == 'fail' else ok(''.join(json.dumps(r) + '\n' for r in self.rules))
        if a[0] == 'api' and '/rulesets/' in url:
            return failed() if self.can_bypass == 'fail' else ok(self.can_bypass + '\n')
        if a[0] == 'api' and url.endswith('/protection'):
            return failed('gh: Branch not protected (HTTP 404)') if self.protection is None \
                else ok(json.dumps(self.protection))
        if a[0] == 'api' and '/files' in url:
            if 'files' in self.fail:
                return failed()
            n = int(url.split('/pulls/')[1].split('/')[0])
            return ok('\n'.join(self.files.get(n, [])) + '\n')
        if a[0] == 'api' and '/commits?sha=' in a[1]:
            return failed() if 'base' in self.fail else ok('\n'.join(['d4' * 20, 'e5' * 20]) + '\n')
        if a[0] == 'api' and '/actions/runs?check_suite_id=' in url:
            got = self.suites[int(url.split('=')[1]) - 1]
            return ok(json.dumps([{'name': got.get('workflow', 'CI'), 'event': got.get('event', 'push'),
                                   'head_branch': got.get('branch', 'main'),
                                   'path': got.get('path', '.github/workflows/ci.yml')}]))
        if a[0] == 'api' and '/actions/runs?head_sha=' in url:
            return ok(json.dumps([{'name': 'CI', 'event': 'push', 'head_branch': 'main', 'status': 'queued'}]
                                 if url.split('=')[1].split('&')[0] in self.going else []))
        if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/actions/jobs/(\d+)', url)):
            steps = self.jobs.get(int(m[1]), JOB)[0]
            return failed() if 'jobs' in self.fail else ok(json.dumps(steps))
        if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/check-runs/(\d+)/annotations\?per_page=100', url)):
            tests = self.jobs.get(int(m[1]), JOB)[1]
            notes = [{'annotation_level': 'failure', 'path': '.github', 'title': '', 'message': x}
                     for x in ['Process completed with exit code 1.', *tests]]
            if self.tested and int(m[1]) != 77:
                notes.append({'annotation_level': 'notice', 'title': Q.TESTED_BASE, 'message': self.tested})
            return ok(json.dumps(notes))
        if a[0] == 'api' and url == f'repos/{REPO}/actions/runs/5':
            return ok(json.dumps([3, 12, '2026-12-19T03:00:00Z']))
        if a[0] == 'api' and url.startswith(f'repos/{REPO}/actions/workflows/3/runs?'):
            return ok(''.join(json.dumps(r) + '\n' for r in ([12, 'queued', None],
                                                              [11, 'completed', self.prev], [10, 'completed', 'success'])))
        if a[0] == 'api' and '/check-runs?' in a[1]:
            sha = a[1].split('/commits/')[1].split('/')[0]
            query = urllib.parse.parse_qs(a[1].split('?', 1)[1])
            name = query['check_name'][0]
            if 'app_id' in query:
                if 'app' in self.fail:
                    return failed()
                runs = []
                for r in self.app_runs:
                    if 'path' in r:
                        self.suites.append({'event': 'pull_request', 'branch': 'feature', 'path': r['path']})
                        r = {**{k: v for k, v in r.items() if k != 'path'}, 'check_suite': {'id': len(self.suites)}}
                    runs.append({'name': name, 'app': {'id': int(query['app_id'][0])},
                                 'started_at': '2026-12-19T02:00:00Z', **r})
                return ok(json.dumps({'check_runs': runs}))
            got = self.base.get((sha, name))
            got = {'conclusion': got} if isinstance(got, str) else got
            runs = []
            if got:
                self.suites.append(got)
                runs = [{'name': name, 'status': got.get('status', 'completed'), 'conclusion': got.get('conclusion'),
                         'id': got.get('job', 77),
                         'completed_at': '2026-12-19T00:00:00Z', 'html_url': f'https://github.com/{REPO}/runs/9',
                         'check_suite': {'id': len(self.suites)}}]
            return ok(json.dumps({'check_runs': runs}))
        if a[0] == 'api' and a[1].endswith('/status'):
            return ok(json.dumps({'statuses': []}))
        if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/issues/(\d+)/events\?per_page=100', url)):
            return failed() if 'events' in self.fail else ok(''.join(
                json.dumps({'a': who, 'l': label}) + '\n' for who, label in self.labelled.get(int(m[1]), [])))
        if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/collaborators/([^/]+)/permission', url)):
            return ok(('write' if urllib.parse.unquote(m[1]) in self.writers else 'read') + '\n')
        if a[:2] == ['issue', 'list']:   # GitHub's order: the newest first
            if 'issues' in self.fail:
                return failed()
            got = sorted(self.issues, key=lambda i: -i['number'])
            if '--search' in a:
                phrase = re.search(r'"(.*)"', a[a.index('--search') + 1])[1]
                got = [i for i in got if phrase in i['title'] and i['number'] not in self.unindexed]
            return ok(json.dumps(got[:int(a[a.index('--limit') + 1])]))
        self.writes.append(a)
        if a[:2] == ['label', 'create']:
            return failed('label already exists')
        if a[:2] == ['issue', 'reopen']:
            next(i for i in self.issues if i['number'] == int(a[2]))['state'] = 'OPEN'
            return ok()
        if a[:2] == ['issue', 'create']:
            num = 900 + len(self.issues)
            self.issues.append({'number': num, 'title': a[a.index('--title') + 1], 'state': 'OPEN'})
            return ok(f'https://github.com/{REPO}/issues/{num}\n')
        if a[:2] == ['pr', 'comment']:
            self.comments.setdefault(int(a[2]), []).append(a[a.index('--body') + 1])
            return ok()
        if a[:2] == ['pr', 'merge']:
            n = int(a[2])
            if '--admin' in a and self.refuse_admin:
                return failed('GraphQL: Repository rule violations found')
            if a[a.index('--match-head-commit') + 1] != self.prs[n]['headRefOid']:
                return failed('Head branch was modified')
            del self.prs[n]
            return ok()
        if a[:3] == ['api', '-X', 'PUT'] and url.endswith('/merge'):   # the REST merge: GitHub judges its rules now
            n, f = int(url.split('/')[-2]), dict(x.split('=', 1) for x in a[a.index('-f'):] if '=' in x)
            if n not in self.prs:
                return failed('gh: Pull Request is not mergeable (HTTP 405)')
            if f['sha'] != self.prs[n]['headRefOid']:
                return failed('gh: Head branch was modified. Review and try the merge again. (HTTP 409)')
            err, merged = self.merge_fails.get(n, (None, True))
            if merged:
                del self.prs[n]
            return failed(err) if err else ok()
        return failed(f'FastGh: unexpected {a[:3]}')

    def kinds(self):
        return [('pr', 'merge', w[3].split('/')[-2], False) if w[:3] == ['api', '-X', 'PUT'] else
                (w[0], w[1], w[2] if w[0] == 'pr' else '', '--admin' in w) for w in self.writes]


class RejudgeGh(FastGh):
    """FastGh plus what rejudge reads and asks: the head check job's config note (`note`), its run 1 on PR 1's head,
    and a re-run of the job."""
    def __init__(self, prs, note, job=12, **kw):
        super().__init__(prs, **kw)
        self.note, self.job = note, job

    def __call__(self, *a):
        if a[0] == 'api' and re.fullmatch(rf'repos/{REPO}/check-runs/{self.job}/annotations\?per_page=100', a[1]):
            return ok(json.dumps([{'title': Q.CONFIG_NOTE, 'message': self.note}]))
        if a[0] == 'api' and (m := re.fullmatch(rf'repos/{REPO}/actions/runs/1(/jobs\?.*)?', a[1])):
            if m[1]:
                return ok(json.dumps({'total_count': 1, 'jobs': [
                    {'id': self.job, 'run_id': 1, 'name': 'review-check', 'conclusion': 'success',
                     'check_run_url': f'https://api.github.com/repos/{REPO}/check-runs/{self.job}'}]}))
            return ok(json.dumps({'id': 1, 'head_sha': '01' * 20, 'repository': {'full_name': REPO},
                                  'status': 'completed'}))
        if a[:2] == ('run', 'rerun'):
            self.writes.append(list(a))
            return ok()
        return super().__call__(*a)


class FastLane(unittest.TestCase):
    CFG = config.parse(json.dumps(FAST_RAW))

    def pr(self, n, checks=None, **kw):
        checks = {'build': 'SUCCESS', 'test': 'SUCCESS', 'review-check': 'SUCCESS', **(checks or {})}
        return {'number': n, 'title': f'pr {n}', 'isDraft': False, 'autoMergeRequest': {'enabledAt': 'x'},
                'mergeStateStatus': 'BLOCKED' if 'FAILURE' in checks.values() else 'CLEAN',
                'createdAt': f'2026-12-19T00:00:{n:02}Z', 'headRefOid': f'{n:02}' * 20, 'baseRefName': 'main',
                'labels': [], 'author': {'login': 'owner'}, 'isCrossRepository': False, 'reviewDecision': '',
                'statusCheckRollup': [fast_check(c, v) for c, v in checks.items() if v != 'none'], **kw}

    def sweep(self, gh, cfg=None, dry=False, write=None, env=None):
        with tempfile.TemporaryDirectory() as d:
            q = make_queue(d, cfg=cfg or self.CFG)
            q.gh, q.gh_write = gh, write or gh
            code, out = run_quiet(lambda: Q.fast_lane.FastLane(q).sweep(dry, env or {}))
        self.assertEqual(code, 0, out)
        return out

    def test_a_head_check_judged_under_an_older_config_is_never_merged_on_it(self):
        # A7 where the queue merges: a green head check judged by the default branch's older (looser) config is judged
        # again before any merge, once per head and config; until it is, the PR is not merged.
        old, new = '0c' * 20, '1c' * 20
        d = tempfile.mkdtemp(prefix='pr-queue-fast-')
        self.addCleanup(shutil.rmtree, d, True)
        cfg = dataclasses.replace(self.CFG, head_check='review-check', blob=new)

        def sweep(note, job=12):   # a re-run's job has a new id
            checks = [fast_check(c, 'SUCCESS') for c in ('build', 'test')] + [
                fast_check('review-check', 'SUCCESS', f'https://github.com/{REPO}/actions/runs/1/job/{job}')]
            gh = RejudgeGh([self.pr(1, statusCheckRollup=checks)], note, job)
            q = make_queue(d, cfg=cfg)
            q.gh = q.gh_write = gh
            code, out = run_quiet(lambda: Q.fast_lane.FastLane(q).sweep(False))
            self.assertEqual(code, 0, out)
            return gh, out
        gh, out = sweep(old)
        self.assertEqual(gh.kinds(), [('run', 'rerun', '', False)], out)
        gh, out = sweep(old)   # asked before (or a stop after the record): told how, never merged, never asked again
        self.assertEqual(gh.kinds(), [('pr', 'comment', '1', False)], out)
        self.assertIn('was judged under an older config', gh.comments[1][0])
        gh, out = sweep(new, 13)   # the re-run judged it under today's config: merged as any green
        self.assertEqual(gh.kinds(), [('pr', 'merge', '1', False)], out)

    def test_every_green_ready_pr_merges_in_one_sweep_at_its_head(self):
        prs = [self.pr(1), self.pr(2), self.pr(3, {'test': None}), self.pr(4, isDraft=True),
               self.pr(5, autoMergeRequest=None), self.pr(6, labels=[{'name': 'Hold'}]),
               self.pr(7, author={'login': 'app/stranger'}), self.pr(8, author={'login': 'app/owner-agents'}),
               self.pr(9, {'test': 'none'})]
        prs += [self.pr(n, isDraft=True, createdAt='2026-12-20T00:00:00Z', headRefOid=f'{n:040x}')
                for n in range(10, 111)]
        gh = FastGh(reversed(prs))
        out = self.sweep(gh)
        self.assertEqual(gh.kinds(), [('pr', 'merge', '1', False), ('pr', 'merge', '2', False),
                                      ('pr', 'merge', '8', False)], out)
        self.assertTrue(all('sha=' + f'{int(w[3].split("/")[-2]):02}' * 20 in w for w in gh.writes), gh.writes)
        self.assertNotIn('update-branch', out + repr(gh.writes))

    def test_a_hold_or_pending_check_past_the_first_page_still_blocks_a_merge(self):
        gh = FastGh([self.pr(1), self.pr(2), self.pr(3)])

        def read(*a):
            if listing(a):
                answer = json.loads(gh(*a).stdout)
                one, two, _ = answer['data']['repository']['pullRequests']['nodes']
                one['labels'] = page([{'name': 'other'}], 'labels')
                contexts = two['commits']['nodes'][0]['commit']['statusCheckRollup']['contexts']
                contexts['pageInfo'] = page_info('checks')
                return ok(json.dumps(answer))
            if 'more=labels' in a:
                return ok(json.dumps({'data': {'node': {'labels': page([{'name': 'hold'}])}}}))
            if 'more=checks' in a:
                rollup = {'contexts': page([fast_check('test', None)])}
                return ok(json.dumps({'data': {'node': {'statusCheckRollup': rollup}}}))
            return gh(*a)
        out = self.sweep(read)
        self.assertEqual(gh.kinds(), [('pr', 'merge', '3', False)], out)

    def test_a_later_page_failure_merges_the_green_pr_but_fails_without_cleanup(self):
        gh = FastGh([self.pr(1), self.pr(2)])
        with tempfile.TemporaryDirectory() as d:
            q = make_queue(d, cfg=dataclasses.replace(self.CFG, list_limit=1))
            q.gh = lambda *a: failed() if 'after=p1' in a else gh(*a)
            q.gh_write = gh
            q.prune_records = self.fail
            code, out = run_quiet(q.main)
        self.assertEqual((code, gh.kinds()), (1, [('pr', 'merge', '1', False)]), out)
        self.assertIn('incomplete open PR list after 1 PRs', out)
        self.sweep(gh)
        self.assertEqual([x[2] for x in gh.kinds()], ['1', '2'])

    def test_a_green_blocked_pr_merges_by_rest_at_its_head_counting_only_the_pinned_apps_run(self):
        # GitHub can leave a green PR BLOCKED (#2829 in the project): the REST merge asks GitHub now, pinned to the
        # head. The owner's token may pass the rules, so a run of a pinned check's name from another App never counts.
        pin = (dict(REQUIRED_RULE, parameters={'required_status_checks': [
            {'context': 'build', 'integration_id': 9}, {'context': 'test'}, {'context': 'review-check'}]}),)
        done = {'status': 'completed', 'conclusion': 'success'}
        moved = 'gh: Head branch was modified. Review and try the merge again. (HTTP 409)'
        for name, kw, merges, told in (
                ('pinned App green', {'app_runs': [done]}, ['1'], None),
                ('only another App green', {'app_runs': []}, [], None),
                ('head moved', {'app_runs': [done], 'merge_fails': {1: (moved, False)}}, ['1'], None),
                ('merged, answer lost', {'app_runs': [done], 'merge_fails': {1: ('stuck', True)}}, ['1'], None),
                ('read-back fails', {'app_runs': [done], 'merge_fails': {1: ('gh: Not allowed (HTTP 405)', False)},
                                     'fail': ['view']},
                 ['1'], None),
                ('refused', {'app_runs': [done], 'merge_fails': {1: ('gh: Not allowed (HTTP 405)', False)}}, ['1'],
                 'merge refused by GitHub')):
            with self.subTest(name):
                gh = FastGh([self.pr(1, mergeStateStatus='BLOCKED')], rules=pin, **kw)
                out = self.sweep(gh)
                self.sweep(gh)   # runs again: merged = gone; otherwise judged anew, told at most once per head
                self.assertEqual([w[2] for w in gh.kinds() if w[1] == 'merge'][:1], merges, out)
                self.assertTrue(all(w[0] == 'api' and f'sha={"01" * 20}' in w and 'merge_method=squash' in w
                                    for w in gh.writes if any('merge' in x for x in w[:4])), gh.writes)
                self.assertEqual(len(gh.comments.get(1, [])), 0 if told is None else 1, out)
                if told:
                    self.assertIn(told, gh.comments[1][0])
                else:
                    self.assertNotIn('was refused', out)

    def test_a_conflict_is_told_once_per_head_and_never_merged(self):
        gh = FastGh([self.pr(1, mergeStateStatus='DIRTY')])
        self.sweep(gh)
        self.sweep(gh)   # runs again: the comment of the same head is there
        self.assertEqual(gh.kinds(), [('pr', 'comment', '1', False)])
        self.assertIn('merge conflict with main', gh.comments[1][0])

    def test_a_red_shown_unrelated_files_one_issue_comments_and_merges_with_the_bypass(self):
        # the write token (a fine-grained one) may not read check runs: every rollup read goes through the read token
        gh = FastGh([self.pr(1, {'test': 'FAILURE'})], files={1: ['src/a.py']})
        write = lambda *a: failed('Resource not accessible by personal access token') \
            if 'statusCheckRollup' in ''.join(a) else gh(*a)
        out = self.sweep(gh, write=write)
        self.assertEqual(gh.kinds(), [('label', 'create', '', False), ('issue', 'create', '', False),
                                      ('pr', 'comment', '1', False), ('pr', 'merge', '1', True)], out)
        body = gh.writes[1][gh.writes[1].index('--body') + 1]
        self.assertIn('/actions/runs/1/job/4', body)
        self.assertIn('fast.unrelated.paths', body)
        self.assertIn('ci:unrelated-failure', gh.writes[1])
        self.assertIn('#900', gh.comments[1][0])

    def test_stopped_after_the_issue_the_next_run_reuses_it_and_merges(self):
        gh = FastGh([self.pr(1, {'test': 'FAILURE'})], files={1: ['src/a.py']}, refuse_admin=True)
        self.sweep(gh)   # issue and comment, then GitHub refuses the admin merge: told once
        self.assertIn('owner bypass refused', gh.comments[1][-1])
        gh.refuse_admin, gh.writes, gh.issues[0]['state'] = False, [], 'CLOSED'
        self.sweep(gh)   # the same issue, opened again (it failed this way again), never a second one
        self.assertEqual(gh.kinds(), [('label', 'create', '', False), ('issue', 'reopen', '', False),
                                      ('pr', 'merge', '1', True)])
        self.assertEqual([(i['number'], i['state']) for i in gh.issues], [(900, 'OPEN')])

    def test_a_follow_up_issue_is_found_among_any_number_and_right_after_it_was_made(self):
        # More than a page of labelled issues: the PR's old closed one is found by title and opened again; one made a
        # moment ago that search does not list yet is found among the newest.
        title = Q.fast_lane.issue_title('test', 1)
        others = [{'number': k, 'title': Q.fast_lane.issue_title('test', 1000 + k), 'state': 'CLOSED'}
                  for k in range(2, 1200)]
        for name, mine, unindexed, reopened in (('old', 1, (), True), ('just made', 5000, (5000,), False)):
            with self.subTest(name):
                gh = FastGh([self.pr(1, {'test': 'FAILURE'})], files={1: ['src/a.py']}, unindexed=unindexed,
                            issues=[{'number': mine, 'title': title, 'state': 'CLOSED' if reopened else 'OPEN'},
                                    *others])
                out = self.sweep(gh)
                self.assertEqual(gh.kinds(), [('label', 'create', '', False)] + [('issue', 'reopen', '', False)] *
                                 reopened + [('pr', 'comment', '1', False), ('pr', 'merge', '1', True)], out)
                self.assertIn(f'#{mine}', gh.comments[1][0])

    def test_a_label_readies_only_a_same_repository_pr_and_only_from_a_writer(self):
        # Anyone with triage can label, and a fork's head can change after the label (auto-merge turns itself off
        # then, a label does not): the newest time the label was put on counts, and only a writer's.
        cfg = config.parse(json.dumps({**FAST_RAW, 'fast': {'ready': 'label:Merge'}}))
        on = {'labels': [{'name': 'merge'}]}
        gh = FastGh([self.pr(1, **on), self.pr(2, **on), self.pr(3, **on), self.pr(4, **on, isCrossRepository=True),
                     self.pr(5), self.pr(6, **on), self.pr(7, **on)],
                    labelled={1: [('owner', 'Merge')], 2: [('triager', 'merge')],
                              3: [('owner', 'merge'), ('triager', 'other'), ('triager', 'merge')],
                              4: [('owner', 'merge')], 5: [('owner', 'merge')], 6: [('owner', 'merge')],
                              7: [('triager', 'merge'), ('owner', 'merge')]},
                    writers=('owner', 'triager-not'))
        out = self.sweep(gh, cfg)
        self.assertEqual(gh.kinds(), [('pr', 'merge', '1', False), ('pr', 'merge', '6', False),
                                      ('pr', 'merge', '7', False)], out)
        self.assertIn('skip #2: the Merge label was put on by triager, who has no write access', out)
        gh = FastGh([self.pr(1, **on)], labelled={1: [('owner', 'merge')]}, fail=('events',))
        out = self.sweep(gh, cfg)   # a failed read readies nothing
        self.assertEqual(gh.kinds(), [], out)

    def test_a_red_with_no_evidence_is_told_and_waits(self):
        gh = FastGh([self.pr(1, {'review-check': 'FAILURE'})], files={1: ['docs/x.md']},
                    base={('d4' * 20, 'review-check'): 'SUCCESS'})
        self.sweep(gh)
        self.assertEqual(gh.kinds(), [('pr', 'comment', '1', False)])
        self.assertIn('required check review-check is red', gh.comments[1][0])

    def test_a_check_listed_never_is_never_bypassed_even_when_red_on_the_base(self):
        gh = FastGh([self.pr(1, {'build': 'FAILURE'})], base={('d4' * 20, 'build'): 'FAILURE'})
        self.sweep(gh)
        self.assertEqual(gh.kinds(), [('pr', 'comment', '1', False)])

    def test_paths_evidence_needs_the_complete_file_list_touching_none_of_the_checks_paths(self):
        # a change to a shared path (the project's workflows) can break every check: no paths evidence then
        for files, fail, want in ((['src/a.py'], (), True), (['docs/x.md'], (), False), (['src/a.py'], ('files',), False),
                                  (['src/a.py', 'ci/build.yml'], (), False)):
            with self.subTest(files=files, fail=fail):
                gh = FastGh([self.pr(1, {'review-check': 'FAILURE'})], files={1: files}, fail=fail)
                self.sweep(gh)
                self.assertEqual(('pr', 'merge', '1', True) in gh.kinds(), want)

    def test_base_red_evidence_is_the_newest_finished_failure_on_the_base_it_tested_or_newer(self):
        # the newest base commit has no result; the one before it, the base the run tested, decides. Only a check run of
        # the red item's own workflow counts, and only a failure: a time-out, a start-up failure, a cancel or an
        # approval wait says nothing about the code (#2319). A run still going, or queued on a newer commit (no check
        # run yet), decides nothing; neither does a result on a base older than the one the run tested, nor a run for
        # a pull request (a merged one's head) or for another branch.
        for got, kw, want in (('FAILURE', {}, True), ('SUCCESS', {}, False), ('FAILURE', {'fail': ('base',)}, False),
                              ({'conclusion': 'FAILURE', 'workflow': 'Other'}, {}, False),
                              ({'conclusion': 'FAILURE', 'event': 'pull_request'}, {}, False),
                              ({'conclusion': 'FAILURE', 'branch': 'feature'}, {}, False),
                              ({'status': 'in_progress', 'conclusion': None}, {}, False),
                              ('TIMED_OUT', {}, False), ('STARTUP_FAILURE', {}, False), ('CANCELLED', {}, False),
                              ('ACTION_REQUIRED', {}, False), ('FAILURE', {'going': ('d4' * 20,)}, False),
                              ('FAILURE', {'tested': 'd4' * 20}, False), ('FAILURE', {'tested': 'ab' * 20}, False),
                              ('FAILURE', {'tested': None}, False)):
            with self.subTest(got=got, kw=kw):
                gh = FastGh([self.pr(1, {'review-check': 'FAILURE'})], files={1: ['docs/x.md']},
                            base={('e5' * 20, 'review-check'): got}, **kw)
                out = self.sweep(gh)
                self.assertEqual(('pr', 'merge', '1', True) in gh.kinds(), want, out)

    def test_base_red_evidence_needs_the_failed_steps_and_tests_to_fail_in_the_base_run_too(self):
        # #2319: a base red in a check says nothing about another failure in it. The PR's run must fail only in steps
        # and tests (failure annotations, but the runner's exit code) that fail in the base's run too; a run that names
        # no failed step or test, a list GitHub may have cut (10 a step) or a failed read is no evidence.
        steps, tests = JOB
        ten = (steps, [f'tests/a.test.py: test_{k} failed' for k in range(10)])
        for name, mine, theirs, kw, want in (
                ('the same', JOB, JOB, {}, True),
                ('fewer than the base', JOB, ([*steps, 'Lint'], [*tests, 'lint: x']), {}, True),
                ('a test more', (steps, [*tests, 'tests/b.test.py: test_b failed']), JOB, {}, False),
                ('another step', (['Build'], tests), JOB, {}, False),
                ('no failing test named', (steps, []), JOB, {}, False),
                ('no failed step', ([], tests), JOB, {}, False),
                ('a list GitHub may have cut', ten, ten, {}, False),
                ('a failed read', JOB, JOB, {'fail': ('jobs',)}, False)):
            with self.subTest(name):
                gh = FastGh([self.pr(1, {'review-check': 'FAILURE'})], files={1: ['docs/x.md']},
                            base={('e5' * 20, 'review-check'): 'FAILURE'}, jobs={12: mine, 77: theirs}, **kw)
                out = self.sweep(gh)
                self.assertEqual(('pr', 'merge', '1', True) in gh.kinds(), want, out)

    def test_a_check_mapped_to_a_workflow_counts_only_that_workflow_files_runs(self):
        # #2214: a pull request can add a workflow with a job named like a required check. With fast.workflows only the
        # runs of that workflow file count, green or red.
        ci, mine = '.github/workflows/ci.yml', '.github/workflows/mine.yml'
        cfg = config.parse(json.dumps({**FAST_RAW, 'fast': {**FAST_RAW['fast'], 'workflows': {'test': ci}}}))
        done = lambda c, path: {'status': 'completed', 'conclusion': c, 'path': path}
        for name, runs, want in (('its workflow green', [done('success', ci)], [('pr', 'merge', '1', False)]),
                                 ('only another workflow green', [done('success', mine)], []),
                                 ('its workflow red, another green', [done('failure', ci), done('success', mine)], [])):
            with self.subTest(name):
                gh = FastGh([self.pr(1)], files={1: ['tests/x.py']}, app_runs=runs)
                out = self.sweep(gh, cfg=cfg)
                self.assertEqual([k for k in gh.kinds() if k[1] == 'merge'], want, out)

    def test_an_event_that_names_a_pull_request_judges_only_it(self):
        # #2227: a CI run, a check suite or a status of one head, or a pull_request_target of one PR, judges only that
        # PR. Every one is judged on a push, for a base commit's run (another PR's base_red evidence), when the event
        # cannot be read, and when the run before this one did not succeed: the concurrency group cancels the waiting
        # run it replaces, whose event this run never sees.
        two = '02' * 20
        with tempfile.TemporaryDirectory() as d:
            def event(kind, body):
                path = os.path.join(d, f'{len(os.listdir(d))}.json')
                with open(path, 'w') as f:
                    json.dump(body, f)
                return {'GITHUB_EVENT_NAME': kind, 'GITHUB_EVENT_PATH': path, 'GITHUB_RUN_ID': '5'}
            run_of = event('workflow_run', {'workflow_run': {'head_sha': two}})
            for name, env, kw, want in (
                    ('workflow_run of #2', run_of, {}, ['2']),
                    ('check_suite of #2', event('check_suite', {'check_suite': {'head_sha': two}}), {}, ['2']),
                    ('status of #2', event('status', {'sha': two}), {}, ['2']),
                    ('#2 labelled', event('pull_request_target', {'pull_request': {'number': 2}}), {}, ['2']),
                    ('the run before was cancelled', run_of, {'prev': 'cancelled'}, ['1', '2']),
                    ('a base commit', event('workflow_run', {'workflow_run': {'head_sha': 'd4' * 20}}), {}, ['1', '2']),
                    ('push', {**run_of, 'GITHUB_EVENT_NAME': 'push'}, {}, ['1', '2']),
                    ('an event file that is not there', {**run_of, 'GITHUB_EVENT_PATH': d + '/none.json'}, {},
                     ['1', '2'])):
                with self.subTest(name):
                    gh = FastGh([self.pr(1), self.pr(2)], **kw)
                    out = self.sweep(gh, env=env)
                    self.assertEqual([k[2] for k in gh.kinds() if k[1] == 'merge'], want, out)

    def test_a_fast_run_that_finds_another_going_fails_so_the_next_judges_every_pr(self):
        # #2227: it judged nothing, so the next run must not judge only the PRs its own event names
        with tempfile.TemporaryDirectory() as d:
            q = make_queue(d, cfg=self.CFG)
            q.gh = q.gh_write = FastGh([self.pr(1)])
            os.makedirs(os.path.dirname(q.lock), exist_ok=True)
            with open(q.lock, 'w') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                code, out = run_quiet(q.main)
        self.assertEqual((code, q.gh.kinds()), (1, []), out)

    def test_the_bypass_refuses_when_the_branch_rules_need_more_than_the_queue_judges(self):
        # an admin merge skips every rule of the base branch: each one the queue does not judge stops it
        review = {'type': 'pull_request', 'ruleset_id': 8, 'parameters': {'required_approving_review_count': 1}}
        extra = {'type': 'required_status_checks', 'ruleset_id': 8,
                 'parameters': {'required_status_checks': [{'context': 'deploy'}]}}
        for gh_kw, pr_kw, want in (({}, {}, True),
                                   ({'rules': 'fail'}, {}, False),
                                   ({'rules': (REQUIRED_RULE, extra)}, {}, False),
                                   ({'rules': (REQUIRED_RULE, {'type': 'required_deployments'})}, {}, False),
                                   ({'protection': {'required_signatures': {'enabled': True}}}, {}, False),
                                   ({'protection': {'enforce_admins': {'enabled': True}}}, {}, False),
                                   ({'protection': {'required_pull_request_reviews': {
                                       'require_last_push_approval': True}}}, {}, False),
                                   ({'can_bypass': 'never'}, {}, False),
                                   ({'can_bypass': 'always'}, {}, False),   # #2319: it may push to the base
                                   ({'can_bypass': 'fail'}, {}, False),
                                   ({'rules': (REQUIRED_RULE, {**review, 'parameters': {
                                       'required_review_thread_resolution': True}})}, {}, False),
                                   ({'rules': (REQUIRED_RULE, review)}, {'reviewDecision': 'REVIEW_REQUIRED'}, False),
                                   ({'rules': (REQUIRED_RULE, review)}, {'reviewDecision': 'APPROVED'}, True),
                                   ({}, {'reviewDecision': 'CHANGES_REQUESTED'}, False),
                                   ({}, {'isCrossRepository': True}, False),
                                   ({}, {'mergeStateStatus': 'BEHIND'}, False)):
            with self.subTest(gh=gh_kw, pr=pr_kw):
                gh = FastGh([self.pr(1, {'test': 'FAILURE'}, **pr_kw)], files={1: ['src/a.py']}, **gh_kw)
                out = self.sweep(gh)
                self.assertEqual(('pr', 'merge', '1', True) in gh.kinds(), want, out)
                self.assertNotIn(('issue', 'create', '', False), [] if want else gh.kinds())

    def test_the_pr_is_read_again_before_the_admin_merge(self):
        # a new head, another red, or a hold label between the sweep's list and the bypass: no issue, no merge
        for later in ({'headRefOid': 'ab' * 20}, {'labels': [{'name': 'hold'}]},
                      {'statusCheckRollup': [fast_check('build', 'FAILURE'), fast_check('test', 'FAILURE'),
                                             fast_check('review-check', 'SUCCESS')]}):
            with self.subTest(later=later):
                gh = FastGh([self.pr(1, {'test': 'FAILURE'})], files={1: ['src/a.py']}, recheck={1: later})
                self.sweep(gh)
                self.assertEqual(gh.kinds(), [])

    def test_a_red_run_of_a_required_name_counts_even_when_a_newer_run_passed(self):
        # build's newest run passed, but another workflow's job of that name failed: the admin merge would skip it
        p = self.pr(1, {'review-check': 'FAILURE'})
        p['statusCheckRollup'].insert(0, fast_check('build', 'FAILURE', workflow='Other', started='2026-12-19T00:30:00Z'))
        gh = FastGh([p], files={1: ['src/a.py']})
        self.sweep(gh)
        self.assertEqual(gh.kinds(), [('pr', 'comment', '1', False)])
        self.assertIn('required check build is red', gh.comments[1][0])

    def test_only_the_gate_apps_run_counts_for_head_check(self):
        raw = {**FAST_RAW, 'head_check': 'review-check', 'head_check_app': 5,
               'fast': {**FAST_RAW['fast'], 'unrelated': {**FAST_RAW['fast']['unrelated'], 'paths': {'test': ['tests/**']}}}}
        cfg = config.parse(json.dumps(raw))
        for app, want in (({'status': 'completed', 'conclusion': 'failure'}, []),
                          ({'status': 'completed', 'conclusion': 'success'}, [('pr', 'merge', '1', False)])):
            with self.subTest(app=app):
                gh = FastGh([self.pr(1)], app_runs=[app])   # the rollup's review-check passed: a job of that name
                self.sweep(gh, cfg=cfg)
                self.assertEqual([k for k in gh.kinds() if k[1] == 'merge'], want)
                self.assertEqual(bool(gh.comments), not want)

    def test_the_bypass_judges_the_runs_the_rules_count(self):
        # a check the rules pin to an App counts only that App's runs (a job of that name from anyone else does not),
        # and any run of a required check still going waits, an older one too: the admin merge would not wait for it
        pin = (dict(REQUIRED_RULE, parameters={'required_status_checks': [
            {'context': 'build', 'integration_id': 9}, {'context': 'test'}, {'context': 'review-check'}]}),)
        classic = {'required_status_checks': {'checks': [{'context': 'build', 'app_id': 9}]}}
        done = lambda c: {'status': 'completed', 'conclusion': c}
        older = fast_check('build', None, started='2026-12-19T00:30:00Z')
        for rollup, gh_kw, want in (({'test': 'FAILURE'}, {}, True),
                                    ({'test': 'FAILURE'}, {'rules': pin, 'app_runs': [done('success')]}, True),
                                    ({'test': 'FAILURE'}, {'protection': classic, 'app_runs': [done('failure')]}, None),
                                    ({'test': 'FAILURE'}, {'rules': pin, 'app_runs': [done('failure')]}, None),
                                    ({'test': 'FAILURE'}, {'rules': pin, 'app_runs': [{'status': 'in_progress'}]}, None),
                                    ({'test': 'FAILURE'}, {'rules': pin, 'fail': ('app',)}, None),
                                    ({'test': 'FAILURE', 'older': older}, {}, None),
                                    ({'build': 'FAILURE'}, {'rules': pin, 'app_runs': [done('success')]}, False)):
            with self.subTest(rollup=rollup, gh=gh_kw):
                p = self.pr(1, {k: v for k, v in rollup.items() if k != 'older'})
                p['statusCheckRollup'] += [rollup['older']] if 'older' in rollup else []
                gh = FastGh([p], files={1: ['src/a.py']}, **gh_kw)
                out = self.sweep(gh)
                self.assertEqual([k[3] for k in gh.kinds() if k[1] == 'merge'], [] if want is None else [want], out)

    def test_a_check_that_never_reports_while_nothing_runs_is_told_once(self):
        # the queue's own run (or the one waiting in its group) is not a workflow that still moves the head
        gh = FastGh([self.pr(1, {'test': 'none'})], runs=[{'status': 'completed', 'workflowName': 'CI'},
                                                          {'status': 'in_progress', 'workflowName': 'PR queue'}])
        with unittest.mock.patch.dict(os.environ, {'GITHUB_WORKFLOW': 'PR queue'}):
            self.sweep(gh)
            self.sweep(gh)
        self.assertEqual(gh.kinds(), [('pr', 'comment', '1', False)])
        self.assertIn('required check test', gh.comments[1][0])

    def test_no_bypass_while_another_required_check_runs_or_the_issues_cannot_be_read(self):
        gh = FastGh([self.pr(1, {'test': 'FAILURE', 'build': None}), self.pr(2, {'test': 'FAILURE'})], fail=('issues',))
        self.sweep(gh)
        self.assertEqual([k for k in gh.kinds() if k[0] != 'label'], [])

    def test_a_dry_run_writes_nothing(self):
        gh = FastGh([self.pr(1), self.pr(2, {'test': 'FAILURE'}), self.pr(3, mergeStateStatus='DIRTY')])
        out = self.sweep(gh, dry=True)
        self.assertEqual(gh.writes, [])
        self.assertIn('bypass #2', out)

    def test_main_runs_the_fast_lane_after_finishing_an_old_plan(self):
        with tempfile.TemporaryDirectory() as d:
            q = make_queue(d, cfg=self.CFG)
            gh = q.gh = q.gh_write = FastGh([self.pr(1)])
            with unittest.mock.patch.object(Q.Queue, 'recover', return_value=0) as rec:
                code, out = run_quiet(q.main)
        self.assertEqual((code, rec.call_count, gh.kinds()), (0, 1, [('pr', 'merge', '1', False)]), out)

    def test_the_fast_block_is_checked(self):
        self.assertIsNone(self.CFG.head_check)
        self.assertEqual(self.CFG.fast.unrelated.paths, {'review-check': ('docs/**',), 'test': ('tests/**',)})
        self.assertEqual(self.CFG.fast.unrelated.shared, ('ci/**',))
        self.assertIsNone(CFG.fast)
        for bad, says in (({'ready': 'sometimes'}, 'fast.ready'), ({'speed': 1}, 'unknown key'),
                          ({'unrelated': {'never': ['build']}}, 'issue_label is missing'),
                          ({'unrelated': {'issue_label': 'x', 'known': ['test']}}, 'unknown key'),
                          ({'unrelated': {'issue_label': 'x', 'shared': [], 'paths': {'test': []}}}, 'fast.unrelated.paths'),
                          ({'unrelated': {'issue_label': 'x', 'shared': [], 'paths': {'test': ['src**']}}}, 'whole segment'),
                          ({'unrelated': {'issue_label': 'x', 'shared': [], 'paths': {'test': ['src/']}}}, 'empty, . or .. segment'),
                          ({'unrelated': {'issue_label': 'x', 'shared': 'ci/**'}}, 'shared must be'),
                          ({'unrelated': {'issue_label': 'x', 'paths': {'test': ['src/**']}}}, 'shared is missing'),
                          ({'unrelated': {'issue_label': 'x', 'never': ['biuld']}}, 'not one of required_checks'),
                          ({'ready': 'open', 'unrelated': {'issue_label': 'x'}}, 'no authors'),
                          ({'ready': 'open'}, 'no authors'),
                          ({'workflows': {'test': 'ci.yml'}}, 'fast.workflows must map'),
                          ({'workflows': {'tset': '.github/workflows/ci.yml'}}, 'fast.workflows names a check')):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, says):
                config.parse(json.dumps({**FAST_RAW, 'fast': bad}))
        with self.assertRaisesRegex(config.ConfigError, 'maps head_check'):
            config.parse(json.dumps({**CFG_RAW, 'fast': {'unrelated': {'issue_label': 'x', 'shared': [],
                                                                     'paths': {'review-check': ['docs/**']}}}}))


if __name__ == '__main__':
    unittest.main()
