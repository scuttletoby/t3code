#!/usr/bin/env python3
"""caretaker prune: what is kept, the pass-after-plan delete, the read again before each delete, the archive, and the
state question (it runs again, it stops half-way, it meets old, empty or unknown state). A fake GitHub answers the
REST paths the pass reads; the archive and worktree tests use real git.

  python3 -I -B fork-kit/caretaker/tests/prune.test.py"""
import datetime, hashlib, io, json, os, runpy, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'lib'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), 'common'))
sys.dont_write_bytecode = True
from caretaker import cli, prune  # noqa: E402
import filler_work  # noqa: E402
from caretaker.gh import Gh, GhError  # noqa: E402

NOW = 1_800_000_000.0
REPO = 'o/r'


def sha(n):
    return hashlib.sha1(str(n).encode()).hexdigest()


def rid(tag):
    return int(sha(tag)[:6], 16)


class Hub(Gh):
    """One repository: branches, tags, PRs, releases, active runs, pinned files; REST GETs (with ETags) and writes."""

    def __init__(self):
        super().__init__(run=mock.Mock(side_effect=AssertionError('unexpected request')), reserve=1500)
        self.heads = {'main': sha('main'), 'merged': sha('m'), 'closed': sha('c'), 'lonely': sha('l'),
                     'protected-x': sha('p'), 'release': sha('rel'), 'open-head': sha('oh'), 'stack-base': sha('sb'),
                     'in-tree': sha('wt'), 'running': sha('run'), 'agent-branch': sha('ab'),
                     'to-upstream': sha('up'), 'pinned-br': sha('pb')}
        self.tags = {'v1': (sha('t1'), 'tag'), 'v2': (sha('t2'), 'commit'), 'v3': (sha('t3'), 'tag'),
                     'v4': (sha('t4'), 'commit'), 'v5': (sha('t5'), 'commit'), 'odd-tag': (sha('odd'), 'commit')}
        self.dates = {sha('t1'): 1, sha('t2'): 2, sha('t3'): 3, sha('t4'): 4, sha('t5'): 5, sha('t0'): 0}
        self.released = ['v1']
        self.assets = {}                    # tag: its Release's file digests ('sha256:<hex>' or None)
        self.messages = {}                  # annotated tag sha: its message
        self.prs = [  # n, head, sha, state, merged, base
            (1, 'merged', sha('m'), 'closed', True, 'main'), (2, 'closed', sha('c'), 'closed', False, 'main'),
            (3, 'open-head', sha('oh'), 'open', False, 'stack-base'), (4, 'stack-base', sha('sb'), 'open', False, 'main')]
        self.runs = ['running']
        self.up_prs = ['to-upstream']       # open PRs from o:<branch> into the parent repository
        self.pinned = {'.github/workflows/a.yml': 'uses: o/r/x.yml@v3\nref: refs/heads/pinned-br\n'}
        self.pin_prs = []     # open PRs in another repository read by prune.pins
        self.changes, self.trees, self.reads = {}, {}, []
        self.calls = {'rest': 0, 'graphql': 0, 'writes': 0}
        self.deletes, self.fail = [], set()

    # CachedGet's fetch: (status, etag, body)
    def fetch(self, path, etag):
        self.reads.append(path)
        if path in self.fail:
            raise GhError(f'gh api {path}: HTTP 502')
        data = self.answer(path)
        tag = hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()
        return (304, etag, None) if etag == tag else (200, tag, data)

    def answer(self, path):
        base, _, qs = path.partition('?')
        args = dict(x.split('=', 1) for x in qs.split('&') if x)
        page = int(args.get('page', 1))
        if base == f'repos/{REPO}':
            return {'default_branch': 'main', 'full_name': REPO, 'parent': {'full_name': 'up/r'}}
        if base == 'repos/up/r/pulls':
            return [{'number': 70} for b in self.up_prs if 'o:' + b == args['head'].replace('%3A', ':')]
        if base == f'repos/{REPO}/git/matching-refs/heads/':
            return [{'ref': f'refs/heads/{n}', 'object': {'sha': s, 'type': 'commit'}} for n, s in self.heads.items()]
        if base == f'repos/{REPO}/git/matching-refs/tags/':
            return [{'ref': f'refs/tags/{n}', 'object': {'sha': s, 'type': t}} for n, (s, t) in self.tags.items()]
        if base == f'repos/{REPO}/branches':
            return [{'name': 'protected-x'}] if page == 1 else []
        if base == f'repos/{REPO}/releases':
            return [{'tag_name': t, 'id': rid(t), 'assets': [{'name': 'a.jar', 'digest': d} for d in self.assets.get(
                t, [])]} for t in self.released] if page == 1 else []
        if base == f'repos/{REPO}/actions/runs':
            return {'workflow_runs': [{'head_branch': b} for b in self.runs] if args['status'] == 'in_progress'
                    and page == 1 else []}
        if base in (f'repos/{REPO}/pulls', 'repos/o/pins/pulls'):
            prs = self.prs if base == f'repos/{REPO}/pulls' else self.pin_prs
            sel = [p for p in prs if args['state'] == 'all' or p[3] == 'open']
            if 'head' in args:
                sel = [p for p in sel if 'o:' + p[1] == args['head'].replace('%3A', ':')]
            if 'base' in args:
                sel = [p for p in sel if p[5] == args['base']]
            return [{'number': n, 'head': {'ref': h, 'sha': s, 'repo': {'full_name': REPO}}, 'base': {'ref': b, 'sha': sha(b)},
                     'state': st, 'merged_at': 'x' if m else None} for n, h, s, st, m, b in sel] if page == 1 else []
        if '/compare/' in base:
            return {'files': self.changes.get(base.split('...')[-1], [{'filename': 'readme'}])}
        if '/git/trees/' in base:
            ref = base.rsplit('/', 1)[1]
            files = self.trees[ref] if ref != 'HEAD' else (self.pinned if base.startswith(f'repos/{REPO}/') else {})
            return {'truncated': False, 'tree': [{'path': p, 'type': 'blob', 'sha': sha(t), 'size': len(t.encode())}
                                                 for p, t in files.items()]}
        raise AssertionError(f'unexpected read {path}')

    # Gh.rest: the uncached reads and the writes
    def rest(self, method, path, body=None):
        self.calls['rest'] += 1
        base, _, qs = path.partition('?')
        args = dict(x.split('=', 1) for x in qs.split('&') if x)
        if method == 'DELETE' and '/releases/' in base:
            self.calls['writes'] += 1
            gone = next(t for t in self.released if rid(t) == int(base.rsplit('/', 1)[1]))
            self.released.remove(gone)
            self.deletes.append(f'release/{gone}')
            return None
        if method == 'DELETE':
            self.calls['writes'] += 1
            kind, name = base.split('/git/refs/', 1)[1].split('/', 1)
            (self.heads if kind == 'heads' else self.tags).pop(name)
            self.deletes.append(f'{kind}/{name}')
            return None
        if '/git/ref/' in base:
            kind, name = base.split('/git/ref/', 1)[1].split('/', 1)
            got = (self.heads if kind == 'heads' else {k: v[0] for k, v in self.tags.items()}).get(name)
            if got is None:
                raise GhError('HTTP 404', missing=True)
            return {'ref': f'refs/{kind}/{name}', 'object': {'sha': got}}
        if base.endswith('/pulls'):
            return self.answer(path)
        if base.endswith('/actions/runs'):
            return {'workflow_runs': [{'status': 'in_progress'} for b in self.runs if b == args['branch']]}
        if '/releases/' in base:
            t = next(t for t in self.released if rid(t) == int(base.rsplit('/', 1)[1]))
            return {'id': rid(t), 'tag_name': t, 'name': t, 'body': 'notes', 'assets': [{'name': 'a.jar', 'size': 1}]}
        if '/git/tags/' in base or '/git/commits/' in base:
            s = base.rsplit('/', 1)[1]
            when = '2026-01-01T00:00:0%dZ' % self.dates[s]
            return {'tagger': {'date': when}, 'object': {'sha': sha('commit of ' + s), 'type': 'commit'},
                    'message': self.messages.get(s, 'notes\n')} \
                if '/git/tags/' in base else {'committer': {'date': when}}
        if '/git/blobs/' in base:
            if path in self.fail:
                return {'content': ''}
            s = base.rsplit('/', 1)[1]
            import base64
            self.reads.append(path)
            text = next(t for files in [self.pinned, *self.trees.values()] for t in files.values() if sha(t) == s)
            return {'content': base64.b64encode(text.encode()).decode()}
        raise AssertionError(f'unexpected {method} {path}')


class Work:
    def __init__(self, live=True, text=''):
        self.live = set() if live else None
        self.parents = ['p']
        self.live_titles = [text]
        self.live_envs = set()
        self.items, self.started = [], []
        self.gaps = []

    def refresh(self):
        return self

    def instructions(self, item, started=False):
        return item.get('prompt', '')


def config(sd, worktrees=None, tags=True):
    return {
        'stateDir': sd,
        'prune': {'mode': 'write', 'maxPerPass': 25, 'worktrees': worktrees if worktrees is not None else [
            {'name': 'here', 'command': ['tree-list']}], 'pins': [{'repo': REPO, 'paths': ['.github']}]},
        'repos': [{'name': 'r', 'repo': REPO, 'protectedBranches': [],
                   'prune': {'keep': ['release'], 'tags': [{'match': 'v*', 'keep': 2}] if tags else []}}]}


def tree_cmd(names=('in-tree',), code=0):
    def run(cmd, **k):
        out = 'worktree /x/main\nHEAD 1\nbranch refs/heads/main\n\n' + ''.join(
            f'worktree /x/{n}\nHEAD {sha(n)}\nbranch refs/heads/{n}\n\n' for n in names)
        return subprocess.CompletedProcess(cmd, code, out, 'down' if code else '')
    return run


def fake_archive(arch_dir, repo, seed, refs, url=None):
    return {(k, s): f'refs/caretaker/{k}/{s}' for k, _n, s in refs}


class Prune(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sd = self.tmp.name
        self.hub = Hub()

    def cfg(self, **k):
        c = config(self.sd, **k)
        prune.check_config(c, c['repos'])
        return c

    def run_pass(self, cfg=None, write=True, work=None, run_cmd=None, archive_fn=fake_archive, **k):
        return prune.run_pass(cfg or self.cfg(), self.hub, work or Work(text='working on agent-branch now'), NOW,
                              write, run_cmd=run_cmd or tree_cmd(), archive_fn=archive_fn, fetch=self.hub.fetch,
                              **k)['r']

    def held(self):
        with open(os.path.join(self.sd, 'prune-held.json')) as f:
            return json.load(f)

    def log(self):
        with open(os.path.join(self.sd, 'prune.jsonl')) as f:
            return [json.loads(x) for x in f]

    def test_first_pass_plans_second_deletes_only_what_nothing_uses(self):
        s = self.run_pass()
        self.assertEqual(self.hub.deletes, [], 'the pass that plans deletes nothing')
        planned = {x['ref'] for x in s['planned']}
        self.assertEqual(planned, {'heads/merged', 'heads/closed', 'heads/lonely', 'tags/v2'})
        kept = s['kept']
        for b, why in (('main', 'default branch'), ('protected-x', 'protected'), ('release', 'kept by config'),
                       ('open-head', 'open PR'), ('stack-base', 'open PR'), ('in-tree', 'live worktree'),
                       ('running', 'active Actions run'), ('agent-branch', 'named by live agent work'),
                       ('to-upstream', 'open PR in up/r'), ('pinned-br', 'named in a pinned file'),
                       ('tag v1', 'GitHub Release'), ('tag v5', 'newest 2 of v*'), ('tag v3', 'named in a pinned file')):
            self.assertEqual(kept.get(b), why, b)
        self.assertNotIn('tag odd-tag', kept, 'a tag outside every family is not even looked at')
        self.assertNotIn('heads/odd-tag', planned)
        s = self.run_pass()
        self.assertEqual(sorted(self.hub.deletes), ['heads/closed', 'heads/lonely', 'heads/merged', 'tags/v2'])
        rows = self.log()
        self.assertEqual([r['result'] for r in rows if r['ref'] == 'heads/merged'], ['deleting', 'deleted'])
        self.assertTrue(all(r['sha'] and r['archive'].startswith('refs/caretaker/') for r in rows))
        self.assertIn('PR #1 merged', {r['why'] for r in rows})
        # it runs again: nothing left to do, nothing logged twice
        s = self.run_pass()
        self.assertEqual((s['planned'], s['deleted'], s['errors']), ([], [], []))
        self.assertEqual(len(self.log()), len(rows))
        with open(os.path.join(self.sd, 'prune-state.json')) as f:
            self.assertEqual(sorted(json.load(f)['dates']), sorted(s for s, _t in self.hub.tags.values()
                                                                   if s in self.hub.dates), 'a gone tag\'s date goes')
        # a person pushes a deleted branch back at the same commit: it stays; a new commit is planned again
        self.hub.heads['lonely'] = sha('l')
        s = self.run_pass()
        self.assertEqual((s['planned'], s['kept']['lonely']), ([], 'put back after a delete (same commit)'))
        # a plan older than three passes does not arm a delete
        self.hub.heads['lonely'] = sha('l2')
        self.run_pass()
        prune.run_pass(self.cfg(), self.hub, Work(text='agent-branch'), NOW + 3600, True, run_cmd=tree_cmd(),
                       archive_fn=fake_archive, fetch=self.hub.fetch)
        self.assertNotIn('heads/lonely', self.hub.deletes[4:])

    def test_read_again_before_delete(self):
        self.run_pass()
        moved = sha('new')
        real = self.hub.rest

        def rest(method, path, body=None):     # between this pass's read and its delete: a push and a new PR
            if method == 'GET' and path.endswith('/git/ref/heads/lonely'):
                return {'ref': 'refs/heads/lonely', 'object': {'sha': moved}}
            if method == 'GET' and 'base=closed' in path:
                return [{'number': 9}]
            if method == 'GET' and '/actions/runs?branch=merged' in path:     # ... a run started on a branch
                return {'workflow_runs': [{'status': 'queued'}]}
            return real(method, path, body)
        self.hub.rest = rest
        answer, reads = self.hub.answer, []

        def later_release(path):                    # ... and a release made from a tag (the second read sees it)
            if path.startswith(f'repos/{REPO}/releases'):
                reads.append(path)
                if len(reads) > 1:
                    return [{'tag_name': t, 'id': rid(t)} for t in self.hub.released + ['v2']] if 'page=1' in path or \
                        'page=' not in path else []
            return answer(path)
        self.hub.answer = later_release
        s = self.run_pass()
        why = {x['ref']: x['why'] for x in s['skipped']}
        self.assertEqual(why['heads/lonely'], 'it moved since the plan')
        self.assertIn('open PR', why['heads/closed'])
        self.assertIn('Release', why['tags/v2'])
        self.assertIn('Actions run', why['heads/merged'])
        self.assertEqual(self.hub.deletes, [])

    def started_work(self, response):
        queue = os.path.join(self.sd, 'queue')
        os.makedirs(os.path.join(queue, 'started'), exist_ok=True)
        brief = os.path.join(self.sd, 'brief')
        with open(brief, 'w') as f:
            f.write('Read origin/lonely and v2 before working on PR #44.')
        for task in ('job', 'other'):
            with open(os.path.join(queue, 'started', task + '.json'), 'w') as f:
                json.dump({'parentThreadId': 'extra', 'taskId': task, 'brief': brief, 'pr': 42}, f)
        t3 = cli.T3.__new__(cli.T3)
        t3.c = mock.Mock()
        t3.c._call.side_effect = lambda method, path: response if path.endswith('=extra') else (200, {'children': []})
        return cli.Work(queue, REPO, ['configured'], t3).load()

    def test_started_brief_keeps_branch_and_tag_under_an_unconfigured_parent(self):
        self.run_pass()
        work = self.started_work(
            (200, {'children': [{'taskId': 'job', 'live': True, 'title': 'PR #43', 'environmentId': 'linked'}]})
        )
        trees = [{'name': 'builder', 'command': ['tree-list'], 'environments': ['linked']}]
        s = self.run_pass(cfg=self.cfg(worktrees=trees), work=work)
        self.assertNotIn('heads/lonely', self.hub.deletes)
        self.assertEqual(s['kept']['lonely'], 'named by live agent work')
        self.assertIn('tag v2', s['kept'])
        self.run_pass(work=self.started_work((200, {'children': []})))
        self.run_pass(work=self.started_work((200, {'children': []})))
        self.assertIn('tags/v2', self.hub.deletes)
        for n in (42, 43, 44):
            self.assertTrue(work.names(REPO, n))
        self.assertEqual(work.live_envs, {'linked'})
        self.assertEqual(work.t3.c._call.call_count, 4)  # two parents at planning and again after archive

    def test_tag_used_only_by_queue_or_live_title(self):
        self.run_pass()
        work = Work(text='pin o/r@' + sha('t2').upper())
        self.assertIn('tag v2', self.run_pass(work=work)['kept'])
        work.live_titles = []
        work.items = [('queue', 'job', {'prompt': 'move to ci/v2'})]
        self.assertIn('tag v2', self.run_pass(work=work)['kept'])
        work.items = []
        self.run_pass(work=work)
        self.assertIn('v2', self.hub.tags)
        self.run_pass(work=work)
        self.assertNotIn('v2', self.hub.tags)

    def test_unreadable_work_keeps_branches_and_tags(self):
        self.run_pass()
        work = self.started_work((200, {'children': []}))
        job = os.path.join(work.queue_dir, 'job.json')

        def enqueue(*args):
            with open(job, 'w') as f:
                json.dump({'title': 'use lonely and pin v2'}, f)
            return fake_archive(*args)

        s = self.run_pass(work=work, archive_fn=enqueue)
        self.assertIn('tags/v2', [x['ref'] for x in s['skipped']])
        self.assertIn('lonely', self.hub.heads)
        for data in ('{', json.dumps({'brief': os.path.join(self.sd, 'missing')})):
            with open(job, 'w') as f:
                f.write(data)
            partial = work.refresh()
            self.assertRegex(' '.join(partial.names(REPO, 44)), '^unknown:')
            s = self.run_pass(work=partial)
            self.assertTrue(any('no tag is deleted' in e and ('job.json' in e or 'brief missing' in e)
                                for e in s['errors']), s['errors'])
            self.assertEqual(s['planned'], [])
        self.assertEqual(partial.names('o/other', 44), [], 'the unreadable brief belongs to o/r')
        for field, value in (('repo', 42), ('repo', 'bad'), ('prs', 42), ('prs', ['44'])):
            with self.subTest(field=field, value=value):
                item = dict(kind='writer', repo=REPO, pr=45)
                item[field] = value
                Path(job).write_text(json.dumps(item))
                partial = work.refresh()
                self.assertRegex(' '.join(partial.names(REPO, 44)), '^unknown:')
                self.assertEqual(bool(partial.names('o/other', 44)), field == 'repo')
                self.assertEqual(partial.queued_for_closed(REPO), [])
                self.assertIsNone(prune.agent_text(partial))
        self.assertIn('v2', self.hub.tags)
        # a started record without a task id (made by hand): T3 cannot say it ended, so it holds only what it names
        os.remove(job)
        with open(os.path.join(work.queue_dir, 'started', 'old.json'), 'w') as f:
            json.dump({'title': 'pin v2'}, f)
        s = self.run_pass(work=work.refresh())
        self.assertEqual((s['errors'], s['kept'].get('tag v2')), ([], 'named by live agent work'))

    def test_tag_pinned_at_open_pr_head(self):
        cfg = self.cfg()
        cfg['prune']['pins'].append({'repo': 'o/pins', 'paths': ['pins']})
        self.run_pass(cfg)
        head = sha('unmerged')
        tree = f'repos/o/pins/git/trees/{head}?recursive=1'

        def opens(*args):
            self.hub.pin_prs = [(8, 'topic', head, 'open', False, 'main')]
            self.hub.changes[head] = [{'filename': 'pins/new'}]
            self.hub.trees[head] = {'pins/new': 'other', 'pins/versions': 'ci/v2'}
            return fake_archive(*args)

        s = self.run_pass(cfg, archive_fn=opens)
        self.assertIn('tags/v2', [x['ref'] for x in s['skipped']])
        self.assertIn('tag v2', self.run_pass(cfg)['kept'])
        self.assertEqual(self.hub.reads.count(tree), 1)
        self.assertEqual(sum('/compare/' in x for x in self.hub.reads), 3)  # two unrelated heads and one pin
        new = sha('pushed')
        self.hub.pin_prs = [(8, 'topic', new, 'open', False, 'main')]
        self.hub.changes[new] = [{'filename': 'pins/new'}]
        self.hub.trees[new] = {'pins/new': sha('t2').upper()}
        self.assertIn('tag v2', self.run_pass(cfg)['kept'])
        self.hub.pin_prs = []
        self.run_pass(cfg)
        self.assertIn('v2', self.hub.tags)
        self.run_pass(cfg)
        self.assertNotIn('v2', self.hub.tags)
        self.hub.tags['v2'] = (sha('t2'), 'commit')
        self.assertIn('put back', self.run_pass(cfg)['kept']['tag v2'])

    def test_unreadable_pr_prevents_tag_delete(self):
        cfg = self.cfg()
        cfg['prune']['pins'].append({'repo': 'o/pins', 'paths': ['pins']})
        self.run_pass(cfg)
        head = sha('topic')
        self.hub.pin_prs = [(8, 'topic', head, 'open', False, 'main')]
        self.hub.changes[head] = [{'filename': 'pins/file'}]
        self.hub.trees[head] = {'pins/file': 'v2'}

        for path in ('pulls?state=open&per_page=100&page=1', f'compare/{sha("main")}...{head}?per_page=1',
                     f'git/trees/{head}?recursive=1', f'git/blobs/{sha("v2")}'):
            self.hub.fail = {'repos/o/pins/' + path}
            s = self.run_pass(cfg)
            self.assertTrue(any('no tag is deleted' in e for e in s['errors']))
            self.assertFalse(any(x['ref'].startswith('tags/') for x in s['planned']))
        self.hub.fail.clear()
        # GitHub lists at most 300 changed files: such a PR counts as touching the pinned paths, and only it is read
        large = sha('large')
        self.hub.pin_prs = [(8, 'topic', large, 'open', False, 'main')]
        self.hub.changes[large] = [{'filename': f'other/{i}'} for i in range(300)]
        self.hub.trees[large] = {'pins/file': 'v2'}
        s = self.run_pass(cfg)
        self.assertEqual(s['kept'].get('tag v2'), 'named in a pinned file at an open PR head')
        self.assertFalse(any('tag' in e for e in s['errors']), s['errors'])
        self.hub.pin_prs = []
        self.run_pass(cfg)

        def unavailable(*args):
            self.hub.fail.add('repos/o/pins/pulls?state=open&per_page=100&page=1')
            return fake_archive(*args)

        s = self.run_pass(cfg, archive_fn=unavailable)
        self.assertIn('tags/v2', [x['ref'] for x in s['skipped']])
        self.assertIn('v2', self.hub.tags)

    def test_post_archive_failure_is_local_to_one_repository(self):
        cfg = self.cfg()
        cfg['repos'][0]['prune']['branches'] = False
        self.run_pass(cfg)
        cfg['repos'].append(dict(cfg['repos'][0], name='other', repo='o/other'))
        answer = self.hub.answer

        def both(path):
            if path == 'repos/o/other':
                return dict(answer('repos/o/r'), full_name='o/other')
            return answer(path.replace('repos/o/other/', 'repos/o/r/'))

        self.hub.answer = both

        def archive(*args):
            self.hub.fail.add(f'repos/{REPO}/pulls?state=open&per_page=100&page=1')
            return fake_archive(*args)

        out = prune.run_pass(cfg, self.hub, Work(), NOW, True, run_cmd=tree_cmd(), archive_fn=archive,
                             fetch=self.hub.fetch)
        self.assertEqual(out['other']['errors'], [])
        self.assertEqual([x['ref'] for x in out['other']['planned']], ['tags/v2'])
        self.assertIn('HTTP 502', ' '.join(out['r']['errors']))
        self.assertEqual(self.hub.deletes, [])

    def test_missing_parent_can_still_have_running_children(self):
        work = self.started_work(
            (
                404,
                {
                    'state': 'refused',
                    'code': 'parent_missing',
                    'children': [{'taskId': 'job', 'live': True, 'title': 'job'}, {'taskId': 'other', 'live': False}],
                },
            )
        )
        self.assertEqual(work.live, {'job'})
        self.assertIn('lonely', prune.agent_text(work))
        gone = self.started_work((404, {'state': 'refused', 'code': 'parent_missing', 'children': []}))
        self.assertEqual(gone.live, set())
        refused = self.started_work((409, {'state': 'refused', 'code': 'request_rejected'}))
        self.assertIn('lonely', prune.agent_text(refused))
        self.assertIn('heads/merged', [x['ref'] for x in self.run_pass(work=refused)['planned']])
        for parent, n in (('configured', 55), ('extra', 56)):
            with open(os.path.join(work.queue_dir, 'started', parent + '.json'), 'w') as f:
                json.dump({'parentThreadId': parent, 'pr': n}, f)
        refused = refused.refresh()
        self.assertEqual(refused.names(REPO, 55), [])
        self.assertTrue(refused.names(REPO, 56))
        self.assertIsNone(self.started_work((503, {})).live)

        with mock.patch('caretaker.work.EXTRA_PARENTS', 0):
            capped = self.started_work((200, {'children': []}))
        self.assertEqual(capped.t3.c._call.call_count, 1)
        self.assertIn('lonely', prune.agent_text(capped))

        work.t3.c._call.side_effect = lambda *a: (409, {'state': 'refused', 'code': 'request_rejected'})
        blocked = work.refresh()
        self.assertEqual(self.run_pass(work=blocked)['planned'], [])
        self.assertRegex(' '.join(blocked.names(REPO, 99)), '^unknown:')

    def queue_work(self, command=None):
        queue, backlog = (os.path.join(self.sd, d) for d in ('queue', 'custom'))
        held = os.path.join(queue, 'held')
        os.makedirs(held)
        os.mkdir(backlog)
        if command is None:
            default = Path(self.sd, '.config/slot-filler/config.json')
            default.parent.mkdir(parents=True)
            default.write_text(json.dumps(dict(queueDir=queue, stateDir=self.sd, backlogDir=backlog)))
        cfg = config(self.sd)
        cfg.update(
            mode='write',
            parents=['p'],
            server={'url': 'fake'},
            filler={
                'command': command or ['fake'],
                'queueDir': queue,
                'stateDir': self.sd,
                'backlogDir': '~/custom',
                'defaultRepo': REPO,
                'briefTemplates': '~',
            },
        )
        path = os.path.join(self.sd, 'config.json')
        with open(path, 'w') as f:
            json.dump(cfg, f)
        with mock.patch.dict(os.environ, HOME=self.sd), mock.patch.object(cli, 'Gh') as gh, \
                mock.patch.object(cli, 'T3') as server, mock.patch.object(prune, 'run_pass', return_value={}) as run:
            gh.return_value.remaining.return_value = {}
            server.return_value.children.return_value = {'children': []}
            self.assertEqual(cli.main(['--config', path, 'prune']), 0)
            cfg, _, work = run.call_args.args[:3]
        return cfg, work

    def test_backlog_and_queue_changes_without_a_launch(self):
        cfg, work = self.queue_work()
        queue, backlog = work.queue_dir, work.backlog_dir
        held = os.path.join(queue, 'held')
        self.run_pass(cfg, work=work)
        real = self.hub.rest
        for folder in (backlog, held, queue):
            job = os.path.join(folder, 'job.json')

            def enqueue(method, path, body=None):
                if '/git/ref/' in path and not os.path.exists(job):
                    with open(job, 'w') as f:
                        json.dump({'title': 'use lonely and v2 for PR #44'}, f)
                    os.utime(folder, (NOW, NOW))
                return real(method, path, body)

            self.hub.rest = enqueue
            self.run_pass(cfg, work=work.refresh())
            self.assertEqual(self.hub.deletes, [], folder)
            self.assertTrue(work.refresh().names(REPO, 44))
            os.unlink(job)

        def lose_access(method, path, body=None):
            if '/git/ref/' in path and os.path.isdir(held):
                os.rmdir(held)
            return real(method, path, body)

        self.hub.rest = lose_access
        self.run_pass(cfg, work=work.refresh())
        self.assertEqual(self.hub.deletes, [])
        self.hub.rest = real
        with open(os.path.join(backlog, 'job.json'), 'w') as f:
            json.dump({'title': 'use lonely and v2'}, f)
        kept = self.run_pass(cfg, work=work.refresh())['kept']
        self.assertIn('lonely', kept)
        self.assertIn('tag v2', kept)
        self.assertIn('heads/merged', self.hub.deletes)

    def test_active_files_change_after_archive(self):
        for target in (
            'job',
            'brief',
            'template',
            'lost brief',
            'started',
            'saved',
            'new saved',
            'lost saved',
            'unreadable saved',
            'new room',
            'changed room',
            'lost room',
            'ended',
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as self.sd:
                self.check_active_change(target)

    def check_active_change(self, target):
        self.hub = Hub()
        cfg, work = self.queue_work()
        queue = Path(work.queue_dir)
        brief = Path(self.sd, 'do.md')
        brief.write_text('Other work')
        item = {'id': 'job', 'title': 'Work', 'kind': 'writer', 'brief': str(brief)}
        room = Path(self.sd, 'room.json')
        if target in ('changed room', 'lost room'):
            room.write_text('{}')
        if target == 'template' or target.endswith('saved'):
            saved = queue / 'briefs' / ('job.' + hashlib.sha256(brief.read_bytes()).hexdigest()[:12] + '.md')
            saved.parent.mkdir()
            if target != 'new saved':
                saved.write_text(brief.read_text())
            del item['brief']
            item['template'] = 'do'
        if target in ('started', 'ended'):
            queue /= 'started'
            queue.mkdir()
            item.update(taskId='done' if target == 'ended' else 'live', parentThreadId='p')
            work.t3.children.return_value = {
                'children': [
                    dict(taskId='live', title='Work', live=True),
                    dict(taskId='done', title='Work', live=False),
                ]
            }
            if target == 'ended':
                brief.write_text('Use origin/lonely and v2 for PR #44')
        job = queue / 'job.json'
        job.write_text(json.dumps(item))
        planned = self.run_pass(cfg, work=work.refresh())['planned']
        self.assertTrue({'heads/lonely', 'tags/v2'} <= {p['ref'] for p in planned})
        real = self.hub.rest

        def change(method, path, body=None):
            if path.endswith('/git/ref/heads/lonely'):
                text = 'Use origin/lonely and v2 for PR #44'
                if target == 'ended':
                    job.write_text(json.dumps(dict(item, taskId='live')))
                elif target in ('job', 'started'):
                    job.write_text(json.dumps(dict(item, title=text)))
                elif target.endswith('room'):
                    if target == 'lost room':
                        room.unlink()
                    else:
                        room.write_text('broken')
                elif target.endswith('saved'):
                    if target == 'lost saved':
                        saved.unlink()
                    elif target == 'unreadable saved':
                        saved.write_bytes(b'\xff')
                    else:
                        saved.write_text(text)
                elif target == 'lost brief':
                    brief.unlink()
                else:
                    brief.write_text(text)
            return real(method, path, body)

        self.hub.rest = change
        self.run_pass(cfg, work=work.refresh())
        self.assertNotIn('heads/lonely', self.hub.deletes)
        self.assertNotIn('tags/v2', self.hub.deletes)
        if not target.startswith('lost ') or target == 'lost brief':
            self.assertTrue(work.refresh().names(REPO, 44))

    def launch_fixture(self, inline=True, parked=None):
        self.hub = Hub()
        self.sf = runpy.run_path(str(Path(HERE).parents[1] / 'slot-filler/bin/slot-filler'))
        self.world = mock.Mock()
        self.world.now.return_value = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc)
        path = Path(self.sd, 'filler.json')
        settings = dict(
            parentThreadId='p',
            repo=REPO,
            queueDir=str(Path(self.sd, 'queue')),
            stateDir=self.sd,
            backlogDir=str(Path(self.sd, 'custom')),
            machines={'here': {'inlineBrief': inline, 'host': 'host'}},
        )
        if parked:
            settings['retire'] = {'dirs': list(map(str, parked))}
        path.write_text(json.dumps(settings))
        self.settings = self.sf['load_config'](str(path))
        self.cfg, self.work = self.queue_work(['fake', '--config', str(path)])
        self.world.api.children = self.work.t3.children
        self.brief = Path(self.sd, 'brief')
        self.brief.write_text('Use origin/lonely and v2 for PR #44')
        self.job = Path(self.work.queue_dir, 'job.json')
        self.job.write_text(
            json.dumps(
                dict(
                    id='job',
                    kind='writer',
                    title='Work',
                    brief=str(self.brief),
                    repo=REPO,
                    inlineSha256='forged',
                    prompt='Other work',
                )
            )
        )
        self.other = Path(self.sd, 'other')
        self.other.write_text('Second writer')
        f = self.restart()
        self.marker = Path(f.marker('job'))
        self.record = Path(f.started_dir, 'job.json')
        it, why = f.read_item(str(self.job))
        self.assertIsNone(why)
        self.intent = dict(
            item=it,
            machine='here',
            parentThreadId='p',
            requestId='request',
            target={'providerInstanceId': 'test'},
            prompt=f.new_prompt(it, 'here'),
            askedAt=self.sf['iso'](self.world.now()),
        )
        self.sf['write_marker'](str(self.marker), self.intent)
        self.children = [dict(taskId='old', title='Work', live=True)]
        self.world.api.children.return_value = {'children': self.children}
        return f

    def restart(self):
        f = self.sf['Filler'](self.settings, self.world)
        f.children_now = self.world.api.children('p')['children']
        f.read_offline(f.pinned())
        return f

    def add_writer(self, work, expected):
        item = dict(
            id='second',
            kind='writer',
            title='Repair',
            brief=str(self.other),
            pr=44,
            repo=REPO,
            ownerChoices=dict(type='none', reason='Routine maintenance.'),
        )
        out = io.StringIO()
        rc = self.sf['add'](
            self.settings,
            json.dumps(item),
            condition=json.dumps(work.writer_condition()),
            world=self.world,
            out=out,
            err=out,
        )
        self.assertEqual(rc, expected, out.getvalue())
        self.assertEqual(Path(work.queue_dir, 'second.json').exists(), expected == 0)

    def check_protected(self):
        for _ in range(2):
            current = self.work.refresh()
            self.run_pass(self.cfg, work=current)
        if not current.names(REPO, 44):  # Same gate as Applier._queue_writer.
            self.add_writer(current, 3)
        self.assertFalse({'heads/lonely', 'tags/v2'} & set(self.hub.deletes))

    def test_recover_continuation(self):
        f = self.launch_fixture()
        f.finish(self.intent, {'taskId': 'old'})
        self.brief.write_text('Other work')
        self.children[0].update(live=False, status='interrupted')
        rec = dict(taskId='old', parentThreadId='p', machine='here', title='Work', done=True, told=True)
        room = dict(held=True, floorMb=1, release=[], stopped=[rec])
        f.save_room('host', room)
        with self.subTest(legacy='missing timestamp'):
            self.assertTrue(self.restart().room_holds('here'))
        self.check_protected()
        room['held'] = False
        f.save_room('host', room)
        sibling = self.record.with_name('batch.json')
        sibling.write_text(json.dumps(dict(taskId='old', batchOf='job', id='batch')))
        self.world.api.room.return_value = dict(state='continued', taskId='new')
        original = self.sf['write_json']
        failures = [self.record]

        def save(path, data):
            if failures and Path(path) == failures[0]:
                failures.pop()
                raise OSError('interrupted')
            original(path, data)

        with mock.patch.dict(f.give_back.__globals__, write_json=save):
            left = f.give_back('host', room)
        self.assertFalse(failures)
        self.children.append(dict(taskId='new', title='Work', live=True))
        self.check_protected()
        self.assertTrue(left)
        self.assertEqual(json.loads(sibling.read_text())['taskId'], 'new')
        self.assertEqual(json.loads(self.record.read_text())['taskId'], 'old')
        self.assertTrue({'old', 'new'} <= self.work.refresh().live)
        for failure in ('read', 'list'):
            f = self.restart()
            fault = (
                mock.patch.dict(f.give_back.__globals__, read_json=mock.Mock(side_effect=OSError()))
                if failure == 'read'
                else mock.patch.object(os, 'listdir', side_effect=OSError())
            )
            with fault:
                self.assertTrue(f.give_back('host', f.rooms()['host']))
            self.check_protected()
        self.restart().settle_rooms()
        self.restart().settle_rooms()
        self.world.api.room.assert_called_once()
        self.assertEqual(self.restart().rooms(), {})
        for path in (self.record, sibling):
            self.assertEqual(json.loads(path.read_text())['taskId'], 'new')
        self.check_protected()
        self.children[-1]['live'] = False
        ended = self.work.refresh()
        self.assertFalse(ended.names(REPO, 44))
        self.add_writer(ended, 0)

    def test_give_back_before_recovery_records_the_start(self):
        f = self.launch_fixture()
        self.job.unlink()
        self.brief.write_text('Other work')
        self.children[0].update(live=False, status='interrupted')
        rec = dict(taskId='old', parentThreadId='p', machine='here', title='Work', done=True, told=True)
        room = dict(held=False, floorMb=1, release=[], stopped=[rec])
        f.save_room('host', room)
        self.world.api.room.return_value = dict(state='continued', taskId='new')
        self.world.api.start.return_value = dict(state='started', taskId='old')
        # run() settles rooms before it recovers launches. The old start is still just a marker.
        self.restart().settle_rooms()
        self.restart().recover()
        self.restart().settle_rooms()
        self.children.append(dict(taskId='new', title='Work', live=True))
        self.check_protected()
        self.world.api.room.assert_called_once()
        self.assertEqual(self.restart().rooms(), {})
        self.assertEqual(json.loads(self.record.read_text())['taskId'], 'new')

    def test_recover_lost_launch(self):
        for case in ('unreadable', 'broken', 'removed', 'no target', 'wrong id'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as self.sd:
                self.launch_fixture()
                self.job.unlink()
                self.brief.write_text('Other work')
                api = self.world.api
                api.start.return_value = dict(state='refused', code='not_found')
                if case == 'unreadable':
                    self.marker.chmod(0)
                elif case == 'broken':
                    self.marker.write_text('private instructions {')
                elif case == 'wrong id':
                    self.marker.write_text(json.dumps(dict(self.intent, item=dict(self.intent['item'], id='other'))))
                else:
                    self.settings['machines'] = {'other': {}}
                    if case == 'no target':
                        self.marker.write_text(json.dumps({k: v for k, v in self.intent.items() if k != 'target'}))
                for _ in range(2):
                    self.restart().recover()
                    self.check_protected()
                    self.assertTrue(self.marker.exists())
                if case != 'removed':
                    api.start.assert_not_called()
                self.assertNotIn('private instructions', Path(self.settings['log']).read_text())
                self.marker.chmod(0o600)
                self.sf['write_marker'](str(self.marker), self.intent)
                self.restart().recover()
                self.assertTrue(self.marker.exists())
                if case == 'removed':
                    self.assertTrue(api.start.called)
                    # Offline time cannot run down the claim. Restore the machine before the definitive negative.
                    self.settings['machines']['here'] = {}
                self.world.now.return_value += datetime.timedelta(seconds=self.sf['CLAIM_S'] + 1)
                if case != 'removed':
                    api.start.return_value = dict(state='started', taskId='old')
                self.restart().recover()
                self.restart().recover()
                self.assertFalse(self.marker.exists())
                for call in api.start.call_args_list:
                    body = call.args[0]
                    self.assertTrue(body['lookupOnly'])
                    self.assertEqual(body['task']['target'], self.intent['target'])
                if case == 'removed':
                    for _ in range(2):
                        self.run_pass(self.cfg, work=self.work.refresh())
                    self.assertTrue({'heads/lonely', 'tags/v2'} <= set(self.hub.deletes))
                    self.add_writer(self.work.refresh(), 0)
                else:
                    self.assertTrue(self.record.exists())
                    self.check_protected()

    def test_parked_work(self):
        waiting, alias = (Path(self.sd, name) for name in ('waiting', 'alias'))
        self.launch_fixture(parked=[waiting, alias, Path(self.sd, 'queue', 'held')])
        self.marker.unlink()
        self.job.unlink()
        missing = self.work.refresh()
        self.assertFalse(missing.names(REPO, 44))
        self.run_pass(self.cfg, work=missing)
        waiting.mkdir()
        alias.symlink_to(waiting)
        parked = waiting / 'job.json'
        parked.write_text(json.dumps(dict(id='job', title='Work')))
        self.add_writer(missing, 3)
        self.assertFalse(missing.unchanged())
        before = self.work.refresh()
        self.assertFalse(before.names(REPO, 44))
        incomplete = self.work.refresh()
        incomplete.stamps.pop(str(waiting), None)
        incomplete.stamps.pop(str(alias), None)
        self.add_writer(incomplete, 3)
        partial = self.work.refresh()
        partial._files.pop(str(parked))
        self.add_writer(partial, 3)
        rest = self.hub.rest

        def edit(method, path, body=None):
            if path.endswith('/git/ref/heads/lonely'):
                parked.write_text(json.dumps(dict(id='job', title='Use origin/lonely and v2 for PR #44')))
            return rest(method, path, body)

        with mock.patch.object(self.hub, 'rest', side_effect=edit):
            self.run_pass(self.cfg, work=before)
        self.assertFalse(before.unchanged())
        self.add_writer(before, 3)
        self.check_protected()
        self.assertEqual(len(self.work.refresh().names(REPO, 44)), 1)
        parked.unlink()
        current = self.work.refresh()
        config = Path(self.work.config_source)
        original = config.read_text()
        config.unlink()
        self.assertIsNone(prune.agent_text(self.work.refresh()))
        self.add_writer(current, 3)
        config.write_text(original)
        self.add_writer(self.work.refresh(), 0)

    def test_incomplete_start_inputs(self):
        for case in ('empty brief', '', '  '):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as self.sd:
                f = self.launch_fixture(inline=case != 'empty brief')
                f.finish(self.intent, {'taskId': 'old'})
                self.assertTrue(self.work.refresh().names(REPO, 44))
                item = json.loads(self.record.read_text())
                if case == 'empty brief':
                    self.brief.write_bytes(b'')
                else:
                    self.brief.write_text('Other work')
                    self.record.write_text(json.dumps(dict(item, taskId=case)))
                self.check_protected()
                current = self.work.refresh()
                for _ in range(2):
                    self.assertTrue(current.names(REPO, 44))
                if case == 'empty brief':
                    self.assertFalse(current.names('other/repo', 44))
                    errors = []
                    current.instructions(dict(item), errors, started=True)
                    self.assertTrue(errors)  # A second item uses the cached file.
                    self.assertIsNone(prune.agent_text(current))
                self.record.write_text(json.dumps(dict(id='legacy', title='PR #44', kind='writer')))
                legacy = self.work.refresh()
                self.assertFalse(legacy.names(REPO, 44))
                self.assertIn('PR #44', prune.agent_text(legacy))
                self.add_writer(legacy, 0)

    def test_inline_start_keeps_the_sent_instructions(self):
        f = self.launch_fixture()
        cfg, work, brief, marker, intent = self.cfg, self.work, self.brief, self.marker, self.intent
        brief.write_text('Other work')
        f.finish(json.loads(marker.read_text()), {'taskId': 'live'})
        self.assertFalse(marker.exists())
        work.t3.children.return_value = {'children': [dict(taskId='live', title='Work', live=True)]}
        current = work.refresh()
        self.assertEqual(current.names(REPO, 44), ['live task job'])
        self.assertEqual(current.names(REPO, 45), [])
        self.run_pass(cfg, work=current)
        self.run_pass(cfg, work=work.refresh())
        self.assertFalse({'heads/lonely', 'tags/v2'} & set(self.hub.deletes))
        copy = Path(work.queue_dir, 'inline', 'job.txt')
        self.assertEqual(copy.stat().st_mode & 0o077, 0)
        self.assertEqual(copy.read_text(), intent['prompt'])
        self.assertNotIn('lonely', Path(f.ledger_path).read_text())
        self.assertNotIn('lonely', Path(f.started_dir, 'job.json').read_text())
        brief.unlink()
        self.assertIsNone(prune.agent_text(work.refresh()))
        brief.write_text('Other work')
        copy.write_text('Other work')
        self.assertRegex(' '.join(work.refresh().names(REPO, 44)), '^unknown:')
        copy.unlink()
        self.assertIsNone(prune.agent_text(work.refresh()))

    def test_paused_resumed_and_ended_work(self):
        cfg, work = self.queue_work()
        self.run_pass(cfg, work=work)
        job = Path(work.queue_dir, 'started', 'job.json')
        job.parent.mkdir()
        brief = Path(self.sd, 'work.md')
        brief.write_text('Use origin/lonely and v2 for PR #44')
        rec = dict(taskId='abc', parentThreadId='p', title='Work', machine='local')
        item = dict(rec, id='job', kind='writer', brief=str(brief))
        job.write_text(json.dumps(item))
        child = dict(rec, live=False, status='stopped')
        work.t3.children.return_value = {'children': [child]}
        room = Path(self.sd, 'room.json')
        room.write_text(json.dumps({'host': dict(held=True, floorMb=2048, release=[], stopped=[rec])}))
        paused = work.refresh()
        self.run_pass(cfg, work=paused)
        self.assertFalse({'heads/lonely', 'tags/v2'} & set(self.hub.deletes))
        self.assertEqual(paused.names(REPO, 44), ['live task job'])
        room.write_text('{}')
        job.write_text(json.dumps(dict(item, taskId='resumed')))
        child.update(taskId='resumed', live=True)
        self.assertTrue(work.refresh().names(REPO, 44))
        child.update(live=False)
        self.assertEqual(work.refresh().names(REPO, 44), [])
        with mock.patch('caretaker.work._watch_starts', return_value=None):
            uncertain = work.refresh()
            self.assertFalse(uncertain.unchanged())
        # A normal pass checks the directory monitor, without reopening or restatting old work per ref.
        with mock.patch.object(filler_work, 'version', wraps=filler_work.version) as check:
            ended = work.refresh()
            self.assertNotIn('lonely', prune.agent_text(ended))
            self.assertTrue(ended.unchanged())
            self.assertNotIn(str(job), [call.args[0] for call in check.call_args_list])
        ended._watch = mock.Mock()
        ended._watch.poll.return_value = [(1, 1)]
        self.assertFalse(ended.unchanged())
        for bad in ('{', '{"host": {"held": true, "floorMb": 0, "release": [], "stopped": {}}}'):
            room.write_text(bad)
            self.assertIsNone(prune.agent_text(work.refresh()))
            self.assertRegex(' '.join(work.refresh().names(REPO, 44)), '^unknown:')
        room.unlink()
        room.mkdir()
        self.assertIsNone(prune.agent_text(work.refresh()))

    def test_only_owner_instructions_in_the_prompt_count(self):
        cfg, work = self.queue_work()
        self.run_pass(cfg, work=work)
        job = Path(work.queue_dir, 'job.json')
        target = 'Use origin/lonely and v2 for PR #44'
        item = dict(id='job', repo=REPO, title='Work', kind='writer')
        for extra in ({}, {'ownerChoices': dict(type='none', reason=target)}):
            job.write_text(json.dumps(dict(item, **extra)))
            self.assertEqual(work.refresh().names(REPO, 44), [])
        row = dict(choice='Which work?', options=[target, 'Other'], pick=target)
        job.write_text(json.dumps(dict(item, ownerChoices=dict(type='listed', entries=[row]))))
        queued = work.refresh()
        self.run_pass(cfg, work=queued)
        self.assertFalse({'heads/lonely', 'tags/v2'} & set(self.hub.deletes))
        self.assertEqual(queued.names(REPO, 44), ['queue item job'])
        choices = dict(type='ask-first', question='Use PR #45?', options=['See PR #46', 'Other'], pick='Other')
        ask = dict(item, ownerChoices=choices)
        job.write_text(json.dumps(ask))
        pending = work.refresh()
        self.assertEqual(pending.names(REPO, 44), [])
        for folder in ('questions', 'closed'):
            answer = Path(filler_work.choice_path(self.sd, folder, filler_work.owner_key(ask)))
            answer.parent.mkdir(parents=True)
            answer.write_text(json.dumps(dict(repo=REPO, answered=True, answer=target)))
            self.assertFalse(pending.unchanged())
            pending = work.refresh()
            self.assertEqual(pending.names(REPO, 44), ['queue item job'])
            self.assertIn(target, prune.agent_text(pending))
            answer.unlink()
        job.unlink()
        job = job.parent / 'started' / job.name
        job.parent.mkdir()
        job.write_text(json.dumps(dict(item, taskId='abc', ownerChoices=choices, ownerAnswer=target)))
        work.t3.children.return_value = {'children': [dict(taskId='abc', title='Work', live=True)]}
        active = work.refresh()
        for n in (44, 45, 46):
            self.assertEqual(active.names(REPO, n), ['live task job'])
        self.assertIn(target, prune.agent_text(active))

    def test_writer_inputs_match_the_queue_and_started_brief(self):
        cfg, work = self.queue_work()
        queue = Path(work.queue_dir)
        brief = Path(self.sd, 'saved.md')
        brief.write_text('Use origin/lonely and v2 for PR #44')
        template = Path(self.sd, 'do.md')
        template.write_text('Use origin/lo{branch} and v{tag} for PR #{n}. Shell ${HOME}.')
        for where, iid, fields in (
            ('queue', '.job', {'brief': str(brief)}),
            ('backlog', 'job', {'template': 'do', 'vars': {'branch': 'nely', 'n': 44, 'tag': 2}}),
        ):
            with self.subTest(where=where):
                job = Path(work.folders[where], iid + '.json')
                item = dict(fields, id=iid, title='Work', kind='writer')
                job.write_text(json.dumps(item))
                current = work.refresh()
                kept = self.run_pass(cfg, work=current)['kept']
                self.assertEqual(current.names(REPO, 44), [f'{where} item {iid}'])
                self.assertIn('lonely', kept)
                self.assertIn('tag v2', kept)
                self.assertEqual(current.names(REPO, 45), [])
            job.unlink()

        template.unlink()
        job.write_text(json.dumps(dict(item, repo='o/other')))
        partial = work.refresh()
        self.assertEqual(partial.names(REPO, 44), [])
        self.assertRegex(' '.join(partial.names('o/other', 44)), '^unknown:')
        self.assertEqual(self.run_pass(cfg, work=partial)['planned'], [])
        job.unlink()
        (queue / 'started').mkdir()
        (queue / 'started/job.json').write_text(json.dumps(dict(item, taskId='live', brief=str(brief))))
        work.t3.children.return_value = {'children': [{'taskId': 'live', 'title': 'Work', 'live': True}]}
        started = work.refresh()
        self.assertEqual(started.names(REPO, 44), ['live task job'])
        self.assertIn('lonely', self.run_pass(cfg, work=started)['kept'])
        self.assertEqual(started.gaps, [])
        rendered = queue / 'briefs' / ('job' + filler_work.rendered_suffix(brief.read_text()))
        rendered.parent.mkdir(exist_ok=True)
        rendered.write_text('Other work')
        (queue / 'started/job.json').write_text(json.dumps(dict(item, taskId='live', brief=str(rendered))))
        self.assertRegex(' '.join(work.refresh().names(REPO, 44)), '^unknown:')
        self.assertIsNone(prune.agent_text(work.refresh()))
        rendered.unlink()
        brief.unlink()
        work.t3.children.return_value = {'children': []}
        ended = work.refresh()
        self.assertEqual(ended.names(REPO, 44), [])
        self.assertIsNotNone(prune.agent_text(ended))

    def test_writer_without_a_known_repo(self):
        _, work = self.queue_work()
        work.default_repo = None
        brief = Path(self.sd, 'brief')
        brief.write_text('Read PR #44')
        job = Path(work.queue_dir, 'job.json')
        job.write_text(json.dumps({'id': 'job', 'kind': 'writer', 'title': 'Work', 'brief': str(brief)}))
        self.assertEqual(work.refresh().names(REPO, 44), ['queue item job'])
        brief.unlink()
        self.assertRegex(' '.join(work.refresh().names(REPO, 44)), '^unknown:')

    def test_start_during_archive_stops_branch_deletion(self):
        work = self.started_work((200, {'children': []}))
        cfg = self.cfg()
        cfg['filler'] = {'stateDir': self.sd, 'queueDir': work.queue_dir}
        self.run_pass(cfg=cfg, work=work)

        def start(*args):
            with open(os.path.join(work.queue_dir, 'started', 'new.json'), 'w') as f:
                json.dump({'taskId': 'new', 'title': 'uses lonely'}, f)
            os.utime(os.path.join(work.queue_dir, 'started'), (NOW, NOW))
            return fake_archive(*args)

        s = self.run_pass(cfg=cfg, work=work, archive_fn=start)
        self.assertEqual(self.hub.deletes, ['tags/v2'], 'a tag delete checks the work read after the archive')
        self.assertTrue(any('slot filler' in x['why'] for x in s['skipped']))
        self.run_pass(cfg=cfg, work=cli.Work(work.queue_dir, REPO, ['configured'], work.t3).load())
        self.assertIn('heads/lonely', self.hub.deletes, 'the next pass can confirm the job has ended')

    def test_unknown_live_use_or_partial_read_deletes_nothing(self):
        self.run_pass()
        s = self.run_pass(work=Work(live=False))
        self.assertEqual(self.hub.deletes, [], 'agents unknown: neither branches nor tags go')
        self.assertTrue(any('unknown' in e for e in s['errors']))
        no_parents = Work()
        no_parents.parents = []
        self.assertIsNone(prune.agent_text(no_parents), 'no agents asked about: unknown, not "none"')
        moved = Work()
        moved.queue_dir = os.path.join(self.sd, 'no-such-queue')
        self.assertIsNone(prune.agent_text(moved), 'a queue folder that is not there: unknown, not empty')
        # a required worktree source that fails (now or ever), lists nothing, or no source at all: no branch goes
        for run_cmd, trees in ((tree_cmd(code=1), None), (lambda c, **k: subprocess.CompletedProcess(c, 0, '', ''), None),
                               (None, [])):
            self.tearDown(); self.setUp()
            self.run_pass()
            self.run_pass(cfg=self.cfg(worktrees=trees), run_cmd=run_cmd)
            self.assertEqual(self.hub.deletes, ['tags/v2'])
        # a live agent on a linked machine no worktree source lists: its branch is not known, so no branch goes
        elsewhere = Work(text='working on agent-branch now')
        elsewhere.live_envs = {'env-b'}
        for envs, gone in (([], ['tags/v2']), (['env-b'], ['heads/closed', 'heads/lonely', 'heads/merged', 'tags/v2'])):
            self.tearDown(); self.setUp()
            trees = [{'name': 'here', 'command': ['tree-list'], 'environments': envs}]
            self.run_pass(cfg=self.cfg(worktrees=trees), work=elsewhere)
            s = self.run_pass(cfg=self.cfg(worktrees=trees), work=elsewhere)
            self.assertEqual(sorted(self.hub.deletes), gone)
        self.assertTrue(any('env-b' in e for e in self.run_pass(work=elsewhere)['errors']))
        # a list GitHub did not give: nothing planned for that repository
        self.tearDown(); self.setUp()
        self.run_pass()
        self.hub.fail.add(f'repos/{REPO}/pulls?state=open&per_page=100&page=1')
        s = self.run_pass()
        self.assertEqual((self.hub.deletes, s['planned']), ([], []))
        # the pinned files not read (or one too big to read): nothing goes
        for big in (False, True):
            self.tearDown(); self.setUp()
            self.run_pass()
            if big:
                self.hub.pinned['.github/big.json'] = 'x' * (prune.MAX_BLOB + 1)
            else:
                self.hub.fail.add(f'repos/{REPO}/git/trees/HEAD?recursive=1')
            self.run_pass()
            self.assertEqual(self.hub.deletes, [])
        # the parent repository's PR list not read: no branch goes
        self.tearDown(); self.setUp()
        self.run_pass()
        self.hub.fail.add('repos/up/r/pulls?state=open&head=o%3Alonely&per_page=5')
        self.run_pass()
        self.assertNotIn('heads/lonely', self.hub.deletes)

    def test_machine_reports(self):
        """Another machine pushes its worktree list (`caretaker report` -> `caretaker receive NAME`); a list counts
        only when it arrived after the previous pass started: a machine that stopped reporting is unknown."""
        trees = [{'name': 'here', 'command': ['tree-list']}, {'name': 'mac', 'report': True, 'environments': ['env-m']}]
        machines = os.path.join(self.sd, 'machines')
        srcs = trees
        mac_list = prune.payload(prune.REPORT_HEAD, 'worktree /m/a\nbranch refs/heads/lonely\n\n')

        def passes(t, at=None):     # a pass at time t (reports arrive at `at`, None: none)
            if at is not None:
                prune.receive(machines, srcs, 'mac', mac_list, at)
            return prune.run_pass(self.cfg(worktrees=trees), self.hub, Work(), t, True, run_cmd=tree_cmd(),
                                  archive_fn=fake_archive, fetch=self.hub.fetch)['r']
        s = passes(NOW, NOW - 1)        # no earlier pass (also old state): its report cannot be dated, unknown
        self.assertTrue(any('mac' in e and 'no earlier pass' in e for e in s['errors']))
        passes(NOW + 300, NOW + 290)    # fresh report: lonely is checked out on the mac
        s = passes(NOW + 600, NOW + 590)
        self.assertNotIn('heads/lonely', self.hub.deletes)
        self.assertIn('heads/closed', self.hub.deletes)
        self.assertEqual(s['kept'].get('lonely'), 'live worktree')
        # it stopped reporting: its last list came before the previous pass, so no branch goes
        self.hub.heads['late'] = sha('late')
        passes(NOW + 900)
        s = passes(NOW + 1200)
        self.assertNotIn('heads/late', self.hub.deletes)
        self.assertTrue(any('stopped reporting' in e for e in s['errors']))
        # receive refuses what is not a report from a configured machine, and keeps the last good list
        for name, data, why in (('pc', mac_list, 'not a "report"'), ('mac', b'hello', 'first line'),
                                ('mac', prune.payload(prune.REPORT_HEAD, ''), 'no worktree'),
                                ('mac', mac_list[:-9], 'cut off'),     # ssh cut part way: never half a list
                                ('mac', prune.payload(prune.REPORT_HEAD, 'x' * prune.MAX_REPORT), 'bytes')):
            with self.assertRaisesRegex(ValueError, why):
                prune.receive(machines, srcs, name, data, NOW + 1300)
        with open(os.path.join(machines, 'mac', 'worktrees.json')) as f:
            self.assertEqual(json.load(f)['received'], NOW + 590)
        with self.assertRaises(prune.PruneConfigError):
            c = config(self.sd, worktrees=[{'name': '../x', 'report': True}])
            prune.check_config(c, c['repos'])

    def test_machine_pushed_pins(self):
        """A machine with no inbound ssh pushes its pins on the same transport (`caretaker report` -> `caretaker
        receive NAME` -> machines/NAME/pins.json). They keep a tag only when they arrived after the previous pass
        started; missing, stale, empty or oversize: no tag of its repositories goes, branches still do (its
        worktree list stays fresh)."""
        machines = os.path.join(self.sd, 'machines')
        trees = [{'name': 'here', 'command': ['tree-list']}, {'name': 'mac', 'report': True}]
        c = config(self.sd, worktrees=trees)
        c['prune']['pins'].append({'name': 'mac', 'report': True, 'repos': [REPO]})
        prune.check_config(c, c['repos'])
        tree_list = prune.payload(prune.REPORT_HEAD, 'worktree /m/a\nbranch refs/heads/main\n\n')
        pins = prune.payload(prune.PINS_HEAD, f'/opt/kit/versions/{sha("t2")}\n')     # v2's commit runs on the mac
        cut = prune.payload(prune.PINS_HEAD, f'/opt/kit/versions/{sha("t2")}\n/opt/kit/versions/{sha("t0")}\n')
        recv = lambda data, at: prune.receive(machines, trees, 'mac', data, at, c['prune']['pins'])

        def passes(t, *payloads):   # a pass at time t, after the mac pushed its worktrees (and these pins) at t - 10
            recv(tree_list, t - 10)
            for i, data in enumerate(payloads):
                try:
                    recv(data, t - 9 + i)
                except ValueError:
                    pass
            return prune.run_pass(c, self.hub, Work(), t, True, run_cmd=tree_cmd(), archive_fn=fake_archive,
                                  fetch=self.hub.fetch, clock=lambda: 0)['r']     # the test's times only
        tags = lambda s: [x['ref'] for x in s['planned'] if x['ref'].startswith('tags/')]
        self.hub.tags['v0'] = (sha('t0'), 'commit')
        s = passes(NOW, pins)               # first pass after an install, or old state: nothing to compare with
        self.assertEqual(tags(s), [])
        self.assertTrue(any('mac' in e and 'no tag is deleted' in e for e in s['errors']))
        s = passes(NOW + 300, pins)         # fresh: v2 kept, v0 planned, then deleted
        self.assertEqual((s['kept']['tag v2'], tags(s)), ('its sha is in a pinned file', ['tags/v0']))
        passes(NOW + 600, pins)
        self.assertIn('tags/v0', self.hub.deletes)
        self.assertNotIn('tags/v2', self.hub.deletes)
        # an older tag the pins do not name would go next; each case below holds it (and plans no tag at all)
        self.hub.tags['v00'], self.hub.dates[sha('t00')] = (sha('t00'), 'commit'), 0
        for t, payloads, why in ((900, (), 'stopped reporting'),          # worktrees fresh, pins not sent
                                 (1200, (pins, prune.payload(prune.PINS_HEAD, ' \n')), 'empty'),
                                 (1350, (pins, cut[:-60]), 'cut off'),   # ssh cut part way: its last pin lost
                                 (1500, (pins, prune.payload(prune.PINS_HEAD, 'x' * prune.MAX_REPORT)), 'bytes')):
            s = passes(NOW + t, *payloads)
            self.assertEqual(tags(s), [], why)
            self.assertTrue(any('mac' in e and why in e for e in s['errors']), (why, s['errors']))
        recv(pins, NOW + 86400)             # stamped while this host's clock ran a day ahead, then put right
        s = passes(NOW + 1650)
        self.assertEqual(tags(s), [])
        self.assertTrue(any('ran ahead' in e for e in s['errors']), s['errors'])
        os.remove(os.path.join(machines, 'mac', 'pins.json'))
        s = passes(NOW + 1800)
        self.assertTrue(any('no pins report' in e for e in s['errors']))
        self.assertEqual(tags(s), [])
        self.assertIn('heads/closed', self.hub.deletes, 'branches still go')
        self.assertNotIn('tags/v00', self.hub.deletes)
        s = passes(NOW + 2100, pins)        # it reports again: v00 is planned
        self.assertEqual(tags(s), ['tags/v00'])

        # receive takes pins only for a configured "report" pin source; such a source names no globs or command
        with self.assertRaisesRegex(ValueError, 'not a "report" pin source'):
            prune.receive(machines, trees, 'pc', pins, NOW)
        for bad in ({'name': 'mac', 'report': True, 'globs': ['x']}, {'name': '../x', 'report': True},
                    {'repo': REPO, 'paths': ['a'], 'report': True}):
            c2 = config(self.sd)
            c2['prune']['pins'].append(bad)
            with self.assertRaises(prune.PruneConfigError, msg=bad):
                prune.check_config(c2, c2['repos'])

    def test_report_landing_during_a_pass_counts(self):
        """Each machine reports about every minute and a pass reads other sources for tens of seconds before it reads
        the reports: one that landed after the pass started counts (the limit is the clock when the report is read),
        one stamped after that clock still does not, and no report counts in two passes (a delete planned on one
        report needs a newer one)."""
        machines = os.path.join(self.sd, 'machines')
        trees = [{'name': 'here', 'command': ['tree-list']}, {'name': 'mac', 'report': True}]
        c = config(self.sd, worktrees=trees)
        c['prune']['pins'].append({'name': 'mac', 'report': True, 'repos': [REPO]})
        prune.check_config(c, c['repos'])
        tree_list = prune.payload(prune.REPORT_HEAD, 'worktree /m/a\nbranch refs/heads/main\n\n')
        pins = prune.payload(prune.PINS_HEAD, f'/opt/kit/versions/{sha("t2")}\n')
        clk, lag = [0.0], [10]

        def slow_tree_list(cmd, **k):   # the local list takes 30 s; the mac reports `lag` s after it started
            t = clk[0]
            for data in (tree_list, pins) if lag[0] is not None else ():   # None: the mac stopped reporting
                prune.receive(machines, trees, 'mac', data, t + lag[0], c['prune']['pins'])
            clk[0] = t + 30
            return tree_cmd()(cmd, **k)

        def passes(t):
            clk[0] = t
            return prune.run_pass(c, self.hub, Work(), t, True, run_cmd=slow_tree_list, archive_fn=fake_archive,
                                  fetch=self.hub.fetch, clock=lambda: clk[0])['r']
        tags = lambda s: [x['ref'] for x in s['planned'] if x['ref'].startswith('tags/')]
        self.hub.tags['v0'] = (sha('t0'), 'commit')
        passes(NOW)                         # first pass: nothing to compare with
        s = passes(NOW + 300)               # reports stamped 10 s into the pass, read at 30 s: fresh
        self.assertFalse(any('ran ahead' in e for e in s['errors']), s['errors'])
        self.assertEqual(tags(s), ['tags/v0'])
        lag[0] = None                       # it stops reporting right after the plan: its last report is not reused
        s = passes(NOW + 600)
        self.assertNotIn('tags/v0', self.hub.deletes)
        self.assertTrue(any('mac' in e and 'stopped reporting' in e for e in s['errors']), s['errors'])
        lag[0] = 40                         # stamped 10 s after the clock at read time: a clock ran ahead
        s = passes(NOW + 900)
        self.assertEqual(tags(s), [])
        self.assertTrue(any('mac' in e and 'ran ahead' in e for e in s['errors']), s['errors'])

    def test_backlog_goes_n_per_pass_oldest_first(self):
        self.hub.released = []                      # v1 and v2 (older than the newest 2; v3 is pinned) go too
        self.run_pass()
        # five ready, two per pass: the rest wait, still planned at their sha, and go in the next passes (a tag
        # family oldest first); no pass refuses the backlog
        s = self.run_pass(max_n=2)
        self.assertEqual(self.hub.deletes, ['heads/closed', 'heads/lonely'])
        self.assertEqual([x['ref'] for x in s['skipped'] if 'a later pass' in x['why']],
                         ['heads/merged', 'tags/v1', 'tags/v2'])
        self.assertEqual(s['errors'], [])
        self.run_pass(max_n=2)
        self.assertEqual(self.hub.deletes[2:], ['heads/merged', 'tags/v1'])
        self.run_pass(max_n=2)
        self.assertEqual(self.hub.deletes[4:], ['tags/v2'])
        self.assertEqual(self.run_pass(max_n=2)['skipped'], [])

    def test_quota_pause_does_not_count_as_a_refusal(self):
        self.run_pass()
        real, attempts = self.hub.rest, []

        def pause(method, path, body=None):
            if '/git/ref/' in path:
                attempts.append(path)
                self.hub.core_left = self.hub.reserve
                return Gh.rest(self.hub, method, path)
            return real(method, path, body)

        self.hub.rest = pause
        for _ in range(prune.FAIL_LIMIT):
            self.hub.core_left = None
            self.run_pass()
        self.assertEqual(self.held()['failed'][REPO], {})
        self.assertEqual(len(attempts), prune.FAIL_LIMIT)
        self.assertFalse(os.path.exists(os.path.join(self.sd, 'prune.jsonl')))
        self.hub.rest, self.hub.core_left = real, None
        self.run_pass()
        self.assertIn('heads/lonely', self.hub.deletes)
        self.assertIn('tags/v2', self.hub.deletes)

        # A concurrent user can still consume the spare request after the Release DELETE.
        cfg = config(self.sd)
        cfg['prune']['pins'].append({'name': 'deploy', 'command': ['pins'], 'repos': [REPO]})
        cfg['repos'][0]['prune']['tags'][0].update(releases='delete', liveSource='deploy')
        prune.check_config(cfg, cfg['repos'])
        self.run_pass(cfg)

        def drain(method, path, body=None):
            if method == 'DELETE' and '/releases/' in path:
                self.hub.core_left = self.hub.reserve
                return real(method, path, body)
            if method == 'DELETE':
                return Gh.rest(self.hub, method, path)
            return real(method, path, body)

        self.hub.rest, self.hub.core_left = drain, self.hub.reserve + 2
        self.run_pass(cfg)
        self.assertEqual(self.held()['gone'][REPO]['tags/v1'][-1], 'deleting')
        self.assertNotIn('tags/v1', self.held()['failed'][REPO])
        self.assertEqual(self.log()[-1]['releases'][0]['body'], 'notes')
        self.hub.rest, self.hub.core_left = real, None
        self.run_pass(cfg)
        self.assertEqual(self.hub.deletes[-2:], ['release/v1', 'tags/v1'])

    def test_work_changes_during_delete(self):
        cfg, work = self.queue_work()
        cfg['prune']['pins'].append({'name': 'deploy', 'command': ['pins'], 'repos': [REPO]})
        cfg['repos'][0]['prune']['tags'][0].update(releases='delete', liveSource='deploy')
        prune.check_config(cfg, cfg['repos'])
        brief = Path(self.sd, 'brief')
        brief.write_text('Other work')
        Path(work.queue_dir, 'job.json').write_text(json.dumps(dict(brief=str(brief))))
        self.run_pass(cfg, work=work.refresh())
        marker = Path(self.sd, 'inflight', '.job.json')
        marker.parent.mkdir()
        log = prune._log

        def launching(path, rec):
            log(path, rec)
            if rec['result'] == 'deleting':
                marker.write_text('{}')

        with self.subTest(stage='journal'), mock.patch.object(prune, '_log', launching):
            self.run_pass(cfg, work=work.refresh(), max_n=1)
            self.assertEqual(self.hub.deletes, [])
        marker.unlink()
        real = self.hub.rest

        def protect(method, path, body=None):
            ans = real(method, path, body)
            if method == 'DELETE' and '/releases/' in path:
                brief.write_text('Use v1 and v2')
            return ans

        self.hub.rest = protect
        self.run_pass(cfg, work=work.refresh())
        self.assertIn('release/v1', self.hub.deletes)
        self.assertNotIn('tags/v1', self.hub.deletes)
        self.assertEqual(self.held()['gone'][REPO]['tags/v1'][-1], 'deleting')
        self.assertEqual(self.log()[-1]['releases'][0]['body'], 'notes')
        self.run_pass(cfg, work=work.refresh())
        self.assertNotIn('tags/v1', self.held()['gone'][REPO])
        self.assertEqual(self.held()['failed'][REPO], {})
        self.assertIn('v1', self.hub.tags)
        brief.write_text('Other work')
        for _ in range(2):
            self.run_pass(cfg, work=work.refresh())
        self.assertEqual(self.hub.deletes.count('release/v1'), 1)
        self.assertEqual(self.hub.deletes.count('tags/v1'), 1)

    def test_dry_run_and_archive(self):
        self.run_pass(write=False)                                   # a dry run plans (arms) and writes nothing
        self.assertEqual(self.hub.deletes, [])
        s = self.run_pass(archive_fn=lambda *a: {})
        self.assertEqual(self.hub.deletes, [])
        self.assertEqual({x['why'] for x in s['skipped']}, {'not in the archive'})
        self.assertEqual(self.held()['failed'][REPO]['tags/v2'], [sha('t2'), 1], 'counted: held after FAIL_LIMIT')
        calls = []

        def checkout_during_archive(cmd, **k):      # the archive took long and someone checked out lonely
            calls.append(cmd)
            return tree_cmd(('in-tree',) if len(calls) == 1 else ('in-tree', 'lonely'))(cmd)
        s = self.run_pass(run_cmd=checkout_during_archive)
        self.assertEqual(sorted(self.hub.deletes), ['heads/closed', 'heads/merged', 'tags/v2'])
        self.assertIn('heads/lonely', {x['ref'] for x in s['skipped']})
        # a delete GitHub refuses is tried FAIL_LIMIT times at one commit, then held until the ref moves
        self.tearDown(); self.setUp()
        real = self.hub.rest

        def refuse(method, path, body=None):
            if method == 'DELETE' and path.endswith('/lonely'):
                raise GhError('HTTP 422')
            return real(method, path, body)
        self.hub.rest = refuse
        for _ in range(prune.FAIL_LIMIT + 2):
            s = self.run_pass()
        failed = [r for r in self.log() if r['ref'] == 'heads/lonely' and r['result'] == 'failed']
        self.assertEqual(len(failed), prune.FAIL_LIMIT)
        self.assertIn('refused', s['kept']['lonely'])
        held = self.held()
        self.assertEqual((held['failed'][REPO]['heads/lonely'][1], held['gone'][REPO].get('heads/lonely')),
                         (prune.FAIL_LIMIT, None), 'a refused delete is not counted as gone')
        self.hub.heads['lonely'] = sha('l3')          # it moved: the hold ends, on a dry pass too
        self.run_pass(write=False)
        self.assertNotIn('heads/lonely', self.held()['failed'][REPO])
        # it stops half-way, before its DELETE went out: the next pass tries again (not "put back")
        self.tearDown(); self.setUp()
        real = self.hub.rest

        def crash(sent):
            def rest(method, path, body=None):
                if method != 'DELETE':
                    return real(method, path, body)
                if sent:
                    real(method, path, body)
                raise KeyboardInterrupt
            return rest
        self.run_pass()
        self.hub.rest = crash(False)
        with self.assertRaises(KeyboardInterrupt):
            self.run_pass()
        first = self.log()[-1]['ref']
        self.hub.rest = real
        self.run_pass()
        self.assertIn(first, self.hub.deletes)
        # stopped right after its DELETE went out: the ref counts as gone, so a same-commit return is kept
        self.tearDown(); self.setUp()
        real = self.hub.rest
        self.run_pass()
        self.hub.rest = crash(True)
        with self.assertRaises(KeyboardInterrupt):
            self.run_pass()
        first = self.log()[-1]
        self.hub.rest = real
        self.run_pass()
        self.hub.heads[first['ref'].split('/', 1)[1]] = first['sha']
        self.assertEqual(self.run_pass()['kept'].get(first['ref'].split('/', 1)[1]),
                         'put back after a delete (same commit)')
        # a dry run of the whole caretaker (save=False) leaves the state as it was
        self.tearDown(); self.setUp()
        self.run_pass(write=False, save=False)
        self.assertFalse(os.path.exists(os.path.join(self.sd, 'prune-state.json')))

    def test_old_or_broken_state_starts_from_scratch(self):
        with open(os.path.join(self.sd, 'prune-state.json'), 'w') as f:
            f.write('{"plans": [1, 2], "etags": "x"')                  # cut half-way and of the wrong shape
        s = self.run_pass()
        self.assertEqual((self.hub.deletes, len(s['planned'])), ([], 4))
        with open(os.path.join(self.sd, 'prune-state.json')) as f:
            st = json.load(f)
        st['plans']['r'] = {'heads/lonely': sha('l')}                  # the first format (no repo, no time): unused
        with open(os.path.join(self.sd, 'prune-state.json'), 'w') as f:
            json.dump(st, f)
        self.run_pass()
        self.assertEqual(self.hub.deletes, [])
        self.run_pass()
        self.assertEqual(len(self.hub.deletes), 4)
        self.run_pass()                                                  # reads the shorter ref lists once
        before = self.hub.calls['rest']
        self.run_pass()
        # a pass with nothing new reads its lists again with ETags and its tag dates from state: nothing is paid
        self.assertEqual(self.hub.calls['rest'] - before, 0)

    def test_tag_pins_are_indexed_once_and_match_literal_suffixes(self):
        # No left boundary. Only an ASCII letter or digit to the right disqualifies a name.
        self.hub.tags = {f'v{i}': (sha(i), 'commit') for i in range(100)}
        self.hub.tags.update({n: (sha(n), 'commit') for n in ('v1.2', 'v1.2/v3', 'v3+end!')})
        text = ('prefixv1.2/v3! v4a v50 v6_ v7é V8 v9- ' + sha(10).upper() + ' a' + sha(11) + ' '
                + sha(12) + 'F ' + 'AB' * 32 + ' v3+end!')
        self.hub.pinned = {'.github/pins': text}
        self.hub.released = []
        c = self.cfg()
        rp = c['repos'][0]['prune']
        rp['branches'] = False
        rp['tags'][0].update(order='name', keep=1)
        search = prune.re.search
        scans = []

        def counted(pattern, value, *args, **kwargs):
            if value == text:
                scans.append(pattern)
            return search(pattern, value, *args, **kwargs)

        with mock.patch.object(prune.re, 'search', counted):
            s = self.run_pass(cfg=c, write=False)
        self.assertEqual(s['errors'], [])
        self.assertLessEqual(len(scans), 2)
        self.assertEqual(set(s['kept']), {'tag ' + n for n in (
            'v1', 'v1.2', 'v1.2/v3', 'v3', 'v50', 'v6', 'v7', 'v9', 'v10', 'v3+end!', 'v99')})
        self.assertEqual(len(s['planned']), len(self.hub.tags) - len(s['kept']))
        self.hub.pinned = {}
        self.assertEqual(len(self.run_pass(cfg=c, write=False)['planned']), len(self.hub.tags) - 1)

    def test_tag_planning_timeout_discards_candidates_and_keeps_progress(self):
        self.hub.tags['v0'] = (sha('t0'), 'tag')
        c = self.cfg()
        c['repos'][0]['prune']['tags'][0]['order'] = 'name'
        self.run_pass(cfg=c)
        # Cold cache. Expire during an annotated tag read, after another tag was already planned.
        state = os.path.join(self.sd, 'prune-state.json')
        data = prune._load(state, {})
        data['peeled'] = {}
        prune._save(state, data)
        rest, current = self.hub.rest, [0]

        def slow(method, path, *args, **kwargs):
            if path.endswith('/git/tags/' + sha('t0')):
                current[0] += 10000
            return rest(method, path, *args, **kwargs)

        with mock.patch.object(self.hub, 'rest', slow), mock.patch.object(
                prune, 'monotonic', side_effect=lambda: current[0]):
            s = self.run_pass(cfg=c)
        self.assertIn('time limit', ' '.join(s['errors']))
        self.assertTrue(any(x.startswith('heads/') for x in self.hub.deletes))
        self.assertFalse(any(x.startswith('tags/') for x in self.hub.deletes))
        self.assertFalse(any(x['ref'].startswith('tags/') for x in s['planned']))
        self.assertIn(sha('t0'), prune._load(state, {})['peeled'])
        self.run_pass(cfg=c)
        self.assertIn('v0', self.hub.tags)
        self.run_pass(cfg=c)
        self.assertNotIn('v0', self.hub.tags)

    def test_machine_pins_sha_pins_and_releases_that_go(self):
        # pins on this machine: a rollback pin.json names v2's commit; an installed kit keeps versions/<commit>
        # of the annotated v0; a release family that deletes its Releases takes v1 and its Release
        self.hub.tags['v0'] = (sha('t0'), 'tag')
        # The entire matched path counts as pin text. A temp directory or its parent could end in v1.
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.sd)
        conf, lib = 'conf', 'libexec'
        os.makedirs(os.path.join(conf, 'kit'))
        os.makedirs(os.path.join(lib, 'kit', 'versions', sha('commit of ' + sha('t0'))))
        # Even the last name counts. Only files read whole spend the 500-file budget.
        for i in range(prune.MAX_PIN_FILES):
            os.makedirs(os.path.join(lib, 'a', 'versions', f'{i:040x}'))
        with open(os.path.join(conf, 'kit', 'pin.json.bak-old'), 'w') as f:
            json.dump({'sha': sha('t2').upper()}, f)
        here = {'name': 'this machine', 'globs': [conf + '/*/pin.json*'], 'names': [lib + '/*/versions/*'],
                'repos': [REPO]}

        with mock.patch.object(prune, 'MAX_PIN_FILES', 1), self.assertRaisesRegex(OSError, 'pinned files'):
            prune.local_pin_text(here['globs'] * 2)
        original = os.listdir

        def partial(path):
            if path == os.path.join(lib, 'kit', 'versions'):
                raise PermissionError('unreadable')
            return original(path)

        with mock.patch.object(os, 'listdir', partial), self.assertRaisesRegex(OSError, 'unreadable'):
            prune.local_pin_text([], here['names'])

        def cfg(*sources, releases='delete'):
            c = config(self.sd)
            c['prune']['pins'] += list(sources)
            c['repos'][0]['prune']['tags'][0].update(releases=releases, liveSource='this machine')
            prune.check_config(c, c['repos'])
            return c
        s = self.run_pass(cfg=cfg(here))
        kept = s['kept']
        self.assertEqual((kept['tag v2'], kept['tag v0']), ('its sha is in a pinned file',) * 2)
        self.assertEqual([x['ref'] for x in s['planned'] if x['ref'].startswith('tags/')], ['tags/v1'])
        self.assertIn('Release goes too', s['planned'][-1]['why'])
        self.assertEqual(self.run_pass(cfg=cfg(here, releases='keep'))['kept']['tag v1'], 'GitHub Release')
        # a file of its Release runs somewhere (its sha256 is in pinned text): kept; a file without a sha256 could
        # be the one that runs: kept; a Release whose files run nowhere still goes
        with open(os.path.join(self.sd, 'live.txt'), 'w') as f:
            f.write('node-a plugins/a.jar ' + 'ab' * 32 + '\n')
        live = {'name': 'live jars', 'globs': [os.path.join(self.sd, 'live.txt')]}
        self.hub.assets['v1'] = ['sha256:' + 'cd' * 32]
        self.assertIn('tags/v1', [x['ref'] for x in self.run_pass(cfg=cfg(here, live))['planned']])
        for digests, why in ((['sha256:' + 'cd' * 32, 'sha256:' + 'AB' * 32], 'is in a pinned file (by sha256)'),
                             (['sha256:' + 'cd' * 32, None], 'has no sha256')):
            self.hub.assets['v1'] = digests
            self.assertIn(why, self.run_pass(cfg=cfg(here, live))['kept']['tag v1'])
        # no Release (or not every file on it): a sha256 its tag message names keeps it (release tags list their jars)
        self.hub.assets, self.hub.tags['v1'], self.hub.dates[sha('t1b')] = {}, (sha('t1b'), 'tag'), 1
        self.hub.messages[sha('t1b')] = 'v1\n\njar: a.jar sha256=' + 'AB' * 32 + '\n'
        self.assertIn('tag message', self.run_pass(cfg=cfg(here, live))['kept']['tag v1'])
        self.hub.tags['v1'] = (sha('t1'), 'tag')
        # between the plan and the delete (the archive takes minutes): a build of it put live, or its Releases
        # changed: it stays this pass
        self.run_pass(cfg=cfg(here, live))

        def goes_live(*a):
            with open(os.path.join(self.sd, 'live.txt'), 'a') as f:
                f.write('ab' * 32 + '\n')
            return fake_archive(*a)

        def new_release_file(*a):
            self.hub.assets['v1'] = self.hub.assets['v1'] + ['sha256:' + 'ef' * 32]
            return fake_archive(*a)
        for change, why in ((goes_live, 'pins read again after the archive'),
                            (new_release_file, 'changed since the plan')):
            with open(os.path.join(self.sd, 'live.txt'), 'w') as f:
                f.write('node-a plugins/b.jar ' + '12' * 32 + '\n')
            self.hub.assets['v1'] = ['sha256:' + 'ab' * 32]
            s = self.run_pass(cfg=cfg(here, live), archive_fn=change)
            self.assertIn(why, {x['ref']: x['why'] for x in s['skipped']}.get('tags/v1', ''), s['skipped'])
        self.assertNotIn('tags/v1', self.hub.deletes)
        self.hub.assets = {}
        self.run_pass(cfg=cfg(here, releases='keep'))        # kept: its plan ends
        # deleting Releases needs the family's named, required machine pin source that lists the repository (what
        # runs, by sha256); a source that covers every repository by default does not count
        for sources in ((), (dict(here, name='elsewhere'),), (dict(here, repos=[]),), (dict(here, repos=['x/y']),),
                        (dict(here, required=False),)):
            with self.assertRaisesRegex(prune.PruneConfigError, 'needs "liveSource"'):
                cfg(*sources)
        # a required machine source not read, or read only in part: no tag of the repositories it pins goes
        # (branches still do). Matches nothing, one of its globs matches nothing, a "globs" match is a folder (only
        # its name would be read), a file older than maxAgeHours, its command fails
        fails = lambda c, **k: tree_cmd()(c) if c == ['tree-list'] else subprocess.CompletedProcess(c, 255, '', 'no')
        os.utime(os.path.join(conf, 'kit', 'pin.json.bak-old'), (0, 0))
        for bad in ({'name': 'moved', 'globs': [conf + '/none/*']},
                    {'name': 'half', 'globs': [conf + '/*/pin.json*', conf + '/none/*']},
                    {'name': 'folder', 'globs': [conf + '/*']},
                    {'name': 'stale', 'globs': [conf + '/*/pin.json*'], 'maxAgeHours': 24},
                    {'name': 'other', 'command': ['ssh-fails']}):
            self.run_pass(cfg=cfg(here))
            s = self.run_pass(cfg=cfg(here, bad), run_cmd=fails)
            self.assertEqual([x for x in s['planned'] if x['ref'].startswith('tags/')], [])
            self.assertTrue(any(bad['name'] in e and 'no tag is deleted' in e for e in s['errors']))
        self.assertEqual(sorted(self.hub.deletes), ['heads/closed', 'heads/lonely', 'heads/merged'])
        # one that pins another repository only, or is not required, does not hold this one: the Release goes
        # first, then the tag, both in the log line
        other = {'name': 'other', 'command': ['ssh-fails'], 'repos': ['x/y']}
        self.run_pass(cfg=cfg(here, other), run_cmd=fails)
        # One request left above the reserve would strand the tag without its Release.
        self.hub.core_left = self.hub.reserve + 1
        self.run_pass(cfg=cfg(here, other), run_cmd=fails)
        self.assertIn('v1', self.hub.released)
        self.assertNotIn('tags/v1', self.held()['failed'][REPO])
        self.hub.core_left = None
        s = self.run_pass(cfg=cfg(here, other, {'name': 'off', 'globs': [conf + '/none/*'], 'required': False}),
                          run_cmd=fails)
        self.assertEqual(self.hub.deletes[3:], ['release/v1', 'tags/v1'])
        self.assertTrue(any('not required' in e for e in s['errors']))
        rec = [r for r in self.log() if r['ref'] == 'tags/v1' and r['result'] == 'deleted'][0]
        self.assertEqual((rec['releases'][0]['tag_name'], rec['releases'][0]['body']), ('v1', 'notes'))

    def test_version_tags_order_by_number_then_build_date(self):
        # name order on versions: v10 above v9, a release above its rc, two builds of one version by date
        # (one folder per case, newest 1 kept)
        self.hub.tags = {n: (sha(n), 'commit') for n in (
            'a/v0.10.0-rc1', 'a/v0.10.0', 'b/v0.2.2+ed01', 'b/v0.2.2+eb02', 'c/v0.9.0', 'c/v0.10.0')}
        self.hub.dates.update({sha('b/v0.2.2+ed01'): 1, sha('b/v0.2.2+eb02'): 2})
        c = config(self.sd)
        c['repos'][0]['prune']['tags'] = [{'match': '*/v*', 'keep': 1, 'order': 'name', 'group': 'dir'}]
        prune.check_config(c, c['repos'])
        s = self.run_pass(cfg=c)
        self.assertEqual(sorted(x['ref'] for x in s['planned'] if x['ref'].startswith('tags/')),
                         ['tags/a/v0.10.0-rc1', 'tags/b/v0.2.2+ed01', 'tags/c/v0.9.0'])

    def test_bad_prune_config_is_refused(self):
        cfg = self.cfg()
        cfg.update(mode='write', every=dict(cli.EVERY), repos=cfg['repos'])
        with open(os.path.join(self.sd, 'c.json'), 'w') as f:
            json.dump(dict(cfg, prune=dict(cfg['prune'], mode='bad')), f)
        with self.assertRaises(cli.ConfigError):
            cli.load_config(os.path.join(self.sd, 'c.json'))


class RealGit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *a, cwd=None):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_archive_and_worktrees(self):
        src = os.path.join(self.d, 'src')
        self.git('init', '-q', '-b', 'main', src)
        self.git('commit', '-q', '--allow-empty', '-m', 'one', cwd=src)
        self.git('checkout', '-q', '-b', 'gone-soon', cwd=src)
        self.git('commit', '-q', '--allow-empty', '-m', 'two', cwd=src)
        self.git('tag', '-a', '-m', 't', 'old-tag', cwd=src)
        tip = self.git('rev-parse', 'gone-soon', cwd=src)
        tag = self.git('rev-parse', 'old-tag', cwd=src)
        self.git('checkout', '-q', 'main', cwd=src)
        refs = [('heads', 'gone-soon', tip), ('tags', 'old-tag', tag), ('heads', 'moved', '0' * 40)]
        refs.append(('heads', 'same-tip', tip))      # two names at one commit: one archive ref, both find it
        got = prune.archive(os.path.join(self.d, 'arch'), 'o/r', None, refs, url=src)
        self.assertEqual(got, {('heads', tip): f'refs/caretaker/heads/{tip}', ('tags', tag): f'refs/caretaker/tags/{tag}'},
                         'a ref that is not there fails only itself')
        again = prune.archive(os.path.join(self.d, 'arch'), 'o/r', None, refs[:2], url='/nowhere')
        self.assertEqual(set(again), {('heads', tip), ('tags', tag)}, 'it runs again: found without a fetch')
        # worktrees: a live one (and the remote name it tracks), a prunable one and an orphaned folder left out
        wt = os.path.join(self.d, 'wt')
        self.git('worktree', 'add', '-q', '-b', 'local-name', wt, cwd=src)
        self.git('config', 'branch.local-name.remote', 'origin', cwd=src)
        self.git('config', 'branch.local-name.merge', 'refs/heads/remote-name', cwd=src)
        self.git('remote', 'add', 'origin', src, cwd=src)
        self.git('fetch', '-q', 'origin', '+refs/heads/main:refs/remotes/origin/remote-name', cwd=src)
        gone = os.path.join(self.d, 'gone')
        self.git('worktree', 'add', '-q', '-b', 'dead-tree', gone, cwd=src)
        subprocess.run(['rm', '-rf', '--', gone], check=True)
        orphan = os.path.join(self.d, 'orphan')     # a folder whose worktree entry git has pruned: skipped
        self.git('worktree', 'add', '-q', '-b', 'orphan-tree', orphan, cwd=src)
        subprocess.run(['rm', '-rf', '--', os.path.join(src, '.git', 'worktrees', 'orphan')], check=True)
        rb = os.path.join(self.d, 'rb')          # detached in the middle of a rebase: its branch is still live
        self.git('worktree', 'add', '-q', '-b', 'rebasing', rb, cwd=src)
        self.git('checkout', '-q', '--detach', cwd=rb)
        gd = self.git('rev-parse', '--git-dir', cwd=rb)
        os.makedirs(os.path.join(rb, gd, 'rebase-merge'))
        with open(os.path.join(rb, gd, 'rebase-merge', 'head-name'), 'w') as f:
            f.write('refs/heads/rebasing\n')
        names, errs, cache = prune.worktree_branches(
            [{'name': 'here', 'globs': [os.path.join(self.d, '*')], 'required': True}], {})
        self.assertEqual((errs, names), ([], {'main', 'local-name', 'remote-name', 'rebasing'}))
        self.assertEqual(cache['here'], sorted(names))
        # the same from another machine: `caretaker worktrees GLOB` as a "command" source (no config, no lock)
        cmd = [sys.executable, '-I', '-B', os.path.join(os.path.dirname(HERE), 'bin', 'caretaker'), 'worktrees',
               os.path.join(self.d, '*')]
        names2, errs2, _c = prune.worktree_branches([{'name': 'there', 'command': cmd}], {})
        self.assertEqual((errs2, names2), ([], names))
        bad = subprocess.run(cmd[:-1] + [os.path.join(self.d, 'moved', '*')], capture_output=True, text=True)
        self.assertEqual((bad.returncode, bad.stdout), (1, ''), 'a missing folder: an error, not "none"')
        os.makedirs(os.path.join(self.d, 'empty'))   # an agent user with no checkouts: a valid, empty answer
        none = subprocess.run(cmd[:-1] + [os.path.join(self.d, 'empty', '*', '*')], capture_output=True, text=True)
        self.assertEqual(none.returncode, 0, none.stderr)
        self.assertEqual(prune.worktree_branches([{'name': 'idle', 'command': cmd[:-1] + [
            os.path.join(self.d, 'empty', '*', '*')]}], {})[:2], (set(), []))
        # the same pushed through `caretaker report` to `caretaker receive NAME` (ssh stands in for a shell here)
        cfgp = os.path.join(self.d, 'cfg.json')
        with open(cfgp, 'w') as f:
            json.dump({'mode': 'shadow', 'stateDir': os.path.join(self.d, 'state'), 'repos': [{'name': 'r', 'repo': 'o/r'}],
                       'prune': {'worktrees': [{'name': 'mac', 'report': True}],
                                 'pins': [{'name': 'mac', 'report': True}]}}, f)
        with open(os.path.join(self.d, 'pin.json'), 'w') as f:
            f.write('{"sha": "abc"}')
        recv = ' '.join([sys.executable, '-I', '-B', cmd[3], '--config', cfgp, 'receive', 'mac', '#'])
        rep = subprocess.run(cmd[:4] + ['report', '--ssh', f'sh -c "{recv}"', os.path.join(self.d, '*'),
                                        '--pins', os.path.join(self.d, 'pin.json'), '--pin-names', src],
                             capture_output=True, text=True)
        self.assertEqual(rep.returncode, 0, rep.stderr)
        self.assertEqual(prune.report_branches(os.path.join(self.d, 'state', 'machines'), 'mac', 0), names)
        self.assertEqual(prune.report_pins(os.path.join(self.d, 'state', 'machines'), 'mac', 0),
                         '{"sha": "abc"}\n' + src + '\n')
        # root's reporter (pc-agents, --gather-as): the same reports, read by a `caretaker` run as USER with GROUP
        # alone, sent by this one (here not root: the user switch is recorded, the child runs as the tester)
        import grp, pwd
        real, switches = subprocess.Popen, []

        def popen(argv, *args, **kw):
            if 'user' in kw:
                switches.append((argv[3:5], kw.pop('user'), kw.pop('group'), kw.pop('extra_groups')))
            return real(argv, *args, **kw)
        me = f'{pwd.getpwuid(os.getuid()).pw_name}:{grp.getgrgid(os.getgid()).gr_name}'
        for kind in ('worktrees', 'pins'):   # what the run above stored: only this run's reports count below
            os.unlink(os.path.join(self.d, 'state', 'machines', 'mac', kind + '.json'))
        with mock.patch.object(subprocess, 'Popen', popen):
            code = cli.main(['report', '--gather-as', me, '--ssh', f'sh -c "{recv}"', os.path.join(self.d, '*'),
                             '--pins', os.path.join(self.d, 'pin.json'), '--pin-names', src])
        self.assertEqual(code, 0)
        self.assertEqual(switches, [([cmd[3], 'worktrees'], os.getuid(), os.getgid(), []),
                                    ([cmd[3], 'pins'], os.getuid(), os.getgid(), [])])
        self.assertEqual(prune.report_branches(os.path.join(self.d, 'state', 'machines'), 'mac', 0), names)
        self.assertEqual(prune.report_pins(os.path.join(self.d, 'state', 'machines'), 'mac', 0),
                         '{"sha": "abc"}\n' + src + '\n')
        # pins it cannot read (a moved kit): sent as an empty report, so the last good pins stop counting at once
        rep = subprocess.run(cmd[:4] + ['report', '--ssh', f'sh -c "{recv}"', os.path.join(self.d, '*'),
                                        '--pins', os.path.join(self.d, 'moved-*.json')], capture_output=True, text=True)
        self.assertEqual(rep.returncode, 1, rep.stderr)
        with self.assertRaisesRegex(OSError, 'refused'):
            prune.report_pins(os.path.join(self.d, 'state', 'machines'), 'mac', 0)
        # a stuck git on Windows: no process groups there (taskkill), never an AttributeError from os.killpg
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        prune._kill_tree(p, True)
        self.assertIsNotNone(p.wait(10))
        self.assertTrue(prune.names_in('see origin/feature-x', 'feature-x'))
        self.assertFalse(prune.names_in('feature-x-2', 'feature-x'))


if __name__ == '__main__':
    unittest.main(verbosity=1)
